/* SPDX-License-Identifier: Apache-2.0 */
/* Only used by the standalone WCH source comparison. */
#ifndef MULTI_PROBE_FLASH_SDK_H
#define MULTI_PROBE_FLASH_SDK_H

#include <assert.h>
#include <stdint.h>

#define FLASH_BASE 0x08000000U
#define REG_KEYR 0x40022004U
#define REG_CTLR 0x40022010U
#define REG_ADDR 0x40022014U
#define REG_MODEKEYR 0x40022024U

typedef enum {
	FLASH_COMPLETE,
	FLASH_ADR_RANGE_ERROR,
	FLASH_OP_RANGE_ERROR,
	FLASH_ALIGN_ERROR,
} FLASH_Status;

static struct {
	uint32_t CTLR, KEYR, MODEKEYR, ADDR;
} sdk;

uint32_t sdk_reg(uint32_t addr, uint32_t value);
void sdk_store(uint32_t addr, uint32_t value);
uint32_t sdk_status(void);

#endif
