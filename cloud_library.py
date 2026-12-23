"""Read the selected account's own PS5 directory without changing its contents."""
import posixpath
import re

from archive_support import archive_groups, archive_kind
from fnos_download import FnosError, _authorized_account


ROOTS = {"fnos": "/PS5", "bdpan": "/apps/bdpan/PS5"}
BDPAN_DISPLAY_ROOT = "/我的应用数据/bdpan/PS5"
PAGE_SIZE = 100
REMOTE_PAGE_SIZE = 200
MAX_ITEMS = 10000


def _bdpan_path(path):
    if isinstance(path, str) and (path == BDPAN_DISPLAY_ROOT or path.startswith(BDPAN_DISPLAY_ROOT + "/")):
        return ROOTS["bdpan"] + path[len(BDPAN_DISPLAY_ROOT):]
    return path


class CloudLibraryError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


class CloudLibrary:
    def __init__(self, app, api=None):
        if api is None:
            import server as api
        self.app, self.api = app, api

    def _relative(self, path):
        if not isinstance(path, str) or not path.startswith("/"):
            raise CloudLibraryError("网盘目录内的路径必须以 / 开头")
        try:
            return self.api.share_path(path) or "/"
        except self.api.StoreError:
            raise CloudLibraryError("网盘目录路径无效，请重新打开目录") from None

    def _raw_rows(self, channel, folder):
        if channel == "bdpan":
            for start in range(0, MAX_ITEMS + REMOTE_PAGE_SIZE, REMOTE_PAGE_SIZE):
                items = self.app.baidu.cloud_files(folder, start=start, limit=REMOTE_PAGE_SIZE)
                if not isinstance(items, list) or len(items) > REMOTE_PAGE_SIZE:
                    raise CloudLibraryError("百度返回的目录列表格式异常", 502)
                # On an empty page bdpan 3.9.0 may return the directory itself.
                if len(items) == 1 and isinstance(items[0], dict):
                    item = self.api.normalize_item(items[0])
                    if (item["is_dir"] and _bdpan_path(item["path"]) == folder
                            and item["name"] == posixpath.basename(folder)):
                        return
                yield from items
                if len(items) < REMOTE_PAGE_SIZE:
                    return
            raise CloudLibraryError("网盘目录分页超过上限，请将资源分到子目录", 413)
        store = self.app.fnos
        if not store.client or not store.expected_uk:
            raise CloudLibraryError("请先在网盘管理连接飞牛并绑定百度账号", 409)
        client = store.client
        _authorized_account(client, store.expected_uk)
        for number in range(1, MAX_ITEMS // REMOTE_PAGE_SIZE + 2):
            data = client.ls(folder, page=number, limit=REMOTE_PAGE_SIZE)
            items = data.get("list") if isinstance(data, dict) else None
            if not isinstance(items, list) or len(items) > REMOTE_PAGE_SIZE:
                raise CloudLibraryError("飞牛返回的目录列表格式异常", 502)
            yield from items
            more = data.get("has_more")
            if more is None:
                more = len(items) == REMOTE_PAGE_SIZE
            elif more not in (True, False, 0, 1, "0", "1"):
                raise CloudLibraryError("飞牛返回的目录分页状态异常", 502)
            if more in (False, 0, "0"):
                return
            if not items:
                raise CloudLibraryError("飞牛目录分页未返回任何条目", 502)
        raise CloudLibraryError("网盘目录分页超过上限，请将资源分到子目录", 413)

    def _row(self, raw, channel, folder):
        if not isinstance(raw, dict):
            raise CloudLibraryError("网盘文件信息格式异常", 502)
        # bdpan.cloud_files has already normalized its checksums; preserve the
        # original encoding so archive validation can distinguish the two kinds.
        if "md5_encoding" in raw:
            raw = {**raw, "md5": raw.get("md5_raw") or raw.get("md5")}
        item = self.api.normalize_item(raw)
        name, path = item["name"], item["path"]
        if channel == "bdpan":
            path = item["path"] = _bdpan_path(path)
        if (not isinstance(name, str) or not name or not isinstance(path, str)
                or name in {".", ".."} or "/" in name or path != folder + "/" + name):
            raise CloudLibraryError("网盘文件返回的路径与所选目录不一致，请重新浏览", 409)
        self._relative(path)
        if (raw.get("isdir", raw.get("is_dir")) not in (0, 1, "0", "1", False, True)
                or not re.fullmatch(r"[1-9][0-9]*", item["fs_id"])):
            raise CloudLibraryError("网盘文件缺少有效类型或文件标识", 502)
        return item

    def _directory(self, channel, relative, *, preserve_baidu_error=False):
        if not isinstance(channel, str) or channel not in ROOTS:
            raise CloudLibraryError("请选择百度 CLI 或飞牛百度账号")
        root = ROOTS[channel]
        folder = root if relative == "/" else root + relative
        found, names, ids = [], set(), set()
        try:
            for raw in self._raw_rows(channel, folder):
                if len(ids) >= MAX_ITEMS:
                    raise CloudLibraryError("目录超过 10000 项，请将资源分到子目录", 413)
                item = self._row(raw, channel, folder)
                if item["name"] in names or item["fs_id"] in ids:
                    raise CloudLibraryError("网盘目录存在重复条目或分页已变化，请刷新后再选择", 409)
                names.add(item["name"])
                ids.add(item["fs_id"])
                if not item["name"].startswith(".") and (item["is_dir"] or item["supported"] or archive_kind(item["name"])):
                    found.append(item)
        except (self.api.StoreError, FnosError) as exc:
            if preserve_baidu_error and isinstance(exc, self.api.StoreError):
                # The download worker uses bdpan's original error to decide
                # whether to retry an interrupted list request (e.g. 20013).
                raise
            if exc.status == 401 or getattr(exc, "code", None) in ("authorization", "account_mismatch"):
                raise CloudLibraryError("请到网盘管理检查所选通道的百度账号授权和绑定", exc.status) from None
            raise CloudLibraryError(f"无法读取所选网盘目录，请确认 {root} 目录存在并检查账号连接",
                                    exc.status) from None
        return found

    def verify_baidu_file(self, item):
        """Verify the queued identity around a path-based personal download."""
        root = ROOTS["bdpan"]
        path = _bdpan_path(item.get("path")) if isinstance(item, dict) else None
        if not isinstance(path, str) or not path.startswith(root + "/"):
            raise self.api.StoreError("已选文件不在百度账号的 PS5 目录中", 409)
        try:
            relative = self._relative(path[len(root):])
            rows = self._directory("bdpan", posixpath.dirname(relative), preserve_baidu_error=True)
        except CloudLibraryError as exc:
            raise self.api.StoreError(str(exc), exc.status) from None
        current = next((row for row in rows if row["path"] == path), None)
        if (current is None or current["is_dir"] or item.get("is_dir") is not False
                or current["fs_id"] != str(item.get("fs_id")) or current["name"] != item.get("name")
                or current["size"] != item.get("size")
                or any(item.get(key) and current[key] != item[key]
                       for key in ("md5", "md5_raw", "md5_encoding"))):
            raise self.api.StoreError("百度网盘中的文件已移动、被替换或校验值发生变化，请重新选择资源", 409)
        return current

    def _verify_checksums(self, channel, rows):
        missing = {row["fs_id"]: row for row in rows if not row.get("md5")}
        if not missing:
            return
        if channel == "bdpan":
            raise CloudLibraryError("百度目录没有提供可识别的文件校验值，无法确认下载内容", 409)
        store = self.app.fnos
        client = store.client
        try:
            _authorized_account(client, store.expected_uk)
            ids = list(missing)
            for start in range(0, len(ids), 100):
                batch = ids[start:start + 100]
                data = client.info(batch)
                items = data.get("list") if isinstance(data, dict) else None
                if not isinstance(items, list) or len(items) != len(batch):
                    raise CloudLibraryError("飞牛未返回所选文件的完整校验信息，请刷新目录", 409)
                expected = set(batch)
                for raw in items:
                    if not isinstance(raw, dict) or str(raw.get("fs_id")) not in expected:
                        raise CloudLibraryError("飞牛返回的文件标识与所选资源不一致", 409)
                    identity = str(raw["fs_id"])
                    before = missing[identity]
                    item = self._row(raw, channel, posixpath.dirname(before["path"]))
                    if (item["path"] != before["path"] or item["size"] != before["size"]
                            or item["is_dir"] or not item["md5"]):
                        raise CloudLibraryError("飞牛文件已变化或没有可识别的校验值，请刷新目录", 409)
                    before.update({k: item[k] for k in ("md5", "md5_raw", "md5_encoding")})
                    expected.remove(identity)
        except FnosError as exc:
            raise CloudLibraryError("飞牛未能核对文件信息，请检查所选账号及文件是否可访问", exc.status) from None

    @staticmethod
    def _public(item, root):
        return {**{k: item[k] for k in ("name", "fs_id", "size", "is_dir", "supported")},
                "path": item["path"][len(root):]}

    def list(self, channel, path="/", page=1):
        path = self._relative(path)
        if type(page) is not int or not 1 <= page <= (MAX_ITEMS + PAGE_SIZE - 1) // PAGE_SIZE:
            raise CloudLibraryError("页码超出范围")
        rows = self._directory(channel, path)
        root = ROOTS[channel]
        entries = [(item["name"], "items", self._public(item, root)) for item in rows
                   if item["is_dir"] or item["supported"]]
        for group in archive_groups(rows):
            summary = self.app.archives.public_group(group)
            anchor = self._public(summary["first_file"], root)
            entries.append((summary["name"], "archives", {**summary, "first_file": anchor,
                                                           "path": anchor["path"], "fs_id": anchor["fs_id"]}))
        entries.sort(key=lambda entry: (not entry[2].get("is_dir"), entry[0].casefold(), entry[0]))
        start = (page - 1) * PAGE_SIZE
        result = {"channel": channel, "root": root, "path": path, "page": page,
                  "has_more": len(entries) > start + PAGE_SIZE, "items": [], "archives": []}
        for _, kind, entry in entries[start:start + PAGE_SIZE]:
            result[kind].append(entry)
        return result

    def resolve(self, channel, path, fs_id):
        path = self._relative(path)
        if path == "/" or not re.fullmatch(r"[1-9][0-9]*", str(fs_id)):
            raise CloudLibraryError("请选择网盘目录中的具体文件")
        rows = self._directory(channel, posixpath.dirname(path))
        selected = next((item for item in rows if item["path"] == ROOTS[channel] + path
                         and item["fs_id"] == str(fs_id) and not item["is_dir"]), None)
        if selected is None:
            raise CloudLibraryError("所选文件已移动、被替换或不再支持，请刷新目录", 409)
        if selected["supported"] and selected["size"] > 0:
            self._verify_checksums(channel, [selected])
            return selected, None
        for group in archive_groups(rows):
            if group["entry_name"] == selected["name"] and group["complete"]:
                self._verify_checksums(channel, group["members"])
                anchor = next(member for member in group["members"] if member["fs_id"] == selected["fs_id"])
                return anchor, group
        raise CloudLibraryError("请选择有效的安装包或完整分卷组的首卷", 409)
