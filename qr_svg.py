"""Rasterize static SVG QR geometry without passing external resources to librsvg."""
import re
import shutil
import subprocess
import xml.etree.ElementTree as ET


MAX_BYTES = 512 * 1024
SVG_NS = "http://www.w3.org/2000/svg"
XLINK = "{http://www.w3.org/1999/xlink}href"
SHAPES = {"path", "rect", "polygon", "polyline", "circle", "ellipse", "line"}
TAGS = SHAPES | {"svg", "g", "defs", "use", "title", "desc"}
GEOMETRY = {"viewBox", "preserveAspectRatio", "width", "height", "x", "y", "x1", "y1", "x2", "y2",
            "cx", "cy", "r", "rx", "ry", "d", "points", "transform"}
PAINT = {"fill", "stroke", "color", "opacity", "fill-opacity", "fill-rule", "stroke-width",
         "stroke-opacity", "stroke-linecap", "stroke-linejoin", "shape-rendering"}
FRAGMENT = re.compile(r"#[A-Za-z_][\w.-]{0,127}", re.ASCII)
# Zint and other generators include this literal declaration. Drop it before
# XML parsing so the renderer never receives a DTD or an external system ID.
QR_DOCTYPE = re.compile(r"""<!DOCTYPE\s+svg\s+PUBLIC\s+["']-//W3C//DTD SVG 1\.1//EN["']\s+["']https?://www\.w3\.org/Graphics/SVG/1\.1/DTD/svg11\.dtd["']\s*>""")


def safe_geometry(data):
    if not data or len(data) > MAX_BYTES:
        raise ValueError("SVG 二维码超出大小限制")
    try:
        text = QR_DOCTYPE.sub("", data.decode("utf-8-sig"), count=1)
        if "\x00" in text or re.search(r"<!\s*(?:DOCTYPE|ENTITY)\b", text, re.I):
            raise ValueError("SVG 二维码含不支持的 XML 声明")
        root = ET.fromstring(text)
    except (UnicodeError, ET.ParseError) as exc:
        raise ValueError("SVG 二维码的 XML 格式无效") from exc
    if root.tag not in {"svg", f"{{{SVG_NS}}}svg"}:
        raise ValueError("图片不是 SVG 二维码")

    ids, uses = {}, []
    stack = [(root, 0)]
    count = 0
    while stack:
        node, depth = stack.pop()
        count += 1
        if count > 12000 or depth > 24:
            raise ValueError("SVG 二维码超出图形复杂度限制")
        tag = node.tag.removeprefix("{" + SVG_NS + "}")
        if tag not in TAGS:
            raise ValueError("SVG 二维码含不支持的图形或外部内容")
        if tag in SHAPES | {"use"} and len(node):
            raise ValueError("SVG 二维码图形结构无效")
        attrs = {}
        for key, value in node.attrib.items():
            if key == "id":
                if FRAGMENT.fullmatch("#" + value):
                    if value in ids:
                        raise ValueError("SVG 二维码包含重复标识")
                    ids[value] = tag
                    attrs[key] = value
            elif key in {"href", XLINK}:
                if tag != "use" or not FRAGMENT.fullmatch(value):
                    raise ValueError("SVG 二维码包含外部引用")
                uses.append(value[1:])
                attrs[XLINK] = value
            elif key in GEOMETRY:
                # These attributes use SVG number/command grammars. Exclude
                # CSS escapes, markup, URLs and declaration separators.
                if not re.fullmatch(r"[\w\s.,%+()\-]*", value, re.ASCII):
                    raise ValueError("SVG 二维码几何属性无效")
                attrs[key] = value
            elif key in PAINT or key == "style":
                pairs = [(key, value)]
                if key == "style":
                    pairs = [part.split(":", 1) for part in value.split(";") if ":" in part]
                for prop, color in pairs:
                    prop, color = prop.strip(), color.strip()
                    if prop in PAINT:
                        if not re.fullmatch(r"(?:[\w#.%,\s+\-]+|rgba?\([\d.% ,]+\))", color, re.ASCII | re.I):
                            raise ValueError("SVG 二维码绘制属性无效")
                        attrs[prop] = color
        node.attrib.clear()
        node.attrib.update(attrs)
        # Serialize a new SVG vocabulary. Only reviewed geometry and paint
        # attributes reach the renderer, with no scripts, CSS or base URI.
        node.tag = tag
        node.text = node.tail = None
        stack.extend((child, depth + 1) for child in node)
    if any(ids.get(target) not in SHAPES for target in uses):
        raise ValueError("SVG 二维码引用的图形无效")
    root.set("xmlns", SVG_NS)
    return ET.tostring(root, encoding="utf-8")


def rasterize(data):
    geometry = safe_geometry(data)
    renderer = shutil.which("rsvg-convert")
    if not renderer:
        raise FileNotFoundError("rsvg-convert")
    command = [renderer, "--format=png", "--width=768", "--height=768", "--keep-aspect-ratio", "--background-color=white"]
    limiter = shutil.which("prlimit")
    if limiter:
        command = [limiter, "--as=536870912", "--cpu=3", "--", *command]
    try:
        result = subprocess.run(command, input=geometry, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, timeout=4, check=True)
    except subprocess.TimeoutExpired as exc:
        raise ValueError("SVG 二维码渲染超时") from exc
    except subprocess.CalledProcessError as exc:
        raise ValueError("SVG 二维码无法渲染") from exc
    return result.stdout
