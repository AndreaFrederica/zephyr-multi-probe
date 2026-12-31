# Zephyr Multi-Probe

把 Zephyr 开发板变成 **MCU 调试探针或 FPGA 的 JTAG 电缆**。带四线 JTAG 的 `-full` 固件可以在 OpenOCD、WCH 原厂工具和 Vivado 的 USB 接口之间切换，无需反复烧录。Vivado 方案已通过软件仿真，仍待上板验证。

[选固件](#选择固件) · [构建](#构建) · [接线](#安装与接线) · [切换](#切换协议) · [调试](#调试目标) · [FPGA](#连接赛灵思器件) · [移植](#移植与验证)

![两种首次安装路径。保留原厂 LinkE 时，把 303-full 写入外接 V303。修改 LinkE 本体时，用另一支独立 RV 下载器写入 linke-full](docs/images/installation.svg)

**原厂 WCH-LinkE 已经接着 V303？** 只想调试 V303，可以[保留现有固件直接用 OpenOCD](#调试目标)。想让 V303 成为一支新探针，选 `303-full`，烧好后电脑改接 **V303 自己的 USB 口**。图中箭头表示首次写入方向，板卡为示意图。

> [!WARNING]
> `linke-full` 和 `linke-native` 会覆盖 LinkE 自身的原厂引导区。首次安装需要另一支下载器，先按[板号核对和备份流程](apps/multi_probe/docs/linke.md)确认硬件与救援手段。不要把自制镜像交给原厂在线升级工具。

## 选择固件

按**运行探针固件的板子**选[构建预设](apps/multi_probe/README.md#编译)。下游目标芯片由 OpenOCD、原厂工具或 Vivado 选择。

| 探针板 | 推荐预设与用途 |
| --- | --- |
| CH32V303VCT6 EVT | `303-full` · USB FS，四线 JTAG 和目标串口 |
| WCH-LinkE R0-1v3 | `linke-full` · 主控 CH32V305FBP6，通用模式可用 USB HS |
| CH32V307V EVT-R1 | `307-full` · USB HS。双目标和网口可选 `307-net` 或 `307-quad`，先核对 RAM 布局 |
| Raspberry Pi Pico | `pico-full` · 四线 JTAG 和目标串口，额外导出 UF2 |
| nRF52840 DK | `nrf52840-full` · 四线 JTAG 和目标串口，使用 nRF 自身的 USB 口 |
| nRF52840 Dongle | `nrf-dongle-full` · 两线调试，管理 CDC 和 HID，无目标串口和四线 JTAG |
| nRF52 DK | `nrf52832` · 使用板载串口和 [DAP 串口桥](apps/multi_probe/tools/dap_serial.py)，无需原生 USB |

- **默认用原厂工具**　`303-native`、`307-native`、`linke-native` 上电进入 WCH-LinkRV，可切回通用模式或 LinkDAP。需要 Vivado 时选上表的四线 `-full`。
- **调试 CH32V003**　使用原厂 LinkE，或显式构建实验版 [`303-swio` / `linke-swio`](apps/multi_probe/docs/swio.md)。单线 SWIO 接目标 PD1。
- **网络调试**　[CMSIS-DAP TCP、XVC 和 remote_bitbang](apps/multi_probe/README.md#主机协议和工具) 只在网络预设中启用。这些服务没有认证或加密，请只接入隔离的可信网络。
- **只试运行 V303**　[`303-ram`](apps/multi_probe/README.md#在现有-v303-上临时试运行) 从 SRAM 启动，复位后丢失。请勿写到 Flash。

## 构建

先准备 Git、已激活的 Python 3.12+ 虚拟环境、CMake、Ninja、设备树编译器及 Zephyr SDK 1.0.1。WCH 板使用 RISC-V 工具链，Pico 和 nRF52 使用 Arm 工具链。[west 清单](west.yml)固定了公开的 Zephyr 4.4.99 提交，并引入这几类板所需的 HAL。

```sh
python -m pip install west
west init -m https://github.com/AndreaFrederica/zephyr-multi-probe probe-workspace
cd probe-workspace
west update
python -m pip install -r zephyr/scripts/requirements-base.txt
west zephyr-export
```

**构建 WCH 板前**，在 `probe-workspace` 下为干净的 Zephyr 源码应用一次[板级和驱动补丁](patches/zephyr-wch.patch)。补丁含 LinkE 板定义、V305 SoC、USBFS/USBHS、DMA、串口和 OpenOCD runner 改动。只构建 Arm 板可直接跳到下一步。

```sh
git -C zephyr apply --check ../zephyr-multi-probe/patches/zephyr-wch.patch
git -C zephyr apply ../zephyr-multi-probe/patches/zephyr-wch.patch
```

进入项目根目录，列出预设并构建 V303 与 LinkE。只构建 Pico 时将 `303-full linke-full` 换成 `pico-full`。

```sh
cd zephyr-multi-probe
python apps/multi_probe/tools/build.py --list
python apps/multi_probe/tools/build.py 303-full linke-full --output build-multi-probe/firmware
```

看到 `PASS 303-full` 或 `PASS linke-full` 后，在 `build-multi-probe/firmware/` 找同名镜像与 SHA-256 清单。构建工具会核对板型、地址、内存占用及 ELF 与镜像内容，**不会烧录设备**。

<details>
<summary><b>如何选择 BIN、HEX、ELF 或 UF2？</b></summary>

| 文件 | 用法 |
| --- | --- |
| `.bin` | 连续二进制，写入地址以对应的 JSON 清单为准。标准 WCH Flash 预设从 `0x08000000` 开始 |
| `.hex` / `.flat.hex` | HEX 自带地址。用 WCH-LinkUtility 与 BIN 交叉校验时，选填满节间空隙的 `.flat.hex` |
| `zephyr.elf` | 位于 `build-multi-probe/<预设>/zephyr/`，用于调试探针固件本身。调试下游程序时要加载下游程序的 ELF |
| `.uf2` | Pico 预设额外导出，可供 RP2040 的 BOOTSEL 模式使用 |

`python apps/multi_probe/tools/build.py --all` 构建 23 个标准预设。另有 3 个实验预设，分别是单线版 `303-swio`、`linke-swio` 和用于偏移启动验证的 `linke-slot`。`linke-slot` 不可用于原厂在线升级。

</details>

## 安装与接线

以 V303 为例，首次下载时原厂 LinkE 的 CLK 接 **PA14**，DIO 接 **PA13**。装好 `303-full` 后，V303 自身 PA11 / PA12 接电脑 USB，**PA1 / PA0** 用于下一级目标。下表列的是探针工作时连接目标的信号。SWD 使用 CLK 和 DIO，JTAG 复用这两根线作 TCK 和 TMS，另加 TDI 和 TDO。

| 探针 | CLK / DIO | TDI / TDO | TX / RX |
| --- | --- | --- | --- |
| V303 EVT | PA1 / PA0 | PA7 / PA6 | PA2 / PA3 |
| LinkE R0-1v3 | PA14 / PA13 | PB15 / PB14 | PB10 / PB11 |
| V307 A 口 | PA5 / PA0 | PA7 / PA6 | PA2 / PA3 |
| Pico | GP10 / GP11 | GP13 / GP14 | GP8 / GP9 |
| nRF52840 DK | P1.03 / P1.04 | P1.06 / P1.07 | P1.02 / P1.01 |

先共地并核对逻辑电平。目标独立供电时断开探针的电源输出。串口 TX 与 RX 交叉，JTAG 按同名信号连接。LinkE 使用 3.3 V 逻辑，不能直接驱动 1.8 V 或 2.5 V 的 JTAG 接口。[完整引脚表](apps/multi_probe/README.md#接下一级目标)也列出了复位线和第二路目标。

安装前先读对应步骤。**写入会覆盖所选目标的原程序**，必须核对外接芯片型号、UID 和备份。

- [用原厂 LinkE 给 V303 烧录](apps/multi_probe/docs/linke.md#第一阶段原厂-linke-给-v303-下载)
- [用独立下载器改刷 LinkE 本体](apps/multi_probe/docs/linke.md)

安装指南中的 `tools/` 和 `firmware/` 是工具包路径。直接使用本仓库时，分别换成 `apps/multi_probe/tools/` 和 `build-multi-probe/firmware/`。

## 切换协议

在 `-full` 或 `-native` 上，通过管理 HID 或管理 CDC 发命令。**透传目标串口的 CDC 不接收管理命令**。Windows 的 HID 走系统接口，CDC 使用 `pyserial`。Linux 可安装 `hidapi`、`pyserial`、`pyusb` 及系统 libusb，另需设备访问权限。

先结束调试会话，关闭占用串口的程序。从项目根目录查询当前状态。`mode` 限定当前调试协议，`usb` 改变电脑识别到的设备类型。

```sh
python apps/multi_probe/tools/probe_ctl.py list
python apps/multi_probe/tools/probe_ctl.py status
python apps/multi_probe/tools/probe_ctl.py usb
```

| 想做的事 | 管理控制台命令 | 电脑端的变化 |
| --- | --- | --- |
| 让 OpenOCD 选择传输方式 | `mode openocd` | 在 `multi` 下可用 SWD、JTAG 或 WCH 双线桥 |
| 限定调试协议 | `mode swd` 或 `mode jtag` | USB 保持连接，只允许指定协议 |
| 用 WCH 工具调试 RISC-V | `usb wch-native` | 重新枚举为 WCH-LinkRV 兼容设备 |
| 用 WCH 工具调试 Arm | `usb linkdap` | 重新枚举为 LinkDAP 兼容设备 |
| 用 Vivado 直连 FPGA | `usb vivado` | 重新枚举为 FT2232H 兼容接口，A 通道 JTAG，B 通道 UART |
| 回到通用调试 | `usb multi` | 恢复通用 USB 身份 |

表中命令可在管理串口以 **115200 8N1** 输入并换行。用脚本时，默认走 HID，加 `--port auto` 走管理 CDC。下面的例子先用 HID 选定 JTAG，再用 CDC 恢复 OpenOCD 自动选择，适用于处在 `multi` 身份的四线板。

```sh
python apps/multi_probe/tools/probe_ctl.py mode jtag
python apps/multi_probe/tools/probe_ctl.py --port auto mode openocd
```

## 调试目标

[启动器](apps/multi_probe/tools/probe_openocd.py)使用本机的 OpenOCD。确保 `openocd` 在 PATH 中，或用 `--openocd` 和 `--scripts` 指定可执行文件与脚本目录。以下命令只解析目标配置，不访问硬件。

```sh
python apps/multi_probe/tools/probe_openocd.py --list stm32
python apps/multi_probe/tools/probe_openocd.py --target st/stm32f4x --check
python apps/multi_probe/tools/probe_openocd.py --stock-linke --target ch32 --check
```

<details>
<summary><b>原厂 LinkE 接 V303，如何启动 GDB？</b></summary>

保持原厂 RV 模式，准备支持 CMSIS-DAP TCP 的上游 OpenOCD 和 `linke-rv` 桥接程序。Windows 需要原厂驱动及相应的 32 位 WCHLinkDll.dll。Linux 的 [libusb 构建步骤](apps/multi_probe/docs/openocd.md)可直接从应用目录执行。原厂探针没有 Multi-Probe 管理口。

确认目标可以暂停后，先用 `--inspect` 读 ID 和 PC。它会短暂停核并恢复。核对结果后启动服务，保持第二条命令运行。

```sh
python apps/multi_probe/tools/probe_openocd.py --stock-linke --target ch32 --inspect
python apps/multi_probe/tools/probe_openocd.py --stock-linke --target ch32
```

在另一个终端用匹配目标程序的 ELF 启动 `riscv64-zephyr-elf-gdb`，在 GDB 提示符输入以下命令。

```text
target extended-remote 127.0.0.1:3333
monitor mp_chipid
info registers pc
detach
```

上游的 `ch32` 和 `ch32f` 脚本用于调试，不提供 Flash bank。需要擦写时请按[WCH OpenOCD、GDB 与 MounRiver 指南](apps/multi_probe/docs/openocd.md)选后端。目标脚本、器件算法、驱动和调试线都要匹配。

</details>

<details>
<summary><b>从源码构建 Windows 版 OpenOCD 和 RV 桥</b></summary>

在 Linux 或 WSL 中安装[交叉编译依赖](apps/multi_probe/docs/linke.md#从源码编译-windows-openocd)，从仓库根目录执行。前两条用于上游 OpenOCD 和原厂 RV 桥。第三条生成使用 WCH 驱动的分支，供 `wch_board.py` 等工具使用。

```sh
bash apps/multi_probe/tools/build_wch_openocd.sh build-probe-tools/dap-rebuilt dap
bash apps/multi_probe/tools/linke_rv/build.sh build-probe-tools/linke-rv.exe
bash apps/multi_probe/tools/build_wch_openocd.sh build-probe-tools/wch-x86 wch
```

[构建脚本](apps/multi_probe/tools/build_wch_openocd.sh)固定了源码版本。仓库不附带厂商驱动、固件或已经编译的工具包。

</details>

## 连接赛灵思器件

可用 `303-full`、`307-full`、`linke-full`、`pico-full` 或 `nrf52840-full`。先在电脑上核对型号，无需连接探针或安装 Vivado。脚本需要带 Tcl 的 Python `tkinter`。有实际设计时，将 `design.bit` 换成文件路径，`fpga-check` 会核对文件头和长度。

```sh
python apps/multi_probe/tools/probe_ctl.py fpga-parts VU13P
python apps/multi_probe/tools/probe_ctl.py fpga-check design.bit --model VU13P
```

| 输入别名 | 识别型号 | IR 位数 | 已完成的软件验证 |
| --- | --- | --- | --- |
| `AX200T` | XC7A200T | 6 | 模拟 CFG_IN，完整长度合成位流 |
| `410T` | XC7K410T | 6 | 模拟 CFG_IN，完整长度合成位流 |
| `VU13P` | XCVU13P | 24 | 长 BYPASS 向量，尚未验证多 SLR 配置 |

[器件表](apps/multi_probe/tools/xilinx_parts.csv)收录 **72 款 FPGA**。55 款经过模拟 CFG_IN，17 款经过模拟 BYPASS。真实 Vivado 枚举、下载、ILA 采集及配置存储器写入仍需实物验证。

连接四线 JTAG 后，先查看 `probe_ctl.py usb` 的输出，`caps=1f` 表示具备 Vivado 身份。关闭占用电缆的应用和 `hw_server`，再执行以下两条命令。`vivado-check` 检查 USB 身份与 EEPROM，不会向 FPGA 发时钟。

```sh
python apps/multi_probe/tools/probe_ctl.py usb vivado
python apps/multi_probe/tools/probe_ctl.py vivado-check
```

接着打开 Vivado Hardware Manager，选择 **Open Target → Auto Connect**，核对扫描链。`.bit` 用于配置 FPGA，`.ltx` 用于 ILA 调试，持久写入 SPI / QSPI 另有流程。详见 [JP1 引脚、驱动和 Tcl 命令](apps/multi_probe/docs/vivado.md)。用完关闭 Hardware Manager 与 `hw_server`，通过 `python apps/multi_probe/tools/probe_ctl.py usb multi` 切回通用模式。

## 移植与验证

移植时保留一份应用代码。先从[现有板级配置](apps/multi_probe/boards/)选接近的例子，在 [设备树绑定](apps/multi_probe/dts/bindings/zephyr,multi-probe.yaml)中核对必需信号，再通过 [Kconfig](apps/multi_probe/Kconfig) 和 [profiles](apps/multi_probe/profiles/) 选择接口。建议第一步只打通两线 SWD，确认 GPIO 和引脚复用后再增加 JTAG、串口和 USB 复合设备。详见[新板移植步骤](apps/multi_probe/README.md#移植到新板)。

| 要确认的问题 | 证据和限制 |
| --- | --- |
| 多少种固件能构建？ | 23 个标准预设和 3 个实验预设都通过构建与镜像校验。各板的电气特性仍需单独验收 |
| OpenOCD 能调试哪些设备？ | 固定版本的 402 份目标脚本中，Windows 有 342 份、Linux 有 340 份至少通过一种 SWD / JTAG 配置检查。脚本数量不能换算成实测芯片数 |
| 原厂工具覆盖到哪一步？ | 原厂 LinkE 调试外接 V303 做过实物验证。兼容固件的 WCH-LinkUtility、MounRiver 下载与调试主要使用虚拟 USB 和目标模型。见[原厂兼容表](apps/multi_probe/docs/native.md)与[源码对照](apps/multi_probe/docs/source-audit.md) |
| LinkE 还能回到原厂吗？ | `linke-full` 和 `linke-native` 含 [USB 自恢复](apps/multi_probe/docs/rollback.md)，需要自行提供受支持的完整原厂镜像。当前仅通过仿真，仍应保留独立下载器与原机备份 |

<details>
<summary><b>在没有硬件的电脑上运行主机测试</b></summary>

使用带 `tkinter` 的 Python 环境。以下测试使用模拟设备，无需连接实物。

```sh
python apps/multi_probe/tests/test_probe_ctl.py
python apps/multi_probe/tests/test_vivado.py
python apps/multi_probe/tests/test_ftdi_check.py
python apps/multi_probe/tests/test_linke_iap.py
python apps/multi_probe/tests/test_linke_restore.py
python apps/multi_probe/tests/test_wch_board.py
```

[完整验证记录](apps/multi_probe/docs/validation.md)区分主机测试、指令仿真、原厂工具联调和硬件测试。

</details>

## 许可

主体采用 [Apache-2.0](LICENSE)。[WCH 调试引擎](apps/multi_probe/src/wch/README.md)中源自 hybridlink 的文件保留 [MIT](apps/multi_probe/src/wch/LICENSE) 声明。[WCH OpenOCD 补丁](apps/multi_probe/tools/wch-write.patch)适用 [GPL-2.0-or-later](LICENSES/GPL-2.0.txt)。使用兼容 USB 标识前请确认相应权限。
