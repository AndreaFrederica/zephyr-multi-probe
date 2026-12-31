/*
 * WCH RVSWD (two-wire) packet layer, as measured on a CH32V307
 * (docs/wch.md §1). The clock idles high; the host changes DIO while CLK is
 * low and the target samples on the rising edge; bits go MSB first.
 *
 *   START  DIO falls while CLK is high
 *   host   addr[7] rw (1 = write), parity twice, 4 zeros
 *   write: host data[32], parity twice; target status[4]
 *   read:  target data[32], parity, 1, status[4]
 *   STOP   DIO rises while CLK is high
 *
 * Parity is even (over the header or the data). Status 0111 means done.
 *
 * SPDX-License-Identifier: MIT
 */
#include "swd_io.h"
#include "rvswd.h"

#define STATUS_OK   0x7u
#define RETRIES     8

static inline void half(struct probe_port *port)
{
    port_half(port);
}

static inline uint32_t parity32(uint32_t v)
{
    v ^= v >> 16;
    v ^= v >> 8;
    v ^= v >> 4;
    v ^= v >> 2;
    v ^= v >> 1;
    return v & 1u;
}

static void out_bits(struct probe_port *port, uint32_t v, unsigned n)
{
    while (n--) {
        swd_io_clk_lo(port);
        swd_io_dio_set(port, v >> n);
        half(port);
        swd_io_clk_hi(port);
        half(port);
    }
}

static uint32_t in_bits(struct probe_port *port, unsigned n)
{
    uint32_t v = 0;
    while (n--) {
        swd_io_clk_lo(port);
        half(port);
        swd_io_clk_hi(port);
        half(port);
        v = (v << 1) | swd_io_dio_get(port);
    }
    return v;
}

static void start(struct probe_port *port)
{
    swd_io_dio_set(port, 1);
    swd_io_dio_output(port);
    swd_io_clk_hi(port);
    half(port);
    swd_io_dio_set(port, 0);
    half(port);
}

static void stop(struct probe_port *port)
{
    swd_io_clk_lo(port);
    swd_io_dio_output(port);
    swd_io_dio_set(port, 0);
    half(port);
    swd_io_clk_hi(port);
    half(port);
    swd_io_dio_set(port, 1);
    half(port);
}

static void header(struct probe_port *port, uint8_t addr, uint32_t rw)
{
    uint32_t h = ((uint32_t)(addr & 0x7Fu) << 1) | rw;
    start(port);
    out_bits(port, h, 8);
    out_bits(port, parity32(h) * 3u, 2);
    out_bits(port, 0, 4);
}

void rvswd_bus_init(struct probe_port *port)
{
#ifdef CONFIG_PROBE_WCH_SWIO
    if (port->mode == PORT_SWIO) {
        swio_bus_init(port);
        return;
    }
#endif
    swd_io_clk_hi(port);
    swd_io_dio_set(port, 1);
    swd_io_dio_output(port);
}

void rvswd_bus_wake(struct probe_port *port)
{
#ifdef CONFIG_PROBE_WCH_SWIO
    if (port->mode == PORT_SWIO) {
        swio_bus_wake(port);
        return;
    }
#endif
    swd_io_dio_set(port, 1);
    swd_io_dio_output(port);
    for (unsigned i = 0; i < 100; i++) {
        swd_io_clk_lo(port);
        half(port);
        swd_io_clk_hi(port);
        half(port);
    }
    stop(port);
}

uint8_t rvswd_bus_read(struct probe_port *port, uint8_t addr, uint32_t *val)
{
#ifdef CONFIG_PROBE_WCH_SWIO
    if (port->mode == PORT_SWIO) {
        return swio_bus_read(port, addr, val);
    }
#endif
    for (int i = 0; i < RETRIES && !port_check(port); i++) {
        header(port, addr, 0);
        swd_io_dio_input(port);
        uint32_t v = in_bits(port, 32);
        uint32_t tail = in_bits(port, 6);     /* parity, 1, status[4] */
        stop(port);
        if ((tail & 0xFu) == STATUS_OK && ((tail >> 5) & 1u) == parity32(v)) {
            *val = v;
            return port->error ? DMI_FAILED : DMI_OK;
        }
    }
    *val = 0;
    return DMI_FAILED;
}

uint8_t rvswd_bus_write(struct probe_port *port, uint8_t addr, uint32_t val)
{
#ifdef CONFIG_PROBE_WCH_SWIO
    if (port->mode == PORT_SWIO) {
        return swio_bus_write(port, addr, val);
    }
#endif
    for (int i = 0; i < RETRIES && !port_check(port); i++) {
        header(port, addr, 1);
        out_bits(port, val, 32);
        out_bits(port, parity32(val) * 3u, 2);
        swd_io_dio_input(port);
        uint32_t st = in_bits(port, 4);
        stop(port);
        if (st == STATUS_OK)
            return port->error ? DMI_FAILED : DMI_OK;
    }
    return DMI_FAILED;
}


#ifdef CONFIG_PROBE_WCH_ENGINE
/* The legacy WCH command engine owns one USB connection. DAP sessions pass
 * their own port to the wire layer, including concurrent network sessions. */
void rvswd_set_delay(uint32_t d)
{
    port_period(wch_port, d == 0 ? 2000 : d <= 3 ? 4000 : 10000);
}

void rvswd_init(void) { rvswd_bus_init(wch_port); }
void rvswd_wake(void) { rvswd_bus_wake(wch_port); }
uint8_t rvswd_read(uint8_t addr, uint32_t *val) { return rvswd_bus_read(wch_port, addr, val); }
uint8_t rvswd_write(uint8_t addr, uint32_t val) { return rvswd_bus_write(wch_port, addr, val); }
#endif
