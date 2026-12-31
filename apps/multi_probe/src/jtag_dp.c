/* SPDX-License-Identifier: Apache-2.0 */
/* ARM ADIv5 JTAG-DP, one request at a time. The target returns the result
 * of the previous scan. Drain each accepted request with a harmless RDBUFF
 * read, including writes. NEVER replay an accepted write on a delayed WAIT.
 */
#include "dap.h"

/* The DP opcode is four bits with leading ones for longer instruction registers. */
enum instruction { ABORT = -8, DPACC = -6, APACC = -5 };

static uint64_t scan(struct dap_session *d, uint8_t idx, bool ir, uint64_t bits)
{
	struct probe_port *p = d->port;
	uint64_t captured = 0;

	/* Run-Test/Idle -> Select-DR -> [Select-IR] -> Capture -> Shift. */
	jtag_cycle(p, true, false);
	if (ir) {
		jtag_cycle(p, true, false);
	}
	jtag_cycle(p, false, false);
	jtag_cycle(p, false, false);
	for (int tap = 0; tap < d->chain_len; tap++) {
		unsigned int count = ir ? d->ir_len[tap] : (tap == idx ? 35 : 1);

		for (unsigned int b = 0; b < count; b++) {
			bool last = tap + 1 == d->chain_len && b + 1 == count;
			bool input = tap == idx ? (bits & BIT64(b)) != 0 : ir;

			if (jtag_cycle(p, last, input) && tap == idx) {
				captured |= BIT64(b);
			}
		}
	}
	jtag_cycle(p, true, false);
	jtag_cycle(p, false, false);
	if (!ir) {
		for (int i = 0; i < d->idle; ++i) {
			jtag_cycle(p, false, false);
		}
	}
	return captured;
}

static uint8_t access_dp(struct dap_session *d, uint8_t idx, uint64_t bits, uint32_t *result)
{
	for (unsigned int attempt = 0; attempt <= d->retries; attempt++) {
		if (port_check(d->port)) {
			return SWD_ERROR;
		}
		if (k_uptime_get_32() - d->started > 500U) {
			break;
		}
		uint64_t response = scan(d, idx, false, bits);

		if (port_check(d->port)) {
			return SWD_ERROR;
		}
		switch (response & 7U) {
		case 1: /* WAIT ignores the current request, reissue it. */
			break;
		case 2: /* ADIv5 OK/FAULT: CTRL/STAT exposes sticky errors. */
			*result = response >> 3;
			return SWD_OK;
		default:
			return SWD_NO_ACK;
		}
	}
	return SWD_WAIT;
}

uint8_t jtag_dp_transfer(struct dap_session *d, uint8_t idx, uint8_t req, uint32_t *word)
{
	uint32_t discard;
	uint64_t op = (req >> 1) & 7;

	if (!(req & SWD_READ)) {
		op |= (uint64_t)*word << 3;
	}
	scan(d, idx, true, req & SWD_AP ? APACC : DPACC);
	uint8_t ack = access_dp(d, idx, op, &discard);

	if (ack != SWD_OK) {
		return ack;
	}
	if (req & SWD_AP) {
		scan(d, idx, true, DPACC);
	}
	return access_dp(d, idx, SWD_RDBUFF >> 1, word);
}

bool jtag_dp_abort(struct dap_session *d, uint8_t idx, uint32_t word)
{
	scan(d, idx, true, ABORT);
	scan(d, idx, false, (uint64_t)word << 3);
	return !port_check(d->port);
}
