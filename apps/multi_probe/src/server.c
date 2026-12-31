/* SPDX-License-Identifier: Apache-2.0 */
/* One poll loop, one connection per target or UART. A client which sends
 * half a command or stops reading cannot block service on a different port.
 */
#include <errno.h>
#include <string.h>
#include <zephyr/net/socket.h>
#include "stream.h"

#define NUM_SLOTS     (PROBE_PORTS + PROBE_UARTS)
#define NUM_LISTENERS (PROBE_PORTS * 3 + PROBE_UARTS)
#define UART_CHUNK    128

struct listener {
	int fd;
	enum service service;
	uint16_t port, slot;
};

struct client {
	int fd;
	enum service service;
	uint32_t activity;
	size_t used, pending, sent;
	bool again;
	int poll_idx;
};

static struct listener listeners[NUM_LISTENERS];
static int count;
static struct client clients[NUM_SLOTS];
static struct debug_stream streams[PROBE_PORTS];
#ifdef CONFIG_PROBE_UART
static uint8_t uart_out[PROBE_UARTS][UART_CHUNK];
#endif
static struct zsock_pollfd fds[NUM_LISTENERS + NUM_SLOTS];
static struct k_thread server;
K_THREAD_STACK_DEFINE(server_stack, IS_ENABLED(CONFIG_ARCH_POSIX) ? 8192 : 3072);

static int listen_on(int slot, enum service service, uint16_t port)
{
	if (!port) {
		return 0;
	}
	for (int i = 0; i < count; ++i) {
		if (listeners[i].port == port) {
			return -EADDRINUSE;
		}
	}
	struct net_sockaddr_in addr = {.sin_family = NET_AF_INET, .sin_port = net_htons(port)};

	if (zsock_inet_pton(NET_AF_INET, CONFIG_PROBE_BIND_ADDR, &addr.sin_addr) != 1) {
		return -EINVAL;
	}
	int fd = zsock_socket(NET_AF_INET, NET_SOCK_STREAM, NET_IPPROTO_TCP);
	int one = 1;

	if (fd < 0) {
		return -errno;
	}
	zsock_setsockopt(fd, ZSOCK_SOL_SOCKET, ZSOCK_SO_REUSEADDR, &one, sizeof(one));
	if (zsock_bind(fd, (struct net_sockaddr *)&addr, sizeof(addr)) || zsock_listen(fd, 1)) {
		int err = -errno;

		zsock_close(fd);
		return err;
	}
	listeners[count] = (struct listener){fd, service, port, slot};
	fds[count++] = (struct zsock_pollfd){.fd = fd, .events = ZSOCK_POLLIN};
	printk("Probe TCP: %s:%u (%s %u)\n", CONFIG_PROBE_BIND_ADDR, port,
	       service == TCP_UART ? "UART" : "target",
	       (unsigned int)(service == TCP_UART ? slot - PROBE_PORTS : slot));
	return 0;
}

static void accept_one(const struct listener *l)
{
	struct client *c = &clients[l->slot];
	int fd = zsock_accept(l->fd, NULL, NULL);

	if (fd < 0) {
		return;
	}
	if (c->fd >= 0) {
		zsock_close(fd);
		return;
	}
	if (l->service == TCP_UART) {
#ifdef CONFIG_PROBE_UART
		if (serial_open(l->slot - PROBE_PORTS)) {
			zsock_close(fd);
			return;
		}
#endif
	} else {
		struct debug_stream *s = &streams[l->slot];

		s->shift_bit = 0;
#ifdef CONFIG_PROBE_DAP
		dap_init(&s->dap, &probe_ports[l->slot], PORT_TCP, CONFIG_PROBE_TCP_BUFFER);
#else
		s->dap = (struct dap_session){.port = &probe_ports[l->slot], .owner = PORT_TCP};
#endif
	}
	int one = 1;

	zsock_setsockopt(fd, NET_IPPROTO_TCP, ZSOCK_TCP_NODELAY, &one, sizeof(one));
	*c = (struct client){
		.fd = fd, .service = l->service, .activity = k_uptime_get_32(), .poll_idx = -1};
}

static void disconnect(int slot)
{
	struct client *c = &clients[slot];

	if (slot < PROBE_PORTS) {
		port_release(&probe_ports[slot], PORT_TCP);
	} else if (IS_ENABLED(CONFIG_PROBE_UART)) {
		serial_close(slot - PROBE_PORTS);
	}
	zsock_close(c->fd);
	c->fd = -1;
}

static int send_pending(struct client *c, const uint8_t *out)
{
	ssize_t n = zsock_send(c->fd, out + c->sent, c->pending, ZSOCK_MSG_DONTWAIT);

	if (n < 0) {
		return errno == EAGAIN || errno == EINTR ? 0 : -errno;
	}
	if (n == 0) {
		return -ECONNRESET;
	}
	c->sent += n;
	c->pending -= n;
	c->activity = k_uptime_get_32();
	return 0;
}

static int debug_io(int slot, int events)
{
	struct client *c = &clients[slot];
	struct debug_stream *s = &streams[slot];

	if ((events & ZSOCK_POLLIN) && !c->pending && !c->again) {
		ssize_t n = zsock_recv(c->fd, s->in + c->used, sizeof(s->in) - c->used,
				       ZSOCK_MSG_DONTWAIT);

		if (n <= 0) {
			return n < 0 && (errno == EAGAIN || errno == EINTR) ? 0 : -ECONNRESET;
		}
		c->activity = k_uptime_get_32();
		c->used += n;
	}
	c->again = false;
	uint32_t start = k_uptime_get_32();

	for (;;) {
		if (c->pending) {
			int err = send_pending(c, s->out);

			if (err || c->pending) {
				return err;
			}
		}
		if (c->used && k_uptime_get_32() - start >= 2) {
			c->again = true;
			return 0;
		}
		int n = probe_parse(s, c->service, c->used, &c->pending);

		if (!n && s->shift_bit) {
			c->again = true;
			c->activity = k_uptime_get_32();
			return 0;
		}
		if (n <= 0) {
			return c->used == sizeof(s->in) ? -EMSGSIZE : n;
		}
		c->sent = 0;
		c->used -= n;
		memmove(s->in, s->in + n, c->used);
	}
}

#ifdef CONFIG_PROBE_UART
static int uart_io(int slot, int events)
{
	struct client *c = &clients[slot];
	size_t idx = slot - PROBE_PORTS;
	uint8_t data[UART_CHUNK];
	size_t space = serial_space(idx);

	if ((events & ZSOCK_POLLIN) && space) {
		ssize_t n = zsock_recv(c->fd, data, MIN(sizeof(data), space), ZSOCK_MSG_DONTWAIT);

		if (n <= 0) {
			return n < 0 && (errno == EAGAIN || errno == EINTR) ? 0 : -ECONNRESET;
		}
		if (serial_write(idx, data, n) != n) {
			return -EIO;
		}
	}
	if (!c->pending) {
		c->pending = serial_read(idx, uart_out[idx], UART_CHUNK);
		c->sent = 0;
	}
	return c->pending ? send_pending(c, uart_out[idx]) : 0;
}
#endif

static void run_server(void *a, void *b, void *c_arg)
{
	ARG_UNUSED(a);
	ARG_UNUSED(b);
	ARG_UNUSED(c_arg);
	for (;;) {
		int used = count, timeout = 100;

		for (int i = 0; i < NUM_SLOTS; ++i) {
			struct client *c = &clients[i];

			if (c->fd < 0) {
				continue;
			}
			int events = c->pending ? ZSOCK_POLLOUT : ZSOCK_POLLIN;

			if (c->again) {
				/* Allow offloaded sockets to report new readiness between
				 * chunks even on a single-core cooperative network stack.
				 */
				timeout = 1;
			}

#ifdef CONFIG_PROBE_UART
			if (i >= PROBE_PORTS) {
				timeout = 1;
				events = (c->pending ? ZSOCK_POLLOUT : 0) |
					 (serial_space(i - PROBE_PORTS) ? ZSOCK_POLLIN : 0);
			}
#endif
			c->poll_idx = used;
			fds[used++] = (struct zsock_pollfd){.fd = c->fd, .events = events};
		}
		if (zsock_poll(fds, used, timeout) < 0) {
			if (errno != EINTR) {
				printk("Probe poll failed (%d)\n", errno);
				k_msleep(100);
			}
			continue;
		}
		for (int i = 0; i < NUM_SLOTS; ++i) {
			struct client *c = &clients[i];

			if (c->fd < 0) {
				continue;
			}
			int ev = fds[c->poll_idx].revents;
			int rc = 0;

			if (i < PROBE_PORTS) {
				if (k_uptime_get_32() - c->activity >= CONFIG_PROBE_TCP_IDLE_MS ||
				    (atomic_get(&probe_ports[i].owner) == PORT_TCP &&
				     port_check(&probe_ports[i]))) {
					rc = -ETIMEDOUT;
				} else if (ev || c->again) {
					rc = debug_io(i, ev);
				}
			}
#ifdef CONFIG_PROBE_UART
			else {
				rc = uart_io(i, ev);
			}
#endif
			if (rc || (ev & (ZSOCK_POLLERR | ZSOCK_POLLHUP | ZSOCK_POLLNVAL))) {
				disconnect(i);
			}
		}
		for (int i = 0; i < count; ++i) {
			if (fds[i].revents & ZSOCK_POLLIN) {
				accept_one(&listeners[i]);
			}
		}
	}
}

int probe_server_start(void)
{
	int err = 0;

	for (int i = 0; i < NUM_SLOTS; ++i) {
		clients[i].fd = -1;
	}
	for (int i = 0; !err && i < PROBE_PORTS; ++i) {
		if (CONFIG_PROBE_XVC_PORT && port_has_jtag(&probe_ports[i])) {
			err = listen_on(i, XVC, CONFIG_PROBE_XVC_PORT + i);
		}
		if (!err && CONFIG_PROBE_RBB_PORT) {
			err = listen_on(i, REMOTE_BITBANG, CONFIG_PROBE_RBB_PORT + i);
		}
		if (!err && CONFIG_PROBE_DAP_PORT) {
			err = listen_on(i, DAP_TCP, CONFIG_PROBE_DAP_PORT + i);
		}
	}
#ifdef CONFIG_PROBE_UART
	for (int i = 0; !err && i < PROBE_UARTS; ++i) {
		err = listen_on(i + PROBE_PORTS, TCP_UART, serial_tcp_port(i));
	}
#endif
	if (!err && (!count || count + NUM_SLOTS > CONFIG_ZVFS_POLL_MAX)) {
		err = -EINVAL;
	}
	if (err) {
		while (count) {
			zsock_close(listeners[--count].fd);
		}
		return err;
	}
	k_thread_create(&server, server_stack, K_THREAD_STACK_SIZEOF(server_stack), run_server,
			NULL, NULL, NULL, K_PRIO_PREEMPT(5), 0, K_NO_WAIT);
	return 0;
}
