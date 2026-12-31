/* SPDX-License-Identifier: Apache-2.0 */
/* Run the actual host transaction against three probe dispatchers. Only
 * Multi-Probe has a DM and Flash controller model. The other probes have
 * register and operation recorders in place of their hardware interfaces.
 */
#include "adapter.h"
#include "rvdm.h"
#include "wch_model.h"

static struct test_pins pins;
static struct probe_port port = { .pins = &pins };
static uint8_t response[WCH_PACKET_SIZE], cmd_buf[WCH_PACKET_SIZE];
static size_t reply_len;
static unsigned int read_calls, write_calls;
static uint8_t re_status;
static uint32_t registers[128], operation_mask;
static struct { uint8_t chip_family; } g_sess = { 6 };
static struct {
	uint32_t page_buf_addr, region_pos, page_fill;
	uint8_t verify_en, state, ramcode_loaded, mass_erased, last_err;
} s_pipe;

enum { FLASH_PIPE_RX_DATA = 1, USB_CONFIGURED = 1,
       TARGET_FLASH_PAGE_SIZE = 256, TARGET_FLASH_BATCH_SIZE = 4096 };
static uint8_t s_page_buf[TARGET_FLASH_BATCH_SIZE];

void wch_usb_data_cancel(void) {}
bool wch_usb_data_in_busy(void) { return false; }
bool wch_usb_data_in(const uint8_t *buf, uint16_t len) { abort(); }
static void led_trigger_busy(void) {}
static void swio_reset_target(void) { abort(); }
static int swio_is_2wire(void) { return 1; }
static int usb_state(void) { return USB_CONFIGURED; }
static int usb_send_ep(int ep, const uint8_t *data, size_t len)
{
	assert(ep == 1 && len <= sizeof(response) && !reply_len);
	memcpy(response, data, len);
	reply_len = len;
	return 1;
}
static void send_response(uint8_t len) { usb_send_ep(1, cmd_buf, len); }
static void default_response(void) { abort(); }
static void status_response(uint8_t group, uint8_t size, uint8_t status)
{
	assert(group == 2 && size == 1 && status == 1);
}
static uint32_t swio_read_reg(uint8_t addr)
{
	assert(addr < 128);
	++read_calls;
	return registers[addr];
}
static void swio_write_reg(uint8_t addr, uint32_t val)
{
	assert(addr < 128);
	++write_calls;
	registers[addr] = val;
}
static void dmi_read_retry(uint8_t addr, uint32_t *data, uint8_t *status)
{
	*status = re_status;
	if (!re_status) {
		*data = swio_read_reg(addr);
	}
}
static void dmi_write_retry(uint8_t addr, uint32_t data, uint8_t *status)
{
	*status = re_status;
	if (!re_status) {
		swio_write_reg(addr, data);
	}
}
static void flash_prog_abort_active_stream(void) {}
static int flash_prog_commit_ramcode(uint8_t family) { abort(); }
static int flash_prog_begin_ramcode_rx(void) { abort(); }
static int flash_prog_begin_read_pump(void) { abort(); }
static int flash_prog_mass_erase(void) { abort(); }
static void flash_prog_reset(void) { abort(); }
static int tgt_sram_write_block(uint32_t addr, const uint8_t *data, uint32_t len)
{
	assert(addr == s_pipe.page_buf_addr && data == s_page_buf && len == 256);
	return 0;
}
static int flash_prog_exec_ramcode(uint32_t mask, uint32_t addr, uint32_t buf,
				   uint32_t len, uint32_t timeout)
{
	assert(addr == 0x08000000 && buf == s_pipe.page_buf_addr && len == 256);
	operation_mask = mask; /* No code is uploaded or executed. */
	return 0;
}

#include "probe.inc"

enum { LOCAL, V307_RE, BLUEPILL };
static int selected, gIndex;
static void readmcause(void) { abort(); }

static void dispatch(uint8_t *data, size_t size)
{
	reply_len = 0;
	read_calls = write_calls = 0;
	memset(response, 0xa5, sizeof(response));
	switch (selected) {
	case LOCAL:
		reply_len = wch_command(&port, data, size, response);
		break;
	case V307_RE:
		handle_group_08(data, size);
		break;
	case BLUEPILL:
		wchlink_handle_packet(data, size);
		break;
	default:
		abort();
	}
}

static int pWriteData(int dev, int ep, uint8_t *data, unsigned long *len)
{
	assert(!dev && ep == 1);
	if (*len == 4) {
		assert(selected == LOCAL && !memcmp(data, (uint8_t[]){0x81, 13, 1}, 3));
	} else {
		assert(*len == 9 && !memcmp(data, (uint8_t[]){0x81, 8, 6}, 3));
	}
	dispatch(data, *len);
	return 1;
}
static int pReadData(int dev, int ep, uint8_t *data, unsigned long *len)
{
	assert(!dev && ep == 1 && reply_len == *len);
	if (*len == 4) {
		assert(!memcmp(response, (uint8_t[]){0x82, 13, 1, 0}, 4));
	} else {
		assert(*len == 9 && !memcmp(response, (uint8_t[]){0x82, 8, 6}, 3));
	}
	memcpy(data, response, reply_len);
	return 1;
}

#define LOG_INFO(...) ((void)0)
#define LOG_ERROR(...) abort()
#include "driver.inc"

static void check_rstout(void)
{
	const uint8_t low[] = {0x81, 13, 1, 0x13};
	uint8_t wrapped[] = {0x81, 13, 2, 0x0e, 0x13};

	selected = LOCAL;
	assert(wch_command(&port, low, sizeof(low), response) == 4);
	assert(response[1] == 0x81 && !port.owner); /* No reset pin. */
	pins.reset.port = &port;
	wlink_rstout(0);
	assert(port.reset_asserted && wch_port == &port && port.mode == PORT_OFF);
	wlink_rstout(1);
	assert(!port.reset_asserted && !wch_port && !port.owner);
	assert(wch_command(&port, wrapped, sizeof(wrapped), response) == 4);
	assert(port.reset_asserted && !memcmp(response, (uint8_t[]){0x82, 13, 1, 14}, 4));
	wlink_rstout(2);
	assert(!port.reset_asserted && !wch_port && !port.owner);
	assert(wch_command(&port, wrapped, sizeof(wrapped) - 1, response) == 4);
	assert(response[1] == 0x81 && !port.owner);
	puts("PASS original WCH wlink_rstout and wrapped SetRSTPin, release, absent pin, short frame");
}

static void check_discovery(void)
{
	const uint8_t attach[] = {0x81, 13, 1, 2};
	const uint8_t reserved[] = {0x81, 8, 6, 4, 0, 0, 0, 1, 3};
	const uint32_t invalid[] = {0, UINT32_MAX, 0x12345678, 0x20500511};

	assert(wch_command(&port, reserved, sizeof(reserved), response) == 4);
	assert(response[1] == 0x81 && !port.owner);
	assert(wch_execute(reserved, sizeof(reserved), response) == 4 && response[1] == 0x81);
	for (int i = 0; i < 5; ++i) {
		uint8_t speed[] = {0x81, 12, 2, 6, i};

		assert(wch_command(&port, speed, sizeof(speed), response) == 4);
		assert(!port.owner && response[1] == (i == 0 || i == 4 ? 0x81 : 12));
	}
	for (size_t i = 0; i < sizeof(invalid) / sizeof(invalid[0]); ++i) {
		dm[DM_WCH_CHIPID] = invalid[i];
		assert(wch_command(&port, (uint8_t[]){0x81, 12, 2, 6, 0xff}, 5, response) == 4);
		assert(response[1] == 12 && !port.owner);
		assert(wch_command(&port, attach, sizeof(attach), response) == 4);
		assert(response[1] == 0x55 && !port.owner && !halted && !wch_target_attached());
	}
	puts("PASS unknown chip rejected before halt, invalid DMI and clocks keep the port idle");
}

static void check_live_target(void)
{
	const uint8_t info[] = {0x81, 17, 1, 6};
	const uint8_t region[] = {0x81, 3, 8, 8, 0, 0, 0, 0, 0, 0, 64};

	assert(wch_command(&port, (uint8_t[]){0x81, 12, 2, 5, 1}, 5, response) == 4);
	assert(wch_command(&port, info, sizeof(info), response) == 20);
	assert(get_be32(response + 16) == 0x30300514);
	assert(wch_command(&port, (uint8_t[]){0x81, 17, 1, 5}, 4, response) == 4);
	assert(response[1] == 0x55);
	assert(wch_command(&port, region, sizeof(region), response) == 4);
	assert(wch_command(&port, (uint8_t[]){0x81, 2, 1, 12}, 4, response) == 4);
	assert(wch_transfer_active());
	dm[DM_WCH_CHIPID] = 0x30700518;
	wch_task(); /* Sending even one byte to EP82 would abort this fixture. */
	assert(!wch_transfer_active());
	assert(wch_command(&port, info, sizeof(info), response) == 4 && response[1] == 0x55);
	assert(wch_command(&port, (uint8_t[]){0x81, 6, 1, 1}, 4, response) == 4);
	assert(response[1] == 0x55);
	dm[DM_WCH_CHIPID] = 0x30300514;
	fail_write_at = DM_DMCONTROL;
	fail_write_value = DMCONTROL_DMACTIVE | DMCONTROL_HALTREQ;
	assert(!rvdm_halt() && halted && dm[DM_DMCONTROL] == DMCONTROL_DMACTIVE);
	fail_write_at = DM_DMCONTROL;
	fail_write_value = DMCONTROL_DMACTIVE | DMCONTROL_RESUMEREQ;
	assert(!rvdm_resume() && halted && dm[DM_DMCONTROL] == DMCONTROL_DMACTIVE);
	fail_write_at = DM_DMCONTROL;
	fail_write_value = DMCONTROL_DMACTIVE | DMCONTROL_ACKHAVERESET;
	assert(!rvdm_reset(true) && halted && dm[DM_DMCONTROL] == DMCONTROL_DMACTIVE);
	fail_write_at = DM_DMCONTROL;
	fail_write_value = DMCONTROL_DMACTIVE;
	assert(!rvdm_halt() && fail_write_at == -1);
	assert(rvdm_halt());
	puts("PASS live ID before query and read, halt/resume/reset failures including release");
}

static void transaction(uint8_t addr, uint32_t data, uint8_t op, uint32_t expected,
			uint8_t expected_status)
{
	uint8_t echo = 0xff, status = 0xff;
	unsigned long result = 0;

	assert(DMI_OP(0, addr, data, op, &echo, &result, &status));
	assert(echo == addr && result == expected && status == expected_status);
}

static void single(uint8_t addr, uint32_t data, uint8_t op, uint32_t expected)
{
	transaction(addr, data, op, expected, DMI_OK);
}

static void check_dmi(void)
{
	uint8_t packet[64] = {0};
	const uint32_t values[] = { 0, 0x01234567, 0x89abcdef, UINT32_MAX };

	for (selected = LOCAL; selected <= BLUEPILL; ++selected) {
		memcpy(registers, dm, sizeof(registers));
		for (unsigned int i = 0; i < 128; ++i) {
			single(i, 0, DMI_OP_READ, registers[i]);
		}
		for (unsigned int i = 0; i < 4; ++i) {
			single(4, values[i], DMI_OP_WRITE, values[i]);
			single(4, 0, DMI_OP_READ, values[i]);
		}
		for (unsigned int i = 0; i < 7; ++i) {
			memcpy(packet + 9 * i, (uint8_t[]){0x81, 8, 6, i + 4, 0, 0, 0, 0, 1}, 9);
		}
		for (size_t count = 1; count <= 7; ++count) {
			size_t replies = selected == BLUEPILL ? count : 1;

			dispatch(packet, count * 9);
			assert(reply_len == 9 * replies);
			for (size_t i = 0; i < replies; ++i) {
				uint8_t *r = response + 9 * i;

				assert(!memcmp(r, (uint8_t[]){0x82, 8, 6, i + 4}, 4));
				assert(get_be32(r + 4) == (selected == LOCAL ? dm : registers)[i + 4]);
				assert(r[8] == DMI_OK);
			}
		}
		if (selected != LOCAL) {
			assert(read_calls == (selected == BLUEPILL ? 7 : 1) && !write_calls);
		}
	}
	puts("PASS WCH DMI_OP, 3 dispatchers each read 128 addresses and round-trip 4 DATA0 values");
	puts("PASS 1..7 packed frames, Bluepill processes all, V307 RE and Multi-Probe process one");
	selected = LOCAL;
	/* A second command in trailing bytes must never cause a write. */
	packet[17] = DMI_OP_WRITE;
	packet[12] = 4;
	uint32_t previous = dm[4];

	dispatch(packet, sizeof(packet));
	assert(reply_len == 9 && dm[4] == previous && previous == UINT32_MAX);
	fail_read_at = 4;
	dispatch(packet, 9);
	assert(reply_len == 9 && response[8] == DMI_FAILED);
	puts("PASS local 64-byte trailing write ignored and injected DMI read fault reported");
}

static void check_nop_and_status(void)
{
	const uint32_t marker = 0x11223344, payload = 0x50607080;

	for (selected = LOCAL; selected <= BLUEPILL; ++selected) {
		uint32_t *bank = selected == LOCAL ? dm : registers;

		/* Exercise the original host function with a nonzero payload so an
		 * unintended DATA0 write cannot be mistaken for a successful NOP. */
		single(4, marker, DMI_OP_WRITE, marker);
		single(4, payload, DMI_OP_NOP, selected == LOCAL ? 0 : payload);
		assert(!read_calls && write_calls == (selected == V307_RE));
		assert(bank[4] == (selected == V307_RE ? payload : marker));
		single(4, 0, DMI_OP_READ, bank[4]);
	}
	puts("PASS DMI NOP with payload, Multi-Probe and Bluepill preserve DATA0, V307 RE calls write");

	/* DMI_OP returning true only means that the USB transaction completed.
	 * The caller observes target failure via the separate oOP parameter. */
	selected = V307_RE;
	single(4, payload, DMI_OP_WRITE, payload);
	re_status = 3;
	transaction(4, 0, DMI_OP_READ, 0, 3);
	transaction(4, marker, DMI_OP_WRITE, marker, 3);
	assert(registers[4] == payload);
	re_status = 0;
	selected = LOCAL;
	fail_read_at = 4;
	transaction(4, 0, DMI_OP_READ, 0, DMI_FAILED);
	fail_write_at = 4;
	fail_write_value = payload;
	transaction(4, payload, DMI_OP_WRITE, payload, DMI_FAILED);
	assert(fail_read_at == -1 && fail_write_at == -1 && dm[4] == marker);
	single(4, 0, DMI_OP_READ, marker);
	puts("PASS WCH DMI_OP returns true with status 2 or 3, failed reads and writes keep DATA0");
}

static void check_verify(void)
{
	uint8_t data[256], ack[4];
	const uint8_t region[] = {0x81, 1, 8, 8, 0, 0, 0, 0, 0, 1, 0};

	for (int command = 3; command <= 4; ++command) {
		operation_mask = 0;
		s_pipe.ramcode_loaded = 1;
		handle_group_02((uint8_t[]){0x81, 2, 1, command}, 4);
		assert(s_pipe.state == FLASH_PIPE_RX_DATA && s_pipe.verify_en);
		assert(!flash_prog_commit_page(0x08000000, 256));
		assert(operation_mask == (RAMCODE_OP_UNLOCK | RAMCODE_OP_PAGE_ERASE |
					  RAMCODE_OP_PROGRAM | RAMCODE_OP_VERIFY));
	}
	puts("PASS V307 RE 02 03 and 02 04 both request program and verify on a non-erased page");
	memcpy(data, flash, sizeof(data));
	data[255] ^= 1;
	for (int command = 3; command <= 4; ++command) {
		assert(wch_command(&port, region, sizeof(region), response) == 4);
		assert(wch_command(&port, (uint8_t[]){0x81, 2, 1, command}, 4, response) == 4);
		assert(response[0] == 0x82 && wch_data_wanted());
		for (unsigned int i = 0; i < sizeof(data); i += 64) {
			wch_data_out(data + i, 64);
		}
		assert(wch_flash_ack_pending(ack));
		assert(!memcmp(ack, (uint8_t[]){0x41, 1, 1, command == 3 ? 5 : 4}, 4));
		wch_flash_ack_sent();
		assert(!memcmp(data, flash, 255));
		assert(flash[255] == (command == 3 ? 0x5a : data[255]) && flash[256] == 0x5a);
		assert(wch_command(&port, (uint8_t[]){0x81, 2, 1, 8}, 4, response) == 4);
	}
	puts("PASS Multi-Probe 02 03 rejected byte 255 without writing, 02 04 applied it, guard intact");
}

int main(void)
{
	check_rstout();
	check_discovery();
	memset(flash, 0x5a, sizeof(flash));
	dm[0x7f] = 0x30300514;
	assert(wch_command(&port, (uint8_t[]){0x81, 13, 1, 2}, 4, response) == 8);
	assert(halted && response[3] == 6);
	check_live_target();
	check_dmi();
	check_nop_and_status();
	check_verify();
	wch_close(&port);
	assert(!port.owner && !wch_port);
	return 0;
}
