# Vivado 直连与 WCH-LinkE

原计划第 4.2 节和 Phase 3 指定 FT2232H 双通道 USB 模式。通道 A 用 MPSSE 驱动 JTAG，通道 B 接目标串口。第 4.4 节的 XVC 是另一条网络路径。这里的目标是让本机 hw_server 枚举电缆。

**选用本版 `linke-full`，运行 `usb vivado`。** 原来的 `full` 已经有四线 JTAG 和 CMSIS-DAP，缺少 Vivado 所用的 USB 电缆协议。新版在同一个 Zephyr 应用内增加第五种 USB 身份，上电仍为 `multi`、`mode openocd`。切换只改变本次运行的状态，不写探针 Flash。`mode jtag` 只能锁定当前身份下的传输协议，不能改变电脑所枚举的设备。

**已通过软件验证，实机验收待完成。** 本轮未检测到连接的 Multi-Probe、FPGA 和本机 Vivado / hw_server。下文的 `list`、`scan`、`program` 和 `ila` 是实机操作步骤。参考项目自己的 Vivado 实测结果不能用于证明本版已经通过。

## VU13P、A200T 和 K410T

同一份 `linke-full` 提供四线 JTAG。Vivado 负责器件配置指令和多 SLR 顺序。已具备 `usb vivado` 的这一版探针只需更新电脑端工具。先在完整工具包根目录或源码的 `apps/multi_probe` 下执行离线检查。

~~~powershell
python tools/probe_ctl.py fpga-parts
python tools/probe_ctl.py fpga-check design.bit
python tools/probe_ctl.py fpga-check design.bit --model VU13P
~~~

| 可用短名 | 型号 | IDCODE 去掉版本位 | IR 位数 | 已验证的传输 |
| --- | --- | --- | ---: | --- |
| `AX200T`、`A200T` | XC7A200T | `03636093` | 6 | 9,730,652 字节模拟 CFG_IN |
| `410T`、`K410T` | XC7K410T | `03656093` | 6 | 15,877,916 字节模拟 CFG_IN |
| `VU13P` | XCVU13P | `04B51093`、`04B55093` | 24 | 113,318,376 字节合成 BYPASS 向量，未测试 SLR 配置 |

`AX200T`、`410T` 在此处是便捷别名，实际以板上芯片和文件头为准。**不要用文件名判断器件。** `fpga-check` 使用 Python 自带的 Tcl 接口，需要 `tkinter`。它只读 Xilinx 容器头和文件长度，无需打开电缆或启动 Vivado。也可运行 `tclsh tools/vivado.tcl parts VU13P` 或 `tclsh tools/vivado.tcl check-bit K410T design.bit`。检查不会判定板级管脚、封装、速度等级、上电时序或设计内容正确。

[器件表](../tools/xilinx_parts.csv)共 72 个基础型号，94 组型号与 ID 组合，含 92 个不同的低 28 位 ID。覆盖 Spartan-7、Artix-7、Kintex-7、Virtex-7、Zynq-7000 PL、Kintex/Virtex UltraScale 和 Artix/Kintex/Virtex UltraScale+。不同器件可能共用 ID，脚本用 Vivado 的 PART 选型，能读到 ID 时再核对，不能仅按 ID 自动写入。表外器件仍可在 Hardware Manager 中操作，或对 `program` 指定精确器件名交给 Vivado 判断。自动匹配和间接 SPI 限表内器件。

**VU13P 下载使用 Vivado 或 Vivado Lab。** 随包 OpenOCD 的 `fpga/xlnx/xcu.cfg` 在 12、18 和 24 位 IR 分支明确提示不支持直接加载位流。不能把长 IR 简化成 6 位，也不能用 BYPASS 数据判断多 SLR 配置完成。大器件的 TCK 频率和下载耗时需在实板测量。

## 选镜像和接线

| 装入固件的板 | 镜像 | TCK | TMS | TDI | TDO | USB 控制器 |
| --- | --- | --- | --- | --- | --- | --- |
| WCH-LinkE R0-1v3，CH32V305FBP6 | `linke-full` | PA14 | PA13 | PB15 | PB14 | HS |
| CH32V303VCT6 EVT | `303-full` | PA1 | PA0 | PA7 | PA6 | FS |
| CH32V307V EVT-R1 | `307-full` | PA5 | PA0 | PA7 | PA6 | HS |
| Raspberry Pi Pico | `pico-full` | GP10 | GP11 | GP13 | GP14 | FS |
| nRF52840 DK | `nrf52840-full` | P1.03 | P1.04 | P1.06 | P1.07 | FS |

手头是“原厂 LinkE 接 V303”时，安装 `303-full` 的对象是 V303。连接 V303 自身 PA11/PA12 对应的 USB 口，把 FPGA 接到上表 V303 那一行的四根信号和地。原厂 LinkE 可以保留。要让 LinkE 本体充当电缆，需要先读[板号核对、独立下载器、备份和恢复](linke.md)。**标准 `linke-full.bin` 会覆盖原厂 IAP，不能交给原厂在线升级器。** 需要回退时先关闭 hw_server，执行 `python tools/probe_ctl.py usb multi`。本版支持[经 USB 写回完整原厂固件](rollback.md)。

按 WCH-LinkE-R0-1v3 原理图的 JP1 编号接线。先确认排针方向和板卡版本。TDI、TDO 均按目标器件命名，只有串口 TX、RX 需要交叉。

| LinkE JP1 | 信号方向 | 目标板 |
| --- | --- | --- |
| 2，SWCLK/TCK | 探针输出 | TCK |
| 4，SWDIO/TMS | 探针输出 | TMS |
| 7，TDI | 探针输出 | TDI |
| 5，TDO | 探针输入 | TDO |
| 6，GND | 共地 | GND |
| 1，RX 和 3，TX | 可选 B 通道 | 分别接目标 TX、RX |

**先确认目标 JTAG 电平。** LinkE 按 3.3 V 工作，没有目标参考电压检测或自动电平转换。特别要核对 VU13P 板上 JTAG 接口电压与板载缓冲器，不能从 FPGA 型号或普通 I/O 电压推断。1.8 V、2.5 V 等接口需适配电平转换，不要直接接入。目标独立供电，仅接所需信号和地，断开 3V3、5V 和复位线。避免与板载 JTAG 驱动器同时驱动。PB13 与 PA14 同网，固件让 PB13 保持输入。先用短线、低速时钟测试。GPIO 实现的实际速度受 CPU、引脚驱动和 USB 调度限制。

## 切换和确认驱动

下列相对路径适用于完整 Windows 包根目录或源码中的 `apps/multi_probe`。直接使用源码时，Windows 的 HID 走系统接口，CDC 要安装 `pyserial`。Linux 需 `hidapi`，EEPROM 检查另需 PyUSB、libusb 和相应的设备权限。仅在有权使用相应 USB 标识的实验设备上启用兼容身份。

~~~powershell
python tools/probe_ctl.py list
python tools/probe_ctl.py usb
python tools/probe_ctl.py usb vivado
python tools/probe_ctl.py drivers
python tools/probe_ctl.py vivado-check
~~~

1. 在 `usb` 输出中检查 `caps=1f`。`0f` 表示仅支持前四个身份，`09` 只有通用和维护。`-native`、旧版 `full` 和只有两线的 `nrf-dongle-full` 不提供本版 Vivado 档案。身份能力与 `status` 里的协议能力是两个字段。
2. 关闭调试器和占用目标 UART 的程序。默认通过 HID 切换，也可以运行 `python tools/probe_ctl.py --port auto usb vivado`，或在管理 CDC 上用 115200 8N1 发送 `usb vivado` 并换行。等重新枚举，记下工具打印的六位十六进制电缆号。它由板号派生，驱动可能在后面显示 A、B。多个探针用 `--serial 序号` 选定，遇到相同短号要分开连接。
3. `drivers` 仅用于 Windows。期望 `0403:6010`，设备版本 `0700`。MI_00 是 A 通道 MPSSE，MI_01 是 B 通道 UART，两者使用 FTDI 驱动。保留 MI_02 的管理 HID 和 MI_03 的管理 CDC。使用兼容的 FTDI D2XX 和 Vivado 电缆驱动，不要将这些接口或整个 USB 设备改绑 WinUSB。工具包不安装系统驱动，也不含厂商软件。
4. 先退出占用线缆的 hw_server。`vivado-check` 要求同序号管理 HID 确认 `vivado` 身份和空闲状态，再通过系统 D2XX 或 libusb 读取 64 个 EEPROM 字。校验家族、字符串、用户区、序号和校验和。该命令不向 FPGA 发时钟，也不写 EEPROM。单纯找到相同 VID/PID 的普通 FT2232H 不够。

## 在 Vivado 下载和调试

在 Hardware Manager 中选择 **Open Target → Auto Connect**，多根线时用 **Open New Target** 按序号选中对应电缆。先确认扫描链，Zynq 可能同时显示 `arm_dap_0` 和 `xc7z020_1`。对实际的 FPGA 器件使用 **Program Device**，选择与器件、板卡相符的 `.bit`，需要调试时同步选择相同构建的 `.ltx`。检查 DONE 和 CRC，再刷新 ILA 并实际触发、采集一次。

也可在装有 Vivado 的命令行运行[批处理脚本](../tools/vivado.tcl)。Vivado Lab 可将 `vivado` 换为 `vivado_lab`。脚本连接本机 hw_server 端口 3121。先只列电缆并扫描，示例 `4861D5` 要换成实际短号或 `list` 输出的完整目标路径。`scan` 会驱动 JTAG，但不下载设计。

~~~powershell
vivado -mode batch -source tools/vivado.tcl -tclargs list
vivado -mode batch -source tools/vivado.tcl -tclargs scan 4861D5
vivado -mode batch -source tools/vivado.tcl -tclargs target-check 4861D5 auto design.bit
~~~

`target-check` 打开扫描链，核对文件头和选中器件，不设置下载文件、不调用编程或加载 SPI 桥。`auto` 仅用于 `target-check` 和 `program`，按文件头匹配同一电缆上的唯一器件。遇到同型号多颗，替换为 `scan` 返回的完整器件名，如 `xcvu13p_1`。请核对具体板卡、封装和布线。ID 字段缺失会提示仅依据器件名和 PART 核对。

**以下 `program` 会替换 FPGA 当前运行的设计。** 示例中的 `VU13P` 可换成 `A200T`、`K410T`、相应完整器件名或 `auto`。文件必须对应实际板卡。只下载时可省略最后的 `.ltx`。`ila` 只加载调试探针文件并列出已有 ILA 核。若 Vivado 未报告可识别的 DONE/CRC 字段，输出 `UNVERIFIED`，应在 Hardware Manager 中复核。多 SLR 器件不会套用 7 系列寄存器的位偏移。

~~~powershell
vivado -mode batch -source tools/vivado.tcl -tclargs program 4861D5 VU13P design.bit design.ltx
vivado -mode batch -source tools/vivado.tcl -tclargs ila 4861D5 VU13P design.ltx
~~~

用上一步返回的 ILA 完整名称替换 `ila_1`。`capture` 会立即触发一次，最多等待 30 秒并上传数据。输出路径须为新文件。检查 CSV 样本数、探针名和预期信号，切勿把只列出 ILA 当成已完成采集。

~~~powershell
vivado -mode batch -source tools/vivado.tcl -tclargs capture 4861D5 VU13P design.ltx ila_1 trace.csv
~~~

## 独立 FPGA 外接 SPI / QSPI 配置存储器

`.bit` 下载只改变 FPGA 当前配置。**持久写入 QSPI 需要单独验收。** 对 VU13P、A200T、K410T 等独立 FPGA，脚本向 Vivado 查询匹配当前器件的配置存储器和临时 SPI 桥。请确认 Flash 型号、容量、接口、启动配置、起始地址和受保护区域。工具不会从 FPGA 型号猜测 Flash。BPI 和 Zynq PS QSPI 不走这条路径，后者需要按板级启动方案准备 FSBL 和启动镜像。

先用 `flash-parts` 列出当前 Vivado 认为兼容的型号。它不探测板上 Flash 的丝印。对照原理图、芯片和接线，在列表中选择包括总线宽度在内的**完整**型号。示例用 `$part` 表示这个值。若所用版本缺少相应命令，请使用图形界面核实。

~~~powershell
vivado -mode batch -source tools/vivado.tcl -tclargs flash-parts 4861D5 xc7a35t_0
vivado -mode batch -source tools/vivado.tcl -tclargs flash-parts 4861D5 VU13P
~~~

**备份、校验和写入都会在 FPGA 中装入临时 SPI 桥，替换当前运行的设计。** 先停机并确保外设安全。`flash-backup` 全片读到新的文件，须核对文件长度、数据和板上 Flash 容量。`flash-verify` 检查现有内容与已知 `.mcs` 是否匹配，明确关闭擦除和编程。两者都不会自动恢复原 FPGA 设计。

~~~powershell
$part = '替换为列表中与实物匹配的完整型号'
vivado -mode batch -source tools/vivado.tcl -tclargs flash-backup 4861D5 xc7a35t_0 $part original.bin
vivado -mode batch -source tools/vivado.tcl -tclargs flash-verify 4861D5 xc7a35t_0 $part known-good.mcs
~~~

**以下命令会擦除并写入非易失存储器。** 只在已核对地址、共享擦除扇区、备份和恢复方案后执行。脚本用 `use_file` 范围和 Vivado 的写后校验，要求精确器件、型号和 `ERASE-AND-PROGRAM`。若工具报错请停止并检查，勿继续重启。成功后按板级要求选择启动模式，断电重启验证。此操作尚未在实物上运行。

~~~powershell
vivado -mode batch -source tools/vivado.tcl -tclargs flash-program 4861D5 xc7a35t_0 $part new.mcs ERASE-AND-PROGRAM
~~~

若实板选用双 Flash SPI x8，按 Vivado 对应设计生成的 primary、secondary 顺序传入两个不同的 MCS 文件。只有 Vivado 报告的 x8 型号且提供 `PROGRAM.FILES` 时才允许两个文件。单 Flash 用一份 MCS。以下示例只校验，仍会替换当前设计。要写入时将动作换为 `flash-program`，并在末尾加上 `ERASE-AND-PROGRAM`。请先确认所用版本支持两片的备份并独立核对数据。

~~~powershell
vivado -mode batch -source tools/vivado.tcl -tclargs flash-verify 4861D5 VU13P $part primary.mcs secondary.mcs
~~~

## 退出与恢复

关闭 Hardware Manager 的目标、占用该线缆的 hw_server 和 B 通道串口。执行 `python tools/probe_ctl.py status`，看到 `active=idle` 后运行 `python tools/probe_ctl.py usb multi`。也可通过 `--port auto usb multi` 返回通用身份。若主机退出后仍有 `active=jtag`，先用 `python tools/probe_ctl.py vivado-release`。该命令核对探针、独占 A 通道、验证 EEPROM，再复位 A 的位模式并确认空闲，不卸载其他驱动。驱动忙时先关闭使用者。结束工作后若无法通过管理接口恢复，可给探针重新上电，`-full` 将从 `multi` 启动。

## 移植与验证范围

`CONFIG_PROBE_FTDI` 在提供目标 UART 并支持多种身份的标准 USB `full` 配置中默认开启。沿用既有设备树、JTAG 端口互斥和串口队列。启动时核查四线和端点布局。CH32V30x 单目标片内 GPIO 可用 `CONFIG_PROBE_FTDI_WCH_GPIO` 加速，其他平台使用 Zephyr GPIO。新增板时核对 USB 控制器的端点方向和数量、目标 UART 与时钟来源，确认 `usb` 报告的能力。该档案实现 JTAG 和双线 UART，未提供 FTDI 的 EEPROM 写入、任意扩展 GPIO、RTCK、自适应时钟或完整的 SPI/I²C 功能。

| 验证层 | 结果及边界 |
| --- | --- |
| 独立 MPSSE 测试 | 12 组 65,536 字节传输，覆盖跨包、背压、位序、TMS、慢分频切换和串口除数。最大命令以流方式执行 |
| Zephyr 虚拟 USB | FS 64 字节、HS 512 字节。检查描述符、只读 EEPROM、SIO、A/B 通道、管理 HID/CDC、占用保护、清队列和身份往返 |
| 交叉编译的固件 | 五个 `full` 的 USB 初始化产生可由主机校验的 EEPROM，CH32 的 GPIO 地址和时钟顺序经指令仿真检查。V303 的 DMA 接管和恢复另有寄存器测试 |
| 上游 OpenOCD | 原版 FTDI 和 virtex2 驱动通过虚拟 USB 连接 GPIO 上的 TAP 模型。全速测试分别识别 Zynq 的 PL `0x03727093` 加 DAP `0x4ba00477` 和 Artix-7 `0x0362d093`。两组各发 4,097 个合成字节，逐位校验 JPROGRAM 和 CFG_IN。双器件链另查 ARM 的 BYPASS 位，不模拟 PS 调试或实际配置逻辑 |
| 高速 USB 长传输 | 同一 OpenOCD 路径，单 PL 的 4,045,665 字节对应 32,365,320 个 CFG_IN 位，PL 加 DAP 的 65,537 字节对应 524,296 位。两次均观察到一次 JPROGRAM，位差错为零。模拟 GPIO 较慢，OpenOCD 报告等待警告，耗时不能用来估算实机速度 |
| 扩展器件表 | 55 种六位 IR 模型对比 CFG_IN，17 种宽 IR 模型仅对比 BYPASS。共 94 组模拟输入，均校验 ID 和每一位。型号和 ID 由表提供，模拟成功不能证明所有硅片可编程。完整长度测试将 MPSSE 周期直接交给 TAP，跳过 GPIO 驱动。普通矩阵保留 GPIO 模拟。详见[复现步骤](validation.md) |
| Windows 工具和 Tcl | D2XX、libusb、Hardware Manager 调用使用模拟对象。已核对序号歧义、占用、下载条件、ILA 导出、SPI 型号匹配和写入开关 |
| 待实机 | FTDI 驱动绑定、Vivado/Hardware Manager 枚举、实际链路 IDCODE、时钟波形和速率、真实设计 DONE/CRC、ILA 采集、QSPI 写入与重启 |

## 实施前的源码核对

| 项目 | 原有 linke-full | Vivado 直连需要的改动 | 验收依据 |
| --- | --- | --- | --- |
| 板级连线 | 已有 TCK、TMS、TDI、TDO 和 CMSIS-DAP JTAG_SEQUENCE | 共用原板引脚和端口互斥，不另建板级固件 | 逐位核对 TMS、TDI 和回读 TDO |
| USB 模式 | multi、wch-native、linkdap、maintenance | 增加按需切换的 vivado，保留原有编号和上电默认值 | 通过管理接口往返，断开后能恢复 |
| USB 描述符 | 调试接口和 CDC 的端点分配与 FT2232H 不同 | 0403:6010，A 的 IN 81 / OUT 02，B 的 IN 83 / OUT 04，FS 64 字节，HS 512 字节 | 实际枚举两个速度下的描述符并检查端点冲突 |
| EEPROM | 无 FTDI 配置空间 | 提供只读 93C46、Xilinx 字符串、稳定序列号、用户区和校验 | 逐字读回、解析字段并重算校验，拒绝写入 |
| 控制传输 | 无 SIO 请求处理 | 分通道处理复位、清队列、位模式、延迟、波特率和线路参数 | 检查两通道隔离和非法请求 |
| MPSSE | CMSIS-DAP 命令解析器不能接收 FTDI 数据流 | 实现字节、位、TMS、时钟、引脚、回环、同步和立即发送 | 跨包拆分、合包、最大长度、末位及非法命令 |
| 数据传输 | 原协议以命令和回复配对 | 每个 IN 包带 FTDI 状态，处理背压和取消，防止旧包跨模式 | 短包、满包、清队列及切换中断 |
| B 通道 | 目标 UART 由 CDC 服务 | 复用现有 UART 缓冲与配置，避免双重消费 | 波特率设置、收发和退出后 CDC 恢复 |
| 主机工具 | 固定四个身份和旧接口号 | 更新能力位、切换和识别，排除普通 FTDI 设备 | 新旧探针兼容及普通 FTDI 负例 |
| 工具链与板上验收 | 已能通过原路径操作 JTAG | 增加 Vivado 检查脚本和接线说明 | hw_server 列出电缆、读 IDCODE、下载 .bit，另验 QSPI 和 ILA |

## 源码依据

项目内的入口如下。测试夹具只进入 `native_sim` 或主机测试，不链接进探针镜像。

| 范围 | 实现 | 复核 |
| --- | --- | --- |
| 能力、身份和重新枚举 | [管理协议](../src/management.c)、[USB 描述符和端点](../src/usb.c) | [虚拟 USB 主机](../tests/vivado_usb.h)、[管理接口命令](../tools/probe_ctl.py) |
| FTDI 协议和串口 | [EEPROM、MPSSE 和除数](../src/ftdi.c)、[SIO 和两条数据通道](../src/ftdi_usb.c)、[通用串口](../src/serial.c)、[V303 DMA](../src/ports/wch_usart2_dma.c) | [MPSSE 单测](../tests/test_ftdi.c)、[DMA 测试](../tests/test_dma.py)、[主机只读检查](../tools/ftdi_check.py) |
| 实际引脚 | [LinkE 接线](../boards/wch_linke.overlay)、[通用端口](../src/port.c)、[CH32 快速路径](../src/ports/wch_mpsse.c) | [LinkE 启动和读 ID 指令测试](../tests/test_linke_boot.py)、[跨板指令测试](../tests/test_management_elf.py) |
| FPGA 链路 | [Vivado 脚本](../tools/vivado.tcl) | [Tcl 测试](../tests/test_vivado.py)、[OpenOCD 联调](../tests/ftdi_openocd.py)、[TAP 模型](../tests/vivado_tap.h) |

### 外部协议参考

- AMD [UG470 表 1-1](https://docs.amd.com/r/en-US/ug470_7Series_Config) 的 7 系列器件、IR 长度和配置长度，以及 [UG570](https://docs.amd.com/r/en-US/ug570-ultrascale-configuration) 的 UltraScale 配置说明。
- ID 和 IR 数据核对使用随包 OpenOCD 的 [xc7v.cfg](https://github.com/openocd-org/openocd/blob/master/tcl/fpga/xlnx/xc7v.cfg)、[xcu.cfg](https://github.com/openocd-org/openocd/blob/master/tcl/fpga/xlnx/xcu.cfg) 及 [openFPGALoader 器件表](https://github.com/trabucayre/openFPGALoader/blob/d03830b7bc2a107ad1b88cfd92001c67be053266/src/part.hpp)。器件系列与封装有别名，实际使用时以 Vivado 对接入器件的识别为准。

- [CH32V30x_FT2232H_XilinxJtagCable](https://github.com/alwaysmy/CH32V30x_FT2232H_XilinxJtagCable/tree/15cb0d9c40b84f75e050ad9ad8d42ebddc387acf) 的 FTDI 描述符、EEPROM 格式及测试记录。
- [XIVN1987/FT2232H](https://github.com/XIVN1987/FT2232H/tree/0e33f3a0ae96e926a84654d3cb3d17886a6c4c77) 的 USB 控制请求和 MPSSE 指令说明。
- [OpenOCD 主机驱动](https://github.com/openocd-org/openocd/blob/master/src/jtag/drivers/mpsse.c) 的队列、位序和 TMS 命令，以及 [Zynq-7000 配置](https://github.com/openocd-org/openocd/blob/master/tcl/target/xlnx/zynq-7000.cfg) 的 TAP 顺序和指令长度。
- AMD UG835 的 [wait_on_hw_ila](https://docs.amd.com/r/en-US/ug835-vivado-tcl-commands/wait_on_hw_ila)、[write_hw_ila_data](https://docs.amd.com/r/en-US/ug835-vivado-tcl-commands/write_hw_ila_data)、[get_cfgmem_parts](https://docs.amd.com/r/en-US/ug835-vivado-tcl-commands/get_cfgmem_parts)、[readback_hw_cfgmem](https://docs.amd.com/r/en-US/ug835-vivado-tcl-commands/readback_hw_cfgmem) 和 [program_hw_cfgmem](https://docs.amd.com/r/en-US/ug835-vivado-tcl-commands/program_hw_cfgmem)。

以上项目用于核对线上协议。第三方固件和 EEPROM 镜像不随应用分发。
