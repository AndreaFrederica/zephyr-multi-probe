# CH32V003 单线调试（实验）

**已有原厂 WCH-LinkE 时可保留原厂固件。** 要把 V303 板或第二支 LinkE 改成可切换 USB 身份的单线探针，才需要下面的实验构建。这里的 CH32V003 是外接目标。它使用 PD1 单线调试，不能直接套用 V303 的双线时序。

## 接线与构建

| 探针端 | V003 端 | USB |
| --- | --- | --- |
| 原厂 LinkE 的 SWDIO，或 `linke-swio` 的 PA13 | PD1 / SWIO | 探针自身 USB |
| `303-swio` 的 PA0 | PD1 / SWIO | V303 自身 PA11 / PA12 的 USB FS 数据线 |
| GND | GND | 共地 |

先断电接线。使用 3.3 V 目标，短线，数据线外接上拉到目标的 3.3 V。单线调试不接 SWCLK，不能通过单向缓冲器。不要接 5 V 或并联电源，外部供电时断开探针的供电输出线。LinkE 预设带供电控制，固件启动时关断，仍需避免上电暂态。不要在接有 PD1 的情况下把端口切到会主动驱动引脚的其他协议。目标如果通过选项字节禁用了单线调试，普通连接会失败，本项目不会自动解除保护或恢复选项字节。

在已配置 SDK 和 west 的本项目根目录执行。两种构建都从 `0x08000000` 启动，`linke-swio` 写到本体会覆盖原厂引导区。先读[安装与恢复](linke.md)。

~~~sh
python apps/multi_probe/tools/build.py 303-swio linke-swio --output build-swio-images
~~~

`Multi-Probe-experimental.zip` 单独提供两份实验预设，`--all` 只导出标准预设。只需要 V20x、V30x、V317 等双线芯片时建议用标准 `-native` 或 `-full`，无需选线。SWIO 后端要求单端口、GPIOA 直连、144 MHz、定时器周期至少 500 µs。其他 MCU 需要根据其 GPIO 和计时器实现收发函数，不能只改引脚后沿用时序常量。

## 在同一份固件中切换单线和双线

`303-swio` 和 `linke-swio` 同时编入两套收发代码，复位默认单线。在管理请求和调试会话都空闲时，选择 `swio` 或 `rvswd`。先让下游断电并断开信号线，切换后核对选择，再按对应接法连接和上电。双线目标要接数据和时钟，用 V303 作探针时为 PA0 / PA1，LinkE 为 PA13 / PA14。不要在同一数据线上并联两颗目标。

~~~powershell
python tools/probe_ctl.py wire
python tools/probe_ctl.py wire rvswd
python tools/probe_ctl.py --port auto wire swio
~~~

第一条通过 HID 查询。第二条选择双线，第三条通过管理 CDC 选回单线。也可在管理串口直接发送 `wire`、`wire swio`、`wire rvswd`，每行以回车或换行结束。原厂 LinkE 和标准预设没有这个命令。`wire` 选物理收发方式，`usb` 选电脑看到的设备身份，`mode` 限制可用调试协议。切换 USB 身份会保留物理接线选择，复位后回到单线。WCH 主机的测速或查询命令不会改变选线，也不会在接入失败后自动尝试另一种接法。该选择作用于 `wch-native` 和 `multi` 中的 RISC-V 通路，不修改普通 ARM SWD 或硬件 JTAG。

HID Feature ID 3 与 ID 1、2 一样使用 16 字节。SET 为 `03 4d 50 01 01 <选线> <序号>` 加九个零。GET 为 `03 4d 50 01 <选线> <忙> <结果> <序号> 03` 加七个零。选线 0 表示 SWIO，1 表示 RVSWD。结果 0 表示成功，1 表示忙，2 表示不支持。脚本会检查报文头、序号、能力和回读值。端口正在使用、命令正在处理或等待 USB 重枚举时，固件拒绝改变接线选择。

## 使用主机工具

以下命令在 Windows 工具包根目录运行。`--check` 只检查配置。`--inspect` 会连接目标，短暂停核，读取 ID 和 PC 后请求恢复。先退出占用探针的其他工具。上游 OpenOCD 通过附带的主机桥访问原厂 RV 或 `wch-native`，这里不需要替换 WCH 驱动。

~~~powershell
python tools/probe_openocd.py --wch-link --target ch32 --check
python tools/probe_openocd.py --wch-link --target ch32 --inspect
python tools/probe_openocd.py --wch-link --target ch32
~~~

**断点也会改写 Flash。** WCH OpenOCD 在 V003 上会将硬件断点改为软件断点，加载符号后同样如此。退出前应清除断点，等程序恢复原指令。原版 Linux Studio 3.0 调试模型时，分别在 `0x08000008` 和 `0x08000004` 插入和移除了 4 字节的 EBREAK 和 2 字节的 C.EBREAK。两次在断点停住、单步并退出后，均复核了整个模拟 Flash 和 16 KiB 外的守卫区。原始驱动计算地址的细节及复现见[协议源码对照](protocol.md)。

Studio 选择准确的型号和 `1-wire serial`，安装该系列 SDK。下表中的 ID 是测试用例，芯片修订位可以变化。工程模板写入 `Mcu Type=CH32V00x` 与 `DebugInterfaceMode=0`。下载用的 ELF 需要 RV32E ABI，例如 `-march=rv32ec -mabi=ilp32e`，`objcopy` 生成的 BIN 上限为 16 KiB。提供 `--add-download` 会额外生成有擦除操作的独立工程，打开前请确认目标和备份。

| Studio 型号 | 示例 ID |
| --- | --- |
| CH32V003F4P6 | `0x00300500` |
| CH32V003F4U6 | `0x00310510` |
| CH32V003A4M6 | `0x00320520` |
| CH32V003J4M6 | `0x003305f0` |

~~~powershell
python tools/mrs_workspace.py --mrs "C:/MounRiver" --target ch32 --mcu CH32V003F4P6 --elf path/to/app.elf --output v003-work --add-download
~~~

## 直接和 WCH 源码核对

源码版本固定在 [openwch/ch32v003 4e1b7437](https://github.com/openwch/ch32v003/tree/4e1b7437ada5d3ae8831a6f4b811a6320e4e23c7)。其中的 [F103 单线编程示例](https://github.com/openwch/ch32v003/tree/4e1b7437ada5d3ae8831a6f4b811a6320e4e23c7/CH32V003_1Line_Base_on_CH32F103) 给出了探针端实现。它和量产 LinkE 固件的关系无法从该仓库确认。

- [核对脚本](../tests/check_swio_sources.py) 校验四份文件的 SHA-256，直接编译 `singleline.c` 的 `DWordTransm`、`DWordRecv` 和 `SingleLineDebugIint`。用内存记录其发送和采样请求，与 [swio_frame.h](../src/wch/swio_frame.h) 比较全部 128 个 DMI 地址、9,216 帧以及初始化次序。不会把 WCH 的源码复制进探针。
- [QingKe V2 调试手册](https://github.com/openwch/ch32v003/blob/4e1b7437ada5d3ae8831a6f4b811a6320e4e23c7/RISC-V%20QingKeV2%20Microprocessor%20Debug%20Manual.pdf) 第 2.1 至 2.4 节给出正常模式的脉宽。1T 为 125 ns，发 1 时低电平介于 1T 和 4T，发 0 时介于 6T 和 64T，高电平介于 1T 和 16T，帧间停止至少 18T。[swio.c](../src/wch/swio.c) 以开漏方式拉低和释放线路，锁中断的范围限于单帧和短暂的寄存器操作。速度选项只改变高电平间隔。
- 接入时先空闲 5 ms、拉低 20 ms，再依次向 `0x7e` 和 `0x7d` 写 `0x5aa50400`，要求 `0x7c` 读回 `0x00010403`。写帧本身没有 ACK。固件检查 `0x7f`、[DBGMCU_GetCHIPID](https://github.com/openwch/ch32v003/blob/4e1b7437ada5d3ae8831a6f4b811a6320e4e23c7/EVT/EXAM/SRC/Peripheral/src/ch32v00x_dbgmcu.c#L108-L115) 的 `0x1ffff7c4`、容量和保护状态。主机的 `0d 03` 触发重新识别，家族号为 `09`。
- [官方 FLASH_ROM_WRITE](https://github.com/openwch/ch32v003/blob/4e1b7437ada5d3ae8831a6f4b811a6320e4e23c7/EVT/EXAM/SRC/Peripheral/src/ch32v00x_flash.c#L1031-L1063) 对每个 64 字节页做 16 次 BUFLOAD。[固件 Flash 驱动](../src/wch/wch_flash.c) 采用同样的装载顺序。主机协议每 1 KiB 或结尾应答。一次 620 字节的示例在 `load.elf` 中补为 768 字节，原版 OpenOCD 继续补至 1,024 字节。三者的粒度各不相同。

## 复现和限制

以下命令在 Zephyr 根运行，第一条需要 GCC 和上面的固定版本源码，第二条需要 Linux native_sim 和上游 OpenOCD，第三条需要 Python 的 Unicorn、pyelftools 和刚才的两个固件构建。

~~~sh
python apps/multi_probe/tests/check_swio_sources.py path/to/ch32v003
python apps/multi_probe/tests/run.py --case vswio --openocd path/to/openocd
python apps/multi_probe/tests/test_swio_elf.py --linke build-multi-probe/linke-swio/zephyr/zephyr.elf --v303 build-multi-probe/303-swio/zephyr/zephyr.elf
~~~

早期构建在 Windows 和 Linux 均核对了官方源码、两版 OpenOCD 的 48 种单线分包组合及主机工具。另直接编译两套完整 `wlink_write` 函数，用 64 个用例核对 1 KiB 传输尾部、声明长度、应答和邻接数据。随包 WCH 驱动把四种 V003 的 bank 限制到 16 KiB，详见[源码对照](protocol.md)。独立脉冲模型覆盖 36,492 帧，包括断线、卡低、超时、保护、越界、换片、跨页断点、页失败与恢复。两个实际编译的 ELF 在 Unicorn 中检查 GPIO、三档时序分支、回卷、出错后高阻、HID ID 3、CDC、无效参数和忙时拒绝。单个模拟探针可在 V003、V303、V205、V003 之间来回切换，按 64 或 256 字节处理各自的 Flash 页。两版 Studio OpenOCD 在模型上完成四种 ID 的检查、下载与复位，另测完整 16 KiB 并核对边界后的哨兵字节。见[验证记录](validation.md)。

**还需要实物验收。** 测试模型没有测量 PA0 或 PA13 的真实脉宽、总线上拉、电容、目标复位行为或 USB 驱动绑定。应先在 3.3 V 供电、短线直连条件下用逻辑分析仪核对时序和连续读 ID，再用可恢复的测试目标验证下载。
