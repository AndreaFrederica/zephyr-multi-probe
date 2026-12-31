/* SPDX-License-Identifier: Apache-2.0 */
/* Fallback host transport for boards without a USB device or an IP stack.
 * A frame is delimited by 0x7e. Stuff 0x7e/0x7d with 0x7d, byte XOR 0x20.
 * Payload is target index, sequence, DAP packet, CRC-16/CCITT-FALSE (LE).
 * Lost or corrupt frames never cause the host to replay a DAP write.
 */
#include <zephyr/drivers/uart.h>
#include <zephyr/sys/crc.h>
#include <zephyr/sys/ring_buffer.h>
#include "dap.h"

#if !DT_NODE_HAS_PROP(PROBE_NODE, host_uart)
#error "Add host-uart = <&uart0> to zephyr,multi-probe when using PROBE_HOST_UART"
#endif
#define HOST DT_PHANDLE(PROBE_NODE, host_uart)
BUILD_ASSERT(DT_NODE_HAS_STATUS_OKAY(HOST), "Enable the dedicated probe host UART");
#ifdef CONFIG_UART_CONSOLE
BUILD_ASSERT(!DT_SAME_NODE(HOST, DT_CHOSEN(zephyr_console)), "Disable console on host UART");
#endif
#define FLAG    0x7e
#define ESCAPE  0x7d
#define PACKET  128
#define IDLE_MS 60000U

static const struct device *const host = DEVICE_DT_GET(HOST);
static struct dap_session session;
static uint8_t rx[PACKET + 4], tx[PACKET + 4];
static uint32_t activity;
static K_SEM_DEFINE(ready, 0, 1);
RING_BUF_DECLARE(queue, 2 * sizeof(rx) + 8);
static atomic_t overflow;

static void receive(const struct device *dev, void *arg)
{
	uint8_t bytes[16];

	ARG_UNUSED(arg);
	while (uart_irq_update(dev) > 0 && uart_irq_rx_ready(dev) > 0) {
		int n = uart_fifo_read(dev, bytes, sizeof(bytes));

		if (n <= 0) {
			break;
		}
		if (ring_buf_put(&queue, bytes, n) != n) {
			atomic_set(&overflow, 1);
		}
		k_sem_give(&ready);
	}
}

static void respond(size_t len)
{
	if (len < 5 || rx[0] >= PROBE_PORTS ||
	    sys_get_le16(rx + len - 2) != crc16_itu_t(0xffff, rx, len - 2)) {
		return;
	}
	struct probe_port *p = &probe_ports[rx[0]];

	if (session.port != p) {
		if (session.port) {
			dap_disconnect(&session);
		}
		dap_init(&session, p, PORT_HOST_UART, PACKET);
	}
	activity = k_uptime_get_32();
	tx[0] = rx[0];
	tx[1] = rx[1];
	size_t n = 2 + dap_execute(&session, rx + 2, len - 4, tx + 2);

	sys_put_le16(crc16_itu_t(0xffff, tx, n), tx + n);
	uart_poll_out(host, FLAG);
	for (size_t i = 0; i < n + 2; ++i) {
		uint8_t c = tx[i];

		if (c == FLAG || c == ESCAPE) {
			uart_poll_out(host, ESCAPE);
			c ^= 0x20;
		}
		uart_poll_out(host, c);
	}
	uart_poll_out(host, FLAG);
}

int probe_host_uart_run(void)
{
	bool escaped = false, drop = true;
	size_t used = 0;
	uint8_t c;

	if (!device_is_ready(host)) {
		return -ENODEV;
	}
	int err = uart_irq_callback_user_data_set(host, receive, NULL);

	if (err) {
		return err;
	}
	uart_irq_rx_enable(host);
	for (;;) {
		k_sem_take(&ready, K_MSEC(20));
		if (session.port && session.mode &&
		    (port_check(session.port) || k_uptime_get_32() - activity >= IDLE_MS)) {
			dap_disconnect(&session);
		}
		while (ring_buf_get(&queue, &c, 1)) {
			if (atomic_clear(&overflow)) {
				drop = true;
			}
			if (c == FLAG) {
				if (!drop && !escaped && used) {
					respond(used);
				}
				used = 0;
				escaped = drop = false;
			} else if (!drop && used < sizeof(rx)) {
				if (escaped) {
					rx[used++] = c ^ 0x20;
					escaped = false;
				} else if (c == ESCAPE) {
					escaped = true;
				} else {
					rx[used++] = c;
				}
			} else {
				drop = true;
			}
		}
	}
}
