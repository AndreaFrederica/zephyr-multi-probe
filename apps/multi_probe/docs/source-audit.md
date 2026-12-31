# WCH-LinkE 兼容性问题总表

这份清单先从主机调用沿 USB、命令分派、目标操作追到应答，再按影响划分修复批次。行号指固定上游版本，本地定位用函数名，以免补丁改变行号。这里的“原版”指 [WCH OpenOCD 主机源码镜像](https://github.com/cjacker/wch-openocd/tree/2b6802dde74a9560bdfb6eeecb6aff8a13cf8139)，不代表原厂探针固件。[来源、版本和已有验证](protocol.md)另列。未取得原厂 LinkE 固件、Utility GUI 和 McuCompilerDll 的完整源代码，无法穷举它们的内部行为。

**处理结果**　A01 至 A12 已在同一批次修复，涉及探针固件和随包编译的 WCH OpenOCD。表中主机侧改动只适用于应用了 [补丁](../tools/wch-write.patch) 的程序。原厂二进制保持原样。这批代码完成了 9 组源码检查，构建结果和历史联调范围分别列在[验证记录](validation.md)。

## 本轮发现，按影响合并处理

| 编号 | 源码位置与问题 | 影响 | 处理方案 |
| --- | --- | --- | --- |
| A01 | [wlinke.c 52、1266、1929、1956](https://github.com/cjacker/wch-openocd/blob/2b6802dde74a9560bdfb6eeecb6aff8a13cf8139/src/jtag/drivers/wlinke.c#L1929) 用 gIndex 打开设备和收发 DMI，版本、连接、控制和 Flash 却大量固定为设备 0 | Windows DLL 选择非零探针时可能操作其他设备 | 统一所有端点的设备索引。libusb 版本只能打开首个匹配设备，拒绝把非零编号静默当零 |
| A02 | [wlink_init 1955–2042](https://github.com/cjacker/wch-openocd/blob/2b6802dde74a9560bdfb6eeecb6aff8a13cf8139/src/jtag/drivers/wlinke.c#L1955)、wlink_chip、wlink_clean、wlink_speed 未完整检查请求、长度和响应 | 短回复、旧缓冲区或不同目标可被当作附加成功，后续仍进入写入 | 共用收发检查，校验版本、速度、家族和芯片标识。重连失败在写入前返回 |
| A03 | [WriteNonFullPage 1613–1642](https://github.com/cjacker/wch-openocd/blob/2b6802dde74a9560bdfb6eeecb6aff8a13cf8139/src/jtag/drivers/wlinke.c#L1613) 忽略控制应答、数据写入结果与末次实际长度。随包 wlink_flash_command 未判定组 01 的失败状态 | 设置或移除软件断点时可能错误继续，写区被拒后仍上传 | 对命令、数据、最终应答逐段检查，失败立即终止 |
| A04 | [wlink_chip_reset 1407–1430](https://github.com/cjacker/wch-openocd/blob/2b6802dde74a9560bdfb6eeecb6aff8a13cf8139/src/jtag/drivers/wlinke.c#L1407) 忽略 DMI 和复位结果，[ch32vx_write](https://github.com/cjacker/wch-openocd/blob/2b6802dde74a9560bdfb6eeecb6aff8a13cf8139/src/flash/nor/wchriscv.c#L180) 仍递增写入计数 | 文件已传完，目标复位失败仍显示成功 | 向调用端返回失败，区分写入与复位，避免盲目重写 |
| A05 | [wch.c 的 control 和 CMD_SPEED](../src/wch/wch.c) 使用可变 family，[rvdm_attach](../src/wch/rvdm.c) 没有排除 0、全 1 和无法映射的 ID | 未知目标可能借用调速参数或默认 V30x 家族号，甚至先被停核 | 先确认 ID 再停核，从芯片读取结果计算家族。未收录型号保留通用 DTM 通路 |
| A06 | [chip_info、read_obr、wch_task](../src/wch/wch.c) 依赖附加时的 ID，读取前缺少同一目标检查。组 11 还忽略家族参数 | 换目标后可能将原 ID 拼入另一颗芯片的信息，或继续旧地址的读操作 | 读标识、查询、启动和继续读取时核对目标，对不匹配的家族报错 |
| A07 | [rvdm_halt、rvdm_resume、rvdm_reset](../src/wch/rvdm.c) 未检查请求位写入或清理结果 | 旧的状态位可能掩盖失败，目标还可能保留请求位 | 检查请求、状态和清理三步。失败也尽力撤销请求 |
| A08 | [adapter.c](../src/wch/adapter.c) 接受 DMI 操作 3，[wch.c](../src/wch/wch.c) 默认返回成功。对照 [wlink 的 0、1、2](https://github.com/ch32-rs/wlink/blob/329e606b8315d449b6d185d913076cabeabc1bc6/src/commands/mod.rs#L369) 和 [本地 DTM](../src/rv_dtm.c) | 混淆保留操作与 BUSY 状态，NOP 和错误没有区分 | 仅保留 NOP、读、写，非法请求不占用端口，底层防止误报 |
| A09 | [adapter.c](../src/wch/adapter.c) 只在编译 SWIO 时验证速度。普通双线版本对任意值都返回成功 | 主机误以为速度已设置，原设置可能变为高速 | 统一支持 1、2、3 和 ff。测得线速另算 |
| A10 | [WCH wlink_rstout 1778](https://github.com/cjacker/wch-openocd/blob/2b6802dde74a9560bdfb6eeecb6aff8a13cf8139/src/jtag/drivers/wlinke.c#L1778) 发送单字节选择器，旧固件只识别 [wlink SetRSTPin](https://github.com/ch32-rs/wlink/blob/329e606b8315d449b6d185d913076cabeabc1bc6/src/commands/control.rs#L283) 的 0e 包装 | 原版主机复位引脚命令失败 | 同时受理两种格式，短格式成功返回 00，包装格式保留 0e。高电平请求按开漏释放，禁止推挽顶电平。此项在列总表前已开始修改 |
| A11 | [wlink_init 2019、2302](https://github.com/cjacker/wch-openocd/blob/2b6802dde74a9560bdfb6eeecb6aff8a13cf8139/src/jtag/drivers/wlinke.c#L2302) 先附加再切换电源，[USB 仲裁](../src/usb.c) 只允许空闲时操作 | 未供电时不能附加，已附加时供电命令被拒绝 | 随包主机在选择目标前处理独立的供电和 RST 命令。保留固件忙状态、无硬件拒绝和掉线断电 |
| A12 | [wlink_sdi 1828–1842、2314–2317](https://github.com/cjacker/wch-openocd/blob/2b6802dde74a9560bdfb6eeecb6aff8a13cf8139/src/jtag/drivers/wlinke.c#L1828) 把 00 一律显示为开启，随后固定退出 1。[wlink](https://github.com/ch32-rs/wlink/blob/329e606b8315d449b6d185d913076cabeabc1bc6/src/commands/control.rs#L266) 约定 00 为成功 | 关闭后日志反向，脚本把成功当失败 | 随包主机按请求解释 00，关闭兼容 0a，错误向上传递。保留探针原有返回约定 |

## 各项修复如何复核

以下检查使用固定的公开源文件与内存模型。主机用例在 [wch_openocd.c](../tests/wch_openocd.c)，探针用例在 [probe_sources.c](../tests/probe_sources.c)。可以用[统一入口](../tests/compare_sources.py)同时指定 `--all-sources` 和 `--image` 一起运行。[复现说明](protocol.md)列出了依赖与示例。

| 问题 | 测试入口 | 本轮通过条件 |
| --- | --- | --- |
| A01、A02 | 主机 `check_host_controls`、`pWriteData`、`pReadData` | 编号 3 的传输保持同一编号。版本短包、错误时钟、重连返回异常或芯片 ID 变化均返回失败 |
| A03、A04 | 主机 `check_host_controls`、`check_software_breakpoints`、`check_transfers` | 拒绝的写区和短断点应答不能触发后续写入。已写完但复位失败时向上报错且不递增写入计数 |
| A05、A08、A09 | 探针 `check_discovery`、`check_nop_and_status` | 四种无效 ID 均不触发停核。无效速度与 DMI 保留操作不占口。带非零数据的 NOP 不改寄存器 |
| A06、A07 | 探针 `check_live_target` | V303 切至 V307 后中止读回，拒绝旧查询。模拟停核、恢复、复位或清理写失败时返回失败 |
| A10 | 探针 `check_rstout` | 原版主机选择器和带 0e 的格式均可用。释放后端口空闲。缺少引脚和截断请求不会占口 |
| A11、A12 | 主机 `check_host_controls` 和 [初始化顺序](../tools/wch-write.patch) | 核对独立供电及复位的请求和应答，静态检查它们在附加之前。关闭 SDI 接受 00 或 0a，开启时拒绝 0a |

**边界**　A06 中的芯片 ID 是型号标识，无法区分两颗返回相同 ID 的芯片。安装工具会另核对 UID。A11 在此只核对调用顺序和返回值，未实测电源电压或复位波形。主机侧的异常应答用例使用模拟传输，不能证明原厂 DLL 的多设备枚举或选取行为。

## 覆盖范围和不能直接照搬的行为

| 路径 | 源码依据 | 当前处理与剩余限制 |
| --- | --- | --- |
| 01、02、03、0a | WCH wlink_ready_write、WriteNonFullPage，wlink operations.rs，V307 cmd_parser.c 90–157 | V307 把 0a 也按至少 11 字节解析，把 02 0b 当结束。WCH 使用 8 字节短写头，02 0b 仍是开始写入。本项目按主机调用处理。02 03 只比较，02 04 才写并校验，独立 F11 语义来自已有 Utility 联调 |
| 02 0c、EP82 | wlink 的 chunk.reverse、ch32rv 的 buf.swap | 已按完整 32 位字反序，尾部保留地址顺序。V3.8 的 512 字节协议没有作为当前兼容版本公布 |
| 06、0d、0e | WCH wlnik_protect_check、wlink_flash_protect、wlink_disabledebug、wlink_code_erase | 支持查询保护和分区。未实现改保护、改分区、特殊擦除、关闭调试等操作。不能用固定成功应答冒充支持 |
| 08 | WCH DMI_OP、Bluepill main.c 295、V307 handle_group_08 | WCH 每次收发一条 9 字节记录。Bluepill 可合并 7 条。没有证据要求自动执行填充区。V307 的非读分支会把 NOP 送到写路径。保留单请求 |
| 0b、0c、0d、11 | WCH 复位、时钟、附加和读标识，V307 及 Bluepill 处理函数 | 复位 01 运行、02/03 停核，RST 引脚另走 0d。Bluepill 会在读 ID 失败后填默认值并对未知命令回成功，家族映射也与 WCH 不同。V307 的 0d 扩展与顶层 fe 占位不作为规范 |
| ff、CMSIS-DAP、CDC、HID | [usb.c](../src/usb.c)、[management.c](../src/management.c)、[linkdap.c](../src/wch/linkdap.c) | RV 与 DAP 的切换端点不同。管理 CDC 和 HID Feature 共用空闲检查。四线 `-full` 可另选 Vivado 身份，串口和 JTAG 等取决于板级资源。ARM 私有下载支持 F10x/F20x 的已识别目标 |
| 通用 OpenOCD | [dap.c](../src/dap.c)、[rv_dtm.c](../src/rv_dtm.c)、[family.h](../src/wch/family.h) | SWD、物理 JTAG 和 RVSWD 经不同通路，仍需要相应引脚、目标脚本和 Flash 驱动。可调试不等于可用原厂私有算法烧录 |
| LinkE 升级 | [linke_iap.py](../tools/linke_iap.py)、wlink-iap、ch32rv | 只允许已核实的原厂镜像走原厂升级流程。[独立的自恢复通路](rollback.md)从新版 LinkE 返回原厂，另见[主机](../tools/linke_restore.py)和[RAM 程序](../src/restore/transfer.c)。没有向实物写入。 |

完整原厂工具的兼容性仍需要来自对应版本的源码或独立实物验收。此处仅把已有证据能支持的结论写进表格。
