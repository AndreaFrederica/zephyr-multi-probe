/* SPDX-License-Identifier: Apache-2.0 */
#ifndef MULTI_PROBE_WCH_IO_H
#define MULTI_PROBE_WCH_IO_H

#include "adapter.h"

static inline void swd_io_clk_lo(struct probe_port *port)
{
	port_clk(port, false);
}

static inline void swd_io_clk_hi(struct probe_port *port)
{
	port_clk(port, true);
}

static inline void swd_io_dio_set(struct probe_port *port, uint32_t v)
{
	if (port->driving) {
		port_dio(port, v & 1U);
	}
}

static inline uint32_t swd_io_dio_get(struct probe_port *port)
{
	return port_get(port, &port->pins->dio);
}

static inline void swd_io_dio_output(struct probe_port *port)
{
	port_direction(port, true);
}

static inline void swd_io_dio_input(struct probe_port *port)
{
	port_direction(port, false);
}

#endif
