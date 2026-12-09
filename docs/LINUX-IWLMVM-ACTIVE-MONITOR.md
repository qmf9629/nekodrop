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
- 安装脚本的语法、帮助和状态检查均通过。当前会话的 `NoNewPrivs` 限制阻止 sudo 提权，因此实验覆盖尚未安装或加载；系统仍使用发行版原版模块。Secure Boot 关闭，AWDL 服务停止，普通 Wi-Fi 已恢复。
- 没有进行 ACK、iPhone 发现或 AirDrop 收发实测。该模块未签名，若之后启用 Secure Boot，需要用本机信任的密钥签名。

## 可行范围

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
