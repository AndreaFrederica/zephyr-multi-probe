/* SPDX-License-Identifier: Apache-2.0 */
/* Independent pulse decoder for native_sim. Model the input, open drain,
 * pull-up rise and target low extension. No host-side DMI command shortcuts.
 * Simulated cycles check protocol bounds and counter wrap, not PCB timing. */
#include <zephyr/kernel.h>
#include "swio_model.h"

extern uint32_t rv_target_swio(uint8_t addr, bool write, uint32_t value);

static uint64_t now = RELOAD - 19U, down, rise, last_stop;
static bool output, driving_low, shadow, enabled;
static unsigned count, frames;
static uint32_t data, header;
static uint8_t fault;

void swio_model_fault(uint8_t f)
{
	fault = f;
	if (!f && !output) {
		rise = now;
	}
}

uint32_t swio_model_count(void)
{
	return frames;
}

uint32_t swio_model_ticks(void)
{
	now += 4;
	return now % RELOAD;
}

bool swio_model_high(void)
{
	return fault != 1 && (!driving_low || fault == 2) && now >= rise;
}

void swio_model_sink(void)
{
	__ASSERT_NO_MSG(output && !driving_low && now >= rise);
	if (count) {
		__ASSERT_NO_MSG(now - rise > 18 && now - rise < 288);
	} else {
		__ASSERT_NO_MSG(!last_stop || now - last_stop >= 324);
	}
	down = now;
	driving_low = true;
}

void swio_model_release(void)
{
	__ASSERT_NO_MSG(output && driving_low && count < 41);
	uint32_t low = now - down;
	bool short_pulse = low > 18 && low < 72;

	driving_low = false;
	rise = now + 12; /* Nominal rise time with an external pull-up. */
	__ASSERT_NO_MSG(short_pulse || (low > 108 && low < 1152));
	if (count < 9) {
		header = (header << 1) | short_pulse;
		if (count == 8 && !(header & 1U)) {
			uint8_t reg = (header >> 1) & 0x7f;

			if (!enabled || fault == 3) {
				data = UINT32_MAX;
			} else if (reg == 0x7c) {
				data = 0x00010403;
			} else {
				data = rv_target_swio(reg, false, 0);
			}
		}
	} else if (header & 1U) {
		data = (data << 1) | short_pulse;
	} else {
		__ASSERT_NO_MSG(short_pulse);
		if (!(data & (1U << 31))) {
			rise = down + 150;
		}
		if (fault == 4) {
			rise = down + 1500;
		}
		data <<= 1;
	}
	count++;
}

void swio_model_drive(bool enable)
{
	__ASSERT_NO_MSG(output != enable);
	output = enable;
	if (enable) {
		header = data = count = 0;
		return;
	}
	if (driving_low && !count) {
		/* Interface reset is the only operation releasing directly
		 * from low to input mode. k_msleep is outside the cycle model. */
		driving_low = shadow = enabled = false;
		rise = now + 12;
	} else if (!fault) {
		__ASSERT_NO_MSG(!driving_low && count == 41 && (header & 0x100));
		frames++;
		if (header & 1U) {
			uint8_t reg = (header >> 1) & 0x7f;

			if (reg == 0x7e) {
				shadow = data == 0x5aa50400;
			} else if (reg == 0x7d) {
				enabled = shadow && data == 0x5aa50400;
			} else if (enabled) {
				rv_target_swio(reg, true, data);
			}
		}
	}
	last_stop = now;
}
