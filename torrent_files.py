"""Validate uploaded tracker metadata without opening a tracker or any listed path."""
import base64
import binascii
import re


MAX_TORRENT_BYTES = 8 * 1024 * 1024


def uploaded_torrent(filename, encoded):
    if (not isinstance(filename, str) or len(filename) > 240 or not filename.lower().endswith(".torrent")
            or re.search(r"[\\/\x00-\x1f\x7f]", filename)):
        raise ValueError("请选择 .torrent 文件")
    if not isinstance(encoded, str) or len(encoded) > ((MAX_TORRENT_BYTES + 2) // 3) * 4:
        raise ValueError("种子文件最大支持 8 MiB")
    try:
        data = base64.b64decode(encoded, validate=True)
    except (ValueError, binascii.Error):
        raise ValueError("种子文件编码无效") from None
    if not 0 < len(data) <= MAX_TORRENT_BYTES:
        raise ValueError("种子文件大小无效")
    invalid = "文件缺少有效的 BitTorrent 元数据"
    position = 0
    nodes = 0

    def read(depth):
        nonlocal position, nodes
        nodes += 1
        if nodes > 200000 or depth > 64 or position >= len(data):
            raise ValueError(invalid)
        lead = data[position:position + 1]
        position += 1
        if lead in (b"d", b"l"):
            result = {} if lead == b"d" else []
            while position < len(data) and data[position] != ord("e"):
                value = read(depth + 1)
                if isinstance(result, list):
                    result.append(value)
                else:
                    if not isinstance(value, bytes) or value in result:
                        raise ValueError(invalid)
                    result[value] = read(depth + 1)
            if position >= len(data):
                raise ValueError(invalid)
            position += 1
            return result
        if lead == b"i":
            end = data.find(b"e", position, position + 22)
            if end < 0 or not re.fullmatch(rb"0|-?[1-9][0-9]*", data[position:end]):
                raise ValueError(invalid)
            value = int(data[position:end])
            position = end + 1
            return value
        start = position - 1
        end = data.find(b":", position, position + 9)
        if end < 0 or not re.fullmatch(rb"0|[1-9][0-9]*", data[start:end]):
            raise ValueError(invalid)
        position = end + 1 + int(data[start:end])
        if position > len(data):
            raise ValueError(invalid)
        return data[end + 1:position]

    dictionary = read(0)
    info = dictionary.get(b"info") if isinstance(dictionary, dict) else None
    if (position != len(data) or not isinstance(info, dict) or not isinstance(info.get(b"name"), bytes)
            or not info[b"name"] or not isinstance(info.get(b"piece length"), int) or info[b"piece length"] <= 0):
        raise ValueError(invalid)
    pieces = info.get(b"pieces")
    single = isinstance(info.get(b"length"), int) and info[b"length"] >= 0
    multi = isinstance(info.get(b"files"), list) and bool(info[b"files"])
    v1 = isinstance(pieces, bytes) and len(pieces) % 20 == 0 and (single != multi)
    v2 = info.get(b"meta version") == 2 and isinstance(info.get(b"file tree"), dict) and bool(info[b"file tree"])
    if not (v1 or v2):
        raise ValueError(invalid)
    return data
