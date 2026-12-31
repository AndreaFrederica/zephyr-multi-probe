/* SPDX-License-Identifier: Apache-2.0 */
/* WCH EVT halfword programming and the actual LinkDAP program path.
 * The two sides meet at the memory bus, with AP access size and lane
 * selection checked independently of the byte array comparison.
 */
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#define SWD_READ 2U
#define SWD_RDBUFF 14U
#define BIT(n) (1U << (n))
#define ARRAY_SIZE(x) (sizeof(x) / sizeof((x)[0]))
#define k_uptime_get_32() 0U
static uint8_t family;
static bool op(uint8_t req, uint32_t *word);

static uint16_t sys_get_le16(const uint8_t *p)
{
	return p[0] | p[1] << 8;
}

static uint32_t sys_get_le32(const uint8_t *p)
{
	return sys_get_le16(p) | (uint32_t)sys_get_le16(p + 2) << 16;
}

#include "arm_probe.inc"

static uint8_t probe[ARM_BLOCK], expected[ARM_BLOCK];
static uint32_t base, chip, tar, result, control, sdk_control, width = 0x23000002;
static unsigned int keys, writes, sdk_keys;

static void key(unsigned int *count, uint32_t *ctl, uint32_t value)
{
	assert(value == (*count ? 0xcdef89ab : 0x45670123));
	if (++*count == 2) {
		*ctl &= ~F_LOCK;
	}
}

static void halfword(uint8_t *p, uint32_t ctl, uint32_t addr, uint16_t value)
{
	assert(ctl == F_PG && addr >= base && addr - base <= ARM_BLOCK - 2 && !(addr & 1));
	p[addr - base] = value;
	p[addr - base + 1] = value >> 8;
}

static void sdk_key(uint32_t data)
{
	key(&sdk_keys, &sdk_control, data);
}

static void sdk_half(uint32_t addr, uint16_t data)
{
	halfword(expected, sdk_control, addr, data);
}

typedef enum { FLASH_COMPLETE } FLASH_Status;
static FLASH_Status FLASH_WaitForLastOperation(uint32_t timeout)
{
	return FLASH_COMPLETE;
}

#include "arm_sdk.inc"

static bool op(uint8_t req, uint32_t *word)
{
	switch (req) {
	case AP_CSW:
		assert(*word == 0x23000001 || *word == 0x23000002);
		width = *word;
		break;
	case AP_TAR:
		tar = *word;
		break;
	case AP_DRW | SWD_READ:
		assert(width == 0x23000002);
		if (tar == 0x1ffff704) {
			result = chip;
		} else if (tar == CTLR || tar == STATR) {
			result = tar == CTLR ? control : 0;
		} else {
			assert(tar >= base && tar - base <= ARM_BLOCK - 4 && !(tar & 3));
			result = sys_get_le32(probe + tar - base);
		}
		break;
	case SWD_RDBUFF:
		*word = result;
		break;
	case AP_DRW:
		if (width == 0x23000001) {
			halfword(probe, control, tar, *word >> ((tar & 2U) * 8));
			writes++;
		} else if (tar == KEYR) {
			key(&keys, &control, *word);
		} else {
			assert(tar == CTLR && (*word == F_PG || *word == F_LOCK));
			control = *word;
		}
		break;
	default:
		return false;
	}
	return true;
}

static void test_block(uint32_t addr)
{
	uint8_t data[ARM_BLOCK];

	base = addr;
	control = sdk_control = F_LOCK;
	keys = sdk_keys = writes = 0;
	memset(probe, 0xff, sizeof(probe));
	memset(expected, 0xff, sizeof(expected));
	FLASH_Unlock();
	for (unsigned int i = 0; i < ARM_BLOCK; i += 2) {
		data[i] = 0x9b ^ i;
		data[i + 1] = i + 31;
		assert(FLASH_ProgramHalfWord(base + i, sys_get_le16(data + i)) == FLASH_COMPLETE);
	}
	FLASH_Lock();
	assert(program(base, data));
	assert(control == F_LOCK && sdk_control == F_LOCK && keys == 2 && sdk_keys == 2);
	assert(writes == 64 && width == 0x23000002 && !memcmp(probe, expected, ARM_BLOCK));
	keys = writes = 0;
	assert(program(base, data) && !writes);
	keys = 0;
	data[ARM_BLOCK - 1] ^= 1;
	assert(!program(base, data) && !keys && !writes && !memcmp(probe, expected, ARM_BLOCK));
}

int main(void)
{
	const uint32_t ids[] = {
#include "arm_ids.inc"
	};
	uint32_t id;

	family = F20X;
	for (unsigned int i = 0; i < ARRAY_SIZE(ids); i++) {
		for (unsigned int r = 0; r < 16; r++) {
			chip = ids[i] | (r << 4);
			assert(identify(&id) && id == chip);
		}
		chip ^= 1;
		assert(!identify(&id));
	}
	puts("PASS F20x DBGMCU vs LinkDAP, 12 IDs, 192 revisions and 12 invalid suffixes");
	test_block(FLASH_BASE);
	test_block(FLASH_BASE + 64 * 1024 - ARM_BLOCK);
	puts("PASS F20x SDK vs LinkDAP, 128 halfword writes, both AP lanes, relock, skip and conflict");
	return 0;
}
