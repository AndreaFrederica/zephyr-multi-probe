/* SPDX-License-Identifier: Apache-2.0 */
/* No USB device or target is opened. Return scripted results at the two
 * bulk calls, with the original host functions on both sides of transfer().
 */
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <time.h>

enum scenario {
	NORMAL, SHORT_OUT, SHORT_IN, FAILED_OUT, FAILED_IN,
	BAD_TAG, BAD_COMMAND, BAD_LENGTH, BAD_ADDRESS, BAD_STATUS, RESERVED_STATUS,
	DM_ERROR, BUSY_OK, BUSY_LOST_WRITE, BUSY_LOST_CLEAR, BUSY_BAD_CLEAR, BUSY_FOREVER
};
static enum scenario mode;
static unsigned int writes, reads, diag, now;
static unsigned int short_len;
static uint8_t tx[9];
static int gIndex;

static int pWriteData(int dev, int ep, unsigned char *buf, unsigned long *len)
{
	assert(!dev && ep == 1 && *len == 9);
	assert(buf[0] == 0x81 && buf[1] == 8 && buf[2] == 6);
	memcpy(tx, buf, sizeof(tx));
	++writes;
	assert(writes <= 12);
	if (mode >= BUSY_OK && writes % 2 == 0) {
		assert(!memcmp(tx + 3, (uint8_t[]){0x16, 0, 0, 7, 0, 2}, 6));
	} else {
		assert(tx[3] == 4);
		if (tx[8] == 2) {
			assert(!memcmp(tx + 4, (uint8_t[]){0x11, 0x22, 0x33, 0x44}, 4));
		}
	}
	if (mode == SHORT_OUT) {
		*len = short_len;
	}
	return mode != FAILED_OUT && !(mode == BUSY_LOST_WRITE && writes == 3) &&
	       !(mode == BUSY_LOST_CLEAR && writes == 2);
}

static int pReadData(int dev, int ep, unsigned char *buf, unsigned long *len)
{
	uint8_t r[9] = {0x82, 8, 6, tx[3], 0x89, 0xab, 0xcd, 0xef, 0};

	assert(!dev && ep == 1 && *len == 9);
	++reads;
	if (mode == FAILED_IN) {
		return 0;
	}
	if (mode == SHORT_IN) {
		*len = short_len;
	} else if (mode >= BAD_TAG && mode <= BAD_ADDRESS) {
		r[mode - BAD_TAG] ^= 1;
	} else if (mode == BAD_STATUS || mode == RESERVED_STATUS) {
		r[8] = mode == BAD_STATUS ? 4 : 1;
	} else if (mode == DM_ERROR) {
		r[8] = 2;
		r[6] = 3; /* Legacy driver starts unsolicited diagnostic DMI writes. */
	} else if (mode >= BUSY_OK) {
		if (writes == 1 || (mode == BUSY_FOREVER && (writes & 1))) {
			r[8] = 3;
		} else if (writes == 2 && mode == BUSY_BAD_CLEAR) {
			r[8] = 2;
		}
	}
	memcpy(buf, r, *len);
	return 1;
}

static void readmcause(void) { ++diag; }
#include "dmi-driver.inc"

struct target { int unused; };
typedef enum { DMI_STATUS_SUCCESS = 0, DMI_STATUS_FAILED = 2, DMI_STATUS_BUSY = 3 } dmi_status_t;
enum { DMI_OP_NOP, DMI_OP_READ, DMI_OP_WRITE, DM_ABSTRACTCS = 0x16, DM_ABSTRACTCS_CMDERR = 0x700 };
enum { ERROR_OK = 0, ERROR_FAIL = -1, ERROR_TIMEOUT_REACHED = -2 };
static void server_quit(void) {}
#define LOG_ERROR(...) ((void)0)
#define time(t) ((time_t)now++)
/* SDI passes through to DMI_OP. Accommodate the host compiler's long width
 * without altering the signature of the function under test. */
static int bridge(unsigned long idx, unsigned char reg, unsigned long value,
		  unsigned char op, void *addr, void *data, size_t size, unsigned char *status)
{
	unsigned long word = 0;
	int result = DMI_OP(idx, reg, value, op, addr, &word, status);

	if (result && data) {
		assert(size <= sizeof(word));
		memcpy(data, &word, size);
	}
	return result;
}
#define transfer(i, a, v, o, r, d, s) bridge(i, a, v, o, r, d, sizeof(*(d)), s)
#include "dmi-target.inc"

static int run(enum scenario scenario, int op)
{
	bool busy = true;
	uint32_t value = 0x31415926;
	struct target target = {0};

	mode = scenario;
	writes = reads = diag = now = 0;
	int rc = dmi_op_timeout(&target, &value, &busy, op, 4, 0x11223344, 2, false, true);

	assert(busy == (scenario >= BUSY_OK));
	if (KIT || scenario == NORMAL) {
		assert(value == (op == DMI_OP_READ && rc == ERROR_OK ? 0x89abcdef : 0x31415926));
	}
	return rc;
}

int main(void)
{
	assert(run(NORMAL, DMI_OP_READ) == ERROR_OK && writes == 1 && reads == 1);
	assert(run(NORMAL, DMI_OP_WRITE) == ERROR_OK && writes == 1 && reads == 1);
	assert(run(NORMAL, DMI_OP_NOP) == ERROR_OK && writes == 1 && reads == 1);
	if (!KIT) {
		short_len = 4;
		assert(run(SHORT_IN, DMI_OP_READ) == ERROR_OK && reads == 1);
		assert(run(BAD_ADDRESS, DMI_OP_READ) == ERROR_OK);
		assert(run(BUSY_LOST_WRITE, DMI_OP_WRITE) == ERROR_OK && writes == 3 && reads == 2);
		assert(run(DM_ERROR, DMI_OP_READ) == ERROR_FAIL && diag == 1);
		puts("PASS original WCH host reproduced short reply, wrong register and lost write after BUSY");
		return 0;
	}
	for (int op = DMI_OP_READ; op <= DMI_OP_WRITE; ++op) {
		for (short_len = 0; short_len < 9; ++short_len) {
			assert(run(SHORT_OUT, op) == ERROR_FAIL && writes == 1 && !reads);
			assert(run(SHORT_IN, op) == ERROR_FAIL && writes == 1 && reads == 1);
		}
		for (enum scenario n = FAILED_OUT; n <= DM_ERROR; ++n) {
			assert(run(n, op) == ERROR_FAIL && writes == 1 && !diag);
		}
		assert(run(BUSY_OK, op) == ERROR_OK && writes == 3 && reads == 3);
		assert(run(BUSY_LOST_WRITE, op) == ERROR_FAIL && writes == 3 && reads == 2);
		assert(run(BUSY_LOST_CLEAR, op) == ERROR_FAIL && writes == 2 && reads == 1);
		assert(run(BUSY_BAD_CLEAR, op) == ERROR_FAIL && writes == 2 && reads == 2);
		assert(run(BUSY_FOREVER, op) == ERROR_TIMEOUT_REACHED);
	}
	puts("PASS kit DMI 36 short transfers, failed I/O, header, register, status and unchanged outputs");
	puts("PASS kit DMI BUSY retry, lost retry, clear errors, bounded timeout and no unsolicited writes");
	return 0;
}
