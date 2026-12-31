/* SPDX-License-Identifier: Apache-2.0 */
/* The same target and DMI transport are used by the host and SDK tests. */
#ifndef MULTI_PROBE_TEST_WCH_MODEL_H
#define MULTI_PROBE_TEST_WCH_MODEL_H

#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "wch.h"
#include "wch_flash.h"
#include "rvswd.h"

#define BIT(i) (1U << (i))
static uint32_t sys_get_le32(const uint8_t *p)
{
	return p[0] | (p[1] << 8) | (p[2] << 16) | ((uint32_t)p[3] << 24);
}

static void sys_put_le32(uint32_t v, uint8_t *p)
{
	for (int i = 0; i < 4; ++i) {
		p[i] = v >> (8 * i);
	}
}

#include "model.inc"

/* Optional one-shot transport failures for context save/restore tests. */
static int fail_read_at = -1, fail_write_at = -1;
static uint32_t fail_write_value;

void rvswd_init(void) {}
void rvswd_wake(void) {}
void rvswd_set_delay(uint32_t d) { (void)d; }
uint8_t rvswd_read(uint8_t addr, uint32_t *val)
{
	assert(addr < 128);
	if (addr == fail_read_at) {
		fail_read_at = -1;
		return DMI_FAILED;
	}
	*val = dm[addr];
	return DMI_OK;
}

uint8_t rvswd_write(uint8_t addr, uint32_t val)
{
	assert(addr < 128);
	if (addr == fail_write_at && val == fail_write_value) {
		fail_write_at = -1;
		return DMI_FAILED;
	}
	dm_write(addr, val);
	return DMI_OK;
}

#endif
