/* SPDX-License-Identifier: Apache-2.0 */
/* The Zephyr GPIO driver still owns pin direction and the output enables.
 * Use the CH32V30x atomic bit set/reset register for the four-wire hot loop.
 * No UART, SDI companion pad or target power bit is touched here.
 */
#include <zephyr/sys/sys_io.h>
#include "ftdi.h"
#include "wch_mpsse.h"

#ifdef WCH_MPSSE_DIRECT
#define GPIO_CTL(signal) DT_GPIO_CTLR(JTAG_NODE, signal##_gpios)
#define GPIO_BASE(signal) DT_REG_ADDR(GPIO_CTL(signal))
#define PIN(signal) DT_GPIO_PIN(JTAG_NODE, signal##_gpios)
#define MASK(signal) BIT(PIN(signal))
#define VERIFY_PIN(signal)                                                                         \
	BUILD_ASSERT(DT_NODE_HAS_COMPAT(GPIO_CTL(signal), wch_gpio) && PIN(signal) < 16)
VERIFY_PIN(clk);
VERIFY_PIN(dio);
VERIFY_PIN(tdi);
VERIFY_PIN(tdo);

static inline void delay_half(uint32_t ns)
{
	if (CONFIG_SYS_CLOCK_HW_CYCLES_PER_SEC <= 144000000 && ns <= 200) {
		/* At most 144 MHz. Even the shortest path keeps 100 ns per half
		 * cycle before accounting for branches, bus stalls or interrupts. */
		__asm__ volatile(".rept 15\n\tnop\n\t.endr" ::: "memory");
	} else {
		port_half(&probe_ports[0]);
	}
}

bool wch_mpsse_cycle(uint8_t low, bool falling, uint32_t ns)
{
	uint32_t tms = low & MPSSE_TMS ? MASK(dio) : MASK(dio) << 16;
	uint32_t tdi = low & MPSSE_TDI ? MASK(tdi) : MASK(tdi) << 16;
	bool tdo = false;

	sys_write32(MASK(clk) << 16, GPIO_BASE(clk) + 0x10);
	if (GPIO_BASE(dio) == GPIO_BASE(tdi)) {
		sys_write32(tms | tdi, GPIO_BASE(dio) + 0x10);
	} else {
		sys_write32(tms, GPIO_BASE(dio) + 0x10);
		sys_write32(tdi, GPIO_BASE(tdi) + 0x10);
	}
	delay_half(ns);
	if (!falling) {
		tdo = sys_read32(GPIO_BASE(tdo) + 8) & MASK(tdo);
	}
	sys_write32(MASK(clk), GPIO_BASE(clk) + 0x10);
	delay_half(ns);
	if (falling) {
		tdo = sys_read32(GPIO_BASE(tdo) + 8) & MASK(tdo);
	}
	sys_write32(MASK(clk) << 16, GPIO_BASE(clk) + 0x10);
	return tdo;
}
#endif
