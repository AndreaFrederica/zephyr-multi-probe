/* SPDX-License-Identifier: Apache-2.0 */
/*
 * Adapted from apps/ch32v303_cdc_oled/src/cdc_dma_bridge.c (v4).
 * CH32V303 USART2: DMA1 hardware channel 6 RX, channel 7 TX (WCH EVT mapping).
 * The CDC callback runs only on its dedicated workqueue. DMA interrupts only
 * release TX buffer ownership, count RX wraps and wake that queue. No payload
 * logging, display updates, allocation or per-byte UART interrupts here.
 *
 * USBFS still owns its endpoint DMA buffers. The CDC UART API copies between
 * those buffers and its FIFO; this is block DMA, not end-to-end zero-copy.
 */
#include "probe.h"

#include <string.h>
#include <hal_ch32fun.h>
#include <zephyr/drivers/dma.h>
#include <zephyr/irq.h>
#include <zephyr/kernel.h>
#include <zephyr/drivers/uart.h>
#include <zephyr/sys/barrier.h>
#include <zephyr/sys/ring_buffer.h>

#define BRIDGE    DT_COMPAT_GET_ANY_STATUS_OKAY(zephyr_probe_uart)
#define UART_NODE DT_PHANDLE(BRIDGE, uart)
BUILD_ASSERT(PROBE_UARTS == 1 && DT_SAME_NODE(UART_NODE, DT_NODELABEL(usart2)),
	     "Disable PROBE_WCH_DMA for other target UARTs");
BUILD_ASSERT(DT_SAME_NODE(DT_PHANDLE(BRIDGE, cdc), DT_NODELABEL(probe_cdc)));
#define RX_CH     DT_DMAS_CELL_BY_NAME(UART_NODE, rx, channel)
#define TX_CH     DT_DMAS_CELL_BY_NAME(UART_NODE, tx, channel)
#define RX_SIZE   2048U
#define TX_SIZE   1024U
#define COPY_SIZE 64U

BUILD_ASSERT(RX_CH == 5 && TX_CH == 6, "USART2 requires DMA1 channels 6/7");
BUILD_ASSERT(DT_SAME_NODE(DT_DMAS_CTLR_BY_NAME(UART_NODE, rx), DT_NODELABEL(dma1)));
BUILD_ASSERT(DT_SAME_NODE(DT_DMAS_CTLR_BY_NAME(UART_NODE, tx), DT_NODELABEL(dma1)));
BUILD_ASSERT(CONFIG_USBD_CDC_ACM_WORKQUEUE, "CDC requires a dedicated workqueue");

static const struct device *const dma_dev = DEVICE_DT_GET(DT_NODELABEL(dma1));
static const struct device *const uart_dev = DEVICE_DT_GET(UART_NODE);
static USART_TypeDef *const uart_regs = (USART_TypeDef *)DT_REG_ADDR(UART_NODE);
static const struct device *cdc_dev;
static uint8_t rx_buffer[RX_SIZE] __aligned(4);
RING_BUF_DECLARE(tx_ring, TX_SIZE);

static struct cdc_dma_state {
	bool running;
	bool rx_paused;
	bool ftdi;
	uint32_t tx_inflight;
	uint32_t rx_wraps;
	uint32_t rx_produced;
	uint32_t rx_consumed;
	uint32_t generation;
	uint32_t usb_received;
	uint32_t uart_sent;
	uint32_t usb_queued;
	uint32_t rx_interrupts;
	uint32_t tx_interrupts;
	uint32_t dma_errors;
	uint32_t rx_overflows;
	uint32_t uart_errors;
	int last_error;
} state;

/* Call with interrupts locked. Account for a wrap whose IRQ is still pending.
 * A second flag read closes the race between the first read and CNTR reload.
 * Software must service TC at least once per ring revolution (10.24 ms at 2M).
 */
static uint32_t rx_produced_locked(void)
{
	uint32_t before, after, remaining;

	do {
		before = DMA1->INTFR & DMA_TCIF6;
		remaining = DMA1_Channel6->CNTR;
		after = DMA1->INTFR & DMA_TCIF6;
	} while (before != after);

	/* CNTR may momentarily be zero at reload. Count that boundary once,
	 * and never move backwards if TC has not become visible yet.
	 */
	uint32_t position = remaining ? RX_SIZE - remaining : 0U;
	uint32_t produced = (state.rx_wraps + (after ? 1U : 0U)) * RX_SIZE + position;

	if ((int32_t)(produced - state.rx_produced) >= 0) {
		state.rx_produced = produced;
	}
	return state.rx_produced;
}

/* Latch an error and stop instead of silently continuing after corrupted data.
 * The failure is latched until an MCU reset.
 */
static void fail_locked(int error)
{
	state.running = false;
	state.last_error = error;
	uart_regs->CTLR3 &= ~(USART_CTLR3_DMAT | USART_CTLR3_DMAR);
	dma_stop(dma_dev, RX_CH);
	dma_stop(dma_dev, TX_CH);
	uart_irq_rx_disable(cdc_dev);
	uart_irq_tx_disable(cdc_dev);
}

static void tx_start_locked(void)
{
	uint8_t *data;
	uint32_t length;
	int err;

	if (!state.running || state.tx_inflight) {
		return;
	}
	length = ring_buf_get_claim(&tx_ring, &data, TX_SIZE);
	if (!length) {
		return;
	}
	state.tx_inflight = length;
	barrier_dmem_fence_full();
	err = dma_reload(dma_dev, TX_CH, (uint32_t)(uintptr_t)data,
			 (uint32_t)(uintptr_t)&uart_regs->DATAR, length);
	if (!err) {
		err = dma_start(dma_dev, TX_CH);
	}
	if (err) {
		state.dma_errors++;
		fail_locked(err);
	}
}

static void dma_callback(const struct device *dev, void *arg, uint32_t channel, int status)
{
	ARG_UNUSED(dev);
	ARG_UNUSED(arg);
	unsigned int key = irq_lock();

	if (!state.running) {
		goto out;
	}
	if (status < 0) {
		state.dma_errors++;
		fail_locked(status);
		goto out;
	}
	if (channel == RX_CH) {
		state.rx_interrupts++;
		if (status == DMA_STATUS_COMPLETE) {
			state.rx_wraps++;
		}
		if (!state.ftdi) {
			uart_irq_tx_enable(cdc_dev);
		}
	} else if (channel == TX_CH && status == DMA_STATUS_COMPLETE) {
		state.tx_interrupts++;
		state.uart_sent += state.tx_inflight;
		ring_buf_get_finish(&tx_ring, state.tx_inflight);
		state.tx_inflight = 0;
		tx_start_locked();
		if (state.running && state.rx_paused && !state.ftdi) {
			state.rx_paused = false;
			uart_irq_rx_enable(cdc_dev);
		}
	}
out:
	irq_unlock(key);
}

/* Flush sub-half-buffer UART packets without reading DATAR to clear IDLE:
 * that CPU read could steal a byte from RX DMA. A 1 ms timer only wakes CDC
 * when unread bytes exist; HT/TC interrupts cover continuous traffic.
 */
static void poll_rx(struct k_timer *timer)
{
	ARG_UNUSED(timer);
	unsigned int key = irq_lock();

	if (state.running) {
		uint32_t errors = uart_regs->STATR & (USART_STATR_ORE | USART_STATR_FE |
						      USART_STATR_NE | USART_STATR_PE);

		if (errors) {
			state.uart_errors |= errors;
			fail_locked(-EIO);
		} else if (rx_produced_locked() != state.rx_consumed && !state.ftdi) {
			uart_irq_tx_enable(cdc_dev);
		}
	}
	irq_unlock(key);
}

K_TIMER_DEFINE(rx_timer, poll_rx, NULL);

static void receive_usb(void)
{
	uint8_t *data;
	uint32_t space = ring_buf_put_claim(&tx_ring, &data, COPY_SIZE);

	if (!space) {
		unsigned int key = irq_lock();

		state.rx_paused = true;
		uart_irq_rx_disable(cdc_dev);
		/* TX may have completed between claiming space and taking the lock. */
		if (ring_buf_space_get(&tx_ring)) {
			state.rx_paused = false;
			uart_irq_rx_enable(cdc_dev);
		}
		irq_unlock(key);
		return;
	}
	int count = uart_fifo_read(cdc_dev, data, space);

	ring_buf_put_finish(&tx_ring, MAX(count, 0));
	unsigned int key = irq_lock();

	if (count < 0) {
		fail_locked(count);
	} else {
		state.usb_received += count;
		tx_start_locked();
	}
	irq_unlock(key);
}

static void transmit_usb(void)
{
	unsigned int key = irq_lock();
	uint32_t generation = state.generation;
	uint32_t available = rx_produced_locked() - state.rx_consumed;
	uint32_t offset = state.rx_consumed % RX_SIZE;

	/* Keep one USB packet of overwrite margin while copying with IRQs on. */
	if (available > RX_SIZE - COPY_SIZE) {
		state.rx_overflows++;
		fail_locked(-ENOBUFS);
		irq_unlock(key);
		return;
	}
	if (!available) {
		uart_irq_tx_disable(cdc_dev);
		irq_unlock(key);
		return;
	}
	uint32_t length = MIN(MIN(available, RX_SIZE - offset), COPY_SIZE);

	irq_unlock(key);
	barrier_dmem_fence_full();
	int count = uart_fifo_fill(cdc_dev, &rx_buffer[offset], length);

	key = irq_lock();
	/* A USB reset may already have discarded the queued span. */
	if (state.generation != generation || !state.running) {
		irq_unlock(key);
		return;
	}
	if (count < 0) {
		fail_locked(count);
	} else {
		state.rx_consumed += count;
		state.usb_queued += count;
	}
	irq_unlock(key);
}

static void cdc_callback(const struct device *dev, void *arg)
{
	ARG_UNUSED(arg);

	while (state.running && !state.ftdi && uart_irq_update(dev) > 0 &&
	       uart_irq_is_pending(dev) > 0) {
		/* Drain UART RX first; it cannot backpressure an external sender. */
		if (uart_irq_tx_ready(dev) > 0) {
#ifdef CONFIG_PROBE_LINK_IDENTITIES
			if (probe_sdi_drain(dev)) {
				continue;
			}
#endif
			transmit_usb();
		}
		if (state.running && uart_irq_rx_ready(dev) > 0) {
			receive_usb();
		}
	}
}

static int rx_configure(void)
{
	struct dma_block_config block = {
		.source_address = (uint32_t)(uintptr_t)&uart_regs->DATAR,
		.dest_address = (uint32_t)(uintptr_t)rx_buffer,
		.source_addr_adj = DMA_ADDR_ADJ_NO_CHANGE,
		.dest_addr_adj = DMA_ADDR_ADJ_INCREMENT,
		.block_size = RX_SIZE,
	};
	struct dma_config cfg = {
		.channel_direction = PERIPHERAL_TO_MEMORY,
		.source_data_size = 1,
		.dest_data_size = 1,
		.channel_priority = 3,
		.cyclic = 1,
		.complete_callback_en = 1,
		.block_count = 1,
		.head_block = &block,
		.dma_callback = dma_callback,
	};

	state.rx_wraps = 0;
	state.generation++;
	state.rx_produced = 0;
	state.rx_consumed = 0;
	return dma_config(dma_dev, RX_CH, &cfg);
}

static int cdc_dma_bridge_configure(const struct uart_config *cfg)
{
	unsigned int key = irq_lock();
	struct uart_config current;
	int err;

	if (!state.running) {
		err = -EIO;
		goto out;
	}
	err = uart_config_get(uart_dev, &current);
	if (err) {
		goto out;
	}
	if (current.baudrate == cfg->baudrate && current.parity == cfg->parity &&
	    current.stop_bits == cfg->stop_bits && current.data_bits == cfg->data_bits &&
	    current.flow_ctrl == cfg->flow_ctrl) {
		goto out;
	}
	if (state.tx_inflight || !ring_buf_is_empty(&tx_ring) ||
	    !(uart_regs->STATR & USART_STATR_TC) || rx_produced_locked() != state.rx_consumed) {
		err = -EBUSY;
		goto out;
	}
	/* Line changes require an idle peer. DMA must not access DATAR while
	 * changing framing. Preserve data-path ownership and restart RX even
	 * when the UART driver rejects an unsupported host setting.
	 */
	uart_regs->CTLR3 &= ~(USART_CTLR3_DMAT | USART_CTLR3_DMAR);
	dma_stop(dma_dev, RX_CH);
	err = uart_configure(uart_dev, cfg);
	/* Re-enabling a channel reloads its internal memory pointer from MADDR.
	 * Restart the drained ring from its base with a full CNTR and matching
	 * software counters. Resuming a partial CNTR would read stale ring bytes.
	 */
	int restart = rx_configure();

	if (!restart) {
		restart = dma_start(dma_dev, RX_CH);
	}

	if (restart) {
		state.dma_errors++;
		fail_locked(restart);
		err = restart;
	} else {
		uart_regs->CTLR3 |= USART_CTLR3_DMAT | USART_CTLR3_DMAR;
	}
out:
	irq_unlock(key);
	return err;
}

int probe_serial_init(void)
{
	const struct device *cdc = DEVICE_DT_GET(DT_PHANDLE(BRIDGE, cdc));
	int err;
	struct dma_block_config block = {
		.source_address = (uint32_t)(uintptr_t)rx_buffer, /* replaced before start */
		.dest_address = (uint32_t)(uintptr_t)&uart_regs->DATAR,
		.source_addr_adj = DMA_ADDR_ADJ_INCREMENT,
		.dest_addr_adj = DMA_ADDR_ADJ_NO_CHANGE,
		.block_size = 1,
	};
	struct dma_config cfg = {
		.channel_direction = MEMORY_TO_PERIPHERAL,
		.source_data_size = 1,
		.dest_data_size = 1,
		.channel_priority = 2,
		.block_count = 1,
		.head_block = &block,
		.dma_callback = dma_callback,
	};

	if (!device_is_ready(dma_dev) || !device_is_ready(uart_dev) || !device_is_ready(cdc)) {
		return -ENODEV;
	}
	cdc_dev = cdc;
	uart_irq_rx_disable(uart_dev);
	uart_irq_tx_disable(uart_dev);
	/* USART2 has no CPU RX handler while DMA owns DATAR. */
	irq_disable(DT_IRQN(UART_NODE));
	err = rx_configure();
	if (!err) {
		err = dma_config(dma_dev, TX_CH, &cfg);
	}
	if (err) {
		return err;
	}
	/* Discard any stale byte/error from the pre-bridge initialization period. */
	(void)uart_regs->STATR;
	(void)uart_regs->DATAR;
	uart_regs->CTLR3 |= USART_CTLR3_DMAT | USART_CTLR3_DMAR;
	state.running = true;
	err = dma_start(dma_dev, RX_CH);
	if (err) {
		state.running = false;
		uart_regs->CTLR3 &= ~(USART_CTLR3_DMAT | USART_CTLR3_DMAR);
		return err;
	}
	err = uart_irq_callback_user_data_set(cdc, cdc_callback, NULL);
	if (err) {
		unsigned int key = irq_lock();

		fail_locked(err);
		irq_unlock(key);
		return err;
	}
	uart_irq_rx_enable(cdc);
	k_timer_start(&rx_timer, K_MSEC(1), K_MSEC(1));
	return 0;
}

void probe_serial_lines(const struct device *dev, bool coding)
{
	if (dev == cdc_dev && coding && !state.ftdi) {
		struct uart_config cfg;
		int err = uart_config_get(dev, &cfg);

		if (!err) {
			err = cdc_dma_bridge_configure(&cfg);
		}
		if (err) {
			printk("USART2 DMA: line coding rejected (%d)\n", err);
		}
	}
}

void probe_serial_reset(void)
{
	unsigned int key = irq_lock();

	if (state.running) {
		state.generation++;
		state.rx_consumed = rx_produced_locked();
		if (!state.rx_paused && !state.ftdi) {
			uart_irq_rx_enable(cdc_dev);
		}
	}
	irq_unlock(key);
}

#ifdef CONFIG_PROBE_FTDI
/* FTDI B takes ownership only while the target CDC is unregistered. USART2
 * keeps the same RX circular DMA, TX queue and pin assignments in both modes.
 */
int serial_open(size_t idx)
{
	unsigned int key = irq_lock();

	if (idx || !state.running || state.ftdi || state.tx_inflight || !ring_buf_is_empty(&tx_ring)) {
		irq_unlock(key);
		return -EBUSY;
	}
	state.ftdi = true;
	state.generation++;
	state.rx_consumed = rx_produced_locked();
	state.rx_paused = false;
	uart_irq_rx_disable(cdc_dev);
	uart_irq_tx_disable(cdc_dev);
	irq_unlock(key);
	return 0;
}

void serial_close(size_t idx)
{
	unsigned int key = irq_lock();

	state.ftdi = false;
	irq_unlock(key);
	probe_serial_reset();
	probe_serial_lines(cdc_dev, true);
}

int serial_configure(const struct uart_config *cfg)
{
	return cdc_dma_bridge_configure(cfg);
}

void serial_purge(bool rx, bool tx)
{
	unsigned int key = irq_lock();

	if (rx) {
		state.rx_consumed = rx_produced_locked();
	}
	if (tx) {
		if (state.tx_inflight) {
			dma_stop(dma_dev, TX_CH);
			DMA1->INTFCR = DMA_CGIF7;
			state.tx_inflight = 0;
		}
		ring_buf_reset(&tx_ring);
	}
	irq_unlock(key);
}

size_t serial_available(void)
{
	unsigned int key = irq_lock();
	uint32_t n = state.running && state.ftdi ? rx_produced_locked() - state.rx_consumed : 0;

	irq_unlock(key);
	return n;
}

size_t serial_read(size_t idx, uint8_t *buf, size_t len)
{
	unsigned int key = irq_lock();
	uint32_t available = state.running && state.ftdi ? rx_produced_locked() - state.rx_consumed : 0;
	uint32_t start = state.rx_consumed % RX_SIZE;

	if (available > RX_SIZE - COPY_SIZE) {
		state.rx_overflows++;
		fail_locked(-ENOBUFS);
		irq_unlock(key);
		return 0;
	}
	/* FS IN has 62 bytes of payload at most. Copy across the wrap in
	 * one transaction so a 1-byte tail cannot limit sustained throughput. */
	size_t n = MIN(MIN(len, available), COPY_SIZE);
	size_t first = MIN(n, RX_SIZE - start);

	barrier_dmem_fence_full();
	memcpy(buf, rx_buffer + start, first);
	memcpy(buf + first, rx_buffer, n - first);
	state.rx_consumed += n;
	irq_unlock(key);
	return n;
}

size_t serial_write(size_t idx, const uint8_t *buf, size_t len)
{
	unsigned int key = irq_lock();
	size_t n = 0;

	if (state.running && state.ftdi) {
		n = ring_buf_put(&tx_ring, buf, len);
		state.usb_received += n;
		tx_start_locked();
	}
	irq_unlock(key);
	return n;
}
#endif
