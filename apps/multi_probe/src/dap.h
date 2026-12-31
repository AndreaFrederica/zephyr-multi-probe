/* SPDX-License-Identifier: Apache-2.0 */
#ifndef MULTI_PROBE_DAP_H
#define MULTI_PROBE_DAP_H

#include "probe.h"
#ifdef CONFIG_PROBE_RVSWD_DTM
#include "management.h"
#define RV_DTM_IDCODE 0x4d500001U /* Local TAP. Reserved JEP106 field, not a vendor ID. */

struct rv_dtm {
	uint64_t shift, reply;
	uint32_t chip_id;
	uint8_t tap, ir, bits, error;
	bool enabled;
};
#endif

#define SWD_AP       BIT(0)
#define SWD_READ     BIT(1)
#define SWD_RDBUFF   0x0e
#define SWD_OK       1
#define SWD_WAIT     2
#define SWD_FAULT    4
#define SWD_NO_ACK   7
#define SWD_ERROR    8
#define SWD_MISMATCH BIT(4)

struct dap_session {
	struct probe_port *port;
	enum probe_owner owner;
	enum probe_mode mode;
	uint16_t packet_size;
	uint16_t retries;
	uint16_t match_retries;
	uint32_t match_mask;
	uint32_t period_ns;
	uint32_t started;
	uint8_t idle, turnaround;
	bool data_phase;
	uint8_t chain_len;
	uint8_t ir_len[8];
#ifdef CONFIG_PROBE_RVSWD_DTM
	struct rv_dtm dtm;
	enum probe_route route;
	bool physical_only;
#endif
};

#ifdef CONFIG_PROBE_RVSWD_DTM
bool rv_dtm_open(struct dap_session *d);
bool rv_dtm_cycle(struct dap_session *d, bool tms, bool tdi);
#endif

void dap_init(struct dap_session *d, struct probe_port *p, enum probe_owner owner, uint16_t size);
void dap_disconnect(struct dap_session *d);
/* Request and response use separate buffers, each at least packet_size bytes. */
size_t dap_execute(struct dap_session *d, const uint8_t *q, size_t len, uint8_t *r);
void swd_sequence(struct probe_port *p, unsigned int count, const uint8_t *out, uint8_t *in);
uint8_t swd_transfer(struct dap_session *d, uint8_t req, uint32_t *word);
uint8_t jtag_dp_transfer(struct dap_session *d, uint8_t idx, uint8_t req, uint32_t *word);
bool jtag_dp_abort(struct dap_session *d, uint8_t idx, uint32_t word);

#endif
