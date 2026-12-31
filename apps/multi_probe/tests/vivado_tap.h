/* SPDX-License-Identifier: Apache-2.0 */
/* GPIO-edge TAP. Six-bit devices exercise CFG_IN. Wider SSI TAPs exercise
 * IDCODE, instruction length and BYPASS without assuming SLR routing.
 * The optional upstream Zynq DAP models just IDCODE and BYPASS. */
#define FPGA_ID 0x03727093U
#define ARM_DAP_ID 0x4ba00477U
#include "ftdi.h"
#ifndef PROBE_FTDI_FAST_TAP
static const struct gpio_dt_spec fpga_tck = GPIO_DT_SPEC_GET(DT_NODELABEL(target_a), clk_gpios);
static const struct gpio_dt_spec fpga_tms = GPIO_DT_SPEC_GET(DT_NODELABEL(target_a), dio_gpios);
static const struct gpio_dt_spec fpga_tdi = GPIO_DT_SPEC_GET(DT_NODELABEL(target_a), tdi_gpios);
static const struct gpio_dt_spec fpga_tdo = GPIO_DT_SPEC_GET(DT_NODELABEL(target_a), tdo_gpios);
static struct gpio_callback fpga_callback;
#endif
static struct {
	uint32_t dr, clocks, id, arm_dr;
	uint32_t config_bits, errors, programs, bypass_bits;
	uint64_t ir, opcode;
	uint8_t state, ir_bits, arm_ir, arm_op;
	bool high, with_arm, skip_bypass, scan_bypass;
} tap;

static bool tap_output(void)
{
	return (tap.state == 4 ? tap.dr : tap.state == 11 ? tap.ir : 0) & 1;
}

static void tap_rising_edge(bool tms, bool data)
{
	/* State order starts at reset/idle, then the seven DR and seven IR states. */
	static const uint8_t next[][2] = {
		{1, 0}, {1, 2}, {3, 9}, {4, 5}, {4, 5}, {6, 8}, {6, 7}, {4, 8},
		{1, 2}, {10, 0}, {11, 12}, {11, 12}, {13, 15}, {13, 14}, {11, 15}, {1, 2},
	};

	tap.clocks++;
	switch (tap.state) {
	case 0:
		tap.opcode = 9;
		tap.arm_op = 14;
		break;
	case 3:
		tap.dr = tap.opcode == 9 ? tap.id : 0;
		tap.arm_dr = tap.arm_op == 14 ? ARM_DAP_ID : 0;
		tap.skip_bypass = tap.with_arm && tap.opcode == 5;
		tap.scan_bypass = tap.ir_bits != 6 && tap.opcode == BIT64(tap.ir_bits) - 1;
		break;
	case 4:
		if (tap.with_arm) {
			bool bypass = tap.arm_dr & 1;

			tap.arm_dr = tap.arm_op == 14 ? (tap.arm_dr >> 1) | ((uint32_t)data << 31) : data;
			data = bypass;
		}
		if (tap.skip_bypass) {
			/* TDI -> ARM (one BYPASS cell) -> PL -> TDO. */
			tap.errors += tap.arm_op != 15 || data;
			tap.skip_bypass = false;
		} else if (tap.scan_bypass || (tap.ir_bits == 6 && tap.opcode == 5)) {
			/* SSI scan data is a test vector on BYPASS, not a bitstream. */
			uint32_t i = tap.scan_bypass ? tap.bypass_bits++ : tap.config_bits++;
			uint8_t expected = ((i >> 3) * 71 + (i >> 11) + 0xa5) & 0xff;

			tap.errors += data != ((expected >> (7 - (i & 7))) & 1);
		}
		tap.dr = tap.opcode == 9 ? (tap.dr >> 1) | ((uint32_t)data << 31) : data;
		break;
	case 10:
		tap.ir = 1;
		tap.arm_ir = 1;
		break;
	case 11:
		if (tap.with_arm) {
			bool shifted = tap.arm_ir & 1;

			tap.arm_ir = (tap.arm_ir >> 1) | (data << 3);
			data = shifted;
		}
		tap.ir = (tap.ir >> 1) | ((uint64_t)data << (tap.ir_bits - 1));
		break;
	case 15:
		tap.opcode = tap.ir;
		tap.arm_op = tap.arm_ir;
		tap.programs += tap.ir_bits == 6 && tap.opcode == 0x0b; /* JPROGRAM */
		break;
	}
	tap.state = next[tap.state][tms];
}

#ifdef PROBE_FTDI_FAST_TAP
/* Same TAP, no GPIO driver calls. TDO is stable until the falling edge. */
bool test_tap_cycle(uint8_t low, bool falling);
bool test_tap_cycle(uint8_t low, bool falling)
{
	ARG_UNUSED(falling);
	bool sample = tap_output();

	tap_rising_edge(low & MPSSE_TMS, low & MPSSE_TDI);
	return sample;
}
#else
static void fpga_edge(const struct device *dev_gpio, struct gpio_callback *cb, uint32_t mask)
{
	int high = gpio_emul_output_get_dt(&fpga_tck);

	if (high < 0 || tap.high == high) {
		return;
	}
	tap.high = high;
	if (high) {
		tap_rising_edge(gpio_emul_output_get_dt(&fpga_tms) > 0,
				gpio_emul_output_get_dt(&fpga_tdi) > 0);
	} else {
		gpio_emul_input_set_dt(&fpga_tdo, tap_output());
	}
}
#endif

static void fpga_attach(void)
{
	memset(&tap, 0, sizeof(tap));
	tap.id = FPGA_ID;
	tap.ir_bits = 6;
#ifdef PROBE_FTDI_FAST_TAP
	printk("Fast TAP fixture: MPSSE cycles, GPIO emulation skipped\n");
#else
	gpio_init_callback(&fpga_callback, fpga_edge, BIT(fpga_tck.pin));
	CHECK(!gpio_add_callback(fpga_tck.port, &fpga_callback));
#endif
}
