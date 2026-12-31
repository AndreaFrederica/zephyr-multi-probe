/* SPDX-License-Identifier: Apache-2.0 */
/* CH32V003 SWIO, normal speed. Only DIO is connected. Use a short wire
 * and an external pull-up to target VIO. Neither data nor reset is driven
 * high against the target. See docs/swio.md for timing and test limits. */
#include "probe.h"
#include "rvswd.h"
#include <zephyr/irq.h>

BUILD_ASSERT(PROBE_PORTS == 1, "SWIO uses one direct, bidirectional DIO pin");

#ifdef CONFIG_PROBE_TEST_LINK_USB
#include "swio_model.h"
#else
#include <zephyr/sys/sys_io.h>

#define ONLY_PORT(node) node
#define DIO_NODE DT_FOREACH_CHILD_STATUS_OKAY(PROBE_NODE, ONLY_PORT)
#define DIO_CTRL DT_GPIO_CTLR(DIO_NODE, dio_gpios)
#define DIO_PIN  DT_GPIO_PIN(DIO_NODE, dio_gpios)
#define DIO_MASK BIT(DIO_PIN)
#define PORT_A   DT_REG_ADDR(DIO_CTRL)
#define CONFIG_REG (PORT_A + (DIO_PIN < 8 ? 0U : 4U))
#define SHIFT      ((DIO_PIN % 8U) * 4U)
#define SYSTICK_CNT (DT_REG_ADDR(DT_NODELABEL(systick)) + 8U)
#define RELOAD (CONFIG_SYS_CLOCK_HW_CYCLES_PER_SEC / CONFIG_SYS_CLOCK_TICKS_PER_SEC)

BUILD_ASSERT(DT_SAME_NODE(DIO_CTRL, DT_NODELABEL(gpioa)) && DIO_PIN < 16,
	     "SWIO requires a GPIOA data pin");
BUILD_ASSERT(!DT_NODE_HAS_PROP(DIO_NODE, oe_gpios) && !DT_NODE_HAS_PROP(DIO_NODE, dir_gpios),
	     "SWIO requires direct, passive wiring");
BUILD_ASSERT(CONFIG_SYS_CLOCK_HW_CYCLES_PER_SEC == 144000000 && RELOAD >= 72000,
	     "SWIO timings require a 144 MHz core and a tick period >= 500 us");

static inline uint32_t ticks(void)
{
	return sys_read32(SYSTICK_CNT);
}

static inline bool high(void)
{
	return (sys_read32(PORT_A + 8U) & DIO_MASK) != 0;
}

static inline void sink(void)
{
	sys_write32(DIO_MASK << 16, PORT_A + 0x10U);
}

static inline void release_line(void)
{
	sys_write32(DIO_MASK, PORT_A + 0x10U);
}

/* These read-modify-writes run with interrupts locked. Re-read the other
 * seven pins each time, including after the sleep in bus reset. */
static inline void drive(bool enable)
{
	uint32_t config = sys_read32(CONFIG_REG) & ~(0xfU << SHIFT);

	release_line();
	/* Open-drain 50 MHz or floating input. INDR is sampled in either mode. */
	sys_write32(config | ((enable ? 7U : 4U) << SHIFT), CONFIG_REG);
}
#endif

/* Zephyr's WCH SysTick rolls over at CMP even while the IRQ is masked.
 * All intervals here are significantly shorter than one timer period. */
static inline uint32_t age(uint32_t start)
{
	uint32_t now = ticks();

	return now >= start ? now - start : RELOAD - start + now;
}

static inline void until(uint32_t start, uint32_t cycles)
{
	while (age(start) < cycles) {
	}
}

/* T = 18 core cycles. Normal mode permits (1T,4T) and (6T,64T) low,
 * (1T,16T) high. Allow for the timer read, GPIO store and RC rise time. */
static inline bool swio_send(bool one, unsigned gap)
{
	sink();
	uint32_t start = ticks();

	until(start, one ? 32U : 136U);
	release_line();
	until(ticks(), gap);
	return high();
}

static inline int swio_receive(unsigned gap)
{
	sink();
	uint32_t start = ticks();

	until(start, 32U);
	release_line();
	/* The target extends the low phase for zero. Sample in the gap
	 * between valid pulse lengths. Bound a stuck-low line independently. */
	until(start, 84U);
	int bit = high();

	while (!high()) {
		if (age(start) > 72U * 18U) {
			return -1;
		}
	}
	until(ticks(), gap);
	return bit;
}

#include "swio_frame.h"

static bool frame(struct probe_port *p, uint8_t addr, bool write, uint32_t *value)
{
	if (addr > 0x7fU || p->mode != PORT_SWIO || port_check(p)) {
		return false;
	}
	/* Use the requested rate only to lengthen the high phase. Low widths
	 * and the sample point are properties of the target's 8 MHz clock. */
	unsigned gap = p->half_cycles >= 720 ? 128U : p->half_cycles >= 288 ? 88U : 52U;
	unsigned int key = irq_lock();

	drive(true);
	bool ok = high() && swio_word(addr, write, value, gap);

	drive(false);
	irq_unlock(key);
	/* Minimum stop is 18T. Interrupts may extend the idle interval. */
	until(ticks(), 24U * 18U);
	return ok && high() && !port_check(p);
}

uint8_t swio_bus_read(struct probe_port *p, uint8_t addr, uint32_t *value)
{
	if (!frame(p, addr, false, value)) {
		*value = 0;
		return DMI_FAILED;
	}
	return DMI_OK;
}

uint8_t swio_bus_write(struct probe_port *p, uint8_t addr, uint32_t value)
{
	/* A write has no acknowledgement on this wire. The attach handshake
	 * and Flash driver check actual responses before changing memory. */
	return frame(p, addr, true, &value) ? DMI_OK : DMI_FAILED;
}

void swio_bus_init(struct probe_port *p)
{
	if (p->mode != PORT_SWIO) {
		p->error = -EINVAL;
	}
}

void swio_bus_wake(struct probe_port *p)
{
	if (p->mode != PORT_SWIO || port_check(p)) {
		return;
	}
	/* WCH's F103 reference waits 5 ms idle, then sinks SWIO for 20 ms.
	 * Keep interrupts enabled while waiting. This resets the interface,
	 * without using the MCU reset pin or writing any option bytes. */
	k_msleep(5);
	if (port_check(p) || !high()) {
		p->error = -ENODEV;
		return;
	}
	unsigned int key = irq_lock();

	drive(true);
	sink();
	irq_unlock(key);
	k_msleep(20);
	key = irq_lock();
	bool low = !high();

	drive(false);
	irq_unlock(key);
	until(ticks(), 24U * 18U);
	uint32_t cap;

	if (!low || !high() || swio_bus_write(p, SWIO_SHADOW, SWIO_OUTPUT) != DMI_OK ||
	    swio_bus_write(p, SWIO_CONFIG, SWIO_OUTPUT) != DMI_OK ||
	    swio_bus_read(p, SWIO_CAPABILITY, &cap) != DMI_OK || cap != SWIO_V003_CAP) {
		p->error = -ENODEV;
	}
}
