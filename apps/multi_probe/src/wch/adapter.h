/* SPDX-License-Identifier: Apache-2.0 */
#ifndef MULTI_PROBE_WCH_ADAPTER_H
#define MULTI_PROBE_WCH_ADAPTER_H

#include "probe.h"

/* WCH has a single command and data pipe. Only the USB worker uses this
 * adapter. Network clients always have independent per-port state.
 */
extern struct probe_port *wch_port;
size_t wch_command(struct probe_port *p, const uint8_t *q, size_t len, uint8_t *reply);
void wch_close(struct probe_port *p);

#endif
