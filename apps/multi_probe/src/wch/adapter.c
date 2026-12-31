/* SPDX-License-Identifier: Apache-2.0 */
#include "adapter.h"
#include "rvswd.h"
#include "wch.h"
#include "wch_flash.h"
#include <string.h>

struct probe_port *wch_port;
static uint8_t speed_request[5];

void wch_close(struct probe_port *p)
{
	wch_usb_data_cancel();
	if (atomic_get(&p->owner) == PORT_USB) {
		wch_flash_write_end();
		port_release(p, PORT_USB);
	}
	wch_forget_target();
	wch_port = NULL;
	speed_request[0] = 0;
}

static bool program_command(uint8_t sub)
{
	return (sub >= 1 && sub <= 8) || sub == 0x0b || sub == 0x0c;
}

size_t wch_command(struct probe_port *p, const uint8_t *q, size_t len, uint8_t *reply)
{
	static const uint8_t no_target[] = {0x81, 0x55, 1, 1};
	static const uint8_t invalid[] = {0x82, 0x81, 1, 0xff};

	if (len < 3 || q[0] != 0x81 || q[2] > len - 3 || len > WCH_PACKET_SIZE) {
		memcpy(reply, invalid, sizeof(invalid));
		return sizeof(invalid);
	}
	/* Ignore probes, invalid frames, unsupported IAP, option writes and
	 * unknown commands before requesting a port. Some host tools send
	 * discovery requests without a subsequent detach. */
	bool control = q[1] == 0x0d && q[2] >= 1;
	bool single = control && q[2] == 1;
	bool detach = single && q[3] == 0xff;
	/* WCH OpenOCD wlink_rstout sends a single selector. Rust wlink's
	 * SetRSTPin wraps it in 0x0e. Keep the old echo for that form.
	 */
	uint8_t rst = single ? q[3] : 0;

	if (control && q[2] == 2 && q[3] == 0x0e) {
		rst = q[4];
	}

	if (single && (q[3] == 1 || q[3] == 0x17 || q[3] == 4)) {
		return wch_execute(q, 3 + q[2], reply);
	}
#ifdef CONFIG_PROBE_WCH_SWIO
	/* WCH OpenOCD requests RedetectChip after V003 attach. Refuse a
	 * stale port, an in-progress transfer and two-wire negotiation. */
	if (single && q[3] == 3 && wch_single_wire()) {
		if (wch_port == p && wch_target_attached() && !wch_transfer_active()) {
			return wch_execute(q, 4, reply);
		}
		memcpy(reply, no_target, sizeof(no_target));
		return sizeof(no_target);
	}
	if (control && q[2] == 2 && q[3] == 0xee && wch_single_wire()) {
		memcpy(reply, invalid, sizeof(invalid));
		return sizeof(invalid);
	}
#endif
	/* Check every speed hint before caching it, including two-wire builds. */
	if (q[1] == 0x0c && q[2] == 2 && q[4] != 0xff && (q[4] < 1 || q[4] > 3)) {
		memcpy(reply, invalid, sizeof(invalid));
		return sizeof(invalid);
	}
	/* MRS brackets V205 attach with EE 02 and EE 03.
	 * Keep discovery passive and confirm the live link
	 * after attach, without detaching or changing the SDI print setting. */
	if (control && q[2] == 2 && q[3] == 0xee && (q[4] == 2 || q[4] == 3)) {
		bool ok = q[4] == 2 ? !wch_port :
			  wch_port == p && !wch_transfer_active() && wch_confirm_target();

		memcpy(reply, (uint8_t[]){0x82, 0x0d, 1, ok ? 0 : 0xff}, 4);
		return 4;
	}
	if (detach && !wch_port) {
		speed_request[0] = 0;
		memcpy(reply, (uint8_t[]){0x82, 0x0d, 0x01, 0xff}, 4);
		return 4;
	}
	/* The utility also probes clock support with 0xff. Delay driving the
	 * pins until there is an operation that actually needs the target. */
	if (!wch_port && q[1] == 0x0c && q[2] == 2) {
		memcpy(speed_request, q, sizeof(speed_request));
		memcpy(reply, (uint8_t[]){0x82, 0x0c, 1, 1}, 4);
		return 4;
	}
	if (rst >= 0x13 && rst <= 0x15 && p->pins->reset.port && !wch_transfer_active()) {
		bool asserted = rst == 0x13;

		if (!wch_port && port_acquire(p, PORT_USB, PORT_OFF)) {
			memcpy(reply, no_target, sizeof(no_target));
			return sizeof(no_target);
		}
		/* Open drain. A release never drives high against the target. */
		port_reset(p, false, asserted);
		bool failed = p->error != 0;

		if (!wch_port) {
			if (failed || !asserted) {
				port_release(p, PORT_USB);
			} else {
				wch_port = p;
			}
		} else if (p->mode == PORT_OFF && !asserted) {
			wch_close(p);
		}
		memcpy(reply, failed ? no_target : (uint8_t[]){0x82, 0x0d, 1, single ? 0 : 0x0e}, 4);
		return 4;
	}
	bool valid = (single && (q[3] == 2 || detach)) ||
		     (q[1] == 0x0c && q[2] == 2) ||
		     (q[1] == 8 && q[2] == 6 && q[3] < 128 && q[8] <= DMI_OP_WRITE) ||
		     (q[1] == 0x0a && q[2] == 5 && wch_port && wch_target_attached()) ||
		     (q[1] == 0x0b && q[2] == 1 && q[3] >= 1 && q[3] <= 3) ||
		     (q[1] == 6 && q[2] == 1 && (q[3] == 1 || q[3] == 4)) ||
		     (q[1] == 0x11 && q[2] == 1) ||
		     (q[1] == 2 && q[2] == 1 && program_command(q[3])) ||
		     ((q[1] == 1 || q[1] == 3) && q[2] == 8);

	if (!valid) {
		memcpy(reply, invalid, sizeof(invalid));
		return sizeof(invalid);
	}
	if (wch_port && p->mode == PORT_OFF) {
		wch_close(p);
		if (detach) {
			memcpy(reply, (uint8_t[]){0x82, 0x0d, 1, 0xff}, 4);
			return 4;
		}
	}
	if (!wch_port) {
		if (port_acquire(p, PORT_USB, WCH_RV_MODE)) {
			memcpy(reply, no_target, sizeof(no_target));
			return sizeof(no_target);
		}
		wch_port = p;
		wch_init();
		if (speed_request[0]) {
			wch_execute(speed_request, sizeof(speed_request), reply);
			speed_request[0] = 0;
		}
	}
	size_t n = wch_execute(q, 3 + q[2], reply);

	if (detach || (control && q[3] == 2 && reply[0] != 0x82)) {
		wch_close(p);
	}
	return n;
}
