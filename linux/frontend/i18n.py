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
    "Clash TUN 联动": ("Clash TUN switching", "store.item.clash"),
    "启用 Clash TUN 联动": ("Enable Clash TUN switching", None),
    "控制器 UNIX 套接字": ("Controller UNIX socket", None),
    "代理核心程序": ("Proxy core executable", None),
    "控制器令牌（可选）": ("Controller token (optional)", None),
    "通过本机 UNIX 控制器跟随物理网络接口；关闭联动或退出时恢复原设置。需要在代理中配置 external-controller-unix。":
        ("Follow the physical network interface through a local UNIX controller and restore the previous setting when disabled or closed. Configure external-controller-unix in your proxy.", None),
    "Clash 联动无法启动。": ("Clash integration could not start.", None),
    "Clash 已跟随网络接口：{0}": ("Clash is following network interface: {0}", None),
    "Clash 已恢复原网络接口。": ("Clash restored its previous network interface.", None),
    "Clash 正在等待本机控制器。": ("Clash is waiting for its local controller.", None),
    "Clash 原接口恢复未完成，请重新连接控制器后重试。": ("Clash interface restoration is pending. Reconnect the controller and retry.", None),
    "接收确认": ("Receive confirmation", None),
    "自动接收 Apple 联系人": ("Automatically accept Apple contacts", None),
    "自动接收所有设备": ("Automatically accept everyone", None),
    "按名称和型号免确认": ("Accept matching name and model without asking", None),
    "型号": ("Model", None),
    "添加设备": ("Add device", None),
    "移除设备": ("Remove device", None),
    "接收 HEIC 后另存 JPEG 副本": ("Save a JPEG copy of received HEIC photos", "set.convertHeic"),
    "自动复制收到的 AirDrop 文本": ("Automatically copy received AirDrop text", "set.copyText"),
    "复制文件或图片": ("Copy file or image", None),
    "复制文本": ("Copy text", None),
    "已复制到剪贴板": ("Copied to clipboard", None),
    "已保存 JPEG 副本：{0}": ("Saved JPEG copy: {0}", None),
    "JPEG 副本未生成，原始照片已保留：{0}": ("JPEG copy unavailable; original photo kept: {0}", None),
    "网格": ("Grid", "store.item.view.grid"),
    "Finder 风格布局": ("Finder-style layout", "store.item.finder"),
    "尚未安装插件。可从文件安装，或打开商店查看可用项目。": ("No plugins installed. Install from a file or browse the store.", None),
    "自动刷新 Apple 身份和联系人": ("Automatically refresh Apple identity and contacts", None),
    "Apple ID 需要重新登录。": ("Sign in to Apple ID again.", None),
    "Apple 身份自动刷新暂未完成，稍后重试。": ("Apple identity refresh did not complete; retry later.", None),
    "搜索历史": ("Search history", None),
    "时间": ("Time", None),
    "结果": ("Result", None),
    "打开文件": ("Open file", None),
    "显示文件夹": ("Show folder", None),
    "导出历史": ("Export history", None),
    "清除历史": ("Clear history", None),
    "仅清除传输记录，保留文件？": ("Clear transfer records and keep the files?", None),
    "列表": ("List", None),
    "雷达": ("Radar", None),
    "设备视图": ("Device view", None),
    "自动": ("Automatic", None),
    "台式电脑": ("Desktop", None),
    "笔记本电脑": ("Laptop", None),
    "本机图标": ("This computer’s icon", None),
    "显示传输速度": ("Show transfer speed", None),
    "兼容格式（JPEG / H.264）": ("Compatible format (JPEG / H.264)", None),
    "原始格式（HEIC / HEVC）": ("Original format (HEIC / HEVC)", None),
    "AirDrop 媒体格式": ("AirDrop media format", None),
    "此来源目前没有可用的插件或主题。": ("This source currently has no available plugins or themes.", None),
    "插件与商店": ("Plugins and store", None),
    "从文件安装": ("Install from file", None),
    "启用": ("Enable", None),
    "停用": ("Disable", None),
    "插件设置": ("Plugin settings", None),
    "卸载插件": ("Uninstall plugin", None),
    "插件数据文件夹": ("Plugin data folder", None),
    "已安装": ("Installed", None),
    "添加来源": ("Add source", None),
    "刷新商店": ("Refresh store", None),
    "移除选中来源": ("Remove selected source", None),
    "安装选中项目": ("Install selected item", None),
    "商店": ("Store", None),
    "正在处理…": ("Working…", None),
    "已启用": ("Enabled", None),
    "已停用": ("Disabled", None),
    "已审核": ("Reviewed", None),
    "未审核": ("Not reviewed", None),
    "安装后默认停用，可在此页面启用。": ("Installed plugins start disabled. Enable them on this page.", None),
    "安装插件": ("Install plugin", None),
    "安装完成": ("Installation complete", None),
    "卸载该插件？插件数据和设置会保留。": ("Uninstall this plugin? Its data and settings will be kept.", None),
    "卸载完成": ("Uninstall complete", None),
    "设置已保存": ("Settings saved", None),
    "来源应为 GitHub 的 owner/repo。": ("Enter a GitHub source as owner/repo.", None),
    "正在读取商店…": ("Loading store…", None),
    "插件": ("Plugin", None),
    "商店已更新": ("Store updated", None),
    "正在取消…": ("Cancelling…", None),
    "局域网通信": ("LAN communication", None),
    "互联网访问": ("Internet access", None),
    "读取选中的发送文件、发现局域网设备": ("Read selected files and discover LAN devices", None),
    "逐次确认后接收文件、局域网通信": ("Receive confirmed files and communicate on the LAN", None),
    "桌面通知": ("Desktop notifications", None),
    "逐次确认后打开网页": ("Open web pages after confirmation", None),
    "写入剪贴板": ("Write to the clipboard", None),
    "插件已写入剪贴板：{0}": ("Plugin wrote to the clipboard: {0}", None),
    "插件请求打开网页": ("Plugin requests to open a web page", None),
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
    "登录 Apple ID": ("Sign in to Apple ID", None), "密码": ("Password", None),
    "验证码": ("Verification code", None), "登录": ("Sign in", None),
    "提交验证码": ("Submit code", None), "刷新 Apple 身份": ("Refresh Apple identity", None),
    "同步 iCloud 联系人": ("Sync iCloud contacts", None),
    "登录通过本机原生组件直接连接 Apple。首次使用需从 Apple 下载约 136 MiB 组件；会话加密保存在桌面密钥环中。":
        ("Native components connect directly to Apple. First use downloads about 136 MiB from Apple; sessions are encrypted using the desktop keyring.", None),
    "此版本未包含原生 Apple ID 登录组件，请重新构建完整版本。":
        ("This build lacks native Apple ID components. Rebuild the complete distribution.", None),
    "请输入 Apple ID 和密码。": ("Enter your Apple ID and password.", None),
    "正在连接 Apple…": ("Connecting to Apple…", None), "正在验证…": ("Verifying…", None),
    "请在 iPhone 上查看验证码并输入。": ("Enter the verification code shown on your iPhone.", None),
    "Apple 身份已更新。": ("Apple identity updated.", None),
    "Apple 身份文件尚未就绪，请稍后刷新。": ("Apple identity files are not ready yet. Refresh later.", None),
    "Apple 已接受登录，正在等待 AirDrop 凭据；稍后点击刷新 Apple 身份。":
        ("Apple accepted the sign-in. AirDrop credentials are pending; refresh the Apple identity later.", None),
    "Apple ID 操作失败": ("Apple ID operation failed", None),
    "导入主题": ("Import theme", None), "删除主题": ("Remove theme", None),
    "主题文件夹": ("Themes folder", None), "主题兼容性": ("Theme compatibility", None),
    "无法导入主题": ("Could not import theme", None),
    "安装并使用这个主题？": ("Install and use this theme?", None),
    "删除选中的自定义主题？": ("Remove the selected custom theme?", None),
    "颜色、图片、字体和静态样式已导入；此包中的 WPF 控件模板尚未转换为 Qt。":
        ("Colors, artwork, fonts and static styles were imported. This pack's WPF control templates have not been converted to Qt.", None),
    "登录后启动": ("Start when I sign in", None),
    "从剪贴板添加": ("Paste items", None),
    "启用全局快捷键": ("Enable global shortcut", None),
    "无法注册全局快捷键": ("Could not register global shortcut", None),
    "全局快捷键：{0}": ("Global shortcut: {0}", None),
    "浮动投递窗口": ("Floating drop window", None),
    "拖放文件或网页链接到这里": ("Drop files or web links here", None),
    "投递后在主窗口选择接收设备": ("Choose recipients in the main window after dropping", None),
    "将发送到 {0} 个默认设备": ("Send to {0} default device(s)", None),
    "默认设备（右键设备设置）": ("Default devices (right-click a device to set)", None),
    "清除默认设备": ("Clear default devices", None),
    "设为默认设备": ("Set as default device", None),
    "取消默认设备": ("Remove default device", None),
    "默认设备存在同名冲突；请选择设备后手动发送。": ("Default device name is ambiguous; select the device and send manually.", None),
    "正在查找默认设备，最多等待 12 秒…": ("Looking for default devices for up to 12 seconds…", None),
    "部分默认设备不在线；文件保留在待发送列表。": ("Some default devices are offline; items remain in the send list.", None),
    "允许 Quick Share 临时切换 Wi-Fi 以加速传输": ("Allow Quick Share to temporarily switch Wi-Fi for faster transfers", None),
    "可能暂时断开当前 Wi-Fi；传输结束后恢复。关闭时仍可通过蓝牙和局域网传输。":
        ("May disconnect Wi-Fi temporarily and restore it after transfer. Bluetooth and LAN transfers remain available when off.", None),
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
            for prop in ("text", "windowTitle", "toolTip", "placeholderText"):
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
