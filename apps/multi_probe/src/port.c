/* SPDX-License-Identifier: Apache-2.0 */
#include "probe.h"

BUILD_ASSERT(PROBE_PORTS >= 1 && PROBE_PORTS <= 16, "Expected 1..16 enabled target ports");

#define PIN_FLAGS(node, prop, fallback)                                                            \
	COND_CODE_1(DT_NODE_HAS_PROP(node, prop), (DT_GPIO_FLAGS(node, prop)), (fallback))

#define CHECK_PORT(node)                                                                           \
	BUILD_ASSERT(!DT_NODE_HAS_PROP(node, vref_good_gpios) || DT_NODE_HAS_PROP(node, oe_gpios), \
		     "VREF-good requires a debug output enable (oe-gpios)");                       \
	BUILD_ASSERT(DT_NODE_HAS_PROP(node, tdi_gpios) == DT_NODE_HAS_PROP(node, tdo_gpios),       \
		     "Set both TDI and TDO or neither");                                           \
	BUILD_ASSERT((PIN_FLAGS(node, reset_gpios, GPIO_ACTIVE_LOW) & GPIO_ACTIVE_LOW) &&          \
			     (PIN_FLAGS(node, trst_gpios, GPIO_ACTIVE_LOW) & GPIO_ACTIVE_LOW),     \
		     "nRESET and nTRST must be active low");                                       \
	BUILD_ASSERT(!((DT_GPIO_FLAGS(node, clk_gpios) | DT_GPIO_FLAGS(node, dio_gpios) |          \
			PIN_FLAGS(node, tdi_gpios, 0) | PIN_FLAGS(node, tdo_gpios, 0)) &           \
		       GPIO_ACTIVE_LOW),                                                           \
		     "Debug clocks and data must be active high");
DT_FOREACH_CHILD_STATUS_OKAY(PROBE_NODE, CHECK_PORT)

#define PORT_CONFIG(node)                                                                          \
	{.pins = &(const struct probe_pins){                                                       \
		 .clk = GPIO_DT_SPEC_GET(node, clk_gpios),                                         \
		 .dio = GPIO_DT_SPEC_GET(node, dio_gpios),                                         \
		 .tdi = GPIO_DT_SPEC_GET_OR(node, tdi_gpios, {0}),                                 \
		 .tdo = GPIO_DT_SPEC_GET_OR(node, tdo_gpios, {0}),                                 \
		 .reset = GPIO_DT_SPEC_GET_OR(node, reset_gpios, {0}),                             \
		 .trst = GPIO_DT_SPEC_GET_OR(node, trst_gpios, {0}),                               \
		 .oe = GPIO_DT_SPEC_GET_OR(node, oe_gpios, {0}),                                   \
		 .dir = GPIO_DT_SPEC_GET_OR(node, dir_gpios, {0}),                                 \
		 .good = GPIO_DT_SPEC_GET_OR(node, vref_good_gpios, {0}),                          \
	 }},

struct probe_port probe_ports[] = {DT_FOREACH_CHILD_STATUS_OKAY(PROBE_NODE, PORT_CONFIG)};
static const struct gpio_dt_spec led = GPIO_DT_SPEC_GET_OR(PROBE_NODE, led_gpios, {0});

static bool same_pin(const struct gpio_dt_spec *a, const struct gpio_dt_spec *b)
{
	return a->port && a->port == b->port && a->pin == b->pin;
}

/* A level shifter, reset or LED shared across independently owned ports can
 * drive the other target. Check all GPIO assignments before the first output.
 */
#define ASSIGNMENTS(s)                                                                             \
	&(s)->clk, &(s)->dio, &(s)->tdi, &(s)->tdo, &(s)->reset, &(s)->trst, &(s)->oe, &(s)->dir,  \
		&(s)->good

static int validate_pins(void)
{
	for (int i = 0; i < PROBE_PORTS; ++i) {
		const struct gpio_dt_spec *now[] = {ASSIGNMENTS(probe_ports[i].pins)};

		for (int a = 0; a < ARRAY_SIZE(now); ++a) {
			if (same_pin(now[a], &led)) {
				printk("Target %d shares the activity LED pin\n", i);
				return -EINVAL;
			}
			for (int j = 0; j <= i; ++j) {
				const struct gpio_dt_spec *prev[] = {
					ASSIGNMENTS(probe_ports[j].pins)};
				int limit = j == i ? a : ARRAY_SIZE(prev);

				for (int b = 0; b < limit; ++b) {
					if (same_pin(now[a], prev[b])) {
						printk("Duplicate GPIO %s.%u on targets %d/%d\n",
						       now[a]->port->name, now[a]->pin, i, j);
						return -EINVAL;
					}
				}
			}
		}
	}
	return 0;
}

static int configure(const struct gpio_dt_spec *pin, gpio_flags_t flags)
{
	if (!pin->port) {
		return 0;
	}
	return gpio_is_ready_dt(pin) ? gpio_pin_configure_dt(pin, flags) : -ENODEV;
}

/* A pin configured only for output can read back as permanently low on
 * controllers with a separate input buffer. Do not change LED/OE/DIR.
 */
#define SENSE_OUTPUT (IS_ENABLED(CONFIG_PROBE_GPIO_READBACK) ? GPIO_INPUT : 0)
#define DRIVE_LOW    (GPIO_OUTPUT_LOW | SENSE_OUTPUT)
#define DRIVE_HIGH   (GPIO_OUTPUT_HIGH | SENSE_OUTPUT)

static void activity(void)
{
	if (led.port) {
		bool busy = false;

		for (int i = 0; i < PROBE_PORTS; ++i) {
			busy |= atomic_get(&probe_ports[i].owner) != PORT_FREE;
		}
		gpio_pin_set_dt(&led, busy);
	}
}

/* Release reset by switching to input. Some GPIO drivers silently ignore the
 * open-drain flag. Never drive nRESET/nTRST high against a target supervisor.
 */
void port_reset(struct probe_port *p, bool tap, bool asserted)
{
	const struct gpio_dt_spec *pin = tap ? &p->pins->trst : &p->pins->reset;

	if (!p->error || !asserted) {
		int err = configure(pin, asserted ? DRIVE_LOW : GPIO_INPUT);

		if (err) {
			p->error = err;
		}
	}
}

static int park(struct probe_port *p)
{
	const struct probe_pins *s = p->pins;
	const struct gpio_dt_spec *inputs[] = {
		&s->clk, &s->dio, &s->tdi, &s->tdo, &s->reset, &s->trst, &s->good,
	};
	int err = configure(&s->oe, GPIO_OUTPUT_INACTIVE);

	/* Try all pins even if one GPIO controller has failed. */
	for (int i = 0; i < ARRAY_SIZE(inputs); ++i) {
		int rc = configure(inputs[i], GPIO_INPUT);

		if (rc) {
			err = rc;
		}
	}
	int rc = configure(&s->dir, GPIO_OUTPUT_INACTIVE);

	p->driving = false;
	p->mode = PORT_OFF;
	p->error = rc ? rc : err;
	return p->error;
}

static bool voltage_good(struct probe_port *p)
{
	return !p->pins->good.port || gpio_pin_get_dt(&p->pins->good) == 1;
}

/* Asynchronous fallback for an idle host. An external comparator must also
 * gate the outputs in hardware if immediate disconnection is required.
 */
static void check_voltage(struct k_work *work);
static K_WORK_DELAYABLE_DEFINE(voltage_work, check_voltage);

static void check_voltage(struct k_work *work)
{
	ARG_UNUSED(work);
	for (int i = 0; i < PROBE_PORTS; ++i) {
		struct probe_port *p = &probe_ports[i];

		if (atomic_get(&p->owner) != PORT_FREE && !voltage_good(p)) {
			atomic_set(&p->tripped, 1);
			if (p->pins->oe.port) {
				gpio_pin_set_dt(&p->pins->oe, 0);
			}
		}
	}
	k_work_reschedule(&voltage_work, K_MSEC(5));
}

int probe_ports_init(void)
{
	int err = validate_pins();
	bool monitor = false;

	if (err) {
		return err;
	}
	err = configure(&led, GPIO_OUTPUT_INACTIVE);
	for (int i = 0; i < PROBE_PORTS; ++i) {
		int rc = park(&probe_ports[i]);

		if (rc) {
			err = rc;
		}
		monitor |= probe_ports[i].pins->good.port != NULL;
	}
	if (!err && monitor) {
		k_work_schedule(&voltage_work, K_MSEC(5));
	}
	return err;
}

int port_check(struct probe_port *p)
{
	if (atomic_get(&p->tripped) || !voltage_good(p)) {
		if (p->pins->oe.port) {
			gpio_pin_set_dt(&p->pins->oe, 0);
		}
		p->error = -ENODEV;
	}
	return p->error;
}

void port_release(struct probe_port *p, enum probe_owner owner)
{
	if (atomic_get(&p->owner) == owner) {
		park(p);
		atomic_set(&p->owner, PORT_FREE);
		activity();
	}
}

int port_acquire(struct probe_port *p, enum probe_owner owner, enum probe_mode mode)
{
	if (mode == PORT_JTAG && !port_has_jtag(p)) {
		return -ENOTSUP;
	}
	if (!atomic_cas(&p->owner, PORT_FREE, owner)) {
		if (atomic_get(&p->owner) != owner) {
			return -EBUSY;
		}
		if (mode == p->mode) {
			return port_check(p);
		}
		park(p);
	}
	const struct probe_pins *s = p->pins;

	atomic_clear(&p->tripped);
#ifdef CONFIG_PROBE_WCH_SWIO
	/* The single-wire driver sinks DIO only during a pulse. Leave both
	 * pins parked here, including during a transition from JTAG. */
	if (mode == PORT_SWIO && !port_check(p)) {
		p->mode = mode;
		activity();
		return 0;
	}
#endif
#if defined(CONFIG_PROBE_RVSWD_DTM) || defined(CONFIG_PROBE_WCH_ENGINE)
	/* Reserve for external reset or undecided JTAG/DTM with the clock parked. */
	if (mode == PORT_OFF && !port_check(p)) {
		activity();
		return 0;
	}
#endif
	if (!port_check(p)) {
		p->error = configure(&s->clk, mode == PORT_JTAG ? DRIVE_LOW : DRIVE_HIGH);
	}
	if (!p->error && mode == PORT_JTAG) {
		p->error = configure(&s->tdi, DRIVE_LOW);
	}
	port_direction(p, true);
	if (s->oe.port && !port_check(p)) {
		port_put(p, &s->oe, true);
	}
	if (port_check(p)) {
		int err = p->error;

		port_release(p, owner);
		return err;
	}
	port_period(p, DIV_ROUND_UP(1000000000U, CONFIG_PROBE_CLOCK_HZ));
	p->mode = mode;
	activity();
	return 0;
}

void port_direction(struct probe_port *p, bool output)
{
	if (p->error || p->driving == output) {
		return;
	}
	const struct probe_pins *s = p->pins;

	/* Release the MCU before switching a translator towards the probe. */
	if (output && s->dir.port) {
		port_put(p, &s->dir, true);
	}
	if (!p->error) {
		p->error = configure(&s->dio, output ? DRIVE_HIGH : GPIO_INPUT);
	}
	if (!output && s->dir.port) {
		port_put(p, &s->dir, false);
	}
	p->driving = output;
}

uint32_t port_period(struct probe_port *p, uint32_t ns)
{
	/* Bound time spent per bit. The returned period excludes GPIO overhead. */
	ns = CLAMP(ns, 100U, 1000000U);
	uint32_t half = DIV_ROUND_UP(ns, 2U);

	if (IS_ENABLED(CONFIG_ARCH_POSIX) || sys_clock_hw_cycles_per_sec() < 1000000U) {
		p->half_us = DIV_ROUND_UP(half, 1000U);
		p->half_cycles = 0;
		return p->half_us * 2000U;
	}
	p->half_us = 0;
	p->half_cycles = MAX(1U, k_ns_to_cyc_ceil32(half));
	return 2U * k_cyc_to_ns_ceil32(p->half_cycles);
}

void port_half(const struct probe_port *p)
{
	if (p->half_us) {
		k_busy_wait(p->half_us);
	} else {
		uint32_t start = k_cycle_get_32();

		while ((uint32_t)(k_cycle_get_32() - start) < p->half_cycles) {
			arch_nop();
		}
	}
}

bool jtag_cycle(struct probe_port *p, bool tms, bool tdi)
{
	port_clk(p, false);
	port_dio(p, tms);
	port_put(p, &p->pins->tdi, tdi);
	port_half(p);
	bool tdo = port_get(p, &p->pins->tdo);

	port_clk(p, true);
	port_half(p);
	return tdo;
}
