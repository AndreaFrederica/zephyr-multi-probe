/* SPDX-License-Identifier: Apache-2.0 */
/* QingKe V2 Debug Manual, sections 2.1 to 2.4. In normal mode one T is
 * 125 ns on a V003. The physical backend supplies the low pulses, sampling
 * and stop interval. A full address is sent for every access, with no parity.
 * This small shared encoder also builds on a host without Zephyr. */
#ifndef MULTI_PROBE_SWIO_FRAME_H
#define MULTI_PROBE_SWIO_FRAME_H

#include <stdbool.h>
#include <stdint.h>

#define SWIO_CAPABILITY 0x7cU
#define SWIO_CONFIG     0x7dU
#define SWIO_SHADOW     0x7eU
#define SWIO_OUTPUT     0x5aa50400U
#define SWIO_V003_CAP   0x00010403U

static inline bool swio_word(uint8_t addr, bool write, uint32_t *value, unsigned gap)
{
	uint32_t header = 0x100U | ((uint32_t)addr << 1) | write;
	uint32_t result = 0;

	if (addr > 0x7fU) {
		return false;
	}
	for (unsigned mask = 0x100U; mask; mask >>= 1) {
		if (!swio_send((header & mask) != 0, gap)) {
			return false;
		}
	}
	for (uint32_t mask = 1U << 31; mask; mask >>= 1) {
		if (write) {
			if (!swio_send((*value & mask) != 0, gap)) {
				return false;
			}
		} else {
			int bit = swio_receive(gap);

			if (bit < 0) {
				return false;
			}
			if (bit) {
				result |= mask;
			}
		}
	}
	if (!write) {
		*value = result;
	}
	return true;
}

#endif
