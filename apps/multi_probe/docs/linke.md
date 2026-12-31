# WCH-LinkE 本体适配和下载

**从本版 `linke-full` 或 `linke-native` 回到原厂请看[经 USB 自恢复](rollback.md)。** 首次安装时无需保留原厂 IAP。之后可由 Zephyr 启动恢复程序，将所选的原厂整包连同 IAP 写回地址 0。先松开 S1 正常上电。运行中按提示长按才会进入 USB 恢复。下文的原厂在线升级和偏移实验均不参与该过程。

## 分清哪颗芯片会被写入

**需要 Vivado 时选本版 `linke-full`。** 同一镜像内通过管理 CDC 或 HID 选择 `usb vivado`，A 通道运行 MPSSE JTAG，B 通道透传 USART3。已验证软件模型，尚待实机验收。先看 [JP1 接线、电平和 Vivado 操作](vivado.md)。如果保留原厂 LinkE，改用外接 V303 作为电缆，请给 V303 装 `303-full`。

| 连接 | `wch_board.py identify` 看到的外接目标 | 可选镜像 |
| --- | --- | --- |
| 电脑 → 原厂 LinkE → V303 | CH32V303VCT6 | `303-native.bin`、`303-full.bin`、`303.bin`、`303-wch.bin`、`303-debug.bin`。`303-ram.bin` 只用于 SRAM |
| 电脑 → 独立 RV 下载器 → 待改造的 LinkE | CH32V305FBP6 | `linke-native.bin` 默认启动 WCH-LinkRV，`linke-full.bin` 默认通用 OpenOCD，两者均可切换身份，`linke.bin` 使用 CMSIS-DAP，`linke-wch.bin` 使用 WCH 双线兼容协议 |

**保留原厂固件也可以直接调试 V303。** 在 Windows 工具包中运行 `python tools/probe_openocd.py --stock-linke --target ch32 --inspect`，或去掉 `--inspect` 启动 GDB 服务。原厂 VCP 继续作为目标串口。要通过管理 CDC 或 HID 改变调试协议，请使用下文的完整镜像，参阅 [OpenOCD 与切换说明](openocd.md)。

**`wch_board.py` 只会操作下载器外接的 MCU**。在第一种接线下不能通过给 V303 写一个 LinkE 镜像来升级下载器。`-wch` 选择电脑看到的调试协议，镜像内的板名标识对应的运行平台。导出目录有同名 JSON 时，工具还会校对板名、用途、地址、长度和 SHA-256，检查文件是否损坏或混装。校验值不能替代可信的固件来源。

## 只升级原厂 LinkE 固件

更新原厂软件和把 LinkE 换成 Multi-Probe 是不同的操作。原厂 WCH-LinkUtility/MounRiver 只应使用相应厂商包。Multi-Probe 的标准 LinkE 镜像从 `0x08000000` 启动，会覆盖原厂代码及 IAP，须用独立下载器。不要把任何自制镜像交给原厂在线升级工具。Multi-Probe 本身不提供模拟的原厂 IAP 设备。

[linke_iap.py](../tools/linke_iap.py) 实现原厂 LinkE 更新的主机端。工具包不附带厂商固件。先在本地找同一个 Studio 组件中实际包含 `FIRMWARE_CH32V305.bin`、`WCH-LinkE-APP-IAP.bin` 和 `wchlink.wcfg` 的目录。下面只核对文件，不打开设备。将示例路径换成本机实际路径。

~~~powershell
$firmware = 'C:/MounRiver/MRSResources/components/WCH/Others/SWDTool/default/Firmware_Link'
python tools/linke_iap.py --firmware-dir $firmware
~~~

| 已核对的包 | 原始版本 | 应用长度 | IAP 总帧数 |
| --- | --- | --- | --- |
| Studio 3.0 Linux | 2.23 / V3.7 | 99,388 字节 | 3,316 |
| Studio 3.2 Windows | 2.24 / V3.8 | 102,700 字节 | 3,426 |

工具检查版本配置、两个文件的长度和 SHA-256，要求完整文件从第 8,192 字节偏移开始与应用逐字节相同。它只发送应用。C、Rust 和 Python 三套实现已在内存中核对全部发送字节，**尚未在实物写入或测试断电恢复**。量产升级优先使用厂商对应工具。详见[原始源码与版本](protocol.md)。

仅在已核实丝印为 WCH-LinkE-R0-1v3、主控 CH32V305FBP6、电源稳定并有可用恢复手段时，才考虑写入。断开外接目标和其他探针、ISP 设备。保持同一支原厂 RV 探针连接。Windows 需要原厂 WCHLink 和 CH375 驱动及对应进程位数的系统 DLL，Linux 需要 PyUSB、libusb 和设备访问权限。脚本不换驱动。**以下命令会改写探针自身的应用区**，确认值是上一步输出的完整 64 位应用 SHA-256。

~~~powershell
python tools/linke_iap.py --firmware-dir $firmware --update-stock --confirm-board WCH-LinkE-R0-1v3 --confirm-sha256 '替换为应用的完整SHA256'
~~~

1. 启动前核对 RV 设备类型和版本。脚本拒绝降级、同版本重刷、额外管理接口、多个候选设备及直接从不明 IAP 设备开始。
2. 看到提示后，在 90 秒内用同一 USB 口把**同一支** LinkE 按住 IAP 键重新上电，蓝灯闪烁后松开。原厂引导没有可靠的板型或序列号确认机制。脚本检查原 USB 位置、`4348:55e0` 和两份描述符，不能识别被换到同一口上的同型板。普通 MCU ISP 的 `1a86:55e0` 不适用。
3. 写入和校验期间保持供电。每帧最多 60 字节有效数据，经 EP02 发出，EP82 收取两字节确认。短传输、错误应答或超时会立即停止，不会自动重写。发送结束命令后等待最多 20 秒，要求同口重新枚举并核对运行版本。失败时先检查日志和实际枚举状态，不能假定仍可正常启动。

## 自制镜像的偏移启动实验

在本项目根目录可以单独构建 `linke-slot`。预留开头 8 KiB 和末尾 1 KiB，按 `0x08002000` 链接。这个布局用来验证入口与向量，不证明原厂引导可以接受、验证或启动该镜像。

~~~sh
python apps/multi_probe/tools/build.py linke-slot --output build-slot-images
python apps/multi_probe/tools/linke_iap.py --slot build-slot-images/linke-slot.bin
~~~

本版 `linke-slot` 大小为 79,264 字节，RAM 为 29,208 字节。早期构建在 Unicorn 中检查了两种入口、`mtvec=0x200f` 和中断向量。这里只允许离线检查。还需同名 JSON，检查板型、应用标记、地址、SHA-256、两个入口及 103 个中断向量。偏移构建禁用板级整片写入 runner，`wch_board.py` 和 Studio 下载工程也拒绝把它当作零偏移镜像。暂不提供原厂引导写入自制应用的路径。

## 硬件范围

只查下载器时，在工具包根目录运行 `python tools/wch_info.py`。Windows 默认通过 32 位 WCH DLL 对端点 1 发送一次版本查询，不附加外接芯片。WinUSB 或 Linux 使用 `python tools/wch_info.py --libusb`，需要 PyUSB 和 libusb。实机原厂版本应以回包为准。本机读到 `82 0d 04 02 13 12 00`，原始版本 2.19（显示 V3.3），设备类型 0x12。独立 `-wch` 和 `multi` 内的 WCH 协议报告 2.12。原厂兼容身份的原始版本字段为 2.22，WCH-LinkUtility 显示 V3.6。它只用于主机兼容，不能用于选择厂商升级包。见 [原厂工具指南](native.md)。

`linke-full` 的静态 RAM 占用为 29,732 字节，32 KiB 中余下 3,036 字节。`linke-native` 占用 29,208 字节，余下 3,560 字节。运行时的栈余量仍需在实物上测量。要连 V003，请参考[实验构建接线和切换方式](swio.md)。

按 WCH-LinkSCH 第 1 页的 **WCH-LinkE-R0-1v3，CH32V305FBP6，Y1 12 MHz** 编写 [板定义与驱动补丁](../../../patches/zephyr-wch.patch)、[应用 overlay](../boards/wch_linke.overlay) 和 [上电处理](../src/ports/linke.c)。代码布局为 128 KiB Flash、32 KiB SRAM，主 PLL 使用 12 MHz × 12，USBHS 的 PLL 参考时钟使用 12 MHz ÷ 3。核对丝印、晶振和实际连接，USB 描述符、固件版本和 MCU ID 都不足以判定板卡修订。其他 Link、LinkW、LinkS、DAPLink 或板载简化版不适用。

| 信号 | 位置和处理 |
| --- | --- |
| USB D− / D+ | PB6 / PB7，HS 控制器。`linke`、`multi` 及 `vivado` 身份支持 HS，`wch-native`、`linkdap` 和 `linke-wch` 使用 FS |
| SWDIO / SWCLK | PA13 / PA14，与自身 SDI 共用。PB13 与时钟同网，PC6 通过 1 kΩ 接数据线，保持输入 |
| JTAG TDI / TDO，目标 nRESET | PB15 / PB14，PC8。PC8 是对外复位输出 |
| VCP TX / RX | USART3 PB10 / PB11 |
| 维护按键、蓝灯 | S1 PC7 低有效、D2 PC9 低亮。S2 的 PD1 与晶振共用，不作按键 |
| 3.3 V / 5 V 输出使能 | PA5 / PB12 为 CH217A 低有效 EN。启动早期先预置高电平再切输出，默认关闭，标准版仅 `linke-native` 在 WCH 身份接受明确的目标供电命令，使用同一配置的 `linke-swio` 和 `linke-slot` 也带此功能 |

CH32V305FB 的 PA1/PA5、PA9/PA13、PA8/PC9 在封装内共用焊盘。保留 PA1、PA9、PA8 输入。软件尚未启动时板上的下拉可能使电源开关短暂导通。外部供电时不要相连两块板的 3V3、5V 输出，也不要用 PC8 给 LinkE 自身复位。

`linke-native` 仅在目标空闲时处理原厂软件的 3.3 V 和 5 V 命令。启用输出前应核对开关电路和外部接线，USB 切换或取消配置会关闭两路。`linke-full` 可以进入两种原厂兼容身份，始终关闭这两个输出。

## 先检查能否恢复

1. 从待改造的 LinkE 拔掉 V303 和其他下游目标。另一支支持 CH32V30x 的 RV 下载器作为主机侧探针。两块板的 GND、SWDIO、SWCLK 同名相连。确认双方电平为 3.3 V，待改造板可以用单独的 USB 供电线供电，数据线不接电脑。供电只选一路，防止反灌。
2. 原厂板按 WCH-LinkUserManual 第 6 节的双线离线连接方式让目标进入维护状态。先按住目标 S1 再上电，核对蓝灯和具体板型。电脑只枚举一支工作在 RV 模式的下载器。不要执行整片解锁或改选项字节。
3. 以下 PowerShell 在解压的工具包根目录执行。仓库内执行时把 `tools/` 改成 `apps/multi_probe/tools/`，镜像可以用 `build-multi-probe/firmware/` 下的对应文件。只有最后单列的 `install` 会发出擦写命令。

```powershell
python tools/wch_board.py identify
python tools/wch_board.py check firmware/linke-native.bin
python tools/wch_board.py backup linke-original.bin
Get-FileHash -Algorithm SHA256 linke-original.bin
```

核对 `External target`，应为 CH32V305FBP6，`DEVID & 0xffffff0f == 0x30520508`。`USB adapter` 打印的是另一支下载器。脚本检查 OBR 读保护、容量、外接 UID、QingKe 启动向量和镜像内板名。`check` 会短暂停核后恢复。若已读保护、读不出有效信息、不能确认板型或没有原厂恢复途径，在此停止。程序不尝试解除保护，不能保证原厂 LinkE 都可直接改刷。

备份仅含代码区，**不含**选项字节、厂商系统 ROM 或所有出厂状态。为恢复保留独立下载器、原机备份和与板型匹配的厂商离线固件。不要把代码区备份当成在线 IAP 包。[USB 自恢复和外部救援](rollback.md)只接受核实过的完整原厂镜像。

## 显式安装和后续维护

下面是会覆盖外接芯片代码的独立操作。仅在上述条件都成立、已决定替换目标固件时使用。输入 24 位十六进制的 **External target UID**，用一个尚不存在的备份文件名。示例安装以 WCH-LinkRV 启动的完整镜像，含两路 CDC 和 HID。需要以通用 OpenOCD 启动且禁用软件供电时，两处均改为 `linke-full.bin`。只安装精简 WCH 兼容模式时，把两处待检和待装文件均换成 `linke-wch.bin`。

```powershell
$uid = Read-Host 'External target UID'
python tools/wch_board.py install firmware/linke-native.bin --backup linke-before-install.bin --confirm-uid $uid
```

- 全程保持目标 S1 按下。脚本在每个读写会话重新核对适配器、目标 ID、UID、OBR 和容量。安装时若 `OBR.OPTERR` 置位会停止。脚本会另存一份完整代码区，拒绝已存在的备份路径、短读和首 4 KiB 全空的备份。文件落盘校验后，在实际写入会话里先用 `verify_image` 核对备份与目标是否仍然匹配。主机按 WCH OpenOCD 的 1,024 字节扇区显式补 `0xff`，通过备份校验后才调用 bank 0 写入。本版 `linke-full.bin` 与 `linke-native.bin` 各 125,492 字节，含填充区及高地址恢复代码。安装时再补 460 字节，校验和读回都覆盖 125,952 字节。协议中的 256 字节是传输页大小。驱动可能擦除整个用户代码区。写后在停核状态再次执行 `verify_image`，再读回全部写入字节由主机比对。
- 失败后保留备份及日志。错误分支尝试停核，下载器断开时芯片仍可能恢复执行。保持 S1，断电，检查线序和电压后重新确认芯片状态。不要自动重试擦写。
- 新固件上电时按住 S1，蓝灯慢闪停留在维护状态，保留自身 SDI，不启用 USB 和目标 UART。晶振起振超时则快闪。断电、拆掉外接下载器、松开 S1 再上电，才进入正常工作。正常启动通过 AFIO 临时释放自身调试引脚，复位恢复，代码不会写选项字节。更换 Multi-Probe 版本仍按此接线。回到原厂可直接从新版固件运行[自恢复工具](rollback.md)。
- `install` 使用原始 `target/wch-riscv.cfg`，写 BIN 的 bank 偏移为 0，核对目标使用 `0x08000000`。不要把 `--cfg` 指到为 Zephyr ELF 准备的非零基址配置。
- 早期构建的安装流程已做离线保护测试和两次 V305FB 模拟安装。`wch-x86` 配合测试 DLL，另用 `wch-multi` 的同一静态库重链接虚拟 USB。两条路径都核对了备份、外接芯片 UID、容量、选项状态，写入 79,088 字节并回读含填充的 79,872 字节。详见[验证记录](validation.md)。早期实机接线是原厂 LinkE → V303，本次没有已连接的探针可做上板确认。不要把本节视为已经在原厂实物上验证的恢复保证。

## 让现有 V303 充当第二支下载器

这是一种可选接法。它要求 V303 的 PA11/PA12 已实际接到可传数据的 USB 口，并且允许用新程序覆盖 V303。**两个阶段分别写不同的芯片**。在不能覆盖 V303、没有可用数据口或不能恢复原厂 LinkE 时，保留现有接线即可。`303-ram.bin` 只在 SRAM 提供串口 DAP 自检，不能代替下面的 USB 下载器。以下流程没有在这两块实物上执行。

### 第一阶段，原厂 LinkE 给 V303 下载

保持原厂 RV 身份。LinkE 接 V303 的 PA14（CLK）、PA13（DIO）和 GND。选择默认使用通用 VID/PID 的 `303-full.bin`，避免两支下载器使用相同的原厂标识。用工具包根目录的 PowerShell 分别执行以下只读检查。核对 `External target` 是 CH32V303VCT6，备份文件名不能已存在。`backup` 会停核读取完整的代码映射，读取完成后恢复运行。

~~~powershell
python tools/wch_board.py identify
python tools/wch_board.py check firmware/303-full.bin
python tools/wch_board.py backup v303-original.bin
Get-FileHash -Algorithm SHA256 v303-original.bin
~~~

只有允许覆盖 V303、已核实容量和原程序恢复方法时才执行下一条安装命令。这里输入的是 **V303 的 UID**。`install` 还会另存一份写入前备份。

~~~powershell
$v303Uid = Read-Host 'V303 external target UID'
python tools/wch_board.py install firmware/303-full.bin --backup v303-before-install.bin --confirm-uid $v303Uid
~~~

### 第二阶段，V303 给待改的 LinkE 下载

1. 断电，拆除第一阶段全部调试线、VCP 和供电线。将 V303 自己的数据 USB 口接电脑。确认 V303 单独枚举为 `2fe3:0206`，接口 0 使用 WinUSB，管理 HID 和管理 CDC 可用。先在无目标状态执行下面的管理命令。出错就停止。

~~~powershell
python tools/probe_ctl.py drivers
python tools/probe_ctl.py list
python tools/probe_ctl.py usb multi
python tools/probe_ctl.py mode wch
python tools/probe_ctl.py status
~~~

2. 两块板断电时连接下表三根线。V303 的 PA13/14 是它自己的调试口，不能继续用作探针输出。仅连接 3.3 V 逻辑。待改的 LinkE 使用独立供电，USB 数据不接电脑。不要连接两块板的 3V3、5V 输出，不接 PC8 或任何复位输出。

| 作为下载器的 V303 | 待改的 LinkE R0-1v3 |
| --- | --- |
| PA1 | SWCLK，PA14 |
| PA0 | SWDIO，PA13 |
| GND | GND |

3. 在目标 LinkE 按住 S1 并按厂商手册确认维护状态，保持按住。V303 重启后默认回到 `multi/openocd`，这个模式也允许 WCH 命令。下列命令明确使用 `--multi`，只选择通用身份的 Multi-Probe。旧 WCH 分支可能根据 `multi` 的兼容版本字段打印 `WCH-Link-CH549`，用 USB 序列号和 `External target` 识别两块板。此时外接目标必须变成 CH32V305FBP6。

~~~powershell
python tools/wch_board.py --multi identify
python tools/wch_board.py --multi check firmware/linke-native.bin
python tools/wch_board.py --multi backup linke-original.bin
Get-FileHash -Algorithm SHA256 linke-original.bin
~~~

4. 核对本页的板号、供电、容量、读保护、备份和恢复条件。确认有权使用对应 USB 标识并决定替换原厂程序后，重新输入 **LinkE 主控的 UID**。不要复用 V303 的 UID 或第一阶段的备份文件名。下面这一步会覆盖 LinkE 的原程序。

~~~powershell
$linkeUid = Read-Host 'LinkE external target UID'
python tools/wch_board.py --multi install firmware/linke-native.bin --backup linke-before-install.bin --confirm-uid $linkeUid
~~~

保持 S1 直到关机。安装确认成功后，两板断电并拆开连线。松开 S1，单独连接 LinkE 的数据 USB，检查 `python tools/probe_ctl.py usb` 和 `python tools/wch_info.py`。保留能工作的 V303 及两块板各自的备份，作为后续离线维护手段。

## 从源码编译 Windows OpenOCD

Windows 中使用 WCH 的 `WCHLink_A64` 内核驱动时，用户态的 `C:\Windows\SysWOW64\WCHLinkDll.dll` 仍是 x86。这里使用 i686 MinGW 交叉编译，匹配该 DLL。WCH 程序启动失败时先检查 DLL 位宽和 RV 模式。不要覆盖系统 DLL 或更换原厂下载器的 USB 驱动。普通 CMSIS-DAP 版使用 libusb，不使用该 DLL。

Linux/WSL Ubuntu 准备 `build-essential autoconf automake libtool pkg-config gcc-mingw-w64-i686 git curl bzip2 python3`。在本项目根目录执行下列命令。工具包的脚本位于 `tools/`。各输出目录分别保留脚本、可执行文件和许可。

```sh
export SOURCE_DATE_EPOCH=1798588800
bash apps/multi_probe/tools/build_wch_openocd.sh build-probe-tools/wch-x86 wch
bash apps/multi_probe/tools/build_wch_openocd.sh build-probe-tools/wch-winusb wch-winusb
bash apps/multi_probe/tools/build_wch_openocd.sh build-probe-tools/wch-multi wch-multi
bash apps/multi_probe/tools/build_wch_openocd.sh build-probe-tools/dap-rebuilt dap
bash apps/multi_probe/tools/linke_rv/build.sh build-probe-tools/linke-rv.exe
```

- [WCH OpenOCD](https://github.com/cjacker/wch-openocd/tree/2b6802dde74a9560bdfb6eeecb6aff8a13cf8139) 固定 `2b6802dde74a9560bdfb6eeecb6aff8a13cf8139`。可设置 `WCH_OPENOCD_SRC` 指向含该提交的仓库。脚本在临时目录补 Jim Tcl 0.80 模板、规范行尾并增加 DLL 加载失败检查。三套 WCH 构建都用 Git 应用同目录的 `wch-write.patch`，修复短传输、应答失败、读保护状态未知、尾部补齐和失败后仍复位的问题。`wch_board.py` 默认寻找同包的 `wch-x86/openocd.exe` 或本树的 `build-probe-tools/wch-x86/openocd.exe`。可在子命令前用 `--openocd PATH --cfg PATH` 指定。
- `wch-multi` 只匹配 `2fe3:0206` 或 `2fe3:0207` 的 WinUSB 接口 0，适用于完整固件的 `multi` 身份。`python tools/wch_board.py --multi identify` 会短暂停核并读取外接目标。这个版本兼容 HS 的 512 字节 bulk 最大包和 WCH 的 64 字节记录。`2fe3:0207` 没有透传 UART，不能用 `ram-test`。`linke-rv.exe` 通过原厂驱动为上游 OpenOCD 提供双线或 [V003 单线](swio.md) DMI，需结合 `--wch-link` 或 `--stock-linke` 使用。
- 若电脑上的下载器已经是 Multi-Probe 的 `303-wch` 或 `linke-wch` 模式，且接口 0 绑定 WinUSB，可以用 `python tools/wch_board.py --winusb identify`。这个变体用 WCH 分支的 libusb 路径，只请求接口 0，保留其余 CDC 接口。需要先核实下游目标供电、S1 和调试线。它与 DLL 版均要求电脑只接一个 `1a86:8010`。该路径目前做过构建和配置检查，尚未在运行自制固件的实物上验证。
- [上游 OpenOCD](https://github.com/openocd-org/openocd/tree/3afb6b9124348ddcf9937990b5468fbe36e496a6) 固定 `3afb6b9124348ddcf9937990b5468fbe36e496a6`，Jim Tcl `825be07871b84ec5a7f098b2fe7990db612a6f98`，提供 CMSIS-DAP USB bulk、TCP 和 remote_bitbang。上述构建均使用 libusb 1.0.27。
- 将 `WCH_SOURCE_CACHE` 设为解压后的 OpenOCD 源码归档目录，可复用 `wch-openocd-src.tar`、`jim-release.tgz`、`openocd.tar.gz`、`jimtcl.tar` 和 `libusb-1.0.27.tar.bz2`。归档包含编译脚本，不含 WCH 驱动 DLL。`JOBS` 控制并行数。

可设置 `SOURCE_DATE_EPOCH=1798588800` 固定版本时间。此批次在 Ubuntu 中用 MinGW 编译三种 WCH 模式，Windows 上只核对版本和离线配置。完整包的 `validation/windows-programs.txt` 记录检查结果。`validation/history/openocd-rebuild.txt` 记录早期构建的两次编译结果。更换工具链后哈希可能不同。
