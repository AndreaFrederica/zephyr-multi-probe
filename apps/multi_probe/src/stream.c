/* SPDX-License-Identifier: Apache-2.0 */
#include <stdio.h>
#include <string.h>
#include "stream.h"

#define LIMIT CONFIG_PROBE_TCP_BUFFER

static int xvc(struct debug_stream *s, size_t used, size_t *reply)
{
	struct probe_port *p = s->dap.port;
	const uint8_t *q = s->in;
	uint8_t *r = s->out;

	if (memcmp(q, "getinfo:", MIN(used, 8U)) == 0) {
		if (used < 8) {
			return 0;
		}
		*reply = snprintf((char *)r, sizeof(s->out), "xvcServer_v1.0:%u\n", LIMIT);
		return 8;
	}
	if (memcmp(q, "settck:", MIN(used, 7U)) == 0) {
		if (used < 11) {
			return 0;
		}
		if (port_acquire(p, PORT_TCP, PORT_JTAG)) {
			return -EBUSY;
		}
		sys_put_le32(port_period(p, sys_get_le32(q + 7)), r);
		*reply = 4;
		return 11;
	}
	if (memcmp(q, "shift:", MIN(used, 6U))) {
		return -EPROTO;
	}
	if (used < 10) {
		return 0;
	}
	uint32_t bits = sys_get_le32(q + 6);

	if (!bits || bits > 8U * LIMIT) {
		return -EMSGSIZE;
	}
	size_t bytes = DIV_ROUND_UP(bits, 8U);

	if (used < 10 + 2 * bytes) {
		return 0;
	}
	if (port_acquire(p, PORT_TCP, PORT_JTAG)) {
		return -EBUSY;
	}
	/* Long, slow scans yield to the other ports between byte boundaries.
	 * Keep the complete request and partial TDO reply until the last bit.
	 */
	if (!s->shift_bit) {
		memset(r, 0, bytes);
	}
	uint32_t start = k_uptime_get_32();

	for (uint32_t i = s->shift_bit; i < bits; ++i) {
		uint8_t bit = BIT(i % 8);
		uint32_t offset = 10 + i / 8;

		if (i % 8 == 0 && port_check(p)) {
			return -EIO;
		}
		if (i % 8 == 0 && i > s->shift_bit && k_uptime_get_32() - start >= 2) {
			s->shift_bit = i;
			return 0;
		}
		if (jtag_cycle(p, q[offset] & bit, q[offset + bytes] & bit)) {
			r[i / 8] |= bit;
		}
	}
	s->shift_bit = 0;
	*reply = bytes;
	return p->error ? -EIO : (int)(10 + 2 * bytes);
}

static int bitbang(struct debug_stream *s, size_t used, size_t *reply)
{
	struct probe_port *p = s->dap.port;
	size_t i;
	uint32_t start = k_uptime_get_32();

	for (i = 0; i < MIN(used, LIMIT); ++i) {
		uint8_t c = s->in[i];
		enum probe_mode mode;

		if (i && k_uptime_get_32() - start >= 2) {
			break;
		}
		if (c == 'Q') {
			return i ? (int)i : -ECONNRESET;
		}
		if (c == 'B' || c == 'b') {
			continue; /* optional blink */
		}
		if (c == 'z' || c == 'Z') {
			k_busy_wait(c == 'Z' ? 1000 : 1);
			continue;
		}
		if (c >= 'r' && c <= 'u') {
			mode = s->dap.mode ? s->dap.mode : PORT_SWD;
		} else if (c == 'R' || (c >= '0' && c <= '7')) {
			mode = PORT_JTAG;
		} else if (c == 'O' || c == 'o' || (c >= 'c' && c <= 'g')) {
			mode = PORT_SWD;
		} else {
			return -EPROTO;
		}
		if (port_acquire(p, PORT_TCP, mode)) {
			return -EBUSY;
		}
		s->dap.mode = mode;
		if (c >= 'r' && c <= 'u') {
			port_reset(p, true, (c - 'r') & 2);
			port_reset(p, false, (c - 'r') & 1);
		} else if (c == 'R' || c == 'c') {
			bool bit = port_get(p, c == 'R' ? &p->pins->tdo : &p->pins->dio);

			s->out[(*reply)++] = bit ? '1' : '0';
		} else if (c == 'O' || c == 'o') {
			port_direction(p, c == 'O');
		} else if (mode == PORT_JTAG) {
			port_dio(p, (c - '0') & 2);
			port_put(p, &p->pins->tdi, (c - '0') & 1);
			port_clk(p, (c - '0') & 4);
		} else {
			if (p->driving) {
				port_dio(p, (c - 'd') & 1);
			}
			port_clk(p, (c - 'd') & 2);
		}
		if (p->error) {
			return -EIO;
		}
	}
	return i;
}

int probe_parse(struct debug_stream *s, enum service service, size_t used, size_t *reply)
{
	*reply = 0;
	if (!used) {
		return 0;
	}
	if (service == XVC) {
		return xvc(s, used, reply);
	}
	if (service == REMOTE_BITBANG) {
		return bitbang(s, used, reply);
	}
#ifdef CONFIG_PROBE_DAP
	if (service == DAP_TCP) {
		if (used < 8) {
			return 0;
		}
		size_t len = sys_get_le16(s->in + 4);

		if (memcmp(s->in, "DAP\0", 4) || !len || len > LIMIT || s->in[6] != 1 || s->in[7]) {
			return -EPROTO;
		}
		if (used < 8 + len) {
			return 0;
		}
		size_t n = dap_execute(&s->dap, s->in + 8, len, s->out + 8);

		memcpy(s->out, "DAP\0", 4);
		sys_put_le16(n, s->out + 4);
		s->out[6] = 2;
		s->out[7] = 0;
		*reply = 8 + n;
		return 8 + len;
	}
#endif
	return -ENOTSUP;
}
