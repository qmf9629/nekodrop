# Linux 移植

上游：[zheznanohana/nekodrop](https://github.com/zheznanohana/nekodrop)。开发仓库：[qmf9629/nekodrop](https://github.com/qmf9629/nekodrop)，分支 `linux-port`。所有修改和 PR 均提交到这个 fork。

这是可构建、可运行的原生 Linux 开发版本，**尚未达到完整功能对等或经过实机收发认证**。Windows 驱动、Wintun、WPF 均不在 Linux 执行路径上。桌面使用 Qt，协议后台使用 .NET 8，蓝牙使用 BlueZ，AWDL 使用 Linux 内核网卡驱动、nl80211、libpcap 和修补后的 OWL。

## 已接入的功能与验证边界

| 部分 | Linux 实现 | 验证范围 |
| --- | --- | --- |
| 桌面 | 原生 Qt 窗口、文件选择、多设备发送、拖放、网页链接、确认接收、取消、进度、历史、托盘、协议开关、语言、主题配色、自启动 | 使用真实后台的无显示启动与渲染，设置对话框及 GIO 实际入口启动；实际桌面托盘仍需验证 |
| 规则中继 | 复用上游规则格式及设备匹配，在 AirDrop/MTA/LocalSend 之间转发已确认接收的文件 | 真实 LocalSend 接收及 HTTP 转发，目标拒收、离线、规则关闭、同名来源不匹配；跨手机协议仍需实机验证 |
| AirDrop | 同一个固定版本引擎和上游补丁；Linux IPv6 接口发现、XDG 身份路径、BlueZ Apple 广播、导入身份目录 | 引擎测试和本机 IPv6/TLS 文件传输；未验证 Apple 实机 |
| AWDL | 固定 OWL 版本，上游接收安全修复；独立 systemd 无线服务 | Linux 编译和 OWL 的 52 项测试；未启动本机无线服务 |
| LocalSend v2 | 直接编译上游 C# 协议文件；Linux 设备标识、私钥权限、原子文件发布 | 真实 HTTPS 接收、HTTP 发送、文件内容校验，以及上游取消/异常测试 |
| MTA v2 | 直接编译上游 C# 协议，蓝牙通过 D-Bus/Bleak 转接到 BlueZ；保留 HTTPS/WSS、密钥协商、ZIP 流式收发 | 原有收包/取消/并发发布测试；本机 BlueZ GATT 广播、扫描与退出；未验证安卓实机 |
| 小米互传 | 直接复用 QR 接收、Lyra、KCP、mDNS、同账号认证；Qt 登录二维码入口 | 上游协议、身份、密码学、二维码、下载和 MD5 自检；未验证手机 |
| Quick Share | 原有独立 Python 协议进程，LAN 发现和收发 | 包含模拟传输的协议进程自检；Linux 蓝牙发现/RFCOMM/热点升级尚未接入 |
| 华为分享 | 原有独立 anDrop 协议进程；修复 POSIX 排他发布和 XDG 身份路径 | 进程和本地传输适配自检；未验证华为实机 |

当前开发机是 CachyOS x86_64、`iwlwifi`。**Windows 支持列表不能用于推断 Linux 网卡支持**：Linux 必须由当前内核驱动支持监听和注入。上游 Windows 用户态固件的双 MAC 并发能力还没有移植，因此此版本不承诺“Wi-Fi 上网与 AWDL 同时工作”。

## 构建

需要 Git、Python 3.11+（含 venv/pip）、.NET 8 SDK、C/C++ 编译器、CMake 3.25+、libev、libpcap、libnl3（含 generic-netlink/route 开发文件）、OpenSSL。桌面运行需要 Qt 所需的系统 X11/Wayland 库。蓝牙需要运行中的 BlueZ 和有权限访问系统 D-Bus 的桌面会话。

Ubuntu 24.04 的原生依赖：

```bash
sudo apt install build-essential cmake git python3-venv libev-dev libpcap-dev \
  libnl-3-dev libnl-genl-3-dev libnl-route-3-dev openssl bluez iw iproute2 \
  network-manager libegl1 libopengl0 libxcb-cursor0 libxkbcommon-x11-0
```

Arch/CachyOS 的原生依赖为 `base-devel cmake git python python-pip libev libpcap libnl openssl bluez bluez-utils iw iproute2 networkmanager`，另需合适的 .NET 8 SDK。构建不会自行修改系统包、网卡、路由或防火墙。

进入仓库后：

```bash
bash scripts/build-linux.sh
./dist/nekodrop/nekodrop
```

构建自动在 `.venv/` 安装固定版本的 Python 依赖，在 `third_party/` 获取固定提交的协议依赖，然后生成 `dist/nekodrop/`。不需要 Windows SDK、WDK 或 Wine。可执行后台包含 .NET 运行时。Python/Qt 依赖由虚拟环境提供，目录不是独立于系统 Python 的 AppImage。

如果 .NET SDK 在自定义目录：

```bash
NEKODROP_DOTNET=/absolute/path/to/dotnet bash scripts/build-linux.sh
```

当前工作目录中的 SDK 位于 `.tools/dotnet/dotnet`，构建脚本也会自动检测它。新环境可按照 [.NET 官方安装说明](https://learn.microsoft.com/dotnet/core/install/linux)安装 8.0 SDK。CMake 可由系统包或 `.venv/bin/python -m pip install 'cmake>=3.25,<4'` 提供。

`--skip-radio` 只构建桌面和协议，适合先使用 LAN 互传；`--no-python-deps` 复用已经装好的 Python 依赖。脚本根据本机架构生成 `linux-x64` 或 `linux-arm64`，不进行交叉编译。

## 先使用 LAN 协议

首次仅启用 AirDrop，其他协议在窗口下方打开。未启动无线服务时，AirDrop 显示等待连接；LocalSend 等 LAN 协议可以独立使用。要与 LocalSend 客户端互传，启用 LocalSend，保持双方处于同一局域网并允许 UDP/TCP 53317。Quick Share 使用 TCP 53318 和 mDNS；华为分享使用 UDP 5684 和协商的数据连接。程序不会自动调整防火墙。

后台保留上游的逐行 JSON 命令接口，适合无界面使用：

```bash
./dist/nekodrop/nekodrop --headless
```

stdin 输入一条命令一行，stdout 输出一条事件一行，日志在 stderr。例如：

```json
{"do":"set","settings":{"LocalSendOn":true}}
{"do":"look","on":true}
{"do":"send","id":"transfer-1","peer":"ls:<peer fingerprint>","files":["/absolute/path/file.txt"]}
{"do":"answer","id":"<asked event id>","accept":true}
{"do":"cancel","id":"transfer-1","peer":"ls:<peer fingerprint>"}
{"do":"quit"}
```

接收默认需要明确确认。设备名由对方自行提供，不能当作可信身份。程序只接受普通文件；文件夹应先打包。Quick Share、MTA、华为分享和小米互传的实机互通仍属实验性。

关闭“允许发现与接收”后，AirDrop、LocalSend 和 MTA 停止接收，仍可发送；Quick Share、华为和小米模块则整体暂停，再次打开会恢复之前选择的协议。

## 启动 AirDrop 无线服务

先做只读检查：

```bash
./dist/nekodrop/nekodrop --doctor
```

桌面和协议后台始终以普通用户运行。只有设置监听接口和运行 OWL 的小型无线服务需要 root。安装服务文件：

```bash
sudo bash scripts/install-linux.sh --system-radio
```

服务没有默认启用，也不会自动选择或接管无线网卡。根据 `--doctor` 列出的接口，编辑 `/etc/nekodrop/radio.conf`：

```ini
# dedicated：选择一块未连接 Wi-Fi 的网卡。
# on-demand：临时断开这块网卡的 Wi-Fi，停止后恢复 NetworkManager 连接。
NEKODROP_MODE=on-demand
NEKODROP_CHANNEL=149
```

例如使用 `wlan0`：

```bash
sudo systemctl start nekodrop-awdl@wlan0
journalctl -u nekodrop-awdl@wlan0 -f
```

可选频道为 6、44、149，仍受国家/地区无线监管和驱动支持约束。服务创建自己拥有的 `ndmon0` 监听接口，OWL 创建 `awdl0` TAP 接口和 IPv6 链路。**on-demand 会暂停这块网卡的 Wi-Fi**，因此首次调试适合使用有线网络。

停止并恢复：

```bash
sudo systemctl stop nekodrop-awdl@wlan0
```

服务在 `/run/nekodrop/radio-state.json` 记录恢复状态。普通退出、启动失败、systemd 的 `ExecStopPost` 都执行恢复；仅删除带有自身标记的监听接口。异常断电后的系统重启会重新交给 NetworkManager；若恢复状态仍存在，可在无线服务停止后运行：

```bash
sudo /usr/bin/python3 /usr/lib/nekodrop/radio.py --restore
```

本次开发会话被宿主设置了 `no_new_privs`，`sudo` 无法获得 root；因此没有改变当前 `wlan0` 的模式和连接，没有对 Apple 设备作实机成功声明。

## 安装桌面入口与数据位置

```bash
bash scripts/install-linux.sh --user
```

桌面程序安装到 `${XDG_DATA_HOME:-~/.local/share}/nekodrop/app/`，命令入口为 `~/.local/bin/nekodrop`，应用菜单入口遵循 freedesktop 规范。再次打开程序会把文件交给当前实例。系统支持托盘时，关闭窗口保留后台，托盘菜单中的“退出”结束所有协议进程；没有托盘时关闭窗口会退出。

| 内容 | 位置 |
| --- | --- |
| 设置 | `${XDG_CONFIG_HOME:-~/.config}/nekodrop/settings.json` |
| 历史、LocalSend/小米/华为身份 | `${XDG_DATA_HOME:-~/.local/share}/nekodrop/` |
| AirDrop 自签名身份 | `${XDG_DATA_HOME:-~/.local/share}/nekodrop/airdrop/keys/` |
| 默认接收目录 | `~/Downloads/nekodrop/`，可在设置修改 |
| 桌面实例锁/套接字 | `$XDG_RUNTIME_DIR/nekodrop/`，缺省使用 `~/.cache/nekodrop/` |

配置和私钥使用用户专属权限。Linux 不创建 `:Zone.Identifier` 旁文件。接收文件使用 Linux 排他的原子发布，已有文件、同名目录及同时到达的同名文件均保留。

### 桌面设置

设置中的“语言”支持上游的九种语言和跟随系统。共享文案读取上游语言包；Linux 专有文案目前提供简体中文和英文，其他语言缺少文案时回退为英文。语言切换即时生效，不重启协议进程。

“主题”提供跟随 Linux 系统和八个上游内置主题的配色、部分圆角参数。Qt 直接读取 .nekotheme JSON 色彩数据；WPF 的 XAML 样式、图案、标题栏和毛玻璃效果尚未移植。“登录后启动”在用户配置目录的 autostart/ 下创建 io.github.qmf9629.nekodrop.desktop（遵守 XDG_CONFIG_HOME），以 --background 启动普通用户桌面程序；没有系统托盘时显示窗口。取消勾选会删除该入口。

### 规则中继

主窗口的“中继规则”可选择已发现设备和本次运行中接收过文件的来源，添加“来源 → 目标”规则。每个来源只有一个目标；再次添加替换旧规则。支持 AirDrop、MTA、LocalSend。AirDrop/MTA 复用上游按设备名匹配的约定，名称来自对方，不能当作可信身份；LocalSend 使用协议设备 ID，不能用别名替代。

中继遵守普通的接收确认设置，不因规则匹配而绕过确认。接收完整文件后再发送到唯一匹配且在线的目标；目标离线、名称有歧义、拒收、发送失败或中途关闭规则时，报告原因并保留文件。此版本在转发成功后也保留本机副本，不自动删除。网页链接不参与规则转发，Quick Share、华为和小米尚不支持规则中继。

无界面接口通过 set 保存相同的上游规则格式，例如：

~~~json
{"do":"set","settings":{"RelayOn":true,"RelayRules":[{"From":"localsend\nls:source-fingerprint\nSource","To":"localsend\nls:target-fingerprint\nTarget"}]}}
~~~

relay 事件报告 sending、sent、declined、failed、cancelled 或 kept。转发使用普通 send 事件更新进度和历史。

## 验证

```bash
bash scripts/test-linux.sh
```

验证包含共享 C# 协议自检、实际 LocalSend 双向传输、两个 AirDrop 进程之间的 IPv6/TLS 回环传输、文件内容比对、接收路径处理、原子并发发布、取消/失败清理、BlueZ 模块加载、OWL 测试、Qt 无显示启动和渲染。所有接收文件及配置都使用临时目录。无线硬件和真实手机验收与这些测试分开记录。

新增桌面验收覆盖语言/主题即时切换、用户设备名不被翻译、设置对话框保存、规则对话框保存、自启动入口真实执行（含空格、引号、百分号、反斜线、美元符号路径）。中继验收用真实 LocalSend HTTPS 接收并向 HTTP 接收端转发，检查内容及本机副本；测试均使用临时 XDG 目录，不修改用户自启动。

CI 在 Ubuntu x86_64/arm64 上构建并上传开发产物。CI 无无线网卡，不能代替 Apple/Android 互通验收。`dist/nekodrop/sources.json` 记录所用依赖提交；源代码和许可证保留在仓库及固定版本的上游中。

## 距离完整移植的剩余工作

- 以 root 启动无线服务，验证 Intel 本机监听/注入、与 iPhone/Mac 双向 AirDrop、失败后 Wi-Fi 恢复及长时间运行；随后建立 Linux 网卡实测矩阵。
- 验证 BlueZ MTA GATT 的真实手机握手与双向收发；验证小米同账号、华为和 LAN Quick Share。
- 接入 Linux Quick Share 蓝牙/RFCOMM 与热点升级。
- 完善规则中继的跨协议手机实测；移植第三方插件沙箱/商店、完整主题视觉、全局快捷键、拖动浮窗、Apple ID 交互式登录，以及剩余桌面集成和 Linux 专有文案翻译。
- 验证 Wi-Fi 与 AWDL 并发方案。现有 stock Linux 驱动路径不能直接等同于 Windows 双 MAC 固件后端。
- 完善发行版打包及 Wayland/X11、桌面托盘、休眠恢复的实机验收。

这些项目没有用占位实现冒充已支持功能；本分支定位为完整移植工作的第一阶段。
