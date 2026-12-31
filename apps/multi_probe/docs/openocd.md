# 同一支探针怎么切换和调试

**当前的原厂 WCH-LinkE RV 可以直接调试外接 V303。** 需要 USB CDC 控制台和 HID 同时切换协议时，在探针主控上运行对应的 `-full` 或 `-native` 镜像。两种接法都能使用包内的上游 OpenOCD 和现有 GDB 或 IDE。

下面的命令在解压的 Windows 工具包根目录运行，使用 Python 3.10 或更新版本。在本项目根目录运行时，将 `tools/` 换成 `apps/multi_probe/tools/`。独立源码用户请准备 OpenOCD 和 [构建说明](linke.md) 中的依赖。用于连接实际芯片的操作可能暂停或复位目标，请先让设备处于可以调试的状态。

## 现有接线，原厂 LinkE 接 V303

保留原厂 RV 模式 `1a86:8010` 和现有驱动。只接一支这种下载器，关闭 MounRiver、WCH-LinkUtility 和其他占用下载器的程序。探针接 V303 的 PA13/PA14 和 GND，确认 3.3 V 逻辑和供电。调试不占用目标 VCP。

~~~powershell
python tools/probe_openocd.py --list-probes
python tools/wch_info.py
python tools/probe_openocd.py --stock-linke --target ch32 --inspect
python tools/probe_openocd.py --stock-linke --target ch32
~~~

前两条列出探针、查询原厂版本。第三条会短暂停核，对比 DMI `0x7f` 和目标寄存器 `0x1ffff704` 的芯片 ID，读 PC 并恢复运行。最后一条启动调试服务，保持这个终端开启。在另一个终端启动对应架构的 GDB，或把 IDE 的远程 GDB 地址设为 `127.0.0.1:3333`。多个 CPU 的目标可能分配后续端口，以 OpenOCD 日志为准。

~~~text
riscv64-zephyr-elf-gdb path/to/zephyr.elf
(gdb) target extended-remote 127.0.0.1:3333
(gdb) monitor mp_chipid
(gdb) info registers pc
(gdb) x/wx 0x1ffff704
(gdb) x/i $pc
(gdb) detach
~~~

本地上游 `ch32` 和 `ch32f` 调试脚本都指定 `gdb breakpoint_override hard`。这两个脚本没有 Flash bank，GDB 无法由此区分代码区和 RAM。通用 GDB 17.2 在 RISC-V 单步时也可能请求临时软件断点。脚本把普通 `break` 和这类临时断点交给 RISC-V 硬件触发器或 Cortex-M 的 FPB，避免向 Flash 写断点指令。硬件断点数量由目标决定，资源不足时先删除闲置断点。

选择和正在运行的程序匹配的 ELF 才能看到正确源码。只读检查可以省略 ELF，连接前执行 `set architecture riscv:rv32`。需要停住单步时用 `monitor halt` 和 `stepi`，结束时先 `detach` 再在启动 OpenOCD 的终端按 Ctrl+C。配套 CH32 脚本会在 GDB 断开和正常关服时检查并恢复停住的 CPU。连接后需要保留停核状态时，请直接调用 OpenOCD，在加载 CH32 目标脚本前设置 `set MP_KEEP_HALTED 1`。`--inspect` 会恢复运行，想保留原先的停核状态时不要使用它。

桥接程序复用固件 `dap.c` 和 `rv_dtm.c`。Windows 使用 `tools/win32/linke-rv.exe` 和系统的 x86 WCHLinkDll.dll。Linux 使用 libusb。桥接程序只在本机启动一个临时 CMSIS-DAP TCP 连接，使用原厂低速档 400 kHz。目标须同时匹配芯片 ID 和协议族。四种 [V003 单线](swio.md) 目标使用 `0x09`，读取 `0x1ffff7c4` 的 ID，并核对 DMI `0x7f`。[共用的型号表](../src/wch/family.h) 将常规 V203/V208 映射为 `0x05`，V205 和 V203CCT6 为 `0xCE`，V303/V305/V307 为 `0x06`，V317 为 `0x86`。它不加载新固件，不切换原厂 USB 身份。原厂 LinkE 上的 VCP 仍是目标串口，不能向其发送管理命令。本机 V303 验证记录见 [验证范围](validation.md)。

### Linux 直接连接原厂 RV 接口

在应用源码根目录执行，完整包的源码位于 `source/zephyr/apps/multi_probe`。需要 C17 编译器、pkg-config、libusb-1.0 开发包和支持 CMSIS-DAP TCP 的新版上游 OpenOCD。若系统版本过旧，可给启动器指定 `--openocd /path/to/openocd --scripts /path/to/tcl`。

~~~sh
bash tools/linke_rv/build.sh --linux tools/linke-rv
python3 tools/probe_openocd.py --wch-link --target ch32 --check
python3 tools/probe_openocd.py --wch-link --target ch32 --inspect
~~~

也可把可执行文件 `linke-rv` 放到 PATH。确保当前用户能访问对应 USB 设备。只连接一支 `1a86:8010`，桥会检查活动配置和四个 FS bulk 端点，只申请接口 0，不更改设备配置或分离其他驱动。`--check` 只检查 OpenOCD 脚本，`--inspect` 才连接目标。WSL 中要先确认 USB 设备实际可见。切勿让宿主和虚拟环境同时访问探针。

## 在原厂工具和 OpenOCD 之间切换

推荐 `--wch-link`，兼容旧参数 `--stock-linke`。它按 WCH 的 USB 标识选设备，适用于原厂下载器和已切成相应身份的 Multi-Probe。它不会修改 USB 身份。自制固件在 `wch-native` 下使用 `--wch-link --target ch32`，在 `linkdap` 下用 `--wch-link --target st/stm32f4x` 一类的普通目标，在 `multi` 下省略 `--wch-link`。原厂 RV 接口在 Windows 上需要 WCH 驱动，调试 CH32 时也可以直接用 `multi` 的 DTM 桥。

~~~powershell
python tools/probe_ctl.py usb
python tools/probe_ctl.py usb wch-native
python tools/probe_ctl.py --port auto usb linkdap
python tools/probe_ctl.py usb multi
python tools/probe_ctl.py usb-test
~~~

每条 `usb <身份>` 命令都可以单独运行。`usb-test` 在设备空闲时循环可用身份，最后恢复原身份和模式。`maintenance` 暂停调试，管理与目标 CDC 仍可用。请先断开下游供电线，`linke-native` 在 USB 取消配置时关闭电源输出。详见 [原厂工具兼容与 HID 报告 2](native.md)。

## 原厂 LinkE 调试 SWD 或 JTAG

WCH-LinkUserManual V2.8 第 1.4 节表 4 说明 R0-1v3 可用 RV 或 ARM WinUSB 模式，ARM 下支持 SWD 和 JTAG。该版原厂固件没有 HID 调试模式。Multi-Probe 的 HID 用于管理协议，调试数据走 bulk。

`--stock-linke` 配合常规目标会选择已处于 **LinkDAP WinUSB** 的原厂探针 `1a86:8012` 接口 0。使用 WCH-LinkUtility 的 Active WCH-Link mode 或按对应型号手册第 1.2 节操作后，退出占用下载器的程序，再用 `--list-probes` 确认。切回 CH32 时要先恢复 RV 模式 `1a86:8010`。启动器不会替你更改原厂模式。以下两条是配置检查，去掉 `--check` 才实际连接。

~~~powershell
python tools/probe_openocd.py --stock-linke --target st/stm32f4x --transport swd --check
python tools/probe_openocd.py --stock-linke --target st/stm32f4x --transport jtag --check
~~~

手册给出的能力与实际工具版本、引脚是否引出和目标板接线相关。本机未切换这支原厂 LinkE 到 LinkDAP，当前实测仅覆盖 RV。

## CH32F103 和 CH32F203 的 SWD 调试

使用 WCH-LinkE 的 ARM-WINUSB 身份，或者先将 Multi-Probe 切到 `linkdap`。芯片的 SWDIO、SWCLK 和 GND 与探针对应连接。先结束 WCH-LinkUtility 会话。第一条命令只检查配置，第二条会停核、检查目标 ID、读 PC 并恢复，第三条启动 GDB 服务。处于 `multi` 身份的板去掉 `--wch-link`。

~~~powershell
python tools/probe_openocd.py --wch-link --target ch32f --check
python tools/probe_openocd.py --wch-link --target ch32f --inspect
python tools/probe_openocd.py --wch-link --target ch32f
~~~

目标配置 `ch32f` 使用 ARM Cortex-M 和 SWD，DPIDR 为 `0x1ba01477`。它与 RISC-V 的 `ch32` 是不同的目标。用 `arm-zephyr-eabi-gdb` 或 `arm-none-eabi-gdb` 连接 `127.0.0.1:3333`，`monitor mp_chipid` 先读 F10x 的 `0x1ffff884`，未命中再读 F20x 的 `0x1ffff704`。上游版本的这两个本地配置仅用于调试，没有配置 Flash bank。

要使用 WCH 分支的 `wch_arm` 下载驱动，在 Windows 工具包根目录可单独启动以下服务。只连接一支 ARM-WINUSB 探针。此命令启动服务，不自动下载。GNU GDB 的 `load` 或 IDE 的自动下载选项可能触发整片擦除，请检查配置和备份。WCH 驱动会用目标的 SRAM 工作区，测试覆盖从 `0x08000000` 开始的完整 BIN 和小型 ARM ELF。不要用它做保留引导区的局部更新。

~~~powershell
.\wch-x86\openocd.exe -f openocd/wch-arm.cfg
~~~

WCH 工具自带的 `wch-arm.cfg` 和 `wch-riscv.cfg` 可能在 GDB `detach` 后继续停核。需要继续运行时先在 GDB 发 `monitor resume`，并检查 OpenOCD 状态。使用 Multi-Probe 启动器的本地 `ch32f`、`ch32` 脚本时，断开默认会尝试恢复停住的 CPU。需要保持停核可在加载目标脚本前设置 `MP_KEEP_HALTED`。

## 用 WCH 分支给 GDB 提供 Flash bank

默认 `--backend upstream` 使用上游 OpenOCD，支持常规 SWD、JTAG 和本应用的 RISC-V 桥。`--backend wch` 仅用于 CH32，带 WCH 下载驱动。`python tools/probe_openocd.py --backend wch --list` 列出可用的两个目标名。启动器不会切换设备身份。请先结束使用探针的其他程序，核对 `python tools/probe_ctl.py drivers` 列出的接口。原厂设备只使用厂商自己的模式切换。

| 电脑当前看到的调试接口 | 传给 `python tools/probe_openocd.py --backend wch` 的参数 | 配置和驱动 |
| --- | --- | --- |
| 原厂 RV 或 `wch-native`，MI_00 为厂商驱动 | `--wch-link --target ch32` | `wch-x86`，SDI，默认 400 kHz |
| 独立 `-wch`，MI_00 已使用 WinUSB | `--wch-winusb --target ch32` | `wch-winusb`，SDI |
| 原厂 ARM-WINUSB 或 `linkdap` | `--wch-link --target ch32f` | `wch-x86`，CMSIS-DAP SWD，500 kHz |
| `multi`，`mode openocd` 或 `mode wch` | `--target ch32` | `wch-multi`，RV 私有协议 |
| `multi`，`mode openocd` 或 `mode swd` | `--target ch32f` | `wch-multi`，CMSIS-DAP SWD |
| 精简 CMSIS-DAP `2fe3:0204` | `--dap-only --target ch32f` | `wch-multi` 的标准 SWD 后端，仅做过离线配置检查 |

例子使用原厂 RV 或自制 `wch-native`，每次执行一行。`--check` 在初始化前退出，检查 bank 和基址。`--inspect` 会停核、读 ID 和 PC 并恢复。省略这两个选项会启动本机 GDB 服务，连接时可能暂停或复位目标。服务本身不自动下载，GDB `load`、IDE 自动下载和 `west debug` 都可能触发擦除。使用 WCH 分支前确认目标整个代码区可以覆盖并备份。它不提供 `wch_board.py install` 的 UID 保护。

~~~powershell
python tools/probe_openocd.py --backend wch --wch-link --target ch32 --check
python tools/probe_openocd.py --backend wch --wch-link --target ch32 --inspect
python tools/probe_openocd.py --backend wch --wch-link --target ch32 --gdb-port 3333
~~~

- WCH RV 用 `sdi`，不传 `--transport`，只接受 400、4000、6000 三档请求。ARM 只用 SWD。`--serial` 在 WCH 后端核对唯一探针的序列号，不能让按索引打开设备的驱动在多支同型设备中挑选一支。
- 指定外部程序可用 `--wch-link --openocd 路径`。请先切到匹配的 RV 或 LinkDAP 身份。原版 2.8 的 ARM 驱动会先查询 `02/83`，`multi` 的端点 2 用于 RV 数据。当使用 `2fe3` 时，请用本包的 `wch-multi`。给定外部程序时，启动器会核对本项目编译的接口标识，避免原版驱动误选另一支原厂设备。
- 例如在 Linux 中使用 `python tools/probe_openocd.py --backend wch --wch-link --target ch32 --openocd /path/to/MRS/openocd --inspect`，需要 PyUSB、libusb 和设备访问权限。Windows 上直接用工具包可省略 `--openocd`。如用原厂二进制，请保留厂商随附的库。

### 随包 WCH 驱动的容量检查

V003 单线和 V205 双线分别使用 16 KiB 和 256 KiB 的 Flash bank。后者包含 V203CCT6。V003 需要原厂 LinkE 支持单线，或用[实验预设](swio.md)并选 `wire swio`。同一实验固件接 V205 时需先选 `wire rvswd`。`--check` 只解析配置，实际芯片的 ID、容量与读保护要在连接后核对。普通 V203C8T6 用另一套双线算法。

WCH 的 `program` 会请求擦除。写到最后一页也可能擦除整个代码区。若日志出现 `no flash bank found`，不能仅凭 `Programming Finished` 判定成功，必须核对地址、校验结果与退出码。零地址和 `0x08000000` 的配置应与输入文件一致。详细差异见[两版驱动源码](protocol.md)，模拟边界和启动状态见[验证记录](validation.md)。

### 直接用 MounRiver 的 OpenOCD

`--mrs` 自动选择 `--backend wch --wch-link`。先把这一支探针切到匹配的身份，再退出占用它的程序。下列示例中的目录换成本机路径，每次只启动一条命令。

~~~powershell
python tools/probe_openocd.py --mrs "D:/MounRiver Studio" --target ch32 --check
python tools/probe_openocd.py --mrs "D:/MounRiver Studio" --target ch32 --inspect
python tools/probe_openocd.py --mrs "D:/MounRiver Studio" --target ch32 --gdb-port 3333
~~~

`ch32` 使用 RV，`ch32f` 使用 ARM-WINUSB。`--check` 在连接前退出。`--inspect` 短暂停核，读内存映射的 ID 和 PC 后恢复。最后一条为 IDE 或 GDB 提供服务。

可以指定 MRS 安装根目录、解出的 OpenOCD 组件、`bin` 目录或其中的 `openocd.exe`。启动器检查 `MRSResources/components/WCH/OpenOCD/OpenOCD/bin`、`OpenOCD/OpenOCD/bin` 等已知位置，要求程序旁边有 `wch-riscv.cfg`。找不到或有多个版本时请明确指定所需的 `bin`。Linux 示例为 `python3 tools/probe_openocd.py --mrs /opt/MRS/OpenOCD/OpenOCD/bin --target ch32f --check`。保留组件自带的动态库。这个命令只启动原版调试服务器，不替换系统驱动。

### MounRiver、Zephyr ELF 和地址

在 `--mrs` 或 `--backend wch` 后面加 `--elf 文件路径`，即可在启动前按 ELF 的加载地址选择 Flash bank。使用 GDB 时仍需在 GDB 中打开同一份 ELF。启动器只读文件头和程序头，不会把文件名作为 OpenOCD 命令执行。这项检查不会识别具体芯片型号、核对容量或备份原程序。

~~~powershell
python tools/probe_openocd.py --mrs "D:/MounRiver Studio" --target ch32 --elf "D:/work/GPIO_Toggle.elf" --check
python tools/probe_openocd.py --mrs "D:/MounRiver Studio" --target ch32 --elf "D:/work/GPIO_Toggle.elf"
~~~

第一条先核对结果，第二条才启动 GDB 服务。WCH EVT 的 `GPIO_Toggle` 使用 [零地址配置](../openocd/wch-riscv-alias.cfg)。RISC-V 的 `.data` 通常在 RAM 运行，初值从 Flash 装入。这里按带数据的 `PT_LOAD` 物理地址判断，跳过只占 RAM 的 BSS。两个地址区间混用、截断、架构不符、纯 SRAM ELF 或 ARM 零地址工程都会在枚举前被拒绝。`--elf` 未指定时仍默认 `0x08000000`。这仅是映射选择，不给 OpenOCD 增加写保护。上游 OpenOCD 的调试路径不使用此选项。

手工配置时先看 ELF 的 `LOAD` 物理地址。此应用的 WCH Flash 镜像从 `0x08000000` 开始，使用 [wch-riscv-zephyr.cfg](../openocd/wch-riscv-zephyr.cfg)，其中 `wlink_set_address` 和 Flash bank 均为 `0x08000000`。ARM 对应 [wch-arm.cfg](../openocd/wch-arm.cfg)。厂商的 RV 工程常从启动别名 `0` 链接，这类 ELF 使用随 WCH 版附带的 `target/wch-riscv.cfg`。`wch_board.py` 固定使用零基址 bank 写入 BIN、从 `0x08000000` 读回。不要在两个配置间直接照搬地址。

完整包和调试包附有 23 份 `symbols/*.elf`。要看探针固件自身的源码，从包根目录运行 `riscv64-zephyr-elf-gdb -q -nx symbols/303-native.elf -x symbols/source.gdb`，在 GDB 中输入 `list main`。程序须与实际目标匹配。`symbols/source.gdb` 将 `/zephyr` 映射到 `source/zephyr`。nRF52、Pico 使用 `arm-zephyr-eabi-gdb`。调试其他工程时请选择该工程的 ELF。

使用外部调试服务时，IDE 只连 `127.0.0.1:3333`，关闭自动启动第二个 OpenOCD 和自动下载。GDB 打开与目标匹配的 ELF 后使用 `target remote 127.0.0.1:3333`。MRS Linux ARM GDB 8.3.1 让远端自动选架构，使用 `target remote` 可避开该版 `extended-remote` 在断开时的断言问题。停核后按需用 `hbreak 函数名`、`continue`、`delete breakpoints` 和 `stepi`。如果程序允许继续运行，断开前执行 `monitor resume` 并确认状态。原版脚本和 WCH 分支直接启动时，`detach` 可能让目标停住。

### 在 MounRiver Studio 3 里调试

用 [工作区生成器](../tools/mrs_workspace.py) 从外部已经构建好的 ELF 新建 Studio 工程。继续在原工程中用 west 或原有工具链编译。`--mcu` 填**下载器外接的芯片**，例如原厂 LinkE 接 V303 时填 `CH32V303VCT6`。调试已有程序时，ELF 必须与外接芯片上的程序一致。只有在调试 V303 上的探针固件本身时才用 `symbols/303-native.elf`。

~~~powershell
python tools/mrs_workspace.py --mrs "D:/MounRiver Studio" --list-mcus
python tools/mrs_workspace.py --mrs "D:/MounRiver Studio" --target ch32 --mcu CH32V303VCT6 --elf "D:/work/my-board.elf" --check
python tools/mrs_workspace.py --mrs "D:/MounRiver Studio" --target ch32 --mcu CH32V303VCT6 --elf "D:/work/my-board.elf" --output "D:/work/board-debug"
~~~

`--list-mcus` 从本机已安装的 WCH SDK 中读取模板，列出完整型号、原厂编程类型和是否有 SVD。它和带 `--mcu` 的 `--add-download` 会按实际 ZIP 文件名解析 `*-flash.json` 的型号例外，检查类型、家族 ID 和 `0x08000000`。描述文件缺失时列表跳过该系列，指定料号创建工程会指出缺少的组件，仍可使用离线符号和 GDB。若描述内容与料号冲突，先修复本机 SDK。可加 `--target ch32` 或 `--target ch32f` 过滤。这里只检查 SDK，不连接设备。`CH32V203CCT6` 在 SDK 中归入 V203 目录，实际使用 V205 编程算法（`0xCE`，QingKe V3B）。固件根据真实 ID 选择算法，并检查 256 KiB 容量和 ESIG。`CH32V203C8T6` 仍使用 V20x（`0x05`）。其他料号也须以[实测范围](validation.md)为准。

1. `--check` 只让 GDB 在本地读符号，检查原厂 OpenOCD 的目标、传输和 Flash 地址，不会连接探针或生成工程。`--output` 必须指定新目录。装好 Studio 3 对应的 WCH 工具链、OpenOCD 和目标 SDK。RV 系列用 `ch32` 和 WCH-LinkRV。F103、F203 用 `ch32f` 和 ARM-WINUSB，例如 `--target ch32f --mcu CH32F203C8T6`，并改用 ARM ELF。
2. 在 Studio 中关闭 **Build Before Debug**，打开 `board-debug/symbols-only/.mrs/MultiProbe.mrs-workspace`。此设置在应用级生效，之后按需恢复。Windows 3.2 会从工程元数据重建 `launch.json`，请保留 `.project`、`.cproject`、`.template` 和 `.launch`。只打开普通目录可能因缺少工程的 Flash 配置而失败。生成器不改已有 IDE 配置。
3. 退出 WCH-LinkUtility 和其他调试程序，只接一支身份匹配的探针。在“运行任务”中选择 `Multi-Probe | Start MRS OpenOCD`。终端出现 `Listening on port 3333 for gdb connections` 后，执行原厂 **Start Debug**。遇到 `-c noload` 提示可确认继续。若已有同配置的调试服务，跳过启动任务。`--gdb-port` 同时设置 IDE 与服务的端口，默认 `127.0.0.1:3333`。
4. `symbols-only` 使用外部调试服务，只有符号文件，没有下载文件、初始复位或自动运行命令。**连接可能停核。** 结束前清除断点并检查目标状态，需要恢复时执行 `monitor resume`。退出调试后，关闭任务终端中的 OpenOCD。

**只加载符号也可能改写 Flash。** `symbols-only` 跳过程序下载。WCH 的 RISC-V OpenOCD 在 CH32V203C8T6 上会把硬件断点请求改为软件断点，在其他目标上也可能在硬件资源耗尽时改写 Flash。断点写入要擦写整页，断电或强制退出会留下断点或损坏该页。退出前先清除断点，等调试器完成恢复。要求 Flash 保持不变时，连接前清除 IDE 保存的断点，避免运行到行、跨函数单步等可能设置临时断点的操作。可改用本项目上游 OpenOCD 的 `--target ch32` 配置，它只使用硬件触发器。

#### 从 Studio 下载完整程序

**先确认外接芯片、真实容量和备份，整个代码区必须允许覆盖。** 明确需要下载时，在带 `--output` 的命令中加 `--add-download` 并另选新目录。打开其中的 `ERASE-FLASH/.mrs/EraseFlash.mrs-workspace`。该工程提供两种不同的操作，一次只用一种。

| Studio 操作 | 操作前 | 对目标的影响 |
| --- | --- | --- |
| **Start Debug** | 先运行上面的 OpenOCD 任务 | 原厂 GDB 从 `image.elf` 加载符号。RISC-V 用 `load.elf` 写入 Flash，ARM 用 `image.elf`。下载后复位并停核。每次重新调试都会再次写入。请独立校验或读回 |
| **Download** | 先退出调试并关闭 OpenOCD，确认原厂 SDK 和通信组件已安装 | 原厂下载库直接使用 `image.bin`，按工程勾选执行擦除、编程、校验、复位运行。检查各步日志。V305FB 默认取消 Erase All，其他目标默认勾选 |

- 下载工程中的文件来自同一次 ELF 快照。原厂 `objcopy` 用 `FF` 填充 BIN 的节间空隙，BIN 均从 `0x08000000` 下载。RISC-V 的 `load.elf` 把这些字节放入一个连续的 `.flash` 节，保留原入口和原 Flash 映射。零地址程序仍使用别名 bank。工程重编后需重新生成下载工程。符号工程仍引用原 ELF 路径。
- **GDB 会覆盖最后一个 256 字节页的剩余空间。** 原厂 OpenOCD 会把长度向上取整。直接 `load` 多节 ELF 时测试过末页夹带前一段数据的情况。新生成的 `load.elf` 将页尾明确补成 `FF`，只用于下载，不含源码符号。已有下载工程要重新生成。若希望保留末页未声明的原数据，用支持按页写入的目标和未勾选 Erase All 的 Download，核对实际写入范围并读回。
- 生成时检查架构、首个加载地址、系列的容量上限。工具包内的符号还核对 ELF 摘要、板型和转换出的 BIN 摘要。未连接实物就无法确认芯片 ID、UID、当前容量、保护或选项字节。`--mcu` 只是选择工程模板。厂商驱动可能整片擦除，不能用来保留引导区。V305FB 上限 128 KiB，取消 Erase All 只影响 Download 按钮。**改刷 LinkE 本体请用[独立下载器、备份和 UID 检查](linke.md)。**

#### 安装路径与源码

- 工具检查 Windows 的 `MRSResources/components/WCH` 和 Linux 的 `resources/app/resources/linux/components/WCH`。Windows 默认优先 WCH GCC15，Linux 优先 GCC12，ARM 需要原厂 ARM 工具链。启动 Studio 的环境应能找到 GDB、OpenOCD 依赖的动态库和本机 Python 的 USB 依赖。工程保存本机绝对路径，更换电脑或移动目录后重新生成。
- 可用 `--gdb 文件` 指定调试器。单独传 `--gdb` 不生成 OpenOCD 任务，仅为现有服务生成符号配置。带 `--mcu` 的工程要求使用 Studio 的 `Toolchain` 目录布局。Windows 3.2 即便连接手动启动的远程服务，也会检查 Studio 本机 OpenOCD 组件路径，缺少它会在 GDB 连接前报错。`--mcu` 识别 V003、V203、V205、V208、V303、V305、V307、V317、F103、F203 系列。V205 的独立工程模板取决于已安装的 WCH SDK。省略它时仅写普通文件夹的 `.mrs/launch.json` 及可选的 `tasks.json`，供 Linux 3.0 的调试配置入口使用。
- 自动查找 SDK 中的 SVD，可用 `--svd 文件` 指定其他外设描述。`--source-map FROM TO` 将 DWARF 的构建路径映射到本机源码目录，可重复指定。`--zephyr-base 目录` 映射 `/zephyr`。完整包和调试包核对 ELF 摘要后自动映射到 `source/zephyr`，含 23 份 ELF 在 GDB 中列出的 266 个 `/zephyr` 源文件。外部 HAL、工具链及部分生成文件仍需原构建环境。

[验证记录](validation.md) 区分了 Windows 3.2 远程符号调试和隔离环境中的原生 Download、Linux 3.0 调试与下载、原版程序和虚拟硬件。未在改刷后的实物上验证。

### west 调用方式

应用补丁后，LinkE 板和本应用的 V303、V307 在 `-r openocd` 下对 Flash 构建使用 `flash write_image erase` 和 `verify_image`，BIN 基址 `0x08000000`。写入前核对下游型号和选项状态。`303-ram` 保持 ELF 的 SRAM 路径。`west` 可能默认找到普通上游 OpenOCD，WCH 板需要明确指定 WCH 版本。下面的 `attach` 例子只用于同架构、匹配的已运行程序，仍可能停核。不要对有保留程序的板子执行 `west flash`、`west debug` 或 GDB `load`。LinkE 本体安装优先用 [带 UID 和备份的工具](linke.md)。

~~~powershell
west attach -d build-multi-probe/303-native -r openocd --openocd (Resolve-Path build-probe-tools/wch-x86/openocd.exe).Path
~~~

## 装有完整固件的探针

| 探针主控 | 镜像 | USB 和串口 |
| --- | --- | --- |
| WCH-LinkE R0-1v3，V305FB，12 MHz | `linke-full.bin` | HS，USART3 PB10/PB11 |
| V303VCT6 EVT | `303-full.bin` | FS，USART2 PA2/PA3，DMA |
| V307V EVT-R1，32 KiB RAM 布局 | `307-full.bin` | HS，USART2 PA2/PA3 |
| Raspberry Pi Pico RP2040 | `pico-full.uf2` | FS，GP8/GP9 |
| nRF52840 DK | `nrf52840-full.hex` | FS，P1.02/P1.01，连接 nRF 的 USB 口 |
| nRF52840 Dongle PCA10059 | `nrf-dongle-full.hex` | FS，P0.02 CLK、P0.29 DIO，管理 CDC，无目标 UART，应用从 `0x1000` 开始 |

**当前接线的下载目标是 V303。** 想用 V303 当探针时，必须连接它自身 PA11/12 的 USB 数据线。要替换 LinkE 内的程序，需要独立的第二支下载器，参阅 [LinkE 安装和恢复](linke.md)。这些镜像均不能作为原厂在线升级包。

下表描述 `multi` 身份。带目标 UART 的 `-full` 镜像默认枚举为实验用 `2fe3:0206`。操作系统分配的 COM 号没有固定顺序。`mode` 切换不改变 VID/PID。`usb` 切换会重新枚举，原有串口句柄可能失效。

| USB 接口 | 功能 | 使用方式 |
| --- | --- | --- |
| 0 | WinUSB 调试 | EP1 OUT/IN 传 CMSIS-DAP v2 或 WCH 命令，EP2 OUT/IN 传 WCH 数据。FS/HS 最大包为 64/512 字节，单个 WCH 记录最多 64 字节 |
| 1、2 | Target UART，Windows MI_01 | 透传目标串口，按目标设置波特率，可收发二进制数据 |
| 3、4 | Multi-Probe Console，Windows MI_03 | 管理 CDC，115200 8N1，按行发送命令 |
| 5 | Multi-Probe Control，Windows MI_05 | 自定义 HID Feature，控制请求走 EP0。与调试和两个串口独立 |

无目标 UART 时使用 `2fe3:0207`。该布局省去 Target UART，管理 CDC 位于接口 1、2（MI_01），HID 位于接口 3（MI_03），调试接口仍为 0。`probe_ctl.py` 同时检查 PID 和接口号。PCA10059 只有两根调试线，`caps=1b`，不会驱动不存在的 TDI、TDO 或 nRESET。

Windows HID 控制只使用系统 API。CDC 用 pyserial，Windows 包已附带。Linux 可安装 `python -m pip install hidapi pyserial pyusb`，需要本机允许访问对应 hidraw、串口或 USB 接口。Windows 上探针接口 0 由 MS OS 2.0 描述符声明 WinUSB，不要把整个复合设备或两个 COM 口绑定到 WinUSB。

~~~powershell
python tools/probe_ctl.py list
python tools/probe_ctl.py status
python tools/probe_ctl.py mode jtag
python tools/probe_ctl.py --port auto list
python tools/probe_ctl.py --port auto status
python tools/probe_ctl.py --port auto mode openocd
~~~

前 3 条通过 HID，后 3 条通过 CDC。也可以用 `--port COM16` 明确选管理口，COM16 只是示例。多支探针用 `--serial 序号` 筛选。脚本根据 VID/PID 和接口号或接口名识别管理口，不能确认时会退出。串口终端可直接发送 `help`、`status`、`mode` 和下表的命令，以 CR、LF 或 CRLF 结尾。`status` 返回形如 `OK mode=openocd active=idle caps=1f` 的一行。

首次装上固件后，可以先不接下游目标，关闭串口终端和调试器，运行 `python tools/probe_ctl.py selftest`。工具按同一 USB 序号配对 HID 和管理口，用一边选择模式、另一边读回，双向检查所有可用模式，再恢复原模式。它不会申请目标引脚。调试忙、序号不唯一、接口缺失时会拒绝自检。

| 命令 | 选择后的行为 |
| --- | --- |
| `mode openocd` | `multi` 的默认策略。由 OpenOCD 选择 SWD、JTAG 或 CH32 双线桥，也接受专用 WCH 客户端。一次一个调试会话 |
| `mode swd` | 只接受 CMSIS-DAP SWD |
| `mode jtag` | 只接受物理 JTAG，需外接 TDI、TDO |
| `mode rvswd` | 强制两线 RVSWD，主机看到 RISC-V JTAG DTM。只用 CLK/DIO 的移植板也可保留默认 `openocd`，由 `ch32` 脚本请求此桥 |
| `mode wch` | 只接受兼容 WCH 的命令和数据流，配合 `wch-multi` |

`mode` 表示策略，`active` 表示当前 USB 调试会话。调试端口被占用时，更改模式会收到 `ERR busy`。先退出 OpenOCD、烧录程序或其他占用会话的工具。客户端异常终止时可以拔插探针。USB 取消配置会回收端口并丢掉半条命令，保留本次上电选定的模式。探针 MCU 重启后，`-full` 恢复 `multi/openocd`，`-native` 恢复 `wch-native/wch`。`mode` 命令不操作目标电源或复位。

## 一个入口选择目标

在 `multi` 身份下保持 `openocd` 通常就够了。先用 `--list` 找配置名，`--check` 只解析配置并检查目标声明。配置来自可信的 OpenOCD 脚本目录，Tcl 配置文件自身是可执行代码。未指定传输方式时，启动器先离线检查 SWD 配置，失败后再检查 JTAG。选定后仅启动一次实际连接。两种方式都可用时默认 SWD，四线接线用 `--transport jtag` 明确指定。

~~~powershell
python tools/probe_openocd.py --list stm32
python tools/probe_openocd.py --target st/stm32f4x --check
python tools/probe_openocd.py --target espressif/esp32c3 --check
python tools/probe_openocd.py --target ch32 --check
~~~

配置通过后可以用 `--inspect` 做一次连接检查。下例只适合对应的设备和接线，已经在 LinkDAP 的探针要加 `--wch-link`。只有 `--check` 会阻止 `init`。**连接前请读目标脚本**。上游脚本和驱动可能在初始化、轮询或退出时复位芯片、写调试寄存器或改变运行状态。

~~~powershell
python tools/probe_openocd.py --target st/stm32f1x --transport swd --inspect
python tools/probe_openocd.py --target silabs/sim3x --transport jtag --inspect
~~~

普通上游目标通过 [inspect.cfg](../openocd/inspect.cfg) 逐个查询内核。`MP_CPU` 显示名字、类型和状态。`MP_SKIP` 标出内存访问端口和脚本指定暂不检查的内核。任一应检查的内核未识别、轮询失败、状态持续为 `unknown` 或 `reset`，或没有可用内核，都会返回非零状态。只有所有应检查的内核都报告 `running`、`halted` 或 `debug-running`，且没有错误，才输出 `PASS`。此处不主动发出 `halt`、`resume` 或 `reset`，也不开 GDB 服务。`ch32` 和 `ch32f` 仍走前文的专用停核、读 ID 和 PC、恢复运行流程。识别到内核不代表可以烧写该芯片。

下方每行代表独立的调试会话，按实际目标选其中一条。先接地，确认两端逻辑电平和目标独立供电。SWD 接 SWCLK、SWDIO，JTAG 接 TCK、TMS、TDI、TDO，CH32 双线接 SWCLK、SWDIO。按需要接 nRESET，电平释放依赖目标上拉。目标串口交叉连接 TX/RX。

~~~powershell
python tools/probe_openocd.py --target st/stm32f4x --transport swd --speed 500
python tools/probe_openocd.py --target st/stm32f4x --transport jtag
python tools/probe_openocd.py --target nordic/nrf52
python tools/probe_openocd.py --target raspberrypi/rp2040
python tools/probe_openocd.py --target espressif/esp32c3 --transport jtag
python tools/probe_openocd.py --target gigadevice/gd32vf103 --transport jtag
python tools/probe_openocd.py --target ch32
~~~

- `--list-probes` 枚举匹配的 USB 身份。Windows 通过系统配置管理器读取 USB 父设备，完整镜像还会从 HID 读取原始序号，以便按 OpenOCD 要求区分大小写。枚举不访问目标。Linux 需要 PyUSB 和 libusb。相同 USB 标识也可能来自其他固件，应同时核对序号。
- `--speed` 单位为 kHz，GPIO 实际时钟还受调度与驱动开销影响。短线从 100–500 kHz 开始。双线 RVSWD 桥上限 500 kHz。某些目标脚本会在初始化时设置自己的速率。`--gdb-port` 可更改本机 GDB 端口。多支完整探针用 `--serial 序号`。
- `--dap-only` 选 `2fe3:0204` 精简 DAP 固件。`--tcp-port 4441` 连接已有的本机 CMSIS-DAP TCP 服务或串口代理。上面的 `ch32` 需要构建时启用 `CONFIG_PROBE_RVSWD_DTM` 或使用 `--stock-linke`，精简 DAP 镜像不带该桥。
- `--openocd PATH --scripts DIR` 可选用另一个支持 CMSIS-DAP v2 的上游版本。变更版本时先运行 `--check`。需要自定义复位、TAP 链、板级参数或厂商脚本时直接用 OpenOCD。工具包根目录的原生命令示例如下。

~~~powershell
& ./dap-openocd/openocd.exe -s dap-openocd -s openocd -f interface/multi-probe.cfg -c 'transport select swd' -f target/st/stm32f4x.cfg
& ./dap-openocd/openocd.exe -s dap-openocd -s openocd -f interface/multi-probe.cfg -f target/multi-probe-ch32.cfg -c init -c mp_chipid
~~~

## CH32 的两条路径

上游 OpenOCD 使用标准 `riscv` 目标驱动。`jtag_init` 在扫描前发送 `80 4d 50 01`。探针先验证所选线路能读出有效的 DMI `0x7f`，再通过 5 位 IR、DTMCS `0x1071` 和 41 位 DMI 传输。`0x4d500001` 标识本地虚拟 TAP，厂商字段保留为 0，OpenOCD 可能打印 `<invalid>`。用 `mp_chipid` 看真正的芯片 ID。GDB 通过寄存器和程序缓冲区调试，通用 CH32 脚本没有声明 Flash bank。

要使用 WCH 分支的下载流程，退出上游 OpenOCD，在 `openocd` 或 `wch` 模式下选择与 USB 身份对应的程序。以下示例只查询版本和外接芯片身份。`identify` 会短暂停核。

~~~powershell
python tools/wch_info.py --full
python tools/wch_board.py --multi identify
~~~

| 主机程序 | 对应设备 |
| --- | --- |
| `dap-openocd/openocd.exe` | 上游版支持标准 CMSIS-DAP、原厂 LinkDAP、TCP、remote_bitbang。CH32 用配套配置 |
| `wch-multi/openocd.exe` | 完整镜像 `2fe3:0206` 或 `2fe3:0207`，WinUSB 接口 0。工具参数 `--multi` |
| `wch-winusb/openocd.exe` | 独立 `-wch` 镜像 `1a86:8010` 且接口 0 为 WinUSB。工具参数 `--winusb` |
| `wch-x86/openocd.exe` | 原厂 RV 下载器或 `wch-native` 身份搭配 Windows WCH 驱动。`wch_board.py` 的默认后端 |

`wch_board.py install` 只处理明确匹配的外接 V303VCT6 或 V305FBP6，要求可读备份和外接芯片 UID。通用 GDB 调试、能读出芯片 ID、存在某个 target 文件都不足以说明能烧写该型号。安装前请阅读 [LinkE 指南](linke.md)。[原厂到原厂更新](linke.md) 与[从 Multi-Probe 刷回原厂](rollback.md)分开。后者只在本版 LinkE 的 full 和 native 标准固件上使用 USB 自恢复。自制固件不能用原厂在线 IAP 安装。V003 需要原厂 LinkE 或[单线实验构建](swio.md)。当前不支持 SWIM、SWO 跟踪、RTCK 或任意电平自适应。

要复现上游目标脚本检查，可在 Zephyr 根用 `python apps/multi_probe/tests/upstream_targets.py build-multi-probe-tests/vutility/zephyr/zephyr.exe --tool /path/to/openocd /path/to/scripts`。先在 Linux 上用 `tests/run.py --case vutility` 生成模型。测试用上游 STM32F1 与 SiM3x 原始配置分别走 SWD、JTAG，在 `multi` 与 `linkdap` 下核对 CPU 状态和 64 KiB 哨兵区。命令行可重复 `--tool` 传入其他构建。

## 编写自己的控制程序

下面描述 `mode`，`usb` 使用 [Feature Report ID 2](native.md)。HID Usage Page `0xff31`，Usage `1`，Feature Report ID `1`，**包含 ID 共 16 字节**。先 GET 验证签名和能力，再发 SET，最后 GET 确认序号、错误码和模式。模式编号按表序为 `0=openocd, 1=swd, 2=jtag, 3=rvswd, 4=wch`。`active=0` 表示空闲。能力位为 `1 << 模式编号`。多客户端应协调操作，序号仅用于匹配最近一次 HID 操作。

| 字节偏移 | SET_REPORT | GET_REPORT |
| --- | --- | --- |
| 0–3 | `01 4d 50 01` | `01 4d 50 01` |
| 4 | 命令 `01` 选择模式 | 当前模式 |
| 5 | 目标模式 | 活动协议 |
| 6 | 主机序号，0–255 | 最近一次 HID 请求结果，0 成功、1 忙、2 不支持 |
| 7 | 0 | 回显序号 |
| 8 | 0 | 能力位，完整接线为 `1f` |
| 9–15 | 全 0 | 全 0 |

例如 `01 4d 50 01 01 03 2a 00 00 00 00 00 00 00 00 00` 申请双线 RVSWD，序号 `2a`。长度、签名、命令或保留字段错误时控制请求会被拒绝。CDC 命令最多 47 个可打印 ASCII 字符，支持退格，超长行丢弃到行尾。
