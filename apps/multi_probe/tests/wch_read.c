/* SPDX-License-Identifier: Apache-2.0 */
/* Pipe for the two pinned Rust readers. Run wch_execute and wch_task with
 * the same DM, controller and target memory as the OpenOCD fixture.
 */
#include "wch_model.h"
#ifdef _WIN32
#include <fcntl.h>
#include <io.h>
#endif

static unsigned int received;
static bool busy;

void wch_usb_data_cancel(void) {}
bool wch_usb_data_in_busy(void) { return busy; }
bool wch_usb_data_in(const uint8_t *buf, uint16_t len)
{
	assert(!busy && len && len <= WCH_PACKET_SIZE && received >= len);
	assert(len == (received < WCH_PACKET_SIZE ? received : WCH_PACKET_SIZE));
	assert(fwrite(buf, 1, len, stdout) == len);
	received -= len;
	return true;
}

int main(void)
{
	uint8_t req[11], reply[64];

#ifdef _WIN32
	_setmode(_fileno(stdin), _O_BINARY);
	_setmode(_fileno(stdout), _O_BINARY);
#endif
	for (size_t i = 0; i < sizeof(flash); ++i) {
		flash[i] = (uint8_t)(i * 37 + i / 7 + 11);
	}
	dm[0x7f] = 0x30300514;
	wch_init();
	assert(wch_execute((uint8_t[]){0x81, 13, 1, 2}, 4, reply) == 8);
	assert(halted && reply[3] == 6);
	dm[0x22] = 0x00100073;
	dm[4] = 0x1234abcd;
	regs[0] = 0xdeadbeef;
	regs[1] = 0xcafebabe;
	while (fread(req, 1, 1, stdin) == 1) {
		assert(req[0] == 0x81 && fread(req + 1, 1, 10, stdin) == 10);
		assert(req[1] == 3 && req[2] == 8);
		assert(wch_execute(req, sizeof(req), reply) == 4);
		assert(!memcmp(reply, (uint8_t[]){0x82, 3, 1, 1}, 4));
		received = ((uint32_t)req[7] << 24) | (req[8] << 16) | (req[9] << 8) | req[10];
		assert(received && received <= sizeof(flash));
		assert(fread(req, 1, 4, stdin) == 4);
		assert(!memcmp(req, (uint8_t[]){0x81, 2, 1, 12}, 4));
		assert(wch_execute(req, 4, reply) == 4);
		assert(!memcmp(reply, (uint8_t[]){0x82, 2, 1, 12}, 4));
		while (received) {
			unsigned int before = received;

			busy = true;
			wch_task();
			assert(received == before);
			busy = false;
			wch_task();
			assert(received < before);
			assert(halted && !protocol_errors && dm[0x22] == 0x00100073);
			assert(dm[4] == 0x1234abcd && regs[0] == 0xdeadbeef && regs[1] == 0xcafebabe);
		}
		wch_task(); /* No stale packet may follow a complete read. */
		assert(!fflush(stdout));
	}
	assert(feof(stdin) && !ferror(stdin));
	return 0;
}
