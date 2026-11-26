#!/usr/bin/env python3
"""Build the GitHub profile README and its images.

Inputs    identity.json      constants: name, role, contact details
          content.json       summary text, skills and tools, focus table, look
          assets/avatar.png  portrait that becomes the ASCII art
Outputs   README.md, assets/{header,intro}.svg and one assets/skills-*.svg per skill category

Run:      python3 generate.py        (standard library only)
"""
import colorsys
import json
import re
import struct
import sys
import time
import urllib.error
import urllib.request
import xml.dom.minidom
import zlib
from pathlib import Path
from xml.sax.saxutils import escape

ROOT = Path(__file__).resolve().parent
ASSETS = ROOT / "assets"
ICON_CACHE = ASSETS / "icons.json"

# GitHub-dark palette shared by every generated image.
PANEL, BORDER, TILE = "#161b22", "#30363d", "#242938"
TEXT = "#c9d1d9"
MONO = "ui-monospace,SFMono-Regular,'SF Mono',Menlo,Consolas,'Liberation Mono','DejaVu Sans Mono',monospace"
SANS = "-apple-system,BlinkMacSystemFont,'Segoe UI','Noto Sans',Ubuntu,Helvetica,Arial,sans-serif"


# ── configuration ────────────────────────────────────────────────────────────

def load_config():
    """Read both JSON files and expand {name}-style placeholders from identity.json."""
    identity = json.loads((ROOT / "identity.json").read_text(encoding="utf-8"))
    content = json.loads((ROOT / "content.json").read_text(encoding="utf-8"))
    fields = {key: value for key, value in identity.items() if isinstance(value, str)}

    def fill(node):
        if isinstance(node, str):
            for key, value in fields.items():
                node = node.replace("{" + key + "}", value)
            return node
        if isinstance(node, list):
            return [fill(item) for item in node]
        if isinstance(node, dict):
            return {key: fill(value) for key, value in node.items()}
        return node

    return fill(identity), fill(content)


# ── avatar → ASCII art ───────────────────────────────────────────────────────

def read_png(path):
    """Decode an 8-bit, non-interlaced PNG. Returns (width, height, pixel) with pixel(x, y) -> (r, g, b, a)."""
    data = path.read_bytes()
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        sys.exit(f"{path.name}: not a PNG file")
    pos, idat, palette, trns = 8, [], b"", b""
    while pos < len(data):
        length, kind = struct.unpack(">I4s", data[pos:pos + 8])
        body = data[pos + 8:pos + 8 + length]
        pos += 12 + length
        if kind == b"IHDR":
            width, height, depth, ctype, _, _, interlace = struct.unpack(">IIBBBBB", body)
        elif kind == b"PLTE":
            palette = body
        elif kind == b"tRNS":
            trns = body
        elif kind == b"IDAT":
            idat.append(body)
    if depth != 8 or interlace:
        sys.exit(f"{path.name}: only 8-bit, non-interlaced PNGs are supported — re-export the image")

    bpp = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}[ctype]  # bytes per pixel for each PNG colour type
    stride = width * bpp
    raw = zlib.decompress(b"".join(idat))
    rows, prev = [], bytearray(stride)
    for y in range(height):
        start = y * (stride + 1)
        filter_type, line = raw[start], bytearray(raw[start + 1:start + 1 + stride])
        if filter_type == 1:    # Sub
            for i in range(bpp, stride):
                line[i] = (line[i] + line[i - bpp]) & 255
        elif filter_type == 2:  # Up
            for i in range(stride):
                line[i] = (line[i] + prev[i]) & 255
        elif filter_type == 3:  # Average
            for i in range(stride):
                left = line[i - bpp] if i >= bpp else 0
                line[i] = (line[i] + ((left + prev[i]) >> 1)) & 255
        elif filter_type == 4:  # Paeth
            for i in range(stride):
                a = line[i - bpp] if i >= bpp else 0
                b = prev[i]
                c = prev[i - bpp] if i >= bpp else 0
                pa, pb, pc = abs(b - c), abs(a - c), abs(a + b - 2 * c)
                line[i] = (line[i] + (a if pa <= pb and pa <= pc else b if pb <= pc else c)) & 255
        rows.append(line)
        prev = line

    def pixel(x, y):
        line, i = rows[y], x * bpp
        if ctype == 6:
            return line[i], line[i + 1], line[i + 2], line[i + 3]
        if ctype == 2:
            return line[i], line[i + 1], line[i + 2], 255
        if ctype == 4:
            return line[i], line[i], line[i], line[i + 1]
        if ctype == 0:
            return line[i], line[i], line[i], 255
        p = line[i] * 3  # palette index
        return palette[p], palette[p + 1], palette[p + 2], (trns[line[i]] if line[i] < len(trns) else 255)

    return width, height, pixel


RAMP = " .:-=+*#%@"  # dark → bright
DENSE = RAMP[4:]      # colour mode: the colour carries the shading, so keep the glyphs solid


def ascii_art(path, columns, colored, crop_bottom=0.0):
    """Turn the avatar into rows of (column, char, paint) cells. Transparent areas produce no cells.
    crop_bottom trims that fraction off the bottom of the figure (e.g. 0.2 keeps head and shoulders)."""
    width, height, pixel = read_png(path)

    # Crop to the visible figure so no columns are wasted on empty margins.
    step = max(1, min(width, height) // 250)
    visible = [(x, y) for y in range(0, height, step) for x in range(0, width, step) if pixel(x, y)[3] > 32]
    if not visible:
        sys.exit(f"{path.name}: image is fully transparent")
    x0, x1 = min(x for x, _ in visible), min(width, max(x for x, _ in visible) + step)
    y0, y1 = min(y for _, y in visible), min(height, max(y for _, y in visible) + step)
    y1 -= (y1 - y0) * crop_bottom

    cell_w = (x1 - x0) / columns
    cell_h = cell_w * 2  # a glyph cell is twice as tall as it is wide
    art = []
    for row in range(max(1, round((y1 - y0) / cell_h))):
        cells = []
        for col in range(columns):
            red = green = blue = alpha = 0
            for j in range(6):
                py = min(height - 1, int(y0 + (row + (j + 0.5) / 6) * cell_h))
                for i in range(4):
                    px = min(width - 1, int(x0 + (col + (i + 0.5) / 4) * cell_w))
                    r, g, b, a = pixel(px, py)
                    red, green, blue, alpha = red + r * a, green + g * a, blue + b * a, alpha + a
            coverage = alpha / (24 * 255)
            if coverage < 0.35:
                continue
            r, g, b = red / alpha / 255, green / alpha / 255, blue / alpha / 255
            luminance = 0.2126 * r + 0.7152 * g + 0.0722 * b
            if colored:
                # Lift dark tones so they stay visible on the dark card.
                h, s, v = colorsys.rgb_to_hsv(r, g, b)
                r, g, b = colorsys.hsv_to_rgb(h, s, 0.45 + 0.55 * v)
                fill = "#%x%x%x" % (round(r * 15), round(g * 15), round(b * 15))
                char = DENSE[min(len(DENSE) - 1, int(luminance ** 0.6 * len(DENSE)))]
            else:
                fill = TEXT
                char = RAMP[min(9, int(luminance * coverage * 10))]
            if char != " ":
                cells.append((col, char, paint(fill)))
        art.append(cells)
    return art


# ── SVG building blocks ──────────────────────────────────────────────────────

def paint(fill, bold=False):
    """The tspan attributes for one text style."""
    return f'fill="{fill}"' + (' font-weight="700"' if bold else "")


def text_row(x, y, advance, size, cells, weight="normal"):
    """One line of grid text from (column, char, paint) cells. Every glyph is pinned to its own
    column, so alignment never depends on which monospace font the viewer's browser picks."""
    out, current = [], None
    for col, char, style in cells:
        if style != current:
            if current is not None:
                out.append("</tspan>")
            out.append(f"<tspan {style}>")
            current = style
        out.append(f'<tspan x="{x + (col + 0.5) * advance:.1f}">{escape(char)}</tspan>')
    if current is not None:
        out.append("</tspan>")
    return f'<text y="{y:.1f}" font-size="{size:.1f}" font-weight="{weight}">{"".join(out)}</text>'


def wrap_rich(text, width):
    """Wrap 'plain **bold** plain' to `width` columns → lines of [(column, char, is_bold), ...]."""
    lines, line, col, bold = [], [], 0, False
    for word in text.split():
        pieces = word.split("**")  # a word can switch style part-way, e.g. "**systems**."
        if col and col + 1 + sum(map(len, pieces)) > width:
            lines.append(line)
            line, col = [], 0
        elif col:
            col += 1
        for index, piece in enumerate(pieces):
            if index:
                bold = not bold
            for char in piece:
                line.append((col, char, bold))
                col += 1
    if line:
        lines.append(line)
    return lines


def attr(text):
    """Escape text for use inside a double-quoted attribute."""
    return escape(text, {'"': "&quot;"})


def svg_open(width, height, label):
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{width:.0f}" height="{height:.0f}" '
            f'viewBox="0 0 {width:.0f} {height:.0f}" role="img" aria-label="{attr(label)}">')


# ── header banner ────────────────────────────────────────────────────────────

def build_header(identity, colors):
    name, role, tagline = identity["name"], identity["role"], identity.get("tagline", "")
    width, height = 1200, 284 if tagline else 236
    name_size = min(70, 1050 / (0.6 * max(len(name), 1)))
    role_size = min(28, 1050 / (0.55 * max(len(role), 1)))
    stops = "".join(f'<stop offset="{i / max(len(colors) - 1, 1):.2f}" stop-color="{color}"/>'
                    for i, color in enumerate(colors))
    b = height  # the waves hang from the bottom edge
    out = [
        svg_open(width, height, " — ".join(filter(None, [name, role, tagline]))),
        f'<defs><linearGradient id="sky" x1="0" y1="0" x2="1" y2="0">{stops}</linearGradient></defs>',
        f'<path d="M0 0H{width}V{b - 62}C1010 {b + 14} 820 {b - 96} 560 {b - 30}S150 {b - 4} 0 {b - 70}Z" '
        f'fill="url(#sky)" opacity="0.45"/>',
        f'<path d="M0 0H{width}V{b - 40}C1040 {b - 84} 860 {b - 88} 640 {b - 48}S220 {b + 6} 0 {b - 36}Z" '
        f'fill="url(#sky)"/>',
        f'<g font-family="{SANS}" text-anchor="middle" fill="#ffffff">',
        f'<text x="{width / 2}" y="100" font-size="{name_size:.0f}" font-weight="700">{escape(name)}</text>',
        f'<text x="{width / 2}" y="146" font-size="{role_size:.0f}" font-weight="600" opacity="0.92">{escape(role)}</text>',
    ]
    if tagline:
        tagline_size = min(21, 1040 / (0.5 * len(tagline)))
        out.append(f'<text x="{width / 2}" y="184" font-size="{tagline_size:.0f}" opacity="0.85">{escape(tagline)}</text>')
    out.append("</g></svg>")
    return "\n".join(out) + "\n"


# ── intro card: ASCII portrait + written summary + contact icons ─────────────

def build_intro(identity, content):
    card, ascii_cfg = content["card"], content.get("ascii", {})
    contact = [item for item in identity["contact"] if item.get("icon")]
    art_columns = ascii_cfg.get("columns", 72)
    art = ascii_art(ROOT / content["avatar"], art_columns, ascii_cfg.get("color", True), ascii_cfg.get("crop_bottom", 0.0))

    pad, gap = 24, 30
    size, advance, leading = 14, 8.4, 20
    columns = card.get("columns", 62)
    body, strong = paint(TEXT), paint("#ffffff", bold=True)

    # Text rows of the right-hand block as (offset from its top, cells); the heading takes the first 50px.
    rows, y = [], 50
    for index, paragraph in enumerate(card["summary"]):
        y += 10 if index else 0
        for line in wrap_rich(paragraph, columns):
            rows.append((y, [(col, char, strong if bold else body) for col, char, bold in line]))
            y += leading
    connect_top = y + 14  # the "connect" block: small heading, rule, then the contact icons
    info_height = connect_top + 68 if contact else y

    art_width = 380
    art_advance = art_width / art_columns
    art_size, art_leading = art_advance / 0.6, art_advance * 2
    art_height = len(art) * art_leading
    inner = max(art_height, info_height)
    width = pad + art_width + gap + columns * advance + pad
    height = inner + 2 * pad

    out = [
        svg_open(width, height, f"ASCII portrait and summary for {identity['name']}"),
        f'<rect x="0.5" y="0.5" width="{width - 1:.0f}" height="{height - 1:.0f}" rx="12" fill="{PANEL}" stroke="{BORDER}"/>',
        f'<g font-family="{MONO}" text-anchor="middle">',
    ]

    art_top = pad + (inner - art_height) / 2
    for row, cells in enumerate(art):
        if cells:
            out.append(text_row(pad, art_top + (row + 0.78) * art_leading, art_advance, art_size, cells, "bold"))

    info_x = pad + art_width + gap
    info_top = pad + (inner - info_height) / 2
    heading_x, heading_icon, connect_icon = info_x, card.get("heading_icon", ""), card.get("connect_icon", "")
    icons = load_icons([spec for spec in [heading_icon, connect_icon] + [item["icon"] for item in contact] if spec])
    block_width = columns * advance
    if heading_icon.split("#")[0] in icons:
        out.append(icon_markup("", heading_icon, icons, info_x, info_top, 26, "h"))
        heading_x += 36
    out.append(f'<text x="{heading_x:.1f}" y="{info_top + 21:.1f}" font-size="21" font-weight="700" fill="#ffffff" '
               f'text-anchor="start">{escape(card["heading"])}</text>')
    out.append(f'<line x1="{info_x:.1f}" y1="{info_top + 37.5:.1f}" x2="{info_x + block_width:.1f}" '
               f'y2="{info_top + 37.5:.1f}" stroke="{BORDER}"/>')
    for offset, cells in rows:
        out.append(text_row(info_x, info_top + offset + 0.72 * leading, advance, size, cells))

    if contact:
        top, title_x = info_top + connect_top, info_x
        if connect_icon.split("#")[0] in icons:
            out.append(icon_markup("", connect_icon, icons, info_x, top, 20, "c"))
            title_x += 28
        out.append(f'<text x="{title_x:.1f}" y="{top + 15.5:.1f}" font-size="16" font-weight="700" fill="#ffffff" '
                   f'text-anchor="start">{escape(card.get("connect_heading", "Connect"))}</text>')
        out.append(f'<line x1="{info_x:.1f}" y1="{top + 28.5:.1f}" x2="{info_x + block_width:.1f}" '
                   f'y2="{top + 28.5:.1f}" stroke="{BORDER}"/>')
        mark, spacing = 28, 22
        for index, item in enumerate(contact):  # left-aligned under the heading
            out.append(icon_markup(item["label"], item["icon"], icons, info_x + index * (mark + spacing), top + 40, mark, f"k{index}"))

    out.append("</g></svg>")
    return "\n".join(out) + "\n"


# ── icons and tile grids (skills, tools) ─────────────────────────────────────

UNSAFE = re.compile(r'<script|<foreignObject|\son\w+\s*=|href\s*=\s*"(?!#)', re.I)


def fetch_json(url):
    request = urllib.request.Request(url, headers={"User-Agent": "profile-readme-generator"})
    for attempt in range(4):
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                return json.load(response)
        except urllib.error.HTTPError as error:
            if error.code != 429:  # anything but "slow down" is final
                print(f"  ! icon download failed ({error.code}): {url}")
                return None
            time.sleep(5 * (attempt + 1))
        except (OSError, ValueError) as error:
            print(f"  ! icon download failed ({error}): {url}")
            return None
    print(f"  ! icon download kept being rate-limited: {url}")
    return None


def read_svg_icon(path):
    """A local SVG file as an icon → {body, viewBox, attrs}, or None (with a warning) when the file
    is missing or cannot be inlined safely. Used for logos that no icon library carries."""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        print(f"  ! icon file not found: {path.name} — falling back to a text tile")
        return None
    match = re.search(r"<svg\b([^>]*)>(.*)</svg>", text, re.S)
    root, body = match.groups() if match else ("", "")
    box = re.search(r'viewBox\s*=\s*"([^"]+)"', root)
    size = [re.search(rf'\b{side}\s*=\s*"([\d.]+)', root) for side in ("width", "height")]
    view_box = box.group(1) if box else f"0 0 {size[0].group(1)} {size[1].group(1)}" if all(size) else ""
    # Editor-specific attributes (inkscape:…, serif:…) have no meaning here and would break the XML.
    body = re.sub(r'\s[\w-]+:[\w-]+\s*=\s*"[^"]*"', "", body.replace("xlink:href=", "href="))
    try:
        xml.dom.minidom.parseString(f'<svg xmlns="http://www.w3.org/2000/svg">{body}</svg>')
        usable = bool(view_box) and not UNSAFE.search(body) and "<style" not in body
    except Exception:
        usable = False
    if not usable:
        print(f"  ! {path.name} cannot be inlined safely — falling back to a text tile")
        return None
    # Presentation attributes on the root element apply to everything inside it, so carry them over.
    keep = re.finditer(r'\b(?:fill|stroke|stroke-width|fill-rule|clip-rule)\s*=\s*"[^"]*"', root)
    return {"body": body, "viewBox": view_box, "attrs": " ".join(m.group(0) for m in keep)}


def load_icons(specs):
    """Return {spec without tint: icon}. A spec is "set:name" for an Iconify icon or a path ending in
    .svg for a local file. Iconify icons not yet in assets/icons.json are fetched (one request per
    icon set) and cached, so later runs work offline."""
    cache = json.loads(ICON_CACHE.read_text(encoding="utf-8")) if ICON_CACHE.exists() else {}
    missing = {}
    for spec in specs:
        ref = spec.split("#")[0]
        if ":" in ref and ref not in cache:
            prefix, name = ref.split(":", 1)
            missing.setdefault(prefix, set()).add(name)
    for prefix, names in sorted(missing.items()):
        data = fetch_json(f"https://api.iconify.design/{prefix}.json?icons={','.join(sorted(names))}")
        if not data:
            continue
        icons, aliases = data.get("icons", {}), data.get("aliases", {})
        for name in sorted(names):
            icon = icons.get(name) or icons.get(aliases.get(name, {}).get("parent"))
            if not icon or UNSAFE.search(icon["body"]):
                print(f"  ! no usable icon for {prefix}:{name} — falling back to a text tile")
                continue
            cache[f"{prefix}:{name}"] = {
                "body": icon["body"],
                "width": icon.get("width", data.get("width", 16)),
                "height": icon.get("height", data.get("height", 16)),
            }
    if missing:
        ICON_CACHE.write_text(json.dumps(cache, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    icons = dict(cache)
    for ref in {spec.split("#")[0] for spec in specs}:
        if ref.endswith(".svg"):
            icon = read_svg_icon(ROOT / ref)
            if icon:
                icons[ref] = icon
    return icons


def scope_ids(body, prefix):
    """Prefix every id in an icon so gradients from different icons cannot collide in one SVG."""
    for ident in set(re.findall(r'\bid="([^"]+)"', body)):
        body = (body.replace(f'id="{ident}"', f'id="{prefix}{ident}"')
                    .replace(f"url(#{ident})", f"url(#{prefix}{ident})")
                    .replace(f'"#{ident}"', f'"#{prefix}{ident}"'))
    return body


def icon_markup(name, spec, icons, x, y, size, uid):
    ref, _, tint = spec.partition("#")
    icon = icons.get(ref)
    if icon:
        body = scope_ids(icon["body"], f"i{uid}-").replace("currentColor", f"#{tint}" if tint else TEXT)
        view_box = icon.get("viewBox") or f'0 0 {icon["width"]} {icon["height"]}'
        return (f'<svg x="{x:.0f}" y="{y:.0f}" width="{size}" height="{size}" viewBox="{view_box}" '
                f'{icon.get("attrs", "")}>{body}</svg>')
    # No logo available: draw a lettered badge instead.
    custom = spec and ":" not in spec and not spec.endswith(".svg")
    letters = spec if custom else "".join(word[0] for word in re.split(r"[\s\-/]+", name) if word)[:2]
    r, g, b = colorsys.hls_to_rgb((sum(map(ord, name)) * 37 % 360) / 360, 0.36, 0.42)
    return (f'<rect x="{x:.0f}" y="{y:.0f}" width="{size}" height="{size}" rx="{size / 4:.0f}" '
            f'fill="#{round(r * 255):02x}{round(g * 255):02x}{round(b * 255):02x}"/>'
            f'<text x="{x + size / 2:.0f}" y="{y + size * 0.63:.1f}" font-size="{size * 0.36:.0f}" font-weight="700" '
            f'fill="#ffffff">{escape(letters.upper())}</text>')


def slug(text):
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def wrap_label(name, limit):
    """Split a long label at the space nearest its middle; short or unbreakable labels stay on one line."""
    spaces = [i for i, char in enumerate(name) if char == " "]
    if len(name) <= limit or not spaces:
        return [name]
    cut = min(spaces, key=lambda i: abs(i - len(name) / 2))
    return [name[:cut], name[cut + 1:]]


def build_icon_row(group, per_line=10):
    """One skill category as a strip of tiles, wrapping after `per_line`. Each tile holds the icon with
    its name in small type underneath; the name sits inside the dark tile so it stays readable on
    both light and dark pages. The category name itself is a heading in the README."""
    items = list(group["items"].items())
    icons = load_icons([spec for _, spec in items])
    tile, gap, icon_size = 72, 8, 30
    columns, rows = min(per_line, len(items)), -(-len(items) // per_line)
    body = []
    for index, (name, spec) in enumerate(items):
        x, y = (index % per_line) * (tile + gap), (index // per_line) * (tile + gap)
        label = wrap_label(name, 12)
        label_size = min(10.5, (tile - 8) / (0.56 * max(map(len, label))))
        body.append(f'<rect x="{x}" y="{y}" width="{tile}" height="{tile}" rx="12" fill="{TILE}"/>')
        body.append(icon_markup(name, spec, icons, x + (tile - icon_size) / 2, y + (11 if len(label) == 1 else 7), icon_size, index))
        for line_index, line in enumerate(label):
            baseline = y + (60 if len(label) == 1 else 50 + line_index * 12)
            body.append(f'<text x="{x + tile / 2:.0f}" y="{baseline}" font-size="{label_size:.1f}" fill="{TEXT}">{escape(line)}</text>')
    return "\n".join([
        svg_open(columns * (tile + gap) - gap, rows * (tile + gap) - gap, f'{group["category"]}: {", ".join(group["items"])}'),
        f'<g font-family="{SANS}" text-anchor="middle">',
        *body,
        "</g></svg>",
    ]) + "\n"


# ── README ───────────────────────────────────────────────────────────────────

def skills_file(group):
    return f"skills-{slug(group['category'])}.svg"


def build_readme(identity, content):
    def cell(text):
        return text.replace("|", "\\|")

    card = content["card"]
    header_alt = attr(" — ".join(filter(None, [identity["name"], identity["role"], identity.get("tagline", "")])))
    # The card is an image, so its full text goes into the alt attribute for screen readers and search.
    intro_alt = attr(" ".join([card["heading"] + "."] + [paragraph.replace("**", "") for paragraph in card["summary"]]
                              + [f'{item["label"]}: {item["value"]}.' for item in identity["contact"]]))
    parts = [
        "<!-- Generated by generate.py from identity.json and content.json. Edit those files, then re-run it. -->",
        f'<p align="center">\n  <img src="assets/header.svg" width="100%" alt="{header_alt}" />\n'
        f'  <img src="assets/intro.svg" width="100%" alt="{intro_alt}" />\n</p>',
    ]
    parts.append(f'## {content.get("skills_title", "Skills & Tools")}')
    for group in content["skills"]:
        names = attr(", ".join(group["items"]))
        parts += [f'#### {group["category"]}', f'<p>\n  <img src="assets/{skills_file(group)}" alt="{names}" />\n</p>']
    parts += [
        f'## {content.get("focus_title", "Engineering Focus")}',
        "\n".join(["| Area | What I Build | Technologies |", "| --- | --- | --- |"]
                  + [f'| **{cell(row["area"])}** | {cell(row["build"])} | {cell(row["tech"])} |' for row in content["focus"]]),
    ]
    return "\n\n".join(parts) + "\n"


def main():
    identity, content = load_config()
    ASSETS.mkdir(exist_ok=True)
    outputs = {
        ASSETS / "header.svg": build_header(identity, content.get("banner", {}).get("colors", ["#06131f", "#0b3a5e", "#1e40af"])),
        ASSETS / "intro.svg": build_intro(identity, content),
        **{ASSETS / skills_file(group): build_icon_row(group) for group in content["skills"]},
        ROOT / "README.md": build_readme(identity, content),
    }
    for path, text in outputs.items():
        path.write_text(text, encoding="utf-8")
        print(f"wrote {path.relative_to(ROOT)}  ({len(text.encode('utf-8')) / 1024:.0f} KB)")


if __name__ == "__main__":
    main()
