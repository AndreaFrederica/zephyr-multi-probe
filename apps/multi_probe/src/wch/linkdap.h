/* SPDX-License-Identifier: Apache-2.0 */
#ifndef MULTI_PROBE_LINKDAP_H
#define MULTI_PROBE_LINKDAP_H

#include "dap.h"

/* Only the USB worker calls these. The CMSIS-DAP session is never reused
 * as an in-progress auxiliary SWD connection. */
size_t linkdap_command(struct dap_session *dap, const uint8_t *q, size_t len, uint8_t *r);
void linkdap_reset(void);
bool linkdap_active(void);
size_t linkdap_next(uint8_t *r);
bool linkdap_expired(void);

#endif
