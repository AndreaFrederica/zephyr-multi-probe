#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Execute the V303 RX accounting, USB fill and reset functions with mock registers."""
import argparse
import os
from pathlib import Path
import re
import subprocess
import tempfile

APP = Path(__file__).resolve().parents[1]
DRIVER = APP / "src/ports/wch_usart2_dma.c"

MOCK = r'''
#include <assert.h>
#include <errno.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#define DMA_TCIF6 (2U << 20)
#define DMA_CGIF7 (1U << 24)
#define TX_CH 6
#define MIN(a,b) ((a)<(b)?(a):(b))
static struct { uint32_t INTFR, INTFCR; } controller, *DMA1 = &controller;
static struct { uint32_t CNTR; } channel, *DMA1_Channel6 = &channel;
static int cdc_dev, locked, rx_enables, tx_disables, fill_calls, reset_inside, limit;
static uint8_t rx_buffer[RX_SIZE];
static unsigned irq_lock(void) { assert(!locked); locked=1; return 0; }
static void irq_unlock(unsigned key) { assert(!key && locked); locked=0; }
static void barrier_dmem_fence_full(void) { assert(locked == state.ftdi); }
static void uart_irq_tx_disable(int dev) { assert(dev==cdc_dev && locked); tx_disables++; }
static void uart_irq_rx_enable(int dev) { assert(dev==cdc_dev && locked); rx_enables++; }
static int tx_ring, dma_dev, stops, line_updates, rx_disables;
static void uart_irq_rx_disable(int dev) { assert(dev==cdc_dev && locked); rx_disables++; }
static void probe_serial_lines(int dev, bool coding) {
    assert(dev==cdc_dev && coding && !state.ftdi && !locked);
    line_updates++;
}
static void dma_stop(int dev, int ch) {
    assert(locked && dev==dma_dev && ch==TX_CH && state.tx_inflight);
    stops++;
}
static void ring_buf_reset(int *r) { assert(locked && r==&tx_ring); *r=0; }
static bool ring_buf_is_empty(int *r) { assert(locked && r==&tx_ring); return !*r; }
static size_t ring_buf_put(int *r, const uint8_t *buf, size_t len) {
    assert(locked && r==&tx_ring && buf && !*r);
    return *r=MIN(37U,len);
}
static void tx_start_locked(void) { assert(locked && state.ftdi); state.tx_inflight=tx_ring; }
static void fail_locked(int err) { assert(locked); state.running=false; state.last_error=err; }
void probe_serial_reset(void);
static int uart_fifo_fill(int dev, const uint8_t *p, uint32_t count)
{
    assert(!locked && dev==cdc_dev && count <= COPY_SIZE && count);
    assert(p==rx_buffer+(state.rx_consumed % RX_SIZE));
    assert(p+count <= rx_buffer+RX_SIZE);
    fill_calls++;
    if (reset_inside) {
        channel.CNTR -= 3;
        probe_serial_reset();
    }
    return limit < (int)count ? limit : (int)count;
}
'''

CASES = r'''
static void sample(uint32_t wraps, uint32_t remaining, bool pending, uint32_t expected)
{
    state.rx_wraps = wraps;
    channel.CNTR = remaining;
    controller.INTFR = pending ? DMA_TCIF6 : 0;
    assert(rx_produced_locked() == expected);
}
int main(void)
{
    for (unsigned i=0; i<10000; ++i) {
        sample(i,1,false,(i+1)*RX_SIZE-1);
        sample(i,0,false,(i+1)*RX_SIZE-1);
        sample(i,0,true,(i+1)*RX_SIZE);
        sample(i,RX_SIZE,true,(i+1)*RX_SIZE);
        sample(i,RX_SIZE-8,true,(i+1)*RX_SIZE+8);
        sample(i+1,RX_SIZE-8,false,(i+1)*RX_SIZE+8);
    }
    state.rx_produced=UINT32_MAX-15;
    sample(UINT32_MAX/RX_SIZE,16,false,UINT32_MAX-15);
    sample(UINT32_MAX/RX_SIZE,RX_SIZE,true,0);
    sample(UINT32_MAX/RX_SIZE+1,RX_SIZE-8,false,8);
    puts("PASS DMA RX pending wrap, transient zero, 32-bit rollover");
    state.running=true;
    state.rx_consumed=UINT32_MAX-4;
    limit=64;
    transmit_usb();
    assert(state.rx_consumed==0 && state.usb_queued==5);
    limit=3;
    transmit_usb();
    assert(state.rx_consumed==3 && state.usb_queued==8);
    reset_inside=1;
    transmit_usb();
    assert(state.generation==1 && state.rx_consumed==11 && state.usb_queued==8);
    transmit_usb();
    assert(tx_disables==1 && rx_enables==1 && fill_calls==3 && state.running);
    state.rx_paused=true;
    probe_serial_reset();
    assert(state.generation==2 && rx_enables==1);
    puts("PASS partial CDC writes, ring boundary, USB reset during fill, paused RX");
    reset_inside=0;
    channel.CNTR=RX_SIZE-12;
    limit=-EIO;
    transmit_usb();
    assert(!state.running && state.last_error==-EIO);
    state.running=true;
    state.rx_wraps++;
    transmit_usb();
    assert(!state.running && state.last_error==-ENOBUFS && state.rx_overflows==1);
    assert(!locked && fill_calls==4);
    puts("PASS CDC error and DMA RX overwrite detection");
    uint8_t data[64];
    assert(serial_open(0)==-EBUSY);
    memset(&state,0,sizeof(state));
    state.running=true;
    channel.CNTR=5;
    controller.INTFR=0;
    for (unsigned i=0; i<RX_SIZE; ++i) rx_buffer[i]=(uint8_t)i;
    assert(!serial_write(0,data,sizeof(data)) && !serial_available());
    tx_ring=1;
    assert(serial_open(0)==-EBUSY);
    tx_ring=0;
    state.tx_inflight=1;
    assert(serial_open(0)==-EBUSY);
    state.tx_inflight=0;
    assert(!serial_open(0) && state.ftdi && !serial_available());
    assert(rx_disables==1 && tx_disables==2 && serial_open(0)==-EBUSY);
    controller.INTFR=DMA_TCIF6;
    channel.CNTR=RX_SIZE-66;
    assert(serial_available()==71);
    memset(data,0,sizeof(data));
    assert(serial_read(0,data,62)==62 && serial_available()==9);
    for (int i=0; i<62; ++i) assert(data[i]==(uint8_t)(i-5));
    assert(!data[62] && !data[63]);
    assert(serial_write(0,data,62)==37 && state.usb_received==37 && state.tx_inflight==37);
    serial_purge(false,true);
    assert(stops==1 && controller.INTFCR==DMA_CGIF7 && !tx_ring && !state.tx_inflight);
    assert(serial_available()==9);
    serial_purge(true,false);
    assert(!serial_available());
    probe_serial_reset();
    assert(rx_enables==1);
    serial_close(0);
    assert(!state.ftdi && rx_enables==2 && line_updates==1 && !locked);
    assert(!serial_available() && !serial_write(0,data,62));
    assert(!serial_open(0));
    state.rx_wraps++;
    assert(!serial_read(0,data,62) && !state.running && state.last_error==-ENOBUFS);
    puts("PASS FTDI B DMA ownership, 62-byte wrap, partial TX, independent purges and CDC restore");
    return 0;
}
'''


def source():
    driver = DRIVER.read_text(encoding="utf-8")
    defines = re.findall(r"^#define (?:RX_SIZE|COPY_SIZE)\s+\d+U", driver, re.M)
    state = driver[driver.index("static struct cdc_dma_state"):driver.index("} state;") + 8]
    fixture = MOCK.replace("#define TX_CH", state + "\n#define TX_CH")
    parts = [*defines, fixture]
    for name in ("rx_produced_locked", "transmit_usb", "probe_serial_reset", "serial_open",
                 "serial_close", "serial_purge", "serial_available", "serial_read", "serial_write"):
        match = re.search(r"^(?:static )?\w+ " + name + r"\([^)]*\)\s*\{.*?^\}", driver, re.M | re.S)
        if not match:
            raise ValueError(f"missing DMA function {name}")
        method = match[0]
        if "size_t idx" in method:
            method = method.replace("{", "{ (void)idx;", 1)
        parts.append(method)
    return "\n".join([*parts, CASES])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cc", default=os.environ.get("CC", "gcc"))
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="probe-dma-") as directory:
        c_file = Path(directory) / "dma.c"
        c_file.write_text(source(), encoding="utf-8")
        exe = c_file.with_suffix(".exe")
        subprocess.run([args.cc, "-std=c17", "-Wall", "-Wextra", "-Werror", "-O2",
                        str(c_file), "-o", str(exe)], check=True)
        subprocess.run([str(exe)], check=True)


if __name__ == "__main__":
    main()
