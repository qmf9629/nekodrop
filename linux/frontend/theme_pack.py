# SPDX-License-Identifier: GPL-2.0-only
"""Bounded, data-only Theme Pack v2 reader. Archives are never extracted."""
from dataclasses import dataclass, field
import io
import json
import math
from pathlib import Path, PurePosixPath
import re
import stat
import xml.etree.ElementTree as ET
import zipfile

from PySide6.QtCore import QByteArray, QBuffer, QIODevice
from PySide6.QtGui import QImageReader

MAX_JSON = 256 * 1024
MAX_PACK = 16 * 1024 * 1024
MAX_ASSET = 4 * 1024 * 1024
RESERVED = {"", "system", "auto", "default", "colourful", "blue", "indigo",
            "teal", "rose", "ink", "comic", "macos"}
IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".ico"}
REFERENCE = re.compile(r"@([A-Za-z][A-Za-z0-9_]*)(?::([0-9]*\.?[0-9]+))?\Z")
WPF = "http://schemas.microsoft.com/winfx/2006/xaml/presentation"
XAML = "http://schemas.microsoft.com/winfx/2006/xaml"


def asset_key(value):
    if not isinstance(value, str) or not value.startswith("asset://"):
        raise ValueError("Images must use asset:// paths")
    value = value[8:]
    if value.startswith("assets/"):
        value = value[7:]
    if (not re.fullmatch(r"[A-Za-z0-9_./-]+", value) or
            any(part in ("", ".", "..") for part in value.split("/"))):
        raise ValueError("Unsafe image path")
    return value


def number(value, low=0, high=96):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or not low <= value <= high:
        raise ValueError("Theme number is out of range")
    return value


def dimensions(value, limit=96):
    if isinstance(value, str):
        try:
            parts = [float(part.strip()) for part in value.split(",")]
        except ValueError as error:
            raise ValueError("Invalid theme dimensions") from error
    else:
        parts = [value]
    if len(parts) not in (1, 2, 4):
        raise ValueError("Expected one, two or four theme dimensions")
    return [number(part, high=limit) for part in parts]


def validate_brush(value, assets, depth=0):
    if depth > 12:
        raise ValueError("Theme brush nesting is too deep")
    if isinstance(value, str):
        ref = REFERENCE.fullmatch(value)
        if ref:
            if ref[2] is not None:
                number(float(ref[2]), high=1)
        elif value != "transparent" and not re.fullmatch(r"#(?:[0-9A-Fa-f]{3}|[0-9A-Fa-f]{4}|[0-9A-Fa-f]{6}|[0-9A-Fa-f]{8})", value):
            raise ValueError("Invalid theme color or reference")
        return
    if not isinstance(value, dict):
        raise ValueError("Invalid theme brush")
    kind = value.get("type")
    if kind == "image":
        validate_image(value, assets)
    elif kind == "dots":
        validate_brush(value.get("color", "@Accent"), assets, depth + 1)
        number(value.get("spacing", 6), 2, 128)
        number(value.get("radius", 1), 0.1, 64)
    elif kind in ("linear", "radial", "bands"):
        stops = value.get("stops")
        if stops is not None:
            if not isinstance(stops, list) or not 1 <= len(stops) <= 32:
                raise ValueError("Invalid theme gradient stops")
            previous = 0
            for stop in stops:
                if not isinstance(stop, dict):
                    raise ValueError("Invalid gradient stop")
                validate_brush(stop.get("color"), assets, depth + 1)
                current = number(stop.get("end" if kind == "bands" else "offset"), high=1)
                if current < previous:
                    raise ValueError("Gradient stops must be ordered")
                previous = current
        elif kind == "bands":
            raise ValueError("Bands require color stops")
        else:
            for key in ("from", "to"):
                validate_brush(value.get(key), assets, depth + 1)
        for key in ("start", "end", "center"):
            if key in value:
                point = value[key]
                if not isinstance(point, list) or len(point) != 2:
                    raise ValueError("Expected a 2D theme point")
                for coordinate in point:
                    number(coordinate, -8, 8)
    else:
        raise ValueError("Unsupported theme brush type")


def validate_image(value, assets):
    spec = value if isinstance(value, dict) else {"src": value}
    if asset_key(spec.get("src")) not in assets:
        raise ValueError("Theme image is missing from the pack")
    if spec.get("stretch", "UniformToFill") not in ("None", "Fill", "Uniform", "UniformToFill"):
        raise ValueError("Unsupported image stretch")
    number(spec.get("opacity", 1), high=1)
    if not isinstance(spec.get("tile", False), bool):
        raise ValueError("Invalid image tiling value")


def decode_image(data):
    buffer = QBuffer()
    buffer.setData(QByteArray(data))
    buffer.open(QIODevice.ReadOnly)
    reader = QImageReader(buffer)
    size = reader.size()
    if not size.isValid() or max(size.width(), size.height()) > 4096:
        raise ValueError("Theme image must be at most 4096 by 4096 pixels")
    result = reader.read()
    if result.isNull():
        raise ValueError("Invalid theme image")
    return result


def overlay_resources(data):
    """Translate static resources/setters only. No XAML object is instantiated."""
    if len(data) > 512 * 1024 or re.search(br"<!\s*(?:DOCTYPE|ENTITY)", data, re.I):
        raise ValueError("Unsafe or oversized styles.xaml")
    try:
        root = ET.fromstring(data)
    except ET.ParseError as error:
        raise ValueError("Invalid styles.xaml") from error
    if root.tag != f"{{{WPF}}}ResourceDictionary":
        raise ValueError("Expected a WPF ResourceDictionary")
    count = 0

    def check(element, depth=0):
        nonlocal count
        count += 1
        if count > 4500 or depth > 36:
            raise ValueError("styles.xaml is too complex")
        if not element.tag.startswith(f"{{{WPF}}}"):
            raise ValueError("Unsupported XAML namespace")
        # Stored templates stay data. These executable gadgets are rejected even
        # though the Linux renderer never evaluates markup extensions or types.
        if element.tag.rsplit("}", 1)[-1] in ("ObjectDataProvider", "XmlDataProvider"):
            raise ValueError("Executable XAML is not allowed")
        if any(key in element.attrib for key in (f"{{{XAML}}}Class", f"{{{XAML}}}Code")):
            raise ValueError("Executable XAML attributes are not allowed")
        for child in element:
            check(child, depth + 1)

    check(root)
    resources, styles, templates = {}, {}, False
    for element in root:
        kind = element.tag.rsplit("}", 1)[-1]
        key = element.get(f"{{{XAML}}}Key", "")
        if kind in ("Color", "SolidColorBrush", "CornerRadius", "Thickness", "FontFamily") and key:
            resources[key] = element.get("Color", (element.text or "").strip())
        elif kind == "Style" and key:
            styles[key] = {node.get("Property"): node.get("Value") for node in element
                           if node.tag == f"{{{WPF}}}Setter" and node.get("Value") is not None}
        if any(node.tag.endswith("}ControlTemplate") or node.tag.endswith("}DataTemplate") for node in element.iter()):
            templates = True
    return resources, styles, templates


@dataclass
class ThemePack:
    definition: dict
    assets: dict = field(default_factory=dict)
    fonts: dict = field(default_factory=dict)
    resources: dict = field(default_factory=dict)
    styles: dict = field(default_factory=dict)
    has_templates: bool = False
    source: Path | None = None
    raw: bytes = b""


def read_pack(path, builtin=False):
    path = Path(path)
    if not path.is_file() or path.stat().st_size > MAX_PACK:
        raise ValueError("Theme pack exceeds 16 MB")
    with path.open("rb") as stream:
        raw = stream.read(MAX_PACK + 1)
    if len(raw) > MAX_PACK:
        raise ValueError("Theme pack exceeds 16 MB")
    assets, fonts, overlay = {}, {}, None
    manifest = raw
    if raw.startswith(b"PK"):
        try:
            with zipfile.ZipFile(io.BytesIO(raw)) as archive:
                entries = archive.infolist()
                if len(entries) > 64 or sum(entry.file_size for entry in entries) > MAX_PACK:
                    raise ValueError("Theme archive exceeds its limits")
                seen = set()
                manifest = None
                for entry in entries:
                    name = entry.filename
                    parts = name.rstrip("/").split("/")
                    if (not re.fullmatch(r"[A-Za-z0-9_./-]+", name) or
                            any(part in ("", ".", "..") for part in parts) or
                            name.lower().rstrip("/") in seen or
                            stat.S_ISLNK(entry.external_attr >> 16) or entry.flag_bits & 1):
                        raise ValueError("Unsafe or duplicate theme archive entry")
                    seen.add(name.lower().rstrip("/"))
                    if entry.is_dir():
                        if parts[0] not in ("assets", "fonts"):
                            raise ValueError("Unexpected directory in theme pack")
                        continue
                    limit = MAX_JSON if name == "theme.json" else 512 * 1024 if name == "styles.xaml" else MAX_ASSET
                    if entry.file_size > limit:
                        raise ValueError("Theme entry exceeds its size limit")
                    with archive.open(entry) as stream:
                        data = stream.read(limit + 1)
                    if len(data) > limit:
                        raise ValueError("Theme entry exceeds its size limit")
                    if name == "theme.json":
                        manifest = data
                    elif name == "styles.xaml":
                        overlay = data
                    elif name.startswith("assets/") and PurePosixPath(name).suffix.lower() in IMAGE_EXTENSIONS:
                        decode_image(data)
                        assets[name[7:]] = data
                    elif name.startswith("fonts/") and PurePosixPath(name).suffix.lower() in (".ttf", ".otf"):
                        if len(parts) != 2 or data[:4] not in (b"\x00\x01\x00\x00", b"OTTO", b"true", b"ttcf"):
                            raise ValueError("Invalid theme font")
                        fonts[parts[1]] = data
                    else:
                        raise ValueError("Theme packs may only contain a manifest, XAML, images and fonts")
        except (zipfile.BadZipFile, RuntimeError, NotImplementedError) as error:
            raise ValueError("Invalid theme archive") from error
    if manifest is None or len(manifest) > MAX_JSON:
        raise ValueError("Missing or oversized theme.json")
    try:
        definition = json.loads(manifest.decode("utf-8-sig"))
    except (ValueError, UnicodeError, RecursionError) as error:
        raise ValueError("Invalid theme JSON") from error
    validate_definition(definition, assets, fonts, builtin)
    pack = ThemePack(definition, assets, fonts, source=path, raw=raw)
    if overlay:
        pack.resources, pack.styles, pack.has_templates = overlay_resources(overlay)
    return pack


def validate_definition(definition, assets, fonts, builtin=False):
    if not isinstance(definition, dict):
        raise ValueError("Expected a theme manifest object")
    key = definition.get("id")
    if not isinstance(key, str) or not (builtin and key == "" or re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,47}", key)):
        raise ValueError("Invalid theme ID")
    if not builtin and key in RESERVED:
        raise ValueError("Custom themes cannot replace built-in themes")
    if type(definition.get("schemaVersion")) is not int or definition["schemaVersion"] not in (1, 2):
        raise ValueError("Unsupported theme schema version")
    name = definition.get("name")
    if not (isinstance(name, str) and 0 < len(name) <= 256 or
            isinstance(name, dict) and name and all(isinstance(k, str) and isinstance(v, str) and 0 < len(v) <= 256 for k, v in name.items())):
        raise ValueError("Theme needs a display name")
    if definition.get("mode", "auto") not in ("auto", "light", "dark"):
        raise ValueError("Invalid theme mode")
    number(definition.get("order", 1000), -10000, 10000)
    for section in ("colors", "light", "dark"):
        colors = definition.get(section, {})
        if not isinstance(colors, dict) or len(colors) > 128:
            raise ValueError("Invalid theme colors")
        for key, value in colors.items():
            if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,63}", key):
                raise ValueError("Invalid theme token")
            validate_brush(value, assets)
    for mode in ("light", "dark"):
        colors = {**definition.get("colors", {}), **definition.get(mode, {})}
        def visit(key, seen):
            if key in seen:
                raise ValueError("Cyclic theme color reference")
            value = colors.get(key)
            if isinstance(value, str) and (ref := REFERENCE.fullmatch(value)):
                visit(ref[1], seen | {key})
        for key in colors:
            visit(key, set())
    geometry = definition.get("geometry", {})
    if not isinstance(geometry, dict):
        raise ValueError("Invalid theme geometry")
    for key, value in geometry.items():
        if key in ("cardRadius", "dialogRadius", "popupRadius", "buttonRadius", "inputRadius",
                   "segmentRadius", "menuItemRadius", "buttonBorderThickness", "buttonPadding", "cardPadding"):
            dimensions(value)
    for key in ("accent", "metrics", "chrome", "art"):
        if not isinstance(definition.get(key, {}), dict):
            raise ValueError("Invalid theme section: " + key)
    for key in ("light", "dark", "lightOn", "darkOn"):
        if key in definition.get("accent", {}):
            validate_brush(definition["accent"][key], assets)
    art = definition.get("art", {})
    for key in ("brandMark", "hubIcon", "windowBackground", "radarOverlay"):
        if key in art:
            validate_image(art[key], assets)
    devices = art.get("devices", {})
    if not isinstance(devices, dict) or len(devices) > 16:
        raise ValueError("Invalid device artwork")
    for value in devices.values():
        validate_image(value, assets)
    font = definition.get("metrics", {}).get("uiFont", "")
    if not isinstance(font, str) or len(font) > 256:
        raise ValueError("Invalid theme font name")
    if font.startswith("font://"):
        file, _, family = font[7:].partition("#")
        if file not in fonts or not family:
            raise ValueError("Theme font is missing")
