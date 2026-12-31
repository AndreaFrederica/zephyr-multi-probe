/* SPDX-License-Identifier: Apache-2.0 */
/* RISC-V Debug 0.13 JTAG DTM in front of a physical WCH two-wire DM.
 * Only the TAP, IDCODE and DTMCS are local. DM addresses, values and status
 * travel over RVSWD. The bridge never fabricates a successful target access.
 */
#include "dap.h"
#include "wch/rvswd.h"
#include "wch/rvdm.h"
#include "wch/family.h"

enum state {
	RESET, IDLE, SELECT_DR, CAPTURE_DR, SHIFT_DR, EXIT1_DR, PAUSE_DR, EXIT2_DR, UPDATE_DR,
	SELECT_IR, CAPTURE_IR, SHIFT_IR, EXIT1_IR, PAUSE_IR, EXIT2_IR, UPDATE_IR,
};

static const uint8_t next[16][2] = {
	[RESET] = {IDLE, RESET},
	[IDLE] = {IDLE, SELECT_DR},
	[SELECT_DR] = {CAPTURE_DR, SELECT_IR},
	[CAPTURE_DR] = {SHIFT_DR, EXIT1_DR},
	[SHIFT_DR] = {SHIFT_DR, EXIT1_DR},
	[EXIT1_DR] = {PAUSE_DR, UPDATE_DR},
	[PAUSE_DR] = {PAUSE_DR, EXIT2_DR},
	[EXIT2_DR] = {SHIFT_DR, UPDATE_DR},
	[UPDATE_DR] = {IDLE, SELECT_DR},
	[SELECT_IR] = {CAPTURE_IR, RESET},
	[CAPTURE_IR] = {SHIFT_IR, EXIT1_IR},
	[SHIFT_IR] = {SHIFT_IR, EXIT1_IR},
	[EXIT1_IR] = {PAUSE_IR, UPDATE_IR},
	[PAUSE_IR] = {PAUSE_IR, EXIT2_IR},
	[EXIT2_IR] = {SHIFT_IR, UPDATE_IR},
	[UPDATE_IR] = {IDLE, SELECT_DR},
};

enum instruction { IDCODE = 0x01, DTMCS = 0x10, DMI = 0x11 };

bool rv_dtm_open(struct dap_session *d)
{
	struct probe_port *p = d->port;
	uint32_t id;

	if (port_acquire(p, d->owner, WCH_RV_MODE)) {
		return false;
	}
	port_period(p, MAX(d->period_ns, 2000U));
	rvswd_bus_init(p);
	rvswd_bus_wake(p);
	/* Some QingKe DMs need a second dmactive write after waking up. Leave
	 * halt/resume/reset entirely to the OpenOCD RISC-V target driver.
	 */
	rvswd_bus_write(p, DM_DMCONTROL, DMCONTROL_DMACTIVE);
	if (rvswd_bus_write(p, DM_DMCONTROL, DMCONTROL_DMACTIVE) != DMI_OK ||
	    rvswd_bus_read(p, DM_WCH_CHIPID, &id) != DMI_OK || !id || id == UINT32_MAX) {
		dap_disconnect(d);
		return false;
	}
#ifdef CONFIG_PROBE_WCH_SWIO
	if (p->mode == PORT_SWIO ? !wch_is_v003(id) : (id >> 20) == 3) {
		dap_disconnect(d);
		return false;
	}
#endif
	d->dtm = (struct rv_dtm){.enabled = true, .ir = IDCODE, .chip_id = id};
	d->chain_len = 0;
	d->mode = PORT_JTAG;
	return true;
}

static void update(struct dap_session *d)
{
	struct rv_dtm *t = &d->dtm;
	uint8_t op = t->shift & 3U;
	uint8_t addr = t->shift >> 34;
	uint32_t data = t->shift >> 2;

	if (t->ir == DTMCS && (t->shift & (BIT(16) | BIT(17)))) {
		/* No outstanding asynchronous requests. dmireset and dmihardreset
		 * both clear the sticky transport error, never reset the hart. */
		t->reply = t->error = 0;
	}
	if (t->ir != DMI || t->error) {
		return;
	}
	switch (op) {
	case DMI_OP_NOP:
		t->reply = 0;
		return;
	case DMI_OP_READ:
		t->error = rvswd_bus_read(d->port, addr, &data);
		break;
	case DMI_OP_WRITE:
		t->error = rvswd_bus_write(d->port, addr, data);
		break;
	default:
		t->error = DMI_FAILED;
		break;
	}
	t->reply = ((uint64_t)addr << 34) | ((uint64_t)data << 2) | t->error;
}

bool rv_dtm_cycle(struct dap_session *d, bool tms, bool tdi)
{
	struct rv_dtm *t = &d->dtm;
	bool tdo = false;

	switch (t->tap) {
	case RESET:
		t->ir = IDCODE;
		break;
	case CAPTURE_IR:
		t->shift = 1;
		t->bits = 5;
		break;
	case CAPTURE_DR:
		t->bits = 32;
		switch (t->ir) {
		case IDCODE:
			t->shift = RV_DTM_IDCODE;
			break;
		case DTMCS:
			/* version=1, abits=7, idle=1, sticky status in dmistat */
			t->shift = 0x1071U | ((uint32_t)t->error << 10);
			break;
		case DMI:
			t->bits = 41;
			t->shift = t->reply;
			break;
		default:
			t->bits = 1; /* BYPASS */
			t->shift = 0;
			break;
		}
		break;
	case SHIFT_IR:
	case SHIFT_DR:
		tdo = t->shift & 1U;
		t->shift = (t->shift >> 1) | ((uint64_t)tdi << (t->bits - 1));
		break;
	case UPDATE_IR:
		t->ir = t->shift;
		break;
	case UPDATE_DR:
		update(d);
		break;
	default:
		break;
	}
	t->tap = next[t->tap][tms];
	return tdo;
}
