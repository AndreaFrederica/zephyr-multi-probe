/* SPDX-License-Identifier: Apache-2.0 */
#ifndef MULTI_PROBE_MANAGEMENT_H
#define MULTI_PROBE_MANAGEMENT_H

#include "probe.h"

/* Wire values shared with the console, the Feature report and probe_ctl.py.
 * OPENOCD dispatches by command. The others deliberately restrict the port.
 */
enum probe_route {
	ROUTE_OPENOCD,
	ROUTE_SWD,
	ROUTE_JTAG,
	ROUTE_RVSWD,
	ROUTE_WCH,
	ROUTE_COUNT,
};

enum probe_identity {
	IDENTITY_MULTI,
	IDENTITY_RV,
	IDENTITY_DAP,
	IDENTITY_MAINTENANCE,
	IDENTITY_VIVADO,
	IDENTITY_COUNT,
};

enum probe_identity management_identity(void);
enum probe_identity management_requested(void);
bool management_switch(enum probe_identity identity);
void management_switched(enum probe_identity identity);
void management_link_supported(bool supported);
void management_vivado_supported(bool supported);

int management_init(void);
void management_reset(void);
enum probe_route management_begin(void);
void management_end(enum probe_route active);
#ifdef CONFIG_PROBE_LINKE_RESTORE
bool linke_restore_button(bool maintenance);
FUNC_NORETURN void linke_restore_launch(void);
#endif

#endif
