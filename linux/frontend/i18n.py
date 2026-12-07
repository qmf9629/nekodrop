# SPDX-License-Identifier: GPL-2.0-only
"""Linux strings with the upstream language packs as the shared vocabulary."""
import json
from pathlib import Path

from PySide6.QtCore import QLocale, QLibraryInfo, QTranslator
from PySide6.QtGui import QAction
from PySide6.QtWidgets import QAbstractButton, QApplication, QLabel, QTabWidget, QTreeWidget, QWidget

LANGUAGES = {"auto": "System / 系统", "zh": "简体中文", "en": "English",
             "zh-Hant": "繁體中文", "fr": "Français", "es": "Español",
             "ko": "한국어", "ja": "日本語", "ru": "Русский", "uk": "Українська"}

# source: (English fallback, optional key in app/client/Locales/*.json)
STRINGS = {
    "取消": ("Cancel", "set.cancel"), "设置": ("Settings", "set.heading"),
    "接收": ("Accept", "accept"), "拒绝": ("Decline", "decline"),
    "打开 nekodrop": ("Open nekodrop", "tray.open"), "退出": ("Quit", "tray.quit"),
    "设备名称": ("Device name", "set.name"), "接收文件夹": ("Save received files to", "set.folder"),
    "每次接收前询问我": ("Ask before receiving", "set.ask"),
    "nekodrop 设置": ("nekodrop settings", "set.title"),
    "清空": ("Clear", "send.clear"), "已拒绝": ("Declined", "send.declined"),
    "已取消": ("Cancelled", "send.cancelled"), "发送完成": ("Sent", "send.sent"),
    "失败": ("Failed", "hist.sendFailed"), "接收中": ("Receiving…", "req.receiving"),
    "等待你确认接收": ("Waiting for you", "req.waiting"),
    "小米互传": ("Xiaomi Share", "mx.tag"), "华为分享": ("Huawei Share", "hw.tag"),
    "安卓互传 · MTA": ("Android Share · MTA", None),
    "与身边的设备分享文件": ("Share files with nearby devices", None),
    "允许发现与接收": ("Allow discovery and receiving", None),
    "关闭后停止接收；Quick Share、华为与小米模块会暂停，重新打开可恢复。":
        ("Turn off to stop receiving and pause Quick Share, Huawei and Xiaomi. Turn on to resume.", None),
    "附近的设备": ("Nearby devices", None), "设备": ("Device", None), "协议": ("Protocol", None),
    "打开对方的分享页面，设备会出现在这里。": ("Open sharing on the other device to find it here.", None),
    "待发送的文件 · 也可以拖放到窗口": ("Files to send · or drop them onto this window", None),
    "添加文件": ("Add files", None), "添加链接": ("Add link", None),
    "发送到选中的设备": ("Send to selected devices", None), "分享": ("Share", None),
    "传输": ("Transfers", None), "历史": ("History", "hist.heading"), "日志": ("Logs", None),
    "正在连接…": ("Connecting…", None), "打开接收文件夹": ("Open receive folder", None),
    "等待连接…": ("Waiting for a connection…", None),
    "等待对方接收": ("Waiting for acceptance", None), "发送中": ("Sending", None),
    "已保存": ("Saved", None), "传输中断": ("Transfer interrupted", None),
    "后台启动失败：{0}": ("Backend could not start: {0}", None),
    "无效的后台事件：{0}": ("Invalid backend event: {0}", None),
    "已启动 · 在下方选择要使用的协议": ("Ready · choose protocols below", None),
    "未知设备": ("Unknown device", "dev.someone"), "文件": ("File", None),
    "{0} 想发送 {1} 个项目": ("{0} wants to send {1} item(s)", None),
    "收到文件请求": ("Incoming file request", None), "文件传输": ("File transfer", None),
    "配对码：{0}": ("Pairing code: {0}", None), "接收完成": ("Receive complete", None),
    "文件已保存到接收文件夹": ("Files saved to your receive folder", None),
    "操作失败": ("Operation failed", None),
    "AirDrop 无线连接已就绪": ("AirDrop wireless connection is ready", None),
    "AirDrop 正在等待无线服务；其他协议可独立使用。":
        ("AirDrop is waiting for the radio service; other protocols can work independently.", None),
    "使用小米账号扫码登录": ("Sign in with a Xiaomi QR code", None),
    "请用小米手机扫描；只有同账号设备能使用 Lyra 互传。":
        ("Scan with your Xiaomi phone. Lyra requires devices on the same account.", None),
    "小米账号已登录": ("Signed in to Xiaomi", None), "小米互传配对": ("Pair Xiaomi Share", None),
    "安装 qrcode 以显示配对二维码。": ("Install qrcode to display the pairing code.", None),
    "请先启用小米互传并连接局域网。": ("Enable Xiaomi Share and connect to your LAN first.", None),
    "准备接收…": ("Preparing to receive…", None),
    "请选择普通文件；文件夹请先打包。": ("Choose regular files; archive folders before sending.", None),
    "选择要分享的文件": ("Choose files to share", None), "分享链接": ("Share a link", None),
    "网页链接（http / https）": ("Web link (http / https)", None),
    "选择要发送的项目和接收设备。": ("Select items and receiving devices.", None),
    "发送给 {0}": ("Sending to {0}", None), "选择…": ("Browse…", None),
    "AWDL 接口": ("AWDL interface", None), "Apple 身份目录": ("Apple identity folder", None),
    "AirDrop 接收范围": ("AirDrop receiving", None),
    "小米账号扫码登录": ("Xiaomi QR sign-in", None), "显示小米配对二维码": ("Show Xiaomi pairing QR", None),
    "AirDrop 需要启动 AWDL 系统服务。无线接口、频道及恢复方法见 Linux 使用文档。":
        ("AirDrop needs the AWDL system service. See the Linux guide for radio setup and recovery.", None),
    "后台已停止（{0}）；请查看日志。": ("Backend stopped ({0}); see Logs.", None),
    "语言": ("Language", "set.language"), "主题": ("Theme", None),
    "跟随系统": ("Follow system", None),
    "登录后启动": ("Start when I sign in", None),
    "无法更新自启动：{0}": ("Could not update autostart: {0}", None),
    "中继规则": ("Relay rules", "relay.title"), "启用规则中继": ("Enable relay rules", None),
    "中继：{0}": ("Relay: {0}", None),
    "确认接收后，按规则转发文件；始终保留本机副本。AirDrop 和 MTA 按设备名匹配，LocalSend 按设备 ID 匹配。":
        ("Forward accepted files by rule and always keep local copies. AirDrop and MTA match device names; LocalSend matches device IDs.", None),
    "来自设备": ("From device", "relay.from"), "转发到设备": ("Forward to device", "relay.to"),
    "添加规则": ("Add rule", "relay.add"), "删除规则": ("Remove rule", "relay.remove"),
    "请先发现目标设备，或让来源设备发送一次文件。":
        ("Discover the destination first, or receive a file from the source device.", None),
    "请选择不同的来源和目标设备。": ("Choose different source and destination devices.", "relay.samePair"),
}


class Localizer:
    def __init__(self):
        self.code = "en"
        self.pack = {}
        self.qt_translator = None

    def use(self, choice):
        code = choice if choice in LANGUAGES else "auto"
        if code == "auto":
            locale = QLocale.system().name().replace("_", "-")
            code = "zh-Hant" if locale.startswith(("zh-TW", "zh-HK", "zh-MO", "zh-Hant")) else locale.split("-")[0]
        self.code = code if code in LANGUAGES and code != "auto" else "en"
        try:
            self.pack = json.loads((Path(__file__).parent / "locales" / f"{self.code}.json").read_text())
        except (OSError, ValueError):
            self.pack = {}
        app = QApplication.instance()
        if app is not None:
            if self.qt_translator is not None:
                app.removeTranslator(self.qt_translator)
            self.qt_translator = QTranslator(app)
            qt_locale = {"zh": "zh_CN", "zh-Hant": "zh_TW"}.get(self.code, self.code)
            if self.qt_translator.load("qtbase_" + qt_locale, QLibraryInfo.path(QLibraryInfo.TranslationsPath)):
                app.installTranslator(self.qt_translator)

    def text(self, source, *args):
        english, key = STRINGS.get(source, (source, None))
        value = source if self.code == "zh" else self.pack.get(key, english) if key else english
        return value.format(*args) if args else value

    def widgets(self, root):
        # Remember only known static labels: peer names, paths and logs stay intact.
        for obj in [root, *root.findChildren(QAction), *root.findChildren(QWidget)]:
            if obj.property("i18n_skip"):
                continue
            for prop in ("text", "windowTitle", "toolTip"):
                if prop == "text" and not isinstance(obj, (QAction, QAbstractButton, QLabel)):
                    continue
                value = obj.property(prop)
                source = obj.property("i18n_" + prop)
                if source is None and isinstance(value, str) and value in STRINGS:
                    source = value
                    obj.setProperty("i18n_" + prop, source)
                if source is not None:
                    obj.setProperty(prop, self.text(source))
            if isinstance(obj, QTabWidget):
                for i in range(obj.count()):
                    name = "i18n_tab_" + str(i)
                    source = obj.property(name) or obj.tabText(i)
                    obj.setProperty(name, source)
                    obj.setTabText(i, self.text(source))
            if isinstance(obj, QTreeWidget):
                header = obj.headerItem()
                for i in range(obj.columnCount()):
                    source = header.data(i, 256) or header.text(i)
                    header.setData(i, 256, source)
                    header.setText(i, self.text(source))


localizer = Localizer()
t = localizer.text
