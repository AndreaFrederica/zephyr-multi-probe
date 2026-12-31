/* SPDX-License-Identifier: Apache-2.0 */
#ifndef MULTI_PROBE_WCH_HAL_H
#define MULTI_PROBE_WCH_HAL_H

#include <zephyr/kernel.h>

static inline uint32_t hal_millis(void)
{
	return k_uptime_get_32();
}

static inline void hal_delay_ms(uint32_t ms)
{
	k_msleep(ms);
}

#endif
