/* SPDX-License-Identifier: Apache-2.0 */
/* CMSIS-DAP v2 command interpreter. All mutable state belongs to the transport
 * session. No USB endpoint numbers or board GPIO assignments are used here.
 */
#include <string.h>
#include "dap.h"

enum dap_cmd {
	INFO = 0,
	HOST_STATUS = 1,
	CONNECT = 2,
	DISCONNECT = 3,
	TRANSFER_CONFIGURE = 4,
	TRANSFER = 5,
	TRANSFER_BLOCK = 6,
	TRANSFER_ABORT = 7,
	WRITE_ABORT = 8,
	DELAY = 9,
	RESET_TARGET = 10,
	SWJ_PINS = 0x10,
	SWJ_CLOCK = 0x11,
	SWJ_SEQUENCE = 0x12,
	SWD_CONFIGURE = 0x13,
	JTAG_SEQUENCE = 0x14,
	JTAG_CONFIGURE = 0x15,
	JTAG_IDCODE = 0x16,
	SWD_SEQUENCE = 0x1d,
	RVSWD_BRIDGE = 0x80,
};

#define MATCH_VALUE BIT(4)
#define MATCH_MASK  BIT(5)
#define DAP_ERROR   0xff

void dap_init(struct dap_session *d, struct probe_port *p, enum probe_owner owner, uint16_t size)
{
	*d = (struct dap_session){
		.port = p,
		.owner = owner,
		.packet_size = size,
		.turnaround = 1,
		.retries = 100,
		.period_ns = DIV_ROUND_UP(1000000000U, CONFIG_PROBE_CLOCK_HZ),
	};
}

void dap_disconnect(struct dap_session *d)
{
	port_release(d->port, d->owner);
	d->mode = PORT_OFF;
	d->chain_len = 0;
#ifdef CONFIG_PROBE_RVSWD_DTM
	d->dtm.enabled = false;
#endif
}

static inline bool virtual_tap(const struct dap_session *d)
{
#ifdef CONFIG_PROBE_RVSWD_DTM
	return d->dtm.enabled;
#else
	ARG_UNUSED(d);
	return false;
#endif
}

static inline bool scan_bit(struct dap_session *d, bool tms, bool tdi)
{
#ifdef CONFIG_PROBE_RVSWD_DTM
	if (virtual_tap(d)) {
		return rv_dtm_cycle(d, tms, tdi);
	}
#endif
	return jtag_cycle(d->port, tms, tdi);
}

static uint8_t capabilities(const struct dap_session *d)
{
	uint8_t caps = BIT(0) | (port_has_jtag(d->port) ? BIT(1) : 0);

#ifdef CONFIG_PROBE_RVSWD_DTM
	if (d->route == ROUTE_SWD) {
		return BIT(0);
	}
	if (d->route == ROUTE_JTAG || d->route == ROUTE_RVSWD) {
		return BIT(1);
	}
	if (d->physical_only) {
		return caps;
	}
	/* OpenOCD needs to select JTAG before its jtag_init hook can request
	 * the two-wire bridge. Raw scans still require actual TDI/TDO pins. */
	caps |= BIT(1);
#endif
	return caps;
}

static size_t info(struct dap_session *d, uint8_t id, uint8_t *r)
{
	const char *s = NULL;

	r[1] = 0;
	switch (id) {
	case 0x01:
		s = "Zephyr";
		break;
	case 0x02:
		s = "Multi-Probe CMSIS-DAP";
		break;
	case 0x03:
		s = probe_id;
		break;
	case 0x04:
		s = "2.1.0";
		break;
	case 0x09:
		s = "1.0";
		break;
	case 0xf0:
		r[1] = 1;
		r[2] = capabilities(d);
		break;
	case 0xfe:
		r[1] = 1;
		r[2] = 1; /* only one request can be in flight */
		break;
	case 0xff:
		r[1] = 2;
		sys_put_le16(d->packet_size, r + 2);
		break;
	default:
		break;
	}
	if (s) {
		r[1] = MIN(strlen(s) + 1U, MIN(255U, d->packet_size - 2U));
		memcpy(r + 2, s, r[1]);
		r[1 + r[1]] = 0;
	}
	return 2U + r[1];
}

static bool connected(struct dap_session *d)
{
	return d->mode && atomic_get(&d->port->owner) == d->owner && !port_check(d->port);
}

static uint8_t pins(struct dap_session *d, const uint8_t *q)
{
	struct probe_port *p = d->port;
	const struct probe_pins *s = p->pins;
	uint8_t value = q[1], select = q[2];
	uint32_t wait = MIN(sys_get_le32(q + 3), 1000000U);
	uint32_t start = k_uptime_get_32();
	uint8_t state;

	if (virtual_tap(d)) {
		/* Only nRESET may be forwarded to the real two-wire target. */
		select &= BIT(7);
	}
	if (select & BIT(1)) {
		port_direction(p, true);
		port_dio(p, value & BIT(1));
	}
	if (d->mode == PORT_JTAG && (select & BIT(2)) &&
	    (!IS_ENABLED(CONFIG_PROBE_RVSWD_DTM) || port_has_jtag(p))) {
		port_put(p, &s->tdi, value & BIT(2));
	}
	if (select & BIT(0)) {
		port_clk(p, value & BIT(0));
	}
	if (select & BIT(5)) {
		port_reset(p, true, !(value & BIT(5)));
	}
	if (select & BIT(7)) {
		port_reset(p, false, !(value & BIT(7)));
	}
	do {
		state = port_get(p, &s->clk) | (port_get(p, &s->dio) << 1);
		if (d->mode == PORT_JTAG && !virtual_tap(d) &&
		    (!IS_ENABLED(CONFIG_PROBE_RVSWD_DTM) || port_has_jtag(p))) {
			state |= (port_get(p, &s->tdi) << 2) | (port_get(p, &s->tdo) << 3);
		}
		if (!s->trst.port || !port_get(p, &s->trst)) {
			state |= BIT(5);
		}
		if (!s->reset.port || !port_get(p, &s->reset)) {
			state |= BIT(7);
		}
		if (!wait || !((state ^ value) & select) || port_check(p)) {
			break;
		}
		k_busy_wait(MIN(wait, 10U));
		wait -= MIN(wait, 10U);
	} while (wait && k_uptime_get_32() - start < 1000U);
	return state;
}

/* Check the complete request and the largest possible response before
 * clocking the first bit, including padded FS packets and partial TCP reads.
 */
static bool transfers_fit(const uint8_t *q, size_t len, size_t cap, bool block)
{
	if (len < (block ? 5U : 3U)) {
		return false;
	}
	if (block) {
		size_t count = sys_get_le16(q + 2);

		return !(q[4] & 0xf0) && count <= ((q[4] & SWD_READ) ? cap - 4 : len - 5) / 4;
	}
	size_t pos = 3, out = 3;

	for (int i = 0; i < q[2]; ++i) {
		if (pos >= len) {
			return false;
		}
		uint8_t req = q[pos++];

		if ((req & 0xc0) || (req & ((req & SWD_READ) ? MATCH_MASK : MATCH_VALUE))) {
			return false;
		}
		if ((req & SWD_READ) && !(req & MATCH_VALUE)) {
			out += 4;
		} else {
			pos += 4;
		}
	}
	return pos <= len && out <= cap;
}

static uint8_t read_word(struct dap_session *d, uint8_t idx, uint8_t req, uint32_t *v)
{
#ifdef CONFIG_PROBE_JTAG_DP
	if (d->mode == PORT_JTAG) {
		return jtag_dp_transfer(d, idx, req, v);
	}
#else
	ARG_UNUSED(idx);
#endif
	uint8_t ack = swd_transfer(d, req, v);

	/* AP reads are posted. Drain each read before reporting it as complete. */
	if (ack == SWD_OK && (req & SWD_AP)) {
		ack = swd_transfer(d, SWD_RDBUFF, v);
	}
	return ack;
}

static size_t transfers(struct dap_session *d, const uint8_t *q, size_t len, uint8_t *r)
{
	bool block = q[0] == TRANSFER_BLOCK;
	size_t pos = block ? 5 : 3, out = block ? 4 : 3;
	uint8_t ack = SWD_ERROR;
	uint16_t done = 0;
	bool posted_write = false;
	uint32_t v = 0;

	if (!connected(d) || !transfers_fit(q, len, d->packet_size, block)) {
		goto finish;
	}
	if (d->mode != PORT_SWD && (!IS_ENABLED(CONFIG_PROBE_JTAG_DP) || virtual_tap(d) ||
				   q[1] >= d->chain_len || d->ir_len[q[1]] < 4)) {
		goto finish;
	}
	uint16_t count = block ? sys_get_le16(q + 2) : q[2];

	ack = SWD_OK;
	for (; done < count; ++done) {
		uint8_t req = block ? q[4] : q[pos++];

		if (!(req & SWD_READ)) {
			v = sys_get_le32(q + pos);
			pos += 4;
			if (req & MATCH_MASK) {
				d->match_mask = v;
				continue;
			}
#ifdef CONFIG_PROBE_JTAG_DP
			if (d->mode == PORT_JTAG) {
				ack = jtag_dp_transfer(d, q[1], req, &v);
			} else
#endif
			{
				ack = swd_transfer(d, req, &v);
				posted_write = (req & 0xf) != 0x0c;
			}
		} else if (req & MATCH_VALUE) {
			uint32_t match = sys_get_le32(q + pos);

			pos += 4;
			for (int i = 0; i <= d->match_retries; ++i) {
				ack = read_word(d, q[1], req, &v);
				if (ack != SWD_OK || (v & d->match_mask) == match) {
					break;
				}
				ack |= SWD_MISMATCH;
			}
			posted_write = false;
		} else {
			ack = read_word(d, q[1], req, &v);
			if (ack == SWD_OK) {
				sys_put_le32(v, r + out);
				out += 4;
			}
			posted_write = false;
		}
		if (ack != SWD_OK) {
			break;
		}
	}
	if (posted_write && ack == SWD_OK) {
		ack = swd_transfer(d, SWD_RDBUFF, &v);
	}
finish:
	if (block) {
		sys_put_le16(done, r + 1);
		r[3] = ack;
	} else {
		r[1] = done;
		r[2] = ack;
	}
	return out;
}

static size_t sequences(struct dap_session *d, const uint8_t *q, size_t len, uint8_t *r)
{
	bool jtag = q[0] == JTAG_SEQUENCE;
	size_t out = 2;

	if (len < 2 || d->mode != (jtag ? PORT_JTAG : PORT_SWD) || !connected(d)) {
		return 2;
	}
	for (int pass = 0; pass < 2; ++pass) {
		size_t pos = 2;

		out = 2;
		for (int i = 0; i < q[1]; ++i) {
			if (pos >= len) {
				return 2;
			}
			uint8_t flags = q[pos++];
			bool capture = flags & BIT(7);
			bool send = jtag || !capture;
			unsigned int n = (flags & 63U) ? (flags & 63U) : 64U;
			size_t bytes = DIV_ROUND_UP(n, 8U);

			if ((send && pos + bytes > len) ||
			    (capture && out + bytes > d->packet_size)) {
				return 2;
			}
			if (pass && port_check(d->port)) {
				return 2;
			}
			if (pass && jtag) {
				if (capture) {
					memset(r + out, 0, bytes);
				}
				for (int b = 0; b < n; ++b) {
					bool tdi = q[pos + b / 8] & BIT(b % 8);
					bool tdo = scan_bit(d, flags & BIT(6), tdi);

					if (capture && tdo) {
						r[out + b / 8] |= BIT(b % 8);
					}
				}
			} else if (pass) {
				swd_sequence(d->port, n, send ? q + pos : NULL,
					     capture ? r + out : NULL);
			}
			pos += send ? bytes : 0;
			out += capture ? bytes : 0;
		}
	}
	r[1] = 0;
	return out;
}

/* DAP_JTAG_IDCODE is entered and left in Run-Test/Idle. Bypass registers
 * before/after the selected TAP are one bit long in the DR scan.
 */
static uint32_t idcode(struct dap_session *d, uint8_t idx)
{
	struct probe_port *p = d->port;
	uint32_t value = 0;

	for (int ir = 1; ir >= 0; --ir) {
		jtag_cycle(p, true, false);
		if (ir) {
			jtag_cycle(p, true, false);
		}
		jtag_cycle(p, false, false);
		jtag_cycle(p, false, false);
		for (int tap = 0; tap < d->chain_len; ++tap) {
			int bits = ir ? d->ir_len[tap] : (tap == idx ? 32 : 1);

			for (int b = 0; b < bits; ++b) {
				bool last = tap + 1 == d->chain_len && b + 1 == bits;
				bool tdi = ir && (tap != idx || b != 0);
				bool tdo = jtag_cycle(p, last, tdi);

				if (!ir && tap == idx && tdo) {
					value |= BIT(b);
				}
			}
		}
		jtag_cycle(p, true, false);
		jtag_cycle(p, false, false);
	}
	return value;
}

size_t dap_execute(struct dap_session *d, const uint8_t *q, size_t len, uint8_t *r)
{
	struct probe_port *p = d->port;
	size_t n = 2;

	if (!len || len > d->packet_size) {
		r[0] = DAP_ERROR;
		return 1;
	}
	d->started = k_uptime_get_32();
	r[0] = q[0];
	r[1] = DAP_ERROR;
#ifdef CONFIG_PROBE_RVSWD_DTM
	/* OpenOCD selects JTAG before the target-specific jtag_init hook.
	 * Keep TDI, TMS and TCK floating until the first physical operation.
	 * A bridge command can now go straight from idle to two-wire RVSWD.
	 */
	if (d->mode == PORT_JTAG && !virtual_tap(d) && p->mode == PORT_OFF &&
	    (q[0] == JTAG_SEQUENCE || q[0] == JTAG_IDCODE || q[0] == SWJ_SEQUENCE ||
	     (q[0] == SWJ_PINS && len >= 7 && (q[2] & 7)) ||
	     ((q[0] == TRANSFER || q[0] == TRANSFER_BLOCK || q[0] == WRITE_ABORT) &&
	      d->chain_len))) {
		if (!connected(d) || port_acquire(p, d->owner, PORT_JTAG)) {
			dap_disconnect(d);
		} else {
			port_period(p, d->period_ns);
		}
	}
#endif
	switch (q[0]) {
	case INFO:
		return info(d, len > 1 ? q[1] : 0, r);
	case HOST_STATUS:
		r[1] = len >= 3 ? 0 : DAP_ERROR;
		break;
	case CONNECT:
		r[1] = 0;
		if (len >= 2 && q[1] <= 2) {
			enum probe_mode mode = q[1] == 2 ? PORT_JTAG : PORT_SWD;
			enum probe_mode physical = mode;

#ifdef CONFIG_PROBE_RVSWD_DTM
			if (!q[1] && capabilities(d) == BIT(1)) {
				mode = PORT_JTAG;
			}
			if (!(capabilities(d) & (mode == PORT_JTAG ? BIT(1) : BIT(0)))) {
				break;
			}
			if (d->route == ROUTE_RVSWD) {
				r[1] = rv_dtm_open(d) ? 2 : 0;
				break;
			}
			physical = mode == PORT_JTAG && d->route == ROUTE_OPENOCD &&
				   !d->physical_only ? PORT_OFF : mode;
			d->dtm.enabled = false;
#endif
			if (port_acquire(p, d->owner, physical) == 0) {
				d->chain_len = 0;
				d->mode = mode;
				port_period(p, d->period_ns);
				r[1] = mode == PORT_JTAG ? 2 : 1;
			}
		}
		break;
#ifdef CONFIG_PROBE_RVSWD_DTM
	case RVSWD_BRIDGE:
		/* Issued by the OpenOCD jtag_init hook, before its first scan.
		 * A negative reply must fail cmsis-dap cmd, not expose a fake TAP.
		 */
		if (len != 4 || q[1] != 'M' || q[2] != 'P' || q[3] != 1 ||
		    d->physical_only || d->mode != PORT_JTAG || !connected(d) ||
		    (d->route != ROUTE_OPENOCD && d->route != ROUTE_RVSWD) ||
		    (!virtual_tap(d) && !rv_dtm_open(d))) {
			r[0] = DAP_ERROR;
			return 1;
		}
		sys_put_le32(d->dtm.chip_id, r + 1);
		return 5;
#endif
	case DISCONNECT:
		dap_disconnect(d);
		r[1] = 0;
		break;
	case TRANSFER_CONFIGURE:
		if (len >= 6) {
			d->idle = q[1];
			d->retries = sys_get_le16(q + 2);
			d->match_retries = sys_get_le16(q + 4);
			r[1] = 0;
		}
		break;
	case TRANSFER:
	case TRANSFER_BLOCK:
		n = transfers(d, q, len, r);
		break;
	case TRANSFER_ABORT:
		/* With one packet in flight there is no queued transfer. */
		r[1] = 0;
		break;
	case WRITE_ABORT:
#ifdef CONFIG_PROBE_JTAG_DP
		if (len >= 6 && d->mode == PORT_JTAG && !virtual_tap(d) && connected(d) &&
		    q[1] < d->chain_len && d->ir_len[q[1]] >= 4) {
			r[1] = jtag_dp_abort(d, q[1], sys_get_le32(q + 2)) ? 0 : DAP_ERROR;
			break;
		}
#endif
		if (len >= 6 && d->mode == PORT_SWD && connected(d)) {
			uint32_t value = sys_get_le32(q + 2);

			r[1] = swd_transfer(d, 0, &value) == SWD_OK ? 0 : DAP_ERROR;
		}
		break;
	case DELAY:
		if (len >= 3) {
			k_busy_wait(sys_get_le16(q + 1));
			r[1] = 0;
		}
		break;
	case RESET_TARGET:
		r[2] = 0;
		n = 3;
		if (connected(d)) {
			r[1] = 0;
			if (p->pins->reset.port) {
				port_reset(p, false, true);
				k_msleep(10);
				port_reset(p, false, false);
				r[2] = 1;
			}
		}
		break;
	case SWJ_PINS:
		if (len >= 7 && connected(d)) {
			r[1] = pins(d, q);
		}
		break;
	case SWJ_CLOCK:
		if (len >= 5 && sys_get_le32(q + 1) >= 1000U) {
			uint32_t hz = MIN(10000000U, sys_get_le32(q + 1));

			d->period_ns = DIV_ROUND_UP(1000000000U, hz);
			if (connected(d)) {
				port_period(p, virtual_tap(d) ? MAX(2000U, d->period_ns) : d->period_ns);
			}
			r[1] = 0;
		}
		break;
	case SWJ_SEQUENCE:
		if (len > 2 && connected(d)) {
			unsigned int bits = q[1] ? q[1] : 256;

			if (len < 2 + DIV_ROUND_UP(bits, 8)) {
				break;
			}
			if (d->mode == PORT_SWD) {
				swd_sequence(p, bits, q + 2, NULL);
			} else {
				for (int i = 0; i < bits; ++i) {
					scan_bit(d, q[2 + i / 8] & BIT(i % 8), false);
				}
			}
			r[1] = 0;
		}
		break;
	case SWD_CONFIGURE:
		if (len >= 2) {
			d->turnaround = 1 + (q[1] & 3);
			d->data_phase = q[1] & BIT(2);
			r[1] = 0;
		}
		break;
	case SWD_SEQUENCE:
	case JTAG_SEQUENCE:
		n = sequences(d, q, len, r);
		break;
	case JTAG_CONFIGURE:
		d->chain_len = 0;
		if (len >= 2 && q[1] <= ARRAY_SIZE(d->ir_len) && len >= 2U + q[1] &&
		    (!virtual_tap(d) || (q[1] == 1 && q[2] == 5)) &&
		    d->mode == PORT_JTAG && connected(d)) {
			for (int i = 0; i < q[1]; ++i) {
				if (!q[2 + i] || q[2 + i] > 32) {
					return 2;
				}
				d->ir_len[i] = q[2 + i];
			}
			d->chain_len = q[1];
			r[1] = 0;
		}
		break;
	case JTAG_IDCODE:
		if (len >= 2 && q[1] < d->chain_len && d->mode == PORT_JTAG && connected(d)) {
#ifdef CONFIG_PROBE_RVSWD_DTM
			if (virtual_tap(d)) {
				if (q[1] || d->chain_len != 1 || d->ir_len[0] != 5) {
					break;
				}
				sys_put_le32(RV_DTM_IDCODE, r + 2);
			} else
#endif
			{
				sys_put_le32(idcode(d, q[1]), r + 2);
			}
			r[1] = 0;
			n = 6;
		}
		break;
	default:
		r[0] = DAP_ERROR;
		return 1;
	}
	if (d->mode && !connected(d)) {
		dap_disconnect(d);
		if (q[0] != TRANSFER && q[0] != TRANSFER_BLOCK) {
			r[1] = q[0] == CONNECT ? 0 : DAP_ERROR;
		}
	}
	return n;
}
