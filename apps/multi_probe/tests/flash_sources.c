/* SPDX-License-Identifier: Apache-2.0 */
/* Compare the WCH peripheral library to writes observed at the modeled
 * target, below the probe's real wch_flash.c, wch.c and rvdm.c.
 */
#include <stdint.h>

static void probe_flash_trace(uint32_t addr, uint32_t value);
#define PROBE_TEST_FLASH_TRACE
#include "wch_model.h"
#include "flash_sdk.h"
#include "family.h"

typedef void writer(uint32_t addr, uint32_t *data, uint32_t bytes);
extern writer v003, v205, v20x, v30x;

struct event {
	uint32_t addr, value;
};

struct log {
	struct event writes[160];
	unsigned int count, keys, polls, streams;
	uint32_t control, locks;
};

static struct log reference, observed;
static bool single;

bool wch_single_wire(void) { return single; }
void wch_usb_data_cancel(void) {}
bool wch_usb_data_in_busy(void) { return false; }
bool wch_usb_data_in(const uint8_t *buf, uint16_t len) { abort(); }

static void record(struct log *log, uint32_t addr, uint32_t value)
{
	if (addr == REG_KEYR || addr == REG_MODEKEYR) {
		/* EVT unlocks once before erase and repeats both key pairs in
		 * FLASH_ROM_WRITE. The probe holds a single session across both.
		 */
		assert(addr == (log->keys % 4 < 2 ? REG_KEYR : REG_MODEKEYR));
		assert(value == (log->keys % 2 ? 0xcdef89ab : 0x45670123));
		log->keys++;
		return;
	}
	if (addr == REG_CTLR) {
		/* Compare effective changes. Hardware clears the command bits.
		 * The SDK sets FLOCK and LOCK separately, the probe together.
		 */
		assert(log->keys >= 4);
		if (value & 0x8080) {
			assert(!(value & ~0x8080u) && log->control == 0);
			log->locks = value;
			return;
		}
		if (value == log->control) {
			return;
		}
		log->control = value & ~(BIT(6) | BIT(18) | BIT(19) | BIT(21));
	}
	assert(!log->locks && log->count < sizeof(log->writes) / sizeof(log->writes[0]));
	log->writes[log->count++] = (struct event){addr, value};
}

void sdk_store(uint32_t addr, uint32_t value)
{
	record(&reference, addr, value);
}

uint32_t sdk_reg(uint32_t addr, uint32_t value)
{
	record(&reference, addr, value);
	return addr == REG_CTLR ? reference.control | reference.locks : value;
}

uint32_t sdk_status(void)
{
	reference.polls++;
	return 0;
}

static void probe_flash_trace(uint32_t addr, uint32_t value)
{
	if (addr == 0x40021004) {
		assert(!single && (value == 0x98 || value == 8));
		return;
	}
	if (addr >= FLASH_BASE && addr < FLASH_BASE + sizeof(flash) && dm[0x21] == 0x00440413) {
		/* Validate the actual V4 target-side WRBSY loop. The register
		 * model handles the store, without executing a busy loop.
		 */
		assert(dm[0x22] == 0x400224b7 && dm[0x23] == 0x00c4a483);
		assert(dm[0x24] == 0x0024f493 && dm[0x25] == 0xfe049ae3);
		assert(dm[0x26] == 0x00100073);
		observed.streams++;
	}
	record(&observed, addr, value);
}

static void check_page(writer *write_sdk, uint32_t id, size_t size, uint32_t offset)
{
	uint8_t response[64];
	const uint8_t attach[] = {0x81, 0x0d, 1, 2};
	uint32_t data[64];

	single = write_sdk == v003;
	const bool load = single || write_sdk == v205;
	uint32_t addr = FLASH_BASE + offset;

	for (unsigned int i = 0; i < 64; ++i) {
		data[i] = 0xa55ab669u * (i + 1) ^ id ^ addr;
	}
	memset(flash, 0x5a, sizeof(flash));
	dm[0x7f] = id;
	wch_init();
	assert(wch_execute(attach, sizeof(attach), response) == 8);
	assert(response[3] == wch_rv_family(id));
	reference = (struct log){0};
	observed = (struct log){0};
	write_sdk(addr, data, size);
	assert(wch_flash_write_start(addr, size, WCH_WRITE_VERIFY));
	for (size_t pos = 0; pos < size; pos += 64) {
		wch_flash_data((uint8_t *)data + pos, 64);
	}
	assert(wch_flash_ack_pending(response) && response[3] == 4);
	wch_flash_ack_sent();
	assert(wch_flash_write_end() && !protocol_errors && ctlr == 0x8080 && cfgr == 8);
	assert(!memcmp(flash + offset, data, size));
	assert(!offset || flash[offset - 1] == 0x5a);
	assert(offset + size == sizeof(flash) || flash[offset + size] == 0x5a);
	assert(reference.keys == 8 && observed.keys == 4);
	assert(reference.locks == 0x8080 && observed.locks == 0x8080);
	assert(reference.polls == size / 4 + (load ? 3 : 4));
	assert(observed.streams == (load ? 0 : 64));
	assert(reference.count && reference.count == observed.count);
	for (unsigned int i = 0; i < reference.count; i++) {
		assert(reference.writes[i].addr == observed.writes[i].addr);
		assert(reference.writes[i].value == observed.writes[i].value);
	}
}

int main(void)
{
	const uint32_t buffered_ids[] = {
#include "chip_ids.inc"
	};

	for (unsigned int package = 0; package < 4; package++) {
		uint32_t id = buffered_ids[package];

		for (unsigned int revision = 0; revision < 16; revision++) {
			assert(wch_rv_family(id | (revision << 4)) == WCH_V205);
		}
		assert(!wch_rv_family(id | 1));
		check_page(v205, id | 0x10, 256, 0);
		check_page(v205, id | 0xf0, 256, 256 * 1024 - 256);
		check_page(v003, 0x00300500 | package << 16, 64, 0);
		check_page(v003, 0x003005f0 | package << 16, 64, 16 * 1024 - 64);
	}
	puts("PASS V205 DBGMCU four IDs including V203CCT, all revision nibbles and invalid suffixes");
	puts("PASS V003 and V205 SDK vs DMI, 16 first/last pages, erase, BUFLOAD, ADDR, STRT, relock");
	check_page(v20x, 0x20310510, 256, 0);
	check_page(v20x, 0x20310510, 256, 64 * 1024 - 256);
	check_page(v20x, 0x2081051c, 256, 0);
	check_page(v20x, 0x2081051c, 256, 128 * 1024 - 256);
	check_page(v30x, 0x30300514, 256, 0);
	check_page(v30x, 0x30300514, 256, 480 * 1024 - 256);
	check_page(v30x, 0x30520518, 256, 0);
	check_page(v30x, 0x30520518, 256, 128 * 1024 - 256);
	check_page(v30x, 0x30700518, 256, 0);
	check_page(v30x, 0x30700518, 256, 480 * 1024 - 256);
	puts("PASS V20x and V30x SDK vs DMI, 10 first/last pages, 64 stores, WRBSY loop and PGSTRT");
	puts("PASS 26 effective page write traces, idle status only. Key repetitions and lock order normalized.");
	return 0;
}
