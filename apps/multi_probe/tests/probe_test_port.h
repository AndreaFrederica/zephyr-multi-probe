/* SPDX-License-Identifier: Apache-2.0 */
/* Stand-in for the port arbitration API used by adapter.c. */
#ifndef MULTI_PROBE_TEST_PORT_H
#define MULTI_PROBE_TEST_PORT_H

#include <assert.h>
#include <stdlib.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

enum { PORT_OFF, PORT_USB, PORT_SWD };
struct probe_port {
	const struct test_pins {
		struct { void *port; } reset;
	} *pins;
	int owner, mode, error;
	bool reset_asserted;
};

static inline int atomic_get(int *p) { return *p; }
static inline int port_acquire(struct probe_port *p, int owner, int mode)
{
	assert(!p->owner);
	p->owner = owner;
	p->mode = mode;
	return 0;
}
static inline void port_release(struct probe_port *p, int owner)
{
	assert(p->owner == owner);
	p->owner = p->mode = PORT_OFF;
}
static inline void port_reset(struct probe_port *p, bool tap, bool asserted)
{
	assert(!tap && p->owner == PORT_USB && p->pins->reset.port);
	p->reset_asserted = asserted;
}

#endif
