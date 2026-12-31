/* SPDX-License-Identifier: Apache-2.0 */
/* Host-only wire tests. Compile with src/ftdi.c and -Isrc. */
#include <assert.h>
#include <stdio.h>
#include <string.h>
#include "ftdi.h"

static uint8_t pins, dirs, trace[32];
static unsigned int cycles, falling_edges, period;

void ftdi_drive(uint8_t low, uint8_t direction)
{
	pins = low;
	dirs = direction;
}

uint8_t ftdi_sample(void)
{
	return (pins & dirs) | 4;
}

void ftdi_period(uint32_t ns)
{
	period = ns;
}

bool ftdi_cycle(uint8_t low, bool falling)
{
	if (cycles < sizeof(trace)) {
		trace[cycles] = low;
	}
	cycles++;
	falling_edges += falling;
	pins = low;
	return !(low & 2); /* inverted TDI, independent of MPSSE loopback */
}

static void max_shift(uint8_t op, size_t packet, size_t room)
{
	static uint8_t command[65540];
	static uint8_t reply[65538];
	struct mpsse s;
	bool tx = op & 0x10, rx = op & 0x20;
	size_t len = tx ? sizeof(command) : 4;
	size_t got = 0, sent = 0;
	bool end = false;

	mpsse_reset(&s, 11);
	memset(reply, 0x5a, sizeof(reply));
	command[0] = op;
	command[1] = 255;
	command[2] = 255;
	for (int i = 0; i < 65536; ++i) {
		command[3 + i] = (uint8_t)(i * 71 + (i >> 8));
	}
	command[len - 1] = 0x87;
	cycles = 0;
	for (int n = 0; n < 80000 && !end; ++n) {
		size_t amount = len - sent < packet ? len - sent : packet;
		struct mpsse_result r = mpsse_run(&s, command + sent, amount, reply + got,
						   room, 17);

		assert(r.consumed <= amount && r.produced <= room);
		got += r.produced;
		sent += r.consumed;
		end = r.flush;
	}
	assert(end && cycles == 65536 * 8 && sent == len && got == (rx ? 65536 : 0));
	assert(!s.used && !s.left && reply[got] == 0x5a);
	for (size_t i = 0; i < got; ++i) {
		unsigned int expected = tx ? (command[3 + i] ^ 255) : 255;

		assert(reply[i] == expected);
	}
}

int main(void)
{
	struct mpsse s;
	uint8_t data[32];
	struct mpsse_result r;
	uint8_t image[128];
	char id[7];

	ftdi_eeprom(image, id, "ABcd12345678");
	assert(strlen(id) == 6 && image[60] == id[0] && image[70] == id[5]);
	printf("EEPROM serial %s\n", id);
	assert(ftdi_baud(0, 2) == 3000000 && ftdi_baud(1, 2) == 2000000);
	assert(ftdi_baud(0, 0x202) == 12000000 && ftdi_baud(1, 0x202) == 8000000);
	assert(ftdi_baud(0x001a, 2) == 115385 && ftdi_baud(0x4138, 2) == 9600);
	assert(ftdi_baud(0x8003, 2) == 923077 && ftdi_baud(0xc00c, 0x302) == 932039);
	mpsse_reset(&s, 11);
	uint8_t setup[] = {0x8b, 0x86, 5, 0, 0x80, 8, 11, 0x82, 0x10, 0x31, 0x81, 0x83};

	for (size_t i = 0; i < sizeof(setup); ++i) {
		r = mpsse_run(&s, setup + i, 1, data, 1, 8);
		assert(r.consumed == 1 && r.produced == (i >= 10));
		if (r.produced) {
			assert(data[0] == (i == 10 ? 12 : 0xde));
		}
	}
	assert(period == 1000);
	uint8_t shifts[] = {0x8a, 0x6b, 3, 0x8a, 0x3f, 2, 5, 0x84, 0x33, 2, 0xa0, 0x87};

	r = mpsse_run(&s, shifts, sizeof(shifts), data, sizeof(data), 32);
	assert(period == 200 && r.flush && r.produced == 3 && r.consumed == sizeof(shifts));
	assert(!data[0] && data[1] == 0x40 && data[2] == 5 && cycles == 10 && falling_edges == 3);
	assert(!memcmp(trace, (uint8_t[]){2, 10, 2, 10, 10, 8, 10, 10, 8, 10}, 10));
	uint8_t sync[] = {0xaa, 0xab, 0x87};

	r = mpsse_run(&s, sync, sizeof(sync), data, 1, 10);
	assert(!r.produced && r.consumed == 1 && r.flush);
	r = mpsse_run(&s, sync + 1, 2, data, 4, 10);
	assert(r.produced == 4 && !memcmp(data, (uint8_t[]){0xfa, 0xaa, 0xfa, 0xab}, 4));
	uint8_t clocks[] = {0x8e, 3, 0x8f, 1, 0, 0x87};

	r = mpsse_run(&s, clocks, sizeof(clocks), data, 0, 32);
	assert(r.flush && !r.produced && cycles == 30);
	uint8_t slow[] = {0x8b, 0x86, 0xff, 0xff, 0x8f, 15, 0, 0x87};

	r = mpsse_run(&s, slow, sizeof(slow), data, 0, 64);
	assert(r.more && !r.flush && r.consumed == 7 && cycles == 38 && s.left == 15);
	assert(mpsse_budget(period) == 1);
	for (int n = 0; n < 16; ++n) {
		r = mpsse_run(&s, slow + 7, 1, data, 0, mpsse_budget(period));
		assert(r.flush == (n == 15));
	}
	assert(cycles == 158 && !s.left);
	for (int i = 0; i < 3; ++i) {
		size_t packet = i == 0 ? 1 : i == 1 ? 64 : 512;
		size_t room = packet > 2 ? packet - 2 : 1;

		max_shift(0x19, packet, room);
		max_shift(0x28, packet, room);
		max_shift(0x39, packet, room);
		max_shift(0x31, packet, room);
	}
	puts("PASS MPSSE 12 x 65536 bytes, bit order, TMS, GPIO, clocking, SIO divisors and backpressure");
	return 0;
}
