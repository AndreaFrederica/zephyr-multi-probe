# WCH-LinkE 协议源码对照

能直接校对的有 WCH OpenOCD 主机驱动、开源主机库、Multi-Probe 的固件上游和 WCH 官方 MCU 外设库。**未找到原厂 WCH-LinkE 固件、WCH-LinkUtility 界面或 McuCompilerDll 的完整源码。** Studio 的扩展是安装包里可读的 JavaScript 构建产物。它能说明用户选项如何传入 DLL，不能说明 DLL 内部实现。下面分开列出各层证据。

先读[问题总表和剩余限制](source-audit.md)。本次沿主机请求、探针入口、目标操作和应答检查了 14 组命令。下文“如何复查”提供一次生成完整源码页的命令。

## 源码从哪里来

| 层 | 可复查的输入 | 适用范围 |
| --- | --- | --- |
| 随包编译的 WCH OpenOCD | [cjacker/wch-openocd 2b6802d](https://github.com/cjacker/wch-openocd/tree/2b6802dde74a9560bdfb6eeecb6aff8a13cf8139) | README 标为 2024-11-26。`wlinke.c`、`wchriscv.c`、`wcharm.c`、`wch_riscv.c`、`wch_riscv-013.c` 与源码归档在统一 CRLF 后逐字节相同。编译时另应用 [写入修补](../tools/wch-write.patch) 和 [传输适配](../tools/build_wch_openocd.sh) |
| WCH 官方发布 | [openwch/openocd_wch e39efea](https://github.com/openwch/openocd_wch/tree/e39efea3b937f4f195bc27b5c08ba75c6123f44a) | 发布树没有上述驱动源码。README 给出了获取构建源码的联系方式。不能据此认定公开镜像对应 Studio 当前每个二进制版本 |
| 更新的分支 | [treideme 4671ea2](https://github.com/treideme/openocd-hacks/commit/4671ea2ceb6862ea8850c7b7545d698a5a123081)、[hathach 4c9931a](https://github.com/hathach/openocd/commit/4c9931aa8b03124420ab6d7352522730116a3b36) | 前者移植 2024 年 WCH 变动，后者新增多个家族并更换部分算法。较新分支用于核对主机行为和选取对应例程 |
| 兼容固件起点 | [nlhans/hybridlink 88f7e3a](https://github.com/nlhans/hybridlink/tree/88f7e3a35534bf291ae7ff8b412c050c7e1ae1c6/app) | 双线引擎及 Flash 操作沿用 MIT 授权。见[衍生文件列表](../src/wch/README.md)。Zephyr USB、管理 CDC/HID、LinkDAP 和端口仲裁在本应用内实现 |
| 独立主机实现 | [ch32-rs/wlink 329e606](https://github.com/ch32-rs/wlink/tree/329e606b8315d449b6d185d913076cabeabc1bc6/src)、[probe-rs ded8603](https://github.com/probe-rs/probe-rs/tree/ded8603d8b89da4362a39d34112dc0f7978bb058/probe-rs/src/probe/wlink)、[minichlink b199fa5](https://github.com/cnlohr/ch32fun/blob/b199fa5163743c5fdc7105207fcb2e3ec694a434/minichlink/pgm-wch-linke.c) | 可交叉核对版本、端点、命令号和 DMI 字节序。各主机支持的芯片列表不同 |

## 从主机调用追到固件

| 主机源码位置 | 调用约定和实际差异 | 本项目处理 |
| --- | --- | --- |
| [wlink_init](https://github.com/cjacker/wch-openocd/blob/2b6802dde74a9560bdfb6eeecb6aff8a13cf8139/src/jtag/drivers/wlinke.c#L1889-L2025) | EP01 发 `81 0d 01 01` 查版本，`0d 02` 才附加芯片。附加返回家族和大端芯片 ID。原版可在附加前发 `0d ee 02` | [usb.c](../src/usb.c) 处理兼容身份的版本和切换。[adapter.c](../src/wch/adapter.c) 在查版本或预设速度时不占目标口。双线确认会核对实际芯片 |
| [switch_from_rv_to_dap / switch_from_dap_to_rv](https://github.com/ch32-rs/wlink/blob/329e606b8315d449b6d185d913076cabeabc1bc6/src/probe.rs#L255-L287) | RV 从 EP01 发 `81 ff 01 41`，DAP 从 EP02 发 `81 ff 01 52` | [usb.c](../src/usb.c) 在空闲时请求切换，[management.c](../src/management.c) 同时提供管理 CDC 和 HID。切换会重新枚举 |
| [DMI_OP](https://github.com/cjacker/wch-openocd/blob/2b6802dde74a9560bdfb6eeecb6aff8a13cf8139/src/jtag/drivers/wlinke.c#L1240-L1278)、[DmiOp](https://github.com/probe-rs/probe-rs/blob/ded8603d8b89da4362a39d34112dc0f7978bb058/probe-rs/src/probe/wlink/commands.rs#L224-L293) | `81 08 06` 后为寄存器、32 位大端数据、操作码，回复末字节为 DMI 状态 | [wch.c](../src/wch/wch.c) 的 `dmi` 经 [rvdm.c](../src/wch/rvdm.c) 调 [rvswd.c](../src/wch/rvswd.c)。[rv_dtm.c](../src/rv_dtm.c) 为上游 OpenOCD 提供另一条双线通路 |
| [wlink_speed](https://github.com/cjacker/wch-openocd/blob/2b6802dde74a9560bdfb6eeecb6aff8a13cf8139/src/jtag/drivers/wlinke.c#L2436-L2471) | 6000、4000、400 kHz 对应 1、2、3，`dbgtool` 分支改发 `ff`，期望 `82 0c 01 01` | [linkdap.c](../src/wch/linkdap.c) 的 `linkdap_command` 现把 `ff` 当作默认高速，只接受 1、2、3、ff。实际 GPIO 速率受主控限制 |
| [wlink_ready_write / wlink_fastprogram](https://github.com/cjacker/wch-openocd/blob/2b6802dde74a9560bdfb6eeecb6aff8a13cf8139/src/jtag/drivers/wlinke.c#L1477-L1612)、[ch32vx_write](https://github.com/cjacker/wch-openocd/blob/2b6802dde74a9560bdfb6eeecb6aff8a13cf8139/src/flash/nor/wchriscv.c#L136-L186) | `02 06`、`01` 大端地址和长度、`02 05`、上传例程、`02 07` 或 `02 0b`。双线每 4 KiB、V003 每 1 KiB 及最后一批取回 EP82 状态 | [wch_flash.c](../src/wch/wch_flash.c) 内部实现页操作，丢弃上传的代码。收到实际编程数据才打开写会话。独立校验不擦除。尾页只更新声明区域 |
| [wch_riscv_add_breakpoint](https://github.com/cjacker/wch-openocd/blob/2b6802dde74a9560bdfb6eeecb6aff8a13cf8139/src/target/wch_riscv.c#L494-L527) → [write_flash_data](https://github.com/cjacker/wch-openocd/blob/2b6802dde74a9560bdfb6eeecb6aff8a13cf8139/src/target/wch_riscv-013.c#L304-L311) → [WriteNonFullPage](https://github.com/cjacker/wch-openocd/blob/2b6802dde74a9560bdfb6eeecb6aff8a13cf8139/src/jtag/drivers/wlinke.c#L1613-L1642) | 指定硬件断点后，服务器仍可能改为软件断点。`81 0a 05` 加大端地址和长度，EP02 发送 2 或 4 字节，EP82 成功为 `41 01 01 02` | [wch_flash.c](../src/wch/wch_flash.c) 仅在停核、芯片相符、无保护等条件满足时替换或恢复 EBREAK。支持跨页。退出前清除断点。只加载符号也可能写 Flash |
| [wcharm.c 的 ch32x_write_block](https://github.com/cjacker/wch-openocd/blob/2b6802dde74a9560bdfb6eeecb6aff8a13cf8139/src/flash/nor/wcharm.c#L545-L648) | ARM OpenOCD 通过 SWD 在目标 SRAM 运行代码。Utility 的私有批量下载使用另一对端点 | ARM CMSIS-DAP 走 `01/81`，LinkDAP 私有命令走 `02/83`。[arm_loader.c](../tests/arm_loader.c) 仅供 native_sim 下的可选 Cortex-M3 测试，不链接进板上固件 |

## 为什么旧版写入正确，OpenOCD 校验却读到零

从新版 OpenOCD 的 [riscv013_write_progbuf](https://github.com/hathach/openocd/blob/4c9931aa8b03124420ab6d7352522730116a3b36/src/target/riscv/riscv-013.c#L5421-L5457) 对到 [rvdm_mem_stream32](../src/wch/rvdm.c) 就能定位。OpenOCD 给调试模块的每条指令做缓存。如果槽位和指令都与缓存相同，就跳过 DMI 写入。具体到第 3 条指令，双方的用途不同。

| DMI 地址 | OpenOCD 读内存 | 探针在 V4 写 Flash 时借用 |
| --- | --- | --- |
| `0x20` | `lw s1,0(s0)` | `sw s1,0(s0)` |
| `0x21` | `addi s0,s0,4` | `addi s0,s0,4` |
| `0x22` | `ebreak`，编码 `0x00100073` | `lui s1,…`，开始轮询 Flash 状态 |

旧流程只恢复了 `s0/s1`。OpenOCD 以为 `0x22` 中仍是 `ebreak`，实际继续执行了轮询，`s1` 变成忙位清零后的值。V303、V317 模型的独立 Flash 快照已经含有正确数据，`dump_image` 却读回了 620 字节零。V205 逐字使用 `BUFLOAD`，没有覆盖第 3 个槽，作为对照一直能读到正确数据。

现在 [rvdm_begin/end](../src/wch/rvdm.c) 为读写、查询、断点和 Flash 编程共用一套保存与恢复逻辑。先排除自动执行和正在执行的抽象命令，再保存寄存器及 `DATA0`。按实际用量保留 2 或 7 个指令槽。普通复位保持 `dmactive`，仅在调试模块不可读或卡忙时才尝试重启它。[写入引擎](../src/wch/wch_flash.c) 在送出末次状态之前恢复现场并重新上锁。恢复失败返回错误，发现芯片 ID 改变时放弃旧现场。

[复位函数](https://github.com/hathach/openocd/blob/4c9931aa8b03124420ab6d7352522730116a3b36/src/jtag/drivers/wlinke.c#L1376-L1511) 和 [命令注册](https://github.com/hathach/openocd/blob/4c9931aa8b03124420ab6d7352522730116a3b36/src/jtag/drivers/wlinke.c#L2404-L2415) 也可直接核对。`0b 01 01` 请求复位运行，`0b 01 02` 在编程后停核供校验，`0b 01 03` 是 `wlink_reset_halt` 所用的复位停核。主机发出的 DMI 访问仍然直接下传。

[主机测试](../tests/test_wch_openocd.py) 直接提取并编译缓存写入和失效函数，用 [C 用例](../tests/wch_openocd.c) 复现 `0x22` 命中缓存而不重写。同一份未改动的 Linux OpenOCD 在修复后对 V303、V317 和 V205 都读回了与输入一致的 620 字节。完整记录见 [验证范围](validation.md) 的 `hathach.txt`。

## 为什么写入和校验通过，读回的每四个字节却是反的

[`wlink::ProbeSession::read_memory`](https://github.com/ch32-rs/wlink/blob/329e606b8315d449b6d185d913076cabeabc1bc6/src/operations.rs#L363-L384) 和 [`ch32rv::read_mem`](https://github.com/ch32-riscv-ug/ch32rv/blob/687291412dcbd1a3d6349f7feaa096c29d9b37f1/crates/wchlink/src/probe.rs#L912-L965) 都会对收到的每个完整 32 位字执行 `reverse()`。从 [`hybridlink` 的读取实现](https://github.com/nlhans/hybridlink/blob/88f7e3a35534bf291ae7ff8b412c050c7e1ae1c6/app/wch.c) 移植过来的发送端原来直接交付地址递增的数据。最早的自测也沿用了这个假设。

以 V303 模型里从 `0x08000000` 开始的四个字节为例。主机先用 `81 03 08` 指定地址和长度，再用 `81 02 01 0c` 启动 EP82 批量读。

| 位置 | 修复前 | 修复后 |
| --- | --- | --- |
| 独立读取模型的 Flash | `0B 30 55 7A` | `0B 30 55 7A` |
| EP82 的数据 | `0B 30 55 7A` | `7A 55 30 0B` |
| `wlink` 返回给调用者的内容 | `7A 55 30 0B` | `0B 30 55 7A` |

[`wch_task`](../src/wch/wch.c) 从请求起点开始分组，每四字节反转一次。WCH-LinkUtility 3.4 在同一地址读取 16 字节，修复前后都提示成功。只有修复后的显示与输入文件相同，见[原厂工具的两次显示](native.md)。64 字节分包不会截断一个完整组。非标准长度留下的最后一至三字节按地址顺序返回，这是本应用的处理策略。常用主机先将长度补到 4 的倍数。这个规则只适用于 `02 0c` 的读数据，上传程序、逐页校验、EP82 状态和 `08` DMI 的格式各自独立。

[读回测试](../tests/check_read_sources.py) 从固定版本中提取两个 Rust 方法并编译，对接本项目的 [C 固件](../tests/wch_read.c)。每个方法 204 例，覆盖两种基址、六个起点、17 个长度，包括非对齐、跨包和越过 16 KiB 边界。还可用 [完整会话测试](../tests/test_wlink_model.py) 运行原版 `wlink` 的探测、附加、写入、读回、复位和分离。仅用 [测试后端](../tests/wlink_model.rs) 接 Zephyr 回环总线。测试同时从模型直接取 480 KiB 的快照，避免用同一个驱动自证写入正确。

## 同一个 USB 包里能发几条 DMI

- WCH OpenOCD [`DMI_OP`](https://github.com/cjacker/wch-openocd/blob/2b6802dde74a9560bdfb6eeecb6aff8a13cf8139/src/jtag/drivers/wlinke.c#L1240-L1285) 定义长度为 9 的发送和接收缓冲区，先写 9 字节，再读 9 字节。另一份 [CH32V307 探针 `handle_group_08`](https://github.com/alwaysmy/CH32V_WCH_LINKE_RE/blob/acef6603332bab626d5b76f853da632d431e1607/User/cmd_parser.c#L237-L275) 也取一个寄存器，返回一条 9 字节应答。
- [Bluepill 的 `wchlink_handle_packet`](https://github.com/xenpac/Bluepill-WCHlink-clone/blob/2560c3b9f1b490ec1960826210e891ade7f4af2c/main.c#L259-L308) 每次将位置前移 9 字节，在 64 字节内可合并 7 条。它的 `exec_dmi_cmd_08` 将状态固定为 0。这个实现不能证明原厂要求合包，也不能据此忽略真实的忙或失败应答。
- 本项目 [`wch_command`](../src/wch/adapter.c) 检查首帧的有效载荷长度为 6，再把声明的 9 字节交给 [`dmi`](../src/wch/wch.c)，回复实际操作状态。尾部不会作为额外的寄存器写入执行。发送多条请求的第三方主机需逐条收发。这两套探针的外部源文件仅供下方单项检查按需获取，未打入交付包。

### 编译三套探针的命令处理函数

[独立检查](../tests/check_probe_sources.py)可以直接对照探针端。只需 Python 3.10 以上和 GCC。以下命令单独获取 3 个项目里的 4 个源文件，包含前面用到的 `wlinke.c`。每份文件都固定提交和 SHA-256。再次运行可去掉 `--fetch`。本项与下面的 38 文件检查独立。

~~~sh
python -B apps/multi_probe/tests/check_probe_sources.py --fetch --cache build-probe-tools/probe-source-cache --view build-probe-tools/probe-view.html
~~~

在浏览器打开生成的 `probe-view.html` 即可逐步查看三套探针的原函数和 WCH OpenOCD 的调用位置。要只看源码，加 `--view-only`，免装编译器。要只跑测试，省略 `--view` 及文件名。生成器不会覆盖内容不同的已有页面。两份第三方工程未见独立的再分发许可文件，工具包提供生成脚本，页面只在本机生成。

[测试程序](../tests/probe_sources.c)用实际 `DMI_OP` 分别调用三条解析路径。Multi-Probe 经过 `adapter.c → wch.c → rvdm.c`，另两套直接编译原解析函数，底层读写接内存寄存器。三者均完成 128 个地址的读取和 4 个 `DATA0` 值的写入、读回。再用 1 至 7 条合包分别验证响应数量。本地固件还验证了尾随写入不执行、读失败上报。测试不会访问物理 USB。

**空操作和目标错误。** [V307 的分派](https://github.com/alwaysmy/CH32V_WCH_LINKE_RE/blob/acef6603332bab626d5b76f853da632d431e1607/User/cmd_parser.c#L253-L274) 把非读请求都送给写函数。[Bluepill](https://github.com/xenpac/Bluepill-WCHlink-clone/blob/2560c3b9f1b490ec1960826210e891ade7f4af2c/main.c#L259-L280) 与 [Multi-Probe](../src/wch/wch.c) 只在操作码为 2 时写。把 `DATA0` 初始化为 `0x11223344`，传入操作码 0 和数据 `0x50607080`，只有 V307 参考代码会调用写函数。这个用例显式调用主机函数构造空操作，不能据此断定某个版本的原厂工具会发出它。

[WCH 的 DMI_OP](https://github.com/cjacker/wch-openocd/blob/2b6802dde74a9560bdfb6eeecb6aff8a13cf8139/src/jtag/drivers/wlinke.c#L1271-L1295) 在 USB 收发完成后返回 true，另用 `oOP` 传递第 9 字节的目标状态。测试给 V307 重试函数的替身注入状态 3，给 Multi-Probe 的双线模型注入状态 2。四次失败的读写都保留寄存器原值，主机均返回 true 并给出对应的非零状态。Bluepill 的该函数将状态固定为成功，未作错误注入。

**F11 为什么必须单独处理。** 在 `alwaysmy` 的 [`handle_group_02`](https://github.com/alwaysmy/CH32V_WCH_LINKE_RE/blob/acef6603332bab626d5b76f853da632d431e1607/User/cmd_parser.c#L110-L154) 中，`02 03` 和 `02 04` 都进入 [`flash_prog_begin_write`](https://github.com/alwaysmy/CH32V_WCH_LINKE_RE/blob/acef6603332bab626d5b76f853da632d431e1607/User/flash_prog.c#L463-L475)。未整片擦除时，编译后的 [`flash_prog_commit_page`](https://github.com/alwaysmy/CH32V_WCH_LINKE_RE/blob/acef6603332bab626d5b76f853da632d431e1607/User/flash_prog.c#L241-L273) 对两者都请求解锁、页擦除、编程和校验。这里只记录传给 RAM 例程的操作位，没有执行第三方例程。

原厂 Utility 3.4 按 F11 发送 `02 03`。Multi-Probe 在 [`program`](../src/wch/wch.c) 选 `WCH_COMPARE`，`02 04` 才选 `WCH_WRITE_VERIFY`。在同一个 V303 模拟页上改错第 256 个字节，前者返回 `41 01 01 05` 且原数据不变，后者才写入并返回 `41 01 01 04`。这也是不能直接把第三方实现当作原厂协议规范的原因。

## 从 V003 的源码断点看地址怎么传

1. 在 WCH 的 [wch_riscv_add_breakpoint](https://github.com/cjacker/wch-openocd/blob/2b6802dde74a9560bdfb6eeecb6aff8a13cf8139/src/target/wch_riscv.c#L510-L527) 中，`riscvchip == 9` 会把断点类型改成 `BKPT_SOFT`。
2. [wch_riscv_write_by_any_size](https://github.com/cjacker/wch-openocd/blob/2b6802dde74a9560bdfb6eeecb6aff8a13cf8139/src/target/wch_riscv.c#L459-L467) 只在家族号不为 `09` 时减去 `0x08000000`。V003 的绝对地址 `0x08000008` 原样进入 `write_flash_data`。
3. 驱动在[附加 V003 时](https://github.com/cjacker/wch-openocd/blob/2b6802dde74a9560bdfb6eeecb6aff8a13cf8139/src/jtag/drivers/wlinke.c#L2187-L2198)把 `chipiaddr` 设为 `0x08000000`。[WriteNonFullPage](https://github.com/cjacker/wch-openocd/blob/2b6802dde74a9560bdfb6eeecb6aff8a13cf8139/src/jtag/drivers/wlinke.c#L1613-L1632) 再加一次基址。于是包头变成 `81 0a 05 10 00 00 08 04`。零地址别名的输入只会加一次。
4. [wch_flash_patch_start](../src/wch/wch_flash.c) 只在单线 V003 已使用 64 字节页、命令为 `0a`、起点位于 `[0x10000000, 0x10004000)` 时归一化。随后仍核对整条指令、停核状态、芯片 ID、容量及保护。批量写入和双线目标不接受重复基址。

[测试脚本](../tests/test_wch_openocd.py) 编译以上主机函数和固件，对照了绝对地址、别名、跨页、恢复及边界错误。再用原版 Linux Studio 3.0 和虚拟 V003F4P6 验证。普通程序在 `0x08000008` 收到 `73 00 10 00`，移除时恢复 `13 00 00 00`。压缩程序在 `0x08000004` 收到 `02 90`，恢复为 `01 00`。两项均命中源码第 8 行，单步到第 9 行。退出后再次独立读回并核对整片。**只加载符号也可能引发这些写入。**

## 其他会影响兼容性的差异

**Windows 的 Default。** Windows Studio 3.2 扩展 `mrs-team.mrs-vscode` 1.1.0 的 `out/extension.js` 把 High、Middle、Low、Default 映射到 1、2、3、4，再调用 `mrsMcuFlashOperationEx`。这里的 4 是库参数。隔离环境下原版库对 F203 发出的 USB 消息为 `81 0c 02 08 ff`。之前固件只收 1 到 3，默认下载会在写入前失败。修复后 F103 和 F203 都通过默认速度的 Download、校验与复位。DLL 到 USB 的映射来自联调，不能从扩展里直接读到。

**Linux 3.0 的默认速度。** 两版扩展的 `DebugInterfaceMode` 都将单线和双线映射到 0 和 1。相同的 `CLKSpeed=4`，Linux 3.0 走回退分支选 High（1），Windows 3.2 传 Default（4）。对 V003 的原版 Download，通信库实际分别发送 `81 0c 02 09 01` 和 `81 0c 02 09 ff`。两套 SDK 对应的 10 份 Flash 描述相同，枚举到的完整料号模板数分别为 48 和 49。工程模板数量不能作为实测设备数量。

**V317 的例程长度。** WCH 驱动的 `flash_op317` 是 448 字节，[hathach 驱动](https://github.com/hathach/openocd/blob/4c9931aa8b03124420ab6d7352522730116a3b36/src/jtag/drivers/wlinke.c#L1624-L1629) 选择 440 字节的 `flash_opv317`，其 [wlink_ramcodewrite](https://github.com/hathach/openocd/blob/4c9931aa8b03124420ab6d7352522730116a3b36/src/jtag/drivers/wlinke.c#L1163-L1179) 送 6×64 加最后 56 字节。Utility 还会送 512 字节。仅在已附加 V317，且下一条是合法的 `07` 或 `0b` 开始写入时接受前两种长度。速度参数不能改变实际芯片。过短、越界、超过 512 字节或换成 V307 均有拒绝测试。

**Studio 怎样选 Flash 驱动。** 对照两个版本的扩展构建文件，两处 SDK 扫描函数都会去掉 ZIP 文件名最后四个字符，用剩下的名称与 `special.mcu` 比较。匹配时选 `special.corresponding`，普通型号使用外层描述。`CH32V203CCT.zip` 对应的名称是 `CH32V203CCT`。在 `CH32V203-flash.json` 中，它选择 `CH32V205`、ID 206。用带温度后缀的完整料号 `CH32V203CCT6` 直接查例外会落到普通 V203 的 ID 5。`CH32V003`、`CH32F103`、`CH32F203` 的描述类型名也与工程的系列名不同。[工程生成器](../tools/mrs_project.py) 逐个核对两组名称和 ID，[检查器](../tests/check_protocol_sources.py) 还校验两版扩展里的分支和 49 / 48 个模板的有效操作。

**V203CCT6 的算法。** Studio SDK 将 V203CCT6 归在 V203 工程目录，编程类型却是 CH32V205。以 [wlink 的家族表](https://github.com/ch32-rs/wlink/blob/329e606b8315d449b6d185d913076cabeabc1bc6/src/lib.rs#L60-L78) 和原厂 SDK 为依据，[family.h](../src/wch/family.h) 仅将四组已知 ID 映射到 `ce`。普通 V203、V208 为 `05`，V303、V305、V307 为 `06`，V317 为 `86`。WCH 旧版源码没有 `ce` 分支。较新的 [wlink_init](https://github.com/hathach/openocd/blob/4c9931aa8b03124420ab6d7352522730116a3b36/src/jtag/drivers/wlinke.c#L2175-L2180) 选 `0x08000000` 和 256 字节页，[wlink_ready_write](https://github.com/hathach/openocd/blob/4c9931aa8b03124420ab6d7352522730116a3b36/src/jtag/drivers/wlinke.c#L1617-L1620) 将 `ce` 和 `0c` 交给同一份 `flash_op643`。两个源文件中该数组的 512 字节完全相同。[随包补丁](../tools/wch-write.patch) 因而可以复用现有数组，只放行 V205VCT、V205RCT、V205CCT、V203CCT 对应的四组 ID。固件自己驱动 Flash 控制器，不执行主机发来的例程。

**容量与保护。** [旧版](https://github.com/cjacker/wch-openocd/blob/2b6802dde74a9560bdfb6eeecb6aff8a13cf8139/src/flash/nor/wchriscv.c#L294-L322)和[新版](https://github.com/hathach/openocd/blob/4c9931aa8b03124420ab6d7352522730116a3b36/src/flash/nor/wchriscv.c#L288-L333)的 `ch32vx_probe` 都将 `09` 的容量回退到 512 KiB。随包驱动在探测、擦除和写入时核对芯片 ID 与 `0x1ffff7e0` 的容量。V003 用 `0x1ffff7c4`，要求 16 KiB。V205 用 `0x1ffff704`，要求 256 KiB。两者只忽略芯片修订位 7 至 4。新版 V205 读容量函数会拒绝零和 `ffff`，但会接受错误的 512 KiB。补丁对这三类值都报错。保护查询失败也会中止操作。`09` 下其他芯片没有因此获得 V003 支持。

**最后一批数据。** [新版完整写入函数](https://github.com/hathach/openocd/blob/4c9931aa8b03124420ab6d7352522730116a3b36/src/jtag/drivers/wlinke.c#L2284-L2341) 声明实际长度并补满 1 KiB 或 4 KiB 的最后一块。[USB 层](../src/usb.c) 只在最后一条应答待取时接收额外的填充，不让它进入页写入逻辑。随包写入函数将声明长度向上对齐到 256 字节，声明范围内补的 `FF` 会写入。OpenOCD 的上层还可能按 1 KiB 扇区扩展范围或先整片擦除。**不要用 `program` 测试局部保留。**

[主机 C 测试](../tests/wch_openocd.c) 编译两套完整 `wlink_write`，分别核对 16 个长度、两种写入子命令、首尾相邻数据、应答和填充。V003 共 64 例，四种 `ce` ID 共 256 例。另对照两版容量和保护函数。测试将 USB 队列放在内存中，真正的 USB 收发由[虚拟总线联调](validation.md)另行验证。

V20x、V30x 和 F20x 的外设行为分别对照 WCH 官方的 [ch32v20x](https://github.com/openwch/ch32v20x/blob/b375bbbc7dfe8642d6fb7c17e6d3207ee1c3c9c1/EVT/EXAM/SRC/Peripheral/src/ch32v20x_flash.c)、[ch32v30x](https://github.com/openwch/ch32v307/blob/8b3699d9e4eafc3102e382b74266a1165a2bb584/EVT/EXAM/SRC/Peripheral/src/ch32v30x_flash.c#L1167-L1231) 和 [ch32f20x](https://github.com/openwch/ch32f20x/blob/d54bae0574c23504c31c40f036718d4320962950/EVT/EXAM/SRC/StdPeriphDriver/src/ch32f20x_flash.c)。V205 的 BUFLOAD 顺序与 V30x 的 WRBSY 顺序不同。主机 DLL 传来的例程长度不决定 Flash 控制器类型。

## LinkE 版本和本体更新

[ProbeInfo::display_version](https://github.com/ch32-rs/wlink/blob/329e606b8315d449b6d185d913076cabeabc1bc6/src/commands/control.rs#L25-L104) 用 `packed = 16 × major + minor` 后取高位和低四位。[wch_info.py](../tools/wch_info.py) 保留完整应答并给出显示版本。USB 设备描述符的 `bcdDevice` 另用 BCD 编码。

| 来源 | 版本字节（十六进制） | 原始字段（十进制） | 显示 |
| --- | --- | --- | --- |
| 原厂实物 RV 应答 | `02 13` | 2.19 | V3.3 |
| Multi-Probe 的两种原厂兼容身份 | `02 16` | 2.22 | V3.6 |
| wlink 新传输逻辑的起点 | `02 18` | 2.24 | V3.8 |

V3.8 的主机实现对某些读写按 512 字节推进。本固件的原厂兼容身份继续用 64 字节记录。通用身份 USBHS 的端点最大包长和 WCH 命令记录长度是不同的参数。版本应答不能证明运行了相应版本的原厂固件。

原厂探针本体的 IAP 另有两份可核对的主机实现，[wlink-iap 的 C 源码](https://github.com/cjacker/wlink-iap/blob/8c36f5e06730938414e06beb09e0ec196fb127f0/src/main.c) 和 [ch32rv 的 Rust 源码](https://github.com/ch32-riscv-ug/ch32rv/blob/687291412dcbd1a3d6349f7feaa096c29d9b37f1/crates/wchlink/src/iap.rs)。进入后设备为 `4348:55e0`，使用 EP02/82。Studio 3.2 的 `WCH-LinkE-APP-IAP.bin` 长 110,892 字节，跳过前 8,192 字节后，剩余 102,700 字节与同包 `FIRMWARE_CH32V305.bin` 完全一致。WCH 的 [通用 MCU IAP 示例](https://github.com/openwch/ch32v307/blob/8b3699d9e4eafc3102e382b74266a1165a2bb584/EVT/EXAM/IAP/USB_UART/CHV30x_APP/LD/Link.ld) 链接到 `0x5000`，不能当作 LinkE 的分区表。普通 `linke-native.bin` 和 `linke-full.bin` 从 `0x08000000` 启动，只供独立下载器使用。参见[安装和恢复](linke.md)。

## LinkE 板级源码和分区

| 参考实现 | 可核实的差异 | 在本项目的用途 |
| --- | --- | --- |
| [prosper00/CH32V305-DAPLink-HS 的 main.c](https://github.com/prosper00/CH32V305-DAPLink-HS/blob/24c406591a893f17e23bbe9612a7b0d9b81af80a/User/main.c#L10-L77) 和 [DAP_config.h](https://github.com/prosper00/CH32V305-DAPLink-HS/blob/24c406591a893f17e23bbe9612a7b0d9b81af80a/User/DAP_config.h#L316-L362) | 采样 PC7 后再禁用自身 SWJ，USB PLL 参考时钟除以三。PA13/14、PB15/14、PC8 分别是数据和时钟、TDI 和 TDO、外部复位。该实现把 PA5、PB12 拉低 | 与板图核对 [上电流程](../src/ports/linke.c) 和 [板定义与驱动补丁](../../../patches/zephyr-wch.patch)。本项目将两个低有效使能默认置高，保留维护启动路径 |
| [同一项目的 Link.ld](https://github.com/prosper00/CH32V305-DAPLink-HS/blob/24c406591a893f17e23bbe9612a7b0d9b81af80a/Ld/Link.ld#L6-L16) | 零地址别名，128 KiB Flash，32 KiB SRAM | 标准镜像使用 `0x08000000` 映射，交给另一支下载器 |
| [ppvision/CH32V305_DAP 的 Link.ld](https://github.com/ppvision/CH32V305_DAP/blob/5553525cd8c7bd52d88f454fb0e44ac0101f9412/Ld/Link.ld) | 为自制 UF2 引导保留前 8 KiB 和最后 1 KiB | `linke-slot` 采用同样的保守容量限制。原厂两个文件的差值也为 8 KiB，均不足以确认原厂引导的跳转约定 |

IAP 主机端 [linke_iap.py](../tools/linke_iap.py) 仅向已识别的原厂 RV 探针提供指定原厂版本的升级。每条记录由命令、长度、16 位小端偏移和不超过 60 字节的数据组成。传输按开始、写入、校验、结束排列。跨过 64 KiB 时只有线上偏移回卷。版本 2.23 和 2.24 的完整镜像与应用镜像的哈希均与 ch32rv 目录相符。[检查器](../tests/check_iap_sources.py) 抽取并编译 C 和 Rust 原发送例程，比较这两个版本、七个边界长度和偏移启动实验的 Python 输出。实际测试用内存管道，未启动或写入任何厂商镜像。

### 从 Multi-Probe 返回原厂

[自恢复](rollback.md)与上述 IAP 发送端分开。`linke-full` 和 `linke-native` 的管理 HID ID 4 只读，16 字节为 `04 4d 50 01 52 53 54 01`、小端 DEVID 和小端 OBR。只有维护状态下的实体 S1 能切换到单独的 `2fe3:0208` 恢复 HID。启动页在最后一次提交前保持可用。

恢复枚举的 Feature ID 5 长 64 字节，包含报告 ID。SET 前 8 字节按 `<BBBBI` 排列，依次为 ID、操作、有效负载长度、协议版本 1 和镜像内偏移，末尾补零。操作依次为 BEGIN、CHECK_DATA、ARM、WRITE_DATA、FINISH、REBOOT，编号 1 至 6。控制操作传入 12 字节 UID、1 字节原厂次版本、32 字节整包 SHA-256。两个数据阶段均从偏移 0 顺序发送，禁止跨页和重放。GET 返回 `05 4d 50 52 01`、阶段、错误、版本、偏移、DEVID、UID、状态位和摘要。状态位 0、1、2 分别为 S1 按下、恢复标志存在、芯片状态合格。只有预检完成、主体读回完成或整包读回完成时摘要有效。详见 [主机](../tools/linke_restore.py)、[设备状态机](../src/restore/transfer.c)和 [RV32 故障注入](../tests/test_restore_elf.py)。

## 把 EVT 里的 C 函数和探针放到同一个测试里

[check_flash_sources.py](../tests/check_flash_sources.py) 从下表的原始文件提取函数，在临时目录编译。保留地址计算、循环、数据、页大小、掩码和命令顺序，用内存接口接管外设寄存器与 Flash 存取。官方仓库中没有找到 V205 的独立发布树，因此该行使用 CH32 RISC-V 用户组保存的 WCH EVT 版本。它的文件头与芯片表可以复查。

| 源码 | 本地函数与检查 |
| --- | --- |
| [V003 FLASH_ROM_WRITE](https://github.com/openwch/ch32v003/blob/4e1b7437ada5d3ae8831a6f4b811a6320e4e23c7/EVT/EXAM/SRC/Peripheral/src/ch32v00x_flash.c#L1002) | `write_buffered_page` 每页 64 字节，16 次字写入和 BUFLOAD。4 种 ID 各比对第一和最后一页 |
| [V205 DBGMCU_GetCHIPID](https://github.com/ch32-riscv-ug/CH32V205/blob/9c5f5588a6f0e79bf5792972f4303031a3919c2b/EVT/EXAM/SRC/Peripheral/src/ch32v205_dbgmcu.c#L109-L122) 与 [FLASH_ROM_WRITE](https://github.com/ch32-riscv-ug/CH32V205/blob/9c5f5588a6f0e79bf5792972f4303031a3919c2b/EVT/EXAM/SRC/Peripheral/src/ch32v205_flash.c#L925) | V205VCT、V205RCT、V205CCT、V203CCT 的 ID 分别为 `205005x0`、`205105x0`、`205205x0`、`205405x0`。只放宽修订位。每页 256 字节，64 次字写入和 BUFLOAD，最后设置 ADDR 和 STRT。4 种型号各测两页 |
| [V20x FLASH_ROM_WRITE](https://github.com/openwch/ch32v20x/blob/b375bbbc7dfe8642d6fb7c17e6d3207ee1c3c9c1/EVT/EXAM/SRC/Peripheral/src/ch32v20x_flash.c#L1184) 和 [V30x FLASH_ROM_WRITE](https://github.com/openwch/ch32v307/blob/8b3699d9e4eafc3102e382b74266a1165a2bb584/EVT/EXAM/SRC/Peripheral/src/ch32v30x_flash.c#L1167) | [write_page](../src/wch/wch_flash.c) 与 [rvdm_mem_stream32](../src/wch/rvdm.c) 每页写 64 个字，目标程序缓冲区检查 WRBSY，最后发 PGSTRT。V203、V208、V303、V305FB、V307 各测两页 |
| [F20x DBGMCU_GetCHIPID](https://github.com/openwch/ch32f20x/blob/d54bae0574c23504c31c40f036718d4320962950/EVT/EXAM/SRC/StdPeriphDriver/src/ch32f20x_dbgmcu.c) 与 [FLASH_ProgramHalfWord](https://github.com/openwch/ch32f20x/blob/d54bae0574c23504c31c40f036718d4320962950/EVT/EXAM/SRC/StdPeriphDriver/src/ch32f20x_flash.c#L336) | [LinkDAP](../src/wch/linkdap.c) 的 `identify` 核对 12 组 ID 和 192 个修订组合。`program` 以 128 字节为块，在 64 KiB 模型首尾共写 128 个半字，核对 AP 的高低半字、回读、相同内容跳过和冲突时提前拒绝 |

[RISC-V 测试](../tests/flash_sources.c) 在模拟目标的存储接口记录探针经 DMI 发来的操作。SDK 在擦页和编程前分别解锁，结束时分两步上锁。探针在同一会话解锁一次，结束时同时写两位。分别核对解锁顺序和最终锁位，去掉无效的重复控制位写入后，26 页的有效寄存器写入、地址和数据相同。V4 的 SDK 在编程开始先等 BSY、WRBSY，探针先等擦页完成，写入后由目标逐字等待 WRBSY。这里检查目标程序缓冲区里的循环指令，未模拟真实忙周期或测量最高可用频率。

[ARM 测试](../tests/arm_flash_sources.c) 直接编译 LinkDAP 的内存访问和编程函数，在 SWD 操作接口换用模拟 AP。SDK 每个半字单独开关 PG，探针在一块内保持 PG 并逐次检查状态。测试比较的是最终内容、访问宽度、字节通道和锁位。工具对 F103 的模型验证单列于[验证记录](validation.md)。

## 双线 RVSWD 的源码对比

[固件双线驱动](../src/wch/rvswd.c) 直接来自 [HybridLink 的 rvswd.c](https://github.com/nlhans/hybridlink/blob/88f7e3a35534bf291ae7ff8b412c050c7e1ae1c6/app/rvswd.c)。两者有共同来源，另选了 [Nicolai Electronics 的 ESP32 驱动](https://github.com/Nicolai-Electronics/esp32-component-rvswd/blob/889892e94885652077c50698c2222a4dd57582a1/src/rvswd.c) 作独立参考。[检查脚本](../tests/check_rvswd_sources.py) 固定两份上游实现的四个文件哈希，直接编译三个实现。只替换底层 GPIO、端口和延时接口，并在链接时为重名符号加前缀。[测试代码](../tests/rvswd_sources.c) 按 CLK 上升沿采样 DIO，记录探针何时切换为输入。

| 操作 | 本应用与 HybridLink | Nicolai ESP32 |
| --- | --- | --- |
| 唤醒 | 先保持 DIO 高 100 个时钟，STOP 另有一个上升沿 | 同样 100 个时钟，直接在高电平结束 |
| 读写头 | 7 位地址、读写位和偶校验，重复一次校验后发 `0000` | 前 9 位相同，随后固定发 `10101` |
| 数据 | 高位在前，32 位和一个偶校验位。读时还采样第 34 位，写时重复一次校验 | 前 33 位相同，尾部发 `10111` |
| 目标应答 | 读和写都采样 4 位状态，仅 `0111` 表示完成。读还检查数据校验位 | 写入直接返回成功，读取只检查校验位。不会采样这 4 位状态 |

在 128 个地址上分别读写 36 个数据字，合计 9,216 帧。前两个实现的每个采样点与数据方向都相同。另测连续 1 至 7 次错误后恢复、第 8 次仍失败和结束后的空闲电平。ESP32 的固定尾码只作比较，固件保留实际状态检查。电气特性、开漏上拉、线长、采样裕量和最大频率需要实物测量，不能用此测试推断。复现时传入表中修订的源码目录。

~~~sh
python3 apps/multi_probe/tests/check_rvswd_sources.py build-probe-tools/source-pinned/hybridlink build-probe-tools/source-pinned/esp32-rvswd
~~~

## V003 单线协议

WCH 在 [V003 仓库](https://github.com/openwch/ch32v003/tree/4e1b7437ada5d3ae8831a6f4b811a6320e4e23c7/CH32V003_1Line_Base_on_CH32F103) 给出了由 F103 驱动 V003 的单线示例。这里可以直接编译原始字编码函数并和固件逐位比较，详见[源码位置、接线与复现](swio.md)。wlink 的 `CH32V003 = 0x09`、64 字节页、1 KiB 应答与固件一致。Studio 扩展将 `1-wire serial` 和 `2-wires serial` 分别映射为 `DebugInterfaceMode=0` 和 `1`。SDK 模板名 `CH32V00x` 不能直接作为家族号，新一代 V002/004/005 等在 wlink 使用另一个代码 `0x4e`，未开放给该实验后端。

## 如何复查

### 一次查看全部来源与问题

在本项目根目录运行以下命令。只需 Python 3.10 以上版本和 Git。首次允许 `--fetch` 取得缺少的文件，缓存完整后可去掉它，离线生成报告。仅查看源码不需要固件、编译器或 USB。

~~~powershell
python -B apps/multi_probe/tests/compare_sources.py --fetch --cache build-probe-tools/source-pinned --all-sources build-probe-tools/WCH-LinkE-source-audit.html
~~~

生成器锁定 14 个公开仓库的提交号及 43 份输入文件的 SHA-256。可加 `--archive build-probe-tools/wch-openocd-src.tar` 核对 WCH 主机镜像的 5 份原文件。页面收录 76 份文件，包含本地实现、主机补丁前后版本、上游和许可文件。点击 A01 至 A12 可跳到相关函数，在命令覆盖表中可反查 14 组命令的入口。每一项都能打开全文。表里的结论由人工审查得出，生成器只核验输入、定位源码和汇集结果。

两份第三方探针参考工程没有找到单独的再分发许可。含其原文的联合页面仅在本机生成。安装包内的 `source-view.html` 是下面的精简页。

### 在浏览器中并排看同源文件

已解压的完整包和调试包可直接打开 `source/source-view.html`。独立源码包打开根目录的 `source-view.html`。也可在本项目根目录用 Python 3.10 以上版本和 Git 自行生成。

~~~powershell
python -B apps/multi_probe/tests/compare_sources.py --fetch --cache build-probe-tools/source-pinned --view build-probe-tools/source-view.html
~~~

`--view` 从 5 个仓库取 18 份输入，含 `riscv-013.c`、`wch_riscv-013.c`、两份 Rust 读回实现及对应许可。页面有 27 份文件。三个跨文件示例分别显示指令缓存、读回字节序和 DMI 错误处理。其余 13 组对照包括 8 份固件移植、2 份主机分支对照、3 份应用 `wch-write.patch` 前后的主机源码。每一项都可以查看全文、跳转改动和搜索两侧文本。补丁在临时目录中应用，再反向恢复并核对原文件。视图没有加入 [构建脚本](../tools/build_wch_openocd.sh) 针对 USB 传输的额外修改。

页面可离线阅读，点击上游链接才打开 GitHub。`--view` 可以与 `--review` 同时指定，HTML 文件应放在差异目录外。已存在的输出如果不同，换一个新文件名即可。

### 只看两边的源文件

用 Python 3.10 以上版本和 Git 就可以生成统一差异文件。以下命令从本项目根目录运行。无需接板、构建固件或安装编译器。

~~~powershell
python -B apps/multi_probe/tests/compare_sources.py --fetch --cache build-probe-tools/source-pinned --review build-probe-tools/source-review
~~~

[生成器](../tests/source_review.py) 只取三个仓库的 12 个文件，固定完整提交和 SHA-256。它把 10 份差异、索引 `README.md` 和两侧摘要 `inputs.sha256` 放在 `--review` 指定目录中。差异文件可以用编辑器打开。已有的输出与本次不同则保留原文件，请为新结果另选目录。缓存齐备后去掉 `--fetch` 即可离线运行。每份非空差异都交给 Git 在临时目录应用、逐字节核对、反向还原和再次核对，输入仅统一换行符。

| 优先读的差异 | 左边 | 右边 | 关注位置 |
| --- | --- | --- | --- |
| `rvdm.c.diff` 和对应头文件 | hybridlink `app/rvdm.c` | [rvdm.c](../src/wch/rvdm.c) | 自动执行、寄存器和指令缓存恢复 |
| `wch_flash.c.diff` 和对应头文件 | hybridlink `app/wch_flash.c` | [wch_flash.c](../src/wch/wch_flash.c) | V3B 与 V4 写入、容量、尾页、断点与末次应答 |
| `wch.c.diff` 和对应头文件 | hybridlink `app/wch.c` | [wch.c](../src/wch/wch.c) | 附加、分区、保护查询和复位 |
| `rvswd.c.diff` 和对应头文件 | hybridlink `app/rvswd.c` | [rvswd.c](../src/wch/rvswd.c) | 端口、双向 GPIO 和单线分派 |
| `wlinke.c.diff`、`wchriscv.c.diff` | WCH 镜像 `2b6802d` | hathach `4c9931a` | 主机分支间的差异。随包版对前者的改动另见 [wch-write.patch](../tools/wch-write.patch) |

上述八份固件文件都能追溯到 hybridlink。Zephyr USB 栈、控制台、HID 和 LinkDAP 有独立实现，需对照应用源码和各自主机的调用方式。原厂 LinkE 固件没有找到可用源码，不能把兼容实现的上游当作原厂固件。

### 一条命令编译对照

准备 Python 3.10 或更高版本、Git、GCC 和 rustc。Windows 可用 MSYS2 UCRT64 的 GCC。将工具目录加入 PATH。下列两条分别用于仓库和已解压的 Windows 完整包，任选其一。

~~~powershell
python -B apps/multi_probe/tests/compare_sources.py --fetch --cache build-probe-tools/source-pinned --image build-probe-tools/multi-probe/firmware/linke-native.bin --archive build-probe-tools/wch-openocd-src.tar
python -B source/zephyr/apps/multi_probe/tests/compare_sources.py --fetch --cache ../probe-sources --image firmware/linke-native.bin --archive source/openocd/wch-openocd-src.tar
~~~

上述命令单独使用 `--image` 时，[compare_sources.py](../tests/compare_sources.py) 固定 12 个公开仓库的完整提交号和 38 个文件的 SHA-256。`--fetch` 只下载缺失的公开源文件。第二次去掉这个参数可以离线运行。已存在的文件校验不通过会直接停止，保留原文件。`--archive` 可省略，指定时另将归档中的 5 份原文件与公开镜像逐字节比较。`--image` 是写入目标模型的输入数据。无须连接探针，不访问 USB，不下载或执行厂商固件。

单独使用 `--image` 运行 8 组检查，覆盖主机协议、下载、DMI、两套 Rust 读回、双线、单线、五套 EVT Flash 和 IAP。需要连同三套探针的命令分派一起检查时，在同一命令中加 `--all-sources WCH-LinkE-source-audit.html`，将汇集全部 43 份上游输入并运行 9 组检查。只有需要另存 10 份逐行差异时才加 `--review <目录>`。本轮 Windows 上用新版 `linke-native.bin` 和归档通过了前 8 组，另用同一缓存完成了第 9 组。结果只涵盖固定版本的相应调用路径。

### 用原版 wlink 跑完整会话

Linux 下使用 Zephyr 的 Python 环境、Git、可编译 Rust 2024 版的 Cargo 和 `native_sim`。下面从本项目根目录运行，使用与 `vutility` 相同的测试模拟器。先停止占用本机测试端口 4441 的其他用例。第一次运行要能取得锁文件指定的依赖，备好缓存后可以增加 `--offline`。

~~~sh
git clone https://github.com/ch32-rs/wlink.git build-probe-tools/wlink-upstream
python3 -B apps/multi_probe/tests/run.py --case vutility --wires-only
python3 -B apps/multi_probe/tests/test_wlink_model.py --wlink build-probe-tools/wlink-upstream --simulator build-multi-probe-tests/vutility/zephyr/zephyr.exe
~~~

脚本直接读取 `329e606b8315d449b6d185d913076cabeabc1bc6` 的 Git 对象，核对 19 个输入的组合摘要，在临时目录里先运行原版测试，再编译连接模型的可执行文件。不会切换检出版本、枚举 USB 或访问真实探针。测试过程会重置模拟目标。

### 按模块复查

在本项目根目录执行。以下独立检查器只读本地输入。第一条只需随 Windows 包提供的 `source/openocd/wch-openocd-src.tar`，把示例路径改成实际位置即可。源码归档 SHA-256 为 `96992f621653ecf7c39acb014b7355fa4ba57b789b276c26186bf22af317d558`。也可直接给出未修改的 WCH 仓库目录。

~~~powershell
python apps/multi_probe/tests/check_protocol_sources.py build-probe-tools/wch-openocd-src.tar
python apps/multi_probe/tests/check_protocol_sources.py build-probe-tools/wch-openocd-src.tar --mirror build-probe-tools/source-pinned/wch-ocd --wlink build-probe-tools/source-pinned/wlink-329e606 --hathach build-probe-tools/source-pinned/tinyusb-ocd
~~~

`--mirror`、`--wlink`、`--hathach` 目录分别指上表固定修订的源码。可另加 `--mrs-extension` 指向已安装的 `mrs-team.mrs-vscode/out/extension.js`，以及 `--mrs-sdk` 指向 `WCH/SDK/default`。两个参数均可重复指定以核对 Windows 和 Linux 版本。检查器核对哈希、命令编号、速度表、家族、版本及算法数组长度。要直接跑主机和固件 C 代码，准备 Python、Git 和 GCC，在仓库根目录执行下列命令。省略 `--hathach` 时只运行已打补丁的 WCH 驱动路径。

~~~sh
python3 apps/multi_probe/tests/test_wch_openocd.py build-probe-tools/wch-openocd-src.tar build-probe-tools/multi-probe/firmware/linke-native.bin --hathach build-probe-tools/source-pinned/tinyusb-ocd
~~~

测试编译原数组和主机函数，在内存里连接到固件的 `wch_execute`、`wch_flash` 及目标控制器模型。单线例程和 LinkE 更新例程可独立核对。下列命令分别使用 GCC 和 GCC 加 Rust 编译器。可给最后一条命令附加 `--firmware-dir` 和本机已安装的厂商固件目录，重复该参数可验证多个版本。

~~~sh
python3 apps/multi_probe/tests/check_swio_sources.py build-probe-tools/source-pinned/ch32v003
python3 apps/multi_probe/tests/check_flash_sources.py build-probe-tools/source-pinned
python3 apps/multi_probe/tests/check_iap_sources.py --wlink-iap build-probe-tools/source-pinned/wlink-iap --ch32rv build-probe-tools/source-pinned/ch32rv
~~~

原厂二进制和额外的第三方源码树不随包分发。板上验证情况及原版软件联调范围见[验证记录](validation.md)。
