/* SPDX-License-Identifier: Apache-2.0 */
#ifndef PROBE_TEST_ARM_LOADER_H
#define PROBE_TEST_ARM_LOADER_H

#include <stdbool.h>
#include <stdint.h>

#define ARM_LOADER_RAM   (20U * 1024U)
#define ARM_LOADER_FLASH (64U * 1024U)

bool arm_loader_page(uint32_t *regs, void *ram, uint8_t *flash, uint32_t chip);

#endif
