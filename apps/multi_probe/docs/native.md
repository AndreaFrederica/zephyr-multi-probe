# 用 WCH-LinkUtility 和 OpenOCD 操作同一支探针

**原厂工具现在有两种兼容身份。** RISC-V 目标使用 `wch-native`，ARM 目标使用 `linkdap`。要用上游 OpenOCD 的通用 SWD、JTAG 或 CH32 桥，切到 `multi`。这三种身份可以在同一份固件内来回切换。调试走 USB bulk，切换走独立的管理 CDC 或 HID。原厂 LinkE 的串口只透传目标 UART。

## 先选对运行探针程序的板子

| 实际运行 Multi-Probe 的主控 | 上电就用 WCH-LinkRV | 上电就用通用 OpenOCD | 接线要点 |
| --- | --- | --- | --- |
| CH32V303VCT6 EVT | `303-native.bin` | `303-full.bin` | 下载器接 PA13/14。探针工作时另接 V303 自身 PA11/12 的 USB 口，PA1 接下游 CLK，PA0 接 DIO |
| CH32V307V EVT-R1 | `307-native.bin` | `307-full.bin` | 32 KiB RAM 布局。USBHS 在 WCH 身份下使用 FS |
| WCH-LinkE R0-1v3，CH32V305FBP6，12 MHz | `linke-native.bin` | `linke-full.bin` | 需要独立的第二支下载器。请先读 [安装、备份和 S1 恢复](linke.md) |

**原厂 LinkE → V303 这套接线的写入目标是 V303。** 这个场景选 `303-native` 或 `303-full`。不能把 `linke-native` 下载到 V303。确认下游逻辑电平、共地和供电，目标有自己的电源时断开两路电源输出线。两支探针同时使用相同的原厂 VID/PID 时，原厂程序可能打开另一支，测试前只保留需要的那一支数据连接。

`pico-full` 和 `nrf52840-full` 也包含切换代码。带目标 UART 的移植板需要 7 个 IN、4 个 OUT 端点以及 EP0，USB 控制器还要能交换 IN 端点 2 和 3 的用途。`nrf-dongle-full` 没有目标 UART，只提供 `multi` 与 `maintenance`。独立 `-wch` 镜像没有管理 CDC、HID 和 LinkDAP。使用 WCH 标识前请确认硬件与使用授权。自有产品应使用自己的 USB 标识，关闭 `CONFIG_PROBE_LINK_IDENTITIES` 可以去掉 WCH 身份切换。

**V003 目标使用单线。** 原厂 LinkE 可保留现有固件。自制探针用 [`303-swio` 或 `linke-swio`](swio.md) 实验版，默认连接目标 PD1。退出调试后，`python tools/probe_ctl.py wire rvswd` 可把同一份固件切到双线，`python tools/probe_ctl.py --port auto wire swio` 切回单线。选线不会改变 USB 身份。标准镜像没有该选项。

## 选择 USB 身份

以下命令在完整 Windows 包的根目录执行。在本项目根目录把 `tools/` 换成 `apps/multi_probe/tools/`。优先用 HID。先结束当前调试会话并关闭占用对应串口的程序。每次切换后，工具会匹配原序列号，检查设备标识和固件的回读结果。

~~~powershell
python tools/probe_ctl.py list
python tools/probe_ctl.py usb
python tools/probe_ctl.py usb wch-native
python tools/probe_ctl.py link-check
~~~

看到 `PASS wch-native` 后可以启动 WCH-LinkUtility。退出后可改用管理 CDC 把探针切到 ARM，再确认 USB 接口。

~~~powershell
python tools/probe_ctl.py --port auto usb linkdap
python tools/probe_ctl.py usb
python tools/probe_ctl.py link-check
python tools/probe_openocd.py --wch-link --target ch32f --check
~~~

`link-check` 只查询当前原厂兼容身份。它核对同一序列号的管理 HID、管理 CDC、设备标识和版本应答。Windows 上还检查复合设备、MI_00 调试驱动和其余三个接口是否已启动。它不打开目标串口、不切换模式、不连接下游芯片。RV 使用厂商驱动查询 `01/81`，Linux 使用 libusb。ARM 使用 `02/83` 查询原厂版本，通过 `01/81` 再核对 CMSIS-DAP 的序列号、SWD 能力和 64 字节包长。`PASS linkdap` 表示这两条查询都已通过。上电后若驱动正在安装，先等 `drivers` 显示接口已启动。

可单独用 `python tools/wch_info.py` 查 RV 版本，ARM 对应 `python tools/wch_info.py --linkdap` 和 `python tools/dap_info.py --linkdap`。原厂 LinkE 没有 Multi-Probe 管理接口，不能使用 `link-check`。原厂固件的 DAP 产品字符串可能不同，`dap_info.py` 只校验本项目的实现。

回到通用模式，运行管理接口自检。`--check` 仅解析目标脚本，实际连接时去掉这个参数并换成正确的目标名称。

~~~powershell
python tools/probe_ctl.py usb multi
python tools/probe_ctl.py mode openocd
python tools/probe_ctl.py selftest
python tools/probe_openocd.py --target ch32 --check
~~~

- `usb` 会断开并重新枚举。串口号可能改变，原来的句柄会失效。`usb-test` 依次测试本板支持的身份，再恢复原身份和调试模式。带目标 UART 的完整固件可用 `python tools/probe_ctl.py usb-test --check-tools` 在两个原厂身份各执行一次 `link-check`，也可以把 `--port auto` 加在 `usb-test` 前用管理 CDC 发起。两种循环测试都只在断开下游供电线、允许 USB 重连时运行。重复 `usb multi` 时如果已在该身份，当前的协议锁定保持不变。
- `mode` 只选择当前身份允许的调试协议，USB 不重连。`multi` 下的 `mode wch` 仍保留 Multi-Probe 的 VID/PID，供 `wch-multi` 使用。原厂工具需要 `usb wch-native` 或 `usb linkdap`。`status` 中的 `active` 显示当前占用者，遇到 `ERR busy` 先关闭调试客户端。
- 管理口 115200 8N1，接受 `help`、`usb`、`usb multi`、`usb wch-native`、`usb linkdap`、`usb maintenance` 和 [协议命令](openocd.md)。用回车或换行结束命令。多支 Multi-Probe 可在子命令前加 `--serial 序号`。`maintenance` 会停用调试 bulk，仍允许管理与目标串口透传。它和按住 S1 上电进入的硬件恢复状态不同。
- MCU 复位后按镜像恢复默认身份。切换时不写选项字节或非易失存储。若驱动首次安装耗时超过工具的等待时间，请先检查 `list` 和 `usb`，避免重复下发命令。

## WCH-LinkUtility 3.0、3.1、3.4 的操作

下表汇总三个版本与早期探针构建的虚拟 USB 联调。此次源码修复后未重跑 GUI。3.0.0.0 覆盖 V303、F103、F203，3.4.0.0 另覆盖 V003、V203、V203CCT6、V208、V307、V305FB、V317。三个版本都测试了原厂菜单内的切换、下载及 F11。3.4.0.0 来自 [MounRiver Studio Windows 3.2.0](https://www.mounriver.com/download/) 的工具组件，组件说明标的是 3.4.1，这里使用 EXE 文件版本。原版程序连接的是隔离的虚拟 USB 总线，实验边界见 [验证记录](validation.md)。

1. 检查窗口底部 Active WCH-Link Mode。RISC-V 选 WCH-LinkRV，ARM 选 ARM-WINUSB。探针空闲时可直接在原厂工具里用 Set 切换这两种身份。完成重新枚举后用 Get 确认。也可以先退出原厂工具，用上面的管理脚本切换。
2. 在 Core、Series 里选择与**下游芯片**一致的系列。先执行 Target → Query Chip Info 和 Query Chip Read-Protect Status。只有已确认目标可写、备份可靠且允许覆盖代码时，才进行后面的下载操作。
3. 用已知程序和地址做独立 Verify，可以先验证只读路径。要下载时选择文件，核对起始地址、芯片容量和操作勾选项。内部 Flash 的测试地址为 `0x08000000`。下载后检查每个步骤的日志，再单独 Verify 或读回。使用 F9、F10、F11、F12 时分别对应擦除、编程、校验、复位。
4. **V305FB 取消 Erase All**，勾选 Program、Verify、Reset and Run。此版本 GUI 对模拟 V305FB 显示不支持整片擦除，在下发擦除指令前就停止。单独 Program 和上述组合操作均可走按页编程。即便工具显示更大容量，V305FB 实际写入上限按 128 KiB 控制。不要通过更改型号来跳过检查。
5. CH32F103/F203 使用 ARM-WINUSB。需要覆盖旧内容时，先确认可擦除并执行明确的 Erase 操作。单独 Program 遇到需要先擦除的半字会报错。擦除或单独编程后可能保持停核，确认内容后用 Reset 恢复。

| 目标模型 | 在原版 GUI 中检查的行为 |
| --- | --- |
| CH32V303 | 查询芯片信息、读取 ROM/RAM 分配、读保护查询、单独及组合擦写、读回、复位、SDI printf、跨 4 KiB 校验、错一字节和写入故障后的恢复 |
| CH32V203、CH32V208、CH32V307、CH32V317 | 识别、整片擦除、编程并校验、复位、单独校验、独立快照 |
| CH32V203CCT6 | 在 3.4 选 `CH32V205/3CCT` 及双线，436 字节下载和单独 F11。单线配置在编程前失败 |
| CH32V003F4P6 | 在 3.4 用 [单线实验版](swio.md) 的模型，620 字节下载和单独 F11，10 页，核对 16 KiB 和边界外数据 |
| CH32V305FB | 识别、单独编程和校验、跳过整片擦除后的组合下载、复位、保留未声明的页尾。3.4 测早期构建的 `linke-native.bin` 的 78,828 字节，下载和 F11 各 308 页、20 次应答，后续区域未变 |
| CH32F103、CH32F203 | 识别、整片擦除、SWD 半字编程、校验、256 字节读回、复位、末字节错误和 64 KiB 快照比对 |

**在 Utility 看原始数据。** 选择菜单 `View → Read Chip Flash`，`MCU flash addr` 填 `08000000`，`Size` 填 `10`（十六进制）。在 V305FB 模型上，3.4 读取了与镜像一致的 16 字节。旧实现也显示 `Succeed`，数据却按 32 位字反转。单独 F11 校验使用的命令和读取窗口不同。建议再与文件开头比较。见[两套公开主机源码与发送端](protocol.md)。

~~~text
BIN 及修复后的窗口  B7 02 00 08 67 80 82 00 6F 00 40 1A B8 01 00 08
修复前的窗口        08 00 02 B7 00 82 80 67 1A 40 00 6F 08 00 01 B8
~~~

**要用 BIN 和 HEX 交叉校验时选 `.flat.hex`。** 15 份 WCH Flash 预设均有对应的连续 HEX。3.4 在 V303 模型用当时的 `303-native.flat.hex` 下载，对同一 HEX 单独按 F11，再换用 `303-native.bin` 按 F11。三次操作各传 306 页、收到 20 次状态应答，每次都独立读取 480 KiB，前 78,272 字节与 BIN 完全一致。普通 `.hex` 保留链接器的空隙，3.4 可把空隙填成 `00`，BIN 则为 `FF`。选择普通 HEX 或 ELF 时请保持下载和校验格式一致。

3.4 的 Series 对 V208 选 CH32V20X，对 V317 单独选 CH32V317。两种目标均已验证 4,631 字节下载与 F11 校验。V317 通过 `0x86` 标识，GUI 上传 512 字节例程，MounRiver OpenOCD 上传 448 字节，[另一个公开分支](protocol.md) 发 440 字节。另给 F203 提供了末字节不同的校验文件，工具报错且 64 KiB Flash 内容未变。

**V203CCT6 要手动选双线。** 在 WCH-LinkUtility 3.4 选择 `CH32V205/3CCT` 后选择 `2-wires serial debug interface`。该系列默认的单线选项与当前双线接法不匹配。带 `wire` 命令的探针也要选 `rvswd`。V003 则需选单线，探针端选 `swio`。

**请看每一步的日志。** 有些流程会额外请求修改代码保护。固件拒绝这些命令，GUI 仍可能显示总体成功。保护状态、ROM/RAM 分配可以查询，受保护目标请停止操作。当前不支持写选项字节、将自制探针作为原厂升级设备、外置 SPI Flash/QE、RF 配置或全部 WCH 系列。原厂 LinkE 本体有独立的[升级文件检查和主机端 IAP 工具](linke.md)。`02 16 12 00/01` 是兼容用的版本与类型字段，原厂工具显示 V3.6，不能据此判断原厂固件版本或选择升级文件。

## USB 与 Windows 驱动

| 身份 | VID/PID | 接口 0 | 端点和限制 |
| --- | --- | --- | --- |
| `multi` | `2fe3:0206` 或 `0207` | WinUSB，CMSIS-DAP v2 和 WCH | `01/81` 命令、`02/82` 数据，允许 SWD、JTAG 或双线桥，取决于引脚 |
| `wch-native` | `1a86:8010` | Windows WCH RV 驱动，接口类 `ff/80/55` | `01/81` 命令、`02/82` 数据。FS，64 字节记录，不给 RV 接口发布 WinUSB 的 MS OS 描述符 |
| `linkdap` | `1a86:8012` | WinUSB，CMSIS-DAP v2 | `01/81` 物理 SWD/JTAG，`02/83` 原厂 ARM 命令与数据。目标 CDC 通知端点改为 `82` |
| `maintenance` | 同 `multi` | 暂停调试 | 可通过管理接口恢复 |
| `vivado` | `0403:6010` | FTDI D2XX，MPSSE | 支持四线 JTAG 且带目标 UART 的新版 `full`。A 为 `02/81`，B 为 `04/83`。见 [Vivado 直连](vivado.md) |

Windows 连接后先运行 `python tools/probe_ctl.py drivers`。多支设备可以用 `python tools/probe_ctl.py --serial 序号 drivers`。这是只读的 PnP 枚举，按父设备关联各个接口，不会打开调试口或串口。`CHECK` 行提示绑定异常或歧义。出现 `no management pair detected` 时，先区分原厂固件和精简 `-wch`。确认自制完整固件请使用 `python tools/probe_ctl.py usb`。

带目标 UART 的通用、维护和两个 WCH 身份按 MI_01 目标串口、MI_03 管理 CDC、MI_05 管理 HID 排列。`usb vivado` 下 MI_01 为 FTDI B 串口，管理 HID 移至 MI_02，管理 CDC 仍为 MI_03。两个 WCH 身份及 Vivado 身份下，`probe_ctl.py` 要求同序号的管理 HID 返回 Multi-Probe 签名，才会把 MI_03 当作管理串口。原厂设备只适用其自身管理方式。不要把整个复合设备、CDC 或 HID 绑定成 WinUSB。本包的 x86 桥和独立命令行工具使用厂商驱动提供的 WCHLinkDll.dll。64 位 Studio 的下载组件使用配套的 64 位 DLL。曾把同 VID/PID 的独立 `-wch` 接口绑定 WinUSB 的主机需要特别核对接口 0 的驱动。脚本不会更换系统驱动。

## MounRiver Studio 3

在完整工具包根目录运行，换成本机安装路径、外接目标上已有程序的 ELF 和一个新目录。原厂 LinkE 接 V303 时用 `ch32`，`--mcu` 选择 V303。F103 或 F203 需切到 ARM-WINUSB，改用 `ch32f`、对应的完整型号和 ARM ELF。

~~~powershell
python tools/mrs_workspace.py --mrs "D:/MounRiver Studio" --list-mcus
python tools/mrs_workspace.py --mrs "D:/MounRiver Studio" --target ch32 --mcu CH32V303VCT6 --elf "D:/work/app.elf" --output "D:/work/app-debug"
~~~

**只加载符号也可能改写 Flash。** `symbols-only` 跳过程序下载。WCH 的 RISC-V OpenOCD 在 CH32V003 和 CH32V203C8T6 上会把硬件断点请求改为软件断点，在其他目标上也可能在硬件资源耗尽时改写 Flash。断点写入要擦写整页，断电或强制退出会留下断点或损坏该页。退出前先清除断点，等调试器完成恢复。要求 Flash 保持不变时，连接前清除 IDE 保存的断点，避免运行到行、跨函数单步等可能设置临时断点的操作。可改用本项目上游 OpenOCD 的 `--target ch32` 配置，它只使用硬件触发器。

第一条只列本机 SDK 中能识别的模板。`CH32V203CCT6` 在原厂 SDK 的 V203 目录，编程类型为 `CH32V205`。使用 `wch-native`，按完整型号选双线模式。它有固定的 256 KiB Flash 和 32 KiB RAM，不使用可变分区查询。第二条为 V303 创建工程。

1. 在 Studio 关闭 **Build Before Debug**，打开 `app-debug/symbols-only/.mrs/MultiProbe.mrs-workspace`。Windows 3.2 请直接打开这个工作区，避免原厂扩展缺少工程配置。生成器不会修改全局设置。
2. 只接一支匹配的探针，退出 WCH-LinkUtility。运行任务 `Multi-Probe | Start MRS OpenOCD`，看到端口 3333 正在监听后执行 **Start Debug**。默认只读本地符号，不下载，连接可能停核。
3. 确认整片允许覆盖并已备份时，可在生成命令加 `--add-download` 并改用另一个新目录。打开其中的 `ERASE-FLASH/.mrs/EraseFlash.mrs-workspace`。运行 OpenOCD 任务后用 **Start Debug** 下载并停核，或先关闭 OpenOCD 再用 **Download** 下载 BIN、校验并复位运行。RISC-V 调试从 `image.elf` 读取符号，写入显式补齐到 256 字节页的 `load.elf`。Download 使用原长度 `image.bin`。V003 需准确型号、RV32E ABI 和 `1-wire serial`，实际编程页为 64 字节，详见[单线说明](swio.md)。重新编译或从旧版工作区升级后需重新生成下载工程。

这两种下载都没有 UID 保护。V305FB 取消 Erase All 只影响 Download，不能约束 GDB。给 LinkE 本体改刷请走[带备份的独立下载流程](linke.md)。SDK、SVD、源码、地址和 `--gdb` 选项见 [Studio 操作指南](openocd.md)。

## 原厂 OpenOCD 与 GDB

[MounRiver 工具链](https://www.mounriver.com/download/) 随附的 OpenOCD 2.16（Windows，Wine 下运行）和 2.8（Linux x64）均已在 V003、V203、V203CCT6、V205、V208、V303、V305FB、V307、V317、F103、F203 模型上验证常用下载操作。另用原厂 GCC 编译 V307 GPIO_Toggle 示例，两版原厂 GDB 均能按零地址下载、核对四个节、定位主函数。V303 和 F203 完成了小型 ELF 下载、`compare-sections`、硬件断点、单步及恢复。V003 的四组 ID、完整 16 KiB 和断点限制见[单线指南](swio.md)。

两版 OpenOCD 在 V303、V305FB、V307 模型分别下载整份 Zephyr ELF，均通过 `program verify reset` 和独立读回。ELF 的节间空隙分别有 8、4、2 个字节，写入的是 `00`，BIN 中为 `FF`。需要完全相同的字节请使用 BIN 或连续 HEX。带符号的 ELF 留给 GDB 加载符号。

原版 Studio 3.2 在 Windows Sandbox 内执行原厂 Download 命令，覆盖 13 种目标。Linux 3.0 在 16 种型号上执行 Download 和 Start Debug。V003F4P6 的 32 位和压缩断点分别验证，一共 17 次调试。两者使用虚拟硬件。具体输入和完整快照核对见[验证记录](validation.md)。真实使用前可用 `--list-mcus` 检查本机 SDK 是否有对应工程模板。

直接运行 `python tools/probe_openocd.py --mrs "D:/MounRiver Studio" --target ch32 --elf path/to/your.elf --check` 可核对安装路径和 Flash 地址。ARM 换成 `ch32f`。在 [调试指南](openocd.md) 中查看连接方式。零地址的 WCH 例程和 Zephyr 的 Flash 链接地址不同。省略 `--elf` 时默认按 Zephyr 使用 `0x08000000`。

WCH 原版 2023-05-05 的 `wch-riscv.cfg` 已在 V303 模型验证，`wch-arm.cfg` 已在 F103、F203 模型验证。覆盖从 Flash 起始地址下载完整 BIN、校验、复位、RAM、寄存器和单步。GDB 另在 V303 和 F203 检查。原厂脚本的 `detach` 可能留下停核状态，想继续运行请显式执行 `monitor resume` 并检查状态。Studio 3 调试扩展另测，未测试自动升级。

用工具包的上游 OpenOCD 只检查目标时，按 USB 身份和接线选择以下一条命令。第一条用于 RV 身份的双线 V203、V205（含 V203CCT6）、V208、V303、V305、V307、V317，第二条用于 ARM-WINUSB 的 CH32F103 或 F203。`multi` 身份下省略 `--wch-link`。两条检查都会短暂停核，读取 ID、PC 后恢复。去掉 `--inspect` 会启动 GDB 服务，配套脚本默认在 GDB 断开时尝试恢复运行。

~~~powershell
python tools/probe_openocd.py --wch-link --target ch32 --inspect
python tools/probe_openocd.py --wch-link --target ch32f --inspect
~~~

上述两条命令默认使用上游调试配置。**使用带 Flash 驱动的 GDB 服务**时，改用 [WCH 后端和匹配的地址](openocd.md)。例如 `python tools/probe_openocd.py --backend wch --wch-link --target ch32 --check` 只检查 RV 配置，ARM 把 `ch32` 换成 `ch32f`。要给 CH32F 从 `0x08000000` 写入完整 BIN 可以使用 WCH-LinkUtility 或 WCH 分支。驱动可能擦除整个代码区，不能依赖它保留引导区。

## 原厂协议、OpenOCD 与串口

- 原厂工具和 WCH 分支 OpenOCD 共用设备，先退出另一方。使用 `wch-native` 配合 Windows 原厂驱动时，运行 `python tools/wch_board.py identify` 查询受支持的外接目标。`wch-x86/target/wch-riscv.cfg` 的 Flash bank 基址为 **0**，在这个配置下原始 BIN 的 bank 偏移用 `0x0`。上游 `ch32` 脚本只用于调试，没有声明 Flash bank。使用 `--wch-link` 与旧的 `--stock-linke` 等价。详见 [OpenOCD 和 GDB](openocd.md)。
- RV 模式的 SDI printf 转到**目标串口**。启用后打开目标 VCP 并置 DTR，目标固件需要使用 WCH EVT 或 ch32fun 的 DATA0/1 邮箱格式。只有空闲、内核运行且没有启用自动执行时才轮询。关闭功能后恢复纯 UART 透传。二进制通信期间请保持 SDI printf 关闭。
- 仅 `linke-native` 打开板级输出控制。PA5 控制 U4 的 3.3 V，PB12 控制 U3 的 5 V，均低有效。程序早期关闭两路，USB 取消配置、切换身份时关断。上电初期外部下拉可能让电源短暂导通。没有电压测量和防反灌保证，不要把两路电源相连。调试会话占用期间会拒绝控制命令。其他预设没有开启这两个电源开关。
- RV 下载在声明区域内按 256 字节页处理，每 4 KiB 和结束时返回状态。传输补齐字节不会覆盖声明范围以外的内容，**主机已经计入长度的对齐字节仍会写入**。WCH-LinkUtility 对 4,631 字节文件声明了 4,632 字节。WCH 2023-05-05 版 OpenOCD 对同一文件声明 5,120 字节，发送两批 4,096 字节数据。固件允许最后一批提前读应答或继续补齐到 4 KiB。ARM 每 128 字节编程并读回。原厂私有下载命令会丢弃上传的编程例程，由固件自己访问目标。OpenOCD 通过 DMI 或 CMSIS-DAP 写入目标 RAM 的程序由目标内核执行。
- 未完成的 RV 数据传输约 10 秒后释放接口，ARM 传输约 5 秒。超时或写失败不会回滚已擦写的页。通讯中断后先核对目标和备份，再决定恢复方式。普通调试器等待断点时没有这个数据阶段超时。

## 目标串口和管理串口

在 WCH 三款板的完整固件上，MI_01 是目标串口，MI_03 是管理 CDC。用 `probe_ctl.py drivers` 核对角色，切换 USB 身份后重新打开目标串口。命令发给管理口，应用数据发给目标口。两者的波特率互不影响。

下列 8N1 速率对应 WCH-LinkUserManual V2.8 表 3，单位为波特。

| 目标 VCP | 支持的设置 |
| --- | --- |
| 低速 | 1200、2400、4800、9600、14400、19200 |
| 高速 | 38400、57600、115200、230400、460800、921600 |

V303、V307 的 USART2 和 LinkE 的 USART3 使用 APB1。应用在设备树中设置 `apb1-prescaler = <2>`，将外设时钟从 144 MHz 降至 72 MHz。1200 波特的分频值为 60000，115200 为 625，921600 为 78。改速前暂停双方发送，特别是启用 USART2 DMA 时。目标 VCP 与 SDI printf 共用数据通道，传输二进制时请先关闭 SDI printf。虚拟 USB 和实际 ELF 的寄存器测试分别验证了数据路径与分频设置。持续吞吐量、接收误码率和物理电平仍需测量。

## 原厂菜单中的限制

本版 `linke-full` 和 `linke-native` 可用[自带的 USB 恢复程序](rollback.md)刷回完整原厂固件，无须保留旧 IAP。这里的厂商菜单无法启动该恢复流程。正常上电后从 `python tools/linke_restore.py --list` 开始。

- ModeS 与板上晶振共用 PD1，运行本固件请用 HID、管理 CDC 或原厂 Get / Set 菜单切换。HID 用于管理，ARM 调试接口走 WinUSB。
- 目标程序下载、替换探针自身的固件是两种操作。原厂手册第 6 节的在线 IAP、原厂固件同步及第 7 节的独立高速 JTAG 固件升级器都不能安装 Multi-Probe。S1 保留外部下载恢复通道。
- 不支持修改保护、关闭两线调试口、分配 ROM/RAM、BOOT 区写入或通过断电强制解锁。原厂多探针列表、自动连续下载和 Keil IDE 尚未验证。请在单支探针、已确认的未保护目标上逐步核对。

## HID 身份报告与测试边界

实验预设另加 [Feature ID 3](swio.md)，用于选择 V003 单线或双线 RVSWD。它不替代 USB 身份报告。

Feature Report ID 1 保留原来的 `mode` 协议。ID 2 含报告号共 16 字节，SET 发送 `02 4d 50 01 01 <身份> <序号>`，其余字节全 0。GET 的前四字节是 `02 4d 50 01`，偏移 4–8 依次是当前身份、请求身份、结果、回显序号和能力位，余下全 0。身份 0–4 为 `multi`、`wch-native`、`linkdap`、`maintenance`、`vivado`。能力位是 `1 << 身份`。结果 0 成功、1 忙、2 不支持。带 Vivado 的布局能力为 `1f`，仅前四种身份的布局为 `0f`，紧凑布局为 `09`。HID 回执只表示请求受理，必须等待设备重新出现并再次 GET。Vivado 身份使用由板号派生的六位电缆号，工具会匹配长短序号并拒绝歧义。

[验证记录](validation.md) 区分了实物、ELF 指令仿真和原版 GUI 联调。Windows 版 WCH-LinkUtility 和原厂命令行下载程序在隔离 Wine 中运行。Linux 3.0 版 Studio 使用独立显示，Windows 3.2 版 Studio 的 Start Debug 在独立桌面通过 Windows GDB 连接 Linux 原版调试服务。直接 Download 在独立的 Windows Sandbox 内调用原扩展命令和 2.12 版原厂通信库，USB 收发接到模拟总线。Windows 3.2 随附的 64 位下载库另在隔离 Wine 下通过第二条虚拟总线验证。9 个模型分别完成组合下载、单独校验和错误校验。只改动文件最后一个字节，原厂库均返回 110，目标内容不变。测试传输层把 USB 请求送到 Zephyr 虚拟主机、设备栈和 GPIO 目标模型。RV 枚举列表在 Wine 中显示 `Cnt:0`，直接打开可工作。没有验证 Windows 物理枚举、实际驱动、USB 时序或下游芯片电气行为。工具包不含厂商程序、驱动、固件或测试替代库。
