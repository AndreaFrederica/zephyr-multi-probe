/* SPDX-License-Identifier: Apache-2.0 */
/* USB FT2232H transport. Control requests run in the USB stack, which never
 * clocks the target. A and B can each have one IN and one OUT in flight.
 */
#include <string.h>
#include <zephyr/drivers/uart.h>
#include <zephyr/drivers/usb/udc.h>
#include "ftdi_usb.h"
#include "management.h"
#ifdef CONFIG_PROBE_FTDI_WCH_GPIO
#include "ports/wch_mpsse.h"
#endif

#define PURGE_RX BIT(0) /* host RX, device IN */
#define PURGE_TX BIT(1) /* host TX, device OUT */
#define RESET_MODE BIT(2)
#define BITMODE_MPSSE 2
#define A 0
#define B 1

static struct usbd_class_data *bulk;
static struct probe_port *const port = &probe_ports[CONFIG_PROBE_USB_TARGET];
static uint8_t eeprom[FTDI_EEPROM_SIZE];
static struct mpsse parser;
static uint32_t period_ns;
static bool mpsse_enabled;
static atomic_t pin_status;

struct pipe {
	/* EP0 publishes changes before the next bulk packet is delivered. */
	atomic_t latency, mode, changes, tx_generation;
	/* The remaining state belongs exclusively to the debug worker. */
	struct net_buf *in, *out;
	atomic_val_t out_epoch, out_stamp;
	uint32_t last_send;
	uint16_t count;
	bool ready, flush;
};
static struct pipe pipes[2];

const char *ftdi_usb_init(struct usbd_class_data *cls)
{
	static char serial[FTDI_SERIAL_LEN + 1];

	bulk = cls;
	ftdi_eeprom(eeprom, serial, probe_id);
	return serial;
}

static void request_purge(struct pipe *p, unsigned int flags)
{
	if (flags & PURGE_TX) {
		atomic_inc(&p->tx_generation);
	}
	atomic_or(&p->changes, flags);
}

void ftdi_usb_enable(void)
{
	for (int i = 0; i < 2; ++i) {
		atomic_set(&pipes[i].latency, 16);
		atomic_clear(&pipes[i].mode);
		request_purge(&pipes[i], RESET_MODE | PURGE_RX | PURGE_TX);
	}
}

static int reject(void)
{
	/* Zephyr Chapter 9 converts this to a control endpoint STALL. */
	errno = -ENOTSUP;
	return 0;
}

static struct pipe *channel(uint16_t index)
{
	uint8_t id = index;

	return id == 1 || id == 2 ? &pipes[id - 1] : NULL;
}

int ftdi_usb_get(struct usbd_class_data *cls, const struct usb_setup_packet *setup,
		 struct net_buf *buf)
{
	struct pipe *p = channel(setup->wIndex);
	uint16_t value;
	unsigned int size = 1;

	if (management_identity() != IDENTITY_VIVADO || setup->bmRequestType != 0xc0 ||
	    !setup->wLength || (!p && setup->bRequest != 0x90)) {
		return reject();
	}
	switch (setup->bRequest) {
	case 0x05: /* SIO_POLL_MODEM_STATUS */
		value = FTDI_STATUS;
		size = 2;
		break;
	case 0x0a: /* SIO_GET_LATENCY_TIMER */
		value = atomic_get(&p->latency);
		break;
	case 0x0c: /* SIO_READ_PINS */
		value = p == &pipes[A] ? atomic_get(&pin_status) : 0;
		break;
	case 0x90: /* SIO_READ_EEPROM indexes 16-bit words, not interfaces. */
		value = setup->wIndex < sizeof(eeprom) / 2 ?
			sys_get_le16(eeprom + 2 * setup->wIndex) : 0;
		size = 2;
		break;
	default:
		return reject();
	}
	if (setup->wLength < size || net_buf_tailroom(buf) < size) {
		return reject();
	}
	net_buf_add_u8(buf, value);
	if (size == 2) {
		net_buf_add_u8(buf, value >> 8);
	}
	return 0;
}

static int set_line(uint32_t rate, uint16_t format)
{
	const struct device *uart = DEVICE_DT_GET(
		DT_PHANDLE(DT_COMPAT_GET_ANY_STATUS_OKAY(zephyr_probe_uart), uart));
	struct uart_config cfg;
	int err = uart_config_get(uart, &cfg);

	if (err) {
		return err;
	}
	if (rate) {
		cfg.baudrate = rate;
	} else {
		static const uint8_t parity[] = {UART_CFG_PARITY_NONE, UART_CFG_PARITY_ODD,
			UART_CFG_PARITY_EVEN, UART_CFG_PARITY_MARK, UART_CFG_PARITY_SPACE};
		static const uint8_t stop[] = {UART_CFG_STOP_BITS_1, UART_CFG_STOP_BITS_1_5,
			UART_CFG_STOP_BITS_2};
		uint8_t bits = format, p = (format >> 8) & 7, st = format >> 11;

		if ((bits != 7 && bits != 8) || p >= ARRAY_SIZE(parity) || st >= ARRAY_SIZE(stop)) {
			return -ENOTSUP;
		}
		cfg.data_bits = bits == 8 ? UART_CFG_DATA_BITS_8 : UART_CFG_DATA_BITS_7;
		cfg.parity = parity[p];
		cfg.stop_bits = stop[st];
	}
	return serial_configure(&cfg);
}

int ftdi_usb_set(struct usbd_class_data *cls, const struct usb_setup_packet *setup,
		 const struct net_buf *buf)
{
	struct pipe *p = channel(setup->wIndex);
	uint16_t v = setup->wValue;
	bool uart = p == &pipes[B];

	if (management_identity() != IDENTITY_VIVADO || setup->bmRequestType != 0x40 ||
	    !p || setup->wLength) {
		return reject();
	}
	switch (setup->bRequest) {
	case 0x00: /* SIO_RESET */
		if (!v) {
			atomic_clear(&p->mode);
			request_purge(p, RESET_MODE | PURGE_RX | PURGE_TX);
		} else if (v == 1 || v == 2) {
			request_purge(p, v == 1 ? PURGE_RX : PURGE_TX);
		} else {
			return reject();
		}
		break;
	case 0x01: /* DTR and RTS are not connected to reset or power. */
		break;
	case 0x02: /* No hardware handshaking on the two-wire UART. */
		if (uart && (setup->wIndex & 0xff00)) {
			return reject();
		}
		break;
	case 0x03: { /* SIO_SET_BAUDRATE */
		uint32_t rate = ftdi_baud(v, setup->wIndex);

		if (uart && (!rate || set_line(rate, 0))) {
			return reject();
		}
		break;
	}
	case 0x04: /* SIO_SET_DATA */
		if (uart && set_line(0, v)) {
			return reject();
		}
		break;
	case 0x06: /* SIO_SET_EVENT_CHAR */
	case 0x07: /* SIO_SET_ERROR_CHAR */
		if (v & 0x100) {
			return reject();
		}
		break;
	case 0x09: /* SIO_SET_LATENCY_TIMER */
		if (!v || v > 255) {
			return reject();
		}
		atomic_set(&p->latency, v);
		break;
	case 0x0b: /* SIO_SET_BITMODE */
		if ((v >> 8) && (uart || (v >> 8) != BITMODE_MPSSE)) {
			return reject();
		}
		atomic_set(&p->mode, v);
		request_purge(p, RESET_MODE | PURGE_RX | PURGE_TX);
		break;
	default: /* In particular, no EEPROM programming or erasing. */
		return reject();
	}
	return 0;
}

void ftdi_period(uint32_t ns)
{
	period_ns = ns;
	port_period(port, ns);
}

void ftdi_drive(uint8_t low, uint8_t direction)
{
	/* Only the four JTAG signals are wired. In particular auxiliary GPIO
	 * commands must never reach the LinkE target power switches. */
	uint8_t outputs = direction & MPSSE_OUTPUTS;

	if (port_acquire(port, PORT_USB, outputs ? PORT_JTAG : PORT_OFF) || !outputs) {
		return;
	}
	port_period(port, period_ns);
	port_direction(port, outputs & MPSSE_TMS);
	const struct gpio_dt_spec *pins[] = {&port->pins->clk, &port->pins->tdi};

	for (int i = 0; i < ARRAY_SIZE(pins) && !port->error; i++) {
		gpio_flags_t output = low & BIT(i) ? GPIO_OUTPUT_ACTIVE : GPIO_OUTPUT_INACTIVE;

		if (IS_ENABLED(CONFIG_PROBE_GPIO_READBACK)) {
			output |= GPIO_INPUT;
		}
		port->error = gpio_pin_configure_dt(pins[i], outputs & BIT(i) ? output : GPIO_INPUT);
	}
	if (outputs & MPSSE_TMS) {
		port_dio(port, low & MPSSE_TMS);
	}
}

uint8_t ftdi_sample(void)
{
	/* Unwired ADBUS4/6/7 have weak pull-ups in the cable profile. A board
	 * with a physical VREF comparator overrides bit 7 unconditionally. */
	uint8_t value = (parser.low & parser.direction & ~MPSSE_TDO) |
			(0xd0 & ~parser.direction);

	if (port->pins->good.port) {
		value = (value & ~BIT(7)) | (port_check(port) ? 0 : BIT(7));
	}
	if (port_get(port, &port->pins->tdo)) {
		value |= MPSSE_TDO;
	}
	return value;
}

bool ftdi_cycle(uint8_t low, bool falling)
{
	if (port->mode != PORT_JTAG || (parser.direction & MPSSE_OUTPUTS) != MPSSE_OUTPUTS) {
		parser.direction |= MPSSE_OUTPUTS;
		ftdi_drive(low, parser.direction);
	}
	if (port->error || port->mode != PORT_JTAG || atomic_get(&port->tripped)) {
		return false;
	}
#ifdef WCH_MPSSE_DIRECT
	return wch_mpsse_cycle(low, falling, period_ns);
#else
	bool tdo = jtag_cycle(port, low & MPSSE_TMS, low & MPSSE_TDI);

	if (falling) {
		tdo = port_get(port, &port->pins->tdo);
	}
	port_clk(port, false);
	return tdo;
#endif
}

static void discard(struct pipe *p)
{
	/* An armed OUT still belongs to the controller. Only a completed OUT
	 * held for parsing/backpressure can be freed by this thread. */
	if (p->ready) {
		usbd_ep_buf_free(usbd_class_get_ctx(bulk), p->out);
		p->out = NULL;
		p->ready = false;
	}
}

void ftdi_usb_reset(void)
{
	for (int i = 0; i < 2; i++) {
		discard(&pipes[i]);
		pipes[i].flush = false;
		pipes[i].count = 0;
	}
	mpsse_enabled = false;
	atomic_clear(&pin_status);
	mpsse_reset(&parser, 0);
}

atomic_val_t ftdi_usb_stamp(uint8_t ep)
{
	return atomic_get(&pipes[ep == FTDI_B_OUT ? B : A].tx_generation);
}

bool ftdi_usb_complete(struct net_buf *buf, int err, atomic_val_t epoch, atomic_val_t stamp)
{
	for (int i = 0; i < 2; i++) {
		struct pipe *p = &pipes[i];

		if (buf == p->in) {
			p->in = NULL;
		} else if (buf == p->out) {
			if (!err && p->out_epoch == epoch && buf->len &&
			    stamp == atomic_get(&p->tx_generation)) {
				p->ready = true;
				p->out_stamp = stamp;
				return true;
			}
			p->out = NULL;
		} else {
			continue;
		}
		usbd_ep_buf_free(usbd_class_get_ctx(bulk), buf);
		return true;
	}
	return false;
}

static void changes(int index)
{
	struct pipe *p = &pipes[index];
	unsigned int flags = atomic_clear(&p->changes);

	if (!flags) {
		return;
	}
	if (flags & PURGE_RX) {
		p->count = 0;
		p->flush = false;
		p->last_send = k_uptime_get_32();
		if (p->in) {
			usbd_ep_dequeue(usbd_class_get_ctx(bulk), index == A ? FTDI_A_IN : FTDI_B_IN);
		}
	}
	if (flags & PURGE_TX) {
		if (p->ready && p->out_stamp != atomic_get(&p->tx_generation)) {
			discard(p);
		}
		if (index == A) {
			parser.used = 0;
			parser.left = 0;
		}
	}
	if (index == B) {
		serial_purge(flags & PURGE_RX, flags & PURGE_TX);
	} else if (flags & RESET_MODE) {
		uint16_t mode = atomic_get(&p->mode);

		port_release(port, PORT_USB);
		mpsse_enabled = false;
		management_end(0);
		atomic_clear(&pin_status);
		mpsse_reset(&parser, mode & 0xff);
		if ((mode >> 8) == BITMODE_MPSSE && management_begin() == ROUTE_JTAG) {
			mpsse_enabled = !port_acquire(port, PORT_USB, PORT_OFF);
			period_ns = 167; /* divide-by-five initially enabled */
			management_end(mpsse_enabled ? ROUTE_JTAG : 0);
		}
	}
}

static void arm_out(int index, uint16_t mps, atomic_val_t epoch)
{
	struct pipe *p = &pipes[index];
	uint8_t ep = index == A ? FTDI_A_OUT : FTDI_B_OUT;

	if (p->out) {
		return;
	}
	p->out_epoch = epoch;
	p->out = usbd_ep_buf_alloc(bulk, ep, mps);
	if (p->out && usbd_ep_enqueue(bulk, p->out)) {
		usbd_ep_buf_free(usbd_class_get_ctx(bulk), p->out);
		p->out = NULL;
	}
}

static bool process_a(uint8_t *reply, uint16_t size)
{
	struct pipe *p = &pipes[A];

	if (!mpsse_enabled) {
		discard(p);
		return false;
	}
	if (p->flush || p->count == size || (!p->ready && !parser.used)) {
		return false;
	}
	/* A slow divisor must not starve the UART or prevent a reset. */
	unsigned int budget = mpsse_budget(period_ns);
	struct mpsse_result r = mpsse_run(&parser, p->ready ? p->out->data : NULL,
					   p->ready ? p->out->len : 0, reply + p->count,
					   size - p->count, budget);

	p->count += r.produced;
	p->flush = (r.flush && p->count) || p->count == size;
	if (p->ready) {
		net_buf_pull(p->out, r.consumed);
		if (!p->out->len) {
			discard(p);
		}
	}
	atomic_set(&pin_status, ftdi_sample());
	return p->ready || r.more;
}

static void send_in(int index, uint16_t mps, const uint8_t *reply)
{
	struct pipe *p = &pipes[index];
	uint8_t ep = index == A ? FTDI_A_IN : FTDI_B_IN;
	uint32_t now = k_uptime_get_32();
	bool due = now - p->last_send >= (uint32_t)atomic_get(&p->latency);

	if (p->in || (!due && !p->flush && (index == A || !serial_available()))) {
		return;
	}
	struct net_buf *buf = usbd_ep_buf_alloc(bulk, ep, mps);

	if (!buf) {
		return;
	}
	/* Status belongs to every physical USB packet, including idle polls. */
	net_buf_add_le16(buf, FTDI_STATUS);
	if (index == B) {
		size_t n = serial_read(0, net_buf_tail(buf), mps - 2);

		net_buf_add(buf, n);
	} else if (p->count) {
		net_buf_add_mem(buf, reply, p->count);
	}
	if (usbd_ep_enqueue(bulk, buf)) {
		usbd_ep_buf_free(usbd_class_get_ctx(bulk), buf);
		return;
	}
	p->in = buf;
	p->last_send = now;
	p->count = 0;
	p->flush = false;
}

bool ftdi_usb_service(uint16_t mps, atomic_val_t epoch, uint8_t *reply)
{
	bool more = false;

	for (int i = 0; i < 2; ++i) {
		struct pipe *p = &pipes[i];

		changes(i);
		if (i == A) {
			more = process_a(reply, mps - 2);
		} else if (p->ready) {
			size_t n = serial_write(0, p->out->data, p->out->len);

			net_buf_pull(p->out, n);
			if (!p->out->len) {
				discard(p);
			}
		}
		arm_out(i, mps, epoch);
		if (!atomic_get(&p->changes)) {
			send_in(i, mps, reply);
		}
	}
	return more && !pipes[A].flush;
}
