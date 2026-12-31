/* SPDX-License-Identifier: Apache-2.0 */
/* CH32F10x/F20x operations used on WCH-LinkUtility's 02/83 bulk pair.
 * Drive the shared ADIv5 SWD wire layer. No host-provided code is run.
 */
#include <string.h>
#include "linkdap.h"

#define DP_IDCODE  0x02
#define DP_ABORT   0x00
#define DP_CTRL    0x04
#define DP_SELECT  0x08
#define AP_CSW     0x01
#define AP_TAR     0x05
#define AP_DRW     0x0d
#define F10X       4
#define F20X       8
#define OBR        0x4002201cU
#define ESIG_SIZE  0x1ffff7e0U
#define ESIG_UID   0x1ffff7e8U
#define SCB_AIRCR  0xe000ed0cU
#define DHCSR      0xe000edf0U
#define FLASH_BASE 0x08000000U
#define KEYR       0x40022004U
#define STATR      0x4002200cU
#define CTLR       0x40022010U
#define F_LOCK     BIT(7)
#define F_STRT     BIT(6)
#define F_MER      BIT(2)
#define F_PG       BIT(0)
#define F_ERRORS   (BIT(2) | BIT(4))
#define F_BUSY     BIT(0)
#define ARM_BLOCK  128U

enum phase { IDLE, LOADER, PROGRAM, COMPARE, READ, READ_DONE };
static struct {
	enum phase phase;
	uint32_t address, length, offset, last;
	uint32_t chip;
	uint8_t block[ARM_BLOCK];
} transfer;

static uint8_t family;
static uint32_t period_ns;
static struct dap_session wire;

void linkdap_reset(void)
{
	if (wire.port && transfer.phase != IDLE && transfer.phase != LOADER) {
		dap_disconnect(&wire);
	}
	memset(&transfer, 0, sizeof(transfer));
	family = 0;
	period_ns = 0;
}

bool linkdap_active(void)
{
	return transfer.phase != IDLE;
}

bool linkdap_expired(void)
{
	return linkdap_active() && k_uptime_get_32() - transfer.last >= 5000U;
}

static bool op(uint8_t req, uint32_t *word)
{
	wire.started = k_uptime_get_32();
	return swd_transfer(&wire, req, word) == SWD_OK;
}

static bool put(uint8_t req, uint32_t word)
{
	return op(req, &word);
}

static bool mem_read(uint32_t addr, uint32_t *value)
{
	/* AP reads are posted. DP.RDBUFF contains the requested data. */
	return put(AP_TAR, addr) && op(AP_DRW | SWD_READ, value) && op(SWD_RDBUFF, value);
}

static bool mem_write(uint32_t addr, uint32_t value)
{
	return put(AP_TAR, addr) && put(AP_DRW, value) && op(SWD_RDBUFF, &value);
}

static bool identify(uint32_t *chip)
{
	if (family == F10X) {
		return mem_read(0x1ffff884, chip) && (*chip == 0x20004102 || *chip == 0x2000410f);
	}
	if (family != F20X || !mem_read(0x1ffff704, chip)) {
		return false;
	}
	/* CH32F20x EVT DBGMCU_GetCHIPID, with the revision nibble masked. */
	switch (*chip & 0xffffff0fU) {
	case 0x20700408: case 0x20500408: case 0x20300404: case 0x20310404:
	case 0x20320404: case 0x20330404: case 0x20300400: case 0x20310400:
	case 0x20320400: case 0x20330400: case 0x2080040c: case 0x2081040c:
		return true;
	default:
		return false;
	}
}

static bool connect_target(uint32_t *chip)
{
	/* SWJ line reset, JTAG-to-SWD, line reset, then idle clocks. */
	static const uint8_t wake[] = {0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff,
				       0x9e, 0xe7, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff,
				       0xff, 0xff, 0};
	uint32_t word;

	port_period(wire.port, period_ns);
	wire.started = k_uptime_get_32();
	wire.idle = 8;
	swd_sequence(wire.port, 8 * sizeof(wake), wake, NULL);
	if (!op(DP_IDCODE, &word) || (word & 0xfff) != 0x477 ||
	    !put(DP_ABORT, 0x1e) || !put(DP_SELECT, 0) || !put(DP_CTRL, 0x50000000)) {
		return false;
	}
	for (int i = 0; i < 50; ++i) {
		if (!op(DP_CTRL | SWD_READ, &word)) {
			return false;
		}
		if ((word & 0xa0000000) == 0xa0000000) {
			/* AP0, 32-bit accesses with explicit TAR for every word. */
			return put(AP_CSW, 0x23000002) && identify(chip);
		}
	}
	return false;
}

static size_t response(uint8_t *r, uint8_t cmd, uint8_t status)
{
	r[0] = 0x82;
	r[1] = cmd;
	r[2] = 1;
	r[3] = status;
	return 4;
}

static size_t error(uint8_t *r)
{
	memcpy(r, (uint8_t[]){0x81, 0x55, 1, 1}, 4);
	return 4;
}

static bool readable(uint32_t *size)
{
	uint32_t obr, kb;

	if (!mem_read(OBR, &obr) || (obr & 3) || !mem_read(ESIG_SIZE, &kb)) {
		return false;
	}
	kb &= 0xffff;
	if (!kb || kb > (family == F10X ? 64 : 288)) {
		return false;
	}
	*size = kb * 1024;
	return true;
}

static bool wait_idle(void)
{
	uint32_t at = k_uptime_get_32(), status;

	do {
		if (!mem_read(STATR, &status)) {
			return false;
		}
		if (!(status & F_BUSY)) {
			return !(status & F_ERRORS);
		}
	} while (k_uptime_get_32() - at < 3000U);
	return false;
}

static bool halt_core(void)
{
	uint32_t status;

	if (!mem_write(DHCSR, 0xa05f0003)) {
		return false;
	}
	for (int i = 0; i < 50; i++) {
		if (!mem_read(DHCSR, &status)) {
			return false;
		}
		if (status & BIT(17)) {
			return true;
		}
	}
	return false;
}

static bool unlock(void)
{
	uint32_t ctl;

	if (!wait_idle() || !mem_read(CTLR, &ctl)) {
		return false;
	}
	if (ctl & F_LOCK) {
		return mem_write(KEYR, 0x45670123) && mem_write(KEYR, 0xcdef89ab) &&
		       mem_read(CTLR, &ctl) && !(ctl & F_LOCK);
	}
	return true;
}

static bool erase(void)
{
	uint32_t size;

	if (!readable(&size) || !halt_core()) {
		return false;
	}
	bool ok = unlock() && mem_write(CTLR, F_MER) && mem_write(CTLR, F_MER | F_STRT) &&
		  wait_idle();

	return mem_write(CTLR, F_LOCK) && ok;
}

static bool compare(uint32_t addr, const uint8_t *data, uint32_t len)
{
	for (uint32_t i = 0; i < len; i += 4) {
		uint32_t value;

		if (!mem_read(addr + i, &value) || value != sys_get_le32(data + i)) {
			return false;
		}
	}
	return true;
}

/* The command stream is paced in 128-byte chunks, including on devices
 * with 256-byte fast pages. Use normal halfword programming to preserve
 * every byte outside the transfer. Never expand a write into an erase. */
static bool program(uint32_t addr, const uint8_t *data)
{
	uint32_t old[ARM_BLOCK / 4];

	for (uint32_t i = 0; i < ARRAY_SIZE(old); i++) {
		if (!mem_read(addr + 4 * i, &old[i])) {
			return false;
		}
		for (unsigned int lane = 0; lane <= 1; lane++) {
			uint16_t prev = old[i] >> (lane * 16);
			uint16_t next = sys_get_le16(data + 4 * i + lane * 2);

			if (prev != 0xffff && prev != next) {
				return false;
			}
		}
	}
	bool ok = unlock() && mem_write(CTLR, F_PG);

	for (uint32_t i = 0; ok && i < ARM_BLOCK; i += 2) {
		uint32_t half = sys_get_le16(data + i);
		unsigned int shift = (i & 2) * 8;

		if ((uint16_t)(old[i / 4] >> shift) == half) {
			continue;
		}
		/* Select halfword width on the AP. STATR and CTLR need word writes. */
		ok = put(AP_CSW, 0x23000001) && mem_write(addr + i, half << shift) &&
		     put(AP_CSW, 0x23000002) && wait_idle();
	}
	return put(AP_CSW, 0x23000002) && mem_write(CTLR, F_LOCK) && ok &&
	       compare(addr, data, ARM_BLOCK);
}

static void finish(void)
{
	if (transfer.phase != LOADER) {
		dap_disconnect(&wire);
	}
	transfer.phase = IDLE;
	transfer.length = 0;
}

static size_t ack(uint8_t *r, uint8_t status)
{
	memcpy(r, (uint8_t[]){0x41, 1, 1, status}, 4);
	return 4;
}

static size_t consume(const uint8_t *q, size_t len, uint8_t *r)
{
	if (transfer.phase == LOADER) {
		/* Only count the algorithm transfer. Never copy it to the target. */
		if (len != MIN(64U, transfer.length - transfer.offset)) {
			finish();
			return error(r);
		}
		transfer.offset += len;
		if (transfer.offset == transfer.length) {
			finish();
		}
		return 0;
	}
	bool verify = transfer.phase == COMPARE;
	bool ok = len == 64 && len <= transfer.length - transfer.offset;

	if (ok && verify) {
		ok = compare(transfer.address + transfer.offset, q, len);
	} else if (ok && transfer.phase == PROGRAM) {
		uint32_t pos = transfer.offset % ARM_BLOCK;

		memcpy(transfer.block + pos, q, len);
		if (pos + len == ARM_BLOCK) {
			ok = program(transfer.address + transfer.offset - pos, transfer.block);
		}
	} else {
		ok = false;
	}
	if (!ok) {
		finish();
		return ack(r, verify ? 5 : 3);
	}
	transfer.offset += len;
	if (transfer.offset == transfer.length) {
		finish();
		return ack(r, 4);
	}
	return verify || transfer.offset % ARM_BLOCK == 0 ? ack(r, 1) : 0;
}

size_t linkdap_next(uint8_t *r)
{
	if (transfer.phase == READ_DONE) {
		finish();
		return ack(r, 4);
	}
	if (transfer.phase != READ) {
		return 0;
	}
	uint32_t n = MIN(64U, transfer.length - transfer.offset);

	for (uint32_t i = 0; i < n;) {
		uint32_t addr = transfer.address + transfer.offset + i;
		uint32_t value;

		if (!mem_read(addr & ~3U, &value)) {
			finish();
			return error(r);
		}
		for (uint32_t b = addr & 3U; b < 4 && i < n; b++) {
			r[i++] = value >> (8 * b);
		}
	}
	transfer.offset += n;
	if (transfer.offset == transfer.length) {
		transfer.phase = READ_DONE;
	}
	transfer.last = k_uptime_get_32();
	return n;
}

static bool valid_region(uint32_t addr, uint32_t len)
{
	uint32_t size;

	return addr >= FLASH_BASE && len && readable(&size) && addr - FLASH_BASE < size &&
	       len <= size - (addr - FLASH_BASE);
}

static size_t execute(uint8_t *r, uint8_t cmd, uint8_t sub, uint32_t chip)
{
	uint32_t value;

	if (cmd == 0x11) {
		if (!mem_read(ESIG_SIZE, &value)) {
			return error(r);
		}
		sys_put_be32(value, r);
		for (int i = 0; i < 3; ++i) {
			if (!mem_read(ESIG_UID + i * 4, &value)) {
				return error(r);
			}
			sys_put_be32(value, r + 4 + i * 4);
		}
		sys_put_be32(chip, r + 16);
		return 20;
	}
	if (cmd == 6 && mem_read(OBR, &value) && !(value & 1)) {
		return response(r, cmd, value & BIT(1) ? 1 : sub == 1 ? 2 : 0);
	}
	if (cmd == 13 && mem_read(OBR, &value) && !(value & 1)) {
		return response(r, cmd, sub == 0x17 ? (value >> 7) & 7 : (value >> 8) & 3);
	}
	if (cmd == 11 && mem_read(SCB_AIRCR, &value) && mem_write(DHCSR, 0xa05f0001) &&
	    mem_write(SCB_AIRCR, 0x05fa0004 | (value & 0x700))) {
		return response(r, cmd, 0);
	}
	if (cmd == 2 && sub == 1) {
		transfer.length = 0;
		return erase() ? response(r, cmd, sub) : error(r);
	}
	if (cmd == 2 && transfer.chip == chip && valid_region(transfer.address, transfer.length)) {
		if (sub == 2 || sub == 4) {
			if ((transfer.address | transfer.length) & (ARM_BLOCK - 1U)) {
				return error(r);
			}
			/* Combined program+verify sends 04 then 02. Always verify writes. */
			if (sub == 4) {
				return response(r, cmd, sub);
			}
			if (!halt_core()) {
				return error(r);
			}
			transfer.phase = PROGRAM;
		} else if (sub == 3 && !((transfer.address & 3U) || (transfer.length & 63U))) {
			transfer.phase = COMPARE;
		} else if (sub == 6) {
			transfer.phase = READ;
		} else {
			return error(r);
		}
		transfer.offset = 0;
		return response(r, cmd, sub);
	}
	return error(r);
}

static bool supported(uint8_t cmd, uint8_t sub)
{
	switch (cmd) {
	case 2:
		return (sub >= 1 && sub <= 4) || sub == 6;
	case 6:
		return sub == 1 || sub == 4;
	case 11:
		return sub == 0;
	case 13:
		return sub == 4 || sub == 0x17;
	case 0x11:
		return sub == family;
	default:
		return false;
	}
}

size_t linkdap_command(struct dap_session *dap, const uint8_t *q, size_t len, uint8_t *r)
{
	if (linkdap_active()) {
		size_t result = consume(q, len, r);

		transfer.last = k_uptime_get_32();
		return result;
	}
	if (len < 4 || q[0] != 0x81 || q[2] != len - 3) {
		return response(r, 0x81, 0xff);
	}
	uint8_t cmd = q[1], sub = q[3];

	if (cmd == 12 && len == 5 && (sub == F10X || sub == F20X)) {
		static const uint32_t hz[] = {0, 6000000, 4000000, 400000};
		/* Studio's Default (CLKSpeed=4) translates to 0xff on the
		 * wire. Reset to High, the same default as the RV backend.
		 * The explicit 1/2/3 choices retain their original meaning.
		 */
		uint8_t speed = q[4] == 0xff ? 1 : q[4];

		if (!speed || speed >= ARRAY_SIZE(hz)) {
			return response(r, 0x81, 0xff);
		}
		period_ns = DIV_ROUND_UP(1000000000U, hz[speed]);
		family = sub;
		transfer.length = 0;
		return response(r, cmd, 1);
	}
	bool region = cmd == 1 && len == 11;

	if (family && cmd == 2 && len == 4 && sub == 5) {
		transfer.phase = LOADER;
		transfer.last = k_uptime_get_32();
		transfer.offset = 0;
		transfer.length = family == F10X ? 628 : 476;
		return response(r, cmd, sub);
	}
	if (!family || (!region && (len != 4 || !supported(cmd, sub)))) {
		return response(r, 0x81, 0xff);
	}
	if (region) {
		transfer.length = 0;
	}
	if (port_acquire(dap->port, PORT_USB, PORT_SWD)) {
		return error(r);
	}
	dap_init(&wire, dap->port, PORT_USB, 64);
	uint32_t chip;
	size_t n = error(r);

	if (connect_target(&chip)) {
		if (region) {
			uint32_t addr = sys_get_be32(q + 3);
			uint32_t size = sys_get_be32(q + 7);

			if (valid_region(addr, size)) {
				transfer.chip = chip;
				transfer.address = addr;
				transfer.length = size;
				n = response(r, cmd, 1);
			}
		} else {
			n = execute(r, cmd, sub, chip);
		}
	}
	if (!linkdap_active()) {
		dap_disconnect(&wire);
	} else {
		transfer.last = k_uptime_get_32();
	}
	return n;
}
