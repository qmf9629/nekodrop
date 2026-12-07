# SPDX-License-Identifier: GPL-2.0-only
"""Render portable upstream theme tokens and data-only packs with native Qt."""
import os
from pathlib import Path
import re
import tempfile

from PySide6.QtCore import QByteArray, QPointF, QRectF, Qt
from PySide6.QtGui import (QBrush, QColor, QFont, QFontDatabase, QGradient, QIcon,
                          QLinearGradient, QPainter, QPalette, QPen, QPixmap, QRadialGradient)
from PySide6.QtWidgets import QWidget

from i18n import t
from theme_pack import REFERENCE, asset_key, decode_image, dimensions, read_pack


def themes_home():
    value = Path(os.environ.get("XDG_DATA_HOME", ""))
    return (value if value.is_absolute() else Path.home() / ".local/share") / "nekodrop/themes"


def display_name(definition, language):
    names = definition.get("name", definition["id"])
    if isinstance(names, str):
        return names
    return names.get(language, names.get("zh" if language.startswith("zh") else "en", next(iter(names.values()))))


class Themes:
    def __init__(self, app):
        self.app = app
        self.system_palette = QPalette(app.palette())
        self.system_font = QFont(app.font())
        self.system_style = app.style().objectName()
        self.font_ids, self.images, self.colors, self.icons = [], {}, {}, {}
        self.current = None
        self.reload()

    def reload(self):
        self.definitions, self.packs, self.builtin_ids = {}, {}, set()
        for directory, builtin in ((Path(__file__).parent / "themes", True), (themes_home(), False)):
            for path in sorted(directory.glob("*.nekotheme")):
                if path.is_symlink():
                    continue
                try:
                    pack = read_pack(path, builtin=builtin)
                    key = pack.definition["id"]
                    if key in self.definitions:
                        continue
                    self.definitions[key], self.packs[key] = pack.definition, pack
                    if builtin:
                        self.builtin_ids.add(key)
                except (OSError, ValueError):
                    continue

    def choices(self, language):
        return [("", t("跟随系统"))] + [(key, display_name(definition, language)) for key, definition in
                sorted(self.definitions.items(), key=lambda item: (item[1].get("order", 1000), item[0])) if key]

    def install(self, path):
        pack = read_pack(path)
        folder = themes_home()
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        target = folder / (pack.definition["id"] + ".nekotheme")
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(dir=folder, prefix=".theme-", delete=False) as stream:
                temporary = Path(stream.name)
                stream.write(pack.raw)
                stream.flush()
                os.fsync(stream.fileno())
            temporary.replace(target)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
        self.reload()
        return pack.definition["id"]

    def remove(self, key):
        if key in self.builtin_ids or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,47}", key or ""):
            raise ValueError("Built-in themes cannot be removed")
        (themes_home() / (key + ".nekotheme")).unlink(missing_ok=True)
        self.reload()

    def apply(self, key):
        for font in self.font_ids:
            QFontDatabase.removeApplicationFont(font)
        self.font_ids.clear()
        self.images.clear()
        self.icons.clear()
        self.app.setFont(self.system_font)
        self.current = self.packs.get(key) if key else None
        if self.current is None:
            self.colors = {}
            self.app.setStyle(self.system_style)
            self.app.setPalette(self.system_palette)
            self.app.setStyleSheet("")
            return
        definition = self.current.definition
        mode = definition.get("mode", "auto")
        dark = mode == "dark" or mode == "auto" and self.system_palette.color(QPalette.Window).lightness() < 128
        self.colors = {"Window": "#202124" if dark else "#F7F8FA", "Text": "#F3F4F6" if dark else "#202124",
                       "Text2": "#BFC5CF" if dark else "#606773", "Card": "#2C2F35" if dark else "#FFFFFF",
                       "Border": "#555B65" if dark else "#CDD2DA"}
        self.colors.update({"Mica": "@Window", "MicaSolid": "@Window", "MicaAlt": "@Window",
                            "RadarBg": "@Window", "DialogSurface": "@Card", "DropWell": "@Card",
                            "Text3": "@Text2", "TextSecondary": "@Text2", "Frame": "@Border",
                            "CardHover": "@Card", "BorderStrong": "@Border", "CardStroke": "@Border",
                            "Divider": "@Border", "Success": "#16A34A", "Failed": "#DC2626",
                            "Sending": "@Accent", "Asking": "#D97706", "Declined": "@Text2"})
        accent = definition.get("accent", {})
        self.colors["Accent"] = accent.get("dark" if dark else "light",
                                            self.system_palette.color(QPalette.Highlight).name(QColor.HexArgb) if accent.get("system")
                                            else "#60A5FA" if dark else "#2563EB")
        self.colors["OnAccent"] = accent.get("darkOn" if dark else "lightOn", "#FFFFFF")
        self.colors.update(definition.get("colors", {}))
        self.colors.update(definition.get("dark" if dark else "light", {}))
        geometry = dict(definition.get("geometry", {}))
        for name, value in self.current.resources.items():
            if name in self.colors or name in ("AccentSubtle", "WindowOverlay", "Halftone", "Stripe"):
                if self.literal(value) is not None:
                    self.colors[name] = value
            if name in ("CardRadius", "DialogRadius", "PopupRadius", "ButtonRadius", "InputRadius", "SegmentRadius",
                        "MenuItemRadius", "ButtonPadding", "CardPadding", "ButtonBorderThickness"):
                try:
                    dimensions(value)
                    geometry[name[0].lower() + name[1:]] = value
                except ValueError:
                    pass
        palette = QPalette(self.system_palette)
        for role, token in ((QPalette.Window, "Window"), (QPalette.WindowText, "Text"), (QPalette.Base, "Card"),
                            (QPalette.AlternateBase, "Window"), (QPalette.Text, "Text"), (QPalette.Button, "Card"),
                            (QPalette.ButtonText, "Text"), (QPalette.Highlight, "Accent"), (QPalette.HighlightedText, "OnAccent"),
                            (QPalette.Link, "Accent"), (QPalette.ToolTipBase, "Card"), (QPalette.ToolTipText, "Text")):
            palette.setBrush(role, self.brush(token))
        palette.setColor(QPalette.Disabled, QPalette.Text, self.color("Text2"))
        palette.setColor(QPalette.Disabled, QPalette.ButtonText, self.color("Text2"))
        self.app.setStyle("Fusion")
        self.app.setPalette(palette)
        for data in self.current.fonts.values():
            font_id = QFontDatabase.addApplicationFontFromData(QByteArray(data))
            if font_id >= 0:
                self.font_ids.append(font_id)
        family = definition.get("metrics", {}).get("uiFont", "")
        if family.startswith("font://"):
            family = family.partition("#")[2]
        if family:
            font = QFont(self.system_font)
            font.setFamily(family)
            self.app.setFont(font)

        def radius(name, fallback):
            parts = dimensions(geometry.get(name, fallback))
            if len(parts) == 1:
                return f"border-radius: {parts[0]}px;"
            if len(parts) == 2:
                parts *= 2
            return "".join(f"border-{corner}-radius: {size}px;" for corner, size in
                           zip(("top-left", "top-right", "bottom-right", "bottom-left"), parts))

        def padding(name, fallback):
            parts = dimensions(geometry.get(name, fallback))
            parts = parts * 4 if len(parts) == 1 else parts * 2 if len(parts) == 2 else parts
            return " ".join(f"{parts[i]}px" for i in (1, 2, 3, 0))

        border = max(dimensions(geometry.get("buttonBorderThickness", 1)))
        framed = definition.get("framedCards", definition.get("base") in ("framed", "manga"))
        frame_color = self.css("Frame" if framed else "Border")
        self.app.setStyleSheet(f'''
            QLabel#muted {{ color: {self.css("Text2")}; }}
            QPushButton {{ padding: {padding("buttonPadding", "12,7")}; {radius("buttonRadius", 6)}
                           border: {border}px solid {self.css("Border")}; }}
            QPushButton:hover {{ background: {self.css("CardHover")}; }}
            QPushButton#primary {{ background: {self.css("Accent")}; color: {self.css("OnAccent")}; }}
            QPushButton:disabled {{ color: {self.css("Text2")}; }}
            QDialog {{ background: {self.css("DialogSurface")}; }}
            QLineEdit, QComboBox {{ padding: 5px; {radius("inputRadius", 5)} border: 1px solid {self.css("Border")}; }}
            QTreeWidget, QListWidget, QTextEdit, QFrame#transferCard {{ background: {self.css("Card")};
                border: {2 if framed else 1}px solid {frame_color}; {radius("cardRadius", 8)} }}
            QTreeWidget::item {{ padding: 5px; {radius("menuItemRadius", 4)} }}
            QTreeWidget::item:selected {{ background: {self.css("Accent")}; color: {self.css("OnAccent")}; }}
            QTabWidget::pane {{ border: 1px solid {self.css("Border")}; {radius("segmentRadius", 6)} }}
            QMenu {{ padding: 5px; background: {self.css("Card")}; {radius("popupRadius", 7)} border: 1px solid {self.css("Border")}; }}
            QMenu::item {{ padding: 6px 16px; {radius("menuItemRadius", 4)} }}
            QMenu::item:selected {{ background: {self.css("Accent")}; color: {self.css("OnAccent")}; }}
            QProgressBar {{ border: 1px solid {self.css("Border")}; border-radius: 4px; height: 6px; }}
            QProgressBar::chunk {{ background: {self.css("Accent")}; border-radius: 3px; }}
        ''' + self.style_setters())

    @staticmethod
    def literal(value):
        if not isinstance(value, str):
            return None
        if value == "transparent":
            return QColor(0, 0, 0, 0)
        if re.fullmatch(r"#[0-9a-fA-F]{3,4}", value):
            value = "#" + "".join(character * 2 for character in value[1:])
        if re.fullmatch(r"#(?:[0-9a-fA-F]{6}|[0-9a-fA-F]{8})", value):
            return QColor(value)
        return None

    def brush(self, value, seen=(), opacity=1):
        if isinstance(value, str) and value in self.colors:
            if value in seen or len(seen) > 24:
                return QBrush(QColor("#808080"))
            return self.brush(self.colors[value], (*seen, value), opacity)
        if isinstance(value, str) and (ref := REFERENCE.fullmatch(value)):
            return self.brush(ref[1], seen, opacity * (float(ref[2]) if ref[2] else 1))
        if (color := self.literal(value)) is not None:
            color.setAlphaF(color.alphaF() * opacity)
            return QBrush(color)
        if not isinstance(value, dict):
            return QBrush(QColor("#808080"))
        kind = value.get("type")
        if kind == "image":
            image = self.image(value.get("src"))
            if image is not None:
                pixmap = QPixmap(image.size())
                pixmap.fill(Qt.transparent)
                with QPainter(pixmap) as painter:
                    painter.setOpacity(opacity * value.get("opacity", 1))
                    painter.drawPixmap(0, 0, image)
                return QBrush(pixmap)
        if kind == "dots":
            size = max(2, round(value.get("spacing", 6)))
            pixmap = QPixmap(size, size)
            pixmap.fill(Qt.transparent)
            with QPainter(pixmap) as painter:
                painter.setRenderHint(QPainter.Antialiasing)
                painter.setPen(Qt.NoPen)
                painter.setBrush(self.brush(value.get("color", "@Accent"), seen, opacity))
                r = value.get("radius", 1)
                painter.drawEllipse(QPointF(size / 2, size / 2), r, r)
            return QBrush(pixmap)
        if kind in ("linear", "radial", "bands"):
            gradient = (QRadialGradient(QPointF(*value.get("center", [0.5, 0.5])), 0.75) if kind == "radial" else
                        QLinearGradient(QPointF(*value.get("start", [0, 0])), QPointF(*value.get("end", [1, 1]))))
            gradient.setCoordinateMode(QGradient.ObjectBoundingMode)
            stops = value.get("stops", [{"offset": 0, "color": value.get("from")}, {"offset": 1, "color": value.get("to")}])
            previous = 0
            for stop in stops:
                color = self.brush(stop["color"], seen, opacity).color()
                position = stop.get("end", stop.get("offset", 0))
                if kind == "bands":
                    gradient.setColorAt(previous, color)
                    gradient.setColorAt(max(previous, position - 0.00001), color)
                gradient.setColorAt(position, color)
                previous = position
            return QBrush(gradient)
        return QBrush(QColor("#808080"))

    def color(self, token):
        brush = self.brush(token)
        gradient = brush.gradient()
        return gradient.stops()[0][1] if gradient is not None and gradient.stops() else brush.color()

    def css(self, token):
        value = self.color(token)
        return f"rgba({value.red()}, {value.green()}, {value.blue()}, {value.alpha()})"

    def image(self, value):
        if self.current is None or value is None:
            return None
        try:
            key = asset_key(value)
        except ValueError:
            return None
        if key not in self.images and key in self.current.assets:
            self.images[key] = QPixmap.fromImage(decode_image(self.current.assets[key]))
        return self.images.get(key)

    def artwork(self, slot):
        value = self.current.definition.get("art", {}).get(slot) if self.current else None
        return self.image(value.get("src") if isinstance(value, dict) else value)

    def icon(self, kind):
        values = self.current.definition.get("art", {}).get("devices", {}) if self.current else {}
        image = self.image(values.get(kind, values.get("default")))
        if image is not None:
            return QIcon(image)
        # The fallback belongs to the app, so minimal Qt installations and
        # desktop themes without device icons still show recognizable devices.
        kind = {'computer': 'desktop', 'mac': 'desktop', 'iphone': 'phone',
                'android': 'phone', 'ipad': 'tablet'}.get(kind, kind)
        if kind not in ('desktop', 'laptop', 'phone', 'tablet'):
            kind = 'default'
        if kind not in self.icons:
            icon = QIcon()
            for mode, role in ((QIcon.Normal, QPalette.Text), (QIcon.Selected, QPalette.HighlightedText),
                               (QIcon.Disabled, QPalette.PlaceholderText)):
                for size in (48, 96):
                    pixmap = QPixmap(size, size)
                    pixmap.fill(Qt.transparent)
                    with QPainter(pixmap) as painter:
                        painter.setRenderHint(QPainter.Antialiasing)
                        painter.scale(size / 48, size / 48)
                        painter.setPen(QPen(self.app.palette().color(role), 2.2, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
                        if kind == 'desktop':
                            painter.drawRoundedRect(QRectF(5, 7, 38, 26), 3, 3)
                            painter.drawLine(24, 33, 24, 41); painter.drawLine(16, 41, 32, 41)
                        elif kind == 'laptop':
                            painter.drawRoundedRect(QRectF(9, 7, 30, 25), 2, 2)
                            painter.drawPolygon([QPointF(9, 32), QPointF(3, 39), QPointF(45, 39), QPointF(39, 32)])
                            painter.drawLine(19, 36, 29, 36)
                        elif kind in ('phone', 'tablet'):
                            left, width = (14, 20) if kind == 'phone' else (9, 30)
                            painter.drawRoundedRect(QRectF(left, 4, width, 40), 4, 4)
                            painter.drawLine(21, 9, 27, 9); painter.drawPoint(24, 39)
                        else:
                            painter.drawRoundedRect(QRectF(7, 11, 34, 26), 4, 4)
                            painter.drawLine(15, 19, 33, 19); painter.drawLine(15, 25, 26, 25)
                    icon.addPixmap(pixmap, mode)
            self.icons[kind] = icon
        return self.icons[kind]

    def style_setters(self):
        selectors = {"WinButton": "QPushButton", "WinPrimary": "QPushButton#primary", "WinTextBox": "QLineEdit",
                     "WinCombo": "QComboBox", "WinContextMenu": "QMenu", "WinMenuItem": "QMenu::item",
                     "WinCard": "QFrame#transferCard", "WinToggle": "QCheckBox"}
        output = []
        for style, setters in self.current.styles.items():
            if style not in selectors:
                continue
            declarations = []
            for name, value in setters.items():
                ref = re.fullmatch(r"\{(?:DynamicResource|StaticResource) ([A-Za-z0-9_]+)\}", value)
                value = ref[1] if ref else value
                if name in ("Background", "Foreground", "BorderBrush") and (value in self.colors or self.literal(value) is not None):
                    prop = {"Background": "background-color", "Foreground": "color", "BorderBrush": "border-color"}[name]
                    declarations.append(f"{prop}: {self.css(value)};")
                if name in ("Padding", "BorderThickness", "FontSize"):
                    try:
                        parts = dimensions(value)
                        if name == "Padding":
                            parts = parts * 4 if len(parts) == 1 else parts * 2 if len(parts) == 2 else parts
                            declarations.append("padding: " + " ".join(f"{parts[i]}px" for i in (1, 2, 3, 0)) + ";")
                        elif name == "FontSize" and 6 <= parts[0] <= 72:
                            declarations.append(f"font-size: {parts[0]}px;")
                        elif name == "BorderThickness":
                            declarations.append(f"border-width: {max(parts)}px;")
                    except ValueError:
                        pass
            output.append(selectors[style] + " { " + " ".join(declarations) + " }")
        return "\n".join(output)


class ThemeSurface(QWidget):
    def __init__(self, themes, parent=None):
        super().__init__(parent)
        self.themes = themes

    def paintEvent(self, event):
        theme = self.themes
        painter = QPainter(self)
        painter.fillRect(self.rect(), theme.brush("Window") if theme.current else self.palette().brush(QPalette.Window))
        if theme.current:
            spec = theme.current.definition.get("art", {}).get("windowBackground")
            if spec:
                spec = spec if isinstance(spec, dict) else {"src": spec}
                image = theme.image(spec["src"])
                if image is not None:
                    painter.setOpacity(spec.get("opacity", 1))
                    painter.setRenderHint(QPainter.SmoothPixmapTransform)
                    if spec.get("tile", False):
                        painter.drawTiledPixmap(self.rect(), image)
                    else:
                        stretch = spec.get("stretch", "UniformToFill")
                        target = QRectF(self.rect())
                        if stretch in ("None", "Uniform", "UniformToFill"):
                            size = image.size() if stretch == "None" else image.size().scaled(
                                self.size(), Qt.KeepAspectRatio if stretch == "Uniform" else Qt.KeepAspectRatioByExpanding)
                            target = QRectF(0, 0, size.width(), size.height())
                            target.moveCenter(QRectF(self.rect()).center())
                        painter.drawPixmap(target, image, QRectF(image.rect()))
            if theme.current.definition.get("skinStep"):
                painter.setOpacity(1)
                painter.fillRect(0, 0, self.width(), 5, theme.brush("Stripe"))
        painter.end()
