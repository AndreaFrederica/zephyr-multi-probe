/* SPDX-License-Identifier: Apache-2.0 */
/* Host port for compiling the firmware's actual dap.c and rv_dtm.c.
 * A factory RV adapter exposes DMI only. No fake access to physical GPIOs,
 * no USB descriptors, and no alternate implementation of the JTAG TAP.
 */
#ifndef MULTI_PROBE_H
#define MULTI_PROBE_H
#ifdef _WIN32
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#else
#define _POSIX_C_SOURCE 200809L
#include <errno.h>
#include <time.h>
#endif
#include <stdbool.h>
#include <stdint.h>
#include <string.h>

#define CONFIG_PROBE_RVSWD_DTM 1
#define CONFIG_PROBE_CLOCK_HZ 400000U
#define IS_ENABLED(key) HOST_ENABLED_##key
#define HOST_ENABLED_CONFIG_PROBE_JTAG_DP 0
#define HOST_ENABLED_CONFIG_PROBE_RVSWD_DTM 1
#define BIT(n) (1U << (n))
#define ARRAY_SIZE(a) (sizeof(a) / sizeof((a)[0]))
#define MIN(a,b) ((a) < (b) ? (a) : (b))
#define MAX(a,b) ((a) > (b) ? (a) : (b))
#define DIV_ROUND_UP(n,d) (((n) + (d) - 1) / (d))
#define ARG_UNUSED(x) (void)(x)
#ifdef _WIN32
#define k_msleep(ms) Sleep(ms)
#define k_busy_wait(us) Sleep(DIV_ROUND_UP(us, 1000U))
#define k_uptime_get_32() GetTickCount()
#else
static inline uint32_t k_uptime_get_32(void)
{
	struct timespec now;
	clock_gettime(CLOCK_MONOTONIC, &now);
	return (uint32_t)now.tv_sec * 1000U + now.tv_nsec / 1000000U;
}

static inline void k_busy_wait(uint32_t us)
{
	struct timespec ts = {us / 1000000U, (us % 1000000U) * 1000U};
	while (nanosleep(&ts, &ts) < 0 && errno == EINTR) {
	}
}
#define k_msleep(ms) k_busy_wait((ms) * 1000U)
#endif
#define atomic_get(p) (*(p)) /* one synchronous request at a time */

static inline uint16_t sys_get_le16(const uint8_t *p)
{
	return p[0] | ((uint16_t)p[1] << 8);
}

static inline uint32_t sys_get_le32(const uint8_t *p)
{
	return sys_get_le16(p) | ((uint32_t)sys_get_le16(p + 2) << 16);
}

static inline void sys_put_le16(uint16_t v, uint8_t *p)
{
	p[0] = v;
	p[1] = v >> 8;
}

static inline void sys_put_le32(uint32_t v, uint8_t *p)
{
	sys_put_le16(v, p);
	sys_put_le16(v >> 16, p + 2);
}

struct gpio_dt_spec { void *port; };
struct probe_pins { struct gpio_dt_spec clk, dio, tdi, tdo, trst, reset; };
enum probe_mode { PORT_OFF, PORT_SWD, PORT_JTAG };
enum probe_owner { PORT_FREE, PORT_USB };
struct probe_port {
	const struct probe_pins *pins;
	enum probe_mode mode;
	enum probe_owner owner;
	int error;
};
extern const char *probe_id;
int port_acquire(struct probe_port *p, enum probe_owner owner, enum probe_mode mode);
void port_release(struct probe_port *p, enum probe_owner owner);
#define port_check(p) ((p)->error)
#define port_period(p,ns) ((void)(ns)) /* adapter has a fixed 400 kHz clock selection */
#define port_has_jtag(p) false
#define port_get(p,pin) 0
#define port_put(p,pin,v) ((void)((p)->error = -1))
/* No physical nRESET is wired to this host port. Deassert is a no-op. */
#define port_reset(p,t,v) do { if (v) { (p)->error = -1; } } while (0)
#define port_direction(p,v) ((void)((p)->error = -1))
#define port_dio(p,v) ((void)((p)->error = -1))
#define port_clk(p,v) ((void)((p)->error = -1))
static inline bool jtag_cycle(struct probe_port *p, bool tms, bool tdi)
{
	(void)tms;
	(void)tdi;
	p->error = -1;
	return false;
}
#include "dap.h"
#endif
