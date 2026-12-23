"""Pure catalog projection: scoped format evidence and one card per game.

The stored share records remain untouched. A format badge describes the source's
own download option, not proof that an archive has already been inspected.
"""
from __future__ import annotations

import copy
import hashlib
import re
import unicodedata
from resource_links import linked_filename, resource_link


PACKAGE_ORDER = ("PKG", "FPKG")
_PACKAGE = re.compile(r"(?<![A-Za-z0-9])(?:FPKG|PKG)(?![A-Za-z0-9])", re.I)
_TITLE_ID = re.compile(r"\b[A-Z]{4}\d{5}\b")
_GLOBAL_FACT = re.compile(r"^(?:页面标注\s*[:：]\s*)?(?:游戏版本|平台版本|支持系统|格式|游戏编号|版本)\s*[:：]", re.I)
_REMARK = re.compile(r"(?:备注|下载备注)\s*[:：]")
_NEGATED_FORMAT = r"(?:FPKG|PKG|ZSTD|EXFAT)(?![A-Za-z0-9])(?:\s*(?:格式|版本?))?"
_NEGATED = re.compile(r"(?:非|不是|并非|不含|不提供|不支持|不适用|没有|\b(?:not|no|without)\s+)\s*"
                      + _NEGATED_FORMAT + r"(?:\s*(?:[/、&]|或|和|及|\bor\b|\band\b)\s*" + _NEGATED_FORMAT + r")*", re.I)
_CONVERSION_TARGET = re.compile(
    r"(?P<prefix>(?:ZSTD|EXFAT|文件夹(?:版|格式)?).{0,24}?(?:需(?:要)?|必须)\s*(?:先\s*)?转(?:换)?(?:为|成)?\s*)"
    r"(?:FPKG|PKG)(?![A-Za-z0-9])", re.I)
_PAGE_FORMAT_FIELD = re.compile(r"^(?:页面标注\s*[:：]\s*)?格式\s*[:：]\s*(.*)$", re.I)
_LOCAL_FORMAT_CLUE = re.compile(
    r"(?<![A-Za-z0-9])(?:FPKG|PKG|ZSTD|EXFAT|FFPKG|FFPFS|FFPSC|ISO)(?![A-Za-z0-9])"
    r"|文件夹|文件目录(?:版|格式)|(?<![A-Za-z])folder(?![A-Za-z])|磁盘镜像|盘镜像"
    r"|待转(?:换)?|(?:需(?:要)?|必须).{0,8}转(?:换)?", re.I)


def _clean(value, limit=2000):
    return " ".join(value.split())[:limit] if isinstance(value, str) else ""


def _unique(values):
    return list(dict.fromkeys(values))


def _is_manual_resource(item):
    """Keep legacy hand-added links visible without inventing format evidence."""
    if item.get("source_id"):
        return False
    kind = _clean(item.get("source_kind"), 80).casefold()
    name = _clean(item.get("source_name"), 200)
    if kind and kind != "manual":
        return False
    if name and name != "手动添加":
        return False
    # Older add_catalog rows have neither provenance field. An optional source
    # webpage is user metadata too, so its presence does not make a link scraped.
    return True


def _legacy_labels(item):
    label = _clean(item.get("option_label"))
    if not label:
        return []
    # Older collectors prepended page-wide "格式：FPKG/ZSTD/..." to every
    # option. A following local remark is the only trustworthy part of that row.
    remarks = list(_REMARK.finditer(label))
    if remarks:
        return [_clean(label[match.end():remarks[index + 1].start() if index + 1 < len(remarks) else None].strip("；; "))
                for index, match in enumerate(remarks)]
    pieces = re.split(r"[；;]", label)
    local = [part.strip() for part in pieces if part.strip() and not _GLOBAL_FACT.match(part.strip())]
    return ["；".join(local)] if local else []


def _evidence(item):
    if item.get("format_evidence_scope") == "variant":
        raw = item.get("variant_labels")
        if isinstance(raw, list):
            # Keep empty local evidence intact. Only the classifier's strict
            # single-page-format fallback may supplement it.
            return [_clean(value) for value in raw if isinstance(value, str)]
        return [_clean(item.get("variant_label"))]
    if "variant_label" in item and isinstance(item["variant_label"], str):
        return [_clean(item["variant_label"])]
    return _legacy_labels(item)


def _single_page_package(item):
    """Accept only one complete page format field containing exactly PKG/FPKG."""
    label = item.get("option_label")
    if not isinstance(label, str):
        return ""
    # A local remark may itself say "格式：..."; it is not a page-wide fact.
    prefix = _REMARK.split(label, maxsplit=1)[0]
    fields = [match[1].strip() for part in re.split(r"[；;]", prefix)
              if (match := _PAGE_FORMAT_FIELD.fullmatch(part.strip()))]
    if len(fields) != 1:
        return ""
    package = re.fullmatch(r"(FPKG|PKG)\s*(?:格式)?", fields[0], re.I)
    return package[1].upper() if package else ""


def _label_evidence(label):
    text = _NEGATED.sub("", label)
    # A required conversion target is not the format of the offered download.
    # Preserve the source and any separate positive format evidence in the text.
    text = _CONVERSION_TARGET.sub(lambda match: match["prefix"], text)
    formats = set(match[0].upper() for match in _PACKAGE.finditer(text))
    unsupported = []
    if re.search(r"(?<![A-Za-z0-9])EXFAT(?![A-Za-z0-9])", text, re.I):
        unsupported.append("exFAT")
    if re.search(r"文件夹(?:版|格式)?|文件目录(?:版|格式)|(?<![A-Za-z])folder(?:\s*(?:format|version))?(?![A-Za-z])", text, re.I):
        unsupported.append("文件夹版")
    if (re.search(r"(?<![A-Za-z0-9])ZSTD\s*(?:格式|版本?|压缩(?:包|格式)?)|(?:格式|版本?)\s*[:：=]\s*ZSTD(?![A-Za-z0-9])|^\s*ZSTD\s*$|\.z(?:st|std)(?![A-Za-z0-9])", text, re.I)
            or (formats and re.search(r"(?:FPKG|PKG)\s*[/、,，+]\s*ZSTD|ZSTD\s*[/、,，+]\s*(?:FPKG|PKG)", text, re.I))):
        unsupported.append("ZSTD")
    if re.search(r"磁盘镜像|盘镜像|(?<![A-Za-z0-9])(?:FFPKG|FFPFS|FFPSC|ISO)(?![A-Za-z0-9])", text, re.I):
        unsupported.append("磁盘镜像")
    # A label describing the conversion *to* an unsupported format is not a
    # claim that the resulting download contains an installable package.
    if re.search(r"(?:FPKG|PKG).{0,12}(?:转(?:换)?(?:为|成)?|(?:压缩|打包)(?:为|成)|->|→).{0,8}(?:EXFAT|ZSTD|文件夹)", text, re.I):
        formats.clear()
    archive_text = re.sub(r"免解压|(?:无需|不用|不需要)解压(?:缩)?|未压缩", "", text)
    archive = bool(re.search(r"(?<![A-Za-z0-9])(?:RAR|ZIP|7Z)(?![A-Za-z0-9])|压缩包|分卷|解压", archive_text, re.I))
    direct = bool(re.search(r"原始\s*(?:FPKG|PKG)|(?:FPKG|PKG)\s*(?:原文件|单文件)|未压缩|免解压|(?:无需|不用|不需要)解压", text, re.I))
    return formats, unsupported, "archive" if archive else "file" if direct else "unknown"


def _safe_title_id(item, labels):
    declared = _clean(item.get("variant_title_id"), 40).upper()
    scope = item.get("title_id_scope")
    if scope == "unknown":
        # The parser may have seen conflicting IDs outside the short label.
        # Do not undo that explicit conclusion using a partial text fragment.
        return "", "unknown"
    if scope in {"variant", "page_unique"} and _TITLE_ID.fullmatch(declared):
        return declared, scope
    if scope == "page_unique":
        page_id = _clean(item.get("title_id"), 40).upper()
        if _TITLE_ID.fullmatch(page_id):
            return page_id, scope
    local = _unique(match[0] for label in labels for match in _TITLE_ID.finditer(label.upper()))
    return (local[0], "variant") if len(local) == 1 else ("", "unknown")


def _describe(formats, unsupported, unknown, delivery, page_formats=()):
    ordered = [fmt for fmt in PACKAGE_ORDER if fmt in formats]
    status = "supported" if ordered else "unknown" if unknown else "unsupported"
    notes = []
    if ordered:
        if page_formats:
            notes.append("依据页面单一格式字段标注：" + " / ".join(fmt for fmt in PACKAGE_ORDER if fmt in page_formats))
        notes.append("来源标注；实际安装包以网盘文件或解压结果为准")
        if unsupported:
            notes.append("同一分享还含其他格式：" + "、".join(unsupported))
        if unknown:
            notes.append("部分入口格式尚未确认")
    elif status == "unsupported":
        notes.append("来源标注为" + "、".join(unsupported) + "，不用于当前 PKG/FPKG 安装流程")
    else:
        notes.append("该入口尚无明确 PKG/FPKG 标注，需浏览网盘或检查解压内容")
        if unsupported:
            notes.append("部分入口标注为" + "、".join(unsupported))
    if delivery == "archive":
        notes.append("下载到 NAS 后解压，只提取 PKG/FPKG")
    return {"package_formats": ordered, "format_status": status,
            "format_label": " / ".join(ordered) if ordered else "格式待确认" if status == "unknown" else "、".join(unsupported),
            "format_note": "；".join(notes), "delivery": delivery, "unknown_format_evidence": unknown,
            "page_package_formats": [fmt for fmt in PACKAGE_ORDER if fmt in page_formats]}


def classify_variant(item):
    """Copy and annotate a share using option-local evidence, including old rows."""
    if not isinstance(item, dict):
        raise TypeError("catalog item must be an object")
    value = copy.deepcopy(item)
    value["is_manual_resource"] = _is_manual_resource(item)
    link = resource_link(item.get("share_url"), allow_direct=item.get("provider") == "direct")
    if link:
        value["provider"] = link["provider"]
        value["share_url"] = link["share_url"]
        if not value.get("share_pwd"):
            value["share_pwd"] = link["share_pwd"]
    elif (item.get("provider") == "source" and item.get("source_kind") == "dabings"
          and item.get("source_resolve_required") is True and item.get("source_remote_id")):
        value["provider"] = "source"
    elif item.get("provider") != "torrent" or not re.fullmatch(r"/api/catalog/torrents/[0-9a-f]{64}", str(item.get("share_url") or "")):
        value["provider"] = ""
    labels = _evidence(item)
    formats, unsupported, deliveries = set(), [], []
    unknown = False
    for label in labels:
        package, other, delivery = _label_evidence(label)
        formats.update(package)
        unsupported.extend(other)
        deliveries.append(delivery)
        unknown = unknown or not (package or other)
    if not labels:
        unknown = True
    unsupported = _unique(unsupported)
    delivery = "archive" if "archive" in deliveries else "file" if "file" in deliveries else "unknown"
    if link and link["provider"] == "direct":
        name = linked_filename(link["share_url"])
        extension = name.rsplit(".", 1)[-1].upper()
        if extension in PACKAGE_ORDER:
            formats.add(extension)
            unknown = False
            delivery = "file"
        elif name:
            delivery = "archive"
    page_formats = []
    if not formats and not unsupported and not any(_LOCAL_FORMAT_CLUE.search(label) for label in labels):
        page_package = _single_page_package(item)
        if page_package:
            formats.add(page_package)
            page_formats.append(page_package)
            unknown = False
    variant_id, id_scope = _safe_title_id(item, labels)
    value.update(_describe(formats, unsupported, unknown, delivery, page_formats))
    value.update(
        variant_label="；".join(_unique(label for label in labels if label)),
        variant_labels=labels, variant_title_id=variant_id, title_id=variant_id, title_id_scope=id_scope,
        unsupported_formats=unsupported, file_verification_required=True,
    )
    return value


def _platform(value):
    text = _clean(value, 80)
    platforms = []
    for name, pattern in (("PS4", r"(?<![A-Za-z0-9])PS\s*4(?![A-Za-z0-9])"),
                          ("PS5", r"(?<![A-Za-z0-9])PS\s*5(?![A-Za-z0-9])"),
                          ("PSVR", r"(?<![A-Za-z0-9])PS\s*VR(?![A-Za-z0-9])")):
        if re.search(pattern, text, re.I):
            platforms.append(name)
    return " / ".join(platforms) if platforms else text or "待识别"


def _title_key(value):
    text = unicodedata.normalize("NFKC", _clean(value, 500)).casefold()
    return " ".join(text.translate(str.maketrans({"’": "'", "‘": "'", "“": '"', "”": '"'})).split())


def _source(item):
    return {"source_id": item.get("source_id", ""), "name": item.get("source_name") or "手动添加",
            "url": item.get("source_url", "")}


def _merge_variant(previous, incoming):
    # The same share may be mentioned under several format options or sources.
    # Union actual scoped evidence without promoting a page-wide format list.
    merged = previous
    merged["is_manual_resource"] = bool(previous.get("is_manual_resource") or incoming.get("is_manual_resource"))
    formats = set(previous["package_formats"]) | set(incoming["package_formats"])
    unsupported = _unique(previous["unsupported_formats"] + incoming["unsupported_formats"])
    deliveries = {previous["delivery"], incoming["delivery"]}
    delivery = "archive" if "archive" in deliveries else "file" if "file" in deliveries else "unknown"
    page_formats = set(previous["page_package_formats"]) | set(incoming["page_package_formats"])
    merged.update(_describe(formats, unsupported, previous["unknown_format_evidence"] or incoming["unknown_format_evidence"], delivery, page_formats))
    merged["unsupported_formats"] = unsupported
    for label in incoming["variant_labels"]:
        if label not in merged["_label_keys"]:
            merged["_label_keys"].add(label)
            merged["variant_labels"].append(label)
            if label and len(merged["variant_label"]) < 2000:
                merged["variant_label"] = (merged["variant_label"] + "；" + label).strip("；")[:2000]
    for identifier in incoming["title_ids"]:
        if identifier not in merged["_title_keys"]:
            merged["_title_keys"].add(identifier)
            merged["title_ids"].append(identifier)
    ids = merged["title_ids"]
    merged["variant_title_id"] = merged["title_id"] = ids[0] if len(ids) == 1 else ""
    merged["title_id_scope"] = ("variant" if "variant" in {previous["title_id_scope"], incoming["title_id_scope"]} else "page_unique") if len(ids) == 1 else "unknown"
    if not merged.get("cover"):
        merged["cover"] = incoming.get("cover", "")
    for source in incoming["sources"]:
        key = (source["source_id"], source["name"], source["url"])
        if key not in merged["_source_keys"]:
            merged["_source_keys"].add(key)
            merged["sources"].append(source)
    codes = {code for code in (previous.get("share_pwd"), incoming.get("share_pwd")) if code}
    if previous.get("password_conflict") or incoming.get("password_conflict") or len(codes) > 1:
        merged.update(share_pwd="", password_conflict=True)
        merged["format_note"] += "；分享提取码存在冲突，请核对来源"
    elif codes:
        merged["share_pwd"] = next(iter(codes))
    return merged


def build_catalog_view(items):
    """Return flat compatibility rows plus conservative title/platform groups.

    Unknown and unsupported records are retained in the projection. The UI can
    default to supported variants without deleting user's collected metadata.
    """
    annotated, groups = [], {}
    for index, item in enumerate(items):
        if not isinstance(item, dict):
            continue
        variant = classify_variant(item)
        annotated.append(variant)
        title = _clean(item.get("title"), 200)
        platform = _platform(item.get("platform"))
        normalized = _title_key(item.get("title"))
        key = (platform.casefold(), normalized or "untitled:" + str(item.get("id", index)))
        if key not in groups:
            identity = hashlib.sha256((key[0] + "\0" + key[1]).encode("utf-8")).hexdigest()[:32]
            groups[key] = {"id": "game-" + identity, "title": title or "未命名资源", "platform": platform,
                           "cover": item.get("cover") or "", "description": item.get("description") or "",
                           "variants": {}, "source_names": [], "_source_names": set()}
        group = groups[key]
        if not group["cover"] and item.get("cover"):
            group["cover"] = item["cover"]
        source = _source(item)
        if source["name"] not in group["_source_names"]:
            group["_source_names"].add(source["name"])
            group["source_names"].append(source["name"])
        shared = copy.deepcopy(variant)
        shared["sources"] = [source]
        shared["title_ids"] = [shared["variant_title_id"]] if shared["variant_title_id"] else []
        shared["_source_keys"] = {(source["source_id"], source["name"], source["url"])}
        shared["_label_keys"] = set(shared["variant_labels"])
        shared["_title_keys"] = set(shared["title_ids"])
        share = variant.get("share_url")
        if not isinstance(share, str) or not share:
            share = "item:" + str(item.get("id", index))
        if share in group["variants"]:
            shared = _merge_variant(group["variants"][share], shared)
        group["variants"][share] = shared
    games = []
    counts = {"games": 0, "variants": 0, "supported": 0, "unknown": 0, "unsupported": 0}
    for group in groups.values():
        group.pop("_source_names")
        group["variants"] = sorted(group["variants"].values(), key=lambda v: {"supported": 0, "unknown": 1, "unsupported": 2}[v["format_status"]])
        for variant in group["variants"]:
            for key in ("_source_keys", "_label_keys", "_title_keys"):
                variant.pop(key)
        for status in ("supported", "unknown", "unsupported"):
            group[status + "_count"] = sum(v["format_status"] == status for v in group["variants"])
            counts[status] += group[status + "_count"]
        group["package_formats"] = [fmt for fmt in PACKAGE_ORDER if any(fmt in v["package_formats"] for v in group["variants"])]
        group["title_ids"] = _unique(identifier for v in group["variants"] for identifier in v.get("title_ids", []))
        group["variant_count"] = len(group["variants"])
        group["providers"] = _unique(v["provider"] for v in group["variants"] if v["provider"])
        group["is_manual_resource"] = any(v["is_manual_resource"] for v in group["variants"])
        counts["variants"] += group["variant_count"]
        games.append(group)
    counts["games"] = len(games)
    return {"items": annotated, "games": games, "counts": counts}
