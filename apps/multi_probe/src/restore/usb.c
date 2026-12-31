/* SPDX-License-Identifier: Apache-2.0 */
/* Standalone polled USBHS (full speed) in SRAM. Same clock divider, reset
 * and PHY settings as udc_wch_usbhs.c. HID Feature reports use EP0 only.
 * IRQs, the Zephyr kernel and all pointers to its buffers are gone. */
#include "worker.h"

#define USB 0x40023400u
#define RCC 0x40021000u
#define CTLR REG32(RCC)
#define CFGR0 REG32(RCC + 4)
#define CFGR2 REG32(RCC + 44)
#define FLAGS REG8(USB + 10)
#define TOKEN REG8(USB + 11)
#define RX_LEN REG16(USB + 12)
#define ADDR REG8(USB + 3)
#define TX_LEN REG16(USB + 0xd8)
#define TX_CTRL REG8(USB + 0xda)
#define RX_CTRL REG8(USB + 0xdb)
#define EP1_CTRL REG8(USB + 0xde)
#define DATA1 8u
#define NAK 2u
#define STALL 3u
#define RESET 1u
#define TRANSFER 2u
#define SETUP 0x20u
#define LED REG32(0x40011010)

static const uint8_t device[] = {
	18, 1, 0, 2, 0, 0, 0, 64, 0xe3, 0x2f, 8, 2, 0, 1, 1, 2, 3, 1,
};
static const uint8_t reports[] = {
	0x06, 0x31, 0xff, 0x09, 0x06, 0xa1, 0x01, 0x85, HID_ID, 0x15, 0x00, 0x26, 0xff,
	0x00, 0x75, 8, 0x95, HID_SIZE - 1, 0x09, 0x07, 0xb1, 0x02, 0xc0,
};
static const uint8_t config[] = {
	9, 2, 34, 0, 1, 1, 0, 0x80, 50, 9, 4, 0, 0, 1, 3, 0, 0, 0,
	9, 0x21, 0x11, 1, 0, 1, 0x22, sizeof(reports), 0, 7, 5, 0x81, 3, 64, 0, 10,
};
static const uint8_t language[] = {4, 3, 9, 4};
static uint8_t ep[HID_SIZE] __attribute__((aligned(4)));
static uint8_t request[HID_SIZE];
static uint8_t configured, idle;
static int address;
static enum { IDLE, REPLY, INPUT, ACK, EXECUTE, STATUS } stage;

static void spin(uint32_t cycles)
{
	while (cycles--) {
		__asm__ volatile("nop");
	}
}

static bool wait_bits(volatile uint32_t *reg, uint32_t mask, uint32_t expected)
{
	for (uint32_t i = 0; i < 2000000; ++i) {
		if ((*reg & mask) == expected) {
			return true;
		}
	}
	return false;
}

static bool init_clocks(void)
{
	/* Force both CH217A switches off before enabling the output drivers.
	 * Leave all target signals and the SWD pins alone on a cold restart. */
	REG32(RCC + 24) |= 0x1c;
	REG32(0x40010810) = 1u << 5;
	REG32(0x40010c10) = 1u << 12;
	REG32(0x40010800) = (REG32(0x40010800) & ~0xf00000u) | 0x100000u;
	REG32(0x40010c04) = (REG32(0x40010c04) & ~0xf0000u) | 0x10000u;
	REG32(0x40011000) = (REG32(0x40011000) & 0x0fffffffu) | 0x40000000u;
	LED = 1u << 9;
	REG32(0x40011004) = (REG32(0x40011004) & ~0xf0u) | 0x10u;
	/* Warm entry from Zephyr or cold reset after a lost supply. */
	CTLR |= 1;
	if (!wait_bits(&CTLR, 2, 2)) {
		return false;
	}
	CFGR0 &= ~3u;
	if (!wait_bits(&CFGR0, 12, 0)) {
		return false;
	}
	CTLR = (CTLR & ~0x01080000u) | 0x10000u;
	if (!wait_bits(&CTLR, 0x02020000u, 0x20000u)) {
		return false;
	}
	CFGR0 = 0x00290400u; /* 12 MHz x 12, PCLK1 / 2 */
	CTLR |= 0x01000000u;
	if (!wait_bits(&CTLR, 0x02000000u, 0x02000000u)) {
		return false;
	}
	CFGR0 |= 2;
	if (!wait_bits(&CFGR0, 12, 8)) {
		return false;
	}
	REG32(RCC + 20) |= 1u << 11;
	CFGR2 = (CFGR2 & 0x00ffffffu) | 0x92000000u; /* 12 MHz / 3 */
	CFGR2 |= 0x40000000u;
	return wait_bits(&CFGR2, 0x40000000u, 0x40000000u);
}

static void reset_ep(void)
{
	transfer_reset();
	configured = idle = 0;
	address = -1;
	stage = IDLE;
	ADDR = 0;
	REG32(USB + 16) = 0x10001;
	REG32(USB + 20) = REG32(USB + 24) = 0;
	REG32(USB + 28) = (uintptr_t)ep;
	REG16(USB + 0x98) = REG16(USB + 0x9c) = HID_SIZE;
	TX_LEN = 0;
	TX_CTRL = DATA1 | NAK;
	RX_CTRL = 0;
	EP1_CTRL = NAK;
}

static unsigned int string_descriptor(unsigned int index)
{
	static const char digits[] = "0123456789abcdef";
	unsigned int size = 2;

	if (index == 0) {
		copy_bytes(ep, language, sizeof(language));
		return sizeof(language);
	}
	if (index == 3) {
		uint8_t uid[12];

		read_uid(uid);
		for (unsigned int i = 0; i < 24; ++i) {
			ep[size++] = digits[(uid[i / 2] >> ((i & 1) ? 0 : 4)) & 15];
			ep[size++] = 0;
		}
	} else if (index == 1 || index == 2) {
		const char *str = index == 1 ? "Multi-Probe" : "LinkE Restore";

		while (*str) {
			ep[size++] = *str++;
			ep[size++] = 0;
		}
	} else {
		return 0;
	}
	ep[0] = size;
	ep[1] = 3;
	return size;
}

static void stall(void)
{
	address = -1;
	stage = IDLE;
	TX_CTRL = RX_CTRL = STALL;
}

static void setup(void)
{
	uint16_t op = ep[0] | ep[1] << 8, value = ep[2] | ep[3] << 8;
	uint16_t index = ep[4] | ep[5] << 8, size = ep[6] | ep[7] << 8;
	unsigned int n = 0;

	address = -1;
	TX_CTRL = RX_CTRL = DATA1 | NAK;
	if (op == 0x0680 && value == 0x100 && !index) {
		copy_bytes(ep, device, sizeof(device));
		n = sizeof(device);
	} else if (op == 0x0680 && value == 0x200 && !index) {
		copy_bytes(ep, config, sizeof(config));
		n = sizeof(config);
	} else if (op == 0x0680 && value >> 8 == 3) {
		n = string_descriptor(value & 255);
		if (!n) {
			return stall();
		}
	} else if (op == 0x0681 && value == 0x2100 && !index) {
		copy_bytes(ep, config + 18, 9);
		n = 9;
	} else if (op == 0x0681 && value == 0x2200 && !index) {
		copy_bytes(ep, reports, sizeof(reports));
		n = sizeof(reports);
	} else if (op == 0x0500 && value < 128 && !index && !size) {
		address = value;
	} else if (op == 0x0900 && value <= 1 && !index && !size) {
		configured = value;
		transfer_reset();
		REG32(USB + 16) = 0x10001u | (configured << 1);
		EP1_CTRL = NAK;
	} else if (op == 0x0880 && !index && !value && size == 1) {
		ep[0] = configured;
		n = 1;
	} else if ((op == 0x0080 || op == 0x0081 || op == 0x0082) && !value && size == 2) {
		ep[0] = op == 0x0082 && index == 0x81 && EP1_CTRL == STALL;
		ep[1] = 0;
		n = 2;
	} else if (configured && (op == 0x0102 || op == 0x0302) && index == 0x81 &&
		   !value && !size) {
		EP1_CTRL = op == 0x0102 ? NAK : STALL;
	} else if (configured && !index && !value && op == 0x0a81 && size == 1) {
		ep[0] = 0;
		n = 1;
	} else if (configured && !index && !value && op == 0x0b01 && !size) {
		EP1_CTRL = NAK;
	} else if (configured && !index && op == 0x0a21 && !size) {
		idle = value >> 8;
	} else if (configured && !index && op == 0x02a1 && size == 1) {
		ep[0] = idle;
		n = 1;
	} else if (configured && !index && value == (0x300 | HID_ID) && size == HID_SIZE) {
		if (op == 0x01a1) {
			get_status(ep);
			n = HID_SIZE;
		} else if (op == 0x0921) {
			stage = INPUT;
			RX_CTRL = DATA1;
			return;
		} else {
			return stall();
		}
	} else {
		return stall();
	}
	stage = n ? REPLY : ACK;
	TX_LEN = n > size ? size : n;
	TX_CTRL = DATA1;
}

static void transfer(void)
{
	uint8_t token = TOKEN;

	if ((token & 0x8f) != 0) {
		return;
	}
	if ((token & 0x30) == 0x20) {
		TX_CTRL = DATA1 | NAK;
		if (stage == REPLY) {
			stage = STATUS;
			RX_CTRL = DATA1;
		} else {
			if (stage == ACK && address >= 0) {
				ADDR = address;
			}
			if (stage == EXECUTE && handle_request(request)) {
				REG8(USB) = 0;
				spin(12000000);
				REG32(0xe000e048) = 0xbeef0080u;
				for (;;) {
				}
			}
			stage = IDLE;
			RX_CTRL = 0;
		}
	} else if ((token & 0x30) == 0 && (token & 0x40)) {
		/* Run a SET_REPORT exactly once, after its status IN completes.
		 * INT_BUSY holds the next SETUP off until the flash is idle. */
		if (stage == INPUT && RX_LEN == HID_SIZE) {
			copy_bytes(request, ep, sizeof(request));
			stage = EXECUTE;
			RX_CTRL = DATA1 | NAK;
			TX_LEN = 0;
			TX_CTRL = DATA1;
		} else if (stage == STATUS && !RX_LEN) {
			stage = IDLE;
			RX_CTRL = 0;
		} else {
			stall();
		}
	}
}

/* Polled with interrupts disabled. Keep the same polling entry for MMIO tests. */
__attribute__((noinline)) void restore_poll(void)
{
	uint8_t flags = FLAGS;

	if (flags & RESET) {
		reset_ep();
		FLAGS = flags;
	} else if (flags & TRANSFER) {
		transfer();
		FLAGS = TRANSFER;
	} else if (flags & SETUP) {
		setup();
		FLAGS = SETUP;
	} else if (flags) {
		FLAGS = flags;
	}
}

void restore_main(void)
{
	if (!init_clocks()) {
		for (;;) {
			LED = 1u << 25;
			spin(500000);
			LED = 1u << 9;
			spin(500000);
		}
	}
	REG8(USB) = 6;
	spin(2000);
	REG8(USB) = 2;
	REG8(USB + 1) = 0x10;
	REG8(USB) = 9;
	REG8(USB + 2) = RESET | TRANSFER | SETUP;
	reset_ep();
	FLAGS = 0xff;
	LED = 1u << 25;
	REG8(USB) = 0x19;
	for (;;) {
		restore_poll();
	}
}
