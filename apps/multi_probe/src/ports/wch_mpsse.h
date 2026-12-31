/* SPDX-License-Identifier: Apache-2.0 */
#ifndef MULTI_PROBE_WCH_MPSSE_H
#define MULTI_PROBE_WCH_MPSSE_H

#include "probe.h"

/* The standard presets have one target on internal GPIO. A custom overlay
 * with two wires, multiple ports or a GPIO expander uses the Zephyr path. */
#if PROBE_PORTS == 1
#define WCH_ONLY_PORT(n) n
#define JTAG_NODE DT_FOREACH_CHILD_STATUS_OKAY(PROBE_NODE, WCH_ONLY_PORT)
#if DT_NODE_HAS_PROP(JTAG_NODE, tdi_gpios) && DT_NODE_HAS_PROP(JTAG_NODE, tdo_gpios)
#define WCH_PIN(signal) DT_NODE_HAS_COMPAT(DT_GPIO_CTLR(JTAG_NODE, signal##_gpios), wch_gpio)
#if WCH_PIN(clk) && WCH_PIN(dio) && WCH_PIN(tdi) && WCH_PIN(tdo)
#define WCH_MPSSE_DIRECT
bool wch_mpsse_cycle(uint8_t low, bool falling, uint32_t ns);
#endif
#endif
#endif
#endif
