/* SPDX-License-Identifier: Apache-2.0 */
#ifndef MULTI_PROBE_STREAM_H
#define MULTI_PROBE_STREAM_H

#include "dap.h"

enum service {
	XVC,
	REMOTE_BITBANG,
	DAP_TCP,
	TCP_UART
};

struct debug_stream {
	struct dap_session dap;
	uint32_t shift_bit;
	uint8_t in[10 + 2 * CONFIG_PROBE_TCP_BUFFER];
	uint8_t out[8 + CONFIG_PROBE_TCP_BUFFER];
};

/* 0 needs more bytes, positive result consumes exactly one frame. */
int probe_parse(struct debug_stream *s, enum service service, size_t used, size_t *reply);

#endif
