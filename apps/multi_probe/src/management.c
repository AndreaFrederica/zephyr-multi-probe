/* SPDX-License-Identifier: Apache-2.0 */
/* Keep control traffic separate from binary target UART traffic. Both control
 * paths are callbacks, never wait for the debug worker or touch target pins.
 */
#include <string.h>
#include <zephyr/drivers/uart.h>
#include <zephyr/usb/class/usbd_hid.h>
#include "management.h"
#ifdef CONFIG_PROBE_WCH_SWIO
#include "wch/rvswd.h"
#define WIRE_ID 3
static const char *const wires[] = {"swio", "rvswd"};
#endif

#define CONTROL_ID 1
#define IDENTITY_ID 2
#ifdef CONFIG_PROBE_LINKE_RESTORE
#define RESTORE_ID 4
#endif
#define REPORT_LEN 16
#define CONSOLE DT_NODELABEL(probe_console)
#define HID DT_NODELABEL(probe_hid)
BUILD_ASSERT(PROBE_UARTS <= 1 && DT_NUM_INST_STATUS_OKAY(zephyr_cdc_acm_uart) == PROBE_UARTS + 1,
	     "The control profile needs one console CDC and at most one target CDC");
BUILD_ASSERT(DT_NUM_INST_STATUS_OKAY(zephyr_hid_device) == 1);
#ifdef CONFIG_PROBE_CDC
BUILD_ASSERT(!DT_SAME_NODE(CONSOLE, DT_PHANDLE(DT_COMPAT_GET_ANY_STATUS_OKAY(zephyr_probe_uart), cdc)));
#endif

static const struct device *const console = DEVICE_DT_GET(CONSOLE);
static struct probe_port *const target = &probe_ports[CONFIG_PROBE_USB_TARGET];
static const char *const names[] = {"openocd", "swd", "jtag", "rvswd", "wch"};
BUILD_ASSERT(ARRAY_SIZE(names) == ROUTE_COUNT);
static const char *const identities[] = {"multi", "wch-native", "linkdap", "maintenance", "vivado"};
BUILD_ASSERT(ARRAY_SIZE(identities) == IDENTITY_COUNT);

enum result { OK, BUSY, UNSUPPORTED };
static struct k_spinlock state_lock;
static struct {
	uint8_t route;
	uint8_t active; /* zero means idle */
	uint8_t result;
	uint8_t sequence;
	uint8_t identity, requested, usb_result, usb_sequence;
#ifdef CONFIG_PROBE_WCH_SWIO
	uint8_t wire, wire_result, wire_sequence;
#endif
	bool link_supported;
	bool vivado_supported;
	bool processing;
} state;

/* Read these fields only with the state lock held. */
static uint8_t identity_mask(void)
{
	return BIT(IDENTITY_MULTI) | BIT(IDENTITY_MAINTENANCE) |
	       (state.link_supported ? BIT(IDENTITY_RV) | BIT(IDENTITY_DAP) : 0) |
	       (state.vivado_supported ? BIT(IDENTITY_VIVADO) : 0);
}

static uint8_t capabilities(void)
{
	uint8_t dap = BIT(ROUTE_OPENOCD) | BIT(ROUTE_SWD) |
		      (port_has_jtag(target) ? BIT(ROUTE_JTAG) : 0);

	switch (state.identity) {
	case IDENTITY_RV:
		return BIT(ROUTE_WCH);
	case IDENTITY_DAP:
		return dap;
	case IDENTITY_VIVADO:
		return BIT(ROUTE_JTAG);
	case IDENTITY_MAINTENANCE:
		return BIT(ROUTE_OPENOCD); /* parked, no bulk commands accepted */
	default:
		return dap | BIT(ROUTE_WCH) | BIT(ROUTE_RVSWD);
	}
}

void management_link_supported(bool supported)
{
	/* Called before enabling the controller. */
	state.link_supported = IS_ENABLED(CONFIG_PROBE_LINK_IDENTITIES) && supported;
}

void management_vivado_supported(bool supported)
{
	state.vivado_supported = IS_ENABLED(CONFIG_PROBE_FTDI) && supported && port_has_jtag(target);
}

enum probe_identity management_identity(void)
{
	k_spinlock_key_t key = k_spin_lock(&state_lock);
	enum probe_identity id = state.identity;

	k_spin_unlock(&state_lock, key);
	return id;
}

enum probe_identity management_requested(void)
{
	k_spinlock_key_t key = k_spin_lock(&state_lock);
	enum probe_identity id = state.requested;

	k_spin_unlock(&state_lock, key);
	return id;
}

/* Serialize a change against the gap between decoding a request and acquiring
 * the pins. Do not hold the spinlock while clocking the target or doing USB I/O.
 */
enum probe_route management_begin(void)
{
	k_spinlock_key_t key = k_spin_lock(&state_lock);
	enum probe_route route = state.route;

	if (state.requested != state.identity || state.identity == IDENTITY_MAINTENANCE) {
		route = ROUTE_COUNT;
	} else {
		state.processing = true;
	}
	k_spin_unlock(&state_lock, key);
	return route;
}

void management_end(enum probe_route active)
{
	k_spinlock_key_t key = k_spin_lock(&state_lock);

	state.active = active;
	state.processing = false;
	k_spin_unlock(&state_lock, key);
}

#define CONTROL_BUSY() (state.processing || state.active || state.identity != state.requested || \
			atomic_get(&target->owner) != PORT_FREE)

static enum result select_value(bool usb, uint8_t value, bool hid, uint8_t sequence)
{
	k_spinlock_key_t key = k_spin_lock(&state_lock);
	enum result result = OK;
	uint8_t mask = usb ? identity_mask() : capabilities();
	uint8_t *field = usb ? &state.requested : &state.route;

	if (value >= 8 || !(mask & BIT(value))) {
		result = UNSUPPORTED;
	} else if (value != *field) {
		if (CONTROL_BUSY()) {
			result = BUSY;
		} else {
			*field = value;
		}
	}
	if (hid && usb) {
		state.usb_result = result;
		state.usb_sequence = sequence;
	} else if (hid) {
		state.result = result;
		state.sequence = sequence;
	}
	k_spin_unlock(&state_lock, key);
	return result;
}

bool management_switch(enum probe_identity id)
{
	return select_value(true, id, false, 0) == OK;
}

#ifdef CONFIG_PROBE_WCH_SWIO
/* Retain the physical wire choice across USB re-enumeration. Only a
 * cold start or an explicit request may change it, never a speed hint.
 */
bool wch_single_wire(void)
{
	k_spinlock_key_t key = k_spin_lock(&state_lock);
	bool single = state.wire == 0;

	k_spin_unlock(&state_lock, key);
	return single;
}

static enum result select_wire(uint8_t wire, bool hid, uint8_t sequence)
{
	k_spinlock_key_t key = k_spin_lock(&state_lock);
	enum result result = OK;

	if (wire >= ARRAY_SIZE(wires)) {
		result = UNSUPPORTED;
	} else if (wire != state.wire) {
		if (CONTROL_BUSY()) {
			result = BUSY;
		} else {
			state.wire = wire;
		}
	}
	if (hid) {
		state.wire_result = result;
		state.wire_sequence = sequence;
	}
	k_spin_unlock(&state_lock, key);
	return result;
}
#endif

void management_switched(enum probe_identity id)
{
	k_spinlock_key_t key = k_spin_lock(&state_lock);

	state.requested = state.identity = id;
	state.route = id == IDENTITY_RV ? ROUTE_WCH :
		      id == IDENTITY_VIVADO ? ROUTE_JTAG : ROUTE_OPENOCD;
	state.active = 0;
	state.processing = false;
	k_spin_unlock(&state_lock, key);
}

/* Vendor-defined HID, no keyboard, mouse or boot protocol. All commands use
 * EP0 Feature reports, leaving the required interrupt IN endpoint idle.
 */
static const uint8_t report_desc[] = {
	0x06, 0x31, 0xff, /* Usage page 0xff31 */
	0x09, 0x01, 0xa1, 0x01, 0x85, CONTROL_ID,
	0x15, 0x00, 0x26, 0xff, 0x00, 0x75, 8, 0x95, REPORT_LEN - 1,
	0x09, 0x02, 0xb1, 0x02, /* Feature (Data, Variable, Absolute) */
	0x85, IDENTITY_ID, 0x09, 0x03, 0xb1, 0x02, /* Keep ID 1 backward compatible */
#ifdef CONFIG_PROBE_LINKE_RESTORE
	0x85, RESTORE_ID, 0x09, 0x05, 0xb1, 0x02, /* read-only self-restore capability */
#endif
#ifdef CONFIG_PROBE_WCH_SWIO
	0x85, WIRE_ID, 0x09, 0x04, 0xb1, 0x02,
#endif
	0xc0,
};

static inline bool valid_report(uint8_t id)
{
#ifdef CONFIG_PROBE_WCH_SWIO
	if (id == WIRE_ID) {
		return true;
	}
#endif
	return id == CONTROL_ID || id == IDENTITY_ID;
}

static int hid_get(const struct device *dev, uint8_t type, uint8_t id, uint16_t len, uint8_t *buf)
{
	ARG_UNUSED(dev);
#ifdef CONFIG_PROBE_LINKE_RESTORE
	if (type == HID_REPORT_TYPE_FEATURE && id == RESTORE_ID && len >= REPORT_LEN) {
		const uint8_t header[] = {RESTORE_ID, 'M', 'P', 1, 'R', 'S', 'T', 1};

		memcpy(buf, header, sizeof(header));
		sys_put_le32(sys_read32(0x1ffff704), buf + 8);
		sys_put_le32(sys_read32(0x4002201c), buf + 12);
		return REPORT_LEN;
	}
#endif
	if (type != HID_REPORT_TYPE_FEATURE || !valid_report(id) ||
	    len < REPORT_LEN) {
		return -ENOTSUP;
	}
	k_spinlock_key_t key = k_spin_lock(&state_lock);
	uint8_t report[REPORT_LEN] = {id, 'M', 'P', 1};

	if (id == CONTROL_ID) {
		report[4] = state.route;
		report[5] = state.active;
		report[6] = state.result;
		report[7] = state.sequence;
		report[8] = capabilities();
#ifdef CONFIG_PROBE_WCH_SWIO
	} else if (id == WIRE_ID) {
		report[4] = state.wire;
		report[5] = CONTROL_BUSY();
		report[6] = state.wire_result;
		report[7] = state.wire_sequence;
		report[8] = BIT(0) | BIT(1);
#endif
	} else {
		report[4] = state.identity;
		report[5] = state.requested;
		report[6] = state.usb_result;
		report[7] = state.usb_sequence;
		report[8] = identity_mask();
	}

	k_spin_unlock(&state_lock, key);
	memcpy(buf, report, sizeof(report));
	return sizeof(report);
}

static int hid_set(const struct device *dev, uint8_t type, uint8_t id, uint16_t len,
		   const uint8_t *buf)
{
	ARG_UNUSED(dev);
	const uint8_t header[] = {id, 'M', 'P', 1, 1};
	static const uint8_t reserved[REPORT_LEN - 7];

	if (type != HID_REPORT_TYPE_FEATURE || !valid_report(id) ||
	    len != REPORT_LEN ||
	    memcmp(buf, header, sizeof(header)) || memcmp(buf + 7, reserved, sizeof(reserved))) {
		return -ENOTSUP;
	}
#ifdef CONFIG_PROBE_WCH_SWIO
	if (id == WIRE_ID) {
		select_wire(buf[5], true, buf[6]);
		return 0;
	}
#endif
	select_value(id == IDENTITY_ID, buf[5], true, buf[6]);
	return 0;
}

static const struct hid_device_ops ops = {.get_report = hid_get, .set_report = hid_set};

/* One reply at a time. Stop reading if the host has filled the TX FIFO instead
 * of overwriting a previous reply. An invalid line is discarded through EOL.
 */
static char line[48], reply[96];
static size_t used, sent, pending;
static bool invalid;
static atomic_t generation;

static void command(void)
{
	const char *msg = "ERR command (try help)";

	line[used] = 0;
	bool usb = !strncmp(line, "usb", 3);
#ifdef CONFIG_PROBE_WCH_SWIO
	if (!invalid && !strcmp(line, "wire")) {
		pending = snprintk(reply, sizeof(reply), "OK wire=%s caps=03\r\n",
				   wires[wch_single_wire() ? 0 : 1]);
		return;
	}
	if (!invalid && !strncmp(line, "wire ", 5)) {
		for (size_t i = 0; i < ARRAY_SIZE(wires); i++) {
			if (!strcmp(line + 5, wires[i])) {
				if (select_wire(i, false, 0) == OK) {
					pending = snprintk(reply, sizeof(reply), "OK wire=%s\r\n", wires[i]);
					return;
				}
				msg = "ERR busy";
				break;
			}
		}
	}
#endif
	if (!invalid && (!strcmp(line, "status") || !strcmp(line, "mode") || !strcmp(line, "usb"))) {
		k_spinlock_key_t key = k_spin_lock(&state_lock);
		uint8_t route = state.route, active = state.active, caps = capabilities();
		uint8_t id = state.identity, next = state.requested, mask = identity_mask();

		k_spin_unlock(&state_lock, key);
		if (usb) {
			pending = snprintk(reply, sizeof(reply), "OK usb=%s next=%s caps=%02x\r\n",
					   identities[id], identities[next], mask);
		} else {
			pending = snprintk(reply, sizeof(reply), "OK mode=%s active=%s caps=%02x\r\n",
					   names[route], active ? names[active] : "idle", caps);
		}
		return;
	}
	if (!invalid && !strcmp(line, "help")) {
#ifdef CONFIG_PROBE_FTDI
		msg = "OK status | mode | usb multi|wch-native|linkdap|maintenance|vivado";
#elif defined(CONFIG_PROBE_WCH_SWIO)
		msg = "OK status | mode | wire swio|rvswd | usb multi|wch-native|linkdap|maintenance";
#else
		msg = "OK status | mode openocd|swd|jtag|rvswd|wch | usb multi|wch-native|linkdap|maintenance";
#endif
	} else if (!invalid && (!strncmp(line, "mode ", 5) || !strncmp(line, "usb ", 4))) {
		const char *const *items = usb ? identities : names;
		int count = usb ? IDENTITY_COUNT : ROUTE_COUNT;

		for (int i = 0; i < count; i++) {
			if (!strcmp(line + (usb ? 4 : 5), items[i])) {
				enum result rc = select_value(usb, i, false, 0);

				if (rc == OK) {
					pending = snprintk(reply, sizeof(reply), "OK %s=%s\r\n",
							   usb ? "next" : "mode", items[i]);
					return;
				}
				msg = rc == BUSY ? "ERR busy" : "ERR unsupported";
				break;
			}
		}
	}
	pending = snprintk(reply, sizeof(reply), "%s\r\n", msg);
}

static void console_irq(const struct device *dev, void *arg)
{
	static atomic_val_t epoch;

	ARG_UNUSED(arg);
	while (uart_irq_update(dev) > 0 && uart_irq_is_pending(dev) > 0) {
		atomic_val_t now = atomic_get(&generation);

		if (epoch != now) {
			epoch = now;
			pending = sent = used = 0;
			invalid = false;
		}
		if (pending) {
			if (!uart_irq_tx_ready(dev)) {
				return;
			}
			int n = uart_fifo_fill(dev, (const uint8_t *)reply + sent, pending - sent);

			if (n <= 0) {
				return;
			}
			sent += n;
			if (sent == pending) {
				pending = sent = 0;
				uart_irq_tx_disable(dev);
				uart_irq_rx_enable(dev);
			}
			continue;
		}
		uint8_t c;

		if (!uart_irq_rx_ready(dev) || uart_fifo_read(dev, &c, 1) != 1) {
			return;
		}
		if (c == '\r' || c == '\n') {
			if (used || invalid) {
				command();
				used = 0;
				invalid = false;
				uart_irq_rx_disable(dev);
				uart_irq_tx_enable(dev);
			}
		} else if (c == 8 || c == 127) {
			if (used) {
				--used;
			}
		} else if (c < 32 || c > 126 || used == sizeof(line) - 1) {
			invalid = true;
		} else {
			line[used++] = c;
		}
	}
}

void management_reset(void)
{
	atomic_inc(&generation);
	uart_irq_tx_disable(console);
	uart_irq_rx_enable(console);
}

int management_init(void)
{
	const struct device *hid = DEVICE_DT_GET(HID);

	if (!device_is_ready(console) || !device_is_ready(hid)) {
		return -ENODEV;
	}
	int err = hid_device_register(hid, report_desc, sizeof(report_desc), &ops);

	if (!err) {
		err = uart_irq_callback_user_data_set(console, console_irq, NULL);
	}
	if (!err) {
		management_reset();
	}
	return err;
}
