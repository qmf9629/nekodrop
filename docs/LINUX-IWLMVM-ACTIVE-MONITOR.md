# Intel iwlmvm active-monitor 实验

这份实验用于判断 Linux 原生 Intel 驱动能否为 NekoDrop 的 OWL 后端提供 AWDL 所需的单播 ACK。它不是通用无线驱动，也还没有实机可用结论。Linux 的 NL80211_FEATURE_ACTIVE_MONITOR 表示驱动承诺 monitor 接口会确认发给该接口 MAC 地址的帧；只设置这个能力位是不够的。

## 当前改动

补丁针对 Linux 上游提交 36727e33dc6a7655d52370afb22696a0b418d70c。只有明确安装到独立的 updates/nekodrop 内核目录后，实验才会启用；实验模块自身默认启用 active_monitor，发行版原模块保持不变，也不写入全局 modprobe 参数。模块参数仍可用于显式关闭实验。补丁只对 22000 家族及更新的 MVM 设备声明 active monitor，并在创建固件嗅探 station 时传入 monitor VIF 的 MAC 地址。目标是让固件能够识别发给 monitor 接口的单播帧。

补丁文件：[iwlmvm-active-monitor-7.3.8.patch](../linux/patches/iwlmvm-active-monitor-7.3.8.patch)。

## 本机编译记录

- 重启后当前内核：7.3.8-1-cachyos；本机原版 iwlmvm.ko 仍在 kernel/ 目录并已正常加载。
- CachyOS 7.3.8-1 官方源码包的 BLAKE2 校验值与发布元数据一致：2c4431a2b5033832bb934845977ee8a6355228b41527fd70e0c3dc51453344c639710f28718e503a880b2273d8c82af5976ff20b8aabb3c1a372e3f37de89864；补丁可直接应用。
- 使用当前内核配套的 CachyOS headers 和 Clang/LLVM 23.1.5，通过 Kbuild 完整编译并链接 iwlwifi、iwlmvm、iwldvm、iwlmld；模块链接成功，未替换当前运行模块。
- 实验模块的 `modinfo` 已核实名称为 `iwlmvm`、版本标记为 `nekodrop-active-monitor-7.3.8-1`、vermagic 为 `7.3.8-1-cachyos`，并包含默认启用的 `active_monitor` 参数。压缩工件位于工作区旁的 `../../artifacts/nekodrop/iwlmvm-7.3.8-1-cachyos.ko.zst`，SHA-256：`f32636c6b87b89f01d61a710894921402a48681164df2e331615744f8c803d28`。旧工件另存为 `iwlmvm-7.3.8-1-cachyos.previous.ko.zst`。
- 2026-12-10 用户重启后确认实验覆盖已安装和加载：当前内核为 `7.3.8-1-cachyos`，modprobe 选择 `updates/nekodrop/iwlmvm.ko.zst`，工件与覆盖副本的 SHA-256 一致，`active_monitor` 参数为 `Y`，`--doctor` 报告 active monitor 为 true。
- 同日首次启动 OWL 仍在 `set_monitor_mode(ndmon0)` 返回 `Operation not supported`，未创建 awdl0；服务随后恢复了原 Wi-Fi。这是实际启动失败，不能把 capability 为 true 或启动后短暂的 systemd running 状态当成无线链路成功。
- 尚未验证固件单播 ACK、iPhone 发现或 AirDrop 收发。该模块未签名，若之后启用 Secure Boot，需要用本机信任的密钥签名。

## monitor 接口创建修复（2026-12-10）

核对上述固定内核提交的 `net/mac80211/cfg.c:ieee80211_set_mon_options()` 与 `net/mac80211/iface.c:ieee80211_if_add()` 后，发现服务先创建被动 monitor、OWL 再设置 ACTIVE 的顺序不适用于当前 mac80211。内核只在创建 active monitor 时分配其 TXQ；已经创建的被动 monitor 没有 TXQ，再设置 ACTIVE 会被 `!sdata->vif.txq` 检查以 `-EOPNOTSUPP` 拒绝。这个软件限制与本次日志吻合，不需要为它再次修改或重装实验内核模块。

服务现改为一次性创建 `iw phy phy0 interface add ndmon0 type monitor flags active`，随后 OWL 重新应用同一个 ACTIVE 标志。systemd 改用 `Type=notify`，只有 OWL 仍在运行、awdl0 已 UP 且有通过 DAD 的链路本地 IPv6 时才发送 READY；20 秒内未就绪则失败并恢复 Wi-Fi。只读诊断新增 `awdl_link_ready`，命令失败时日志保留 iw 返回的具体内核错误。以上软件回归通过，AX201 的这次修复仍待用户安装系统服务后实测。

在已经加载实验模块的本机更新已构建服务并复测：

~~~bash
cd /home/qmf/agent_workspace/nekodrop
sudo bash scripts/install-linux.sh --system-radio
sudo systemctl restart nekodrop-awdl@wlan0
systemctl status nekodrop-awdl@wlan0 --no-pager -l
python3 linux/radio.py --doctor
journalctl -u nekodrop-awdl@wlan0 -b --no-pager -n 60
~~~

`restart` 会等待无线链路就绪或报告失败，无需额外 sleep。预期成功条件是服务保持 active、存在 ndmon0 和 awdl0、`awdl_link_ready` 为 true。它们仍不代表 iPhone 发现和收发已经通过。停止并恢复 Wi-Fi 的命令仍是 `sudo systemctl stop nekodrop-awdl@wlan0`。代理的 `NoNewPrivs` 限制仍阻止代为执行系统安装和启停，需要用户在本机终端操作。

## 频道发射与限时恢复（2026-12-10）

ACTIVE/TXQ 创建顺序修复后，本机 systemd 服务保持 active，ndmon0、awdl0 与链路本地 IPv6 均已建立。但 OWL 报告 `Cannot inject frames on channel 149 [5745 MHz]`；当前 AX201 的自管理监管状态将 44、149 标为 no IR，6 频道允许主动发射。防火墙配置文件中已包含 awdl0 上 IPv6 链路本地 TCP 8771:8779、18771:18779、28771:28779 与 UDP 5353 的入站规则；尚未以 root 核验内核实时防火墙规则。无线帧无法主动发出是当前明确阻塞点。

服务现提前检查频道；已知 no IR 或 disabled 时不暂停 Wi-Fi。缺省频道改为 6，已有 radio.conf 保留。更新后用限时工具实测，无需再次重编译或更换内核模块：

~~~bash
cd /home/qmf/agent_workspace/nekodrop
sudo bash scripts/install-linux.sh --system-radio
sudo nekodrop-radio test wlan0 --channel 6 --seconds 300
systemctl status nekodrop-awdl@wlan0 --no-pager -l
python3 linux/radio.py --doctor
~~~

测试工具自动配置 on-demand/频道 6，启动前设置 5 分钟恢复定时器；关闭终端后定时器继续生效。立即恢复可执行 `sudo nekodrop-radio restore wlan0`。未更新系统工具时可运行 `sudo bash scripts/restore-linux-wifi.sh wlan0`。频道 6 连续运行 5 分钟后，iPhone 与电脑仍未互相发现；服务无 `Cannot inject` 提示且 Wi-Fi 自动恢复，但这不能证明无线帧被手机接收或 AWDL 同步成功。新增探测将采集 action/data、OWL RX/TX、awdl0 mDNS 和当前 UFW 规则，以确定下一步修复层次。

## 频道调度复测（2026-12-11）

用户完成频道 6 的 5 分钟测试后，计数为 ndmon0 RX 0、OWL RX action/data 0、AWDL 邻居 0。开发机恢复 Wi-Fi 后连接的 MI+_5G 位于 5745 MHz（频道 149）；原 Linux OWL 初始化把全部 16 个时隙固定在命令行指定的频道 6。因此频道不匹配是一个可验证的原因，但零接收也可能源自 AX201 active-monitor RX 路径，尚不能仅凭该诊断锁定根因。

Linux 构建补丁现改用 OWL 自带的 149/6 时隙序列。对 no-IR 频道仍允许切换和监听，但明确禁止 AWDL action/data 发射；调频失败不再静默，并会在诊断输出中显示频道、时隙和发射许可。发射许可查询也会重置每次查询的状态。测试覆盖序列初始化和默认禁止发射。

2026-12-11 全新 Linux 构建和 scripts/test-linux.sh 均通过：OWL 53 项、Linux Python 113 项、AirDrop 84 项、mDNS 17 项及其他协议/界面回归全部通过。用户需更新系统无线服务后，在 iPhone 的 AirDrop 页面开启接收并运行一次 60 秒探测：

~~~bash
cd /home/qmf/agent_workspace/nekodrop
sudo bash scripts/install-linux.sh --system-radio
sudo nekodrop-radio test wlan0 --channel 6 --seconds 120 --probe-seconds 60
~~~

探测会立即采集 60 秒计数；测试开始后请在 iPhone 打开 AirDrop 接收页并保持该页面。命令会安排 120 秒后恢复 Wi-Fi，探测结果包括频道切换、发射许可、ndmon0 收发和 OWL RX 计数。若频道 149/6 的调谐日志都成功但 RX 仍为 0，下一步应聚焦 active-monitor 接收能力，而不是继续调整 UFW；若 RX 开始增长，则再依据 OWL action/data、awdl0 mDNS 和邻居计数排查同步及发现。

## 后端可行范围

这条路线复用 Linux iwlwifi 对 Intel 22000 家族及后续芯片的固件加载、DMA 和无线队列管理，比把 Windows 专用驱动整套移植到 Linux 更适合作为 Intel 首个原型。模块仍需在 AX201 上实测固件是否真的 ACK。接口创建成功或 iw 显示能力都不能替代实测。

模块改动只可能覆盖 iwlwifi 支持且经逐型号验证的 Intel 设备。不同厂商的固件命令、DMA 和 ACK 路径不同，无法靠给 mac80211 加同一个开关获得普遍兼容性。若 Intel 原型成功，后续应分别移植和维护 Intel、Realtek、MediaTek 的 Linux 后端；若 monitor ACK 仍不可用，则以项目现有 AWDL 引擎为基础，移植对应芯片的固件级无线后端，而不是继续只暴露 active-monitor 标志。

扩大可用硬件范围的另一条路，是先识别 Linux 已实现 active monitor 的驱动，再逐个验证 OWL/AWDL。当前 CachyOS 7.3.8 源码中的 ath9k 和 MediaTek mt76 已声明该能力；mt76 会按具体芯片能力决定是否声明。它们仍需实际通过 AirDrop 的频道调度、单播 ACK 和双向收发测试，不能仅凭能力位列为兼容设备。本机只有 iwlwifi 网卡，暂时无法验证这些后端。

## 待实机测试

将实验模块放入独立覆盖目录。脚本会核对模块名、版本标记、vermagic 和参数，并在 depmod 后检查 modprobe 确实优先选择实验副本；它不会修改原版模块，也不会写全局 modprobe 配置：

~~~bash
cd /home/qmf/agent_workspace/nekodrop
sudo scripts/install-iwlmvm-experiment.sh install
sudo reboot
~~~

启动后确认 uname -r 为 7.3.8-1-cachyos，运行 sudo scripts/install-iwlmvm-experiment.sh status 并检查 modprobe 路径包含 updates/nekodrop、/sys/module/iwlmvm/parameters/active_monitor 为 Y。然后再次运行 python3 linux/radio.py --doctor；只有报告 active monitor 为 true 时才启动 sudo systemctl start nekodrop-awdl@wlan0。单网卡测试会暂时中断 Wi-Fi；本机另有有线连接。分阶段验证接口建立、iPhone 发现、手机到电脑与电脑到手机的文件收发，并记录 journalctl -k 中的 iwlwifi 错误。

如果测试失败，先停止无线服务，再删除独立覆盖并重启。原版 iwlmvm 文件未被覆盖：

~~~bash
sudo systemctl stop nekodrop-awdl@wlan0
sudo scripts/install-iwlmvm-experiment.sh remove
sudo reboot
~~~

实验覆盖只放在 7.3.8 的模块目录；选择其他内核时仍会加载该内核自带的原版驱动。当前只有一张无线网卡，因此无线实测会暂时中断 Wi-Fi。
