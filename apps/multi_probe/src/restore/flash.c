/* SPDX-License-Identifier: Apache-2.0 */
/* CH32V305FBP6. Follow the WCH V30x fast erase/program sequence. No mass
 * erase, option byte, unprotect, debug-port or target power operations. */
#include "worker.h"

#define KEYR REG32(0x40022004)
#define STATR REG32(0x4002200c)
#define CTLR REG32(0x40022010)
#define ADDR REG32(0x40022014)
#define OBR REG32(0x4002201c)
#define WPR REG32(0x40022020)
#define MODEKEYR REG32(0x40022024)
#define LOCKS 0x8080u
#define ERASE 0x20000u
#define PROGRAM 0x10000u
#define START 0x40u
#define PGSTART 0x200000u
#define ERRORS 0x14u /* PGERR and WRPRTERR */
#define EOP 0x20u
#define ERASED 0xe339e339u

uint32_t device_id(void)
{
	return REG32(0x1ffff704);
}

void read_uid(uint8_t uid[12])
{
	for (unsigned int i = 0; i < 3; ++i) {
		put32(uid + 4 * i, REG32(0x1ffff7e8 + 4 * i));
	}
}

bool board_ok(void)
{
	uint32_t a = REG32(0x1ffff7e8), b = REG32(0x1ffff7ec);

	return (device_id() & 0xffffff0fu) == 0x30520508u && REG16(0x1ffff7e0) == 128 &&
	       (a != b || (a && a != UINT32_MAX && a != ERASED)) && !(OBR & 3) &&
	       WPR == UINT32_MAX;
}

bool pressed(void)
{
	return !(REG32(0x40011008) & (1u << 7));
}

const uint8_t *code_at(uint32_t offset)
{
	return (const uint8_t *)(uintptr_t)(CODE_BASE + offset);
}

static bool wait_idle(uint32_t mask)
{
	for (unsigned int i = 0; i < 4000000; ++i) {
		uint32_t status = STATR;

		if (!(status & mask)) {
			return !(status & ERRORS);
		}
	}
	return false;
}

static bool matches(uint32_t address, const uint8_t *data)
{
	/* CH32V30x may return E339 per erased halfword. Allow that or all
	 * ones only for a uniformly blank page. Verify actual data exactly. */
	uint32_t blank = REG32(address);

	if (!data && blank != ERASED && blank != UINT32_MAX) {
		return false;
	}
	for (unsigned int i = 0; i < PAGE; i += 4) {
		if (REG32(address + i) != (data ? get32(data + i) : blank)) {
			return false;
		}
	}
	return true;
}

bool page_replace(uint32_t offset, const uint8_t *data)
{
	uint32_t address = CODE_BASE + offset;
	uint32_t timing = CTLR & 0x03000000u; /* access clock and enhanced read mode */
	bool ok = false;

	if (offset >= LIMIT || offset % PAGE || (data && offset > MARK) ||
	    !board_ok() || !wait_idle(3)) {
		return false;
	}
	if (matches(address, data)) {
		return true;
	}
	if (CTLR & 0x80) {
		KEYR = 0x45670123;
		KEYR = 0xcdef89ab;
	}
	if (CTLR & 0x8000) {
		MODEKEYR = 0x45670123;
		MODEKEYR = 0xcdef89ab;
	}
	if (CTLR & LOCKS) {
		goto out;
	}
	STATR = EOP;
	CTLR = timing | ERASE;
	ADDR = address;
	CTLR = timing | ERASE | START;
	if (!wait_idle(3)) {
		goto out;
	}
	CTLR = timing;
	if (!matches(address, NULL)) {
		goto out;
	}
	if (data) {
		STATR = EOP;
		CTLR = timing | PROGRAM;
		if (!wait_idle(3)) {
			goto out;
		}
		for (int i = 0; i < (int)PAGE; i += 4) {
			REG32(address + i) = get32(data + i);
			if (!wait_idle(2)) {
				goto out;
			}
		}
		CTLR = timing | PROGRAM | PGSTART;
		if (!wait_idle(3)) {
			goto out;
		}
		CTLR = timing;
	}
	__asm__ volatile("fence iorw, iorw" ::: "memory");
	ok = matches(address, data);
out:
	CTLR = timing | LOCKS;
	return ok && (CTLR & LOCKS) == LOCKS;
}
