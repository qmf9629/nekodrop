# Linux 移植

上游：[zheznanohana/nekodrop](https://github.com/zheznanohana/nekodrop)。开发仓库：[qmf9629/nekodrop](https://github.com/qmf9629/nekodrop)，分支 `linux-port`。所有修改和 PR 均提交到这个 fork。

这是可构建、可运行的原生 Linux 开发版本，**尚未达到完整功能对等**；已通过的实机组合逐项记录在 [Linux 实机验收](LINUX-HARDWARE-TESTS.md)。Windows 驱动、Wintun、WPF 均不在 Linux 执行路径上。桌面使用 Qt，协议后台使用 .NET 8，蓝牙使用 BlueZ，AWDL 使用 Linux 内核网卡驱动、nl80211、libpcap 和修补后的 OWL。

Intel AX201/iwlmvm 的 active-monitor 实验、构建记录与安装/回滚脚本见 [Linux Intel active-monitor 实验](LINUX-IWLMVM-ACTIVE-MONITOR.md)。实验模块只覆盖 CachyOS 7.3.8 的独立 updates 目录；ACK 和 iPhone 收发仍待实机验证。

## 已接入的功能与验证边界

| 部分 | Linux 实现 | 验证范围 |
| --- | --- | --- |
| 桌面 | 原生 Qt 收发窗口、列表/雷达/网格、Finder 风格布局、多选拖放、可搜索历史、照片预览/HEIC 副本、原生剪贴板、传输速度、托盘、语言、主题包、自启动、门户全局快捷键、浮动投递窗口、默认设备 | 真实后台启动渲染、42 台测试设备的选择/投递、历史限额/路径检查、真实 HEIC 解码/转码、Notes 解析、图片/文件剪贴板、私有门户 D-Bus、GIO 启动；实际快捷键授权仍需验证 |
| 规则中继 | 复用上游规则格式及设备匹配，在 AirDrop/MTA/LocalSend 之间转发已确认接收的文件 | 真实 LocalSend 接收及 HTTP 转发，目标拒收、离线、规则关闭、同名来源不匹配；跨手机协议仍需实机验证 |
| AirDrop | 固定引擎、Linux IPv6、XDG 身份、BlueZ Apple 广播、身份导入、原生 Apple ID 登录/验证码/刷新/联系人同步 | IPv6/TLS 回环、原生密码学、ADI ELF 加载、取消清理、凭据加密；尚未输入账户凭据或验证 Apple 实机 |
| AWDL | 固定 OWL 版本，上游接收安全修复；独立 systemd 无线服务、限时实测和 Wi-Fi 恢复命令 | Linux 完整构建与回归通过；OWL 53 项测试通过；AX201 active monitor、awdl0/IPv6 已就绪；新 149/6 调度等待 iPhone 实测 |
| LocalSend v2 | 直接编译上游 C# 协议文件；Linux 设备标识、私钥权限、原子文件发布 | 真实 HTTPS 接收、HTTP 发送、文件内容校验，以及上游取消/异常测试 |
| MTA v2 | 直接编译上游 C# 协议，蓝牙通过 D-Bus/Bleak 转接到 BlueZ；保留 HTTPS/WSS、密钥协商、ZIP 流式收发 | 收包/取消/并发发布、真实 TLS 重试和 BlueZ 广告测试；模拟 BLE 手机完成 ECDH、WSS 协商及真实 HTTPS ZIP 下载并逐字节核对；Find X8s / ColorOS 17 的 OPPO 互传已实测双向发现和文件收发 |
| 小米互传 | 直接复用 QR 接收、Lyra、KCP、mDNS、同账号认证；Qt 登录二维码入口 | 上游协议、身份、密码学、二维码、下载和 MD5 自检；未验证手机 |
| Quick Share | 共享加密协议进程，LAN、BLE 发现/广播/GATT、动态 SDP/RFCOMM、可选 NetworkManager 热点升级 | 协议自检、真实 BlueZ 注册/广播/扫描/退出、流式代理、后台启停；热点恢复为模拟测试，尚未改变 Wi-Fi 或手机互通 |
| 华为分享 | 原有独立 anDrop 协议进程；修复 POSIX 排他发布和 XDG 身份路径 | 进程和本地传输适配自检；未验证华为实机 |

当前开发机是 CachyOS x86_64、`iwlwifi`。**Windows 支持列表不能用于推断 Linux 网卡支持**：Linux 必须由当前内核驱动支持监听和注入。上游 Windows 用户态固件的双 MAC 并发能力还没有移植，因此此版本不承诺“Wi-Fi 上网与 AWDL 同时工作”。

2026-12-08 本机实测中，iwlwifi 拒绝 OWL 请求的 active monitor：`Operation not supported`。普通 monitor 能力不足以替代它；active monitor 让驱动确认发给该接口的单播包。`--doctor` 分别报告 `monitor` 与 `active_monitor`，服务在断开 Wi-Fi 前检查能力；已知不支持时提前退出，不再切网后尝试。能力未知时仍由实际驱动操作决定。当前 AirDrop 后端需要支持该能力的网卡/驱动，或后续另行实现并实测其他无线后端。

2026-12-10 本机已加载 AX201 实验模块并声明 active monitor，但 OWL 仍在接口模式设置阶段失败。已定位当前 mac80211 禁止在被动 monitor 创建后补分配 ACTIVE 所需的 TXQ；服务现直接创建带 `flags active` 的接口，并在 awdl0/IPv6 就绪后才通知 systemd 启动成功。该修复的软件回归通过，实机复测和单播 ACK 仍待验证；详见 [Intel 实验记录](LINUX-IWLMVM-ACTIVE-MONITOR.md#monitor-接口创建修复2026-12-10)。

同日后续实测中，服务已正常创建 ndmon0、awdl0 和 IPv6，但 OWL 日志提示 `Cannot inject frames on channel 149`；`iw phy` 报告 44 和 149 均为 `no IR`，6 频道允许主动发射。启动前现检查所选频道，在修改 Wi-Fi 前拒绝已知不可发射的频道；缺省使用 6。该检查不修改监管域或驱动限制。之后频道 6 连续运行 5 分钟，iPhone 与电脑仍未互相发现，Wi-Fi 按定时器恢复。

2026-12-10 的 5 分钟探测记录了 `ndmon0` 入站帧为 0、OWL RX action/data 为 0；UFW 已有 awdl0 IPv6 链路本地规则。恢复 Wi-Fi 后，开发机连接的 `MI+_5G` 工作在 5745 MHz（频道 149），而当时 OWL 把 16 个时隙都固定在测试频道 6。这个频道不匹配是目前最直接的调查线索，但零入站也可能表示 active-monitor RX 路径没有工作。

2026-12-11 更新了 Linux OWL 补丁：广播上游的 149/6 频道序列，在 no-IR 频道只监听、不发送，并记录每次调频结果；发射许可查询也会在每次查询前清空旧结果，避免把先前允许的频道错误复用。全新 Linux 构建、整套 Linux 回归和 OWL 53 项测试通过。防火墙仍不是当前首要原因，因为失败发生在 `ndmon0` 收到无线帧之前。仍需在手机开启 AirDrop 后复测；调度修复尚未宣称实机互通通过。

## 构建

需要 Git、Python 3.11+、.NET 8 SDK、Rust 1.95+、LDC（ldc2）、C/C++、CMake 3.25+、libev、libpcap、libnl3、OpenSSL、autoconf/automake/pkg-config、libslirp/libcap/libseccomp 开发文件。运行需要 Qt 的 X11/Wayland 库、BlueZ 和桌面 D-Bus。Apple ID 需要 libsecret 及解锁的 Secret Service；插件需要 bubblewrap、nftables、iproute2 和 libslirp/libseccomp。

Ubuntu 24.04 的原生依赖：

```bash
sudo apt install build-essential cmake git python3-venv libev-dev libpcap-dev \
  libnl-3-dev libnl-genl-3-dev libnl-route-3-dev openssl bluez iw iproute2 \
  network-manager libegl1 libopengl0 libgl1 libfreetype6 libfontconfig1 libgssapi-krb5-2 \
  libxcb-cursor0 libxkbcommon-x11-0 libxcb-icccm4 libxcb-keysyms1 libxcb-render-util0 libxcb-xinerama0 libxcb-shape0 \
  libwayland-client0 libwayland-cursor0 libwayland-egl1 ldc libssl-dev zlib1g-dev libsecret-1-0 \
  autoconf automake pkg-config libglib2.0-dev libslirp-dev libcap-dev libseccomp-dev bubblewrap nftables
```

Arch/CachyOS 需要 base-devel cmake git python python-pip libev libpcap libnl openssl bluez bluez-utils iw iproute2 networkmanager rust ldc libsecret libslirp libcap libseccomp bubblewrap nftables 和 .NET 8 SDK。NEKODROP_LDC 可指定项目内 D 编译器。构建不修改系统包、网卡、路由或防火墙；插件规则仅安装到各自的新网络命名空间。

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

多网卡时，MTA、Quick Share、华为和插件优先使用物理网卡，再按默认路由 metric 选 LAN；已知对方地址时，MTA 选择匹配对方子网的地址，避免把备用有线或 Docker 地址广播到 Wi-Fi 手机。用 nekodrop --network-info 只读查看所选 IPv4 地址和前缀。工作进程在网络变化后更新，有活动传输时推迟重启。

### MTA 发现与连接排障

MTA 的 BLE 请求不经过 IP 防火墙。手机能显示电脑发送的请求，但点接受后失败时，需检查手机到电脑 LAN 地址的 TCP 38771–38779；UDP 38772–38780 用于测速。电脑与手机应能在同一局域网互访，访客 Wi-Fi/AP 隔离也可能阻断该连接。接收方向的 WSS/HTTP 固定直连手机地址，不走桌面 HTTP 代理；手机 LAN 服务尚未启动时，每次重试使用新的 WebSocket。

使用 UFW 的主机，可先安装随程序提供的应用配置（不自动开放端口）：

~~~bash
sudo bash scripts/install-linux.sh --system-firewall
# 示例：先用 --network-info 核对接口和网段，并替换为实际的可信 Wi-Fi 子网。
sudo ufw allow in on wlan0 from 192.168.34.0/24 to any app 'NekoDrop MTA'
sudo ufw status numbered
~~~

也可直接指定端口，无需安装配置：

~~~bash
sudo ufw allow in on wlan0 proto tcp from 192.168.34.0/24 to any port 38771:38779 comment 'nekodrop MTA LAN'
sudo ufw allow in on wlan0 proto udp from 192.168.34.0/24 to any port 38772:38780 comment 'nekodrop MTA LAN'
~~~

不需要关闭整个防火墙。删除规则时使用相同命令，在 allow 前添加 delete。程序不自动改系统防火墙；其他防火墙需建立同等作用域的规则。

Linux 的 MTA 广告显式声明可发现标志；8881 的 LocalName 使用 OShare 要求的“6 位临时 ID＋1 位类型＋显示名”。直接广播 CachyOS 这类少于 8 字符的名字会被 ColorOS 17.x 丢弃；更长的普通名字也会丢失前 7 字符。Linux 通过每次启动随机生成的协议 ID 保留完整显示名，无需修改系统主机名。扫描响应中的名称字段限制为 29 字节，按 UTF-8 边界截短过长的显示名；不同时请求 BlueZ 的 local-name include。该格式依据上游问题 #389 的实测分析，手机兼容性仍逐机验证。

传输阶段保存在 XDG_STATE_HOME/nekodrop/mta.log（默认 ~/.local/state/nekodrop/mta.log；0600，最多当前及上一份各约 1 MiB），包含接收端 GATT 状态读取/通知订阅/写入阶段、监听地址/端口、BLE 初始化、LAN offer、TCP/TLS、WSS 和下载状态，不保存协议正文、文件名、文件内容、密钥或下载令牌。桌面“日志”页仍保留更详细的本次运行错误。查看最近的阶段：

~~~bash
tail -n 80 ~/.local/state/nekodrop/mta.log
~~~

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

接收默认需要明确确认。可改为自动接收经 AirDrop 身份引擎验证的 Apple 联系人，或自动接收所有普通协议设备；其他协议的 contact 字段不能冒充 Apple 联系人。也可按名称和型号添加免确认设备，这两个字段由发送方提供，不能作为已认证身份。插件始终逐次确认。旧 Ask=false 设置迁移为自动接收所有设备，旧无界面 Ask 命令仍可使用。程序只接受普通文件；文件夹应先打包。Quick Share、MTA、华为分享和小米互传的实机互通仍属实验性。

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
NEKODROP_CHANNEL=6
```

例如使用 `wlan0`：

```bash
sudo systemctl start nekodrop-awdl@wlan0
journalctl -u nekodrop-awdl@wlan0 -f
```

可选频道为 6、44、149，仍受国家/地区无线监管和驱动支持约束。服务创建自己拥有的 `ndmon0` 监听接口，OWL 创建 `awdl0` TAP 接口和 IPv6 链路。**on-demand 会暂停这块网卡的 Wi-Fi**，因此首次调试适合使用有线网络。

`python3 linux/radio.py --doctor` 的 `awdl_channels` 逐频道报告能否主动发射；`disabled`、`no IR` 都会让服务在断网前退出。重装系统服务保留现有 `/etc/nekodrop/radio.conf`，因此旧配置中的 149 不会自动改为 6。上面的普通 `systemctl start` 不设运行时限。初次实机测试建议使用已安装的控制命令：

~~~bash
sudo nekodrop-radio test wlan0 --channel 6 --seconds 300
~~~

该命令检查能力、恢复上一轮连接，将无线配置设为 on-demand 和指定频道，然后**先设置 systemd 恢复定时器，再启动 AWDL**。默认 300 秒后停止 AWDL、归还 NetworkManager 并重新连接 Wi-Fi；实际完成还需等待网络重连。关闭终端不会取消定时器。可用时限 90–3600 秒；它会到时中断仍在进行的 AirDrop 传输。若定时器无法创建，则不启动 AWDL；恢复失败时保留状态，定时恢复服务会按 5 秒间隔重试，并受 systemd 启动速率限制约束。

若手机与电脑仍互相看不到，可先在 iPhone 打开 AirDrop 接收页，再运行带计数的 5 分钟测试：

~~~bash
sudo bash scripts/install-linux.sh --system-radio
sudo nekodrop-radio test wlan0 --channel 6 --seconds 300 --probe-seconds 60
~~~

探测只统计 `ndmon0` 上的 802.11 action/data 帧、`awdl0` 上的 mDNS UDP 5353 包、OWL 收发计数、IPv6 邻居数量和匹配的 UFW 规则；不会保存或打印数据包内容。运行前先在 iPhone 打开 AirDrop 接收页，并在电脑打开 NekoDrop、启用 AirDrop。定时器仍会在 300 秒后恢复 Wi-Fi；可随时另一个终端执行 `sudo nekodrop-radio restore wlan0`。

~~~bash
systemctl status nekodrop-wifi-restore-wlan0.timer --no-pager
journalctl -u nekodrop-wifi-restore-wlan0.service -b --no-pager
~~~

`systemctl start` 会等到 OWL 存活且 awdl0 拥有可用的链路本地 IPv6 地址才报告启动成功；初始化期间显示 activating。`--doctor` 的 `awdl_link_ready` 反映接口和 IPv6 就绪情况，不替代真实 Apple 设备发现与收发验证。启动失败时查看 `journalctl -u nekodrop-awdl@<interface> -b --no-pager` 中的原始内核错误。

停止并恢复：

```bash
sudo systemctl stop nekodrop-awdl@wlan0
```

服务在 `/run/nekodrop/radio-state.json` 记录恢复状态。普通退出、启动失败、systemd 的 `ExecStopPost` 都执行恢复；仅删除带有自身标记的监听接口。异常断电后的系统重启会重新交给 NetworkManager；若恢复状态仍存在，可在无线服务停止后运行：

```bash
sudo /usr/bin/python3 /usr/lib/nekodrop/radio.py --restore
```

需要一步恢复时，使用：

~~~bash
sudo nekodrop-radio restore wlan0
~~~

它先停止对应 AWDL 服务，再使用原恢复记录归还网卡，优先连接保存的 Wi-Fi UUID；没有记录时让 NetworkManager 连接已保存的可用网络。已连接的网卡不会被重复重连。成功后取消该网卡的测试定时器；失败保留恢复记录和仍待执行的定时器。它只通过原无线服务删除带 NekoDrop 所有权标记的监听接口，不清理其他程序创建的接口。

若还未更新系统工具，可从源码目录直接运行恢复入口：

~~~bash
sudo bash /home/qmf/agent_workspace/nekodrop/scripts/restore-linux-wifi.sh wlan0
nmcli -f GENERAL.STATE,GENERAL.CONNECTION device show wlan0
~~~

对应的源码测试入口是 `sudo bash scripts/test-linux-awdl.sh wlan0 --channel 6 --seconds 300`，但需要先安装系统控制工具供定时器在后台调用。源码安装时无线 Python 文件直接取自当前工作树，避免更新服务时仍复制旧 dist 文件。

开发代理被宿主设置了 `no_new_privs`，`sudo` 无法获得 root；系统安装和启动由用户在本机终端执行。本机已实测启动失败后的 Wi-Fi 恢复；没有对 Apple 设备作无线收发成功声明。NetworkManager 的 managed 状态恢复后，服务等待设备变为可用再激活保存的连接；OWL 失败与恢复失败分别记录，`ExecStopPost` 可重试保留的恢复状态。

普通用户无法读取 root 专属恢复目录时，`--doctor` 的 `recovery_pending` 为 `null`；这表示未知，不能据此认定恢复记录不存在。需在本机执行 `sudo python3 linux/radio.py --doctor` 检查。诊断中的防火墙字段只报告配置和所需端口，实时规则仍需 root 检查。

若 UFW 启用，在安装上述应用配置后，只向 AWDL 接口开放 IPv6 链路本地流量：

~~~bash
sudo ufw allow in on awdl0 from fe80::/10 to any app 'NekoDrop AirDrop'
~~~

没有 awdl0 或服务未运行时，iPhone 的原生 AirDrop 无法靠开启桌面开关完成发现。Apple ID 登录用于身份及联系人模式，不能代替 AWDL 无线链路。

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

### 安装包、升级和卸载

用户安装同时添加 Dolphin 的文件右键“使用 nekodrop 发送”。选择多个普通文件后直接进入同一桌面实例的待发送区；不会自动发送。卸载会移除对应菜单；其他文件管理器仍可拖放文件或使用命令行入口。

Ubuntu 24.04 另有原生 .deb：在同版本 Ubuntu 中构建完整程序后运行 python3 scripts/package-deb.py，用 python3 scripts/test-deb.py dist/packages/*.deb 验证。CI 在 x86_64/arm64 生成包；原生库依赖和最低版本从实际 ELF 链接及 dpkg 文件归属计算，私有 Python 3.12 环境随包提供，安装时不联网拉取 Python 依赖。用 sudo apt install ./nekodrop_*.deb 安装。无线服务只安装，不自动启用或启动；卸载/升级会停止已有无线服务并恢复网络，保留用户数据。已在无网络 Ubuntu 容器实际验证安装、普通用户运行和卸载保留文件。

构建后可生成独立的安装归档（无需源码目录）：

~~~bash
python3 scripts/package-linux.py
# 可选：包含当前 Python 次版本和当前架构的全部 wheel，使用固定 SHA-256 离线安装
python3 scripts/package-linux.py --bundle-wheels
~~~

产物在 dist/packages/；归档有 .sha256，解压目录有 SHA256SUMS 及构建信息。仍依赖系统 Python 和原生运行库，不是跨 glibc 的 AppImage；离线包会检查 Python 次版本。CI 分别产生 x86_64/arm64 归档。

在解压出的 nekodrop 目录中，以普通用户运行：

~~~bash
python3 install.py install
python3 install.py rollback
python3 install.py uninstall
~~~

仓库内也可用 scripts/install-linux.sh 的 --user、--rollback-user、--uninstall-user。安装器先准备虚拟环境并验证后台/Qt 启动，再切换版本；失败恢复原程序，保留上一版供回滚。升级通过用户套接字请求桌面退出，存在活动传输时停止升级。最早的开发版没有退出握手，需先关闭窗口或托盘退出一次。卸载只移除程序和桌面/MIME/自启动入口，保留设置、身份、插件数据和接收文件。AWDL 系统服务单独管理。

### 插件与商店

设置的“插件与商店”支持安装确认、启停、卸载、参数/密钥设置、官方签名商店、自定义 GitHub 来源和主题商店。安装后默认停用；双击或拖入 .nekoplugin 会先显示名称、发布者、权限、端口和 SHA-256。包和清单不匹配或 Windows 专有入口会被拒绝。

每个插件使用独立 bubblewrap 命名空间、零能力、no-new-privileges 和 seccomp。发送文件复制到只读暂存目录；接收先隔离暂存，每次确认后排他发布；插件不能读取相邻文件、宿主家目录或 D-Bus。设置密码用 Secret Service 支持的 AES-GCM 加密。退出会结束命名空间中的子进程。

网络使用固定 slirp4netns、命名空间内 nft 规则及声明端口的 LAN 转发；拒绝宿主服务/网关别名/元数据地址，互联网需单独授权。目前仍是 NAT：插件看到 10.0.2.100，组播及广播自身地址的插件需要继续适配。上游 Folder Drop 已在真实沙箱完成双向收发，不能据此推断任意网络插件均兼容。格式、权限与原生入口覆盖见 PLUGINS.md。

### 桌面设置

设置中的“语言”支持上游的九种语言和跟随系统。共享文案读取上游语言包；Linux 专有文案目前提供简体中文和英文，其他语言缺少文案时回退为英文。语言切换即时生效，不重启协议进程。

“主题”支持系统、八个上游内置主题及 .nekotheme v2 JSON/ZIP 的导入、删除；Qt 映射颜色、渐变、图案、圆角、间距、字体、品牌图、设备图标、背景及 XAML 静态 Setter。WPF 模板、定制标题栏和毛玻璃尚未转换。主题位于 XDG_DATA_HOME/nekodrop/themes；用 nekodrop --validate-theme 文件路径 校验。自启动遵守 XDG autostart，以 --background 启动普通用户程序。

设备视图可在列表、雷达和网格之间切换，共用设备选择、默认目标、多选和拖放。雷达以同心环排列设备，网格随窗口宽度重排，超过窗口的设备通过滚动访问。Finder 风格布局使用侧栏导航和上下设备/待发送区，随时可切回。雷达本机图标可自动识别电池，或手选台式/笔记本。主题未提供图标时使用 Qt 绘制的默认设备图标。

历史支持搜索、打开文件、显示文件夹、导出和清除；清除仅删除记录。记录保留最近 1000 条且总计最多 4 MiB，原子写入并设为 0600，不保存配对码、密码或令牌。打开接收文件会检查路径及符号链接，不允许逃出保存目录。AirDrop 媒体格式设置控制与发送端协商 JPEG/H.264 或 HEIC/HEVC；这项设置不等于本机文件转码。传输速度可单独隐藏。

完成的传输和历史支持照片缩略图、原生文件 URI/图片双格式复制、文本复制。默认把收到的 HEIC/HEIF 另存为 JPEG 副本，可关闭；原始照片和 Live Photo 视频均保留，已有 JPEG 不覆盖。解码在有内存、输入大小、像素、CPU 和时间限制的独立进程完成；关闭应用会结束进程并清理其临时输出。未生成副本时保留原件并提示。可选择自动复制收到的 AirDrop 纯文本或 Notes，默认关闭；使用未修改的上游 ReceivedText 解析器，不对插件自动复制，也不会自动打开接收文件。

### 原生 Apple ID

设置的“登录 Apple ID”提供密码登录、iPhone 验证码、手动身份刷新和 iCloud 联系人哈希同步。启用 AirDrop 且选择应用管理的已登录身份时，默认启动后两分钟刷新，随后每 12 小时刷新身份和联系人，可在设置关闭。导入的外部身份不会自动登录；需要重新认证时停止自动重试并提示。手动/自动操作用每账户文件锁互斥。认证和证书代码来自固定 WirDrop 及上游补丁，本地 ADI 助手来自固定 Provision。无需 Windows DLL 或 Wine，不调用公共 anisette 服务。

首次使用从 Apple 官方 Apple Music APK 下载约 136 MiB，核对固定 APK SHA-256 及架构库 SHA-256；不匹配则停止。Apple 二进制不随构建产物分发，存在 XDG_DATA_HOME/nekodrop/apple-components。身份存在 XDG_DATA_HOME/nekodrop/appleid/<随机 ID>/。

密码和验证码只经私有管道传递，窗口清空输入框。会话/令牌使用 AES-GCM，主密钥只存桌面 Secret Service；不可用时停止，不回退为明文或旁文件密钥。身份私钥和 ADI 状态使用用户专属权限。关闭窗口终止登录进程组并删除未完成的新账户目录。Apple 凭据暂未签发时保留已加密会话，可稍后刷新；新身份/联系人会触发引擎重新加载，传输中则推迟。

本机已验证原生 ELF 加载、密码学、取消与加密路径，以及已解锁 KDE Secret Service 的真实存取、AES-GCM 往返和临时条目删除；尚未输入用户凭据实际登录。iPhone AirDrop 实测还需 AWDL 系统服务。

MTA 监视 BlueZ 服务归属、适配器移除、蓝牙关闭及系统总线断线。连接失效会结束旧辅助进程，由共享协议引擎重新注册 GATT 广播和扫描；启动时蓝牙不可用也会定期重试。传到一半的蓝牙操作报告失败，不重放。私有 D-Bus 和真实后台/独立辅助进程已验证掉线、开机未启用蓝牙、重新注册及退出后清理；尚未实际休眠本机或重启系统 BlueZ。

### 快捷键、投递窗口和 Quick Share

全局快捷键通过 GlobalShortcuts 桌面门户请求授权，默认 Ctrl+Alt+N；不支持时报告原因，不截获键盘。浮动投递窗口是普通置顶 Qt 窗口，不是 Wayland 全局拖动监听或 layer-shell。右键设置默认设备后，投递只向这些明确选定的目标发送；离线最多等待 12 秒，同名有歧义则保留项目。LocalSend 使用稳定设备 ID。

Quick Share 注册 BlueZ Profile、GATT、BLE 广播；无 LAN 仍可使用蓝牙。临时 Wi-Fi 加速默认关闭；开启后使用 NetworkManager 临时连接、checkpoint 和 90 秒自动回滚，结束或取消后恢复，AWDL 存在时主动避让。目前未实际切换本机 Wi-Fi，仍需 OPPO 验证。

### 规则中继

主窗口的“中继规则”可选择已发现设备和本次运行中接收过文件的来源，添加“来源 → 目标”规则。每个来源只有一个目标；再次添加替换旧规则。支持 AirDrop、MTA、LocalSend。AirDrop/MTA 复用上游按设备名匹配的约定，名称来自对方，不能当作可信身份；LocalSend 使用协议设备 ID，不能用别名替代。

中继遵守普通的接收确认设置，不因规则匹配而绕过确认。接收完整文件后再发送到唯一匹配且在线的目标；目标离线、名称有歧义、拒收、发送失败或中途关闭规则时，报告原因并保留文件。此版本在转发成功后也保留本机副本，不自动删除。网页链接不参与规则转发，Quick Share、华为和小米尚不支持规则中继。

无界面接口通过 set 保存相同的上游规则格式，例如：

~~~json
{"do":"set","settings":{"RelayOn":true,"RelayRules":[{"From":"localsend\nls:source-fingerprint\nSource","To":"localsend\nls:target-fingerprint\nTarget"}]}}
~~~

relay 事件报告 sending、sent、declined、failed、cancelled 或 kept。转发使用普通 send 事件更新进度和历史。

### Clash / Mihomo TUN 联动

设置中的“Clash TUN 联动”默认关闭。使用代理核心已有的 external-controller-unix，填写本机 UNIX 套接字及实际核心 ELF 路径；控制器通过 SO_PEERCRED 与 /proc/PID/exe 校验已连接的对端，再发送请求。路径不可访问或不匹配则停止，不回退为未经验证的 TCP 控制器。不修改代理配置文件，也不启动代理核心。若需要令牌，使用桌面 Secret Service 加密保存。

启用后跟随具有默认路由的物理 LAN 接口，每两秒核对一次；没有物理出口、关闭联动或退出时恢复之前的 interface-name。更改前原子保存私有租约，异常退出后重启同一控制器可恢复；用户手动选择其他出口后关闭联动时保留其选择。恢复失败保留租约并提示，切换控制器前必须先完成恢复。Linux 不使用 Windows 命名管道或注册表，不自动发现 FlClash/Verge 安装目录。已用真实 UNIX HTTP 对端验证切换、异常恢复、手动覆盖保护、退出和令牌加密；另以校验官方 SHA-256 的 Mihomo 1.19.34 独立进程实际验证接口 GET/PATCH、租约恢复及不改配置文件，测试中 TUN 和所有代理监听均关闭。用户现有代理尚未启用联动。

## 验证

```bash
bash scripts/test-linux.sh
```

验证包含共享 C# 协议自检、实际 LocalSend 双向传输、两个 AirDrop 进程之间的 IPv6/TLS 回环传输、文件内容比对、接收路径处理、原子并发发布、取消/失败清理、BlueZ 模块加载、OWL 测试、Qt 无显示启动和渲染。所有接收文件及配置都使用临时目录。无线硬件和真实手机验收与这些测试分开记录。新增检查包含原生 Apple ID 密码学、凭据加密、取消、主题异常归档、门户 D-Bus 和 Quick Share 后台启停。

新增桌面验收覆盖语言/主题即时切换、用户设备名不被翻译、设置对话框保存、规则对话框保存、自启动入口真实执行（含空格、引号、百分号、反斜线、美元符号路径）。中继验收用真实 LocalSend HTTPS 接收并向 HTTP 接收端转发，检查内容及本机副本；测试均使用临时 XDG 目录，不修改用户自启动。

CI 在 Ubuntu x86_64/arm64 上构建并上传开发产物。两种架构均已通过完整构建和自动测试，包含真实插件隔离/端口转发及双向收发。CI 无无线网卡，不能代替 Apple/Android 互通验收。`dist/nekodrop/sources.json` 记录所用依赖提交；源代码和许可证保留在仓库及固定版本的上游中。

## 距离完整移植的剩余工作

- 以 root 启动无线服务，验证 Intel 本机监听/注入、与 iPhone/Mac 双向 AirDrop、失败后 Wi-Fi 恢复及长时间运行；随后建立 Linux 网卡实测矩阵。
- 验证 BlueZ MTA GATT 的真实手机握手与双向收发；验证小米同账号、华为和 LAN Quick Share。
- 用 OPPO 验证 Quick Share/MTA BLE、RFCOMM、热点升级及恢复；用 iPhone 验证实际 Apple ID 登录、双向 AirDrop 及联系人模式。
- 完善跨协议实测、插件组播/地址广播适配、完整主题视觉、剩余桌面集成和 Linux 专有翻译。插件沙箱/商店、快捷键门户和浮窗已接入，仍需更多实际插件和桌面实测。
- 验证 Wi-Fi 与 AWDL 并发方案。现有 stock Linux 驱动路径不能直接等同于 Windows 双 MAC 固件后端。
- 完善更多发行版系统包/AppImage，以及 Wayland/X11、桌面托盘、休眠恢复的实机验收。Ubuntu 24.04 .deb、独立用户安装归档、离线 wheel、回滚和卸载已接入。

本分支持续推进完整移植；自动测试通过不等同于全部手机互通或 Windows 功能完整对等。
