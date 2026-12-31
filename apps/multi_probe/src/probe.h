/* SPDX-License-Identifier: Apache-2.0 */
#ifndef MULTI_PROBE_H
#define MULTI_PROBE_H

#include <zephyr/kernel.h>
#include <zephyr/drivers/gpio.h>
#include <zephyr/sys/byteorder.h>

#if DT_NUM_INST_STATUS_OKAY(zephyr_multi_probe) != 1
#error "Add exactly one enabled zephyr,multi-probe node in the board overlay (see README.md)"
#endif
#define PROBE_NODE  DT_COMPAT_GET_ANY_STATUS_OKAY(zephyr_multi_probe)
#define PROBE_PORTS DT_CHILD_NUM_STATUS_OKAY(PROBE_NODE)
#define PROBE_UARTS DT_NUM_INST_STATUS_OKAY(zephyr_probe_uart)

/* Each owner runs in one thread. Holding a port spans an entire debug session,
 * including the intervals between commands. Different ports can run in parallel.
 */
enum probe_owner {
	PORT_FREE,
	PORT_USB,
	PORT_TCP,
	PORT_HOST_UART
};
enum probe_mode {
	PORT_OFF,
	PORT_SWD,
	PORT_JTAG,
#ifdef CONFIG_PROBE_WCH_SWIO
	PORT_SWIO,
#endif
};

struct probe_pins {
	struct gpio_dt_spec clk, dio, tdi, tdo, reset, trst, oe, dir, good;
};

struct probe_port {
	const struct probe_pins *pins;
	atomic_t owner;
	atomic_t tripped;
	enum probe_mode mode;
	bool driving;
	int error;
	uint32_t half_cycles;
	uint32_t half_us;
};

extern struct probe_port probe_ports[PROBE_PORTS];
extern const char *probe_id;
int probe_ports_init(void);
int probe_board_id(uint8_t *id, size_t size);
int port_acquire(struct probe_port *p, enum probe_owner owner, enum probe_mode mode);
void port_release(struct probe_port *p, enum probe_owner owner);
int port_check(struct probe_port *p);
void port_direction(struct probe_port *p, bool output);
void port_reset(struct probe_port *p, bool tap, bool asserted);
uint32_t port_period(struct probe_port *p, uint32_t ns);
void port_half(const struct probe_port *p);
bool jtag_cycle(struct probe_port *p, bool tms, bool tdi);

static inline bool port_has_jtag(const struct probe_port *p)
{
	return p->pins->tdi.port != NULL;
}

static inline void port_put(struct probe_port *p, const struct gpio_dt_spec *pin, bool value)
{
	if (!p->error) {
		p->error = gpio_pin_set_dt(pin, value);
	}
}

static inline bool port_get(struct probe_port *p, const struct gpio_dt_spec *pin)
{
	int v = gpio_pin_get_dt(pin);

	if (v < 0) {
		p->error = v;
	}
	return v > 0;
}

static inline void port_clk(struct probe_port *p, bool high)
{
	port_put(p, &p->pins->clk, high);
}

static inline void port_dio(struct probe_port *p, bool high)
{
	port_put(p, &p->pins->dio, high);
}

int probe_usb_init(void);
void probe_usb_run(void);
int probe_server_start(void);
int probe_host_uart_run(void);
int probe_serial_init(void);
void probe_serial_reset(void);
void probe_serial_lines(const struct device *dev, bool coding);
#ifdef CONFIG_PROBE_LINK_IDENTITIES
void probe_link_power(bool five_volts, bool enable);
bool probe_sdi_drain(const struct device *dev);
void probe_sdi_enable(bool enable);
bool probe_sdi_enabled(void);
void probe_sdi_poll(struct probe_port *p);
#endif
uint16_t serial_tcp_port(size_t idx);
int serial_open(size_t idx);
void serial_close(size_t idx);
size_t serial_space(size_t idx);
size_t serial_write(size_t idx, const uint8_t *buf, size_t len);
size_t serial_read(size_t idx, uint8_t *buf, size_t len);
#ifdef CONFIG_PROBE_FTDI
struct uart_config;
void serial_purge(bool rx, bool tx);
size_t serial_available(void);
int serial_configure(const struct uart_config *cfg);
#endif

#endif
