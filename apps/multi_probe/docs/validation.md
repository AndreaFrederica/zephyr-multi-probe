# 验证范围和复现

本仓库使用 [Zephyr 4679fa170be4](https://github.com/zephyrproject-rtos/zephyr/commit/4679fa170be451cc2f163c21e8f0251b14db92a8) 和 [WCH 补丁](../../../patches/zephyr-wch.patch)。下文记录开发时的测试，原构建包含工作区版本号。重新构建时，版本字符串和镜像哈希可能不同。文中 `validation/` 等路径指历史测试包，生成的报告、固件和日志未随源码发布。

CH32V303/307 的 USBFS/USBHS、串口和 DMA 沿用本地开发成果。CH32V305 SoC 来源为 [d9bc08b6a68](https://github.com/zephyrproject-rtos/zephyr/commit/d9bc08b6a68a66a3847938f3d1d66aee3dc46210)，另有 [上游示例板提交](https://github.com/zephyrproject-rtos/zephyr/commit/4b10e35bc52ef94d3ea0308ffa3184c94393ce12)。这里按 LinkE 实际封装、12 MHz 晶振和 USBHS 另建 `wch_linke` 板，保留上游文件的作者信息。

## 本轮源码核查与集中修复

本版为 `linke-full` 和 `linke-native` 增加[原厂整包自恢复](rollback.md)。两个版本都从 `0x08000000` 启动，USB 恢复无需预留厂商 IAP。旧版硬件实测、虚拟主机记录与本次自恢复的指令仿真分开列出。

新增 [Vivado 的 FT2232H 档案](vivado.md)。`linke-full`、`303-full`、`307-full`、`pico-full` 和 `nrf52840-full` 在同一应用中提供 `usb vivado`。默认仍是通用模式。验收以本版的独立基线镜像为准。本轮未连接 FPGA，没有测量硬件 TCK 或使用实际 Vivado 下载。

| 范围 | 本轮结果 | 完整工具包中的记录 |
| --- | --- | --- |
| LinkE 自恢复 | 两个实际 RV32 镜像，2.19、2.22、2.23、2.24 四个本地原厂整包，两种擦空值共 16 组模拟写回。原厂 IAP 在设定的时钟、GPIO、ADC 和软件中断模型中进入 `0x2000`。未验证实物 | `validation/restore.txt` |
| Vivado 模式 | 72 个 FPGA 型号，94 组型号和 ID，55 个 6 位 IR 型号走模拟 JPROGRAM / CFG_IN，其余 17 个宽 IR 型号走模拟 BYPASS。A200T、K410T 的完整长度合成位流与 VU13P 的长 BYPASS 序列均为零位差错。使用原版 OpenOCD，未运行真实 Vivado | `validation/fpga.csv`、`validation/fpga.txt`、`validation/vivado.txt` 和 `validation/usb.txt` |
| 应用移植 | 将独立源码包中的应用放在 Zephyr 基线树外重建 `linke-full`，BIN 逐字节一致。另改成两线 overlay 验证 `usb vivado` 被拒绝，再关闭 CH32 专用 GPIO，用通用路径完成同一段 43 时钟的 IDCODE 扫描 | `validation/portability.txt` |
| LinkE 和其他板 | 对发布镜像执行指令仿真。包括 9 个管理配置、6 个 LinkE 构建、2 个 SWIO 构建。LinkE 模拟 GPIO 读取 Z020、A200T、K410T 和两种 VU13P ID，核对 6、12、18、22、24、38 位 IR 对应的 PB15 数据和 TMS 时序 | `validation/elf-tests.txt`、`validation/fpga.txt` |
| 主机工具 | Windows 和 Linux 各通过 172 项测试，无跳过。使用 Tcl 解释器和模拟 Hardware Manager、D2XX、libusb，包含按文件头选型、混合链、多颗同型号、ILA 触发与导出、单片 SPI 与双片 x8 的写入保护 | `validation/host-tools.txt` |
| 公开代码与本地实现 | [总表](source-audit.md)中 A01 至 A12 已集中处理。核验 14 个仓库、43 份输入和 5 份归档原文件。联合页索引 14 组命令、69 处入口 | `validation/audit-generate.txt` 和 `validation/source-view.txt` |
| 主机和探针 | Linux 通过 8 组编译检查及 1 组探针分派检查。WCH 主机向 V305FB 内存模型发送 125,492 字节，分为 1,972 个数据包，收到 31 个应答。另核对多探针编号、换芯片、RST 和失败返回 | `validation/functions.txt` |
| 镜像与符号 | 独立基线和调试符号目录重新构建核对，共 23 个标准预设和 3 个实验预设。标准版另核对调试 ELF 的入口及所有加载段 | `validation/build.txt` 和 `validation/symbols-check.txt` |
| Windows OpenOCD | 复用已从源码编译的 WCH x86、WinUSB、multi 和上游版，重新核对版本和离线配置 | `validation/windows-programs.txt` |

本轮没有在实物安装或运行新镜像，没有重跑厂商 GUI。下列早期实测和虚拟目标联调均按当时的输入记录。历史日志仅在完整包 `validation/history/` 中保留已有的摘要。

本机 Windows 的系统 FTDI D2XX 库报告版本 `00030221`，可解析所需的六个导出函数，驱动存储中的两份 FTDIBUS INF 都包含 `0403:6010` 的 MI_00 和 MI_01。实际调用 `FT_CreateDeviceInfoList` 成功并返回 0 个通道。`probe_ctl.py list` 同样返回 0 个管理接口。本轮未打开实际 A 通道、未换系统驱动、未烧写任何实物。

## 复现 Vivado 路径的软件测试

从本项目根目录执行。主机测试需要 Python 3.10 以上和带 Tcl 的 tkinter。独立 C 测试可以在 Linux 用 GCC 及 AddressSanitizer、UndefinedBehaviorSanitizer 运行。

~~~sh
mp=apps/multi_probe
python -B "$mp/tests/test_ftdi_check.py"
python -B "$mp/tests/test_vivado.py"
python -B "$mp/tests/test_probe_ctl.py"
python -B "$mp/tests/test_dma.py"
gcc -std=c11 -Wall -Wextra -Werror -O2 -g -fsanitize=address,undefined -I"$mp/src" "$mp/src/ftdi.c" "$mp/tests/test_ftdi.c" -o /tmp/test-mp-ftdi
/tmp/test-mp-ftdi
~~~

下列命令需要 Linux 的 Zephyr native_sim 环境。全速测试去掉 `tests/usb_hs.overlay` 和前面的分号，使用不同的构建目录。最后一组通过 [ftdi_openocd.py](../tests/ftdi_openocd.py) 编译单进程测试用 libusb 后端。仅在无物理 USB 总线的隔离环境中运行，需要 libusb 开发文件和启用了 FTDI、动态链接 libusb 的上游 OpenOCD。合成 `.bit` 只含测试图样，不可用于真实目标。模拟器只在本机监听，高速使用 `127.0.0.1:4477`，全速使用 `127.0.0.1:4478`，每次接收一个测试连接。

~~~sh
mp=apps/multi_probe
conf='tests/usb.conf;profiles/full.conf'
dt='tests/usb.overlay;profiles/full.overlay;tests/usb_hs.overlay'
west build -b native_sim/native/64 -d build-mp-usb-hs "$mp" -- "-DEXTRA_CONF_FILE=$conf" "-DEXTRA_DTC_OVERLAY_FILE=$dt"
build-mp-usb-hs/zephyr/zephyr.exe -no-color
west build -b native_sim/native/64 -d build-mp-ftdi-host "$mp" -- "-DEXTRA_CONF_FILE=$conf" "-DEXTRA_DTC_OVERLAY_FILE=$dt" -DCONFIG_PROBE_TEST_FTDI_USB=y
python -B "$mp/tests/ftdi_openocd.py" build-mp-ftdi-host/zephyr/zephyr.exe /path/to/openocd --size 4045665
python -B "$mp/tests/ftdi_openocd.py" build-mp-ftdi-host/zephyr/zephyr.exe /path/to/openocd --target zynq --size 65537
python -B "$mp/tests/ftdi_openocd.py" build-mp-ftdi-host/zephyr/zephyr.exe /path/to/openocd --target zynq --size 4097
python -B "$mp/tests/ftdi_openocd.py" build-mp-ftdi-host/zephyr/zephyr.exe /path/to/openocd --target artix --size 4097
python -B "$mp/tests/ftdi_openocd.py" build-mp-ftdi-host/zephyr/zephyr.exe /path/to/openocd --matrix --size 513
python -B "$mp/tests/ftdi_openocd.py" build-mp-ftdi-host/zephyr/zephyr.exe /path/to/openocd --target xcvu13p --idcode 0x14b51093 --size 4097
~~~

默认模拟单个 XC7Z020 PL TAP。`--target zynq` 增加 4 位 IR 的 ARM DAP，检查其在 PL 配置时进入 BYPASS。`--target artix` 模拟单个 XC7A35T。前两条长传输用高速构建，后两条 4,097 字节测试用全速构建复现。GPIO 模型逐位采样 TDO，模拟较慢，可能出现 `mpsse_flush` 等待警告。以最终 PASS、JPROGRAM 次数、CFG_IN 位数和差错数为准。测试电路不解析真实设计数据，仿真耗时不代表实机速率。Windows 工具包里的通用 OpenOCD 供 CMSIS-DAP 使用。此处联调使用单独在 Linux 上从上游源码编译且启用 FTDI 的 OpenOCD。

`--matrix` 从[器件表](../tools/xilinx_parts.csv)按型号和 ID 遍历，加载模拟器后经 OpenOCD `init` 核对链上的 ID 和顺序。输入 ID 和 IR 来自同一张表，测试传输路径，无法独立证明器件表正确。IR 宽度大于 6 位时用 SVF 将指令设为全一，逐位检查 BYPASS。测试没有向这些型号发送 JPROGRAM 或 CFG_IN。上游版本 `src/jtag/tcl.c` 中 `scan_chain` 按 32 位格式化 IR，遇到 38 位可能触发断言，因此测试直接验证 `init` 输出。

下面的长数据测试保留 OpenOCD FTDI、真实 Zephyr 虚拟 USB 传输和 MPSSE 解析，将每个时钟直接交给 TAP 模型，跳过 GPIO 驱动。加速选项仅在 `CONFIG_PROBE_TEST_FTDI_USB=y` 的模拟器构建生效。A200T 和 K410T 长度取自 UG470 表 1-1，VU13P 是指定长度的合成扫描向量。宽 IR 的大测试生成临时 SVF，建议预留 300 MiB 临时空间。

~~~sh
west build -b native_sim/native/64 -d build-mp-ftdi-long "$mp" -- "-DEXTRA_CONF_FILE=$conf" "-DEXTRA_DTC_OVERLAY_FILE=$dt" -DCONFIG_PROBE_TEST_FTDI_USB=y -DPROBE_FTDI_FAST_TAP=ON
sim=build-mp-ftdi-long/zephyr/zephyr.exe
python -B "$mp/tests/ftdi_openocd.py" "$sim" /path/to/openocd --target xc7a200t --idcode 0x13636093 --size 9730652
python -B "$mp/tests/ftdi_openocd.py" "$sim" /path/to/openocd --target xc7k410t --idcode 0x13656093 --size 15877916
python -B "$mp/tests/ftdi_openocd.py" "$sim" /path/to/openocd --target xcvu13p --idcode 0x14b51093 --size 113318376
~~~

## 早期实机接线和试运行

2026-12-29 在 Windows 上连接一支原厂 WCH-LinkE RV 2.19（`1a86:8010`，Windows 驱动为 `WCHLink_A64`）和一块外接 CH32V303VCT6。两条测试路径分别走实际调试引脚和 V303 工作 RAM。没有刷写任何实物的 Flash、修改选项字节、切换原厂探针模式或替换系统驱动。使用方法见 [OpenOCD 和管理接口](openocd.md)。

| 已验证的操作 | 结果与适用范围 |
| --- | --- |
| 原厂 RV → 本机桥 → 上游 OpenOCD | `--stock-linke --target ch32 --inspect` 短暂停核。DMI `0x7f` 与内存 `0x1ffff704` 读到的芯片 ID 均为 `0x30300514`，读取 PC 并恢复运行 |
| Zephyr SDK 的 RISC-V GNU GDB 12.1 | 通过本机 OpenOCD 读取 PC（当次 `0x080130a6`）、芯片 ID 和当前指令。`detach` 后独立检查为 `running`，退出前再次确认为 `running`。实机未单步或改写程序。PC 随采样时刻变化 |
| V303 工作 RAM 中的 Multi-Probe | 用自编译 WCH OpenOCD x86 在 `0x20000000` 装载、校验和运行 `303-ram.bin`。通过 USART1、目标 VCP 和本机临时 TCP 端口查询 DAP 产品、ESIG 序号、协议 2.1.0、包长 128 和队列 1。错误 CRC 被丢弃，256 个带转义的满长请求通过 |
| 从临时运行恢复 | RAM 中 `PC=0x200023c4`、`mtvec=0x2000000f`。复位后 `PC=0x080130ae`、`mtvec=0x0000000f`。测试前后均核对了可读代码区的 491,520 字节，与原备份一致。未分发原程序或设备 UID |

实物连接时使用的 Windows 桥接程序 SHA-256 为 `9d66c89ba4bc7942207c17b08fabf755a0d4ec870b1ed577f835c53d4086853a`。后续版本的桥加入跨平台传输、V317、V205 双线和 V003 单线识别，实物读数保留作为早期版本的记录。新版桥的测试见下方 `bridge-check.txt`。

本机安装的 WCH 驱动 INF 版本为 `1.2.2022.08`。在 AMD64 上 `1a86:8010` 的 MI_00 匹配 `WCHLink_A64`，`1a86:8012` 的 MI_00 匹配 WinUSB。驱动匹配记录不能代替运行自制固件后的实测枚举。

当时实测的 `303-ram.bin` 大小 23,432 字节，SHA-256 为 `2ec40b9a02d08c860ecad900baa7cce26201e9f3b80a7b7dad7b2e6e6799ebb6`。V303 的 ESIG 指示 288 KiB，下载器的 ROM/RAM 分区提示与之不一致。可读的代码区映射长度未用作可烧写容量。该板的预设使用 32 KiB RAM 上限。

**仍待实物验证**。原厂实物上的测试只覆盖原装探针及 V303 的临时 SRAM 路径。本机只看到原厂 RV 探针，没有枚举到 V303 自身的 USB 设备口。`probe_ctl.py drivers` 只读枚举到父设备 `usbccgp`、MI_00 `WCHLink_A64` 和 MI_01 `usbser` 目标串口，未发现管理接口。未验证运行 `-full` 或 `-native` 的物理 HID、CDC、WinUSB、下游编程和信号波形，未把原厂 LinkE 切到 LinkDAP。改刷 LinkE 本体需要另一支下载器，详见 [硬件、安装和恢复](linke.md)。

## 重现 LinkE 自恢复测试

在本项目根目录使用带 `pyelftools` 和 Unicorn 2.1.4 的 Python 环境，先正常编译预设。提供本机完整原厂镜像或 WCH-LinkUtility ZIP。`--faults` 对所有输入覆盖两种擦空值，对最后一份输入执行故障注入。命令不打开 USB。

~~~sh
python apps/multi_probe/tests/test_linke_restore.py -v
python apps/multi_probe/tests/test_restore_elf.py build-multi-probe/linke-full /path/to/WCH-LinkE-APP-IAP.bin --faults
python apps/multi_probe/tests/test_restore_elf.py build-multi-probe/linke-native /path/to/WCH-LinkE-APP-IAP.bin --faults
~~~

模型从实际编译出的第一条指令进入，校验 SRAM 程序和内嵌字节。模拟 EP0 枚举和每次 Feature 传输，校验写地址、忙标志、按键、只读身份和 SHA-256。中断测试在 `0x100`、`0x10400` 擦页后丢弃 RAM 并从冷启动入口重传，保护或错误数据均须停止。整包读回后检查未改最后 1 KiB，并在新 CPU 上执行本地原厂引导到应用入口。厂商启动代码额外读取的 `0x08037f00` 在模型中提供未使用值，不代表该地址在实物上的状态。实体 USB、写入耗时、掉电、硬件重新枚举和实际厂商软件仍待实测。

## 构建和镜像核对

从相同的 Zephyr 提交单独取出基线，应用 32 个文件的 WCH 补丁，用 Zephyr SDK 1.0.1 构建并校验 23 个预设的板名、功能、地址、ELF 内容、BIN 和 HEX。两个 Pico 镜像还核对了 UF2。15 份 WCH Flash 预设各提供一个额外的 `.flat.hex`，要求覆盖整个 BIN 地址区间、无空隙，入口和逐字节数据与原始镜像对应。普通 `.hex` 仍保留链接器产生的稀疏布局。表中单位为字节，RAM 是 ELF 的静态地址跨度，包含预留线程栈。`303-ram` 的 RAM 包含代码。Pico BIN 包含 256 字节二级引导。`linke-full` 和 `linke-native` 分别使用 29,732 和 29,208 字节 RAM，按 32 KiB 布局分别静态剩余 3,036 和 3,560 字节，运行期栈余量还需实测。

| 构建名 | Zephyr 板 | 装载地址 | BIN | RAM |
| --- | --- | --- | ---: | ---: |
| `303` | `ch32v303vct6_evt/ch32v303` | `0x08000000` | 54,016 | 23,728 |
| `303-full` | `ch32v303vct6_evt/ch32v303` | `0x08000000` | 85,848 | 27,444 |
| `303-native` | `ch32v303vct6_evt/ch32v303` | `0x08000000` | 78,708 | 26,936 |
| `303-wch` | `ch32v303vct6_evt/ch32v303` | `0x08000000` | 60,624 | 24,448 |
| `303-debug` | `ch32v303vct6_evt/ch32v303` | `0x08000000` | 44,588 | 16,224 |
| `303-ram` | `ch32v303vct6_evt/ch32v303` | `0x20000000` | 23,432 | 28,688 |
| `linke` | `wch_linke/ch32v305` | `0x08000000` | 54,956 | 25,816 |
| `linke-full` | `wch_linke/ch32v305` | `0x08000000` | 125,492 | 29,732 |
| `linke-native` | `wch_linke/ch32v305` | `0x08000000` | 125,492 | 29,208 |
| `linke-wch` | `wch_linke/ch32v305` | `0x08000000` | 60,392 | 22,752 |
| `307` | `ch32v307v_evt_r1/ch32v307` | `0x08000000` | 54,996 | 25,864 |
| `307-full` | `ch32v307v_evt_r1/ch32v307` | `0x08000000` | 86,528 | 29,780 |
| `307-native` | `ch32v307v_evt_r1/ch32v307` | `0x08000000` | 79,068 | 29,256 |
| `307-net` | `ch32v307v_evt_r1/ch32v307/ram_96k` | `0x08000000` | 124,584 | 76,184 |
| `307-tcp` | `ch32v307v_evt_r1/ch32v307/ram_96k` | `0x08000000` | 99,828 | 59,440 |
| `307-quad` | `ch32v307v_evt_r1/ch32v307/ram_128k` | `0x08000000` | 133,256 | 102,216 |
| `pico` | `rpi_pico/rp2040` | `0x10000000` | 53,344 | 21,896 |
| `pico-full` | `rpi_pico/rp2040` | `0x10000000` | 79,052 | 24,564 |
| `nrf52840` | `nrf52840dk/nrf52840` | `0x00000000` | 57,348 | 21,632 |
| `nrf52840-full` | `nrf52840dk/nrf52840` | `0x00000000` | 83,016 | 24,276 |
| `nrf-dongle` | `nrf52840dongle/nrf52840` | `0x00001000` | 47,440 | 15,104 |
| `nrf-dongle-full` | `nrf52840dongle/nrf52840` | `0x00001000` | 67,588 | 19,800 |
| `nrf52832` | `nrf52dk/nrf52832` | `0x00000000` | 28,148 | 8,336 |

- 早期构建曾将应用单独放在未打 WCH 补丁的同版本 Zephyr 仓库外，提供 CMSIS、CMSIS 6 和 Nordic HAL。`nrf52840-full`、`nrf-dongle`、`nrf-dongle-full` 的 BIN 和 HEX 与当时基线相同。Dongle 从 `0x1000` 开始，保留 MBR。
- 开发工作树另有本地 `uart_console_output_sink` 回调。交付的 32 文件补丁不含这项改动。上表基于独立基线和 `firmware/manifest.json`。
- 两个[单线与双线实验构建](swio.md)独立核验。`303-swio` 为 80,760 字节，RAM 26,936 字节。`linke-swio` 为 81,280 字节，RAM 29,224 字节。`linke-slot` 为 79,264 字节，偏移 8 KiB，只用于[离线测试](linke.md)。三者不在标准 23 项内。

## 公开源码复核

复查方法见[命令和输入版本](protocol.md)。本轮使用 `--all-sources` 生成联合页，另生成可随包提供的 `--view` 和 `--review`。精简页索引 18 份上游输入及 9 份本地或补丁后文件，共 16 个视图。10 份同源差异另做正反应用检查。

- 编译检查所用 `linke-full.bin` 的 SHA-256 为 `5cb4bd9a005af2231d63af88d7ad0e1c63a5e8e1d38faf7feb59267ad6ab0bb3`，`wch-write.patch` 的 SHA-256 为 `7ebd28fea72280638ecf69043b8d2ace43fc47d9618fea8745afe8bb9e01f381`。
- `wlink` 与 `ch32rv` 的读取方法经编译后各跑 204 例，覆盖非对齐读、64 字节分包和 16 KiB 窗口。早期另有 14 种芯片 ID 的读写会话，详见[源码解释](protocol.md)。
- 随包 WCH OpenOCD 源归档与公开镜像的五个文件仅统一换行符后完全相同。检查使用原始与修补后的驱动函数、目标断点代码、双线、单线、EVT 页操作和原厂升级的主机端发送函数。
- [探针端检查](protocol.md)编译两套第三方命令处理函数、本项目的 USB 命令入口和 WCH OpenOCD `DMI_OP`。三条路径各核对 128 个地址和 4 个 `DATA0` 值，另验证合包、空操作、目标失败的状态传递和 `02 03` 读写语义。两套外部工程只编译相应函数，没有烧录整套探针。
- 对照两版 `wchriscv.c` 和 `wlinke.c`。编译驱动的完整 `wlink_write`，V003 用 64 例、V205 用 256 例核对与页长、传输块边界相邻的 16 个输入长度、`07` 和 `0b` 两种命令。阵列 `flash_op643` 的 512 字节逐字节相同。对 V003 错报 512 KiB 和 V205 容量值异常的处理见[驱动源码对照](protocol.md)。
- 单线将 WCH 的 F103 示例与本应用对照，双线将 HybridLink、Nicolai ESP32 和本应用对照，各 9,216 帧。V003、V205、V20x、V30x 共检查 26 次首尾页的有效寄存器写入。F20x 核对 12 组 ID、半字访问路径和 128 次半字写入。
- C、Rust 和 Python 三套 IAP 发送例程在内存管道上比较 7 种边界长度。另核对原厂 2.23 与 2.24 的文件名、大小和目录摘要。未连接升级设备。

## 历史兼容性记录

以下各节记录之前不同阶段的实验和复现方法。出现的程序大小、执行次数和 GUI 结果只对应当时构建，各版本不可混用。此前单独保存的记录未全部收录到本版工具包。

### 从源码构建的两版 OpenOCD

早期联调对照原样编译的 [hathach/openocd 4c9931a](https://github.com/hathach/openocd/tree/4c9931aa8b03124420ab6d7352522730116a3b36) 和随包 `wch-x86`。前者在 Linux 运行，后者在 Wine 运行。测试传输层只把 USB 请求送往 Zephyr 虚拟设备，独立核查模拟目标的 491,520 字节存储区。V003 的四个 ID、V205 家族四个 ID、V203、V208、V303、V305FB、V307、V317 共 14 个 ID，每个都在两个程序上运行 `program verify reset`。28 次都能校验、复位、恢复执行，同一型号的最终快照相同。V003 在未修改的主机上仍显示 512 KiB，随包版为 16 KiB。V003 与 V205 的整片擦除模型按芯片容量限制，其余型号的模型使用共用存储区。V305FB 采用按页擦除。以上快照不能推断未测型号的容量。

另在同一原版主机下加入 `dump_image`。修复前，V303 和 V317 读到 620 字节零，V205 正常。修复后，三者读回值均等于文件，且相应的 Flash 快照与修复前完全相同。见[缓存冲突的两侧源码](protocol.md)。

## 历史记录 · 原厂程序与虚拟 USB 联调

本节使用厂商签名有效的 WCH-LinkUtility 3.1.0.0 和 3.0.0.0。两版各自在隔离的 Wine 环境运行，程序文件未改动。RV 的 CH375 调用和 ARM 的 libusb 调用由测试传输层转发给 Zephyr `native_sim` 虚拟主机。描述符和应答来自 Zephyr USB 设备栈，调试线下接 GPIO、DMI、SWD 与 Flash 模型。独立快照直接取自模型存储，不通过下载命令读回。Windows 包的 `validation/history/native-utility.txt` 保留程序摘要、结果和限制，未附原厂程序、驱动、模拟传输库或抓包。

| 版本和场景 | 实测结果 |
| --- | --- |
| 3.1 与 3.0，切换身份 | 在原厂菜单从 RV 切到 ARM-WINUSB 再切回，检查 `1a86:8010`、`1a86:8012` 的实际重枚举。Wine 的 RV 列表显示 `Cnt:0`，直接打开可工作。ARM 虚拟设备显示 `Cnt:1` |
| 两版的 CH32V303、CH32F103、CH32F203 | 查询、擦除、编程并校验、复位、单独 F11 校验。3.0 使用 240 字节样本。ARM 每次检查完整 64 KiB 快照。GUI 可能同时发送代码保护写请求，固件拒绝该步骤，工具仍可能显示总体成功 |
| 3.1 的 CH32V303 | 读取 256 字节、查询读保护和分区、开关 SDI 打印、独立菜单擦除/编程/复位。4,631 字节样本的主机声明长度是 4,632 字节，第 4,632 字节为零，其后保持擦除态 |
| 3.1 的反例 | V303、F103、F203 校验文件末字节不同时均出现 `Error:6`，前后存储快照一致。另在 V303 注入一次页擦除失败，确认错误、重新上锁、恢复时钟并保持停核，同一会话重试成功 |
| 3.1 的 CH32V203、CH32V307 | 查询、擦除、240 字节下载、复位、单独校验和快照一致性检查 |
| 3.1 的 CH32V305FB | GUI 对整片擦除在发送指令前就报错。取消 `Erase All` 后，单独编程、校验和组合下载成功。ROM/RAM 查询返回目标 OBR 的字段，GUI 显示值不作为物理容量依据，固件限制写入到 128 KiB 以内 |
| 3.1 的供电菜单 | 3.3 V、5 V 和两路同时开关共八个控制请求，逐次检查模拟输出状态。没有实际给目标供电 |
| 自编译 WCH 分支 OpenOCD x86 | 通过 RV 端点识别模拟 V303、停核、读写 RAM、单步（PC 从 `0x08000100` 到 `0x08000104`）、恢复、烧录 240 字节、校验、复位和独立快照。`wch-riscv.cfg` 的原始 BIN 偏移是 `0x0` |
| [WCH 原版 OpenOCD](https://github.com/openwch/openocd_wch/tree/e39efea3b937f4f195bc27b5c08ba75c6123f44a) 2023-05-05，RV | 原版 `wch-riscv.cfg` 识别 V303。停核、RAM 写回 `0x51a7c0de`、PC 从 `0x08000000` 单步到 `0x08000004` 并恢复。另接 Zephyr SDK GDB 读芯片 ID、改 RAM 和 a0、单步及断开。断开后原版脚本仍停核，显式 `resume` 后恢复运行 |
| WCH 原版 OpenOCD 2023-05-05，ARM | 原版 `wch-arm.cfg` 从 Zephyr 虚拟总线的枚举描述符找到 `8012` 的 `01/81`，通过 SWD 识别 F103、F203 的 Cortex-M3 和 `wch_arm` Flash bank。读写 RAM 和 r3，在 SRAM 单步 Thumb NOP（`0x20000100` 到 `0x20000102`），恢复、复位停核、复位运行。两份 64 KiB 快照与调试前相同 |

**原版 OpenOCD 的 RISC-V 跨页检查。** 4,631 字节 BIN 在该版本中声明 5,120 字节，另上传 512 字节编程例程，实际发送两批各 4,096 字节的数据，得到两次应答。探针丢弃下载例程和声明以外的补齐包。校验阶段另经 DMI 将 RV32I 校验程序写入模拟目标 RAM，由受限的测试解释器运行到 `0x20000018` 的 `ebreak`。主机返回 `Verified OK` 并复位。下载、调试和 GDB 后三份独立的 480 KiB 快照都与原始输入吻合，文件以后全部为 `FF`。

**原版 OpenOCD 的 ARM 下载与调试。** 原版 `wch-arm.cfg` 对 F103 和 F203 分别执行 `program ... verify reset`。两种型号的 240 字节和 4,631 字节 BIN 共四次下载均得到 `Verified OK`，独立核对完整的 64 KiB。较大样本实际写了 20 块共 5,120 字节，F103 和 F203 分别触发 40 次和 20 次页编程。在两个模型上仅改变校验文件的末字节，都只报告 `0x08001216` 不同，Flash 全部字节保持不变，内核停住。用工具包自带的 `openocd/wch-arm.cfg` 配合同一个原版程序，两个模型各通过一次 240 字节下载、校验、复位和读回。

在 F203 上另用 Zephyr SDK 的 ARM GDB 读芯片 ID、读写 RAM 和 r3，Thumb 单步从 `0x20000120` 到 `0x20000122`。虚拟 GPIO 较慢，设置 `set remotetimeout 40`，OpenOCD 仍有 `keep_alive` 警告。`detach` 后核保持暂停，显式 `resume` 后确认运行，整个 Flash 与调试前相同。原版脚本和本应用启动器的断开行为见 [调试指南](openocd.md)。

**早期版本的大文件检查。** 3.1 在 V305FB 模型上对当时的 `linke-native.bin` 执行 Program、Verify、Reset and Run，发送 302 个 256 字节页，收到 19 次状态应答。两次直接读取模型，确认 77,084 字节与该次输入文件逐字节相同，128 KiB 范围内其余 53,988 字节及模型中 128 KiB 界限以后的哨兵区仍为 `0x5a`。随后按 F11 独立校验，再传 302 页并收到 19 次应答。第三份独立的 480 KiB 快照与校验前相同。目标内核状态为运行，Flash 已重新上锁，时钟配置已恢复。这里仅模拟调试状态，未执行下载的程序。

**验证边界。** 传输层在进程内替换 USB 访问，按主机提供的缓冲区大小截取返回数据。没有验证 Windows 真实设备发现、驱动绑定、USB 物理时序、实际下游 Flash。这组命令行实验没有运行 Studio，后续 IDE 实验单列于下。测试模型的存储区大小不证明实物可用容量。原版 ARM OpenOCD 的下载实验另用独立的 Unicorn 2.1.4 测试环境模拟上传到 SRAM 的编程和 CRC 校验例程，校验运行到 `BKPT`。未模拟真实编程电压和 Flash 时序。该环境与进程内 USB 转发库没有打包。仓库的 `tests/utility.py` 可在没有厂商程序的 Linux 上复现 USB 协议、Cortex-M 调试、上游 OpenOCD 和 DMI 测试。它不自动启动原厂 GUI 或复现上述专用环境。操作方法见 [原厂工具指南](native.md)。

### MounRiver 的工具组件

从 [MounRiver 下载页](https://www.mounriver.com/download/) 的 Windows Studio 3.2.0 和 Linux x64 Toolchain 2.4.0 提取程序。在同一套隔离测试条件下分别启动 Windows 原版程序和 Linux 原版程序，这一轮仅使用命令行，IDE 的专项实验见下文。Windows 的 USB 调用在 Wine 进程内转发，Linux 只在测试进程加载虚拟传输层。完整包的 `validation/history/mrs-check.txt` 和 `validation/history/native-utility.txt` 是早期版本的记录，分别保留输入镜像和程序摘要。以下表格中的原始实验早于 V317 改动。新版镜像、型号和主机程序的复测单列于后。

| 原版组件 | 已核对的操作和结果 |
| --- | --- |
| WCH-LinkUtility 文件版 3.4.0.0，组件标记 3.4.1 | RV 与 ARM-WINUSB 双向切换。V303、V307、V203、V305FB、F103、F203 组合下载及单独 F11。V305FB 取消 Erase All，240 字节后仍是哨兵。F203 校验文件末字节错误返回 `41 01 01 05`，64 KiB 不变。RV 和 ARM 对保护写请求都返回拒绝 |
| 3.4 和 V303 | 4,631 字节样本补一个零。另测当时的 `303-native.bin`，76,528 字节，下载和 F11 各 299 页、19 个应答。两次独立 480 KiB 快照相同，镜像后全 `FF` |
| Windows OpenOCD 2.16 与 Linux OpenOCD 2.8 | 两版均在 V303、V305FB、F103 和 F203 执行 `program`、`verify`、`reset`。4,631 字节样本在 V305FB 后补 489 个 `FF`，5,120 字节以后保留原内容。另一组三种模型的文件后为全 `FF`。逐字节比对独立存储快照 |
| Windows RISC-V GDB 17.1 与 Linux RISC-V GDB 12.1 | V303 读 ID、读写 RAM 和 a0、单步至 `0x08000004`，断开后显式恢复。两版均用 380 字节的 ELF 执行 `load` 和 `compare-sections .text`。Windows 另测零基址和 Zephyr 基址的硬件断点、继续、删除和单步 |
| Windows OpenOCD 配 Zephyr SDK ARM GDB、Linux OpenOCD 配同包 ARM GDB 8.3.1 | F203 读 ID、RAM 和 r3，Thumb 单步到 `0x20000122`，Flash 保持不变。Linux 另测 384 字节 ELF、段比较和 `0x0800000a` 硬件断点。原版脚本断开后停核，显式恢复后检查运行状态 |

**早期版本的 ELF 核对。** Windows 原版 OpenOCD 2.16 使用 `wch-riscv-zephyr.cfg` 的 `0x08000000` bank，对 `303-native` 的完整 Zephyr ELF 返回 `Verified OK` 并复位。快照的 76,528 字节和所有带文件内容的 `PT_LOAD` 段完全一致。ELF 与 BIN 中有内容的分配节均一致，只有偏移 `0x312–313`、`0x1094a–b`、`0x128fc–ff` 共 8 字节是对齐空隙，ELF 为 `00`，BIN 为 `FF`。比对或复核时用下载时的同一种格式。此测试只验证下载和模拟目标状态，不运行整份 Zephyr 程序。

**启动器与自编译版本。** `--backend wch --inspect` 在原版 Linux OpenOCD 2.8 连接 `wch-native` 的 V303 和 `linkdap` 的 F103、F203，均读出 ID 和 PC，恢复运行，未改 Flash。该版 ARM 程序对 `multi` 仍会发送 `02/83` 私有查询，实验中无法完成连接。工具会在打开设备前拒绝这一组合。早期构建的 `wch-x86` 与原版 GDB 17.1 也完成了 V303 小型 ELF、段比较和断点。另从同一份 `wch-multi` 静态库重新链接虚拟 USB 传输层，使用 `multi` 的 `01/81` 成功给 F103、F203 写入 4,631 字节并校验复位，快照和原版相同。F203 还完成了上述 384 字节 ELF 与硬件断点测试。重新链接的程序与交付 EXE 不同，不能证明真实 WinUSB 连接。

### 早期 GUI 与下载复测

- `validation/history/hex-check.txt` 中，WCH-LinkUtility 3.4 先用早期的稀疏 HEX 重现文件格式差异，8 个空隙填成 `00`。当时在 V303 模型下载 `303-native.flat.hex`，先用同一 HEX，再用 `303-native.bin` 分别做 F11 校验。三次操作各传 306 页并读到 20 个状态。三份独立快照与 78,272 字节的 BIN 加 `FF` 尾部完全相同。V208 与 V317 另做 4,631 字节样本的查询、组合下载、单独 F11 和读回对照。GUI 为 V317 提供 512 字节例程。
- `validation/history/elf-check.txt` 的两版原厂 OpenOCD 分别对 V303、V305FB、V307 执行整份 ELF 的 `program verify reset`。共 6 次，均报告校验成功、复位后运行。输入 ELF 和当时交付的 ELF 的入口 `0x080001ac`、4 个 PT_LOAD 段及所有带数据的分配节相同，调试信息可不同。输入范围分别长 78,272、78,828、78,652 字节，分配节分别为 22、21、21 个。主机声明 78,848 字节，收到 20 个应答。两端完整快照相同。与 BIN 比较，只有节间的 8、4、2 个字节由 `FF` 变成 `00`。V305FB 未做整片擦除，传输结束后的区域保留 `5A`。
- WCH-LinkUtility 3.4 另测 V203CCT6 和 V003F4P6 的原厂 GUI 下载与独立 F11。前者选 `CH32V205/3CCT` 和双线，436 字节各 2 页。默认单线在编程前失败。后者选单线，620 字节各 10 页。两者分别检查 256 KiB、16 KiB 的内容以及边界外的 `5A`。
- `validation/history/evt-check.txt` 使用原版 [CH32V307 GPIO_Toggle 工程](https://github.com/openwch/ch32v307/tree/8b3699d9e4eafc3102e382b74266a1165a2bb584/EVT/EXAM/GPIO/GPIO_Toggle) 的 D8C 启动文件和零地址链接脚本。MounRiver GCC 12.2.0 编译出含 7,760 字节加载数据的 ELF。Windows 2.16 配 GDB 17.1、Linux 2.8 配 GDB 12.1，各按原版配置和 `--mrs --elf` 入口运行一次。四轮 `load` 后 `.init`、`.vector`、`.text`、`.data` 全匹配，单独读取的 480 KiB 快照一致。GDB 能定位 `main.c` 第 55 行，列出并删除 `main` 的硬件断点。原版脚本直接断开后停核，使用 `monitor resume` 再断开时保持运行。此项没有执行 GPIO 示例，也不以设断点证明实际命中。命中和单步见前面的小程序测试。
- V305FB 模型使用 3.4 取消 Erase All，组合下载当时的 `linke-native.bin`，再单独 F11，各传 308 页并读取 20 次状态。两次快照的前 78,828 字节与当时的镜像一致，后面的 52,244 字节及模型的扩展区域均保持 `5A`。GUI 可能显示 224 KiB，固件传回的容量是 128 KiB。不能据此扩大写入范围。
- `validation/history/family-check.txt` 记录早期双线复测。Windows 2.16 和 Linux 2.8 各在 10 种目标做 4,631 字节 BIN 的下载、校验、复位和快照。含 V203、V208、V303、V305FB、V307、V317 和 4 种 `ce` 家族 ID。每次对齐到 5,120 字节，读取两次状态。V305FB 走 `02 0b` 并保留写入范围外数据。V317 的原版加载例程长 448 字节，GUI 使用 512 字节，hathach 的源码为 440 字节。三种长度以及截断、更换芯片和越界拒绝都有覆盖。
- `validation/history/swio-mrs.txt` 使用带选线功能的同一模拟固件。两版原厂 OpenOCD 共 2 次配置检查、8 次单线连接和 12 次下载。四种 V003 ID 均测试 620 字节载荷的 ELF。F4P6 另测 BIN 及整片 16,384 字节。16 KiB 内的内容与边界外的守卫数据均由独立通路核对。
- `--mrs` 入口用上述两版程序分别检查 RV 和 ARM 的配置，又对七种 RV（含 V203CCT6）及 F103、F203 各查一次 ID 和 PC。四次配置检查均未访问 USB，18 次连接检查均恢复运行，独立快照未变。Windows 版在 Wine 中运行，测试对可执行文件选择、路径、设备发现和传输做了环境适配。另在 Windows 原生环境用原厂程序运行两条 `--check`，未初始化调试器。
- `validation/history/bridge-check.txt` 记录 Windows x86 与 Linux libusb 桥各连接一种 V003 单线以及七种双线 RV 模型（V203、V203CCT6、V208、V303、V305FB、V307、V317）。两端使用相同的上游 Linux OpenOCD 和 GDB。检查 DMI `0x7f` 与 ESIG 一致、RAM 与 a0 读写、硬件断点、单步、普通 `break`、断开后运行状态和整块 Flash 未变化。仅在测试进程中替换了 USB 访问，Linux 桥检查了四个端点，只申请和释放接口 0。

## 历史记录 · 原版 MounRiver Studio 3

原厂 IDE 在隔离目录内运行，测试扩展调用 `mrs-team.mrs-vscode` 的原生调试及下载命令，读取调试事件。关闭 Build Before Debug。原厂 GDB 和编程库未修改，测试传输层将 USB 请求交给 Zephyr `native_sim`。下表中的芯片都是模型。**未覆盖真实 USB 枚举、Windows 驱动绑定、下游电气、长期运行及量产。**

| 入口 | 实际覆盖 |
| --- | --- |
| Windows 3.2.0 Download | Windows Sandbox，原版 IDE 扩展 1.1.0、64 位 CommunicationLib 2.12。用 `mrs-vscode.download`，不启动 OpenOCD。7 种双线 RV、4 种单线 V003、F103 和 F203 共 13 种型号。另下载了当时的 V303 和 V305FB 整份 BIN。此行是修复指令缓存之前的构建记录。见 `windows-download-v10.txt`、`windows-dual.txt`、`windows-swio.txt` |
| Linux 3.0.0 Download | 16 个型号，4 种 V003、10 种双线 RV、2 种 ARM。原版下载、校验、复位均完成，各取一次独立快照。三种探针主控用完整 BIN，其余用短样本。见 `linux-studio.txt` |
| Linux 3.0.0 Start Debug | 同一组 16 个型号共 17 次，原厂扩展启动工程任务，原厂 GDB 下载短程序。全部命中源码断点、单步、结束任务并读回。F103、F203 在 `arm.S:12` 停住，单步到第 13 行，使用 Unicorn 模拟上传到 RAM 的 Thumb 例程。V003 四种封装和 V203C8T6 检查 EBREAK 插入与还原，其余使用硬件断点。见 `linux-studio.txt` |
| Linux 3.0.0 V003 两种指令宽度 | V003F4P6 分别测试 436 字节未压缩、404 字节压缩的 RV32E ELF。源码第 8 行分别命中 `0x08000008` 和 `0x08000004`，单步到第 9 行，地址分别为 `0x0800000c` 和 `0x08000006`。两条 `0a` 插入和恢复命令的地址都包含双重基址。完整快照证实原指令已恢复。见 `linux-studio.txt` 和[源码解释](protocol.md) |
| Windows 远端与 Linux 本地工程调试 | `mrs-ide.txt`、`mrs-ide-v6.txt` 保留早期试验的独立输入摘要。Windows 原厂 GDB 经回环地址连 Linux 原厂 OpenOCD。早期仅加载符号，后续也使用下载工程。V203C8T6 有 EBREAK 与 C.EBREAK 的写入、单步、还原记录。V303 和 F203 分别命中 `rv.S:8` 和 `arm.S:12`。仅调试短程序。部分远端会话结束时保持停核，应在断开前检查状态 |
| 早期完整 Zephyr 与 EVT 文件 | V303 旧版 BIN 为 78,244 字节，`load.elf` 显式补至 78,336 字节。下载后 PC 为 `0x080001ac`，可解析 `main.c:29` 的 `0x080007fc`。另从零地址加载 V307 EVT 的 4 节共 7,760 字节。均未在模型内执行整个程序。当时交付的三种完整 ELF 的检查见 `elf-check.txt` |
| 两个平台离线工程 | 15 个 WCH Flash 预设和 ARM 样本，Linux 另含零地址 V307 EVT。核对调试器配置、`image.elf`、`image.bin`、`load.elf`、符号路径和任务。`symbols-only` 无下载文件。V305FB 的 Download 工程默认取消 Erase All |

**SDK 模板。** 当前 Windows 3.2 共 49 个，Linux 3.0 共 48 个。每项检查型号、编程类型、SVD、调试参数、ELF 和 BIN，V003 使用 RV32E 输入和单线。Windows 多一个 `CH32V203K8U7`。SDK 将 `CH32V203CCT6` 列为 `CH32V205`。探针用双线核对 DM、ESIG 和 256 KiB 容量，编程按 V3B 顺序装入 64 个字再提交。连接确认失败、容量或芯片不符、保护生效时均拒绝写入。模板数量不代表实测器件数量。

在完整包或独立调试包的根目录运行以下命令可复测 15 个 WCH Flash 预设。脚本只在临时目录创建工程，运行本机工具链的离线检查并对照清单，不会打开 IDE 或 USB。附加预设名可限定范围，例如 `303-native linke-native`。

~~~powershell
python source/zephyr/apps/multi_probe/tests/check_mrs.py --mrs "D:/MounRiver Studio" --kit .
~~~

**Download 与 Start Debug。** 前者向编程库提供原长度的 `image.bin`，后者由 GDB 使用带填充的 `load.elf`。V305FB 的 Download 不发整片擦除，无法约束 GDB 或其他下载工具。下表的页数和应答来自原厂 Download。Windows Studio 的记录对应修复前的构建，Linux Studio 使用稍后的一版固件。两种输入分别列出。对照前先将模拟 Flash 填成 `5A`，通过另一条通路读取写入后完整快照。RISC-V 为 480 KiB，ARM 为 64 KiB。扩展区只用于检查越界。

| 目标与输入 | 说明 |
| --- | --- |
| V303VCT6 的 `303-native.bin`，78,272 字节 | Windows 和 Linux 各 306 页、20 个应答，文件后全 `FF` |
| V305FBP6 的 `linke-native.bin`，78,828 字节 | Windows 和 Linux 各 308 页、20 个应答。无 Erase All，128 KiB 内余下的 52,244 字节和扩展区保持 `5A` |
| V307VCT6 的 `307-native.bin`，78,652 字节 | Linux 308 页、20 个应答，文件后全 `FF` |
| V003F4P6、F4U6、A4M6、J4M6 | Windows 620 字节，各 10 页。Linux 436 字节，各 7 页。每项 1 个应答，核对 16 KiB 及外部守卫区域 |
| V203C8T6、V203CCT6、V208RBT6、V303VCT6、V305FBP6、V307VCT6、V317VCT6 | Windows 双线小程序各 436 字节，1 个应答。11 个 RV 型号均在切换 CDC 选线后通过 HID ID 3 回读 |
| V203C8T6、V203CCT6、V205VCT6、V205RCT6、V205CCT6、V208RBT6、V317VCT6 | Linux 双线短程序各 436 字节，2 页、1 个应答。V205 和 V203CCT6 检查 256 KiB 边界 |
| F103C8T6、F203C8T6 | Windows 和 Linux 各用 412 字节，私有 `02/83` 端点，4 组应答 |

源自原版 Studio 扩展的速度映射在两个系统上不同。Windows 使用 Default，Linux 3.0 回退到 High。首次在 Linux 的独立下载环境运行 V003 时未装对应模板，操作在发送第一个 USB 包前就停止。补齐同版 SDK 后四种封装均通过。F103 首次调试在下载阶段超时，查到虚拟目标没有启用 ARM 工作区。重建 `vswio` 配置时增加 `-DPROBE_TEST_UNICORN_ROOT=<Unicorn 2 目录>` 后，F103 和 F203 各执行两次 256 字节工作区编程并命中 BKPT。真实固件不需要 Unicorn。

**Windows 下载库的额外检查。** 早期另在 Wine 下直接调用原厂 `McuCompilerDll.dll` 的 `MRSFunc_FlashOperationExB`。7 个 RV 和 2 个 ARM 模型的组合编程、单独校验都返回 0。仅修改主机文件最后一个字节后，9 个错误校验均返回 110。单独校验前后快照相同。这个测试与 Windows Sandbox 原版 IDE 中执行 Download 分别记录。

Windows 3.2 的扩展会从工程文件重写调试配置。仅打开普通文件夹时可能缺少 `flashConfig`，因此推荐带 `--mcu` 的工程入口。在 F203 的导入结果中，`skipDownloadBeforeDebug` 显示为假，但 `loadImage` 为假且 `executableFile` 为空。实际日志中无 `load`，快照不变。仍应使用 `symbols-only` 工程并核对下载选项。各版的操作顺序见 [Studio 指南](openocd.md)。

## 历史记录 · OpenOCD 目标脚本

早期在 Ubuntu 上分别从源码编译 `wch-x86`、`wch-winusb`、`wch-multi` 和上游 `dap-openocd`。同一交叉工具链使用 `SOURCE_DATE_EPOCH=1798588800` 在两个不同目录各构建一次，四套文件逐字节相同，未保留临时目录。详见 `validation/history/openocd-rebuild.txt` 和 [构建说明](linke.md)。

在固定版本的上游 Windows OpenOCD 中，402 份 `target/*.cfg` 及子目录配置分别使用 SWD 和 JTAG 执行 `noinit` 检查，共 804 次。通过条件是指定的传输方式被选中，有目标声明且配置阶段未报错。44 份仅 SWD 通过，178 份仅 JTAG 通过，120 份两者通过，60 份均未通过。后者可能依赖特定适配器、板级变量、链配置或其他传输。**342 份可声明目标的配置并不代表实测 342 款芯片**。结果在完整工具包的 `validation/history/openocd-targets.csv`。本项目的 `ch32` 双线桥和 `ch32f` SWD 脚本另行测试，均未计入这 402 份配置。两个通用 CH32 调试脚本都没有配置 Flash bank。

`validation/history/upstream-inspect.txt` 单列连接测试。Windows 和 Linux 上游 OpenOCD 通过本机 TCP 进入 Zephyr 虚拟 USB 的 `01/81`，分别用 `linkdap` 和 `multi` 两种身份。`st/stm32f1x` 走 SWD，DPIDR 为 `0x1ba01477`。`silabs/sim3x` 走四线 JTAG，TAP 为 `0x4ba00477`。8 组均由原版目标脚本识别出 Cortex-M3，`--inspect` 返回 `running`，模型未收到复位，64 KiB Flash 逐字节未变。模型在空闲时报告 DHCSR.S_SLEEP，未执行应用。只模拟内核调试口和必要的外设寄存器，没有验证 ST 或 Silicon Labs 的实际芯片、Flash 驱动或定时。

~~~sh
python -B apps/multi_probe/tests/check_targets.py openocd-targets.csv --openocd /path/to/openocd
python -B apps/multi_probe/tools/probe_openocd.py --target st/stm32f4x --transport jtag --check
~~~

## 历史记录 · 调试符号

完整工具包与独立调试包的 `symbols` 下有 23 份 ELF，另附 GDB 路径映射和 `symbols/sources.json`。本轮用 SDK GDB 的 `info sources` 筛出 23 个预设引用的 271 个 `/zephyr` 源文件。逐个比较独立构建树和包内摘要，并核对 `kernel/init.c`、`main.c` 与 16 个 WCH 预设的 `vector.S`。记录在 `validation/debug-files.txt`。这份清单不含外部 HAL、工具链和所有生成文件。GCC 针对 C 和汇编使用 `-fdebug-prefix-map` 重建调试信息。入口、全部 `PT_LOAD` 虚拟地址、物理地址、权限、内存大小和数据均与独立构建相同。另核对了 BIN、HEX、UF2 及清单，使用 Windows Zephyr SDK 的 RISC-V 或 ARM GDB 查找 `main`，将列出的源码逐行对照包内文件。结果在 `validation/symbols-check.txt`。早期另用 Windows 原版 MounRiver GDB 17.1 直接打开三种 `-native` ELF，核对 `main`、`wch_execute`、`hid_get` 的源码行和包内文件一致，记录在 `validation/history/mrs-symbols.txt`。可在解压后的根目录运行 `riscv64-zephyr-elf-gdb -q -nx symbols/303-native.elf -x symbols/source.gdb`，再输入 `list main`。`symbols/303-ram.elf` 只适合 SRAM。

## 历史记录 · 主机与启动代码测试

Windows 和 Linux 各执行 99 项控制工具、13 项安装保护、22 项 IAP 测试，共 134 项，均无跳过。控制工具包括 30 项 Studio 工程测试，涉及 RV32E、型号映射、地址和符号、下载隔离、容量及输入变更。另查 HID、CDC、重枚举、端口、驱动、探针筛选、调试器命令与 Tcl 错误处理。安装测试核对 UID、备份、1 KiB 填充和校验失败。IAP 测试使用模拟传输检查原厂文件、版本、端口、发送顺序和失败处理。DMA 用模拟寄存器和 USB FIFO 运行实际驱动函数。

~~~sh
python -B apps/multi_probe/tests/test_probe_ctl.py -v
python -B apps/multi_probe/tests/test_wch_board.py -v
python -B apps/multi_probe/tests/test_linke_iap.py -v
python -B apps/multi_probe/tests/test_dma.py
~~~

Unicorn 使用四种标准 LinkE ELF 和 `linke-slot` 的符号与同目录 BIN 执行实际 RV32 指令。偏移构建另检查 `mtvec=0x200f` 与 103 个中断向量。覆盖 EARLY 与 APPLICATION 初始化、S1 与 HSE 四种组合、PA5/PB12 上电锁存、PC9 指示灯、自身 SDI 释放、HSE ×12、USBHS 三分频、IRQ、EP0 DMA 和 USART3 引脚及分频。完整镜像另查到 EP7 IN 和 EP4 OUT，测试 DAP 与 WCH 查询、JTAG 引脚延迟启用和断开释放。`linke-native` 另检查低有效的两路供电引脚、相邻 GPIO 不受影响和恢复关闭。外设寄存器和 UID 为模型提供，未模拟完整调度、中断投递、供电或实际 PHY。

~~~sh
python -m pip install unicorn==2.1.4 pyelftools
python -B apps/multi_probe/tests/test_linke_boot.py build-multi-probe/linke-full/zephyr/zephyr.elf build-multi-probe/linke/zephyr/zephyr.elf build-multi-probe/linke-wch/zephyr/zephyr.elf build-multi-probe/linke-native/zephyr/zephyr.elf
~~~

另对六个 `-full` 和三个 `-native` 交付镜像执行 [管理接口指令测试](../tests/test_management_elf.py)。Unicorn 从 ELF 获取符号，核对并装载对应 BIN，运行 RISC-V 和 ARM Thumb 的 `hid_get`、`hid_set`、`console_irq` 和管理状态代码。主机使用实际的 `probe_ctl.selftest`。CDC 的底层 FIFO 和 IRQ 由测试提供，每次最多接受 3 个回复字节。九个镜像都能从上电状态交叉切换并恢复，八个在 `multi` 身份下支持 5 种模式，Dongle 支持 4 种。另执行 HID ID 2 和管理 CDC 的 USB 身份请求与恢复检查。另检查处理请求中和调试已连接时拒绝换模式，USB 重置时丢弃半行命令。

六种 WCH 完整镜像还运行实际 UDC 初始化与端点启用函数，检查 RCC、PFIC、双向 EP0、7 个 IN 和 4 个 OUT。两个 V303 镜像另检查 USBFS 的 48 MHz 分频选择与八块 DMA 缓冲地址。V307、LinkE 的四个镜像检查 WCH 身份下 USBHS 强制 FS、返回 `multi` 后恢复 HS。这里使用模拟寄存器，IRQ 投递、晶振起振、真实 USB 主机枚举仍需实物验证。可以一次传入多个 ELF。

~~~sh
python -B apps/multi_probe/tests/test_management_elf.py build-multi-probe/303-full/zephyr/zephyr.elf build-multi-probe/linke-full/zephyr/zephyr.elf build-multi-probe/307-full/zephyr/zephyr.elf build-multi-probe/pico-full/zephyr/zephyr.elf build-multi-probe/nrf52840-full/zephyr/zephyr.elf build-multi-probe/nrf-dongle-full/zephyr/zephyr.elf build-multi-probe/303-native/zephyr/zephyr.elf build-multi-probe/307-native/zephyr/zephyr.elf build-multi-probe/linke-native/zephyr/zephyr.elf
~~~

在解压的 Windows 完整包根目录执行下面的测试。需要 GCC 和 Git。脚本校验 WCH OpenOCD 归档，应用和构建脚本相同的 `wch-write.patch`，从中提取 `wlink_write` 等主机函数，和应用 WCH 代码一起编译。内存队列模拟 USB，DMI 模拟下游 305FB。四个镜像的例程上传、数据分包、应答、保护检查、复位停核和断开恢复均通过。另测短包、错误应答、未对齐前缀、8,191 字节的尾部填充和失败后不复位。此处没有使用物理下载器。

~~~sh
python -B source/zephyr/apps/multi_probe/tests/test_wch_openocd.py source/openocd/wch-openocd-src.tar firmware/linke.bin firmware/linke-wch.bin firmware/linke-full.bin firmware/linke-native.bin
~~~

### 随包驱动的 V003 和 V205 边界

早期检查使用当时构建的 `wch-x86/openocd.exe`，测试传输库接到 Zephyr 虚拟总线。V003F4P6、F4U6、A4M6、J4M6 与 V205VCT6、RCT6、CCT6、V203CCT6 各执行 4 项。分别核对 16 KiB、256 KiB 的 bank，每项另取 491,520 字节快照，容量之外全为 `5A`。

- 物理基址和零地址各下载一次 620 字节输入，均通过校验、复位并恢复运行。
- 最后一页写入 64 或 256 字节，校验一致。这组刻意从整片擦除开始。向量位置仍为 `FFFFFFFF`，[detach](../src/wch/wch.c) 保持停核。不能把这种下载当成保留其他页面的更新。
- 起点恰好越界时，通用 OpenOCD 命令提示 `no flash bank found`，仍显示 `Programming Finished`。`verify` 返回失败，进程以 1 退出。没有擦除命令或 EP02 数据，完整快照未变。

### 目标串口复测

WCH-LinkUserManual V2.8 表 3 列出 12 档速率。原先三款 WCH 板使用 144 MHz PCLK1，1200 波特的分频值超出 16 位，实际固件返回 `-EINVAL`。现在由应用的 overlay 选择 APB1 二分频，保持 CPU、APB2 和 USB 的时钟设置。`303-ram` 使用 APB2 上的 USART1 且不选择此属性，BIN 和对应实测记录一致。

- `validation/history/management-elf.txt` 运行六份 `-native` 或 `-full` ELF 的实际 RCC 与 USART 代码，核对 USART2/3 为 72 MHz、USART1 和两个 USB 时钟门的 AHB 总线查询为 144 MHz。每个镜像依次设置 1200 至 921600 的 12 档 8N1，读取 BRR 和驱动配置。按标称时钟计算误差低于 0.2%。零值、过慢或过快的设置会返回错误，原分频和配置保持不变。
- `vfull` 与 `vfullhs` 通过 Zephyr USB 主机向目标 CDC 设置并回读各档速率，在 `multi`、`wch-native`、`linkdap` 三种身份分别双向核对每档 37 字节，另查管理 CDC 仍为 115200。虚拟 UART 不产生真实波形。实际波特率误差和高负载持续传输需要硬件回环测量。

### WCH 的 west 和安装流程

`tests/check_west.py` 导入 Zephyr 的 OpenOCD runner，对所有 16 个 WCH 预设分别捕获下载和 `--verify-only` 命令，不启动 OpenOCD。15 个 Flash 构建都使用带目标检查的 BIN 写入，`303-ram` 只允许 SRAM 的 ELF 加载。补丁同时修正了没有板级 `support` 目录时，V307 使用外部配置会触发的路径错误。

~~~sh
python -B apps/multi_probe/tests/check_west.py --build-root build-multi-probe
~~~

另将三种 `-native` 生成的写入及校验命令交给当时的 `wch-x86` 执行。使用虚拟 DLL，替换测试路径并关闭 GDB 端口，分别在 V303、V305FB、V307 模型检查写入、读回与单独校验后的 480 KiB 快照。错接三次均在写入前退出，Flash 保持原内容。`west` 的检查只覆盖型号和选项状态，LinkE 还检查容量，不能代替备份和 UID 核对。

在两个独立 V305FB 模型上运行 `wch_board.py` 的识别、备份和安装。`wch-x86` 使用当时的 EXE 配测试 DLL，`wch-multi` 使用同一静态库重链接虚拟 USB。仅替换设备发现和进程传输，模拟超时放宽到 18,000 秒。每次连接重新核对芯片 ID、UID、选项状态和容量，实际写入会话先对照 131,072 字节备份执行 `verify_image`。`linke-native.bin` 的 79,088 字节加上 784 字节 `ff`，共回读 79,872 字节。两次结果一致。128 KiB 内余下的 51,200 字节以及模型扩展区均保留 `5a`，复位后恢复运行。这个实验不覆盖物理 LinkE 安装、驱动、S1、启动和恢复。

## 历史记录 · Zephyr 原生仿真与 GDB

Linux 或 WSL 中准备 west 工作区、Zephyr Python 依赖、本地 C 工具链、Ninja、pyserial、支持 CMSIS-DAP TCP 的 OpenOCD、RISC-V GDB 和 ARM GDB。`native_sim/native/64` 使用回环和 PTY。保持测试端口空闲，包括 2542–2543、3338、4441–4442、6668、7000–7003 和 9824–9825。各场景串行执行，不要使用 Python 优化模式。

~~~sh
python -B apps/multi_probe/tests/run.py --openocd /path/to/openocd --gdb /path/to/riscv64-zephyr-elf-gdb --arm-gdb /path/to/arm-zephyr-eabi-gdb
python -B apps/multi_probe/tests/run.py --no-build --case vswio --case vutility --case vdebug --case vdebug2 --openocd /path/to/openocd --gdb /path/to/riscv64-zephyr-elf-gdb --arm-gdb /path/to/arm-zephyr-eabi-gdb
python -B apps/multi_probe/tests/run.py --build-dir build-image-test --case vfullhs --linke-image build-multi-probe/firmware/linke-full.bin
~~~

| 场景 | 覆盖内容 |
| --- | --- |
| `plain` | XVC 拆包和合包、长扫描期间另一路响应、remote_bitbang、DAP TCP、UART 与互斥 |
| `model` | SWD WAIT/FAULT、奇偶校验、MEM-AP、延迟读、JTAG IDCODE 和 ADIv5 JTAG-DP 的 WAIT、WriteABORT、TransferBlock 与匹配读。OpenOCD 两种后端和两种线协议 |
| `hostserial` | 专用 UART 代理、错误 CRC、无效目标、超长和转义帧、客户端退出和 OpenOCD 访问 |
| `rvdtm` | RISC-V DTM、DMI、双线 GPIO、错误恢复、OpenOCD 与 GDB 读写寄存器和 RAM、单步、断开恢复 |
| `vswio` | 36,492 帧，V003 四种 ID、双重基址断点、边界及保护拒绝、两种页长。CDC 和 HID 选线，经 V303、V205 切回 V003，检查 USB 切换后选线保留。上游 OpenOCD 读取 ID、PC 并恢复 |
| `vusb`、`vhs` | FS/HS 虚拟 USB，BOS、MS OS 2.0、DAP、CDC 的 115200 与 921600 设置及反复配置 |
| `vwch` | WCH 命令和数据、RVSWD、模拟 DMI 和页编程、ACK、异常中断、305FB 128 KiB 边界及 `02 0b` |
| `vfull`、`vfullhs` | `2fe3:0206` 六接口，64/512 字节最大包、HID 与管理 CDC、目标 UART 二进制传输、忙时拒绝、USB 重新配置、WCH 和 DTM 共存 |
| `vutility` | RV 冷启动，原厂双向切换，实际管理脚本经 HID/CDC 分别执行 `usb-test --check-tools`、循环身份并恢复 JTAG。用设备、接口和字符串描述符校验 `link-check`、`wch_info` 和 `dap_info`。上游 OpenOCD 经 LinkDAP 的 `01/81` 读取 SWD DPIDR。`check_cortex_m` 检查 Cortex-M3 停核、寄存器、Thumb 单步、跨 1 KiB 和 4 KiB 边界的 RAM 传输和复位。`ch32f --inspect` 检查 F103 和 F203 的芯片 ID、PC 和恢复运行。`02/83` 独立验证两种 ARM 型号。通用 `--inspect` 分别经 SWD 和 JTAG 查询测试内核，跳过 MEM-AP 和延迟检查的第二核。另测电源互斥、停滞超时、错误恢复、不同 RV 模型的读写和容量边界、V205 的四种芯片 ID、双线确认、V3B 写入、保护和传输中更换目标的拒绝路径、经 DMI 上传到模拟 RAM 的小型 RV32I 测试以及无补齐、部分补齐、整批补齐的最后一次应答 |
| `vcompact` | `2fe3:0207` 四接口，只有 CLK/DIO，保留 HID 和管理 CDC，拒绝物理 JTAG，验证 WCH 和 DTM |
| `vdebug`、`vdebug2` | 真实控制脚本经虚拟 HS 和两线 FS 端点双向切换 5 或 4 种模式并恢复 SWD。真实 OpenOCD 和 GDB 经测试转接访问模拟目标，检查 `--inspect`、调试忙与断开自动恢复 |
| `vnocdc` | 仅 CLK、DIO 的精简 DAP，拒绝物理 JTAG，检查未接复位线和四种输出组合读回 |
| `vquad` | 高速 USB 九接口、四路 CDC、双目标 USB/TCP 并发、互斥与 VREF 丢失后关闭 OE |

Linux 中运行全部 16 个场景，另以 Windows 上游工具复跑 7 项、Linux Studio 的 GDB 复跑 4 项。详见 早期记录 `matrix-v18-linux.txt`、`matrix-v18-windows.txt`、`matrix-v18-mrs.txt`。`vswio`、`model`、`hostserial`、`rvdtm`、`vdebug`、`vdebug2`、`vutility` 中调用上游 OpenOCD 的用例分别使用 Linux 和 Windows 编译版。三条 RISC-V 路径都在 `0x08000114` 命中硬件断点，删除后单步到 `0x08000118`，再用普通 `break` 停在 `0x08000120`，检查指令仍为 NOP。F103、F203 都在 LinkDAP 和 multi 两种身份上用 `--inspect` 检查。F203 另通过私有 `02/83` 写入 Thumb 序列，再通过 `01/81` 用 ARM GDB 命中 `0x0800000e` 硬件断点，删除后在 Flash 和 RAM 单步，普通 `break` 在 `0x08000014` 命中 FPB。这两项普通断点检查都在 Linux GDB 17.2、Windows Zephyr SDK 和 MounRiver Linux 配套 GDB 跑过。断开恢复运行，64 KiB Flash 快照未变。模型只实现上述调试用到的有限指令、RV 执行触发器和 ARM FPBv1 比较器。虚拟 USB 使用 Zephyr UHC 和 UDC，外部 OpenOCD 经测试转接进入端点，未覆盖物理主机驱动绑定。USB 取消配置时可能报告 CDC 请求已取消，要求后续重新配置成功。

长测试把 `linke-full.bin` 的 78,840 字节作为数据，经虚拟 HS 端点与逐位 RVSWD 写入模拟下游 305FB 的 Flash。补齐到 78,848 字节，共 308 页、20 次应答。读回检查原始数据、`0xff` 填充与未写区域。此测试不执行载荷。进度记录在对应构建目录的 `multi-probe-test.log`。仅跑协议测试可以用 `--wires-only` 跳过外部 OpenOCD。

## 功能范围

完整镜像的管理 CDC 和 HID 共用状态。通用和 ARM 身份通过 WinUSB 的 bulk 端点调试，原厂 RV 身份使用 WCH 驱动。支持 SWD、原始 JTAG、ADIv5 JTAG-DP、双线 RVSWD 到 RISC-V DTM 的转换和限定的 WCH 编程流程。精简固件和两线硬件按各自能力启用功能。单线 V003 限实验版。主机端可离线检查原厂 IAP 包，原厂到原厂升级沿用原协议。新版 LinkE 另用自有 HID 通路恢复完整原厂固件。没有选项字节写入、外部 SPI Flash/QE、RF 配置、SWO、SWIM、RTCK 或任意电平自适应。实际兼容性取决于引脚、电平、驱动、目标调试模块和 Flash 算法。
