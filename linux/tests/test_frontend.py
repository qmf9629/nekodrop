# SPDX-License-Identifier: GPL-2.0-only
"""Exercise the shipped Qt desktop with the real protocol backend offscreen."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[2]
DIST = REPO / "dist/nekodrop"
sys.path.insert(0, str(DIST / "frontend"))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QTimer, Qt
from PySide6.QtGui import QImage, QPalette
from PySide6.QtWidgets import QApplication, QCheckBox, QComboBox, QDialogButtonBox, QLineEdit, QListWidget, QPushButton

import app as frontend
import desktop
import plugins as plugin_ui
from i18n import LANGUAGES, localizer, t
from themes import Themes
from desktop_widgets import default_target, match_defaults
from apple_id import IdentityRefresh
from history import HistoryStore, paths as history_paths


class DesktopIntegration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.application = QApplication.instance() or QApplication([])
        cls.application.setQuitOnLastWindowClosed(False)

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="nekodrop-desktop-")
        self.addCleanup(temporary.cleanup)
        self.work = Path(temporary.name)
        env = patch.dict(os.environ, XDG_CONFIG_HOME=str(self.work / "config"),
                         XDG_DATA_HOME=str(self.work / "data"), XDG_RUNTIME_DIR=str(self.work))
        env.start()
        self.addCleanup(env.stop)
        localizer.use("zh")
        self.palette = QPalette(self.application.palette())
        self.addCleanup(self.restore_appearance)

    def restore_appearance(self):
        self.application.setStyleSheet("")
        self.application.setPalette(self.palette)

    def until(self, predicate):
        deadline = time.monotonic() + 10
        while not predicate():
            self.application.processEvents()
            if time.monotonic() >= deadline:
                self.fail("Qt/backend operation did not complete")
            time.sleep(0.01)

    def window(self):
        window = frontend.Window(DIST / "nekodrop-backend", smoke=True)
        self.addCleanup(window.shutdown)
        self.until(lambda: bool(window.settings))
        return window

    def test_live_language_and_theme_settings_preserve_peer_names_and_worker(self):
        window = self.window()
        window.handle_event({"event": "peer", "protocol": "mta2", "id": "mta:test", "name": "设置"})
        window.configure({"Language": "en", "Theme": "teal"})
        self.until(lambda: window.settings.get("Theme") == "teal")
        self.assertEqual(window.tabs.tabText(0), "Share")
        self.assertEqual(window.devices.headerItem().text(0), "Device")
        self.assertEqual(window.history.search.placeholderText(), 'Search history')
        self.assertEqual(window.peers["mta:test"].text(0), "设置")
        self.assertEqual(window.peers["mta:test"].text(1), "Android Share · MTA")
        self.assertEqual(self.application.palette().color(QPalette.Highlight).name(), "#0f766e")
        pid = window.backend.processId()
        window.configure({"Language": "zh", "Theme": "ink"})
        self.until(lambda: window.settings.get("Theme") == "ink")
        self.assertEqual(window.tabs.tabText(0), "分享")
        self.assertEqual(window.status.text(), "已启动 · 在下方选择要使用的协议")
        self.assertEqual(window.peers["mta:test"].text(0), "设置")
        self.assertEqual(self.application.palette().color(QPalette.Window).name(), "#fafafa")
        self.assertEqual(window.backend.processId(), pid)
        saved = json.loads((self.work / "config/nekodrop/settings.json").read_text())
        self.assertEqual((saved["Language"], saved["Theme"]), ("zh", "ink"))

    def test_clash_settings_save_without_enabling_the_host_controller(self):
        window = self.window()
        def save_dialog():
            dialog = self.application.activeModalWidget()
            fields = dialog.findChildren(QLineEdit)
            fields[0].setText(str(self.work / 'controller.sock'))
            fields[1].setText(sys.executable)
            dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.Save).click()
        QTimer.singleShot(30, save_dialog)
        window.clash.settings(window)
        stored = window.clash.load()
        self.assertFalse(stored['enabled'])
        self.assertEqual(stored['socket'], str(self.work / 'controller.sock'))
        self.assertEqual(window.clash.process.processId(), 0)

    def test_plugin_manager_requires_consent_and_installs_disabled(self):
        from package import pack, data_home
        os.environ["NEKODROP_BACKEND"] = str(DIST / "nekodrop-backend")
        file = pack(REPO / "docs/plugins/folder-drop", self.work / "sample.nekoplugin")
        window = self.window()
        manager = plugin_ui.PluginsDialog(window)
        self.addCleanup(manager.reject)
        manager.show()
        with patch.object(manager, "confirm", return_value=False):
            manager.import_file(str(file))
            self.until(lambda: manager.task is None)
        target = data_home() / "plugin-packages/org.nekodrop.sample.folder-drop"
        self.assertFalse(target.exists())
        with patch.object(manager, "confirm", return_value=True):
            manager.import_file(str(file))
            self.until(lambda: target.is_dir() and manager.task is None)
        self.assertEqual(manager.list.count(), 1)
        self.assertEqual(window.settings.get("PluginsOn"), [])
        manager.source.setText("https://github.com/example/test.git")
        manager.add_repository()
        self.until(lambda: window.settings.get("StoreSources") == ["example/test"])
        manager.grab().save(str(self.work / "plugins.png"))
        self.assertGreater((self.work / "plugins.png").stat().st_size, 1000)
        manager.sources.setCurrentRow(0)
        manager.remove_repository()
        self.until(lambda: window.settings.get("StoreSources") == [])

    def test_plugin_calls_cannot_impersonate_another_protocol(self):
        window = self.window()
        QApplication.clipboard().setText("unchanged")
        event = dict(event="plugin_call", protocol="airdrop", plugin="example.test",
                     call="clipboard", seq=1, args={"text": "plugin fixture"})
        window.handle_event(event)
        self.assertEqual(QApplication.clipboard().text(), "unchanged")
        event["protocol"] = "plugin:example.test"
        window.handle_event(event)
        self.assertEqual(QApplication.clipboard().text(), "plugin fixture")

    def test_radar_selection_drop_media_and_speed_settings(self):
        window = self.window()
        for index in range(42):
            window.handle_event(dict(event="peer", protocol="localsend", id="ls:" + str(index), name="Peer " + str(index)))
        window.configure(dict(DeviceView="radar", HubIcon="laptop", MediaFormat="original", ShowTransferSpeed=False))
        self.until(lambda: window.settings.get("DeviceView") == "radar" and len(window.radar.nodes) == 42)
        self.assertEqual(window.device_stack.currentWidget(), window.radar)
        window.radar.nodes["ls:2"].setSelected(True)
        self.assertTrue(window.peers["ls:2"].isSelected())
        file = self.work / "selected.txt"
        file.write_text("radar drop fixture")
        with patch.object(window, "post") as post:
            window.drop_on_peer("ls:2", [file.as_uri()])
            command = post.call_args.args[0]
            self.assertEqual(command["peer"], "ls:2")
            self.assertEqual(command["files"], [str(file)])
        self.assertFalse(window.transfers[command["id"]].speed_enabled)
        window.handle_event(dict(event="send", protocol="localsend", id=command["id"], state="sent"))
        self.assertEqual(window.history.store.entries[-1]["files"], [str(file)])
        self.assertEqual(window.settings["MediaFormat"], "original")
        window.tabs.setCurrentIndex(0)
        window.grab().save(str(DIST / "linux-radar-smoke.png"))

    def test_finder_grid_keeps_selection_across_views_and_sidebar_navigation(self):
        window = self.window()
        for index in range(14):
            window.handle_event(dict(event='peer', protocol='localsend', id='ls:' + str(index), name='Fixture ' + str(index), kind='phone'))
        window.configure(dict(DeviceView='grid', FinderLook=True))
        self.until(lambda: window.settings.get('FinderLook') and len(window.grid.nodes) == 14)
        self.assertEqual(window.device_stack.currentWidget(), window.grid)
        self.assertTrue(window.sidebar.isVisible())
        self.assertFalse(window.tabs.tabBar().isVisible())
        window.grid.nodes['ls:3'].setSelected(True)
        self.assertTrue(window.peers['ls:3'].isSelected())
        self.assertTrue(window.radar.nodes['ls:3'].isSelected())
        window.sidebar.setCurrentRow(2)
        self.assertEqual(window.tabs.currentIndex(), 2)
        window.tabs.setCurrentIndex(0)
        window.grab().save(str(DIST / 'linux-finder-smoke.png'))
        window.configure(dict(DeviceView='radar', FinderLook=False))
        self.until(lambda: not window.settings.get('FinderLook'))
        self.assertTrue(window.tabs.tabBar().isVisible())
        self.assertTrue(window.radar.nodes['ls:3'].isSelected())

    def test_received_text_clipboard_is_opt_in_and_file_copy_has_native_urls(self):
        window = self.window()
        file = self.work / 'text.txt'; file.write_text('AirDrop note fixture')
        event = dict(event='stored', protocol='airdrop', id='text', folder=str(self.work), names=[file.name])
        QApplication.clipboard().setText('unchanged')
        window.handle_event(event)
        self.assertEqual(QApplication.clipboard().text(), 'unchanged')
        window.configure(dict(AutoCopyReceivedText=True))
        self.until(lambda: window.settings.get('AutoCopyReceivedText'))
        window.handle_event(dict(event, id='copy'))
        self.until(lambda: QApplication.clipboard().text() == 'AirDrop note fixture')
        window.media.copy([file])
        self.assertEqual(QApplication.clipboard().mimeData().urls()[0].toLocalFile(), str(file))
        image_file = self.work / 'picture.png'
        image = QImage(24, 16, QImage.Format_RGB32); image.fill(Qt.red); image.save(str(image_file))
        window.media.copy([image_file])
        self.until(lambda: QApplication.clipboard().mimeData().hasImage())
        self.assertEqual(QApplication.clipboard().image().pixelColor(5, 5).name(), '#ff0000')
        self.assertEqual(QApplication.clipboard().mimeData().urls()[0].toLocalFile(), str(image_file))
        window.handle_event(dict(event, protocol='localsend', id='picture', names=[image_file.name]))
        window.history.table.setCurrentItem(window.history.table.topLevelItem(0))
        window.tabs.setCurrentIndex(2)
        self.until(lambda: not window.history.actions.image.pixmap().isNull())
        window.grab().save(str(DIST / 'linux-history-smoke.png'))
        QApplication.clipboard().clear()

    def test_media_shutdown_kills_decoder_and_removes_private_staging(self):
        window = self.window()
        photo = self.work / 'cancel.heic'; photo.write_bytes(b'not yet decoded')
        window.media.convert([photo])
        self.assertEqual(len(list(self.work.glob('.nekodrop-photo-*'))), 1)
        window.media.stop()
        self.assertEqual(list(self.work.glob('.nekodrop-photo-*')), [])
        self.assertEqual(photo.read_bytes(), b'not yet decoded')

    def test_airdrop_declined_or_expired_request_leaves_no_busy_transfer(self):
        window = self.window()
        for index, how in enumerate(('declined', 'expired', 'left')):
            key = 'request-' + str(index)
            window.handle_event(dict(event='asked', protocol='airdrop', id=key, sender='iPhone', files=[]))
            self.assertTrue(window.transfers[key].cancel.isEnabled())
            window.handle_event(dict(event='answered', protocol='airdrop', id=key, how=how))
            self.assertFalse(window.transfers[key].cancel.isEnabled())
            self.assertEqual(window.history.store.entries[-1]['reason'], how)

    def test_history_filters_secrets_bounds_records_and_safe_open_paths(self):
        path = self.work / "history.jsonl"
        file = self.work / "saved/file.txt"
        file.parent.mkdir(); file.write_text("keep")
        store = HistoryStore(path)
        store.add(dict(event="stored", names=["file.txt"], folder=str(file.parent), password="private", pin="1234"))
        self.assertNotIn("private", path.read_text())
        self.assertNotIn("1234", path.read_text())
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(history_paths(store.entries[0]), [file])
        outside = self.work / "outside"
        outside.write_text("do not open")
        (file.parent / "link").symlink_to(outside)
        self.assertEqual(history_paths(dict(event="stored", names=["../outside", "link"], folder=str(file.parent))), [])
        with path.open("a") as output: output.write("bad JSON\n")
        self.assertEqual(len(HistoryStore(path).entries), 1)
        self.assertEqual(file.read_text(), "keep")
        huge = dict(event="stored", names=["文" * 4096] * 1000, folder=str(file.parent))
        for _ in range(25): store.add(huge)
        self.assertLessEqual(path.stat().st_size, 4 * 1024 * 1024)
        self.assertEqual(len(HistoryStore(path).entries), len(store.entries))

    def test_identity_refresh_only_runs_for_selected_managed_login(self):
        refresh = IdentityRefresh(DIST / "runtime/appleid")
        self.addCleanup(refresh.stop)
        identity = self.work / ("data/nekodrop/appleid/" + "a" * 32 + "/identity")
        refresh.apply(dict(AirDropOn=True, AppleIdentity=str(identity), AppleRefresh=True))
        self.assertTrue(refresh.timer.isActive())
        self.assertEqual(refresh.timer.interval(), 120000)
        with patch.object(refresh, "start") as start:
            refresh.tick()
            start.assert_called_once_with("refresh")
        self.assertEqual(refresh.timer.interval(), 12 * 60 * 60 * 1000)
        refresh.apply(dict(AirDropOn=True, AppleIdentity=str(self.work / "imported"), AppleRefresh=True))
        self.assertFalse(refresh.timer.isActive())
        refresh.apply(dict(AirDropOn=True, AppleIdentity=str(identity), AppleRefresh=False))
        self.assertFalse(refresh.timer.isActive())
        refresh.reauth_profile = refresh.profile
        refresh.apply(dict(AirDropOn=True, AppleIdentity=str(identity), AppleRefresh=True))
        self.assertFalse(refresh.timer.isActive(), "settings events must not restart an expired login")
        refresh.renewed(str(identity))
        refresh.apply(dict(AirDropOn=True, AppleIdentity=str(identity), AppleRefresh=True))
        self.assertTrue(refresh.timer.isActive())

    def test_settings_dialog_saves_language_theme_and_login_entry(self):
        window = self.window()
        callback_errors = []

        def save():
            try:
                dialog = self.application.activeModalWidget()
                combos = dialog.findChildren(QComboBox)
                language = next(combo for combo in combos if combo.findData("fr") >= 0)
                theme = next(combo for combo in combos if combo.findData("comic") >= 0)
                language.setCurrentIndex(language.findData("fr"))
                theme.setCurrentIndex(theme.findData("comic"))
                startup = next(check for check in dialog.findChildren(QCheckBox) if check.text() == t("登录后启动"))
                startup.setChecked(True)
                buttons = dialog.findChild(QDialogButtonBox)
                buttons.button(QDialogButtonBox.Save).click()
            except Exception as error:
                callback_errors.append(error)
                self.application.activeModalWidget().reject()

        QTimer.singleShot(0, save)
        window.show_settings()
        self.assertEqual(callback_errors, [])
        self.until(lambda: window.settings.get("Language") == "fr")
        self.assertTrue(desktop.autostart_enabled())
        self.assertEqual(window.settings["Theme"], "comic")
        self.assertIn("Paramètres", [button.text() for button in window.findChildren(QPushButton)])
        self.assertIn("--background", desktop.autostart_path().read_text())

    def test_relay_dialog_saves_upstream_rules_without_translating_user_input(self):
        window = self.window()
        window.configure({"DeviceName": "设置", "Language": "en"})
        self.until(lambda: window.settings.get("Language") == "en")
        window.handle_event({"event": "peer", "protocol": "localsend", "id": "ls:source", "name": "Source"})
        window.handle_event({"event": "peer", "protocol": "localsend", "id": "ls:target", "name": "Target"})
        errors = []

        def save():
            try:
                dialog = self.application.activeModalWidget()
                source, target = dialog.findChildren(QComboBox)
                source.setCurrentIndex(0)
                target.setCurrentIndex(1)
                dialog.findChild(QCheckBox).setChecked(True)
                next(button for button in dialog.findChildren(QPushButton) if button.text() == t("添加规则")).click()
                self.assertEqual(dialog.findChild(QListWidget).count(), 1)
                dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.Save).click()
            except Exception as error:
                errors.append(error)
                self.application.activeModalWidget().reject()

        QTimer.singleShot(0, save)
        window.show_relay()
        self.assertEqual(errors, [])
        self.until(lambda: window.settings.get("RelayOn"))
        self.assertEqual(window.settings["RelayRules"], [{"From": "localsend\nls:source\nSource",
                                                        "To": "localsend\nls:target\nTarget"}])
        entry = QLineEdit("设置")
        localizer.widgets(entry)
        self.assertEqual(entry.text(), "设置")

    def test_shared_language_packs_and_all_builtin_theme_palettes(self):
        themes = Themes(self.application)
        for code in LANGUAGES:
            localizer.use(code)
            self.assertTrue(t("取消"))
            self.assertEqual(t("发送给 {0}", "{device}" ).count("{device}"), 1)
        localizer.use("fr")
        self.assertEqual(t("取消"), "Annuler")
        localizer.use("not-a-language")
        self.assertIn(localizer.code, LANGUAGES)
        for key in themes.definitions:
            themes.apply(key)
            self.assertTrue(self.application.palette().color(QPalette.Text).isValid())
        themes.apply("missing-theme")
        self.assertEqual(self.application.palette(), themes.system_palette)

    def test_drop_window_waits_for_default_device_and_does_not_send_twice(self):
        window = self.window()
        target = default_target("localsend", "ls:stable", "Receiver")
        window.configure({"DefaultDevices": [target], "DragFloatWindow": True})
        self.until(lambda: window.settings.get("DragFloatWindow"))
        self.assertTrue(window.drop_window.isVisible())
        payload = self.work / "猫.txt"
        payload.write_text("Linux drop window fixture")
        from PySide6.QtCore import QUrl
        with patch.object(window, "post") as post:
            window.drop_items([QUrl.fromLocalFile(str(payload)).toString()])
            self.assertIsNotNone(window.pending_drop)
            window.handle_event(dict(event="peer", protocol="localsend", id="ls:stable", name="Renamed receiver"))
            window.handle_event(dict(event="peer", protocol="localsend", id="ls:stable", name="Renamed again"))
            sends = [call.args[0] for call in post.call_args_list if call.args[0].get("do") == "send"]
            self.assertEqual(len(sends), 1)
            self.assertEqual((sends[0]["peer"], sends[0]["files"]), ("ls:stable", [str(payload)]))
            self.assertIsNone(window.pending_drop)

    def test_default_name_collision_never_auto_sends_and_clipboard_adds_items(self):
        target = default_target("quickshare", "qs:unused", "Phone")
        resolved, waiting, ambiguous = match_defaults([target], [("qs:one", "Phone", "quickshare"), ("qs:two", "phone", "quickshare")])
        self.assertEqual((resolved, waiting, ambiguous), ([], [], [target]))
        window = self.window()
        window.configure({"DefaultDevices": [target]})
        self.until(lambda: bool(window.settings.get("DefaultDevices")))
        for peer in ("qs:one", "qs:two"):
            window.handle_event(dict(event="peer", protocol="quickshare", id=peer, name="Phone"))
        self.application.clipboard().setText("https://example.org/linux")
        window.paste_items()
        self.assertEqual(window.files.item(0).text(), "https://example.org/linux")
        with patch.object(window, "post") as post:
            window.drop_items(["https://example.org/linux"])
            self.assertFalse(any(c.args[0].get("do") == "send" for c in post.call_args_list))
            self.assertIsNone(window.pending_drop)
        self.assertEqual(window.status.text(), t("默认设备存在同名冲突；请选择设备后手动发送。"))


class AutostartIntegration(unittest.TestCase):
    def test_login_entry_launches_literal_special_path_and_can_be_disabled(self):
        if not shutil.which("gio"):
            self.skipTest("GIO is not installed")
        with tempfile.TemporaryDirectory(prefix="nekodrop-autostart-") as work:
            root = Path(work)
            launcher = root / ('space " quote $dollar %percent back\\slash ' + chr(96)) / "nekodrop"
            launcher.parent.mkdir()
            output = root / "argv.json"
            launcher.write_text('#!' + sys.executable + '\nimport json,sys\n'
                                f'open({str(output)!r}, "w").write(json.dumps(sys.argv[1:]))\n')
            launcher.chmod(0o700)
            with patch.dict(os.environ, XDG_CONFIG_HOME=str(root / "config")):
                self.assertFalse(desktop.autostart_enabled())
                desktop.set_autostart(True, launcher)
                self.assertTrue(desktop.autostart_enabled())
                entry = desktop.autostart_path()
                if shutil.which("desktop-file-validate"):
                    subprocess.run(["desktop-file-validate", str(entry)], check=True, capture_output=True)
                subprocess.run(["gio", "launch", str(entry)], check=True, capture_output=True)
                deadline = time.monotonic() + 5
                while not output.exists() and time.monotonic() < deadline:
                    time.sleep(0.01)
                self.assertEqual(json.loads(output.read_text()), ["--background"])
                self.assertEqual(entry.stat().st_mode & 0o777, 0o600)
                # The installed application menu uses the same quoting plus %F.
                menu = root / "menu.desktop"
                menu.write_text(desktop.desktop_entry(launcher))
                payload = root / "file with space.txt"
                payload.write_text("fixture")
                output.unlink()
                subprocess.run(["gio", "launch", str(menu), str(payload)], check=True, capture_output=True)
                deadline = time.monotonic() + 5
                while not output.exists() and time.monotonic() < deadline:
                    time.sleep(0.01)
                self.assertEqual(json.loads(output.read_text()), [str(payload)])
                desktop.set_autostart(False, launcher)
                self.assertFalse(desktop.autostart_enabled())
                self.assertFalse(entry.exists())


if __name__ == "__main__":
    unittest.main()
