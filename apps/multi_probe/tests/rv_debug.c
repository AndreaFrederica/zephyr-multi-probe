/* SPDX-License-Identifier: Apache-2.0 */
/* A small independent RV32 Debug Module fixture. It sees only operations
 * decoded by the simulated target from RVSWD clock and data edges. */
#include <zephyr/kernel.h>
#include <string.h>

#ifdef CONFIG_PROBE_TEST_LINK_USB
extern uint32_t rv_target_load(uint32_t addr);
extern void rv_target_store(uint32_t addr, uint32_t value);
#endif

static uint32_t x[32] = {[2] = 0x200000f0};
static bool rv32e;
#ifdef CONFIG_PROBE_TEST_LINK_USB
static uint32_t memory[4096]; /* Space for a host's verification routine and table. */
#else
static uint32_t memory[64];
#endif
#define RAM_BASE 0x20000000U

static bool in_ram(uint32_t addr)
{
	return addr - RAM_BASE < (rv32e ? 2048 : sizeof(memory));
}
static uint32_t pc = 0x08000100U, dcsr = 0x400000c3U, dscratch0, mstatus = 0x1800;
static bool halted, resumed, reset;

/* One type 2 execute trigger and a bounded sequence of NOPs. The utility
 * target also recognizes EBREAK/C.EBREAK in its own backing store. */
static uint32_t mcontrol = 2U << 28, tdata2;

#ifdef CONFIG_PROBE_TEST_LINK_USB
/* RVCP replaces the whole virtual chip. Preserve hart and RAM on debug
 * detach, USB reconnect or a live RVCH signature change.
 */
void rv_debug_power_on(uint32_t chip)
{
	rv32e = (chip >> 20) == 3;
	memset(x, 0, sizeof(x));
	x[2] = 0x200000f0;
	memset(memory, 0, sizeof(memory));
	pc = 0x08000100U;
	dcsr = 0x400000c3U;
	dscratch0 = 0;
	mstatus = 0x1800;
	halted = resumed = reset = false;
	mcontrol = 2U << 28;
	tdata2 = 0;
}

static uint32_t flash_instruction(uint32_t addr)
{
	uint32_t word = rv_target_load(addr & ~3U);

	if (addr & 2) {
		word = (word >> 16) | (rv_target_load((addr & ~3U) + 4) << 16);
	}
	return word;
}
#endif

static bool run_to_trigger(void)
{
	const uint32_t mask = BIT(12) | BIT(6) | BIT(2);
	uint32_t addr = pc;

	for (int i = 0; i < 16; ++i) {
		if ((mcontrol & mask) == mask && addr == tdata2) {
			pc = addr;
			mcontrol |= BIT(20); /* hit */
			dcsr = (dcsr & ~0x1c0U) | (2U << 6);
			return true;
		}
#ifdef CONFIG_PROBE_TEST_LINK_USB
		if ((addr & 1) || (addr >= 480 * 1024U && addr - 0x08000000U >= 480 * 1024U)) {
			return false;
		}
		uint32_t word = flash_instruction(addr);

		if ((dcsr & BIT(15)) && (word == 0x00100073 || (uint16_t)word == 0x9002)) {
			pc = addr;
			dcsr = (dcsr & ~0x1c0U) | (1U << 6);
			return true;
		}
		if ((uint16_t)word == 0x0001) { /* c.nop */
			addr += 2;
			continue;
		}
		if (word != 0x13) {
			return false;
		}
#else
		if ((addr & 3) || (addr >= 0x1000 && addr - 0x08000000U >= 0x1000)) {
			return false;
		}
#endif
		addr += 4;
	}
	return false;
}

#ifdef CONFIG_PROBE_TEST_LINK_USB
/* OpenOCD switches from reading flash to running an RV32I checksum in
 * target RAM for larger files. Interpret the actual target words with a
 * bounded PC, no stores and no native execution. Only an ebreak halts the
 * fixture successfully. Unsupported instructions leave it running. */
static bool run_work_area(void)
{
	for (uint32_t left = 8000000; left && in_ram(pc) && !(pc & 3); left--) {
		uint32_t op = memory[(pc - RAM_BASE) / 4];
		uint32_t a = x[(op >> 15) & 31], b = x[(op >> 20) & 31];
		uint32_t rd = (op >> 7) & 31, next = pc + 4;
		int32_t imm = (int32_t)op >> 20;

		if (op == 0x00100073) {
			dcsr = (dcsr & ~0x1c0U) | BIT(6);
			printk("PASS simulated RV32 work area reached ebreak at %08x\n", pc);
			return true;
		}
		if ((op & 0x7f) == 0x17) { /* auipc */
			x[rd] = pc + (op & 0xfffff000);
		} else if ((op & 0x7f) == 0x6f) { /* jal */
			uint32_t offset = ((op >> 11) & 0x100000) | (op & 0xff000) |
					  ((op >> 9) & 0x800) | ((op >> 20) & 0x7fe);

			x[rd] = next;
			next = pc + ((int32_t)(offset << 11) >> 11);
		} else {
			switch (op & 0x707f) {
			case 0x13: /* addi */
				x[rd] = a + imm;
				break;
			case 0x33: /* add */
			case 0x4033: /* xor */
				if (op >> 25) {
					return false;
				}
				x[rd] = op & BIT(14) ? a ^ b : a + b;
				break;
			case 0x1013: /* slli */
			case 0x5013: /* srli */
				if (op >> 25) {
					return false;
				}
				x[rd] = op & BIT(14) ? a >> imm : a << imm;
				break;
			case 0x1063: /* bne */
				if (a != b) {
					uint32_t offset = ((op >> 19) & 0x1000) | ((op << 4) & 0x800) |
							  ((op >> 20) & 0x7e0) | ((op >> 7) & 0x1e);

					next = pc + ((int32_t)(offset << 19) >> 19);
				}
				break;
			case 0x4003: /* lbu from simulated code flash */
				a += imm;
				if (a >= 480 * 1024U && a - 0x08000000U >= 480 * 1024U) {
					return false;
				}
				x[rd] = (uint8_t)(rv_target_load(a & ~3U) >> (8 * (a & 3)));
				break;
			case 0x2003: /* lw from table in RAM */
				a += imm;
				if (!in_ram(a) || (a & 3)) {
					return false;
				}
				x[rd] = memory[(a - RAM_BASE) / 4];
				break;
			default:
				return false;
			}
		}
		x[0] = 0;
		pc = next;
	}
	return false;
}
#endif

static uint32_t *reg(uint16_t id)
{
	if (id >= 0x1000 && id < (rv32e ? 0x1010 : 0x1020)) {
		return &x[id - 0x1000];
	}
	switch (id) {
	case 0x7b0:
		return &dcsr;
	case 0x7b1:
		return &pc;
	case 0x7b2:
		return &dscratch0;
	case 0x7a2:
		return &tdata2;
	case 0x300:
		return &mstatus;
	default:
		return NULL;
	}
}

static bool execute(uint32_t *dm)
{
	for (int i = 0; i < 8; i++) {
		uint32_t insn = dm[0x20 + i];
		unsigned int rd = (insn >> 7) & 31;
		unsigned int rs1 = (insn >> 15) & 31;
		unsigned int rs2 = (insn >> 20) & 31;
		unsigned int addr = x[rs1];
		int32_t imm = (int32_t)insn >> 20;

		if (insn == 0x00100073) {
			return true;
		}
		if ((insn & 0x7f) == 0x37) { /* lui */
			if (rd) {
				x[rd] = insn & 0xfffff000;
			}
			continue;
		}
		switch (insn & 0x707f) {
		case 0x7013: /* andi */
			x[rd] = addr & imm;
			break;
		case 0x1063: /* Only an untaken bne is expected with zero wait states. */
			if (x[rs1] != x[rs2]) {
				return false;
			}
			break;
		case 0x13: /* addi */
			x[rd] = addr + imm;
			break;
		case 0x0f:   /* fence */
		case 0x100f: /* fence.i */
			break;
		case 0x0003: /* lb */
		case 0x1003: /* lh */
		case 0x2003: /* lw */
		case 0x4003: /* lbu */
		case 0x5003: { /* lhu */
			unsigned int size = 1U << ((insn >> 12) & 3);
			uint32_t value;

			addr += imm;
			if (addr % size) {
				return false;
			}
			if (in_ram(addr)) {
				value = memory[(addr - RAM_BASE) >> 2];
#ifdef CONFIG_PROBE_TEST_LINK_USB
			} else {
				value = rv_target_load(addr & ~3U);
#else
			} else if ((addr & ~3U) == 0x1ffff704) {
				value = 0x30700518; /* CH32V307 ESIG, independent of the DMI read */
			} else if ((addr & ~0xfffU) == 0x08000000U || addr < 0x1000) {
				value = 0x00000013; /* mapped code consists of RV32 NOPs */
			} else {
				return false;
#endif
			}
			value >>= 8 * (addr & 3);
			if (size == 1) {
				value = (insn & BIT(14)) ? (uint8_t)value : (int8_t)value;
			} else if (size == 2) {
				value = (insn & BIT(14)) ? (uint16_t)value : (int16_t)value;
			}
			x[rd] = value;
			break;
		}
		case 0x2023: /* sw */
			addr += (imm & ~31) | rd;
			if (addr & 3) {
				return false;
			}
			if (!in_ram(addr)) {
#ifdef CONFIG_PROBE_TEST_LINK_USB
				rv_target_store(addr, x[rs2]);
				break;
#else
				return false;
#endif
			}
			memory[(addr - RAM_BASE) >> 2] = x[rs2];
			break;
		default:
			return false;
		}
		x[0] = 0;
	}
	return false;
}

static void command(uint32_t *dm)
{
	uint32_t cmd = dm[0x17];
	uint16_t id = cmd;
	bool write = cmd & BIT(16);

	if (dm[0x16] & 0x700) {
		return;
	}
	if (!halted || (cmd >> 24) || ((cmd & BIT(17)) && ((cmd >> 20) & 7) != 2)) {
		dm[0x16] |= 0x200;
		return;
	}
	if (cmd & BIT(17)) {
		uint32_t *p = reg(id);

		if (p) {
			if (write && p != x) {
				*p = dm[4];
			} else {
				dm[4] = *p;
			}
		} else if (id == 0x301) {
			/* Fixed WARL value, including after an attempted extension probe. */
			if (!write) {
				dm[4] = rv32e ? 0x40000014 : 0x40901125;
			}
		} else if (id == 0x7a1) {
			if (write) {
				uint32_t mask = BIT(27) | BIT(20) | BIT(12) | BIT(6) | BIT(3) | BIT(2);

				mcontrol = (2U << 28) | (dm[4] & mask);
			} else {
				dm[4] = mcontrol;
			}
		} else if (id == 0x7a0 || id == 0x7a4) {
			/* tselect is hardwired to zero. tinfo advertises mcontrol. */
			if (!write) {
				dm[4] = id == 0x7a4 ? BIT(2) : 0;
			}
		} else if (!write && (id == 0xf14 || id == 0xf11)) {
			dm[4] = 0;
		} else {
			dm[0x16] |= 0x200;
			return;
		}
	}
	if ((cmd & BIT(18)) && !execute(dm)) {
		dm[0x16] |= 0x300;
	}
}

uint32_t rv_debug_read(uint32_t *dm, uint8_t addr)
{
	uint32_t result = dm[addr];

	if (addr == 4 && dm[0x18]) {
		command(dm); /* autoexecdata on the read of DATA0 takes effect afterwards */
	}
	return result;
}

void rv_debug_write(uint32_t *dm, uint8_t addr, uint32_t v)
{
	if (addr == 0x10) {
		/* One hart, no writable hartsel or hasel. */
		dm[0x10] = v & (BIT(31) | 3);
		if (!(v & 1)) {
			dm[0x18] = 0;
			/* Make DM reset visible. A target need not preserve a host's
			 * cached program across a dmactive cycle. */
			memset(dm + 0x20, 0, 8 * sizeof(*dm));
			dm[4] = 0;
		}
		if (v & BIT(28)) {
			reset = false;
		}
		if (v & BIT(1)) {
			reset = true;
			pc = 0x08000000;
		}
		if (v & BIT(31)) {
			halted = true;
			dcsr = (dcsr & ~0x1c0) | (3 << 6);
		}
		if ((v & BIT(30)) && halted) {
			halted = (dcsr & BIT(2)) != 0;
			if (halted) {
				uint32_t step = 4;

#ifdef CONFIG_PROBE_TEST_LINK_USB
				if ((pc < 480 * 1024U || pc - 0x08000000U < 480 * 1024U) &&
				    (uint16_t)flash_instruction(pc) == 0x0001) {
					step = 2;
				}
#endif
				pc += step;
				dcsr = (dcsr & ~0x1c0) | (4 << 6);
			}
#ifdef CONFIG_PROBE_TEST_LINK_USB
			else if (in_ram(pc)) {
				halted = run_work_area();
			}
#endif
			else {
				halted = run_to_trigger();
			}
		}
		resumed = v & BIT(30);
		dm[0x11] = 0x82 | (halted ? 0x300 : 0xc00) | (resumed ? 0x30000 : 0) |
			   (reset ? 0xc0000 : 0);
		dm[0x16] = 0x08000002;
	} else if (addr == 0x16) {
		dm[addr] &= ~(v & 0x700);
	} else if (addr == 0x17) {
		dm[addr] = v;
		command(dm);
	} else if (addr == 0x18) {
		dm[addr] = v & 1;
	} else if (addr == 4 || addr == 5 || (addr >= 0x20 && addr < 0x28)) {
		dm[addr] = v;
		if (addr == 4 && dm[0x18]) {
			command(dm);
		}
	}
}
