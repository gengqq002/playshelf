"""Explicit site searches and opt-in metadata imports, independent of crawling.

No account, package download or console APIs are available to this module.
Only the shared public fetcher may access a configured source.
"""
from __future__ import annotations

from collections import deque
import hashlib
import json
from pathlib import Path
import sqlite3
import threading
import unicodedata
import uuid

from resource_sources import ResourceError, canonical_url, decode_html, message, now, parse_page
from source_discovery import build_search_url, parse_search_results, search_page_links, is_resource_article


class ResourceSearch:
    def __init__(self, data_dir, sources):
        self.sources = sources
        self.lock = threading.RLock()
        self.stop = threading.Event()
        self.wake = threading.Event()
        self.import_wake = threading.Event()
        self.threads = []
        path = Path(data_dir)
        path.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path / "resource-search.sqlite3", check_same_thread=False)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("CREATE TABLE IF NOT EXISTS searches(id TEXT PRIMARY KEY,body TEXT NOT NULL)")
        with self.lock, self.db:
            for job in self._all():
                changed = False
                if job["status"] in {"queued", "running"}:
                    job.update(status="interrupted", error="服务重启中断了搜索，请重新搜索；已发现的结果仍可添加")
                    changed = True
                for result in job["results"]:
                    if result["import_status"] in {"queued", "importing"}:
                        result.update(import_status="failed", import_error="服务重启中断了添加，请重试")
                        changed = True
                if changed:
                    self._save(job)

    def _all(self):
        return [json.loads(row[0]) for row in self.db.execute("SELECT body FROM searches ORDER BY rowid")]

    def _save(self, job):
        job["updated_at"] = now()
        self.db.execute("INSERT INTO searches VALUES (?,?) ON CONFLICT(id) DO UPDATE SET body=excluded.body",
                        (job["id"], json.dumps(job, ensure_ascii=False)))

    def _get(self, identity):
        row = self.db.execute("SELECT body FROM searches WHERE id=?", (identity,)).fetchone()
        if not row:
            raise ResourceError("搜索记录不存在", 404)
        return json.loads(row[0])

    def get(self, identity):
        with self.lock:
            job = self._get(identity)
        # Snapshots are internal; the public response has no cookies or credentials.
        return {key: value for key, value in job.items() if key != "config"}

    def start(self):
        with self.lock:
            if self.threads or self.stop.is_set():
                return
            for target, name in ((self._worker, "resource-search"), (self._import_worker, "resource-import")):
                thread = threading.Thread(target=target, name=name, daemon=True)
                self.threads.append(thread)
                thread.start()

    def close(self):
        self.stop.set()
        self.wake.set()
        self.import_wake.set()
        # Fetches have bounded deadlines. Shared cover DB must outlive imports.
        for thread in self.threads:
            thread.join()
        with self.lock:
            self.db.close()

    def enqueue(self, data):
        query = data.get("query")
        if not isinstance(query, str) or not 1 <= len(query.strip()) <= 100 or any(
                unicodedata.category(c) in {"Cc", "Cf"} for c in query):
            raise ResourceError("搜索关键词须为 1–100 个字符，且不能包含控制字符")
        sources = [s for s in self.sources.list_sources() if s["enabled"]]
        ids = data.get("source_ids")
        if ids is not None:
            if not isinstance(ids, list) or not ids or not all(isinstance(x, str) for x in ids):
                raise ResourceError("请至少选择一个已启用资源站")
            selected = set(ids)
            if selected - {s["id"] for s in sources}:
                raise ResourceError("所选资源站已停用或不存在", 409)
            sources = [s for s in sources if s["id"] in selected]
        if not sources:
            raise ResourceError("请先配置并启用资源站", 409)
        if len(sources) > 50:
            raise ResourceError("一次最多搜索 50 个资源站，请缩小选择范围")
        query = query.strip()
        for source in sources:
            if not self.sources.is_api_source(source):
                build_search_url(source, query)  # Validate before accepting a job.
        with self.lock, self.db:
            jobs = self._all()
            if sum(j["status"] in {"queued", "running"} for j in jobs) >= 5:
                raise ResourceError("后台搜索较多，请等待现有搜索结束", 409)
            removable = [j for j in jobs if j["status"] not in {"queued", "running"} and not any(
                r["import_status"] in {"queued", "importing"} for r in j["results"])]
            for old in removable[:max(0, len(jobs) - 49)]:
                self.db.execute("DELETE FROM searches WHERE id=?", (old["id"],))
            job = {"id": uuid.uuid4().hex, "query": query, "status": "queued", "created_at": now(),
                   "results": [], "sources": [{"id": s["id"], "name": s["name"], "status": "queued",
                                               "count": 0, "pages_fetched": 0} for s in sources],
                   "config": sources, "error": ""}
            self._save(job)
        self.start()
        self.wake.set()
        return self.get(job["id"])

    def import_result(self, identity, result_id):
        with self.lock, self.db:
            job = self._get(identity)
            result = next((r for r in job["results"] if r["id"] == result_id), None)
            if result is None:
                raise ResourceError("搜索结果不存在", 404)
            if result["import_status"] not in {"queued", "importing", "imported"}:
                self._source(result)
                result.update(import_status="queued", import_error="")
                self._save(job)
            response = dict(result)
        self.start()
        self.import_wake.set()
        return response

    def _source(self, result):
        source = next((s for s in self.sources.list_sources() if s["id"] == result["source_id"] and s["enabled"]), None)
        if not source:
            raise ResourceError("资源站已停用或删除，请启用后再试", 409)
        canonical_url(result["url"], source["host"])
        return source

    def _update(self, identity, change):
        with self.lock, self.db:
            job = self._get(identity)
            change(job)
            self._save(job)

    def _worker(self):
        while not self.stop.is_set():
            self.wake.clear()
            with self.lock:
                job = next((j for j in self._all() if j["status"] == "queued"), None)
            if job:
                try:
                    self._search(job)
                except Exception as exc:
                    self._update(job["id"], lambda j: j.update(status="failed", error=message(exc)))
            else:
                self.wake.wait(1)

    def _search(self, job):
        identity = job["id"]
        self._update(identity, lambda j: j.update(status="running"))
        for source in job["config"]:
            if self.stop.is_set():
                return
            if self.sources.is_api_source(source):
                self._search_api_source(identity, source, job["query"])
                continue
            queue = deque([build_search_url(source, job["query"])])
            seen, found, errors = set(), set(), []
            pages = 0
            while queue and not self.stop.is_set():
                url = queue.popleft()
                if url in seen:
                    continue
                seen.add(url)
                try:
                    current = next((s for s in self.sources.list_sources() if s["id"] == source["id"]), None)
                    if not current or not current["enabled"] or current["host"] != source["host"]:
                        raise ResourceError("资源站已停用、删除或更换域名", 409)
                    if self.stop.wait(self.sources.request_delay):
                        return
                    response = self.sources.fetcher.fetch(url, kind="html", allowed_host=source["host"], max_bytes=2 * 1024 * 1024)
                    document = decode_html(response)
                    cards = parse_search_results(document, response.url, source["host"])
                    links = search_page_links(document, response.url, source["host"])
                    pages += 1
                    additions = []
                    for card in cards:
                        target = canonical_url(card["url"], source["host"])
                        resource = card.get("resource")
                        identity_key = resource["share_url"] if resource else target
                        if identity_key in found:
                            continue
                        found.add(identity_key)
                        additions.append({"id": hashlib.sha256((source["id"] + "\0" + identity_key).encode()).hexdigest()[:32],
                                          "source_id": source["id"], "source_name": source["name"],
                                          "title": card["title"], "url": target, "platform": card["platform"],
                                          "cover": "", "import_status": "idle", **({"resource": resource} if resource else {})})
                    def progress(j):
                        j["results"].extend(additions)
                        entry = next(s for s in j["sources"] if s["id"] == source["id"])
                        entry.update(status="running", count=len(found), pages_fetched=pages)
                    self._update(identity, progress)
                    for link in links:
                        link = canonical_url(link, source["host"])
                        if link not in seen and link not in queue:
                            queue.append(link)
                    if len(seen) >= 1000 or len(found) >= 10000:
                        if queue:
                            errors.append("搜索达到安全上限，结果未完整读取；请用更具体的关键词")
                        break
                except Exception as exc:
                    errors.append(message(exc))
                    # A source-wide access restriction must not trigger more requests.
                    if (getattr(exc, "status_code", None) in {401, 403, 429}
                            or getattr(exc, "status", None) in {401, 403, 409, 429}):
                        break
            def finish(j):
                entry = next(s for s in j["sources"] if s["id"] == source["id"])
                entry.update(status=("partial" if pages else "failed") if errors else "completed",
                             error="；".join(errors[:3]), count=len(found), pages_fetched=pages)
            self._update(identity, finish)
        if not self.stop.is_set():
            def finish_job(j):
                statuses = [s["status"] for s in j["sources"]]
                j["status"] = "completed" if all(s == "completed" for s in statuses) else "failed" if all(s == "failed" for s in statuses) else "partial"
                j["error"] = "部分资源站读取失败，已保留可用结果" if j["status"] == "partial" else "资源站搜索失败，请查看各站错误" if j["status"] == "failed" else ""
            self._update(identity, finish_job)

    def _search_api_source(self, identity, source, query):
        """Search the site's public catalog without consuming account download quotas."""
        try:
            if self.stop.wait(self.sources.request_delay):
                return
            rows = self.sources.api_source_metadata(source)
            needle = unicodedata.normalize("NFKC", query).casefold()
            matched = [row for row in rows if needle in unicodedata.normalize("NFKC", " ".join(
                row.get(key, "") for key in ("title", "description", "title_id", "option_label", "variant_label"))).casefold()]
            if self.stop.is_set():
                return
            additions = [{"id": hashlib.sha256((source["id"] + "\0" + row["remote_id"]).encode()).hexdigest()[:32],
                          "source_id": source["id"], "source_name": source["name"], "title": row["title"],
                          "url": row["source_url"], "platform": row["platform"], "cover": "",
                          "source_kind": "dabings", "source_remote_id": row["remote_id"],
                          "metadata": row, "import_status": "idle"} for row in matched[:10000]]
            def finish(j):
                j["results"].extend(additions)
                entry = next(s for s in j["sources"] if s["id"] == source["id"])
                entry.update(status="partial" if len(matched) > 10000 else "completed",
                             count=len(additions), pages_fetched=1,
                             error="搜索结果超过安全上限，请用更具体的关键词" if len(matched) > 10000 else "")
            self._update(identity, finish)
        except Exception as exc:
            def fail(j):
                entry = next(s for s in j["sources"] if s["id"] == source["id"])
                entry.update(status="failed", error=message(exc), count=0, pages_fetched=0)
            self._update(identity, fail)

    def _import_worker(self):
        while not self.stop.is_set():
            self.import_wake.clear()
            with self.lock:
                selected = next(((j["id"], r) for j in self._all() for r in j["results"] if r["import_status"] == "queued"), None)
            if not selected:
                self.import_wake.wait(1)
                continue
            identity, result = selected
            def update(**changes):
                self._update(identity, lambda j: next(r for r in j["results"] if r["id"] == result["id"]).update(**changes))
            update(import_status="importing")
            try:
                source = self._source(result)
                if self.sources.is_api_source(source):
                    saved = self.sources.import_api_result(source["id"], result.get("metadata"))
                    update(import_status="imported", import_error="", added_count=len(saved),
                           cover=saved[0].get("cover", "") if saved else "")
                    continue
                if result.get("resource"):
                    saved = self.sources.save_imported_items(source["id"], [{
                        **result["resource"], "title": result["title"], "platform": result["platform"],
                        "source_url": result["url"]
                    }])
                    update(import_status="imported", import_error="", added_count=len(saved))
                    continue
                if self.stop.wait(self.sources.request_delay):
                    return
                response = self.sources.fetcher.fetch(result["url"], kind="html", allowed_host=source["host"], max_bytes=2 * 1024 * 1024)
                document = decode_html(response)
                if not is_resource_article(document, response.url, source["host"]):
                    raise ResourceError("该详情页不属于已支持的 PS4/PS5/PSVR 游戏资源分类", 422)
                page = parse_page(document, response.url)
                shares = list(page["shares"])
                run = {"bytes_fetched": 0, "warnings": []}
                if source["qr_enabled"]:
                    shares += self.sources._qr_shares(page, response.url, source, run, hinted_only=bool(shares))
                distinct = {}
                for share in shares:
                    distinct.setdefault(share["share_url"], share)
                shares = list(distinct.values())
                if not shares:
                    raise ResourceError("详情页未找到可识别的网盘分享、文件直链、磁力链接或种子链接", 422)
                if self.stop.is_set():
                    return
                cover = self.sources.cache_cover(page, run)
                items = [{"title": page["title"], "platform": page["platform"], "description": page["description"],
                          **share, "source_url": response.url, "cover": cover,
                          "title_id": share.get("variant_title_id", page["title_id"]),
                          "collected_at": now()} for share in shares]
                # Revalidate current source after network IO; disabled/deleted means stop.
                self._source(result)
                saved = self.sources.save_imported_items(source["id"], items)
                update(import_status="imported", import_error="", added_count=len(saved), cover=cover,
                       warnings=run["warnings"][:5])
            except Exception as exc:
                update(import_status="failed", import_error=message(exc))
