# SPDX-License-Identifier: GPL-2.0-only
"""Map upstream JSON colour/geometry tokens to Qt, without loading WPF code."""
import json
from pathlib import Path
import re

from PySide6.QtGui import QColor, QPalette

from i18n import t


class Themes:
    def __init__(self, app):
        self.app = app
        self.system_palette = QPalette(app.palette())
        self.system_style = app.style().objectName()
        self.definitions = {}
        for path in sorted((Path(__file__).parent / "themes").glob("*.nekotheme")):
            try:
                definition = json.loads(path.read_text())
                self.definitions[definition["id"]] = definition
            except (OSError, ValueError, KeyError, TypeError):
                continue

    def choices(self, language):
        values = [("", t("跟随系统"))]
        for key, definition in sorted(self.definitions.items(), key=lambda item: item[1].get("order", 1000)):
            if key:
                names = definition.get("name", {})
                values.append((key, names.get(language, names.get("en", key))))
        return values

    def apply(self, key):
        definition = self.definitions.get(key, {}) if key else {}
        if not definition:
            self.app.setStyle(self.system_style)
            self.app.setPalette(self.system_palette)
            self.app.setStyleSheet("")
            return
        mode = definition.get("mode", "auto")
        dark = mode == "dark" or mode == "auto" and self.system_palette.color(QPalette.Window).lightness() < 128
        colors = dict(definition.get("colors", {}))
        colors.update(definition.get("dark" if dark else "light", {}))
        accent = definition.get("accent", {})
        colors.setdefault("Accent", accent.get("dark" if dark else "light", "#60A5FA" if dark else "#2563EB"))
        colors.setdefault("OnAccent", accent.get("darkOn" if dark else "lightOn", "#FFFFFF"))
        defaults = {"Window": "#202124" if dark else "#F7F8FA",
                    "Text": "#F3F4F6" if dark else "#202124",
                    "Text2": "#BFC5CF" if dark else "#606773",
                    "Card": "#2C2F35" if dark else "#FFFFFF",
                    "Border": "#555B65" if dark else "#CDD2DA"}

        def color(name, seen=()):
            if name in seen:
                return QColor(defaults.get(name, "#808080"))
            value = colors.get(name, defaults.get(name, "#808080"))
            if isinstance(value, str) and value.startswith("@"):
                reference, _, opacity = value[1:].partition(":")
                result = color(reference, (*seen, name))
                if opacity:
                    try:
                        result.setAlphaF(max(0, min(1, float(opacity))))
                    except ValueError:
                        pass
                return result
            if isinstance(value, str) and re.fullmatch(r"#[0-9a-fA-F]{6}([0-9a-fA-F]{2})?", value):
                return QColor(value)  # Both Qt and WPF use #AARRGGBB.
            return QColor(defaults.get(name, "#808080"))

        palette = QPalette(self.system_palette)
        for role, token in ((QPalette.Window, "Window"), (QPalette.WindowText, "Text"),
                            (QPalette.Base, "Card"), (QPalette.AlternateBase, "Window"),
                            (QPalette.Text, "Text"), (QPalette.Button, "Card"),
                            (QPalette.ButtonText, "Text"), (QPalette.Highlight, "Accent"),
                            (QPalette.HighlightedText, "OnAccent"), (QPalette.Link, "Accent"),
                            (QPalette.ToolTipBase, "Card"), (QPalette.ToolTipText, "Text")):
            palette.setColor(role, color(token))
        palette.setColor(QPalette.Disabled, QPalette.Text, color("Text2"))
        palette.setColor(QPalette.Disabled, QPalette.ButtonText, color("Text2"))
        self.app.setStyle("Fusion")
        self.app.setPalette(palette)
        geometry = definition.get("geometry", {})
        radius = geometry.get("buttonRadius", 6)
        if not isinstance(radius, (int, float)):
            radius = 6
        radius = max(0, min(24, radius))

        def css(token):
            value = color(token)
            return f"rgba({value.red()}, {value.green()}, {value.blue()}, {value.alpha()})"

        self.app.setStyleSheet(f'''
            QLabel#muted {{ color: {css("Text2")}; }}
            QPushButton {{ padding: 7px 12px; border-radius: {radius}px;
                           border: 1px solid {css("Border")}; }}
            QPushButton#primary {{ background: {css("Accent")}; color: {css("OnAccent")}; }}
            QPushButton:disabled {{ color: {css("Text2")}; }}
            QProgressBar {{ border: 1px solid {css("Border")}; border-radius: 4px; height: 6px; }}
            QProgressBar::chunk {{ background: {css("Accent")}; border-radius: 3px; }}
        ''')
