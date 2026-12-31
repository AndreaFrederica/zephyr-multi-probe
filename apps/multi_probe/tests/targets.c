/* SPDX-License-Identifier: Apache-2.0 */
/* Native-only electrical fixtures. No DAP/USB/TCP or probe implementation
 * calls: derive the transactions from GPIO direction and clock edges.
 */
#include <zephyr/drivers/gpio/gpio_emul.h>
#include <zephyr/init.h>
#include <zephyr/sys/byteorder.h>
#include <string.h>

#ifdef PROBE_TEST_ARM_LOADER
#include "arm_loader.h"
#endif

#define PINS(node, name) GPIO_DT_SPEC_GET(DT_NODELABEL(node), name##_gpios)
static const struct gpio_dt_spec swclk = PINS(target_a, clk);
static const struct gpio_dt_spec swdio = PINS(target_a, dio);
#ifdef CONFIG_PROBE_TEST_LINK_USB
/* The USB probe exposes a single connector. The test host chooses which
 * electrical fixture is plugged in before OpenOCD touches the pins. */
#define TAP_NODE target_a
static bool arm_jtag;
#else
#define TAP_NODE target_b
static const struct gpio_dt_spec tck = PINS(TAP_NODE, clk);
#endif
static const struct gpio_dt_spec tms = PINS(TAP_NODE, dio);
static const struct gpio_dt_spec tdi = PINS(TAP_NODE, tdi);
static const struct gpio_dt_spec tdo = PINS(TAP_NODE, tdo);
static struct gpio_callback callback;

/* Single ADIv5 JTAG-DP with a 4-bit IR and the same memory map as the SW-DP. */
enum tap_state {
	RESET,
	IDLE,
	SELECT_DR,
	CAPTURE_DR,
	SHIFT_DR,
	EXIT1_DR,
	PAUSE_DR,
	EXIT2_DR,
	UPDATE_DR,
	SELECT_IR,
	CAPTURE_IR,
	SHIFT_IR,
	EXIT1_IR,
	PAUSE_IR,
	EXIT2_IR,
	UPDATE_IR,
};
static const enum tap_state next[16][2] = {
	[RESET] = {IDLE, RESET},
	[IDLE] = {IDLE, SELECT_DR},
	[SELECT_DR] = {CAPTURE_DR, SELECT_IR},
	[CAPTURE_DR] = {SHIFT_DR, EXIT1_DR},
	[SHIFT_DR] = {SHIFT_DR, EXIT1_DR},
	[EXIT1_DR] = {PAUSE_DR, UPDATE_DR},
	[PAUSE_DR] = {PAUSE_DR, EXIT2_DR},
	[EXIT2_DR] = {SHIFT_DR, UPDATE_DR},
	[UPDATE_DR] = {IDLE, SELECT_DR},
	[SELECT_IR] = {CAPTURE_IR, RESET},
	[CAPTURE_IR] = {SHIFT_IR, EXIT1_IR},
	[SHIFT_IR] = {SHIFT_IR, EXIT1_IR},
	[EXIT1_IR] = {PAUSE_IR, UPDATE_IR},
	[PAUSE_IR] = {PAUSE_IR, EXIT2_IR},
	[EXIT2_IR] = {SHIFT_IR, UPDATE_IR},
	[UPDATE_IR] = {IDLE, SELECT_DR},
};

static uint64_t dp_scan(uint32_t ir, uint64_t dr);
static uint8_t jtag_wait;

static void tap_edge(bool high)
{
	static enum tap_state state;
	static uint32_t ir = 0xe;
	static uint64_t shift, reply = 2;
	static bool wait;

	if (!high) {
		gpio_emul_input_set_dt(&tdo,
				       (state == SHIFT_DR || state == SHIFT_IR) && (shift & 1));
		return;
	}
	int bit = gpio_emul_output_get_dt(&tdi) > 0;

	switch (state) {
	case RESET:
		ir = 0xe;
		reply = 2;
		jtag_wait = 0;
		break;
	case CAPTURE_IR:
		shift = 1;
		break;
	case SHIFT_IR:
		shift = (shift >> 1) | (bit << 3);
		break;
	case UPDATE_IR:
		ir = shift;
		break;
	case CAPTURE_DR:
		wait = (ir == 0xa || ir == 0xb) && jtag_wait;
		if (wait) {
			--jtag_wait;
		}
		shift = ir == 0xe ? 0x4ba00477 : ir == 0xf ? 0 : wait ? 1 : reply;
		break;
	case SHIFT_DR:
		shift = (shift >> 1) | ((uint64_t)bit << (ir == 0xe ? 31 : ir == 0xf ? 0 : 34));
		break;
	case UPDATE_DR:
		if (!wait && (ir == 0xa || ir == 0xb || ir == 8)) {
			reply = dp_scan(ir, shift);
		}
		break;
	default:
		break;
	}
	state = next[state][gpio_emul_output_get_dt(&tms) > 0];
}

/* Small ADIv5 SW-DP, one MEM-AP and a test window at 0x20000000. */
static uint32_t ctrl, select_reg, posted, csw = 0x23000052, tar;
static uint32_t words[IS_ENABLED(CONFIG_PROBE_TEST_LINK_USB) ? 5120 : 64];
static uint8_t waits;

#ifdef CONFIG_PROBE_TEST_LINK_USB
static uint8_t arm_flash[64 * 1024];
static uint32_t model_id = 0x20004102, dhcsr, flash_ctl = BIT(7);
static uint32_t core[21], dcrdr, demcr, dfsr, debug_cr, aircr, fp_ctrl;
static uint32_t fp_comp[4]; /* FPBv1 code comparators, no literal remapping. */
static bool key1, arm_protected;
static unsigned int reset_count;

static bool flash_breakpoint(uint32_t pc)
{
	if (!(fp_ctrl & 1)) {
		return false;
	}
	for (size_t i = 0; i < ARRAY_SIZE(fp_comp); ++i) {
		uint32_t comp = fp_comp[i];

		if ((comp & 1) && (comp & 0x1ffffffc) == (pc & ~3U) &&
		    (comp & BIT(30 + ((pc >> 1) & 1)))) {
			return true;
		}
	}
	return false;
}

/* The built-in interpreter only handles Thumb NOP and BKPT. A short
 * NOP sequence in the model's flash allows a real debugger to plant a
 * hardware breakpoint, continue, stop and step without patching the code.
 * Never execute uploaded code on the native host.
 */
static void core_control(uint32_t value)
{
	__ASSERT_NO_MSG((value >> 16) == 0xa05f);
	dhcsr = value & 0x2f;
	if (value & BIT(1)) {
		dhcsr |= BIT(17);
		dfsr |= BIT(0);
	} else if (core[15] - 0x08000000U < sizeof(arm_flash) && (value & 1)) {
		for (int i = 0; i < 16; ++i) {
			uint32_t off = core[15] - 0x08000000U;

			if (off > sizeof(arm_flash) - 2) {
				return;
			}
			uint16_t op = sys_get_le16(arm_flash + off);

			if (flash_breakpoint(core[15]) || (op & 0xff00) == 0xbe00) {
				dfsr |= BIT(1);
				dhcsr |= BIT(17) | BIT(1);
				return;
			}
			if (op != 0xbf00) {
				return;
			}
			core[15] += 2;
			if (value & BIT(2)) {
				dfsr |= BIT(0);
				dhcsr |= BIT(17) | BIT(1);
				return;
			}
		}
	} else if (core[15] - 0x20000000U <= sizeof(words) - 2) {
		uint32_t off = core[15] - 0x20000000;
		uint16_t op = sys_get_le16((uint8_t *)words + off);

		/* OpenOCD's automatic interrupt masking first uses a temporary
		 * software breakpoint at the instruction selected for stepping. */
		if ((op & 0xff00) == 0xbe00) {
			dfsr |= BIT(1);
		} else if ((value & BIT(2)) && op == 0xbf00) {
			core[15] += 2;
			dfsr |= BIT(0);
#ifdef PROBE_TEST_ARM_LOADER
		} else if (!(value & BIT(2)) && off == 0 && !arm_protected && !flash_ctl) {
			/* MRS uploads a Thumb programming routine over CMSIS-DAP.
			 * Run only in the optional emulated work area, never natively.
			 */
			BUILD_ASSERT(sizeof(words) == ARM_LOADER_RAM);
			BUILD_ASSERT(sizeof(arm_flash) == ARM_LOADER_FLASH);
			if (!arm_loader_page(core, words, arm_flash, model_id)) {
				printk("Rejected simulated ARM work area\n");
				return;
			}
			printk("ARM work area %08x verified 256 bytes and BKPT\n", model_id);
			dfsr |= BIT(1);
#endif
		} else {
			return;
		}
		dhcsr |= BIT(17) | BIT(1);
	}
}

void arm_target_init(uint32_t id, bool protect, bool jtag)
{
	__ASSERT_NO_MSG(id == 0x20004102 || id == 0x20310410);
	arm_jtag = jtag;
	model_id = id;
	arm_protected = protect;
	reset_count = 0;
	dhcsr = 0;
	dcrdr = demcr = dfsr = debug_cr = fp_ctrl = 0;
	memset(fp_comp, 0, sizeof(fp_comp));
	aircr = 0x300;
	memset(words, 0, sizeof(words));
	memset(core, 0, sizeof(core));
	core[13] = core[17] = 0x20000000 + sizeof(words);
	core[14] = UINT32_MAX;
	core[15] = 0x08000100;
	core[16] = BIT(24);
	key1 = false;
	flash_ctl = BIT(7);
	memset(arm_flash, 0x5a, sizeof(arm_flash));
}

uint32_t arm_target_state(void)
{
	return reset_count * 2 + !!(dhcsr & BIT(17));
}

bool arm_target_sample(uint32_t offset, uint8_t *out, size_t n)
{
	if (offset >= sizeof(arm_flash) || n > sizeof(arm_flash) - offset || flash_ctl != BIT(7)) {
		return false;
	}
	memcpy(out, arm_flash + offset, n);
	return true;
}
#endif

static uint32_t access_word(uint32_t addr, uint32_t value, bool write)
{
	uint32_t data = 0;

#ifdef CONFIG_PROBE_TEST_LINK_USB
	if (addr >= 0x08000000 && addr - 0x08000000 < sizeof(arm_flash)) {
		uint32_t index = addr - 0x08000000;

		if (write) {
			__ASSERT_NO_MSG((csw & 7) == 1 && !(addr & 1) && flash_ctl == 1);
			__ASSERT_NO_MSG((dhcsr & BIT(17)) && sys_get_le16(arm_flash + index) == 0xffff);
			sys_put_le16(value >> (8 * (addr & 2)), arm_flash + index);
		}
		return sys_get_le32(arm_flash + (index & ~3U));
	}
	switch (addr) {
	case 0x1ffff884: return model_id == 0x20004102 ? model_id : 0;
	case 0x1ffff704: return model_id == 0x20310410 ? model_id : 0;
	case 0x1ffff7e0: return 64;
	case 0x1ffff7e8: return 0x11223344;
	case 0x1ffff7ec: return 0x55667788;
	case 0x1ffff7f0: return 0x99aabbcc;
	case 0x4002201c: return arm_protected ? 2 : 0;
	case 0x40022004:
		__ASSERT_NO_MSG(write && (dhcsr & BIT(17)) && !arm_protected);
		if (value == 0x45670123) {
			key1 = true;
		} else {
			__ASSERT_NO_MSG(key1 && value == 0xcdef89ab);
			key1 = false;
			flash_ctl = 0;
		}
		return 0;
	case 0x4002200c: return 0;
	case 0x40022020: return UINT32_MAX; /* No write-protected pages. */
	case 0x40022010:
		if (write) {
			__ASSERT_NO_MSG(!(flash_ctl & BIT(7)) && (dhcsr & BIT(17)));
			if (value == 0x44) {
				__ASSERT_NO_MSG(flash_ctl == 4);
				memset(arm_flash, 0xff, sizeof(arm_flash));
			} else {
				__ASSERT_NO_MSG(value == 4 || value == 1 || value == BIT(7) ||
						(value == 0 && (flash_ctl == 4 || flash_ctl == 1)));
			}
			/* Erase completes immediately in the model. STRT clears in
			 * hardware before OpenOCD reads CTLR to clear MER.
			 */
			flash_ctl = value & ~BIT(6);
		}
		return flash_ctl;
	case 0xe0002000: /* FP_CTRL */
		if (write && (value & 2)) {
			fp_ctrl = value & 1;
		}
		return fp_ctrl | (ARRAY_SIZE(fp_comp) << 4);
	case 0xe0002008:
	case 0xe000200c:
	case 0xe0002010:
	case 0xe0002014: {
		uint32_t *comp = &fp_comp[(addr - 0xe0002008) / 4];

		if (write) {
			*comp = value & 0xdffffffd;
		}
		return *comp;
	}
	case 0xe000ed00: return 0x412fc231; /* Cortex-M3 r2p1 */
	case 0xe000ed30: /* DFSR */
		if (write) {
			dfsr &= ~value;
		}
		return dfsr;
	case 0xe000edf0: /* DHCSR, register transfer always ready */
		if (write) {
			core_control(value);
		}
		data = dhcsr | BIT(16);
		/* The core sleeps between debug operations. No instructions retire
		 * in the background. Distinguish idle from a stalled or reset core. */
		if (!(dhcsr & (BIT(17) | BIT(25)))) {
			data |= BIT(18); /* S_SLEEP */
		}
		dhcsr &= ~BIT(25);
		return data;
	case 0xe000edf4: /* DCRSR */
		if (write) {
			uint32_t id = value & 0x7f;

			__ASSERT_NO_MSG((dhcsr & BIT(17)) && id < ARRAY_SIZE(core));
			if (value & BIT(16)) {
				core[id] = id == 15 ? dcrdr & ~1U : dcrdr;
			} else {
				dcrdr = core[id];
			}
		}
		return 0;
	case 0xe000edf8:
		if (write) {
			dcrdr = value;
		}
		return dcrdr;
	case 0xe000edfc:
		if (write) {
			demcr = value;
		}
		return demcr;
	case 0xe0042004:
		if (write) {
			debug_cr = value;
		}
		return debug_cr;
	case 0xe000ed0c:
		if (write) {
			__ASSERT_NO_MSG((value & ~0x700U) == 0x05fa0004);
			aircr = value & 0x700;
			reset_count++;
			flash_ctl = BIT(7);
			key1 = false;
			core[13] = core[17] = sys_get_le32(arm_flash);
			core[15] = sys_get_le32(arm_flash + 4) & ~1U;
			dhcsr = BIT(25) | (dhcsr & 1);
			if (demcr & 1) {
				dhcsr |= BIT(17) | BIT(1);
				dfsr |= BIT(3);
			}
		}
		return 0xfa050000 | aircr;
	}
#endif
	if (addr - 0x20000000U < sizeof(words)) {
		uint32_t *word = &words[(addr - 0x20000000U) >> 2];

		if (write) {
			uint32_t mask = (csw & BIT(5)) ? UINT32_MAX :
					(csw & 7) == 0 ? 0xff : (csw & 7) == 1 ? 0xffff : UINT32_MAX;

			mask <<= (addr & 3) * 8;
			*word = (*word & ~mask) | (value & mask);
		}
		data = *word;
	}
	return data;
}

static uint32_t memory(uint32_t value, bool write)
{
	uint32_t data = access_word(tar, value, write);

	if (csw & (BIT(4) | BIT(5))) {
		/* Packed accesses transfer a word even in byte/halfword mode.
		 * Cortex-M3 has a 4 KiB TAR window. The generic ADIv5 fixture
		 * uses the 1 KiB minimum. */
		uint32_t mask = IS_ENABLED(CONFIG_PROBE_TEST_LINK_USB) ? 0xfffU : 0x3ffU;
		uint32_t inc = (csw & BIT(5)) ? 4 : BIT(csw & 7);

		tar = (tar & ~mask) | ((tar + inc) & mask);
	}
	return data;
}

static uint32_t dp_read(uint8_t request)
{
	uint8_t reg = request & 12;

	if (!(request & 1)) {
		switch (reg) {
		case 0:
			return IS_ENABLED(CONFIG_PROBE_TEST_LINK_USB) ? 0x1ba01477 : 0x2ba01477;
		case 4:
			return ctrl;
		case 8:
			return 0;
		default:
			return posted;
		}
	}
	uint32_t old = posted;

	if (select_reg >> 24) {
		posted = 0;
		return old;
	}
	switch ((select_reg & 0xf0) | reg) {
	case 0:
		posted = csw;
		break;
	case 4:
		posted = tar;
		break;
	case 12:
		posted = memory(0, false);
		break;
	case 0x10:
	case 0x14:
	case 0x18:
	case 0x1c:
		/* MEM-AP BD0..3 access one word in a 16-byte block without advancing TAR. */
		posted = access_word((tar & ~0xfU) | reg, 0, false);
		break;
	case 0xf8:
		posted = 0xffffffff;
		break;
	case 0xfc:
		posted = 0x24770011;
		break;
	default:
		posted = 0;
		break;
	}
	return old;
}

static void dp_write(uint8_t request, uint32_t value)
{
	uint8_t reg = request & 12;

	if (!(request & 1)) {
		if (reg == 4) {
			ctrl = value | ((value & 0x50000000) << 1);
		} else if (reg == 8) {
			select_reg = value;
			waits = value == 0xfe000000 ? 2 : 0;
		}
		return;
	}
	switch ((select_reg & 0xf0) | reg) {
	case 0:
		csw = value | 0x40;
		break;
	case 4:
		tar = value;
		break;
	case 12:
		memory(value, true);
		break;
	case 0x10:
	case 0x14:
	case 0x18:
	case 0x1c:
		access_word((tar & ~0xfU) | reg, value, true);
		break;
	default:
		break;
	}
}

static uint64_t dp_scan(uint32_t ir, uint64_t dr)
{
	uint8_t req = ((dr & 7) << 1) | (ir == 0xb);
	uint32_t result = 0;

	if (ir == 8) {
		jtag_wait = 0;
	} else if (req & 2) {
		result = dp_read(req);
		if (ir == 0xb) {
			result = posted; /* JTAG posts all responses by one scan. */
		}
	} else {
		dp_write(req, dr >> 3);
		if (req == 8 && (uint32_t)(dr >> 3) == 0xfe000000) {
			jtag_wait = 2;
		}
	}
	return ((uint64_t)result << 3) | 2U;
}

static void swd_edge(bool high)
{
	static uint8_t history, request, ack;
	static uint32_t data;
	static int rx, tx;
	static bool input;
	gpio_flags_t flags;

	gpio_emul_flags_get_dt(&swdio, &flags);
	if (flags & GPIO_OUTPUT) {
		if (input) {
			rx = request < 16 && ack == 1 && !(request & 2) ? 33 : 0;
			input = false;
			data = 0;
		}
		if (!high) {
			return;
		}
		uint32_t bit = gpio_emul_output_get_dt(&swdio) > 0;

		history = (history >> 1) | (bit << 7);
		if (rx > 1) {
			data |= bit << (33 - rx);
			--rx;
		} else if (rx == 1) {
			if (__builtin_parity(data) == bit) {
				dp_write(request, data);
			}
			rx = 0;
		}
		return;
	}
	if (high) {
		return;
	}
	if (!input) {
		input = true;
		tx = 0;
		request = (history >> 1) & 15;
		ack = 1;
		if ((history & 0xc1) != 0x81 || __builtin_parity(request) != ((history >> 5) & 1)) {
			request = 0xff;
		} else if ((request & 1) && waits) {
			/* Test-only AP selections inject ACK WAIT or FAULT from the pins. */
			--waits;
			ack = 2;
		} else if ((request & 1) && select_reg == 0xfd000000) {
			ack = 4;
		} else if (request & 2) {
			data = dp_read(request);
		}
	}
	bool bit = false;

	if (request < 16) {
		if (tx >= 1 && tx <= 3) {
			bit = ack & BIT(tx - 1);
		} else if (tx >= 4 && tx < 36 && ack == 1 && (request & 2)) {
			bit = data & BIT(tx - 4);
		} else if (tx == 36 && ack == 1 && (request & 2)) {
			bit = __builtin_parity(data) ^ ((request & 1) && select_reg == 0xfc000000);
		}
	}
	gpio_emul_input_set_dt(&swdio, bit);
	++tx;
}

static void on_clock(const struct device *gpio, struct gpio_callback *cb, gpio_port_pins_t mask)
{
	ARG_UNUSED(gpio);
	ARG_UNUSED(cb);
#ifdef CONFIG_PROBE_TEST_LINK_USB
	static int previous = -1;
	int v = gpio_emul_output_get_dt(&swclk);

	if (v >= 0 && v != previous) {
		if (arm_jtag) {
			tap_edge(v);
		} else {
			swd_edge(v);
		}
	}
	previous = v;
#else
	static int old_swd = -1, old_tck = -1;

	if (mask & BIT(swclk.pin)) {
		int v = gpio_emul_output_get_dt(&swclk);

		if (v >= 0 && v != old_swd) {
			swd_edge(v);
		}
		old_swd = v;
	}
	if (mask & BIT(tck.pin)) {
		int v = gpio_emul_output_get_dt(&tck);

		if (v >= 0 && v != old_tck) {
			tap_edge(v);
		}
		old_tck = v;
	}
#endif
}

#ifdef CONFIG_PROBE_TEST_LINK_USB
int arm_target_select(bool active)
{
	if (!active) {
		return gpio_remove_callback(swclk.port, &callback);
	}
	gpio_init_callback(&callback, on_clock, BIT(swclk.pin));
	return gpio_add_callback(swclk.port, &callback);
}
#else
static int attach(void)
{
	gpio_init_callback(&callback, on_clock, BIT(swclk.pin) | BIT(tck.pin));
	return gpio_add_callback(swclk.port, &callback);
}

SYS_INIT(attach, APPLICATION, 95);
#endif
