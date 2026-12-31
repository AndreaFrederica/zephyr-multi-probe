/* SPDX-License-Identifier: Apache-2.0 */
/* Minimal RVSWD target on simulated pins. Sample the outgoing bits, check
 * both parity bits, then drive replies only while the probe has released DIO.
 * The model only implements the DM operations used by usb_host.c. Emulate
 * the full 128 KiB user flash of the CH32V305FB, including page boundaries.
 */
#include <zephyr/drivers/gpio/gpio_emul.h>
#include <zephyr/sys/byteorder.h>
#include <string.h>
#if defined(CONFIG_PROBE_TEST_RV_DTM) || defined(CONFIG_PROBE_TEST_LINK_USB)
#include <zephyr/init.h>
extern void rv_debug_write(uint32_t *dm, uint8_t address, uint32_t value);
extern uint32_t rv_debug_read(uint32_t *dm, uint8_t address);
#endif

static const struct gpio_dt_spec clk = GPIO_DT_SPEC_GET(DT_NODELABEL(target_a), clk_gpios);
static const struct gpio_dt_spec dio = GPIO_DT_SPEC_GET(DT_NODELABEL(target_a), dio_gpios);
static struct gpio_callback callback;
static uint32_t dm[128], regs[2], cfgr = 8, ctlr = 0x8080, page_addr;
#ifdef CONFIG_PROBE_TEST_LINK_USB
static bool utility;
static bool fail_page;
static uint32_t signature_id, signature_kib;
static uint32_t flash_status;
static uint8_t flash[480 * 1024];
#else
static uint8_t flash[128 * 1024];
#endif
static bool halted, read_protected;
static unsigned int protocol_errors;

#ifndef CONFIG_PROBE_TEST_RV_DTM
static uint8_t pending[256];
static unsigned int words;
static bool buffer_reset, word_staged, page_selected;

static uint32_t load_word(uint32_t addr)
{
	if (addr >= 0x08000000 && addr < 0x08000000 + sizeof(flash)) {
		addr -= 0x08000000;
	}
	if (addr < sizeof(flash)) {
		return sys_get_le32(flash + (addr & ~3U));
	}
	switch (addr) {
	case 0x40021004:
		return cfgr;
	case 0x40022010:
		return ctlr;
	case 0x4002201c:
		return (read_protected ? BIT(1) : 0) | (dm[0x7f] == 0x30300514 ? 5U << 7 : 0);
	case 0x1ffff7e0:
#ifdef CONFIG_PROBE_TEST_LINK_USB
		if (signature_id) {
			return signature_kib;
		}
#ifdef CONFIG_PROBE_WCH_SWIO
		if ((dm[0x7f] >> 20) == 3) {
			return 16;
		}
#endif
		if (dm[0x7f] == 0x20310510) {
			return 64;
		}
		if (dm[0x7f] == 0x2081051c) {
			return 128;
		}
#endif
		return dm[0x7f] == 0x30520518 ? 128 : 256;
#ifdef CONFIG_PROBE_TEST_LINK_USB
	case 0x4002200c:
		return flash_status;
#ifdef CONFIG_PROBE_WCH_SWIO
	case 0x1ffff7c4:
		if ((dm[0x7f] >> 20) != 3) {
			return 0;
		}
		return signature_id ? signature_id : dm[0x7f];
#endif
	case 0x1ffff704:
		if ((dm[0x7f] >> 20) == 3) {
			return 0;
		}
		return signature_id ? signature_id : dm[0x7f];
	case 0x1ffff7e8:
		return 0x12345678;
	case 0x1ffff7ec:
		return 0x90abcdef;
	case 0x1ffff7f0:
		return 0x77665544;
#endif
	default:
		return 0;
	}
}

static void store_word(uint32_t addr, uint32_t v)
{
#ifdef PROBE_TEST_FLASH_TRACE
	probe_flash_trace(addr, v);
#endif
	/* Derive the electrical target independently of the probe's wire choice. */
	bool v003 = (dm[0x7f] >> 20) == 3;
	bool buffered = v003 || (dm[0x7f] >> 20) == 0x205;
	uint32_t capacity = v003 ? 16U * 1024U : buffered ? 256U * 1024U : sizeof(flash);
	const unsigned int hpre = v003 ? 0 : 0x90;
	const uint32_t page_size = v003 ? 64 : 256;
	uint32_t physical = addr;

	if (addr >= 0x08000000 && addr < 0x08000000 + sizeof(flash)) {
		addr -= 0x08000000;
	}
	switch (addr) {
#ifdef CONFIG_PROBE_TEST_LINK_USB
	case 0x4002200c:
		flash_status &= ~v;
		break;
#endif
	case 0x40021004:
		if (v003) {
			++protocol_errors;
		}
		cfgr = v;
		break;
	case 0x40022004:
	case 0x40022024:
		if (v == 0xcdef89ab) {
			ctlr &= ~(addr == 0x40022004 ? BIT(7) : BIT(15));
		}
		break;
	case 0x40022014:
		if (buffered && (v < 0x08000000 || (buffer_reset && v != page_addr + 0x08000000))) {
			++protocol_errors;
		}
		page_selected = buffer_reset;
		page_addr = v & ~0x08000000;
		break;
	case 0x40022010:
		ctlr = v;
		if ((v == 0x20040 || v == 0x210000 || v == 0x10040) &&
		    (read_protected || page_addr % page_size ||
		     page_addr > capacity - page_size)) {
			++protocol_errors;
			return;
		}
		if (v == 0x44) {
			if (read_protected) {
				++protocol_errors;
			} else {
				memset(flash, 0xff, capacity);
			}
		} else if (v == 0x20040) {
#ifdef CONFIG_PROBE_TEST_LINK_USB
			if (fail_page) {
				fail_page = false;
				flash_status = BIT(4);
				break;
			}
#endif
			memset(flash + page_addr, 0xff, page_size);
			words = 0;
			buffer_reset = word_staged = page_selected = false;
		} else if (v == 0x90000 && buffered) {
			memset(pending, 0xff, sizeof(pending));
			buffer_reset = true;
			word_staged = page_selected = false;
			words = 0;
			ctlr = 0x10000;
		} else if (v == 0x50000 && buffered) {
			if (!buffer_reset || !word_staged || words >= page_size / 4) {
				++protocol_errors;
				return;
			}
			++words;
			word_staged = false;
			ctlr = 0x10000;
		} else if (v == 0x210000 || v == 0x10040) {
			if (words != page_size / 4 || (cfgr & 0xf0) != hpre ||
			    (v == 0x10040) != buffered ||
			    (buffered && (!buffer_reset || word_staged || !page_selected))) {
				++protocol_errors;
				return;
			}
			memcpy(flash + page_addr, pending, page_size);
			buffer_reset = false;
		} else if (v == 0x8080) {
			buffer_reset = word_staged = page_selected = false;
		}
		break;
	default:
		if (addr < capacity && ctlr == 0x10000 && words < page_size / 4 &&
		    addr == page_addr + words * 4) {
			if (buffered && (physical < 0x08000000 || word_staged || !buffer_reset)) {
				++protocol_errors;
				return;
			}
			sys_put_le32(v, pending + words * 4);
			if (buffered) {
				word_staged = true;
			} else {
				++words;
			}
		} else {
			++protocol_errors;
		}
	}
}

static void dm_write(uint8_t addr, uint32_t v)
{
	dm[addr] = v;
	if (addr == 0x10) {
		if (!(v & 1)) {
			memset(dm + 0x20, 0, 8 * sizeof(*dm));
			dm[4] = dm[0x18] = 0;
		}
		if (v & BIT(31)) {
			halted = true;
		} else if (v & BIT(30)) {
			halted = false;
		}
		dm[0x11] = halted ? 0x382 : 0x30c82;
	} else if (addr == 0x16) {
		dm[addr] = 0;
	} else if (addr == 0x17) {
		if (!halted || (v & 0xfffe) != 0x1008) {
			++protocol_errors;
			return;
		}
		if (v & BIT(16)) {
			regs[v & 1] = dm[4];
		} else {
			dm[4] = regs[v & 1];
		}
		if (v & BIT(18)) {
			if (dm[0x20] == 0x00042483) {
				regs[1] = load_word(regs[0]);
			} else if (dm[0x20] == 0x00942023) {
				store_word(regs[0], regs[1]);
				if (dm[0x21] == 0x00440413) {
					regs[0] += 4;
				}
			} else if (dm[0x20] != 0x0000100f) { /* fence.i */
				++protocol_errors;
			}
		}
	}
}

#endif

static uint64_t response(uint64_t frame, unsigned int bits)
{
	uint32_t head = bits == 48 ? frame >> 34 : frame;
	uint8_t op = head >> 6;
	uint8_t address = op >> 1;
	uint32_t val = frame >> 2;

	if (bits != (op & 1 ? 48 : 14) || (head & 63) != __builtin_parity(op) * 48 ||
	    ((op & 1) && (frame & 3) != __builtin_parity(val) * 3)) {
		++protocol_errors;
		return 0;
	}
	if (op & 1) {
#ifdef CONFIG_PROBE_TEST_RV_DTM
		rv_debug_write(dm, address, val);
#elif defined(CONFIG_PROBE_TEST_LINK_USB)
		if (utility) {
			rv_debug_write(dm, address, val);
		} else {
			dm_write(address, val);
		}
#else
		dm_write(address, val);
#endif
		return 7;
	}
#ifdef CONFIG_PROBE_TEST_RV_DTM
	val = rv_debug_read(dm, address);
#elif defined(CONFIG_PROBE_TEST_LINK_USB)
	val = utility ? rv_debug_read(dm, address) : dm[address];
#else
	val = dm[address];
#endif
	return ((uint64_t)val << 6) | (__builtin_parity(val) << 5) | 0x17;
}

static void edge(const struct device *dev, struct gpio_callback *cb, gpio_port_pins_t mask)
{
	ARG_UNUSED(dev);
	ARG_UNUSED(cb);
	static uint64_t frame, reply;
	static unsigned int bits, left;
	static bool started;
	gpio_flags_t flags;

#ifdef CONFIG_PROBE_GPIO_READBACK
	/* gpio_emul reports output-only writes directly. When the input buffer
	 * is enabled it uses edge interrupts instead, and a direction change
	 * clears that pin's interrupt flags. Re-arm only on configuration.
	 */
	const struct gpio_dt_spec *pin = mask & BIT(clk.pin) ? &clk : &dio;

	gpio_emul_flags_get_dt(pin, &flags);
	if ((flags & GPIO_OUTPUT) && !(flags & GPIO_INT_ENABLE)) {
		int rc = gpio_pin_interrupt_configure_dt(pin, GPIO_INT_EDGE_BOTH);

		__ASSERT_NO_MSG(!rc);
	}
#endif
	gpio_emul_flags_get_dt(&dio, &flags);
	int high = gpio_emul_output_get_dt(&clk);

	if (flags & GPIO_OUTPUT) {
		bool data = gpio_emul_output_get_dt(&dio) > 0;

		if ((mask & BIT(dio.pin)) && high == 1) {
			started = !data;
			frame = bits = left = 0;
		} else if (started && (mask & BIT(clk.pin)) && high == 1) {
			frame = (frame << 1) | data;
			++bits;
		}
	} else if (high == 0 && (mask & BIT(clk.pin))) {
		if (started) {
			reply = response(frame, bits);
			left = bits == 48 ? 4 : 38;
			started = false;
		}
		if (left) {
			gpio_emul_input_set_dt(&dio, (reply >> --left) & 1);
		}
	}
}

int rv_target_attach(void)
{
	regs[0] = 0x12345678;
	regs[1] = 0xabcdef12;
	dm[0x7f] = 0x30700518;
#ifdef CONFIG_PROBE_TEST_RV_DTM
	rv_debug_write(dm, 0x10, 1);
#endif
	gpio_init_callback(&callback, edge, BIT(clk.pin) | BIT(dio.pin));
	return gpio_add_callback(clk.port, &callback);
}

#if defined(CONFIG_PROBE_TEST_RV_DTM) && !defined(CONFIG_PROBE_USB_TEST)
SYS_INIT(rv_target_attach, APPLICATION, 95);
#endif

void rv_target_linke(void)
{
	dm[0x7f] = 0x30520518;
	memset(flash, 0x5a, sizeof(flash));
}

void rv_target_protect(bool enabled)
{
	read_protected = enabled;
}

void rv_target_print(uint32_t lo, uint32_t hi)
{
	dm[5] = hi;
	dm[4] = lo;
}

uint32_t rv_target_mailbox(void)
{
	return dm[4];
}

#ifdef CONFIG_PROBE_TEST_LINK_USB
#ifdef CONFIG_PROBE_WCH_SWIO
uint32_t rv_target_swio(uint8_t addr, bool write, uint32_t value)
{
	if (!utility) {
		return UINT32_MAX;
	}
	if (write) {
		rv_debug_write(dm, addr, value);
		return 0;
	}
	return rv_debug_read(dm, addr);
}
#endif

uint32_t rv_target_state(bool inject)
{
	fail_page |= inject;
	return ((dm[0x11] >> 9) & 1) | (ctlr != 0x8080 ? 2 : 0) | (cfgr != 8 ? 4 : 0);
}

int rv_target_select(bool arm)
{
	static bool selected_arm;
	extern int arm_target_select(bool active);
	int err;

	if (selected_arm == arm) {
		return 0;
	}
	err = arm ? gpio_remove_callback(clk.port, &callback) : arm_target_select(false);
	if (!err) {
		err = arm ? arm_target_select(true) : gpio_add_callback(clk.port, &callback);
	}
	if (!err) {
		selected_arm = arm;
	}
	return err;
}

uint32_t rv_target_load(uint32_t addr)
{
	return load_word(addr);
}

void rv_target_store(uint32_t addr, uint32_t value)
{
	store_word(addr, value);
}

void rv_target_signature(uint32_t id, uint16_t kib)
{
	signature_id = id;
	signature_kib = kib;
}

/* Change only the identity/status seen on the wires. Keep the original
 * backing store so a stray write remains visible in the test. */
void rv_target_change(uint32_t chip, bool protect, uint16_t kib)
{
	__ASSERT_NO_MSG(utility && (IS_ENABLED(CONFIG_PROBE_WCH_SWIO) || (chip >> 20) == 0x205));
	dm[0x7f] = chip;
	read_protected = protect;
	rv_target_signature(chip, kib);
}

void rv_target_utility(uint32_t chip)
{
	extern void rv_debug_power_on(uint32_t chip);

	rv_target_signature(0, 0);
	__ASSERT_NO_MSG(chip == 0x30300514 || chip == 0x30700518 || chip == 0x30520518 ||
			chip == 0x20310510 || chip == 0x2081051c || chip == 0x3170b518 ||
			(chip >> 20) == 0x205 || (IS_ENABLED(CONFIG_PROBE_WCH_SWIO) && (chip >> 20) == 3));
	utility = true;
	/* RVCP replaces the device. Keep protocol_errors sticky so that a
	 * failed transaction cannot be hidden by choosing another model.
	 */
	rv_debug_power_on(chip);
	cfgr = 8;
	ctlr = 0x8080;
	flash_status = page_addr = words = 0;
	buffer_reset = word_staged = page_selected = fail_page = false;
	memset(pending, 0xff, sizeof(pending));
	memset(dm, 0, sizeof(dm));
	dm[0x7f] = chip;
	rv_debug_write(dm, 0x10, 1);
	memset(flash, 0x5a, sizeof(flash));
}

bool rv_target_sample(uint32_t offset, uint8_t *out, size_t len)
{
	if (offset >= sizeof(flash) || len > sizeof(flash) - offset || protocol_errors) {
		return false;
	}
	memcpy(out, flash + offset, len);
	return true;
}
#endif

bool rv_target_tail_intact(size_t offset)
{
	for (size_t i = offset; i < sizeof(flash); ++i) {
		if (flash[i] != 0x5a) {
			return false;
		}
	}
	return true;
}

bool rv_target_restored(void)
{
	return !protocol_errors && !halted && regs[0] == 0x12345678 && regs[1] == 0xabcdef12 &&
	       cfgr == 8 && ctlr == 0x8080;
}
