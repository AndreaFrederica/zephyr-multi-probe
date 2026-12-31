/* SPDX-License-Identifier: Apache-2.0 */
/* WCH EVT Debug/debug.c publishes at most seven bytes in DM.DATA0/1.
 * Poll only after detach with an open target VCP. No hart halt, program
 * buffer, host UART write, or interaction with the management console. */
#include <zephyr/drivers/uart.h>
#include "probe.h"
#include "rvswd.h"
#include "rvdm.h"

#define SERIAL_NODE DT_COMPAT_GET_ANY_STATUS_OKAY(zephyr_probe_uart)
static const struct device *const vcp = DEVICE_DT_GET(DT_PHANDLE(SERIAL_NODE, cdc));
static struct k_spinlock lock;
static uint8_t text[7], pos, len;
static bool enabled;

bool probe_sdi_enabled(void)
{
	return enabled;
}

void probe_sdi_enable(bool enable)
{
	/* Enabled is exclusively owned by the worker. The UART callback only
	 * consumes the published span, under the same lock as cancellation. */
	enabled = enable;
	k_spinlock_key_t key = k_spin_lock(&lock);

	pos = len = 0;
	k_spin_unlock(&lock, key);
}

bool probe_sdi_drain(const struct device *dev)
{
	k_spinlock_key_t key = k_spin_lock(&lock);
	int n = 0;

	if (dev == vcp && pos < len) {
		n = uart_fifo_fill(dev, text + pos, len - pos);
		if (n > 0) {
			pos += n;
		}
	}
	k_spin_unlock(&lock, key);
	return n > 0;
}

static void read_mailbox(struct probe_port *p)
{
	uint32_t status, autoexec, lo, hi = 0;

	if (rvswd_bus_read(p, DM_DMSTATUS, &status) != DMI_OK ||
	    !(status & DMSTATUS_ALLRUNNING) ||
	    rvswd_bus_read(p, DM_ABSTRACTAUTO, &autoexec) != DMI_OK || autoexec ||
	    rvswd_bus_read(p, DM_DATA0, &lo) != DMI_OK) {
		return;
	}
	uint8_t count = lo;

	/* WCH EVT uses a literal length. ch32fun adds 0x84 and uses 0x80
	 * as its initial handshake. Leave invalid and timed-out words alone. */
	if (lo == 0x80) {
		rvswd_bus_write(p, DM_DATA0, 0);
		return;
	}
	if (count >= 0x85 && count <= 0x8b) {
		count -= 0x84;
	}
	if (!count || count > sizeof(text) ||
	    (count > 3 && rvswd_bus_read(p, DM_DATA0 + 1, &hi) != DMI_OK) ||
	    rvswd_bus_write(p, DM_DATA0, 0) != DMI_OK) {
		return;
	}
	k_spinlock_key_t key = k_spin_lock(&lock);

	sys_put_le24(lo >> 8, text);
	sys_put_le32(hi, text + 3);
	pos = 0;
	len = count;
	k_spin_unlock(&lock, key);
	uart_irq_tx_enable(vcp);
}

void probe_sdi_poll(struct probe_port *p)
{
	uint32_t dtr = 0;

	if (!enabled || uart_line_ctrl_get(vcp, UART_LINE_CTRL_DTR, &dtr) || !dtr) {
		return;
	}
	k_spinlock_key_t key = k_spin_lock(&lock);
	bool pending = pos < len;

	k_spin_unlock(&lock, key);
	if (pending) {
		uart_irq_tx_enable(vcp);
		return;
	}
	if (atomic_get(&p->owner) == PORT_FREE && !port_acquire(p, PORT_USB, WCH_RV_MODE)) {
		rvswd_bus_init(p);
		read_mailbox(p);
		port_release(p, PORT_USB);
	}
}
