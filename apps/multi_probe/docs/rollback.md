# WCH-LinkE 的原厂固件恢复

## 从运行中的 Multi-Probe 刷回原厂

**仅限 WCH-LinkE-R0-1v3，主控 CH32V305FBP6、12 MHz、128 KiB 代码区。** 本版 `linke-full` 和 `linke-native` 在 `0x08000000` 启动，安装时可以覆盖原厂 IAP。回退时由 Zephyr 启动内置的 RAM 程序，经 USB HID 写回完整原厂固件，包含开头 8 KiB 的引导。不要运行厂商烧录软件。刷回后 Multi-Probe 及其切换功能随之移除。

**实物尚未验证。** 首次安装这版自制固件仍需[独立下载器、原机备份和正确供电](linke.md)。已有旧版、`linke`、`linke-wch`、`linke-slot` 或 `linke-swio` 的设备没有这条 USB 恢复路径。旧版可用下面的双线救援直接回原厂。安装前先核对板上丝印、原始版本和离线文件。芯片 ID 不能识别板卡修订。保留能连接自身 SDI 的外部下载器。

### 1. 核对本机镜像

以下命令从本项目的 `apps/multi_probe` 目录或完整工具包根目录运行。Windows 写入阶段使用系统 HID，无须更换驱动。Linux 需要 Python 的 `hidapi`、`pyusb`、系统 libusb 和设备访问权限。仅给文件参数时离线检查，不打开 USB。

~~~powershell
$stock = 'path/to/WCH-LinkUtility.ZIP'
python tools/linke_restore.py $stock
python tools/linke_restore.py --list
~~~

也可把 `$stock` 设为 `WCH-LinkE-APP-IAP.bin`、含该文件的目录，或整份 128 KiB 原机代码区备份。ZIP 内应只有一个同名完整文件，工具不会运行包内程序。备份仅当开头与下表某个整包逐字节匹配时才可作输入，只采用匹配长度。备份尾部私有数据不会被复制。不要用 `FIRMWARE_CH32V305.bin`、高速 JTAG 专用版或其他型号的文件。

| 原厂上报 | 显示版本 | 整包字节 | 已核对来源 | 完整文件 SHA-256 |
| --- | --- | ---: | --- | --- |
| 2.19 | V3.3 | 114,780 | [MounRiver 历史下载](https://www.mounriver.com/download)，Linux x64 2.3.0 | `7ccf5e9db78682b497dec83d737b91e7447944004dedf208f27e1947e11ecf82` |
| 2.22 | V3.6 | 117,736 | 本次核对的 WCH-LinkUtility ZIP | `62e2e3a3854dbafdfea4ed73f5a070314f5ff8174c797016ac7f91685ad3de72` |
| 2.23 | V3.7 | 107,580 | MounRiver Studio 3.0 Linux | `0574b481202829b5498d09ceb2d95790f21a731765d61bda270d6a1a56a6d535` |
| 2.24 | V3.8 | 110,892 | MounRiver Studio 3.2 Windows | `fed89da4d178dd7b3ae8f5d0a56ed999df4e2429874d023780271e1871331237` |

按原机上报版本选择。Multi-Probe 兼容身份的应答不会告诉你它覆盖了哪个版本。需要 2.19 时，在 `MounRiverStudio_Linux_X64_V230.tar.xz` 中取 `MRS2/MRS-linux-x64/resources/app/resources/linux/components/WCH/Others/Firmware_Link/default/WCH-LinkE-APP-IAP.bin` 即可。比对依据为 [ch32rv 发布目录](https://github.com/ch32-riscv-ug/ch32rv/blob/687291412dcbd1a3d6349f7feaa096c29d9b37f1/crates/target/generated/link_firmware.csv)。厂商文件不随工具包分发。

### 2. 先预检

断开下游目标、其他探针及 ISP 设备，退出调试器、目标串口、Vivado hw_server 和厂商工具，保持 USB 数据口供电。正常上电时**不要按 S1**。处于 `vivado` 时先用 `python tools/probe_ctl.py usb multi` 退出并重新运行 `--list`。用列表给出的完整 24 位 USB 序列号，勿填 Vivado 六位编号或外部下载器打印的目标 UID。

~~~powershell
$sn = '替换为本支探针的24位USB序列号'
python tools/linke_restore.py $stock --serial $sn --preview
~~~

1. 工具只对已识别的空闲探针请求 `maintenance`。先松开 S1，等提示再长按至少 1.5 秒，恢复 HID 出现后松开。若已在恢复 HID，则跳过这一步。
2. 等待探针确认文件 SHA-256。`--preview` 不会擦写，结束后仍在恢复 HID。可保持连接继续下一步。若此前没有中断的恢复，松开 S1 重新上电即可回到 Multi-Probe。

### 3. 明确写回

**下一条命令会替换所选探针自身的固件。** 只有在核实板号、文件、备份和供电后才执行。可附加 `--confirm-sha256` 和表中完整值，锁定指定版本。

~~~powershell
python tools/linke_restore.py $stock --serial $sn --restore --confirm-board WCH-LinkE-R0-1v3
~~~

- 写回命令会独立重复整包预检。等 `Hold S1 again` 后按住 S1，看到 `Release S1 now` 再松开，随即开始写入。持续按住进入恢复的那一次按键无法授权写入。等待期间不要重插或更换 USB 口。
- `PASS verified full Flash image` 表示设备已经从 Flash 读回整包并验证 SHA-256。随后工具请求复位，等同一 USB 口出现原厂 RV 或 DAP，再读取设备类型和版本。`PASS stock WCH-LinkE` 才表示版本核对成功。Windows 原厂 RV 查询需要现有 WCH 驱动，DAP 查询需要可用的 USB 驱动。查询失败与写入失败分开报告，切勿自动重写。
- 仅恢复公开发行版的代码和 IAP，不保证还原选项字节、校准参数、序列号存储或其他个体状态。自恢复不写选项字节、系统 ROM 和末尾 1 KiB。读保护、写保护或选项错误时停止。

### 遇到中断

| 现象 | 处理 |
| --- | --- |
| 上电即蓝灯慢闪，无 USB | 这是按住 S1 上电的 SDI 维护状态。松手重新上电，再等工具提示按键 |
| 尚未擦写就退出 | 正常断电重连。如果此前已中断，会回到恢复 HID |
| 写主体时掉线，`--list` 显示 `interrupted=True` | 仍用相同文件、板号和序列号从头运行 `--restore`。每次都要重新预检并按键，已匹配的页会跳过 |
| 已进入 `FINISH` 或返回提交错误 | 保持供电，等当前操作结束再检查枚举和版本。若恢复 HID 仍可用且未完成，核查异常后可重新传输。切勿反复强制复位 |
| 最后替换复位页时掉电，无法枚举 | 无法保证自主恢复，按下节用独立下载器救援 |
| 原厂已枚举但运行版本未确认 | 检查驱动和端口，再走 `python tools/wch_info.py` 等只读版本查询。不要把驱动问题当成需要重刷 |

### 外部双线救援

旧版固件或损坏的启动页可以用独立 RV 下载器接目标 LinkE 自身 SDI。见[接线和两阶段安装](linke.md)。此处仍用自己的工具，下载器可选已装 `303-full` 的 V303。下面按 V303 下载器示例。使用独立原厂 RV 下载器时去掉两个 `--multi`。核对外接目标确实是 CH32V305FBP6，须指定外接 UID 和尚不存在的备份路径。

~~~powershell
python tools/wch_board.py --multi identify
python tools/wch_board.py --multi restore-stock $stock --confirm-board WCH-LinkE-R0-1v3 --confirm-uid '替换为External target的UID' --backup before-stock.bin
~~~

外部通路会先备份并核对 128 KiB 代码，再用 OpenOCD 写回整包并读回。它可能擦除整个代码区，**没有自恢复的末尾 1 KiB 保护保证**。芯片不可读、首 4 KiB 全空、UID 不符或受保护时会停止。V303 作为下载器时，写入的是接在它调试线上的 LinkE。不要反接。保持 S1 到下载器完成，之后断电拆线并松开 S1 重新上电。

## 固件如何工作

- [USB 管理口](../src/management.c)只读 HID Feature 4，确认能力、芯片 ID 和 OBR。维护状态经 [USB 线程](../src/usb.c)停用 USB 和中断，跳入 [RAM 启动代码](../src/restore/launch.S)。不依赖旧版原厂 IAP，也不会调用外部调试引脚。
- [恢复 HID](../src/restore/usb.c) 使用 `2fe3:0208`、USBHS 控制器全速、Feature 5、64 字节。协议只接受整包的顺序偏移，不接受任意 Flash 地址。主机在切换时检查同一 USB 物理位置和相同 UID。每个 256 字节页按 56、56、56、56、32 字节传输，尾页截短。
- [状态机](../src/restore/transfer.c)第一遍核实整包并在 RAM 中保存每页摘要。第二遍先对照每页摘要，再由 [Flash 操作](../src/restore/flash.c)逐页擦写并读回。首 256 字节暂存在 RAM。`0x0801d000` 的标志和其上方的恢复程序在所有可接受的原厂镜像之外，主体传输中断后能从复位入口直接返回 HID。
- 提交前重读主体并结合暂存的首个 256 字节复算整包。最后才替换复位页，验证写回值、清除残留恢复代码，再对 Flash 复核整包。**从首个 256 字节开始擦除到该页写入完成之间存在断电风险。** 整个过程保持稳定供电。此方案没有双镜像回滚区。
- [主机测试](../tests/test_linke_restore.py)覆盖选择、确认和失败处理。[编译后固件测试](../tests/test_restore_elf.py)运行实际 RV32 指令，模型模拟 USB 令牌、Flash、时钟、GPIO 和软件中断。四个版本分别在两种擦空值下验证，原厂引导进入 `0x2000`。未在实物上验证 USB 时序、擦写、冷启动或断电恢复。

## 实施前的源码和镜像核对

| 环节 | 原有行为或证据 | 解决办法和判据 |
| --- | --- | --- |
| 原厂布局 | Studio 的完整镜像比应用多 8 KiB。零偏移 `linke-full`、`linke-native` 占用同一片区 | 维持零偏移。恢复时从 `0x08000000` 写入包含原厂引导的完整镜像，拒绝仅有应用的 BIN |
| 原厂交接 | 旧 `linke-slot` 在原厂引导检查的两个字段处放了中断向量 | 自恢复完全独立于原厂引导。原厂引导只在恢复完成后执行 |
| Flash 和 RAM | 128 KiB 放不下两份完整固件，不能边执行 Zephyr 边覆盖其指令 | 把独立的 USB 恢复程序载入 RAM，控制器只做 256 字节页操作 |
| USB 主机 | `linke_iap.py` 只接受原厂 RV 起步，运行自制固件时不存在原厂 IAP | 新的 USB HID 通道和自有工具。先核实板号和序列号，再以 S1 确认 |
| 版本 | Multi-Probe 的协议版本不等于安装前的原厂版本 | 主机和探针分别按本机提供的完整文件 SHA-256 检查版本，固件包不内置原厂二进制 |
| 中断恢复 | 通信中断时后半段可能已覆盖 | 最后才写启动页。此前保留恢复程序和持久标志，重新连接可从头再传。最终替换启动页的短窗口仍须保证供电 |
| 离线恢复 | 旧版标准安装已覆盖原厂引导，原有 `wch_board.py` 只能装自制镜像 | 独立下载器只接受匹配的原厂完整镜像，核对 UID、板型和备份，读回核验。不给 V303 写 LinkE 镜像 |
| 实机边界 | 设备接入、驱动、断电行为和引脚都无法只靠文件证明 | 区分模拟启动、模拟 USB 写入和实物验证，保留双线恢复途径 |
