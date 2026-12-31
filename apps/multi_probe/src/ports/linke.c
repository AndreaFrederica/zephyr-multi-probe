/* SPDX-License-Identifier: Apache-2.0 */
/* WCH-LinkE R0-1v3 only. The header is wired to this MCU's own debug port.
 * Match WCH-LinkSCH sheet 1. No non-volatile option bytes are changed here.
 */
#include <hal_ch32fun.h>
#include <zephyr/init.h>
#include "probe.h"

/* The early path executes before the RCC driver waits for Y1 and before
 * USART3 can drive the header. It works from the reset clock, without the
 * scheduler, a functioning external crystal or a connected USB host.
 */
static FUNC_NORETURN void maintenance(unsigned int interval)
{
	GPIOC->BSHR = BIT(9);
	GPIOC->CFGHR = (GPIOC->CFGHR & ~(0xfU << 4)) | (GPIO_CFGLR_OUT_10Mhz_PP << 4);
	for (;;) {
		GPIOC->OUTDR ^= BIT(9);
		for (unsigned int i = 0; i < interval; i++) {
			arch_nop();
		}
	}
}

static int linke_early(void)
{
	RCC->APB2PCENR |= RCC_IOPAEN | RCC_IOPBEN | RCC_IOPCEN;
	(void)RCC->APB2PCENR;
	/* Preload EN# high before enabling each CH217A output driver. The
	 * external pull-downs can enable both supplies before code runs.
	 */
	GPIOA->BSHR = BIT(5);
	GPIOB->BSHR = BIT(12);
	GPIOA->CFGLR = (GPIOA->CFGLR & ~(0xfU << 20)) | (GPIO_CFGLR_OUT_10Mhz_PP << 20);
	GPIOB->CFGHR = (GPIOB->CFGHR & ~(0xfU << 16)) | (GPIO_CFGLR_OUT_10Mhz_PP << 16);
	/* S1 has a 10k pull-up. Leave SDI and every outgoing signal undriven. */
	GPIOC->CFGLR = (GPIOC->CFGLR & ~(0xfU << 28)) | ((uint32_t)GPIO_CFGLR_IN_FLOAT << 28);
	if (!(GPIOC->INDR & BIT(7))) {
		maintenance(600000U);
	}
	RCC->CTLR |= RCC_HSEON;
	for (unsigned int i = 0; i < 500000U; i++) {
		if (RCC->CTLR & RCC_HSERDY) {
			return 0;
		}
	}
	/* Fast blink with SDI still available when the 12 MHz crystal fails. */
	maintenance(100000U);
}

SYS_INIT(linke_early, EARLY, 0);

static int linke_prepare(void)
{
	/* Never drive PB13 (shared with PA14), PC6 (1k to SWDIO), PA1, PA8
	 * or the paired PA9 pad. Releasing SDI here lasts until reset only.
	 */
	RCC->APB2PCENR |= RCC_AFIOEN;
	AFIO->PCFR1 = (AFIO->PCFR1 & ~AFIO_PCFR1_SWJ_CFG) | AFIO_PCFR1_SWJ_CFG_DISABLE;
	return 0;
}

SYS_INIT(linke_prepare, APPLICATION, 0);

#ifdef CONFIG_PROBE_LINKE_RESTORE
/* S1 at reset is still reserved for external SDI maintenance. The normal
 * application only enters the USB restore service from a parked session. */
bool linke_restore_button(bool maintenance)
{
	static bool available, holding;
	static uint32_t since;

	if (!maintenance) {
		available = holding = false;
		return false;
	}
	if (GPIOC->INDR & BIT(7)) {
		available = true;
		holding = false;
		return false;
	}
	if (!available) {
		return false;
	}
	if (!holding) {
		holding = true;
		since = k_uptime_get_32();
	}
	return k_uptime_get_32() - since >= 1500U;
}
#endif

#ifdef CONFIG_PROBE_LINK_POWER
/* PA5 drives U4 (3V3), PB12 drives U3 (5V). EN# is active low.
 * Separate BSHR writes leave all other outputs and paired pads alone. */
void probe_link_power(bool five_volts, bool enable)
{
	if (five_volts) {
		GPIOB->BSHR = BIT(enable ? 28 : 12);
	} else {
		GPIOA->BSHR = BIT(enable ? 21 : 5);
	}
}
#endif
