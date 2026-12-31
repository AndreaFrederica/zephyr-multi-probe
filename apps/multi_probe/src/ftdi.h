/* SPDX-License-Identifier: Apache-2.0 */
#ifndef MULTI_PROBE_FTDI_H
#define MULTI_PROBE_FTDI_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#define FTDI_VID 0x0403
#define FTDI_PID 0x6010
#define FTDI_REV 0x0700
#define FTDI_MANUFACTURER "Xilinx"
#define FTDI_PRODUCT "rev1a_22"
#define FTDI_SERIAL_LEN 6
#define FTDI_EEPROM_SIZE 128
#define FTDI_STATUS 0x6032

/* FT2232H ADBUS, also used for reading the low byte. */
#define MPSSE_TCK 0x01
#define MPSSE_TDI 0x02
#define MPSSE_TDO 0x04
#define MPSSE_TMS 0x08
#define MPSSE_OUTPUTS (MPSSE_TCK | MPSSE_TDI | MPSSE_TMS)

struct mpsse {
	uint32_t left;
	uint16_t divisor;
	uint8_t header[3];
	uint8_t used;
	uint8_t low, high, direction, high_direction;
	bool loopback, div5;
};

struct mpsse_result {
	size_t consumed, produced;
	bool flush, more;
};

static inline unsigned int mpsse_budget(uint32_t ns)
{
	return ns > 10000 ? 1 : ns > 1000 ? 8 : 64;
}

void ftdi_eeprom(uint8_t image[FTDI_EEPROM_SIZE], char serial[FTDI_SERIAL_LEN + 1],
		 const char *board_id);
uint32_t ftdi_baud(uint16_t value, uint16_t index);
void mpsse_reset(struct mpsse *s, uint8_t direction);
struct mpsse_result mpsse_run(struct mpsse *s, const uint8_t *src, size_t len, uint8_t *dst,
			      size_t capacity, unsigned int budget);

/* Only the worker calls these hooks. One cycle clocks TMS/TDI and samples TDO. */
void ftdi_drive(uint8_t low, uint8_t direction);
uint8_t ftdi_sample(void);
void ftdi_period(uint32_t ns);
bool ftdi_cycle(uint8_t low, bool falling);

#endif
