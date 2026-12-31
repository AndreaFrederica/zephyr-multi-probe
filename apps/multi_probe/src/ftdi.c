/* SPDX-License-Identifier: Apache-2.0 */
/* Wire format only. No Zephyr, USB or MCU dependencies. See FTDI AN_108 and
 * AN_223. A shift may span 65536 bytes, but never needs a command-sized buffer.
 */
#include <string.h>
#include "ftdi.h"

/* The host reads the cable user area at word 38. Keep the three UTF-16
 * descriptors, the trailing empty descriptor and padding ahead of it. */
_Static_assert(26 + 2 * (sizeof(FTDI_MANUFACTURER) + sizeof(FTDI_PRODUCT) +
                         FTDI_SERIAL_LEN + 1) + 4 == 76, "invalid cable EEPROM layout");

static void le16(uint8_t *p, uint16_t v)
{
	p[0] = v;
	p[1] = v >> 8;
}

static unsigned int append_string(uint8_t *image, unsigned int slot, unsigned int pos,
				  const char *text)
{
	unsigned int size = 2 + 2 * strlen(text);

	/* The 93C46 uses the top bit of its string offsets as a size marker. */
	image[14 + 2 * slot] = 0x80 | pos;
	image[15 + 2 * slot] = size;
	image[pos++] = size;
	image[pos++] = 3;
	while (*text) {
		image[pos] = *text++;
		pos += 2;
	}
	return pos;
}

void ftdi_eeprom(uint8_t image[FTDI_EEPROM_SIZE], char serial[FTDI_SERIAL_LEN + 1],
		 const char *board_id)
{
	static const char digits[] = "0123456789ABCDEF";
	uint32_t hash = 2166136261U;
	uint16_t checksum = 0xaaaa;

	/* The cable ID field is six characters. Fold the entire board ID so that
	 * a common lot or manufacturer prefix does not select identical cables.
	 */
	while (*board_id) {
		unsigned char ch = *board_id++;

		if (ch >= 'A' && ch <= 'Z') {
			ch += 'a' - 'A';
		}
		hash = (hash ^ ch) * 16777619U;
	}
	for (int i = FTDI_SERIAL_LEN - 1; i >= 0; --i) {
		serial[i] = digits[hash & 15];
		hash >>= 4;
	}
	serial[FTDI_SERIAL_LEN] = 0;
	memset(image, 0, FTDI_EEPROM_SIZE);
	image[0] = 1; /* A FIFO/D2XX, host selects MPSSE */
	image[1] = 8; /* B UART/VCP */
	le16(image + 2, FTDI_VID);
	le16(image + 4, FTDI_PID);
	le16(image + 6, FTDI_REV);
	image[8] = 0x80;
	image[9] = 50; /* 100 mA */
	image[10] = 8; /* serial enabled */
	image[24] = 0x46;
	unsigned int pos = append_string(image, 0, 26, FTDI_MANUFACTURER);

	pos = append_string(image, 1, pos, FTDI_PRODUCT);
	pos = append_string(image, 2, pos, serial);
	le16(image + pos, 0x0302); /* empty descriptor, then a reserved word */
	pos += 4;
	/* Xilinx user area, format revision, JX tag, vendor and board names. */
	le16(image + pos, 3);
	memcpy(image + pos + 2, "JXZephyr\0MPZ", sizeof("JXZephyr\0MPZ"));
	for (unsigned int i = 0; i < FTDI_EEPROM_SIZE - 2; i += 2) {
		checksum ^= image[i] | ((uint16_t)image[i + 1] << 8);
		checksum = (checksum << 1) | (checksum >> 15);
	}
	le16(image + FTDI_EEPROM_SIZE - 2, checksum);
}

uint32_t ftdi_baud(uint16_t value, uint16_t index)
{
	/* Bits 16 and 17 of the divisor live above the channel in wIndex. */
	static const uint8_t eighths[] = {0, 4, 2, 1, 3, 5, 6, 7};
	uint32_t source = (index & 0x200) ? 12000000U : 3000000U;
	unsigned int frac = (value >> 14) | ((index & 0x100) >> 6);
	uint32_t divisor = (value & 0x3fff) * 8U + eighths[frac];

	if (!frac && value < 2) {
		divisor = value ? 12 : 8;
	}
	return divisor < 8 ? 0 : (source * 8 + divisor / 2) / divisor;
}

#define BIT_MODE 0x02
#define FALLING_IN 0x04
#define LSB 0x08
#define WRITE 0x10
#define READ 0x20
#define TMS 0x40

void mpsse_reset(struct mpsse *s, uint8_t direction)
{
	*s = (struct mpsse){.div5 = true, .direction = direction, .low = MPSSE_TMS};
}

static unsigned int clock_setup(const struct mpsse *s, unsigned int remaining)
{
	unsigned int mhz = s->div5 ? 6 : 30;
	unsigned int ns = (1000U * (s->divisor + 1U) + mhz - 1U) / mhz;
	unsigned int limit = mpsse_budget(ns);

	/* A slow divisor and a long shift may arrive in the same OUT packet. */
	ftdi_period(ns);
	return remaining < limit ? remaining : limit;
}

static bool shift_opcode(uint8_t op)
{
	if (op & 0x80) {
		return false;
	}
	if (op & TMS) {
		return (op & (WRITE | LSB | BIT_MODE)) == (LSB | BIT_MODE);
	}
	return (op & (READ | WRITE)) != 0;
}

static unsigned int header_size(uint8_t op)
{
	if (shift_opcode(op)) {
		return op & BIT_MODE ? 2 : 3;
	}
	switch (op) {
	case 0x80: /* set low byte */
	case 0x82: /* set high byte */
	case 0x86: /* divisor */
	case 0x8f: /* clock N bytes */
		return 3;
	case 0x8e: /* clock N bits */
		return 2;
	default:
		return 1;
	}
}

static uint8_t shift(struct mpsse *s, uint8_t op, uint8_t value, unsigned int bits)
{
	uint8_t result = 0;
	uint8_t lines = s->low & ~MPSSE_TCK;

	for (unsigned int n = 0; n < bits; ++n) {
		bool data = (value >> ((op & LSB) ? n : 7 - n)) & 1;

		if (op & TMS) {
			lines &= ~(MPSSE_TDI | MPSSE_TMS);
			lines |= (value & 0x80 ? MPSSE_TDI : 0) | (data ? MPSSE_TMS : 0);
		} else if (op & WRITE) {
			lines = (lines & ~MPSSE_TDI) | (data ? MPSSE_TDI : 0);
		}
		bool sample = ftdi_cycle(lines, op & FALLING_IN);

		if (s->loopback) {
			sample = lines & MPSSE_TDI;
		}
		/* FTDI returns partial LSB-first reads in the upper bits. */
		result = op & LSB ? (result >> 1) | (sample << 7) : (result << 1) | sample;
	}
	s->low = lines;
	return result;
}

struct mpsse_result mpsse_run(struct mpsse *s, const uint8_t *src, size_t len, uint8_t *dst,
			      size_t capacity, unsigned int budget)
{
	struct mpsse_result r = {0};

	while (budget--) {
		/* A completed header stays resident if the next operation needs
		 * output space or a data byte. Never clock a bit twice on retry.
		 */
		while (!s->used || s->used < header_size(s->header[0])) {
			if (r.consumed == len) {
				return r;
			}
			s->header[s->used++] = src[r.consumed++];
		}
		uint8_t op = s->header[0];
		uint8_t a = s->header[1];
		uint16_t word = a | ((uint16_t)s->header[2] << 8);
		bool clocks = op == 0x8e || op == 0x8f;

		if (clocks || shift_opcode(op)) {
			bool bit_mode = clocks ? op == 0x8e : (op & BIT_MODE) != 0;
			uint8_t flags = clocks ? 0 : op;
			bool consumes = flags & (WRITE | TMS);

			if (bit_mode && a >= ((flags & TMS) ? 7 : 8)) {
				goto invalid;
			}
			if (!s->left) {
				s->left = bit_mode ? 1U : (uint32_t)word + 1U;
			}
			if ((consumes && r.consumed == len) ||
			    ((flags & READ) && r.produced == capacity)) {
				return r;
			}
			uint8_t v = consumes ? src[r.consumed++] : 0;
			uint8_t in = shift(s, flags, v, bit_mode ? a + 1 : 8);

			if (flags & READ) {
				dst[r.produced++] = in;
			}
			if (!--s->left) {
				s->used = 0;
			}
			continue;
		}
		switch (op) {
		case 0x80:
			s->low = a;
			s->direction = s->header[2];
			ftdi_drive(a, s->direction);
			break;
		case 0x82:
			s->high = a;
			s->high_direction = s->header[2];
			break;
		case 0x81:
		case 0x83:
			if (r.produced == capacity) {
				return r;
			}
			/* Unconnected ACBUS inputs are pulled up in the cable profile. */
			dst[r.produced++] = op == 0x81 ? ftdi_sample() : s->high | ~s->high_direction;
			break;
		case 0x84:
		case 0x85:
			s->loopback = op == 0x84;
			break;
		case 0x86:
			s->divisor = word;
			budget = clock_setup(s, budget);
			break;
		case 0x87:
			s->used = 0;
			r.flush = true;
			return r;
		case 0x8a:
		case 0x8b:
			s->div5 = op == 0x8b;
			budget = clock_setup(s, budget);
			break;
		case 0x8d: /* disable three-phase clocking */
		case 0x97: /* disable adaptive clocking */
			break;
		default:
invalid:
			if (capacity - r.produced < 2) {
				r.flush = true;
				return r;
			}
			dst[r.produced++] = 0xfa;
			dst[r.produced++] = op;
			r.flush = true;
			break;
		}
		s->used = 0;
	}
	r.more = s->left != 0 || r.consumed < len;
	return r;
}
