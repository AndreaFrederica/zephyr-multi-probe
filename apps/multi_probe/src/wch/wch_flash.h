/*
 * Target flash programming for the WCH-Link command set: done by the probe
 * itself through the debug module (the flash routine hosts upload is
 * received and discarded).
 * SPDX-License-Identifier: MIT
 */
#ifndef WCH_FLASH_H
#define WCH_FLASH_H

#include <stdbool.h>
#include <stdint.h>

void wch_flash_init(void);
bool wch_flash_mass_erase(void);
void wch_flash_patch_start(uint32_t addr, uint8_t len);
void wch_flash_routine_upload(void);
bool wch_flash_finish_short_routine(void);
/* 02 07 can be followed by a write, compare, or write with verify. */
enum wch_transfer { WCH_WRITE, WCH_COMPARE, WCH_WRITE_VERIFY };
bool wch_flash_write_start(uint32_t addr, uint32_t len, enum wch_transfer op);
bool wch_flash_write_end(void);
bool wch_flash_detach(void);
bool wch_flash_active(void);
bool wch_flash_wants_data(void);
void wch_flash_data(const uint8_t *buf, uint16_t len);
bool wch_flash_ack_pending(uint8_t ack[4]);
uint16_t wch_flash_optional_padding(void);
void wch_flash_ack_sent(void);

#endif
