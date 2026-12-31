/* SPDX-License-Identifier: Apache-2.0 */
/* Host-only harness. The three separately compiled drivers use the same
 * simulated pins. Sample the data and its direction at each CLK rising edge.
 */
#include <assert.h>
#include <stdio.h>
#include <string.h>
#include "local/adapter.h"
#include "local/rvswd.h"
#include "esp_names.h"
#include "esp/rvswd.h"
#undef rvswd_init
#undef rvswd_reset
#undef rvswd_write
#undef rvswd_read

enum implementation { PROBE, HYBRID, ESP };
enum failure { CLEAN, BAD_PARITY, BAD_STATUS };
struct trace {
	unsigned clocks, samples;
	char data[8 * 53], input[8 * 53];
};

static struct trace bus;
static enum implementation impl;
static enum failure inject;
static unsigned fail_for;
static bool clk, dio, driving, writing;
static uint32_t word;
static struct pins pins;
static struct probe_port port = { .pins = &pins };
static rvswd_handle_t handle = { .swdio = 0, .swclk = 1 };

/* Independent reference, using one parity bit per set bit in the input. */
static unsigned parity(uint32_t x)
{
	unsigned p = 0;
	while (x) {
		p ^= 1;
		x &= x - 1;
	}
	return p;
}

void tick(bool high)
{
	if (high && !clk) {
		unsigned n = bus.clocks++;
		assert(n < sizeof(bus.data));
		bus.data[n] = '0' + dio;
		bus.input[n] = !driving;
	}
	clk = high;
}

void output(bool enable)
{
	driving = enable;
}

void drive(bool high)
{
	dio = high;
}

bool sample(void)
{
	assert(clk && bus.clocks);
	unsigned n = bus.clocks - 1;
	unsigned pos = n % 53;
	bool fault = n / 53 < fail_for;
	bool bit;
	/* The ESP driver uses open-drain mode and writes a one to release DIO. */
	assert(impl == ESP ? dio : !driving);
	assert(pos >= (writing ? 48u : 14u) && pos < 52);
	if (pos < 46) {
		bit = (word >> (45 - pos)) & 1;
	} else if (pos == 46) {
		bit = parity(word) ^ (fault && inject == BAD_PARITY);
	} else if (pos == 47) {
		bit = true;
	} else {
		unsigned status = fault && inject == BAD_STATUS ? 3 : 7;
		bit = (status >> (51 - pos)) & 1;
	}
	bus.samples++;
	bus.input[n] = 1;
	bus.data[n] = '0' + bit;
	return bit;
}

static void init(enum implementation who)
{
	impl = who;
	clk = dio = driving = port.driving = true;
	bus = (struct trace){0};
	if (who == PROBE) {
		rvswd_bus_init(&port);
	} else if (who == HYBRID) {
		rvswd_init();
	} else {
		assert(esp_init(&handle) == RVSWD_OK);
	}
	assert(!bus.clocks);
}

static void wake(enum implementation who)
{
	init(who);
	if (who == PROBE) {
		rvswd_bus_wake(&port);
	} else if (who == HYBRID) {
		rvswd_wake();
	} else {
		assert(esp_reset(&handle) == RVSWD_OK);
	}
	assert(clk && dio && driving && bus.clocks == (who == ESP ? 100u : 101u));
	for (unsigned n = 0; n < 100; n++) {
		assert(bus.data[n] == '1' && !bus.input[n]);
	}
	if (who != ESP) {
		assert(bus.data[100] == '0'); /* extra clock for STOP */
	}
}

static void transfer(enum implementation who, unsigned addr, enum failure error, unsigned failures)
{
	init(who);
	inject = error;
	fail_for = failures;
	uint32_t readback = ~word;
	unsigned status;

	if (who == PROBE) {
		status = writing ? rvswd_bus_write(&port, addr, word) : rvswd_bus_read(&port, addr, &readback);
	} else if (who == HYBRID) {
		status = writing ? rvswd_write(addr, word) : rvswd_read(addr, &readback);
	} else {
		status = writing ? esp_write(&handle, addr, word) : esp_read(&handle, addr, &readback);
	}
	assert(clk && dio && driving);
	if (who == ESP) {
		assert(status == (error == BAD_PARITY ? RVSWD_FAIL : RVSWD_OK));
		assert(bus.clocks == 52 && bus.samples == (writing ? 0u : 33u));
	} else {
		unsigned attempts = failures < 8 ? failures + 1 : 8;
		assert(status == (failures == 8 ? DMI_FAILED : DMI_OK));
		assert(bus.clocks == 53 * attempts && bus.samples == attempts * (writing ? 4u : 38u));
		for (unsigned i = 0; i < bus.clocks; i++) {
			unsigned pos = i % 53;
			assert(bus.input[i] == (pos >= (writing ? 48u : 14u) && pos < 52));
			if (pos == 52) {
				assert(bus.data[i] == '0');
			}
		}
		if (!writing && failures == 8) {
			assert(!readback);
		}
	}
	if (!writing && !status) {
		assert(readback == word);
	}
}

static void compare(unsigned addr, enum failure error, unsigned failures)
{
	transfer(PROBE, addr, error, failures);
	struct trace ref = bus;
	transfer(HYBRID, addr, error, failures);
	assert(bus.clocks == ref.clocks && bus.samples == ref.samples);
	assert(!memcmp(ref.data, bus.data, bus.clocks));
	assert(!memcmp(ref.input, bus.input, bus.clocks));
	transfer(ESP, addr, error, failures);
	/* ESP drives the status pattern instead of sampling the target's status. */
	unsigned header = (addr << 1) | writing;
	for (unsigned i = 0; i < 8; i++) {
		assert(ref.data[i] == (char)('0' + ((header >> (7 - i)) & 1)));
	}
	assert(ref.data[8] == (char)('0' + parity(header)));
	assert(!memcmp(ref.data, bus.data, 9));
	assert(ref.data[9] == ref.data[8] && !memcmp(ref.data + 10, "0000", 4));
	assert(!memcmp(bus.data + 9, "10101", 5));
	for (unsigned i = 0; i < 32; i++) {
		assert(ref.data[14 + i] == (char)('0' + ((word >> (31 - i)) & 1)));
	}
	assert(!memcmp(ref.data + 14, bus.data + 14, 33));
	assert(ref.data[47] == (writing ? ref.data[46] : '1'));
	assert(!memcmp(bus.data + 47, "10111", 5));
}

int main(void)
{
	wake(PROBE);
	wake(HYBRID);
	wake(ESP);
	puts("PASS RVSWD wake 100 high clocks, independent STOP clock on probe and HybridLink");
	uint32_t seed = 0x30300514;
	unsigned count = 0;
	for (unsigned addr = 0; addr < 128; addr++) {
		for (unsigned i = 0; i < 36; i++) {
			seed = seed * 1664525u + 1013904223u;
			word = i < 32 ? 1u << i : i == 32 ? 0 : i == 33 ? UINT32_MAX : seed;
			writing = false;
			compare(addr, CLEAN, 0);
			writing = true;
			compare(addr, CLEAN, 0);
			count += 2;
		}
	}
	printf("PASS RVSWD %u reads and writes over 128 DMI addresses, probe and HybridLink all edges and directions\n", count);
	puts("PASS Nicolai ESP32 shared 9 header and 33 data bits, distinct trailer patterns and status handling");
	for (unsigned failures = 1; failures <= 8; failures++) {
		writing = false;
		compare(0x7f, BAD_PARITY, failures);
		compare(0x7f, BAD_STATUS, failures);
		writing = true;
		compare(0x10, BAD_STATUS, failures);
	}
	puts("PASS RVSWD bad parity and read/write status, 1..7 retries and failure at 8, idle pins restored");
	return 0;
}
