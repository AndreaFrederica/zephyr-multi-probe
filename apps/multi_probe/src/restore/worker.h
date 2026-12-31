/* SPDX-License-Identifier: Apache-2.0 */
#ifndef LINK_RESTORE_WORKER_H
#define LINK_RESTORE_WORKER_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#define CODE_BASE 0x08000000u
#define PAGE 256u
#define PREFIX PAGE
#define MARK 0x1d000u
#define LIMIT 0x1fc00u /* Last KiB is outside the recovery image. */
#define SENTINEL 0x52504d31u
#define HID_ID 5u
#define HID_SIZE 64u
#define REG32(a) (*(volatile uint32_t *)(uintptr_t)(a))
#define REG16(a) (*(volatile uint16_t *)(uintptr_t)(a))
#define REG8(a) (*(volatile uint8_t *)(uintptr_t)(a))

struct sha256 {
	uint32_t h[8], bytes;
	uint8_t block[64];
};

void sha_init(struct sha256 *s);
void sha_add(struct sha256 *s, const uint8_t *src, uint32_t len);
void sha_done(struct sha256 *s, uint8_t digest[32]);

static inline void copy_bytes(uint8_t *dst, const uint8_t *src, unsigned int n)
{
	while (n--) {
		*dst++ = *src++;
	}
}

static inline bool equal_bytes(const uint8_t *a, const uint8_t *b, unsigned int n)
{
	while (n--) {
		if (*a++ != *b++) {
			return false;
		}
	}
	return true;
}

static inline void put32(uint8_t *out, uint32_t v)
{
	for (unsigned int i = 0; i < 4; ++i) {
		out[i] = v >> (8 * i);
	}
}

static inline uint32_t get32(const uint8_t *p)
{
	return p[0] | (uint32_t)p[1] << 8 | (uint32_t)p[2] << 16 | (uint32_t)p[3] << 24;
}

/* The worker accesses only the probe itself. No external debug or power API. */
void read_uid(uint8_t uid[12]);
uint32_t device_id(void);
bool board_ok(void);
bool pressed(void);
const uint8_t *code_at(uint32_t offset);
bool page_replace(uint32_t offset, const uint8_t *data);
void transfer_reset(void);
void get_status(uint8_t out[HID_SIZE]);
bool handle_request(const uint8_t in[HID_SIZE]);

#endif
