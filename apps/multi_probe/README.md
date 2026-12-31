# Multi-Probe · 一个可移植的 Zephyr 调试探针

首次构建请先阅读[仓库首页](../../README.md)。下文中 `apps/multi_probe/` 开头的路径以项目根目录为准。`tools/` 开头的命令可以在 `apps/multi_probe` 中运行。另行制作的 Windows 包及其依赖不在此源码仓库中。

同一份应用可为 CH32V303、WCH-LinkE 的 CH32V305、CH32V307、RP2040 和 nRF52 构建。**每块板独立编译**。设备树描述目标接口、UART 和电平转换，Kconfig 选择电脑通过 USB、TCP 或一条专用 UART 连接。新增板子通常只需要一个 overlay 和少量配置。

| 你手上的硬件 | 选择 | 接下来做什么 |
| --- | --- | --- |
| 原厂 WCH-LinkE 已连着 V303 | `--stock-linke` | 原厂 RV 模式配上游 OpenOCD 和 GDB 直接调试。另可用 `303-ram` 临时验证应用 |
| V303 当原厂兼容探针 | `303-native` | 上电为 WCH-LinkRV，可切 LinkDAP 或通用模式。见 [原厂工具指南](docs/native.md) |
| V303 当通用 USB 探针 | `303-full` | 连接 V303 自身 PA11/12 对应的 USB 口，目标调试线接 PA0/1 |
| 想把 LinkE 本体改成探针 | `linke-native` 或 `linke-full` | 首次安装需要另一支下载器，先看 [板号、供电、外接下载和备份](docs/linke.md) |
| 从新版 LinkE 刷回原厂 | [USB 自恢复](docs/rollback.md) | 运行 `python tools/linke_restore.py --list`，由探针用 RAM 程序写回完整固件和 IAP。无需保留原厂引导。仅做过模拟验证 |
| 用 Vivado 直连 Xilinx FPGA | `linke-full`、`303-full`、`307-full`、`pico-full` 或 `nrf52840-full` | 选择 [`usb vivado`](docs/vivado.md)，FT2232H 的 A 通道跑 JTAG，B 通道接串口。实机验收待完成 |
| 没有 USB 设备控制器的板 | `nrf52832` 示例 | 通过板载 USB 转串口和 `tools/dap_serial.py` 使用 CMSIS-DAP TCP |
| 需要双目标、网口和多串口 | `307-net` 或 `307-quad` | 核对芯片实际 RAM 分配和引脚，接入隔离的实验网络 |
| 同一份实验固件连接单线 V003 和双线 V20x/V30x | `303-swio` 或 `linke-swio` | 复位默认单线，按[选线说明](docs/swio.md)通过管理 CDC 或 HID 设置 `wire` |

## 用 Vivado 连接 FPGA

在带目标 UART 和四线 JTAG 的 `-full` 镜像上，通过管理 HID 或 CDC 切换到 FT2232H 的 Xilinx 档案。默认身份仍是 `multi`。电脑通过 `hw_server` 连接 USB 电缆，无需单独烧录第二套固件。已通过虚拟 USB、OpenOCD 和 FPGA TAP 模型联调。实际 Vivado 识别、下载和 ILA 仍需接板验证。详见[接线、电平、驱动、Tcl 批处理和返回通用模式](docs/vivado.md)。

[器件表](tools/xilinx_parts.csv)收录 72 个 FPGA 型号。`VU13P`、`AX200T` 和 `410T` 分别对应 `xcvu13p`、`xc7a200t`、`xc7k410t`。下面的前两条命令仅离线读表和核对文件头。最后一条用实际电缆短号替换 `4861D5`，按文件头在链上找唯一匹配的器件，只扫描，不下载。同型号多颗时用 `scan` 给出的完整器件名。

~~~powershell
python apps/multi_probe/tools/probe_ctl.py fpga-parts VU13P
python apps/multi_probe/tools/probe_ctl.py fpga-check design.bit --model VU13P
python apps/multi_probe/tools/probe_ctl.py usb vivado
python apps/multi_probe/tools/probe_ctl.py vivado-check
vivado -mode batch -source apps/multi_probe/tools/vivado.tcl -tclargs list
vivado -mode batch -source apps/multi_probe/tools/vivado.tcl -tclargs target-check 4861D5 auto design.bit
~~~

## 使用原厂工具

`303-native`、`307-native`、`linke-native` 是同一份应用的三个板级预设，默认使用原厂工具识别的 RISC-V 接口。选择目标时要区分探针主控和外接芯片。原厂 LinkE 连接 V303 时，能直接写到的是 V303。LinkE 本体需要另一支下载器，镜像不能交给厂商在线升级器。

先看[原厂兼容性问题总表](docs/source-audit.md)。在本项目根目录执行以下命令，可按问题编号、命令组或文件名，一次查看主机、探针、外设库和本地实现。只需 Python 3.10 以上版本及 Git，已有缓存时去掉 `--fetch`。

~~~powershell
python -B apps/multi_probe/tests/compare_sources.py --fetch --cache build-probe-tools/source-pinned --all-sources build-probe-tools/WCH-LinkE-source-audit.html
~~~

[源码对照和复现命令](docs/protocol.md)说明了固定版本、源码范围、批量编译检查和已知限制。只读检查原厂 LinkE 固件可用 `python apps/multi_probe/tools/linke_iap.py --firmware-dir <本机厂商固件目录>`。自制镜像与原厂升级包的区别见[安装和恢复](docs/linke.md)。

原厂工具包内的 `WCH-LinkUtility` 用来操作下游目标。PC 端使用 WCH-LinkRV 时由厂商驱动接管调试接口，ARM-WINUSB 使用 WinUSB。只能在有权使用相应 USB 标识的设备上启用这些兼容身份。

在运行 `-native` 或带目标 UART 的 `-full` 固件后，用 `usb` 命令切换 USB 身份。每次只运行需要的一行，切换前结束调试会话。

~~~powershell
python apps/multi_probe/tools/probe_ctl.py usb
python apps/multi_probe/tools/probe_ctl.py usb wch-native
python apps/multi_probe/tools/probe_ctl.py --port auto usb linkdap
python apps/multi_probe/tools/probe_ctl.py usb multi
~~~

**早期构建的原厂工具验证范围。** WCH-LinkUtility 3.0、3.1、3.4 和 MounRiver Studio 的两版 OpenOCD 已经接入隔离的 Zephyr 虚拟 USB 总线和目标模型。Windows Sandbox 内的原版 Studio 3.2 Download 命令完成了 13 种目标的编程、校验、复位。Linux Studio 3.0 在 16 种型号上完成下载，并在同一组型号上跑通 17 次源码断点与单步。V003F4P6 另测了压缩指令断点恢复。原版 OpenOCD 在 V303、V305FB、V307 模型下载了整份 ELF，节间空隙可能填 `00`。与 BIN 交叉校验时用 `.flat.hex`。V305FB 在 Utility 中要取消 Erase All。详见[实际测试记录](docs/validation.md)和[原厂工具指南](docs/native.md)。

原厂 LinkE 连接 V303 时已验证调试和 SRAM 试运行。改刷后探针自身的 USB 枚举、Windows 驱动绑定、下游时序和升级恢复尚待实物验收。此次集中修复使用 [compare_sources.py](tests/compare_sources.py) 的 `--all-sources` 核对 14 个仓库的 43 份输入。单独用 `--image` 会选取其中 12 个仓库的 38 份文件做 8 组检查，两个选项合用则包含第 9 组探针分派检查，见[完整命令](docs/protocol.md)。

已有 MounRiver Studio 时可以直接指定其目录。以下命令只检查脚本。`--elf` 读取本地可执行文件，按加载地址选择 WCH RISC-V 的零地址映射或 Zephyr 的 `0x08000000`，不会触发下载。去掉 `--check` 可启动 GDB 服务。ARM 使用 `--target ch32f`，调试口需切到 LinkDAP。详见 [OpenOCD 和 GDB](docs/openocd.md)。

~~~powershell
python apps/multi_probe/tools/probe_openocd.py --mrs "D:/MounRiver Studio" --target ch32 --elf path/to/project.elf --check
~~~

**WCH 的 RISC-V 调试器可能为断点擦写 Flash。** 即使使用 `symbols-only`，CH32V003 和 CH32V203C8T6 的硬件断点请求也可能变成软件断点。要保持 Flash 不变，清除保存的断点，避免运行到行和跨函数单步，使用本项目上游 OpenOCD 的硬件断点配置。详见[调试说明](docs/openocd.md)。

要在 MounRiver Studio 3 里直接调试，用 [工作区生成器](tools/mrs_workspace.py) 指定本机安装目录和下游程序的 ELF。`--mcu` 指定下游芯片。关闭 Studio 的 Build Before Debug，打开新目录中的 `symbols-only/.mrs/MultiProbe.mrs-workspace`，运行任务 `Multi-Probe | Start MRS OpenOCD`，就绪后用原厂 Start Debug 加载符号。连接可能停核。只有明确传入 `--add-download` 才会另建 `ERASE-FLASH` 工程，提供 Start Debug 下载和原厂 Download 按钮。两者都可能擦除整个代码区。RISC-V 的 `load.elf` 供 GDB 写入，最后一页补 `FF`。`image.elf` 保留原始符号，`image.bin` 供 Download 使用。操作前请阅读 [IDE 指南](docs/openocd.md)。

~~~powershell
python apps/multi_probe/tools/mrs_workspace.py --mrs "D:/MounRiver Studio" --list-mcus
python apps/multi_probe/tools/mrs_workspace.py --mrs "D:/MounRiver Studio" --target ch32 --mcu CH32V303VCT6 --elf "D:/work/app.elf" --output "D:/work/app-debug"
~~~

`--list-mcus` 列出本机原厂 SDK 模板。`CH32V203CCT6` 请选择完整型号。Studio 给它分配 `CH32V205` 双线算法，使用固定 256 KiB Flash。它与 `CH32V203C8T6` 的算法不同，两者都做过原厂工具联调。想检查已安装的工具链能否正确打开和转换本包固件，用 `python apps/multi_probe/tests/check_mrs.py --mrs "D:/MounRiver Studio" --kit build-probe-tools/multi-probe` 做离线检查。`--kit` 可换成解压后的完整包或调试包根目录。

Windows 下运行 `python apps/multi_probe/tools/probe_ctl.py drivers` 只查看复合设备、驱动和接口角色。自制固件已进入 `wch-native` 或 `linkdap` 后，先关闭调试程序，运行 `python apps/multi_probe/tools/probe_ctl.py link-check`。它检查管理 HID、管理 CDC 和原厂接口，ARM 另查 CMSIS-DAP，不连接下游芯片。断开下游电源输出线后可选 `usb-test --check-tools`，循环测试两个原厂身份再恢复。原厂 LinkE 没有本应用的管理口。

## 从 OpenOCD 开始

在本项目根目录使用以下命令。完整 Windows 工具包已附带从源码编译的 OpenOCD，在解压目录直接把 `apps/multi_probe/tools/` 换成 `tools/`。使用原厂 LinkE RV、现有 Windows 驱动和外接 V303 时，`--inspect` 短暂停核、对比芯片 ID、读 PC 并恢复。去掉 `--inspect` 启动本机 GDB 服务，默认端口 3333。检查和启动服务分开执行。

```powershell
python apps/multi_probe/tools/probe_openocd.py --list-probes
python apps/multi_probe/tools/probe_openocd.py --stock-linke --target ch32 --inspect
python apps/multi_probe/tools/probe_openocd.py --stock-linke --target ch32
```

上游 OpenOCD 的 RV 桥支持双线 V203、V205（含 V203CCT6）、V208、V303、V305、V307 和 V317。原厂 LinkE 或 [SWIO 实验版](docs/swio.md) 还可连接 V003 单线。Linux 可[编译 libusb 辅助程序](docs/openocd.md)后用同一入口。Windows 完整包包含 x86 辅助程序。

原厂 LinkE 若已经切到 LinkDAP WinUSB，可用 `--wch-link --target ch32f --inspect` 检查 CH32F103/F203，也可用 `--wch-link --target st/stm32f4x` 等方式调试 SWD/JTAG 设备。`--wch-link` 和 `--stock-linke` 等价。启动器只选择匹配的 USB 接口，不切换原厂模式。

默认上游后端支持通用调试。需要给 GDB 提供 CH32 Flash bank 时，可单独选择 WCH 分支。先用 `python apps/multi_probe/tools/probe_openocd.py --backend wch --wch-link --target ch32 --check` 做离线配置检查。把 `--check` 换成 `--inspect` 会连接外接芯片，短暂停核后恢复。完整参数、ARM 接线和 MounRiver 使用方式见 [OpenOCD 指南](docs/openocd.md)。

**想在同一块板上切换协议并默认使用 OpenOCD，选择 `-full`。** 六个 `-full` 预设均提供 CMSIS-DAP v2、WCH 调试、独立管理 CDC 和 HID。带目标 UART 的五块板另有一路透传 CDC。上电处于 `openocd`，允许 OpenOCD 选择 SWD、JTAG 或 WCH 双线桥。也可以通过 HID 或管理 CDC 锁定协议。`mode` 切换保持 USB 连接，`usb` 切换身份时会重新枚举。调试忙时会拒绝切换。原厂 LinkE 的 VCP 仅透传目标串口。

```powershell
python apps/multi_probe/tools/probe_ctl.py status
python apps/multi_probe/tools/probe_ctl.py selftest
python apps/multi_probe/tools/probe_ctl.py mode jtag
python apps/multi_probe/tools/probe_ctl.py --port auto mode openocd
python apps/multi_probe/tools/probe_openocd.py --list stm32
python apps/multi_probe/tools/probe_openocd.py --target st/stm32f4x --check
```

在普通上游目标上将 `--check` 换为 `--inspect` 可实际连接并逐核查询运行状态，随后退出。目标脚本的 `init` 可能改动调试寄存器或复位目标。`--check` 只解析配置。四线目标请加 `--transport jtag`，两根调试线无法传输物理 JTAG。

管理串口按 115200 8N1 连接，使用 `help`、`status`、`mode openocd`、`mode swd`、`mode jtag`、`mode rvswd` 或 `mode wch`。HID 使用同一套状态。首次接入时关闭调试器和串口终端，用 `selftest` 在两个接口之间交叉检查所有可用模式并恢复原模式。详见 [OpenOCD、GDB、接线及切换](docs/openocd.md)。

## 在现有 V303 上临时试运行

下列 PowerShell 命令在 **本项目根目录**执行。先按[构建步骤](../../README.md)激活 Python 环境并准备 west 工作区。解压固件工具包的用户可以跳过编译，直接在包根目录用 `python tools/wch_board.py` 和 `firmware/303-ram.bin`。

```powershell
$py = 'python'
$mp = 'apps/multi_probe'
& $py "$mp/tools/build.py" 303-ram --output build-multi-probe/firmware
& $py "$mp/tools/wch_info.py"
& $py "$mp/tools/wch_board.py" identify
& $py "$mp/tools/wch_board.py" ram-test build-multi-probe/firmware/303-ram.bin --port (Read-Host 'Target VCP, e.g. COM5') --listen 4441 --once
```

看到 `Listening on 127.0.0.1:4441` 后，在第二个终端从同一目录执行下面的查询。

```powershell
python apps/multi_probe/tools/dap_info.py
```

- 主机需要 Windows WCH RV 驱动、32 位 WCHLinkDll.dll、配套 WCH OpenOCD 和 Python 的 `pyserial`。输入 `drivers` 列出、与所选下载器相匹配的 MI_01 目标串口号。脚本会核对接口号和 USB 序号。关闭占用该端口的终端，保留一支 RV 模式下载器。
- 下载器的 SWDIO/SWCLK 连 **V303 的 PA13/PA14**，VCP 的 RX 接 PA9、TX 接 PA10，GND 共地。下载器和目标供电按板卡说明选择。V303 的 PA0/1 是它作为探针时连接下一级目标的信号。
- `identify` 和 `check` 会短暂停核。`ram-test` 会复位并覆盖工作 RAM，当前运行状态会丢失。脚本校验 SRAM、读回 DAP 产品及芯片序号、检查坏 CRC 和 256 个满长请求。只需自动测试时省略 `--listen 4441 --once`。去掉 `--once` 可保留本机桥接，按 Ctrl+C 后脚本尝试恢复 Flash 启动并重新检查 PC。强杀进程或拔线后请复位目标。
- `303-ram` 仅在 `0x20000000` 运行，USART1 115200 8N1 专用于 DAP。**不要把它写到 Flash**。这个测试不依赖 V303 自己的 USB 线，不能验证 USB 枚举或下游烧录。

## 编译

这里使用 Zephyr 4.4.99（[固定基线](../../west.yml)）、SDK 1.0.1、west、CMake 和 Ninja。标准工作区按 manifest 准备各板的 HAL。WCH 板依赖 [Zephyr 补丁](../../patches/zephyr-wch.patch)中的 QingKe、USBFS/USBHS UDC、DMA 和串口支持。普通 ARM 板只依赖 Zephyr 和相应 HAL。命名构建工具还需要 `pyelftools`、`intelhex`，可用 `python -m pip install pyelftools intelhex pyserial` 补齐。工具不烧录，也不会替换驱动。

```powershell
$py = 'python'
$mp = 'apps/multi_probe'
& $py "$mp/tools/build.py" --list
& $py "$mp/tools/build.py" 303-native 307-native linke-native --output build-multi-probe/firmware
& $py "$mp/tools/build.py" 303-full linke-full 307-full pico-full nrf52840-full nrf-dongle-full --output build-multi-probe/firmware
& $py "$mp/tools/build.py" --all --output build-multi-probe/firmware
& $py "$mp/tools/build.py" --all --check-only
```

每个配置有独立的 `build-multi-probe/<配置名>/zephyr`。工具校验实际板名、功能、装载地址、ELF 节内容、BIN、HEX 和 Pico 的 UF2，并在指定的输出目录产生带名称的镜像与 SHA-256 JSON。普通移植或自选配置可直接用 west，避免同一构建目录复用上一个板的配置。

```sh
west build -b ch32v303vct6_evt/ch32v303 -d build-probe-v303 apps/multi_probe
west build -b wch_linke/ch32v305 -d build-probe-linke apps/multi_probe
west build -b wch_linke/ch32v305 -d build-probe-linke-full apps/multi_probe -- -DEXTRA_CONF_FILE=profiles/full.conf -DEXTRA_DTC_OVERLAY_FILE=profiles/full.overlay
west build -b wch_linke/ch32v305 -d build-probe-linke-wch apps/multi_probe -- -DEXTRA_CONF_FILE=profiles/wch.conf
west build -b rpi_pico/rp2040 -d build-probe-pico apps/multi_probe
west build -b nrf52840dongle/nrf52840 -d build-probe-dongle apps/multi_probe
west build -b ch32v307v_evt_r1/ch32v307/ram_128k -d build-probe-quad apps/multi_probe -- '-DEXTRA_CONF_FILE=profiles/network.conf;profiles/four_uart.conf' '-DEXTRA_DTC_OVERLAY_FILE=profiles/second_target_307.overlay;profiles/four_uart_307.overlay'
```

| 配置 | 板名 | 电脑侧功能 |
| --- | --- | --- |
| `303` | `ch32v303vct6_evt/ch32v303` | USB FS CMSIS-DAP v2，CDC ↔ USART2 DMA |
| `303-full` | 同上 | FS 可切换调试协议，USART2 DMA、管理 CDC、HID |
| `303-native` | 同上 | 上电 WCH-LinkRV，运行时可切 LinkDAP 或 multi，双 CDC 和 HID |
| `303-wch` | 同上 | USB FS WCH RVSWD，CDC ↔ USART2 DMA |
| `303-debug` | 同上 | 仅 USB FS CMSIS-DAP v2，省端点和 RAM |
| `303-ram` | 同上 | SRAM 临时运行，USART1 主机口 |
| `linke` | `wch_linke/ch32v305` | USB HS CMSIS-DAP v2，CDC ↔ USART3 |
| `linke-full` | 同上 | HS 可切换调试协议，含 Vivado FT2232H，USART3、管理 CDC、HID |
| `linke-native` | 同上 | 上电 WCH-LinkRV，支持 LinkDAP 和 multi，双 CDC、HID、显式供电控制 |
| `linke-wch` | 同上 | USB FS WCH RVSWD，CDC ↔ USART3 |
| `307` | `ch32v307v_evt_r1/ch32v307` | USB HS CMSIS-DAP v2，1 路 CDC，默认 32 KiB RAM |
| `307-full` | 同上 | HS 可切换调试协议，USART2、管理 CDC、HID，32 KiB RAM |
| `307-native` | 同上 | 上电 WCH-LinkRV，支持 LinkDAP 和 multi，双 CDC、HID、32 KiB RAM |
| `307-net` | 同上加 `/ram_96k` | 双目标、USB HS + TCP、1 路 CDC/TCP 串口 |
| `307-tcp` | 同上加 `/ram_96k` | 双目标、仅 TCP、1 路 TCP 串口 |
| `307-quad` | 同上加 `/ram_128k` | 双目标、USB HS + TCP、4 路 CDC/TCP 串口 |
| `pico` | `rpi_pico/rp2040` | USB FS DAP + CDC，另有 UF2 |
| `pico-full` | 同上 | FS 可切换调试协议，目标 UART、管理 CDC、HID，另有 UF2 |
| `nrf52840` | `nrf52840dk/nrf52840` | USB FS DAP + CDC，接 nRF 自身的 USB |
| `nrf52840-full` | 同上 | FS 可切换调试协议，目标 UART、管理 CDC、HID |
| `nrf-dongle` | `nrf52840dongle/nrf52840` | PCA10059，两线 SWD，USB FS DAP，无 JTAG 和 CDC。保留板载 MBR，地址 `0x1000` |
| `nrf-dongle-full` | 同上 | FS 两线 SWD、RVSWD、WCH、管理 CDC 和 HID，无目标串口和物理 JTAG。地址 `0x1000` |
| `nrf52832` | `nrf52dk/nrf52832` | 板载调试器的 VCP 接 UART0，专用 DAP 主机口 |

**V307 的 RAM 配置必须与硬件一致**。选择板名只会改变链接布局，不会更改选项字节。V303 采用 32 KiB 保守布局。实际占用和验收范围见 [验证记录](docs/validation.md)。

标准预设共 23 个。`--all` 不带实验项。需要单线和双线切换时，显式运行 `python apps/multi_probe/tools/build.py 303-swio linke-swio --output build-swio-images`。`linke-slot` 仅用于离线检查偏移启动和向量，不能交给厂商升级工具。

## 接下一级目标

调试线直接连接只适用于双方电平兼容的 3.3 V 系统。先共地，目标独立供电时断开探针的电源输出线。UART 按探针方向列出，接目标时 TX/RX 交叉。nRESET 只拉低，释放时为输入，目标侧需要上拉。不同电压使用合适的双向电平转换、硬件 OE 门控和保护电路，不要接 5 V 逻辑。

| 板 | SWCLK/TCK | SWDIO/TMS | nRESET | TDI | TDO | 目标串口 TX / RX |
| --- | --- | --- | --- | --- | --- | --- |
| V303 EVT | PA1 | PA0 | PA4 | PA7 | PA6 | PA2 / PA3 |
| LinkE R0-1v3 | PA14 | PA13 | PC8 | PB15 | PB14 | PB10 / PB11 |
| V307 EVT-R1 A | PA5 | PA0 | PA4 | PA7 | PA6 | PA2 / PA3 |
| V307 EVT-R1 B | PD8 | PD9 | PD10 | PD11 | PD12 | 见下文 |
| RP2040 Pico | GP10 | GP11 | GP12 | GP13 | GP14 | GP8 / GP9 |
| nRF52840 DK | P1.03 | P1.04 | P1.05 | P1.06 | P1.07 | P1.02 / P1.01 |
| nRF52840 Dongle | P0.02 | P0.29 | 无 | 无 | 无 | 无 |
| nRF52 DK 52832 | P0.28 | P0.29 | P0.30 | P0.31 | P0.03 | 无，UART0 接电脑 |

V303 USBFS 使用 PA11/12。LinkE 和 V307 的 USBHS 使用 PB6/7。V307 A 避开 S2 的 PA1。四串口示例的 A0、A1、B0、B1 分别使用 USART2 PA2/PA3、USART3 PB10/PB11、USART4 PB0/PB1、USART5 PC12/PD2，USART1 留作控制台。按 USB 接口和端口识别串口，Windows 分配的 COM 号顺序可能不同。

## 主机协议和工具

- 默认 USB 接口 0 提供 CMSIS-DAP v2 bulk，FS 包长 64、HS 包长 512。BOS/MS OS 2.0 描述符为该接口声明 WinUSB，CDC 由操作系统串口驱动管理。`python apps/multi_probe/tools/dap_info.py --usb` 只查信息，依赖 PyUSB 和可用的 libusb 后端。
- `profiles/full.conf` 配合 `profiles/full.overlay` 默认提供 USB 身份 `2fe3:0206`（含目标 UART）或 `2fe3:0207`（仅管理串口）。前者支持 `usb wch-native` 和 `usb linkdap`，需满足端点映射条件。再加上 `profiles/native.conf` 可让设备上电进入 RV 兼容模式。精简 DAP 为 `2fe3:0204`。`profiles/wch.conf` 为独立 WCH 双线 RVSWD，EP1 命令、EP2 数据，强制 FS，使用 `1a86:8010`。这些标识用于实验。分发设备需使用获授权的 ID，按需设置 `CONFIG_PROBE_VID`、`CONFIG_PROBE_PID`。相同 ID 可能与原厂驱动绑定冲突，勿让原厂更新器自动更新自制固件。
- 专用 UART 走 128 字节 DAP 帧，带序号、转义和 CRC-16，超时不会自动重发写命令。运行 `python apps/multi_probe/tools/dap_serial.py COM5 --target 0 --port 4441`，再连接本机 TCP。它与透传下游 UART 的 CDC 分工不同。
- 板上网络默认关闭。`profiles/network.conf` 启用 IPv4 DHCP 和 TCP，默认监听所有 IPv4 地址，native_sim 只绑定回环地址。**仅用于隔离可信网络**，服务没有认证或加密，可执行调试和写内存操作。

| TCP 服务 | 目标 A | 目标 B | 说明 |
| --- | --- | --- | --- |
| Xilinx XVC | 2542 | 2543 | 需要 TDI/TDO |
| OpenOCD remote_bitbang | 9824 | 9825 | JTAG 或 SWD |
| CMSIS-DAP TCP | 4441 | 4442 | 需要带 TCP 后端的 OpenOCD |
| 透传 UART | 7000、7001 | 7002、7003 | 单路配置只开 7000，端口由设备树决定 |

同一目标口只能由一个调试会话占用，两个目标口可同时工作。USB 由 `CONFIG_PROBE_USB_TARGET` 指定目标，默认 A。串口按硬件端口独立互斥，CDC 的 DTR 有效时拒绝新 TCP 连接，TCP 占用时会丢弃来自该 CDC 的输入。串口默认 115200 8N1，变更前先让线路空闲。调试 TCP 及专用主机 UART 默认空闲 60 秒释放。GPIO 软件时钟受驱动和调度开销影响，频率参数是上限。

WCH 版 OpenOCD 分为原厂驱动版 `wch-x86`、独立 WCH 版 `wch-winusb` 和完整固件版 `wch-multi`。上游版支持 Multi-Probe 的 CMSIS-DAP 和 remote_bitbang。在工具包里，把下方 `$ocd` 设成 `'dap-openocd'`。示例假设外接目标为 STM32F4，实际使用要换成对应目标配置。

```powershell
$ocd = 'build-probe-tools/dap-rebuilt'
& "$ocd/openocd.exe" -s $ocd -f interface/cmsis-dap.cfg -c 'cmsis-dap backend usb_bulk' -c 'adapter usb vid_pid 0x2fe3 0x0206' -c 'cmsis-dap usb interface 0' -c 'transport select swd' -f target/st/stm32f4x.cfg
& "$ocd/openocd.exe" -s $ocd -c 'adapter driver cmsis-dap' -c 'cmsis-dap backend tcp' -c 'cmsis-dap tcp host 127.0.0.1' -c 'cmsis-dap tcp port 4441' -c 'transport select swd' -f target/st/stm32f4x.cfg
```

## 移植到新板

最小可编译示例是 [PCA10059 的两线 overlay](boards/nrf52840dongle_nrf52840.overlay) 和 [板级配置](boards/nrf52840dongle_nrf52840.conf)。这块板默认用 USB CDC 做控制台。应用禁用了原来的 CDC 节点和 UART0，避免占用引脚或同时启动两套 USB。`nrf-dongle-full` 由应用提供管理 CDC 和 HID。P0.02 和 P0.29 是板边的 GPIO 焊盘，连接时还需共地。固件占用 `0x1000` 起的应用区，保留 Nordic MBR，使用板卡对应的升级流程。DK 与 Dongle 的镜像不能混用。

非 WCH 平台可以把整个 `apps/multi_probe` 文件夹放在 west 工作区内、Zephyr 仓库外。例如并排放置 `zephyr/`、`modules/` 和 `my-probe/` 后，在工作区顶层执行 `west build -b nrf52840dongle/nrf52840 -d build my-probe`。板上需要可用的 GPIO 和至少一种能连接电脑的接口。没有 USB 时按第 5 步选择 TCP 或专用 UART。

1. 从 `boards/` 选择近似的 host 配置。新建匹配 Zephyr 板名和 qualifier 的文件，例如 `boards/nrf52840dk_nrf52840.overlay`，或用 `-DDTC_OVERLAY_FILE=/绝对路径/my.overlay`。从构建日志确认 overlay 被加载，再看 `zephyr/zephyr.dts` 和 `zephyr/.config`。
2. 从最小的 SWD 端口开始。下面假定所选 GPIO 可用，板上已启用名为 `zephyr_udc0` 的 USB 设备控制器。GPIO 不可与板载下载器、晶振、用户按键、控制台或外设 pinctrl 抢占。

```dts
#include <zephyr/dt-bindings/gpio/gpio.h>
/ {
    probe: debug-probe {
        compatible = "zephyr,multi-probe";
        target_a: target-a {
            clk-gpios = <&gpio0 10 GPIO_ACTIVE_HIGH>;
            dio-gpios = <&gpio0 11 GPIO_ACTIVE_HIGH>;
            reset-gpios = <&gpio0 12 GPIO_ACTIVE_LOW>;
        };
    };
};
```

3. 只需要 DAP 时叠加 `profiles/debug_only.conf`。加 JTAG 时成对提供 `tdi-gpios`、`tdo-gpios`。可选 `trst-gpios`、`oe-gpios`、`dir-gpios`、`vref-good-gpios` 和根节点的 `led-gpios`。VREF-good 需要 OE 和外部比较器，软件约 5 ms 轮询，瞬间断电保护依靠硬件门控。每个启用的子节点对应一个独立目标口，序号从 0 开始。
4. 加 CDC 时独立配置实际 UART 和 pinctrl，仿照 `boards/rpi_pico.overlay` 给 UART 加上 `probe_uart` 标签，再包含 `boards/one_cdc.dtsi`。另一个方法是按 [UART 绑定](dts/bindings/zephyr,probe-uart.yaml) 直接写 `uart`、`cdc` 和 `tcp-port`。UART 需要中断支持和运行期配置。V303 更换 USART2 或加入多串口时关闭 `CONFIG_PROBE_WCH_DMA`。添加管理 CDC 和 HID 时同时叠加 `profiles/full.conf`、`profiles/full.overlay`，禁用板载多余的 CDC 节点。保留目标 UART 需要除 EP0 外的 7 个 IN、4 个 OUT 端点。无需目标 UART 时省略 `zephyr,probe-uart` 和 `probe_cdc` 节点，保留 5 个 IN、3 个 OUT 即可。两种布局均需 EP1 和 EP2 双向 bulk。确认 FIFO、UDC 缓冲池及 RAM 够用。只有 CLK、DIO 时仍可用 OpenOCD 走 RVSWD 双线桥，管理端将禁用物理 JTAG。
5. 没有 UDC 时使用 `profiles/network.conf` 加 `profiles/tcp_only.conf`，或仿照 `boards/nrf52dk_nrf52832.*` 加 `host-uart`，配置 `CONFIG_PROBE_USB=n`、`CONFIG_PROBE_HOST_UART=y` 并关闭该串口上的控制台、日志和 shell。主机 UART 需要中断接收，独占一个 UART，不能和 USB/TCP 同时启用。
6. 先用 `dap_info.py` 核对序号和包长。硬件 ID 优先使用 Zephyr hwinfo，CH32V30x 通过 ESIG 补充，没有唯一 ID 时为每块板单独设置 `CONFIG_PROBE_SERIAL_NUMBER`。再确认 GPIO 空闲高阻、复位、电平和时钟，最后连接已知目标做实测。
7. `DAP_SWJ_Pins` 会读回时钟和数据线电平。控制器若在输出模式下关闭输入缓冲，但支持同时设置 `GPIO_INPUT | GPIO_OUTPUT`，请打开 `CONFIG_PROBE_GPIO_READBACK`。nRF 和 Pico 默认开启。WCH 可直接读取 INDR，无需该设置。不要给不支持双向同时使能的 GPIO 驱动强制打开它。

[目标绑定](dts/bindings/zephyr,multi-probe.yaml) 和 [Kconfig](Kconfig) 是配置入口。`src/port.c` 管理端口归属和时序，`src/dap.c`、`src/swd.c` 与 `src/jtag_dp.c` 处理 CMSIS-DAP，`src/management.c` 处理控制台和 HID，`src/rv_dtm.c` 为上游 OpenOCD 提供 RISC-V DTM，`src/wch/` 包含基于 [hybridlink](src/wch/README.md) 的 MIT 许可 RV 引擎和本应用的 LinkDAP 与 SDI 支持。其余板级差异放在 `src/ports/`。详细测试、限制和 OpenOCD 源码构建见 [验证记录](docs/validation.md) 和 [LinkE 指南](docs/linke.md)。
