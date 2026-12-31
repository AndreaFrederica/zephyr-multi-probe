/* SPDX-License-Identifier: Apache-2.0 */
/* Host-only test. The two endpoints are in-memory queues. Place the test
 * model below rvdm.c, so the firmware still does all of its own flash I/O.
 */
#include "wch_model.h"

static unsigned int packets, acks, ready[3];
static unsigned int padding_left, padding_received;
static unsigned int last_loader_chunk;
static uint32_t patch_address;
static bool patch;
static uint8_t reply[3][64];
static unsigned int resets;
static int gIndex;
static bool wlinke = true, wlinkw;
static uint8_t control_request, control_status;
enum fault {
	NONE, SHORT_STATUS, ERASE_ERROR, BAD_PREPARE, SHORT_ROUTINE, DATA_ERROR, SHORT_ACK,
	BAD_ACK, FAIL_ACK, BAD_END, BAD_PREFIX, SHORT_ATTACH, WRONG_ID, BAD_REGION, BAD_RESET,
	SHORT_PATCH, BAD_PATCH, BAD_CLOCK, SHORT_VERSION
};
static enum fault fault;

void wch_usb_data_cancel(void) { ready[2] = padding_left = 0; }
bool wch_usb_data_in_busy(void) { return ready[2] != 0; }
bool wch_usb_data_in(const uint8_t *buf, uint16_t len)
{
	assert(!ready[2] && len && len <= sizeof(reply[2]));
	memcpy(reply[2], buf, len);
	padding_left = wch_flash_optional_padding();
	ready[2] = len;
	return true;
}

static int pWriteData(int dev, int ep, unsigned char *buf, unsigned long *len)
{
	assert(dev == gIndex && (ep == 1 || ep == 2) && *len <= 64);
	/* Match usb.c's independent padding OUT while the final IN is pending.
	 * Only the allowance returned by the real Flash engine may be consumed.
	 */
	if (ep == 2 && ready[2]) {
		assert(!patch && !wch_data_wanted() && *len == 64 && *len <= padding_left);
		for (unsigned int i = 0; i < *len; ++i) {
			assert(buf[i] == 0xff);
		}
		padding_left -= *len;
		padding_received += *len;
		++packets;
		return 1;
	}
	assert(!ready[ep]);
	if (ep == 1) {
		assert(*len == buf[2] + 3U);
		patch = buf[1] == 0x0a;
        if (patch) {
            assert(*len == 8);
            patch_address = (uint32_t)buf[3] << 24 | (uint32_t)buf[4] << 16 |
                            (uint32_t)buf[5] << 8 | buf[6];
        }
		if (buf[1] == 0x0b) {
			++resets;
		}
		if (control_request) {
			assert(buf[1] == 13 && buf[3] == control_request);
			memcpy(reply[1], (uint8_t[]){0x82, 13, 1, control_status}, 4);
			ready[1] = 4;
		} else {
			ready[1] = wch_execute(buf, *len, reply[1]);
		}
		assert(ready[1] && reply[1][0] == 0x82 && reply[1][1] == buf[1]);
	} else {
		assert((patch ? (*len == 2 || *len == 4) : (*len == 64 || *len == 56)) &&
		       wch_data_wanted());
		if (!patch && packets == 6) {
			last_loader_chunk = *len;
		}
		if (fault == SHORT_ROUTINE && packets == 1) {
			*len = 32;
			return 1;
		}
		if (fault == DATA_ERROR && packets == 9) {
			return 0;
		}
		wch_data_out(buf, *len);
		++packets;
	}
	wch_task();
	return 1;
}

static int pReadData(int dev, int ep, unsigned char *buf, unsigned long *len)
{
	assert(dev == gIndex && (ep == 1 || ep == 2) && ready[ep] == *len);
	if (ep == 2) {
		assert(*len == 4 && !memcmp(reply[2], (uint8_t[]){0x41, 1, 1}, 3));
		assert(patch ? (reply[2][3] == 2 || reply[2][3] == 3) : reply[2][3] == 4);
		++acks;
		padding_left = 0;
	}
	memcpy(buf, reply[ep], ready[ep]);
	ready[ep] = 0;
	if (ep == 2) {
		if (fault == SHORT_ACK) {
			*len = 3;
		} else if (fault == BAD_ACK) {
			buf[0] ^= 1;
		} else if (fault == FAIL_ACK) {
			buf[3] = 3;
		}
	} else if (fault == SHORT_ATTACH && buf[1] == 13 && *len == 8) {
		*len = 4;
	} else if (fault == WRONG_ID && buf[1] == 13 && *len == 8) {
		buf[7] ^= 1;
	} else if (fault == SHORT_VERSION && buf[1] == 13 && *len == 7) {
		*len = 5;
	} else if ((fault == BAD_CLOCK && buf[1] == 12) || (fault == BAD_REGION && buf[1] == 1) ||
		   (fault == BAD_RESET && buf[1] == 11) || (fault == BAD_PATCH && buf[1] == 10)) {
		buf[3] = 0xff;
	} else if (fault == SHORT_PATCH && buf[1] == 10) {
		*len = 3;
	} else if (fault == SHORT_STATUS && buf[1] == 6) {
		*len = 3;
	} else if (buf[1] == 2 && ((fault == ERASE_ERROR && buf[3] == 1) ||
				  (fault == BAD_PREPARE && buf[3] == 6) ||
				  (fault == BAD_END && buf[3] == 8))) {
		buf[3] = 0xff;
	}
	return 1;
}

#define ERROR_OK 0
#define ERROR_FAIL (-1)
#define LOG_ERROR(...) ((void)0)
#define LOG_WARNING(...) ((void)0)
#define LOG_INFO(...) ((void)0)
static int sp, dbgtool;
static int writeloop, pageerase = 1, riscvchip = 6;
static uint32_t chipiaddr = 0x08000000;
static uint32_t chip_type;
static bool noloadflag;
struct target { int unused; };
struct flash_bank { struct target *target; uint32_t base; };
static int target_read_u32(struct target *target, uint32_t address, uint32_t *value)
{
	assert(target && (address == 0x1ffff704 || address == 0x1ffff7c4));
	*value = load_word(address);
	return ERROR_OK;
}

static int target_read_u16(struct target *target, uint32_t address, uint16_t *value)
{
	assert(target && address == 0x1ffff7e0);
	*value = load_word(address);
	return ERROR_OK;
}

static int target_halt(struct target *target)
{
	assert(target);
	halted = true;
	return ERROR_OK;
}

static int target_read_memory(struct target *target, uint32_t addr, int width,
			      uint32_t count, uint8_t *data)
{
	assert(target && halted && width == 1 && addr == chipiaddr + 256 && count == 3);
	if (fault == BAD_PREFIX) {
		return ERROR_FAIL;
	}
	memcpy(data, flash + 256, count);
	return ERROR_OK;
}

static void readmcause(void) { abort(); }
typedef uint64_t target_addr_t;
static void execute_fence(struct target *target) { assert(target && halted); }
/* Only the Flash path should be reachable from the test. */
#define write_by_given_size(...) (abort(), ERROR_FAIL)
#include "host.inc"

static void attach_fixture(void)
{
	uint8_t response[8];

	assert(wlink_attach(response, true) == ERROR_OK);
}

#ifdef HAVE_HATHACH
#ifndef CONFIG_PROBE_WCH_SWIO
/* Compile the real riscv-013.c cache functions. The fixture supplies a
 * single DM, with the driver DMI_OP going through Multi-Probe's EP1. */
#define RISCV013_MAX_PROGBUF_SIZE 16
#define DM_PROGBUF0 0x20
#define LOG_TARGET_DEBUG(...) ((void)0)
typedef uint32_t riscv_insn_t;
typedef struct {
	riscv_insn_t progbuf_cache[RISCV013_MAX_PROGBUF_SIZE];
} dm013_info_t;
static struct target debug_target;
static unsigned int prog_writes;

static dm013_info_t *get_dm(struct target *target)
{
	static dm013_info_t info;

	assert(target == &debug_target);
	return &info;
}

static int host_dm_write(struct target *target, uint8_t addr, uint32_t value)
{
	unsigned char response, status;
	unsigned long data = 0;

	assert(target == &debug_target && addr >= DM_PROGBUF0 && addr < DM_PROGBUF0 + 8);
	++prog_writes;
	return DMI_OP(0, addr, value, 2, &response, &data, &status) &&
	       response == addr && data == value && !status ? ERROR_OK : ERROR_FAIL;
}

#define dm_write host_dm_write
#include "progbuf.inc"
#undef dm_write
#endif

/* Exercise the entire upstream writer, including its last full burst.
 * Its length field excludes the trailing FFs. Our bundled writer declares
 * a multiple of 256 instead. Check both sides of the declared range.
 */
static void check_bursts(uint32_t id, unsigned int kib)
{
	static const unsigned int sizes[] = {1, 63, 64, 65, 255, 256, 257, 620, 1023, 1024,
					    1025, 4095, 4096, 4097, 8191, 8192};
	static uint8_t sample[8192];
	unsigned int page = kib == 16 ? 64 : 256;
	unsigned int burst = kib == 16 ? 1024 : 4096;

	for (unsigned int i = 0; i < sizeof(sample); ++i) {
		sample[i] = i * 7 + 31;
	}
	for (unsigned int i = 0; i < sizeof(sizes) / sizeof(sizes[0]); ++i) {
		unsigned int count = sizes[i];
		unsigned int padded = (count + 255U) & ~255U;
		unsigned int off = kib * 1024 - padded;
		unsigned int meaningful = (count + page - 1) & ~(page - 1);
		unsigned int sent = (count + burst - 1) & ~(burst - 1);

		for (unsigned int alt = 0; alt <= 1; ++alt) {
			memset(flash, 0x5a, sizeof(flash));
			dm[0x7f] = id;
			riscvchip = kib == 16 ? 9 : 0xce;
			fault = NONE;
			padding_received = packets = acks = writeloop = 0;
			wch_init();
			attach_fixture();
			if (alt) {
				assert(alt_wlink_write(sample, off, count) == ERROR_OK);
				assert(alt_allocation && padding_received == sent - meaningful);
				free(alt_allocation);
				alt_allocation = NULL;
			} else {
				assert(wlink_write(sample, off, count) == ERROR_OK);
				assert(!padding_received);
			}
			assert(!wch_flash_active() && !ready[1] && !ready[2] && !padding_left);
			assert(acks == sent / burst && packets == (512 + (alt ? sent : padded)) / 64);
			assert(flash[off - 1] == 0x5a && !memcmp(flash + off, sample, count));
			for (unsigned int j = count; j < padded + burst; ++j) {
				assert(flash[off + j] == ((!alt && j < padded) ? 0xff : 0x5a));
			}
			assert(cfgr == 8 && ctlr == 0x8080 && !protocol_errors);
		}
	}
}
#endif

/* The driver masks the silicon revision nibble after AttachChip. Model
 * wrong ESIG, wrong capacity and an off-by-one range before any erase.
 */
static void check_fixed_flash(uint32_t id, unsigned int kb)
{
	struct target target = {0};
	struct flash_bank bank = {&target, chipiaddr};
	uint8_t sample[256];
	uint32_t size;

	memset(flash, 0x5a, sizeof(flash));
	memset(sample, 0x53, sizeof(sample));
	riscvchip = kb == 16 ? 9 : 0xce;
	dm[0x7f] = id;
	chip_type = id & 0xffffff0fU;
	pageerase = packets = acks = resets = writeloop = 0;
	fault = NONE;
	wch_init();
	attach_fixture();
	assert(ch32vx_fixed_size(&bank, &size) == ERROR_OK && size == kb);
#ifdef HAVE_HATHACH
	assert(alt_ch32vx_get_flash_size(&bank, &size) == ERROR_OK);
	if (kb == 16) {
		/* This sentinel in the original driver leads to its 512 KiB
		 * fallback at probe time. It must not become our bank size.
		 */
		assert(size == 0x7fffe);
	} else {
		assert(size == kb && alt_ch32vx_is_wlink_protect_family());
		assert(ch32vx_check_protection());
	}
#endif
	signature_id = id ^ 0x10000;
	signature_kib = kb;
	assert(ch32vx_erase(&bank, 0, 0) == ERROR_FAIL);
	assert(ch32vx_write(&bank, sample, 0, 256) == ERROR_FAIL);
	signature_id = id;
	const unsigned int invalid[] = {0, 0xffff};

	for (unsigned int i = 0; i < sizeof(invalid) / sizeof(invalid[0]); ++i) {
		signature_kib = invalid[i];
		assert(ch32vx_fixed_size(&bank, &size) == ERROR_FAIL);
#ifdef HAVE_HATHACH
		if (kb == 256) {
			assert(alt_ch32vx_get_flash_size(&bank, &size) == ERROR_FAIL);
		}
#endif
	}
	signature_kib = kb * 2;
#ifdef HAVE_HATHACH
	if (kb == 256) {
		/* The upstream code accepts a nonempty but oversized ESIG. */
		assert(alt_ch32vx_get_flash_size(&bank, &size) == ERROR_OK && size == kb * 2);
	}
#endif
	assert(ch32vx_erase(&bank, 0, 0) == ERROR_FAIL);
	assert(ch32vx_write(&bank, sample, 0, 256) == ERROR_FAIL);
	signature_id = signature_kib = 0;
	assert(ch32vx_write(&bank, sample, kb * 1024 - 255, 256) == ERROR_FAIL);
	assert(ch32vx_write(&bank, sample, UINT32_MAX, 1) == ERROR_FAIL);
	fault = SHORT_STATUS;
	assert(ch32vx_erase(&bank, 0, 0) == ERROR_FAIL);
	assert(ch32vx_write(&bank, sample, 0, 256) == ERROR_FAIL);
	assert(!resets && !writeloop && !packets && !acks && flash[0] == 0x5a);
	fault = NONE;
	assert(ch32vx_write(&bank, sample, kb * 1024 - 256, 256) == ERROR_OK);
	assert(!memcmp(flash + kb * 1024 - 256, sample, 256));
	assert(flash[kb * 1024 - 257] == 0x5a && flash[kb * 1024] == 0x5a);
	assert(packets == 12 && acks == 1 && resets == 1 && !protocol_errors);
}

#ifdef CONFIG_PROBE_WCH_SWIO
static void check_v003_breakpoints(void)
{
    struct target t = {0};
    uint8_t original[128], trap[] = {0x73, 0, 0x10, 0}, compressed[] = {2, 0x90};

    dm[0x7f] = 0x00300500;
    riscvchip = 9;
    wch_init();
    attach_fixture();
    assert(halted);
    for (unsigned i = 0; i < sizeof(original); ++i) {
        original[i] = i * 11 + 29;
    }
    memcpy(flash, original, sizeof(original));
    assert(wch_riscv_write_by_any_size(&t, 0x0800003e, 4, trap) == ERROR_OK);
    assert(patch_address == 0x1000003e && !memcmp(flash + 62, trap, 4));
    assert(!memcmp(flash, original, 62) && !memcmp(flash + 66, original + 66, 62));
    assert(wch_riscv_write_by_any_size(&t, 8, 2, compressed) == ERROR_OK);
    assert(patch_address == 0x08000008 && !memcmp(flash + 8, compressed, 2));
    assert(wch_riscv_write_by_any_size(&t, 0x08000008, 2, original + 8) == ERROR_OK);
    assert(patch_address == 0x10000008 && !memcmp(flash + 62, trap, 4));
    assert(wch_riscv_write_by_any_size(&t, 0x0800003e, 4, original + 62) == ERROR_OK);
    assert(wch_riscv_write_by_any_size(&t, 0x08003ffe, 4, trap) == ERROR_FAIL);
    assert(wch_riscv_write_by_any_size(&t, 0x08004000, 2, compressed) == ERROR_FAIL);
    assert(wch_riscv_write_by_any_size(&t, 0x08000008, 4, original + 42) == ERROR_FAIL);
    assert(!memcmp(flash, original, sizeof(original)) && halted && !protocol_errors);
    assert(!wch_flash_active() && cfgr == 8 && ctlr == 0x8080);
    puts("PASS WCH V003 target and WriteNonFullPage, double base, alias, page split, restore and bounds");
}

static void check_v003(unsigned length, bool alternate)
{
	static uint8_t sample[16384];
	uint32_t padded = (length + 255U) & ~255U;
	uint32_t offset = sizeof(sample) - padded;

	assert(length && padded <= sizeof(sample));
	memset(flash, 0x5a, sizeof(flash));
	memset(sample, 0xff, padded);
	for (unsigned i = 0; i < length; ++i) {
		sample[i] = i * 23 + 9;
	}
	dm[0x7f] = 0x00300500;
	riscvchip = 9;
	packets = acks = last_loader_chunk = writeloop = 0;
	wch_init();
	attach_fixture();
	assert(halted && sizeof(flash_op003) == 512);
#ifdef HAVE_HATHACH
	if (alternate) {
		assert(sizeof(alt_flash_op003) == 512);
		assert(alt_wlink_ready_write(offset, padded) == (pageerase ? 11 : 7));
		for (unsigned pos = 0; pos < padded; pos += 1024) {
			unsigned size = padded - pos > 1024 ? 1024 : padded - pos;

			assert(alt_wlink_fastprogram(sample + pos, size) == ERROR_OK);
		}
		alt_wlink_endprogram();
	} else
#endif
	{
		assert(!alternate && wlink_write(sample, offset, length) == ERROR_OK);
	}
	assert(!wch_flash_active() && !ready[1] && !ready[2]);
	assert(packets == (512 + padded) / 64 && acks == (padded + 1023) / 1024);
	assert(!memcmp(flash + offset, sample, padded));
	for (unsigned i = 0; i < sizeof(flash); ++i) {
		if (i < offset || i >= sizeof(sample)) {
			assert(flash[i] == 0x5a);
		}
	}
	assert(cfgr == 8 && ctlr == 0x8080 && !protocol_errors);
}

int main(void)
{
	const unsigned lengths[] = {1, 63, 64, 65, 255, 256, 257, 1023, 1024, 1025, 16383, 16384};

	for (pageerase = 0; pageerase <= 1; ++pageerase) {
		for (unsigned i = 0; i < sizeof(lengths) / sizeof(lengths[0]); ++i) {
			check_v003(lengths[i], false);
#ifdef HAVE_HATHACH
			check_v003(lengths[i], true);
#endif
		}
	}
	printf("PASS V003 WCH writer, 12 lengths, 64-byte pages, 1 KiB ACK, 07 and 0b, through 16 KiB\n");
    check_v003_breakpoints();
	for (unsigned int i = 0; i < 4; ++i) {
		check_fixed_flash(0x00300510 | (i << 16), 16);
	}
	puts("PASS V003 16 KiB host bank, four IDs, ESIG, protection, last page and range guards");
#ifdef HAVE_HATHACH
	printf("PASS V003 hathach writer, same 24 cases and adjacent guards\n");
	for (pageerase = 0; pageerase <= 1; ++pageerase) {
		check_bursts(0x00300500, 16);
	}
	puts("PASS V003 both complete wlink_write functions, 64 cases, 1 KiB bursts and FF guards");
#endif
	return 0;
}
#else
/* riscv013_write_progbuf() can skip any write whose value matches the
 * host's cache. In particular, index 2 is the cached EBREAK following
 * lw/addi. The V4 writer used to leave a LUI for its WRBSY loop there. */
static void check_debug_context(uint32_t id)
{
	static const uint32_t host_prog[] = {
		0x00042483, 0x00440413, 0x00100073, 0x1357, 0x2468, 0xdead, 0xbeef, 0xface
	};
	uint8_t data[256], ack[4], response[64];

	memset(flash, 0x5a, sizeof(flash));
	memset(data, 0x37, sizeof(data));
	dm[0x7f] = id;
	riscvchip = id == 0x30300514 ? 6 : 0x86;
	fault = NONE;
	wch_init();
	attach_fixture();
	assert(halted);
#ifdef HAVE_HATHACH
	assert(riscv013_invalidate_cached_progbuf(&debug_target) == ERROR_OK);
	prog_writes = 0;
	for (unsigned i = 0; i < 8; ++i) {
		assert(riscv013_write_progbuf(&debug_target, i, host_prog[i]) == ERROR_OK);
	}
	assert(prog_writes == 8);
#else
	memcpy(dm + 0x20, host_prog, sizeof(host_prog));
#endif
	dm[4] = 0x6235beef;
	regs[0] = 0x12345678;
	regs[1] = 0xabcdef12;
	assert(wch_flash_write_start(0, sizeof(data), WCH_WRITE_VERIFY));
	wch_flash_data(data, sizeof(data));
	assert(wch_flash_ack_pending(ack) && ack[3] == 4);
	wch_flash_ack_sent();
	assert(!memcmp(flash, data, sizeof(data)) && !wch_flash_active());
	assert(!memcmp(dm + 0x20, host_prog, sizeof(host_prog)));
	assert(dm[4] == 0x6235beef && regs[0] == 0x12345678 && regs[1] == 0xabcdef12);
	assert(wlnik_protect_check() == 5);
	assert(wlink_chip_reset() == ERROR_OK);
#ifdef HAVE_HATHACH
	/* Reload the first two instructions, leave EBREAK to OpenOCD's cache. */
	assert(riscv013_write_progbuf(&debug_target, 0, 0x0000100f) == ERROR_OK);
	assert(riscv013_write_progbuf(&debug_target, 1, 0x00100073) == ERROR_OK);
	for (unsigned i = 0; i < 3; ++i) {
		assert(riscv013_write_progbuf(&debug_target, i, host_prog[i]) == ERROR_OK);
	}
	assert(prog_writes == 12 && dm[0x22] == 0x00100073);
#endif
	assert(halted && dm[4] == 0x6235beef && !memcmp(dm + 0x20, host_prog, sizeof(host_prog)));

	/* Do not trigger the host's command by touching DATA0 or PROGBUF. */
	dm[0x18] = 1;
	assert(!wch_flash_mass_erase());
	dm[0x18] = 0;
	dm[0x16] = BIT(12);
	assert(!wch_flash_mass_erase());
	dm[0x16] = 0;
	assert(!memcmp(flash, data, sizeof(data)) && dm[4] == 0x6235beef);
	assert(!memcmp(dm + 0x20, host_prog, sizeof(host_prog)));
	dm_write(0x10, 0x40000001);
	assert(!halted && wch_execute((uint8_t[]){0x81, 11, 1, 3}, 4, response) == 4 && halted);
	assert(!memcmp(dm + 0x20, host_prog, sizeof(host_prog)));

	/* A partial snapshot must not corrupt the host's original program. */
	fail_read_at = 0x21;
	assert(!wch_flash_mass_erase() && fail_read_at == -1);
	assert(!memcmp(flash, data, sizeof(data)) && dm[4] == 0x6235beef);
	assert(!memcmp(dm + 0x20, host_prog, sizeof(host_prog)));

	/* A restore failure is visible in the last EP2 status even if the
	 * host never sends 02 08. Restore the remaining slots and stay halted. */
	fail_write_at = 0x22;
	fail_write_value = host_prog[2];
	assert(wch_flash_write_start(0, sizeof(data), WCH_WRITE));
	wch_flash_data(data, sizeof(data));
	assert(fail_write_at == -1 && wch_flash_ack_pending(ack) && ack[3] == 3);
	wch_flash_ack_sent();
	assert(halted && dm[4] == 0x6235beef && dm[0x22] != host_prog[2]);
	assert(!memcmp(dm + 0x23, host_prog + 3, 5 * sizeof(*dm)));
	assert(!wch_flash_write_end());
	assert(!protocol_errors && cfgr == 8 && ctlr == 0x8080);

	/* Replace the target while a second page is outstanding. Never copy
	 * saved registers from the removed part to the replacement. */
	assert(wch_flash_write_start(0, 2 * sizeof(data), WCH_WRITE));
	wch_flash_data(data, sizeof(data));
	assert(wch_flash_active() && !wch_flash_ack_pending(ack));
	dm[0x7f] = 0x30700518;
	memset(dm + 0x20, 0xa5, sizeof(host_prog));
	dm[4] = 0x654321ab;
	cfgr = 8;
	ctlr = 0x8080;
	wch_flash_data(data, sizeof(data));
	assert(wch_flash_ack_pending(ack) && ack[3] == 3);
	wch_flash_ack_sent();
	assert(dm[4] == 0x654321ab && halted && flash[256] == 0x5a);
	for (unsigned i = 0; i < 8; ++i) {
		assert(dm[0x20 + i] == 0xa5a5a5a5);
	}
}

static void check_v317(bool unpadded)
{
	uint8_t bytes[256];

	memset(bytes, 0x37, sizeof(bytes));
	memset(flash, 0x5a, sizeof(flash));
	dm[0x7f] = 0x3170b518;
	riscvchip = 0x86;
	fault = NONE;
	wch_init();
	attach_fixture();
	assert(halted);
	assert(wlink_speed(6000) == ERROR_OK && sp == 1);
	assert(wlink_speed(4000) == ERROR_OK && sp == 2);
	assert(wlink_speed(400) == ERROR_OK && sp == 3);
	dbgtool = 1;
	assert(wlink_speed(6000) == ERROR_OK && sp == 0xff);
	dbgtool = 0;
	for (pageerase = 0; pageerase <= 1; ++pageerase) {
		unsigned int offset = pageerase * sizeof(bytes);

		packets = acks = last_loader_chunk = writeloop = 0;
#ifdef HAVE_HATHACH
		if (unpadded) {
			assert(sizeof(alt_flash_opv317) == 440);
			assert(alt_wlink_ready_write(offset, sizeof(bytes)) == (pageerase ? 11 : 7));
			assert(alt_wlink_fastprogram(bytes, sizeof(bytes)) == ERROR_OK);
			alt_wlink_endprogram();
		} else
#endif
		{
			assert(!unpadded && sizeof(flash_op317) == 448);
			assert(wlink_write(bytes, offset, sizeof(bytes)) == ERROR_OK);
		}
		assert(packets == 11 && last_loader_chunk == (unpadded ? 56 : 64));
		assert(acks == 1 && !wch_flash_active() && !protocol_errors);
		assert(!memcmp(flash + offset, bytes, sizeof(bytes)) && flash[offset + 256] == 0x5a);
	}
	printf("PASS V317 %u-byte OpenOCD loader, speed 1/2/3/ff, 07 and 0b, two pages\n",
	       unpadded ? 440 : 448);
}

static void check_host_controls(void)
{
	struct target target = {0};
	struct flash_bank bank = {&target, chipiaddr};
	uint8_t sample[256] = {0x02, 0x90};

	gIndex = 3;
	fault = NONE;
	control_request = 9;
	control_status = 9;
	assert(wlink_output(1, true, 0) == ERROR_OK);
	control_request = 12;
	control_status = 0xff;
	assert(wlink_output(2, false, 0) == ERROR_FAIL);
	control_status = 12;
	assert(wlink_output(2, false, 0) == ERROR_OK);
	control_request = 0x15;
	control_status = 0;
	assert(wlink_output(3, false, 2) == ERROR_OK);
	assert(wlink_output(3, false, 3) == ERROR_FAIL);
	control_request = 0xee;
	assert(wlink_sdi(true) == ERROR_OK && wlink_sdi(false) == ERROR_OK);
	control_status = 0x0a;
	assert(wlink_sdi(false) == ERROR_OK && wlink_sdi(true) == ERROR_FAIL);
	control_status = 0xff;
	assert(wlink_sdi(false) == ERROR_FAIL);
	control_request = 0;
	riscvchip = 6;
	memset(flash, 0x5a, sizeof(flash));
	packets = acks = resets = writeloop = 0;
	pageerase = 1;
	wch_init();
	attach_fixture();
	assert(wlink_clean() == ERROR_OK);
	fault = SHORT_VERSION;
	assert(wlink_clean() == ERROR_FAIL);
	fault = BAD_CLOCK;
	assert(wlink_speed(4000) == ERROR_FAIL);
	for (fault = SHORT_ATTACH; fault <= BAD_REGION; ++fault) {
		assert(ch32vx_write(&bank, sample, 0, sizeof(sample)) == ERROR_FAIL);
		assert(!resets && !writeloop && !packets && !acks && flash[0] == 0x5a);
	}
	for (fault = SHORT_PATCH; fault <= BAD_PATCH; ++fault) {
		assert(WriteNonFullPage(0, sample, 2) == ERROR_FAIL);
		assert(!packets && !acks && flash[0] == 0x5a);
		wch_flash_write_end();
	}
	fault = BAD_RESET;
	assert(ch32vx_write(&bank, sample, 0, sizeof(sample)) == ERROR_FAIL);
	assert(resets == 1 && !writeloop && !memcmp(flash, sample, sizeof(sample)));
	fault = NONE;
	fail_write_at = 0x10;
	fail_write_value = 0x80000001;
	assert(wlink_chip_reset() == ERROR_FAIL && resets == 1);
	gIndex = 0;
	puts("PASS index 3, power/RST/SDI, bad version/clock/attach/ID/region/patch/reset");
}

static void check_software_breakpoints(void)
{
    struct target t = {0};
	uint8_t original[512], trap[4] = {0x73, 0, 0x10, 0}, compressed[2] = {2, 0x90};

	for (unsigned i = 0; i < sizeof(original); ++i) {
		original[i] = 13 + i * 17;
	}
	memcpy(flash, original, sizeof(original));
	fault = NONE;
	wch_init();
	attach_fixture();
	assert(halted);
    assert(wch_riscv_write_by_any_size(&t, 0x080000fe, 4, trap) == ERROR_OK);
    assert(patch_address == 0x080000fe);
	assert(!memcmp(flash, original, 254) && !memcmp(flash + 254, trap, 4));
	assert(!memcmp(flash + 258, original + 258, sizeof(original) - 258));
	assert(WriteNonFullPage(14, compressed, 2) == ERROR_OK);
	assert(!memcmp(flash + 14, compressed, 2) && !memcmp(flash + 254, trap, 4));
	assert(WriteNonFullPage(254, original + 254, 4) == ERROR_OK);
	assert(WriteNonFullPage(14, original + 14, 2) == ERROR_OK);
	assert(WriteNonFullPage(8, original + 20, 4) == ERROR_FAIL);
	assert(WriteNonFullPage(sizeof(flash) - 2, trap, 4) == ERROR_FAIL);
    assert(WriteNonFullPage(0x08000008, trap, 4) == ERROR_FAIL);
	dm[0x7f] = 0x30700518; /* A different MCU after attach must be rejected. */
	assert(WriteNonFullPage(8, trap, 4) == ERROR_FAIL);
	dm[0x7f] = 0x30520518;
	assert(!memcmp(flash, original, sizeof(original)) && !protocol_errors && halted);
	assert(cfgr == 8 && ctlr == 0x8080 && !wch_flash_active());
	assert(regs[0] == 0x12345678 && regs[1] == 0xabcdef12);
	printf("PASS WCH WriteNonFullPage two coexisting breakpoints, page split, removal, bounds and chip change\n");
}

static void check_transfers(void)
{
	struct target target = {0};
	struct flash_bank bank = {&target, chipiaddr};
	uint8_t sample[8192];

	memset(sample, 0x3b, sizeof(sample));
	for (fault = NONE; fault <= BAD_PREFIX; ++fault) {
		memset(flash, 0x5a, sizeof(flash));
		packets = acks = resets = writeloop = 0;
		pageerase = 1;
		wch_init();
		if (fault == ERASE_ERROR || fault == SHORT_STATUS) {
			attach_fixture();
			pageerase = 0;
			assert(ch32vx_erase(&bank, 0, 0) == ERROR_FAIL);
			if (fault == SHORT_STATUS) {
				assert(flash[0] == 0x5a);
			}
		}
		if (fault == ERASE_ERROR) {
			continue;
		}
		if (fault == NONE) {
			/* The original last full burst copied the first byte beyond
			 * an 8191-byte input. Its value must never reach flash. */
			assert(ch32vx_write(&bank, sample, 0, 8191) == ERROR_OK);
			assert(!memcmp(flash, sample, 8191) && flash[8191] == 0xff && flash[8192] == 0x5a);
			assert(acks == 2 && resets == 1);
			writeloop = 0;
			memset(sample, 0x77, 5);
			assert(ch32vx_write(&bank, sample, 259, 5) == ERROR_OK);
			assert(flash[256] == 0x3b && flash[258] == 0x3b && !memcmp(flash + 259, sample, 5));
			continue;
		}
		uint32_t offset = fault == BAD_PREFIX ? 259 : 0;

		assert(ch32vx_write(&bank, sample, offset, 512) == ERROR_FAIL);
		assert(!resets && !writeloop && !ready[1] && !ready[2]);
		if (fault <= DATA_ERROR || fault == BAD_PREFIX) {
			assert(flash[0] == 0x5a);
		}
		wch_flash_write_end();
	}
	assert(!protocol_errors);
	printf("PASS WCH transfer errors, no reset on failure, 8191-byte padding and unaligned prefix\n");
}

int main(int argc, char **argv)
{
	static uint8_t bytes[sizeof(flash)];
	unsigned long len;

	assert(argc == 2 && sizeof(flash_op307) == 512);
	FILE *file = fopen(argv[1], "rb");

	assert(file);
	memset(bytes, 0xff, sizeof(bytes));
	size_t n = fread(bytes, 1, sizeof(bytes), file);
	size_t padded = (n + 255U) & ~255U;

	assert(n && fgetc(file) == EOF && !ferror(file));
	fclose(file);
	memset(flash, 0x5a, sizeof(flash));
	dm[0x7f] = 0x30520518;
	regs[0] = 0x12345678;
	regs[1] = 0xabcdef12;
	wch_init();
	attach_fixture();
	assert(halted);
	read_protected = true;
	assert(wlnik_protect_check() == 4);
	read_protected = false;
	assert(wlnik_protect_check() == 5);
	assert(wlink_write(bytes, 0, padded) == ERROR_OK);
	assert(!wch_flash_active() && !ready[1] && !ready[2]);
	assert(packets == (512 + padded) / 64 && acks == (padded + 4095) / 4096);
	assert(!memcmp(bytes, flash, padded));
	for (size_t i = padded; i < sizeof(flash); ++i) {
		assert(flash[i] == 0x5a);
	}
	assert(wlink_chip_reset() == ERROR_OK);
	assert(halted);
	len = 4;
	pWriteData(0, 1, (uint8_t[]){0x81, 0x0d, 1, 0xff}, &len);
	pReadData(0, 1, (uint8_t[4]){0}, &len);
	assert(!halted && !protocol_errors && cfgr == 8 && ctlr == 0x8080);
	assert(regs[0] == 0x12345678 && regs[1] == 0xabcdef12);
	printf("PASS WCH host routines -> Multi-Probe -> mock 305FB: %zu bytes, "
	       "%u data packets, %u ACKs, reset/halt and detach\n", n, packets, acks);
	check_host_controls();
	check_transfers();
	check_software_breakpoints();
	check_debug_context(0x30300514);
	check_debug_context(0x3170b518);
	puts("PASS V303/V317 cached PROGBUF, DATA0, s0/s1, reset halt, busy and autoexec guards");
	puts("PASS V303/V317 partial save, failed restore on last ACK, no restore after target change");
	check_v317(false);
	const uint32_t ids[] = {0x20500510, 0x20510510, 0x20520510, 0x20540510};

	for (unsigned int i = 0; i < sizeof(ids) / sizeof(ids[0]); i++) {
		check_fixed_flash(ids[i], 256);
	}
	puts("PASS V205 256 KiB WCH host bank, four IDs, ESIG, protection, last page and range guards");
#ifdef HAVE_HATHACH
	assert(sizeof(flash_op643) == 512 && sizeof(alt_flash_op643) == sizeof(flash_op643));
	puts("PASS hathach riscv013_write_progbuf via EP1 on V303/V317, cached EBREAK without rewriting slot 2");
	assert(!memcmp(alt_flash_op643, flash_op643, sizeof(flash_op643)));
	puts("PASS V205 flash_op643 all 512 bytes match hathach 4c9931a");
	puts("PASS V205 both NOR readers reject 0 and FFFF, kit also rejects 512 KiB");
	for (pageerase = 0; pageerase <= 1; ++pageerase) {
		for (unsigned int i = 0; i < sizeof(ids) / sizeof(ids[0]); ++i) {
			check_bursts(ids[i], 256);
		}
	}
	puts("PASS V205 both complete wlink_write functions, 256 cases, 4 KiB bursts and FF guards");
	check_v317(true);
#endif
	return 0;
}
#endif /* CONFIG_PROBE_WCH_SWIO */
