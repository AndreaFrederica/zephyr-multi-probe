# Zephyr Multi-Probe

一套 Zephyr 应用按板卡编译成不同的调试探针。设备树描述引脚与接口，Kconfig 和构建预设选择调试协议及 USB 功能。当前提供 CH32V303、WCH-LinkE（CH32V305）、CH32V307、RP2040 和 nRF52 的配置。

| 使用场景 | 建议从这里开始 |
| --- | --- |
| WCH-LinkE 保持原厂固件，调试外接 V303 | [原厂探针与 OpenOCD](apps/multi_probe/docs/openocd.md) |
| 将 LinkE 本体或 V303 做成可切换探针 | `linke-full` 或 `303-full`，用管理 CDC / HID 切换 SWD、JTAG、WCH 双线和 USB 身份 |
| 上电采用 WCH-LinkRV 兼容接口 | `linke-native`、`303-native` 或 `307-native`，见[原厂工具兼容性](apps/multi_probe/docs/native.md) |
| 用 Vivado 连接 FPGA | [支持四线 JTAG 的五个 full 预设](apps/multi_probe/docs/vivado.md)内置 `usb vivado`，切换到 FT2232H 兼容接口 |
| 适配其他开发板 | [引脚与移植指南](apps/multi_probe/README.md)和[现有 overlay](apps/multi_probe/boards/) |

## 从干净的工作区构建

准备 Git、Python 3.12 或更高版本的虚拟环境、CMake、Ninja、设备树编译器和 Zephyr SDK 1.0.1。WCH 需要 RISC-V 工具链，RP2040 和 nRF52 需要 Arm 工具链。以下命令使用已激活的 Python 环境。

```sh
python -m pip install west
west init -m https://github.com/AndreaFrederica/zephyr-multi-probe probe-workspace
cd probe-workspace
west update
python -m pip install -r zephyr/scripts/requirements-base.txt
west zephyr-export
```

[west.yml](west.yml) 固定 Zephyr 4.4.99 的公开提交和相应的 HAL。**构建 WCH 板前**，在上面的工作区根目录对刚检出的 Zephyr 应用一次[板级和驱动补丁](patches/zephyr-wch.patch)。补丁包含 `wch_linke` 板、CH32V305 SoC、USBFS/USBHS、串口、DMA 和 OpenOCD runner 改动。只编译 Arm 板可跳过此步。

```sh
git -C zephyr apply --check ../zephyr-multi-probe/patches/zephyr-wch.patch
git -C zephyr apply ../zephyr-multi-probe/patches/zephyr-wch.patch
```

进入项目根目录。以下命令列出预设、编译并核对 ELF、BIN 和 HEX，不会写入硬件。

```sh
cd zephyr-multi-probe
python apps/multi_probe/tools/build.py --list
python apps/multi_probe/tools/build.py linke-full 303-full --output build-multi-probe/firmware
```

`--all` 构建 23 个标准预设。`linke-slot`、`linke-swio` 和 `303-swio` 需要按名称单独选择。用 `west build` 指定单板、配置及 overlay 的示例见[应用说明](apps/multi_probe/README.md#编译)。

## 兼容性与验证

- [OpenOCD 和 GDB](apps/multi_probe/docs/openocd.md)需要相应的目标脚本、传输协议和物理调试线。可用[构建脚本](apps/multi_probe/tools/build_wch_openocd.sh)从源码编译 Windows 版 OpenOCD。使用原厂工具时请查阅[源码对照表](apps/multi_probe/docs/source-audit.md)和[测试范围](apps/multi_probe/docs/validation.md)。
- [器件表](apps/multi_probe/tools/xilinx_parts.csv)收录 72 款 FPGA。55 款做过模拟 CFG_IN 配置，另 17 款做过模拟 BYPASS。`AX200T` 对应 XC7A200T，`410T` 对应 XC7K410T。XCVU13P 属于后 17 款。真实 Vivado 下载、ILA 和各板电气时序仍需硬件验证。
- 首次改刷 LinkE 前请读[接线、备份与外部下载](apps/multi_probe/docs/linke.md)。标准镜像会覆盖原厂引导区。[USB 恢复](apps/multi_probe/docs/rollback.md)要求用户提供受支持的完整原厂镜像，目前仅经过仿真验证。请准备独立下载器用于救援。

在项目根目录可离线查询器件、运行主机端测试。Vivado 脚本测试使用带 Tcl 的 Python `tkinter` 和模拟设备。

```sh
python apps/multi_probe/tools/probe_ctl.py fpga-parts VU13P
python apps/multi_probe/tests/test_probe_ctl.py
python apps/multi_probe/tests/test_vivado.py
python apps/multi_probe/tests/test_linke_restore.py
```

## 许可

项目主体使用 [Apache-2.0](LICENSE)。[WCH 调试引擎](apps/multi_probe/src/wch/README.md)中源自 hybridlink 的文件保留 [MIT 声明](apps/multi_probe/src/wch/LICENSE)。[WCH OpenOCD 补丁](apps/multi_probe/tools/wch-write.patch)适用 [GPL-2.0-or-later](LICENSES/GPL-2.0.txt)。具体以各文件标注为准。

仓库仅提供源码、配置、测试和文档。厂商固件、驱动、Vivado、个人设计文件和第三方工具包需另行取得。使用兼容 USB 标识前请确认相应的使用权限。
