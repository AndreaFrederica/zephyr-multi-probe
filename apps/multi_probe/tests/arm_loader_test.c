/* SPDX-License-Identifier: Apache-2.0 */
/* Host-only smoke and failure tests for the optional Cortex-M3 fixture. */
#include "arm_loader.h"
#include <assert.h>
#include <stdio.h>
#include <string.h>

#ifdef NDEBUG
#error This test needs assertions enabled
#endif

#define F103 0x20004102U
#define F203 0x20310410U
#define SRAM 0x20000000U
#define FLASH 0x08000000U
#define PAGE 256U

static struct {
	uint32_t regs[21];
	uint16_t code[ARM_LOADER_RAM / 2];
	uint8_t flash[ARM_LOADER_FLASH];
} target, before;

static void prepare(uint32_t chip, unsigned int offset)
{
	uint16_t *out = target.code;
	uint32_t *regs = target.regs;

	memset(&target, 0, sizeof(target));
	memset(target.flash, 0x5a, sizeof(target.flash));
	memset(target.flash + offset, 0xff, PAGE);
	regs[0] = FLASH + offset;
	regs[1] = PAGE;
	regs[2] = 0x40022010U;
	regs[3] = 0x10000;
	regs[4] = chip == F103 ? 0x10040 : 0x210000;
	regs[5] = 0x17263540;
	regs[13] = SRAM + ARM_LOADER_RAM;
	regs[15] = SRAM;
	/* Original unrolled Thumb fixture. R6 holds zero. */
	*out++ = 0x6013; /* str r3, [r2] */
	for (int i = 0; i < 64; ++i) {
		*out++ = 0x6005; /* str r5, [r0] */
		*out++ = 0x3004; /* adds r0, #4 */
		*out++ = 0x3501; /* adds r5, #1 */
		if ((chip == F103 && i == 31) || i == 63) {
			*out++ = 0x6014; /* str r4, [r2] */
		}
	}
	*out++ = 0x6016; /* str r6, [r2] */
	*out = 0xbe00;   /* bkpt #0 */
}

static void run(uint32_t id, bool want)
{
	before = target;
	assert(arm_loader_page(target.regs, target.code, target.flash, id) == want);
	if (!want) {
		assert(memcmp(&target, &before, sizeof(target)) == 0);
		return;
	}
	for (unsigned int i = 0; i < PAGE; i += 4) {
		uint32_t word = before.regs[5] + i / 4;

		memcpy(before.flash + (before.regs[0] - FLASH) + i, &word, sizeof(word));
	}
	assert(memcmp(target.flash, before.flash, sizeof(target.flash)) == 0);
	assert(target.regs[0] == before.regs[0] + PAGE);
	assert(target.regs[17] == before.regs[13]);
	assert(target.regs[15] >= SRAM && target.regs[15] - SRAM < sizeof(target.code));
	assert(!(target.regs[15] & 1U));
	assert(target.code[(target.regs[15] - SRAM) / 2] == 0xbe00);
}

int main(void)
{
	const uint32_t ids[] = {F103, F203};

	for (unsigned int i = 0; i < 2; ++i) {
		prepare(ids[i], 0);
		run(ids[i], true);
		prepare(ids[i], ARM_LOADER_FLASH - PAGE);
		run(ids[i], true);
		prepare(ids[i], PAGE);
		run(ids[1 - i], false); /* wrong controller sequence */
		run(0, false);
		target.regs[0] = FLASH + ARM_LOADER_FLASH;
		run(ids[i], false);
		target.regs[0] = FLASH + PAGE + 1;
		run(ids[i], false);
		target.regs[0] = FLASH + PAGE;
		target.flash[PAGE] = 0;
		run(ids[i], false);
		target.flash[PAGE] = 0xff;
		target.code[4] = 0xbe00; /* incomplete transfer */
		run(ids[i], false);
		target.code[4] = 0x6014; /* premature commit */
		run(ids[i], false);
		target.code[4] = 0xe7fe; /* loop until instruction budget */
		run(ids[i], false);
		printf("PASS ARM work area %08x first and last page, 8 atomic rejections\n", ids[i]);
	}
	return 0;
}
