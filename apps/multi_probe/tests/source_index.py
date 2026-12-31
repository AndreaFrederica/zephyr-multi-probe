# SPDX-License-Identifier: Apache-2.0
"""Index the verified upstream inputs and the local call sites in one offline guide."""
from hashlib import sha256
from pathlib import Path
import re

import check_probe_sources as probes
from check_protocol_sources import APP, DRIVER, NOR
from check_swio_sources import SINGLE

HOST, PATCH = 'wch-ocd/' + DRIVER, 'patched/' + DRIVER
RUST, RCTL = 'wlink-329e606/src/commands/mod.rs', 'wlink-329e606/src/commands/control.rs'
RE, BLUE, BASE = 'v307-re/User/cmd_parser.c', 'bluepill/main.c', 'hybridlink/app/wch.c'
LOCAL = 'multi-probe/'
WCH, ADAPTER, DM, FLASH, FAMILY = (LOCAL + 'src/wch/' + x for x in
                                    ('wch.c', 'adapter.c', 'rvdm.c', 'wch_flash.c', 'family.h'))
USB, CONTROL, DTM = (LOCAL + 'src/' + x for x in ('usb.c', 'management.c', 'rv_dtm.c'))
IAP = LOCAL + 'tools/linke_iap.py'


def extend(data, cache, trees):
    files = data['files']

    def add(key, name, path, label='Multi-Probe', url='', digest=None):
        raw = path.read_bytes().replace(b'\r\n', b'\n')
        actual = sha256(raw).hexdigest()
        if (digest and actual != digest) or (key in files and files[key]['sha'] != actual):
            raise ValueError(f'input changed while indexing {key}')
        try:
            text = raw.decode('utf-8')
        except UnicodeDecodeError:
            text = raw.decode('gb18030')
        files[key] = dict(label=label, name=name, url=url, sha=actual, text=text)

    for folder, (repo, rev, pins) in trees.items():
        for name, digest in pins.items():
            rel = 'one-line/' + Path(name).name if name.startswith(SINGLE) else name
            add(folder + '/' + name, name, cache / folder / rel, f'{repo} · {rev[:8]}',
                f'https://github.com/{repo}/blob/{rev}/{name}', digest)
    for name in ('src/wch/adapter.c', 'src/wch/family.h', 'src/wch/linkdap.c', 'src/wch/sdi_print.c',
                 'src/wch/swio.c', 'src/wch/swio_frame.h', 'src/ports/linke.c', 'src/port.c',
                 'src/dap.c', 'src/rv_dtm.c', 'src/swd.c', 'src/jtag_dp.c', 'src/usb.c', 'src/management.c',
                 'src/serial.c', 'Kconfig', 'tools/linke_iap.py', 'tools/build_wch_openocd.sh',
                 'tools/probe_ctl.py', 'tests/probe_sources.c', 'tests/wch_openocd.c', 'tests/dmi_host.c'):
        add(LOCAL + name, name, APP / name)

    def text(key):
        return files[key]['text']

    def locate(key, where):
        lines = text(key).splitlines()
        if isinstance(where, int):
            # Fixed line numbers are only meaningful for immutable upstream objects.
            if not files[key]['url'] or not 0 < where <= len(lines) or not lines[where - 1].strip():
                raise ValueError(f'invalid pinned location {key}:{where}')
            return dict(key=key, line=where)
        hits = [n for n, line in enumerate(lines, 1) if where in line]
        if len(hits) != 1:
            raise ValueError(f'expected one match for {key} {where!r}, got {hits}')
        return dict(key=key, line=hits[0])

    def step(label, left, right, note):
        return dict(label=label, left=locate(*left), right=locate(*right), note=note)

    overview = [dict(group='总览', title=title, index=key) for key, title in
                [('issues', '问题总表'), ('commands', '命令覆盖'), ('browser', '全部源文件')]]
    def topic(group, title, question, *steps):
        overview.append(dict(group=group, title=title, question=question, steps=steps))
        return len(overview) - 1

    # The annotated rows are shared with the Markdown report. Each row must
    # have at least one resolvable pair, including after edits to local code.
    raw = (APP / 'docs/source-audit.md').read_text(encoding='utf-8')
    # A test or coverage table can refer to an individual ID as well.
    tables = [block for block in re.split(r'\n[ \t]*\n', raw) if block.startswith('| 编号 |')]
    if len(tables) != 1:
        raise ValueError('source-audit.md must contain one issue table headed by 编号')
    rows = [re.sub(r'\[([^]]+)\]\([^)]+\)', r'\1', line).split('|')[1:-1]
            for line in tables[0].splitlines()[2:]]
    anchors = [
        ('探针编号', (HOST, 1956), (PATCH, 'if (!pWriteData(gIndex, 1, tx, &len) || len != count)'),
         ('libusb', (HOST, 1940), (PATCH, 'libusb transport only supports'))),
        ('附加和重连', (HOST, 2025), (PATCH, 'static int wlink_attach('),
         ('连续写入', (HOST, 1372), (PATCH, 'int wlink_clean(void)'))),
        ('软件断点应答', (HOST, 1630), (PATCH, 'if (!pWriteData(gIndex, 2, ibuff,'),
         ('写区状态', (HOST, 1502), (PATCH, 'unsigned char expected = txbuf[1]'))),
        ('写后复位', (HOST, 1420), (PATCH, 'int wlink_chip_reset(void)'),
         ('返回上层', ('wch-ocd/' + NOR, 180), ('patched/' + NOR, 'if (wlink_chip_reset()'))),
        ('芯片识别', (BLUE, 335), (DM, '|| !wch_rv_family(id)'),
         ('家族映射', (BLUE, 361), (FAMILY, 'case 0x303:'))),
        ('目标变化', (RUST, 217), (WCH, 'if (requested != wch_rv_family'),
         ('继续读取', (WCH, 'static bool same_target('), (WCH, 'if (!same_target() || !rvdm_begin(&run)) {'))),
        ('停核与恢复', ('hybridlink/app/rvdm.c', 'bool rvdm_halt('), (DM, 'static bool request_state('),
         ('异常清理', (DM, 'bool rvdm_reset('), (LOCAL + 'tests/probe_sources.c', 'assert(!rvdm_reset(true)'))),
        ('DMI 保留位', (RUST, 373), (ADAPTER, 'q[8] <= DMI_OP_WRITE'),
         ('空操作', (DTM, 'case DMI_OP_NOP:'), (WCH, 'case DMI_OP_NOP:'))),
        ('调速', (HOST, 2462), (ADAPTER, 'q[4] != 0xff &&'),
         ('ARM 默认值', (RUST, 322), (LOCAL + 'src/wch/linkdap.c', 'uint8_t speed = q[4]'))),
        ('RST 两种格式', (HOST, 1787), (ADAPTER, 'uint8_t rst = single'),
         ('包装格式', (RCTL, 297), (ADAPTER, 'single ? 0 : 0x0e')),
         ('引脚释放', (RE, 472), (LOCAL + 'src/port.c', 'asserted ? DRIVE_LOW : GPIO_INPUT'))),
        ('供电顺序', (HOST, 2306), (PATCH, 'if (wlink_output(iocontrol'),
         ('固件仲裁', (USB, 'if (!dap.mode && !wch_transfer_active()'), (LOCAL + 'src/ports/linke.c', 'void probe_link_power('))),
        ('SDI 打印', (HOST, 1833), (PATCH, 'static int wlink_sdi('),
         ('目标串口', (RCTL, 274), (USB, 'probe_sdi_enable(on && ok)')),
         ('邮箱', (LOCAL + 'src/wch/sdi_print.c', 'static void read_mailbox('), (USB, 'probe_sdi_poll(target)'))),
    ]
    issues = []
    if len(rows) != len(anchors) or any(len(row) != 4 for row in rows):
        raise ValueError('source-audit.md issue rows do not match the annotated source pairs')
    for n, (row, spec) in enumerate(zip(rows, anchors, strict=True), 1):
        ident, finding, impact, change = (field.strip() for field in row)
        if ident != f'A{n:02}':
            raise ValueError('source-audit.md issue index changed')
        title, left, right, *extra = spec
        steps = [step('主路径', left, right, finding + '。' + impact + '。' + change)]
        steps += [step(label, l, r, change) for label, l, r in extra]
        view = topic('本轮修复', f'{ident} · {title}', title, *steps)
        issues.append(dict(id=ident, title=title, finding=finding, impact=impact, change=change, view=view))

    def basename(folder, filename):
        key, = [x for x in files if x.startswith(folder + '/') and x.endswith('/' + filename)]
        return key

    topic('跨项目调用', '编程与断点', '同一组号在不同项目里做什么？',
          step('开始写入', (HOST, 1570), (WCH, 'case 0x0b: '),
               'WCH 将 02 0b 用于整页写入。Multi-Probe 与 02 07 共用进入写入流程的代码。'),
          step('V307 结束', (RE, 145), (WCH, 'case 0x0b: '),
               'V307 参考代码的 02 0b 会复位下载状态。照搬这一分支会中断 WCH 的编程流程。'),
          step('短写', (HOST, 1629), (RE, 95),
               'WCH 只发送 8 字节头。V307 等到至少 11 字节才设置区域，短头可能只收到成功状态。'),
          step('本地入口', (HOST, 1622), (WCH, 'wch_flash_patch_start(be32'),
               '本项目解析 5 字节载荷。地址占 4 字节，指令长度占 1 字节。'),
          step('页控制器', (basename('ch32v307', 'ch32v30x_flash.c'), 893), (FLASH, 'static bool write_page('),
               'V30x 参照厂商 Flash 控制器操作。上传的写入例程只计长度，固件执行内置页逻辑。'))
    topic('跨项目调用', '目标与物理接口', '哪些能力取决于芯片、接口和板级引脚？',
          step('V205', (basename('ch32v205', 'ch32v205_dbgmcu.c'), 118), (FAMILY, 'case 0x20500500:'),
               'V203CCT 归入 CE。芯片 ID 只忽略修订位，不能仅由主机传来的家族号推断。'),
          step('RVSWD', ('esp32-rvswd/src/rvswd.c', 141), (LOCAL + 'src/wch/rvswd.c', 'uint8_t rvswd_bus_read('),
               '比较双线的头、数据、奇偶校验和状态处理。实际时钟取决于 GPIO 和主控。'),
          step('SWIO', (basename('ch32v003', 'singleline.c'), 251), (LOCAL + 'src/wch/swio.c', 'static bool frame('),
               '单线 V003 需要单独的时序实现和构建配置，不能从双线命令推断实物可用。'),
          step('通用 OpenOCD', (LOCAL + 'src/dap.c', 'r[1] = rv_dtm_open'), (DTM, 'bool rv_dtm_open('),
               'CMSIS-DAP 可以连接虚拟 RISC-V TAP。物理 JTAG、SWD 和双线桥的接线及目标脚本不同。'),
          step('ARM', ('wch-ocd/src/flash/nor/wcharm.c', 545), (LOCAL + 'src/wch/linkdap.c', 'static bool program('),
               'WCH OpenOCD 的 ARM 写入算法与 LinkDAP 的私有块命令是独立入口。'),
          step('半字编程', (basename('ch32f20x', 'ch32f20x_flash.c'), 336), (LOCAL + 'src/wch/linkdap.c', 'ok = put(AP_CSW, 0x23000001)'),
               'LinkDAP 在 AP 上选择半字访问，控制器状态仍使用字访问。'))
    topic('跨项目调用', '切换与固件升级', '原厂身份切换、管理接口和 IAP 是哪三条路径？',
          step('RV / DAP', ('wlink-329e606/src/probe.rs', 261), (USB, 'q[1] == 0xff && q[3]'),
               '从 RV 发 41，从 DAP 发 52。切换请求只有在空闲时才接受，随后 USB 重新枚举。'),
          step('CDC / HID', (CONTROL, 'enum result rc = select_value('), (CONTROL, 'select_value(id == IDENTITY_ID'),
               '管理串口与 HID Feature 使用共同的能力位和忙状态检查。目标串口用于数据透传。'),
          step('原厂入口', ('wlink-iap/src/main.c', 145), (IAP, 'def update_stock('),
               'wlink-iap 有 0f 入口。当前升级工具要求手动进入原厂 IAP，检查设备和同一物理端口。自制固件未提供原厂 IAP。'),
          step('升级数据', ('ch32rv/crates/wchlink/src/iap.rs', 169), (IAP, 'def frames(data):'),
               '原厂镜像的 60 字节分片和偏移规则可以核对。传输格式相同无法证明自制固件可从原厂引导程序启动。'))

    refs = {name: key + '/' + name for key, _, _, pins in probes.INPUTS for name in pins}
    guide = probes.guide({name: text(key) for name, key in refs.items()})
    for view in guide['views']:
        for pair in view['steps']:
            for side in ('left', 'right'):
                spot = pair[side]
                name = spot['key']
                spot['key'] = refs.get(name, LOCAL + name)
                if guide['files'][name]['sha'] != files[spot['key']]['sha']:
                    raise ValueError(f'probe source changed: {name}')
        overview.append(view)
    data.update(guide=True, issues=issues, commands=command_index(files, locate), trees=len(trees),
                views=overview + data['views'])
    print(f"PASS {len(issues)} issues, {len(data['commands'])} command groups, {len(trees)} upstream trees")


def command_index(files, locate):
    """Extract actual case labels and request literals. Never count a default ACK."""
    def scan(key, pattern, start=None):
        text = files[key]['text']
        offset = text.index(start) if start else 0
        sites = {}
        for match in re.compile(pattern, re.M | re.I).finditer(text, offset):
            number = int(match[1], 16)
            sites.setdefault(number, dict(key=key, line=text.count('\n', 0, match.start()) + 1))
        return sites

    def dispatch(key):
        text = files[key]['text']
        defined = dict(re.findall(r'^#define\s+(CMD_\w+)\s+0x([\da-fA-F]+)', text, re.M))
        return {int(defined[name], 16): locate(key, 'case ' + name + ':')
                for name in re.findall(r'\bcase\s+(CMD_\w+):', text)}

    raw_tx = r'^[ \t]*txbuf\[1\]\s*=\s*0x([0-9a-f]+)\s*;'
    host = scan(HOST, raw_tx)
    newer = scan('tinyusb-ocd/' + DRIVER, raw_tx)
    rs = r'const COMMAND_ID: u8 = 0x([\da-f]+);'
    rust = {**scan(RUST, rs), **scan(RCTL, rs), 255: locate('wlink-329e606/src/probe.rs', 261)}
    iap = {15: locate('wlink-iap/src/main.c', 145)}
    reference = scan(RE, r'^\s*case 0x([\da-f]+):', 'switch (group)')
    blue = scan(BLUE, r'\b(?:case\s+|if\s*\(cmd\s*==\s*)0x([\da-f]+)', 'if (cmd == 0x08)')
    base, local = dispatch(BASE), dispatch(WCH)
    local[255] = locate(USB, 'q[1] == 0xff && q[3]')
    columns = [host, newer, rust, iap, base, reference, blue, local]
    notes = {
        1: ('写入范围', '大端地址和长度。先校验区域，再接收数据。'),
        2: ('编程与校验', '03 只比较，04 写后校验，0b 开始写。V307 的 03 和 0b 语义不同。'),
        3: ('读取范围', '先声明范围，再由 02 0c 启动。EP82 每个完整字高字节在前。'),
        6: ('保护查询', '支持 01 和 04 查询。未实现配置和保护写入。'),
        8: ('DMI', '每次只执行首条 9 字节请求。操作码 3 被拒绝。Bluepill 另支持合包。'),
        10: ('Flash 断点', 'WCH 为 8 字节命令头，随后由 EP02 传指令。hybridlink 仅给固定应答。'),
        11: ('芯片复位', '01 复位运行，02 和 03 复位停核。外部复位脚属于 0d。'),
        12: ('时钟', '支持 1、2、3 和 ff。Bluepill 的显式分支与默认应答共用。'),
        13: ('探针控制', '版本、附加、分区查询、RST、SDI、可选供电及断开。子命令覆盖有限。'),
        14: ('关闭调试', '本项目未实现。与 0d 中的 0e 包装格式不同。'),
        15: ('进入 IAP', '来自独立的原厂升级主机程序。自制镜像没有该入口。'),
        17: ('芯片信息', '核对家族和实时芯片 ID。成功回复为 20 字节，无常规包头。'),
        254: ('保留组', '仅在 V307 顶层发现占位应答，不能推定原厂行为。'),
        255: ('身份切换', '在 USB 层分派。RV 和 DAP 切换使用不同端点。'),
    }
    groups = sorted(set().union(*columns))
    if set(groups) != set(notes):
        raise ValueError(f'unreviewed command groups: {set(groups) ^ set(notes)}')
    return [dict(cmd=f'{n:02X}', label=notes[n][0], note=notes[n][1],
                 sites=[col.get(n) for col in columns]) for n in groups]
