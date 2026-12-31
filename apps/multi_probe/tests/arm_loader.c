/* SPDX-License-Identifier: Apache-2.0 */
/* Optional native_sim target. MRS OpenOCD sends Thumb code through the
 * standard debug port. There is no built-in WCH program or USB transport.
 */
#include "arm_loader.h"
#include <unicorn/unicorn.h>
#include <string.h>

#define SRAM  0x20000000U
#define FLASH 0x08000000U
#define FPEC  0x40022000U
#define PAGE  256U
#define FTPG  (1U << 16)
#define START (1U << 6)
#define PAGE_START (1U << 21)
#define BUFFER_FLAGS ((1U << 18) | (1U << 19))

struct work_area {
	uint32_t page;
	uint32_t ctrl;
	uint32_t addr;
	unsigned int bytes;
	unsigned int commits;
	bool f103;
	bool bkpt;
	bool failed;
};

static void reject(uc_engine *uc, struct work_area *work)
{
	work->failed = true;
	uc_emu_stop(uc);
}

static void instruction(uc_engine *uc, uint64_t pc, uint32_t size, void *user)
{
	struct work_area *work = user;
	uint16_t op;

	if (pc < SRAM || pc + size > SRAM + 0x1000 ||
	    uc_mem_read(uc, pc, &op, sizeof(op)) != UC_ERR_OK) {
		reject(uc, work);
	} else if ((op & 0xff00) == 0xbe00) {
		work->bkpt = true;
		uc_emu_stop(uc);
	}
}

static void page_store(uc_engine *uc, uc_mem_type type, uint64_t address, int size,
		       int64_t value, void *user)
{
	struct work_area *work = user;

	(void)type;
	(void)value;
	if (!(work->ctrl & FTPG) || size != 4 || address != work->page + work->bytes ||
	    work->bytes >= PAGE || (work->f103 && work->bytes == PAGE / 2 && !work->commits)) {
		reject(uc, work);
		return;
	}
	work->bytes += 4;
}

static void controller(uc_engine *uc, uc_mem_type type, uint64_t address, int size,
		       int64_t value, void *user)
{
	struct work_area *work = user;
	uint32_t val = (uint32_t)value;

	if (size != 4 || (address != FPEC + 0x0c && address != FPEC + 0x10 &&
			  address != FPEC + 0x14)) {
		reject(uc, work);
		return;
	}
	if (type == UC_MEM_READ) {
		/* All operations finish synchronously, STATR.BSY is always zero. */
		val = address == FPEC + 0x10 ? work->ctrl : address == FPEC + 0x14 ? work->addr : 0;
		if (uc_mem_write(uc, address, &val, sizeof(val)) != UC_ERR_OK) {
			reject(uc, work);
		}
	} else if (address == FPEC + 0x14) {
		work->addr = val;
	} else if (address == FPEC + 0x10) {
		/* F10x commits two 128-byte halves. F20x commits a 256-byte page. */
		uint32_t start = work->f103 ? START : PAGE_START;
		unsigned int unit = work->f103 ? PAGE / 2 : PAGE;

		if (val & ~(FTPG | start | BUFFER_FLAGS)) {
			reject(uc, work);
			return;
		}
		if (val & start) {
			if (!(val & FTPG) || work->bytes != (work->commits + 1) * unit) {
				reject(uc, work);
				return;
			}
			work->commits++;
		}
		work->ctrl = val & FTPG;
	}
}

#define UC_CHECK(call) do { if ((call) != UC_ERR_OK) { goto out; } } while (0)

bool arm_loader_page(uint32_t *regs, void *ram, uint8_t *flash, uint32_t chip)
{
	static const int ids[] = {
		UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3,
		UC_ARM_REG_R4, UC_ARM_REG_R5, UC_ARM_REG_R6, UC_ARM_REG_R7,
		UC_ARM_REG_R8, UC_ARM_REG_R9, UC_ARM_REG_R10, UC_ARM_REG_R11,
		UC_ARM_REG_R12, UC_ARM_REG_SP, UC_ARM_REG_LR, UC_ARM_REG_PC,
	};
	struct work_area work = {.page = regs[0], .f103 = chip == 0x20004102};
	uc_engine *uc = NULL;
	uc_hook code, io, stores;
	uint32_t offset = work.page - FLASH;
	uint32_t result[16];
	uint8_t page[PAGE];
	bool ok = false;

	if ((!work.f103 && chip != 0x20310410) || regs[15] != SRAM || regs[1] != PAGE ||
	    offset % PAGE || offset > ARM_LOADER_FLASH - PAGE) {
		return false;
	}
	for (unsigned int i = 0; i < PAGE; i++) {
		if (flash[offset + i] != 0xff) {
			return false;
		}
	}
	UC_CHECK(uc_open(UC_ARCH_ARM, UC_MODE_THUMB | UC_MODE_MCLASS, &uc));
	UC_CHECK(uc_ctl_set_cpu_model(uc, UC_CPU_ARM_CORTEX_M3));
	UC_CHECK(uc_mem_map(uc, SRAM, ARM_LOADER_RAM, UC_PROT_ALL));
	UC_CHECK(uc_mem_write(uc, SRAM, ram, ARM_LOADER_RAM));
	UC_CHECK(uc_mem_map(uc, FLASH, ARM_LOADER_FLASH, UC_PROT_READ | UC_PROT_WRITE));
	UC_CHECK(uc_mem_write(uc, FLASH, flash, ARM_LOADER_FLASH));
	UC_CHECK(uc_mem_map(uc, FPEC, 4096, UC_PROT_READ | UC_PROT_WRITE));
	for (int i = 0; i < 15; i++) {
		UC_CHECK(uc_reg_write(uc, ids[i], &regs[i]));
	}
	UC_CHECK(uc_hook_add(uc, &code, UC_HOOK_CODE, instruction, &work, 1, 0));
	UC_CHECK(uc_hook_add(uc, &io, UC_HOOK_MEM_READ | UC_HOOK_MEM_WRITE, controller,
			     &work, FPEC, FPEC + 4095));
	UC_CHECK(uc_hook_add(uc, &stores, UC_HOOK_MEM_WRITE, page_store, &work,
			     FLASH, FLASH + ARM_LOADER_FLASH - 1));
	UC_CHECK(uc_emu_start(uc, SRAM | 1, 0, 1000000, 100000));
	if (work.failed || !work.bkpt || work.bytes != PAGE || work.ctrl ||
	    work.commits != (work.f103 ? 2U : 1U)) {
		goto out;
	}
	/* Keep the live target unchanged on rejected or incomplete transfers. */
	for (int i = 0; i < 16; i++) {
		UC_CHECK(uc_reg_read(uc, ids[i], &result[i]));
	}
	UC_CHECK(uc_mem_read(uc, work.page, page, PAGE));
	UC_CHECK(uc_mem_read(uc, SRAM, ram, ARM_LOADER_RAM));
	memcpy(flash + offset, page, PAGE);
	memcpy(regs, result, sizeof(result));
	regs[17] = regs[13];
	ok = true;
out:
	if (uc) {
		uc_close(uc);
	}
	return ok;
}
