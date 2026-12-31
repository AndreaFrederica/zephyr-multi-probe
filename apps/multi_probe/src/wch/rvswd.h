/*
 * WCH DMI transport. Standard builds use two-wire RVSWD. The explicit
 * CH32V003 profile uses only the DIO pin, with pulse-width signalling.
 * SPDX-License-Identifier: MIT
 */
#ifndef RVSWD_H
#define RVSWD_H

#include <stdbool.h>
#include <stdint.h>

/* DMI op / status codes as in the RISC-V debug spec */
#define DMI_OP_NOP      0
#define DMI_OP_READ     1
#define DMI_OP_WRITE    2
#define DMI_OK          0
#define DMI_FAILED      2

struct probe_port;
#ifdef CONFIG_PROBE_WCH_SWIO
#ifdef CONFIG_PROBE_MANAGEMENT
/* Sample the choice before acquiring the port. The USB worker holds the
 * management processing lease for the duration of this operation. */
bool wch_single_wire(void);
#else
/* The standalone host-side encoder/Flash tests have no management worker. */
static inline bool wch_single_wire(void) { return true; }
#endif
#define WCH_RV_MODE (wch_single_wire() ? PORT_SWIO : PORT_SWD)
void swio_bus_init(struct probe_port *port);
void swio_bus_wake(struct probe_port *port);
uint8_t swio_bus_read(struct probe_port *port, uint8_t addr, uint32_t *val);
uint8_t swio_bus_write(struct probe_port *port, uint8_t addr, uint32_t val);
#else
#define WCH_RV_MODE PORT_SWD
#endif

void     rvswd_bus_init(struct probe_port *port);
void     rvswd_bus_wake(struct probe_port *port);
uint8_t  rvswd_bus_read(struct probe_port *port, uint8_t addr, uint32_t *val);
uint8_t  rvswd_bus_write(struct probe_port *port, uint8_t addr, uint32_t val);

void     rvswd_init(void);
void     rvswd_set_delay(uint32_t d);   /* extra delay steps per half clock */
void     rvswd_wake(void);
uint8_t  rvswd_read(uint8_t addr, uint32_t *val);
uint8_t  rvswd_write(uint8_t addr, uint32_t val);

#endif
