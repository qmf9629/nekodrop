# SPDX-License-Identifier: GPL-2.0-only
"""Theme archives, hostile input rejection, persistence and actual Qt rendering."""
import io
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "dist/nekodrop/frontend"))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QByteArray, QBuffer, QIODevice, Qt
from PySide6.QtGui import QColor, QImage, QPalette, QPixmap
from PySide6.QtWidgets import QApplication
from theme_pack import MAX_JSON, read_pack
from themes import ThemeSurface, Themes, themes_home


class ThemePacks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        work = tempfile.TemporaryDirectory(prefix="nekodrop-themes-")
        self.addCleanup(work.cleanup)
        self.work = Path(work.name)
        env = patch.dict(os.environ, XDG_DATA_HOME=str(self.work / "data"))
        env.start()
        self.addCleanup(env.stop)
        self.themes = Themes(self.app)
        self.addCleanup(lambda: self.themes.apply(""))
        self.manifest = dict(schemaVersion=2, id="custom-test", name="Custom test", mode="light",
                             colors=dict(Accent="#1A2B3C", Window="#112233"),
                             geometry=dict(buttonRadius="3,4,5,6", buttonPadding="11,6"))

    def archive(self, extra=(), manifest=None):
        path = self.work / "input.nekotheme"
        with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("theme.json", json.dumps(self.manifest if manifest is None else manifest))
            for name, data in extra:
                archive.writestr(name, data)
        return path

    @staticmethod
    def png(color="#FF0000", width=16):
        image = QImage(width, 16, QImage.Format_ARGB32)
        image.fill(QColor(color))
        data = QByteArray()
        buffer = QBuffer(data)
        buffer.open(QIODevice.WriteOnly)
        image.save(buffer, "PNG")
        return bytes(data)

    def test_pack_install_render_reload_and_remove(self):
        self.manifest["art"] = dict(brandMark="asset://mark.png", devices=dict(phone="asset://mark.png"),
                                     windowBackground=dict(src="asset://mark.png", opacity=1, stretch="Fill"))
        key = self.themes.install(self.archive([("assets/mark.png", self.png())]))
        installed = themes_home() / (key + ".nekotheme")
        self.assertEqual(installed.stat().st_mode & 0o777, 0o600)
        self.assertEqual(len(list(themes_home().iterdir())), 1, "Assets must not be extracted")
        self.themes = Themes(self.app)
        self.themes.apply(key)
        self.assertEqual(self.app.palette().color(QPalette.Highlight).name(), "#1a2b3c")
        self.assertEqual(self.themes.artwork("brandMark").size().width(), 16)
        self.assertFalse(self.themes.icon("phone").isNull())
        self.assertIn("border-bottom-right-radius: 5.0px", self.app.styleSheet())
        surface = ThemeSurface(self.themes)
        surface.resize(160, 100)
        surface.show()
        self.app.processEvents()
        image = surface.grab().toImage()
        self.assertEqual(image.pixelColor(80, 50).name(), "#ff0000")
        surface.close()
        self.themes.remove(key)
        self.assertFalse(installed.exists())
        self.assertNotIn(key, self.themes.definitions)
        self.themes.apply("")
        self.assertEqual(self.app.palette(), self.themes.system_palette)

    def test_real_gradients_patterns_short_colors_and_safe_static_xaml(self):
        self.manifest["colors"].update(Window=dict(type="linear", **{"from": "#F00", "to": "#00F"}, start=[0, 0], end=[1, 0]),
                                       Halftone=dict(type="dots", color="@Accent:0.5", spacing=6, radius=1))
        overlay = b'''<ResourceDictionary xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"
                       xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml">
            <SolidColorBrush x:Key="Accent" Color="#008080"/>
            <Style x:Key="WinPrimary"><Setter Property="Foreground" Value="#ABC"/>
            <Setter Property="Padding" Value="4,5,6,7"/></Style>
        </ResourceDictionary>'''
        key = self.themes.install(self.archive([("styles.xaml", overlay)]))
        self.themes.apply(key)
        self.assertEqual(self.themes.color("Accent").name(), "#008080")
        self.assertEqual(self.themes.literal("#8ABC").alpha(), 0x88)
        self.assertIsNotNone(self.themes.brush("Window").gradient())
        self.assertFalse(self.themes.brush("Halftone").texture().isNull())
        self.assertIn("rgba(170, 187, 204, 255)", self.app.styleSheet())
        surface = ThemeSurface(self.themes)
        surface.resize(200, 80)
        image = surface.grab().toImage()
        self.assertGreater(image.pixelColor(10, 40).red(), image.pixelColor(190, 40).red())

    def test_unsafe_archives_never_publish_a_theme(self):
        link = zipfile.ZipInfo("assets/link.png")
        link.create_system = 3
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        cases = [ [("../escape", b"x")], [("assets/../../escape.png", b"x")],
                  [("/absolute.png", b"x")], [("assets\\escape.png", b"x")],
                  [("assets/dummy.svg", b"<svg/>")], [("entry.py", b"print('bad')")],
                  [("Theme.json", b"{}")], [(link, b"/etc/passwd")],
                  [("assets/huge.png", self.png(width=4097))],
                  [("styles.xaml", b'<!DOCTYPE x [<!ENTITY x "bad">]><x/>')],
                  [("styles.xaml", b'<ResourceDictionary xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"><ObjectDataProvider/></ResourceDictionary>')]]
        for extra in cases:
            with self.subTest(entry=str(extra[0][0])), self.assertRaises(ValueError):
                self.themes.install(self.archive(extra))
        self.assertFalse(themes_home().exists())

    def test_invalid_manifest_and_bounded_decompression(self):
        cases = [dict(id="blue"), dict(id="../../escape"), dict(name=[]), dict(order="first"),
                 dict(colors=dict(Accent="url(file:///etc/passwd)")),
                 dict(colors=dict(Accent="@Text", Text="@Accent")),
                 dict(colors=dict(Accent="@Text:2")), dict(geometry=dict(buttonRadius=float("inf"))),
                 dict(art=dict(brandMark="https://example.org/icon.png")), dict(schemaVersion=True)]
        for changes in cases:
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                read_pack(self.archive(manifest={**self.manifest, **changes}))
        with self.assertRaises(ValueError):
            read_pack(self.archive([("assets/bomb.png", b"A" * (4 * 1024 * 1024 + 1))]))
        path = self.work / "large.nekotheme"
        path.write_bytes(b" " * (MAX_JSON + 1))
        with self.assertRaises(ValueError):
            read_pack(path)
        with self.assertRaises(ValueError):
            self.themes.remove("comic")


if __name__ == "__main__":
    unittest.main()
