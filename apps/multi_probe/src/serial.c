/* SPDX-License-Identifier: Apache-2.0 */
/* A TCP client or FTDI B owns its UART exclusively until disconnect. An
 * open CDC terminal (DTR) prevents a new TCP connection.
 */
#include <zephyr/drivers/uart.h>
#include <zephyr/sys/ring_buffer.h>
#include "probe.h"

#if defined(CONFIG_PROBE_TCP) || defined(CONFIG_PROBE_FTDI)
#define EXTERNAL_UART
#endif

struct bridge {
	const struct device *uart;
	const struct device *cdc;
	uint16_t tcp_port;
	bool external, dtr;
	struct k_spinlock lock;
#if defined(CONFIG_PROBE_CDC) && defined(EXTERNAL_UART)
	/* Frame changes may sleep on some UART drivers. Never reconfigure
	 * a peripheral in the gap between checking and granting access.
	 */
	struct k_mutex control;
#endif
	struct ring_buf tx, rx;
	uint8_t tx_data[CONFIG_PROBE_UART_BUFFER];
	uint8_t rx_data[CONFIG_PROBE_UART_BUFFER];
};

#define UART_NODE(node) DT_PHANDLE(node, uart)
#define CHECK_UART(node)                                                                           \
	BUILD_ASSERT(DT_NODE_HAS_STATUS_OKAY(UART_NODE(node)), "Enable the target UART");          \
	BUILD_ASSERT(DT_PROP(node, tcp_port) <= 65535, "Invalid UART TCP port");                   \
	IF_ENABLED(CONFIG_UART_CONSOLE,                                                            \
		   (BUILD_ASSERT(!DT_SAME_NODE(UART_NODE(node), DT_CHOSEN(zephyr_console)),       \
				 "The probe console cannot be a target UART");))
DT_FOREACH_STATUS_OKAY(zephyr_probe_uart, CHECK_UART)

#define BRIDGE(node)                                                                               \
	{.uart = DEVICE_DT_GET(UART_NODE(node)),                                                   \
	 .tcp_port = DT_PROP(node, tcp_port),                                                      \
	 IF_ENABLED(CONFIG_PROBE_CDC,                                                              \
		    (IF_ENABLED(DT_NODE_HAS_PROP(node, cdc),                                       \
				(.cdc = DEVICE_DT_GET(DT_PHANDLE(node, cdc)),))))},

static struct bridge bridges[] = {DT_FOREACH_STATUS_OKAY(zephyr_probe_uart, BRIDGE)};

/* Stop the source when a ring fills. The consumer restarts it after making
 * room. Only the interrupt callback of a particular device touches its FIFO.
 */
static bool receive(struct bridge *b, const struct device *dev, bool physical)
{
	struct ring_buf *ring = physical ? &b->rx : &b->tx;
	uint8_t *data;
	k_spinlock_key_t key = k_spin_lock(&b->lock);
	bool external = b->external;

	if (!physical && external) {
		/* Keep draining the CDC FIFO while another transport owns the UART. Otherwise
		 * a write to the inactive terminal would reach the target later,
		 * as soon as the connection closed.
		 */
		uint8_t discarded[32];
		int got = uart_fifo_read(dev, discarded, sizeof(discarded));

		k_spin_unlock(&b->lock, key);
		return got > 0;
	}
	uint32_t space = ring_buf_put_claim(ring, &data, sizeof(b->rx_data));
	int n = 0;

	if (space) {
		n = uart_fifo_read(dev, data, space);
	}
	ring_buf_put_finish(ring, MAX(n, 0));
	if (!space || n < 0) {
		uart_irq_rx_disable(dev);
	}
	k_spin_unlock(&b->lock, key);
	if (n > 0) {
		if (!physical) {
			uart_irq_tx_enable(b->uart);
		} else if (!external && b->cdc) {
			uart_irq_tx_enable(b->cdc);
		}
	}
	return n > 0;
}

static bool transmit(struct bridge *b, const struct device *dev, bool physical)
{
	struct ring_buf *ring = physical ? &b->tx : &b->rx;
	uint8_t *data;
	k_spinlock_key_t key = k_spin_lock(&b->lock);
	bool external = b->external;
	uint32_t avail = ring_buf_get_claim(ring, &data, sizeof(b->tx_data));
	int n = 0;

	if (avail && (physical || !external)) {
		n = uart_fifo_fill(dev, data, avail);
	}
	ring_buf_get_finish(ring, MAX(n, 0));
	if (!avail || (!physical && external) || n < 0) {
		uart_irq_tx_disable(dev);
	}
	k_spin_unlock(&b->lock, key);
	if (n > 0) {
		if (!physical) {
			uart_irq_rx_enable(b->uart);
		} else if (!external && b->cdc) {
			uart_irq_rx_enable(b->cdc);
		}
	}
	return n > 0;
}

static void uart_event(const struct device *dev, void *arg)
{
	struct bridge *b = arg;
	bool physical = dev == b->uart;

	while (uart_irq_update(dev) > 0 && uart_irq_is_pending(dev) > 0) {
		bool progress = false;

		if (uart_irq_rx_ready(dev) > 0) {
			progress = receive(b, dev, physical);
		}
		if (uart_irq_tx_ready(dev) > 0) {
#ifdef CONFIG_PROBE_LINK_IDENTITIES
			if (!physical && probe_sdi_drain(dev)) {
				continue;
			}
#endif
			progress |= transmit(b, dev, physical);
		}
		if (!progress) {
			break;
		}
	}
}

int probe_serial_init(void)
{
	for (int i = 0; i < ARRAY_SIZE(bridges); ++i) {
		struct bridge *b = &bridges[i];

#if defined(CONFIG_PROBE_CDC) && defined(EXTERNAL_UART)
		k_mutex_init(&b->control);
#endif
		for (int j = 0; j < i; ++j) {
			if (b->uart == bridges[j].uart || (b->cdc && b->cdc == bridges[j].cdc)) {
				return -EINVAL;
			}
		}
		if (!device_is_ready(b->uart) || (b->cdc && !device_is_ready(b->cdc))) {
			return -ENODEV;
		}
		ring_buf_init(&b->tx, sizeof(b->tx_data), b->tx_data);
		ring_buf_init(&b->rx, sizeof(b->rx_data), b->rx_data);
		int err = uart_irq_callback_user_data_set(b->uart, uart_event, b);

		if (!err && b->cdc) {
			err = uart_irq_callback_user_data_set(b->cdc, uart_event, b);
		}
		if (err) {
			return err;
		}
		if (b->cdc) {
			uart_irq_rx_enable(b->cdc);
			uart_irq_rx_enable(b->uart);
		}
	}
	return 0;
}

#ifdef CONFIG_PROBE_CDC
static void line_coding(struct bridge *b)
{
	struct uart_config cfg;
	int err = uart_config_get(b->cdc, &cfg);

	if (!err && cfg.baudrate) {
		err = uart_configure(b->uart, &cfg);
	}
	if (err) {
		printk("%s: CDC line coding rejected (%d)\n", b->uart->name, err);
	}
}

void probe_serial_lines(const struct device *dev, bool coding)
{
	for (int i = 0; i < ARRAY_SIZE(bridges); ++i) {
		struct bridge *b = &bridges[i];

		if (!dev || dev != b->cdc) {
			continue;
		}
#ifdef EXTERNAL_UART
		k_mutex_lock(&b->control, K_FOREVER);
#endif
		uint32_t dtr = 0;

		if (!coding) {
			uart_line_ctrl_get(dev, UART_LINE_CTRL_DTR, &dtr);
		}
		k_spinlock_key_t key = k_spin_lock(&b->lock);

		if (!coding) {
			b->dtr = dtr != 0;
		}
		bool apply = coding && !b->external;

		k_spin_unlock(&b->lock, key);
		if (apply) {
			line_coding(b);
		}
#ifdef EXTERNAL_UART
		k_mutex_unlock(&b->control);
#endif
	}
}

void probe_serial_reset(void)
{
	for (int i = 0; i < ARRAY_SIZE(bridges); ++i) {
		struct bridge *b = &bridges[i];
		k_spinlock_key_t key = k_spin_lock(&b->lock);

		b->dtr = false;
		if (!b->external && b->cdc) {
			ring_buf_reset(&b->tx);
			ring_buf_reset(&b->rx);
			uart_irq_rx_enable(b->cdc);
			uart_irq_rx_enable(b->uart);
		}
		k_spin_unlock(&b->lock, key);
	}
}
#endif

#ifdef CONFIG_PROBE_TCP
uint16_t serial_tcp_port(size_t idx)
{
	return bridges[idx].tcp_port;
}
#endif

#ifdef CONFIG_PROBE_FTDI
size_t serial_available(void)
{
	struct bridge *b = &bridges[0];
	k_spinlock_key_t key = k_spin_lock(&b->lock);
	size_t n = ring_buf_size_get(&b->rx);

	k_spin_unlock(&b->lock, key);
	return n;
}

void serial_purge(bool rx, bool tx)
{
	struct bridge *b = &bridges[0];
	k_spinlock_key_t key = k_spin_lock(&b->lock);

	if (rx) {
		ring_buf_reset(&b->rx);
		uart_irq_rx_enable(b->uart);
	}
	if (tx) {
		ring_buf_reset(&b->tx);
		uart_irq_tx_disable(b->uart);
	}
	k_spin_unlock(&b->lock, key);
}

int serial_configure(const struct uart_config *cfg)
{
	return uart_configure(bridges[0].uart, cfg);
}
#endif

#ifdef EXTERNAL_UART
int serial_open(size_t idx)
{
	struct bridge *b = &bridges[idx];
#ifdef CONFIG_PROBE_CDC
	if (k_mutex_lock(&b->control, K_NO_WAIT)) {
		return -EBUSY;
	}
#endif
	k_spinlock_key_t key = k_spin_lock(&b->lock);

	if (b->external || b->dtr || !ring_buf_is_empty(&b->tx)) {
		k_spin_unlock(&b->lock, key);
#ifdef CONFIG_PROBE_CDC
		k_mutex_unlock(&b->control);
#endif
		return -EBUSY;
	}
	if (b->cdc) {
		uart_irq_tx_disable(b->cdc);
		uart_irq_rx_enable(b->cdc);
	}
	ring_buf_reset(&b->rx);
	b->external = true;
	k_spin_unlock(&b->lock, key);
#ifdef CONFIG_PROBE_CDC
	k_mutex_unlock(&b->control);
#endif
	uart_irq_rx_enable(b->uart);
	return 0;
}

void serial_close(size_t idx)
{
	struct bridge *b = &bridges[idx];
#ifdef CONFIG_PROBE_CDC
	k_mutex_lock(&b->control, K_FOREVER);
#endif
	k_spinlock_key_t key = k_spin_lock(&b->lock);

	b->external = false;
	ring_buf_reset(&b->rx);
	if (!b->cdc) {
		uart_irq_rx_disable(b->uart);
	}
	k_spin_unlock(&b->lock, key);
#ifdef CONFIG_PROBE_CDC
	if (b->cdc) {
		line_coding(b);
		uart_irq_rx_enable(b->cdc);
		uart_irq_rx_enable(b->uart);
	}
	k_mutex_unlock(&b->control);
#endif
}

size_t serial_space(size_t idx)
{
	struct bridge *b = &bridges[idx];
	k_spinlock_key_t key = k_spin_lock(&b->lock);
	size_t n = ring_buf_space_get(&b->tx);

	k_spin_unlock(&b->lock, key);
	return n;
}

size_t serial_write(size_t idx, const uint8_t *buf, size_t len)
{
	struct bridge *b = &bridges[idx];
	k_spinlock_key_t key = k_spin_lock(&b->lock);
	size_t n = ring_buf_put(&b->tx, buf, len);

	k_spin_unlock(&b->lock, key);
	uart_irq_tx_enable(b->uart);
	return n;
}

size_t serial_read(size_t idx, uint8_t *buf, size_t len)
{
	struct bridge *b = &bridges[idx];
	k_spinlock_key_t key = k_spin_lock(&b->lock);
	size_t n = ring_buf_get(&b->rx, buf, len);

	k_spin_unlock(&b->lock, key);
	if (n) {
		uart_irq_rx_enable(b->uart);
	}
	return n;
}
#endif
