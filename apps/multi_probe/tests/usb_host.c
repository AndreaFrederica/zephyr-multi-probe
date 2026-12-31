/* SPDX-License-Identifier: Apache-2.0 */
/* The virtual Zephyr host and device share a bus, not endpoint buffers. Test
 * real enumeration and transfers, including a second configuration cycle.
 */
#include <nsi_main.h>
#include <zephyr/drivers/gpio/gpio_emul.h>
#include <zephyr/drivers/uart.h>
#include <zephyr/drivers/serial/uart_emul.h>
#include <zephyr/net/socket.h>
#include <zephyr/sys/byteorder.h>
#include <zephyr/usb/usbh.h>
#include <zephyr/usb/usbd.h>
#include "usbh_ch9.h"
#include "usbh_device.h"
#include "probe.h"
#ifdef CONFIG_PROBE_MANAGEMENT
#include "management.h"
#endif

USBH_CONTROLLER_DEFINE(host, DEVICE_DT_GET(DT_NODELABEL(zephyr_uhc0)));
static struct usb_device *dev;
static K_SEM_DEFINE(completed, 0, 1);

#define CHECK(expr)                                                                                \
	do {                                                                                       \
		if (!(expr)) {                                                                     \
			printk("FAIL virtual USB line %d: %s\n", __LINE__, #expr);                 \
			nsi_exit(1);                                                               \
		}                                                                                  \
	} while (0)

static int complete(struct usb_device *device, struct uhc_transfer *xfer)
{
	ARG_UNUSED(device);
	ARG_UNUSED(xfer);
	k_sem_give(&completed);
	return 0;
}

static size_t transfer_wait(uint8_t ep, const uint8_t *expected, size_t len, uint8_t *actual,
			    uint16_t poll_ms)
{
	bool in = (ep & 0x80) != 0;
	struct uhc_transfer *xfer = usbh_xfer_alloc(dev, ep, complete, NULL);
	size_t cap = in ? dev->ep_in[ep & 15].desc->wMaxPacketSize : len;
	struct net_buf *buf = usbh_xfer_buf_alloc(dev, cap);

	CHECK(xfer && buf);
	if (!in) {
		net_buf_add_mem(buf, expected, len);
	}
	CHECK(!usbh_xfer_buf_add(dev, xfer, buf));
	CHECK(!usbh_xfer_enqueue(dev, xfer));
	/* A virtual target can spend several seconds clocking a Flash page
	 * while native_sim catches up with the desktop host. This deadline
	 * only affects normal transfers to the external test client. Keep
	 * its explicit drain polls and the device's own deadlines intact.
	 */
	int timeout_ms = poll_ms ? poll_ms : (IS_ENABLED(CONFIG_PROBE_TEST_LINK_USB) ? 15000 : 2000);

	if (k_sem_take(&completed, K_MSEC(timeout_ms))) {
		if (!poll_ms) {
			printk("USB host EP 0x%02x timed out after %d ms, requested %u bytes\n",
			       ep, timeout_ms, (unsigned int)len);
		}
		/* CMSIS-DAP hosts drain stale IN packets on open. A timeout here
		 * is normal, but the controller must return ownership before reuse.
		 */
		CHECK(in && poll_ms && !usbh_xfer_dequeue(dev, xfer));
		CHECK(!k_sem_take(&completed, K_SECONDS(2)));
	}
	CHECK(!xfer->err || (poll_ms && xfer->err == -ECONNRESET && !buf->len));
	size_t n = buf->len;
	if (in && actual) {
		CHECK(n <= len);
		memcpy(actual, buf->data, n);
	} else if (in) {
		CHECK(n <= len);
		for (size_t i = 0; i < n; ++i) {
			if (buf->data[i] != expected[i]) {
				printk("FAIL EP 0x%02x byte %u expected %02x got %02x\n", ep,
				       (unsigned int)i, expected[i], buf->data[i]);
				nsi_exit(1);
			}
		}
	}
	CHECK(!usbh_xfer_free(dev, xfer));
	usbh_xfer_buf_free(dev, buf);
	return in ? n : len;
}

static size_t transfer(uint8_t ep, const uint8_t *expected, size_t len, uint8_t *actual)
{
	return transfer_wait(ep, expected, len, actual, 0);
}

static size_t packet(uint8_t ep, const uint8_t *expected, size_t len)
{
	return transfer(ep, expected, len, NULL);
}

static void bulk(uint8_t ep, const uint8_t *expected, size_t len)
{
	CHECK(packet(ep, expected, len) == len);
}

static void exchange(const uint8_t *cmd, size_t nc, const uint8_t *reply, size_t nr)
{
	bulk(0x01, cmd, nc);
	bulk(0x81, reply, nr);
}

#if DT_NODE_HAS_PROP(DT_NODELABEL(target_a), vref_good_gpios)
static void check_vref(void)
{
	const struct gpio_dt_spec oe = GPIO_DT_SPEC_GET(DT_NODELABEL(target_a), oe_gpios);
	const struct gpio_dt_spec good = GPIO_DT_SPEC_GET(DT_NODELABEL(target_a), vref_good_gpios);
	const struct gpio_dt_spec dio = GPIO_DT_SPEC_GET(DT_NODELABEL(target_a), dio_gpios);
	gpio_flags_t flags;

	CHECK(!gpio_emul_input_set_dt(&good, 0));
	exchange((uint8_t[]){2, 1}, 2, (uint8_t[]){2, 0}, 2);
	CHECK(gpio_emul_output_get_dt(&oe) == 1);
	CHECK(!gpio_emul_input_set_dt(&good, 1));
	exchange((uint8_t[]){2, 1}, 2, (uint8_t[]){2, 1}, 2);
	CHECK(gpio_emul_output_get_dt(&oe) == 0);
	CHECK(!gpio_emul_input_set_dt(&good, 0));
	k_msleep(40);
	CHECK(gpio_emul_output_get_dt(&oe) == 1);
	CHECK(atomic_get(&probe_ports[0].owner) == PORT_FREE);
	CHECK(!gpio_emul_flags_get_dt(&dio, &flags));
	CHECK((flags & GPIO_INPUT) && !(flags & GPIO_OUTPUT));
	CHECK(!gpio_emul_input_set_dt(&good, 1));
	printk("PASS VREF absence, loss during idle, OE disabled and GPIO released\n");
}
#endif

#ifdef CONFIG_PROBE_TCP
static int tcp_connect(uint16_t port)
{
	int fd = zsock_socket(NET_AF_INET, NET_SOCK_STREAM, NET_IPPROTO_TCP);
	struct net_sockaddr_in addr = {.sin_family = NET_AF_INET, .sin_port = net_htons(port)};

	CHECK(fd >= 0);
	CHECK(zsock_inet_pton(NET_AF_INET, "127.0.0.1", &addr.sin_addr) == 1);
	CHECK(!zsock_connect(fd, (struct net_sockaddr *)&addr, sizeof(addr)));
	k_msleep(20);
	return fd;
}

static void check_ownership(void)
{
	int fd = tcp_connect(4441);
	int second = tcp_connect(4442);
	uint8_t connect[] = {'D', 'A', 'P', 0, 2, 0, 1, 0, 2, 1};
	uint8_t reply[sizeof(connect)];

	for (int i = 0; i < 2; ++i) {
		int s = i ? second : fd;

		CHECK(zsock_send(s, connect, sizeof(connect), 0) == sizeof(connect));
		k_msleep(20);
		CHECK(zsock_recv(s, reply, sizeof(reply), ZSOCK_MSG_DONTWAIT) == sizeof(reply));
		CHECK(reply[6] == 2 && reply[8] == 2 && reply[9] == i);
	}
	CHECK(atomic_get(&probe_ports[0].owner) == PORT_USB);
	CHECK(atomic_get(&probe_ports[1].owner) == PORT_TCP);
	CHECK(!zsock_close(fd));
	CHECK(!zsock_close(second));
	k_msleep(20);
	CHECK(atomic_get(&probe_ports[1].owner) == PORT_FREE);
	printk("PASS USB target A and TCP target B, conflicting TCP connect rejected\n");
}
#endif

#ifdef CONFIG_PROBE_CDC
static const struct device *const test_uarts[] = {
	DEVICE_DT_GET(DT_NODELABEL(test_uart)),
#if DT_NODE_EXISTS(DT_NODELABEL(test_uart1))
	DEVICE_DT_GET(DT_NODELABEL(test_uart1)),
	DEVICE_DT_GET(DT_NODELABEL(test_uart2)),
	DEVICE_DT_GET(DT_NODELABEL(test_uart3)),
#endif
};

static void check_cdc(struct net_buf *buf, unsigned int index, uint32_t baud)
{
	const struct device *uart = test_uarts[index];
	uint8_t control = 1 + index * 2;
	struct usb_if_descriptor *data = (void *)dev->ifaces[control + 1].dhp;
	struct uart_config cfg;
	uint8_t ep_in = 0, ep_out = 0;
	uint8_t bytes[37], received[sizeof(bytes)];

	CHECK(((struct usb_if_descriptor *)dev->ifaces[control].dhp)->bInterfaceClass == 2);
	CHECK(data && data->bInterfaceClass == 10 && data->bNumEndpoints == 2);
	const uint8_t *next = (const uint8_t *)data + data->bLength;

	for (int i = 0; i < 2; ++i) {
		const struct usb_ep_descriptor *ep = (const void *)next;

		CHECK(ep->bDescriptorType == USB_DESC_ENDPOINT);
		CHECK((ep->bmAttributes & 3) == USB_EP_TYPE_BULK);
		if (ep->bEndpointAddress & 0x80) {
			ep_in = ep->bEndpointAddress;
		} else {
			ep_out = ep->bEndpointAddress;
		}
		next += ep->bLength;
	}
	CHECK(ep_in && ep_out);
	net_buf_reset(buf);
	net_buf_add_le32(buf, baud);
	net_buf_add_mem(buf, (uint8_t[]){0, 0, 8}, 3);
	CHECK(!usbh_req_setup(dev, 0x21, 0x20, 0, control, 7, buf));
	CHECK(!usbh_req_setup(dev, 0x21, 0x22, 1, control, 0, NULL));
	net_buf_reset(buf);
	CHECK(!usbh_req_setup(dev, 0xa1, 0x21, 0, control, 7, buf));
	CHECK(buf->len == 7 && sys_get_le32(buf->data) == baud);
	CHECK(!memcmp(buf->data + 4, (uint8_t[]){0, 0, 8}, 3));
	k_msleep(20);
	CHECK(!uart_config_get(uart, &cfg));
	CHECK(cfg.baudrate == baud && cfg.data_bits == UART_CFG_DATA_BITS_8);
	CHECK(cfg.parity == UART_CFG_PARITY_NONE && cfg.stop_bits == UART_CFG_STOP_BITS_1);
	for (int i = 0; i < sizeof(bytes); ++i) {
		bytes[i] = i * 71 + index;
	}
	bulk(ep_out, bytes, sizeof(bytes));
	k_msleep(20);
	CHECK(uart_emul_get_tx_data(uart, received, sizeof(received)) == sizeof(received));
	CHECK(!memcmp(received, bytes, sizeof(bytes)));
	CHECK(uart_emul_put_rx_data(uart, received, sizeof(received)) == sizeof(received));
	k_msleep(20);
	/* UART is a byte stream. The class may split it at any byte, or
	 * queue a zero-length packet before the first data packet.
	 */
	size_t got = 0;
	for (int i = 0; got < sizeof(bytes) && i < sizeof(bytes) + 2; ++i) {
		got += packet(ep_in, bytes + got, sizeof(bytes) - got);
	}
	CHECK(got == sizeof(bytes));
#ifdef CONFIG_PROBE_TCP
	int fd = tcp_connect(7000 + index);

	CHECK(zsock_recv(fd, received, 1, ZSOCK_MSG_DONTWAIT) == 0);
	CHECK(!zsock_close(fd));
#endif
	CHECK(!usbh_req_setup(dev, 0x21, 0x22, 0, control, 0, NULL));
#ifdef CONFIG_PROBE_TCP
	k_msleep(20);
	fd = tcp_connect(7000 + index);
	bulk(ep_out, (uint8_t[]){0x55, 0xaa}, 2);
	CHECK(zsock_send(fd, bytes, sizeof(bytes), 0) == sizeof(bytes));
	k_msleep(20);
	CHECK(uart_emul_get_tx_data(uart, received, sizeof(received)) == sizeof(received));
	CHECK(!memcmp(received, bytes, sizeof(bytes)));
	CHECK(!zsock_close(fd));
	k_msleep(20);
	CHECK(uart_emul_get_tx_data(uart, received, sizeof(received)) == 0);
#endif
	printk("PASS CDC bulk <-> UART %u, %u 8N1, %u binary bytes\n", index, baud,
	       (unsigned int)sizeof(bytes));
}
#endif

#ifdef CONFIG_PROBE_MANAGEMENT
static void console_command(const char *input, const char *answer);
static void hid_mode(uint8_t set, uint8_t current, uint8_t active, uint8_t result);
#endif

#if defined(CONFIG_PROBE_WCH_ENGINE) && !defined(CONFIG_PROBE_TEST_RV_DTM)
extern int rv_target_attach(void);
extern void rv_target_linke(void);
extern bool rv_target_restored(void);
extern void rv_target_protect(bool enabled);
extern bool rv_target_tail_intact(size_t offset);

/* Both wlink and ch32rv convert complete ReadMemory words from big endian.
 * Programming, verification and the four-byte status use their own formats.
 */
static void read_memory_packet(const uint8_t *memory, size_t len)
{
	uint8_t data[64];
	size_t i = 0;

	CHECK(len <= sizeof(data));
	CHECK(transfer(0x82, NULL, sizeof(data), data) == len);
	for (; i + 4 <= len; i += 4) {
		CHECK(sys_get_be32(data + i) == sys_get_le32(memory + i));
	}
	CHECK(!memcmp(data + i, memory + i, len - i));
}

#ifdef PROBE_TEST_LINKE_IMAGE
static const uint8_t linke_image[] = {
#include <linke_image.inc>
};
#elif defined(CONFIG_PROBE_MANAGEMENT)
static uint8_t linke_image[257];
#else
/* Exercise both a full host programming block and a short final block. */
static uint8_t linke_image[4096 + 27];
#endif

static void check_linke_image(void)
{
	static uint8_t image[ROUND_UP(sizeof(linke_image), 256)];
	uint8_t region[] = {0x81, 1, 8, 8, 0, 0, 0, 0, 0, 0, 0};
	int acks = 0;

	BUILD_ASSERT(sizeof(image) <= 128 * 1024);
#ifndef PROBE_TEST_LINKE_IMAGE
	for (size_t i = 0; i < sizeof(linke_image); ++i) {
		linke_image[i] = (i >> 8) ^ (i * 37);
	}
#endif
	memset(image, 0xff, sizeof(image));
	memcpy(image, linke_image, sizeof(linke_image));
	sys_put_be32(sizeof(image), region + 7);
	exchange(region, sizeof(region), (uint8_t[]){0x82, 1, 1, 1}, 4);
	rv_target_protect(true);
	exchange((uint8_t[]){0x81, 6, 1, 1}, 4, (uint8_t[]){0x82, 6, 1, 1}, 4);
	exchange((uint8_t[]){0x81, 2, 1, 0x0b}, 4, (uint8_t[]){0x81, 0x55, 1, 1}, 4);
	exchange((uint8_t[]){0x81, 2, 1, 1}, 4, (uint8_t[]){0x81, 0x55, 1, 1}, 4);
	CHECK(rv_target_tail_intact(0));
	rv_target_protect(false);
	exchange((uint8_t[]){0x81, 2, 1, 5}, 4, (uint8_t[]){0x82, 2, 1, 5}, 4);
	for (int i = 0; i < 8; ++i) {
		bulk(0x02, (uint8_t[64]){0}, 64);
	}
	exchange((uint8_t[]){0x81, 2, 1, 0x0b}, 4, (uint8_t[]){0x82, 2, 1, 0x0b}, 4);
	for (size_t i = 0; i < sizeof(image); i += 64) {
		bulk(0x02, image + i, 64);
		if ((i + 64) % 4096 == 0 || i + 64 == sizeof(image)) {
			bulk(0x82, (uint8_t[]){0x41, 1, 1, 4}, 4);
			++acks;
#ifdef PROBE_TEST_LINKE_IMAGE
			printk("LinkE simulated write %u/%u\n", (unsigned int)i + 64,
			       (unsigned int)sizeof(image));
#endif
		}
	}
	exchange((uint8_t[]){0x81, 2, 1, 8}, 4, (uint8_t[]){0x82, 2, 1, 8}, 4);
	region[1] = 3;
	exchange(region, sizeof(region), (uint8_t[]){0x82, 3, 1, 1}, 4);
	exchange((uint8_t[]){0x81, 2, 1, 0x0c}, 4, (uint8_t[]){0x82, 2, 1, 0x0c}, 4);
	for (size_t i = 0; i < sizeof(image); i += 64) {
		read_memory_packet(image + i, 64);
#ifdef PROBE_TEST_LINKE_IMAGE
		if ((i + 64) % 4096 == 0 || i + 64 == sizeof(image)) {
			printk("LinkE simulated read %u/%u\n", (unsigned int)i + 64,
			       (unsigned int)sizeof(image));
		}
#endif
	}
	CHECK(rv_target_tail_intact(sizeof(image)));
	/* Old WCH hosts may still be writing the remainder of a 4 KiB
	 * burst when the last data page has already been acknowledged.
	 * Exercise simultaneous EP02 and EP82 at both bus speeds. */
	region[1] = 1;
	sys_put_be32(256, region + 7);
	exchange(region, sizeof(region), (uint8_t[]){0x82, 1, 1, 1}, 4);
	exchange((uint8_t[]){0x81, 2, 1, 7}, 4, (uint8_t[]){0x82, 2, 1, 7}, 4);
	for (size_t i = 0; i < 4096; i += 64) {
		bulk(0x02, image + i % 256, 64);
	}
	bulk(0x82, (uint8_t[]){0x41, 1, 1, 4}, 4);
	exchange((uint8_t[]){0x81, 2, 1, 8}, 4, (uint8_t[]){0x82, 2, 1, 8}, 4);
	CHECK(rv_target_tail_intact(sizeof(image)));
	printk("PASS WCH padded final burst on EP02 while EP82 status was queued\n");
	printk("PASS LinkE image %u bytes, %u pages, %d ACKs, padding, readback and unchanged "
	       "tail\n",
	       (unsigned int)sizeof(linke_image), (unsigned int)sizeof(image) / 256, acks);
}

static __maybe_unused void check_rv(void)
{
	uint8_t page[256];

	CHECK(!rv_target_attach());
	exchange((uint8_t[]){0x81, 0x0d, 1, 2}, 4,
		 (uint8_t[]){0x82, 0x0d, 5, 6, 0x30, 0x70, 5, 0x18}, 8);
	exchange((uint8_t[]){0x81, 8, 6, 0x11, 0, 0, 0, 0, 1}, 9,
		 (uint8_t[]){0x82, 8, 6, 0x11, 0, 0, 3, 0x82, 0}, 9);
	printk("PASS RVSWD attach, chip ID and DMI halted status\n");
#ifdef CONFIG_PROBE_MANAGEMENT
	hid_mode(1, 0, 4, 1);
	console_command("mode swd\r\n", "ERR busy\r\n");
	exchange((uint8_t[]){2, 1}, 2, (uint8_t[]){0xff}, 1);
	CHECK(atomic_get(&probe_ports[0].owner) == PORT_USB);
	printk("PASS active WCH session rejects DAP, HID and CDC takeover\n");
#endif
	exchange((uint8_t[]){0x81, 1, 8, 0x40, 0x02, 0x20, 0, 0, 0, 1, 0}, 11,
		 (uint8_t[]){0x82, 1, 1, 1}, 4);
	exchange((uint8_t[]){0x81, 2, 1, 4}, 4, (uint8_t[]){0x81, 0x55, 1, 1}, 4);
	exchange((uint8_t[]){0x81, 1, 8, 0, 0, 0, 0, 0, 0, 1, 0}, 11, (uint8_t[]){0x82, 1, 1, 1},
		 4);
	exchange((uint8_t[]){0x81, 2, 1, 5}, 4, (uint8_t[]){0x82, 2, 1, 5}, 4);
	for (int i = 0; i < 8; ++i) {
		bulk(0x02, (uint8_t[64]){0}, 64);
	}
	exchange((uint8_t[]){0x81, 2, 1, 7}, 4, (uint8_t[]){0x82, 2, 1, 7}, 4);
	exchange((uint8_t[]){0x81, 2, 1, 4}, 4, (uint8_t[]){0x82, 2, 1, 4}, 4);
	for (int i = 0; i < sizeof(page); ++i) {
		page[i] = i ^ 0xa5;
	}
	for (int i = 0; i < sizeof(page); i += 64) {
		bulk(0x02, page + i, 64);
	}
	bulk(0x82, (uint8_t[]){0x41, 1, 1, 4}, 4);
	exchange((uint8_t[]){0x81, 2, 1, 8}, 4, (uint8_t[]){0x82, 2, 1, 8}, 4);
	exchange((uint8_t[]){0x81, 3, 8, 0, 0, 0, 0, 0, 0, 1, 0}, 11, (uint8_t[]){0x82, 3, 1, 1},
		 4);
	exchange((uint8_t[]){0x81, 2, 1, 0x0c}, 4, (uint8_t[]){0x82, 2, 1, 0x0c}, 4);
	for (int i = 0; i < sizeof(page); i += 64) {
		read_memory_packet(page + i, 64);
	}
	/* Aborting a partial write must cancel EP2 OUT. The subsequent
	 * short, unaligned read must be able to use EP2 IN immediately.
	 */
	exchange((uint8_t[]){0x81, 2, 1, 2}, 4, (uint8_t[]){0x82, 2, 1, 2}, 4);
	bulk(0x02, (uint8_t[64]){0}, 64);
	exchange((uint8_t[]){0x81, 2, 1, 0x0c}, 4, (uint8_t[]){0x81, 0x55, 1, 1}, 4);
	exchange((uint8_t[]){0x81, 2, 1, 8}, 4, (uint8_t[]){0x81, 0x55, 1, 1}, 4);
	exchange((uint8_t[]){0x81, 3, 8, 0, 0, 0, 3, 0, 0, 0, 17}, 11, (uint8_t[]){0x82, 3, 1, 1},
		 4);
	exchange((uint8_t[]){0x81, 2, 1, 0x0c}, 4, (uint8_t[]){0x82, 2, 1, 0x0c}, 4);
	read_memory_packet(page + 3, 17);
	/* Cross the endpoint boundary. The second packet holds one word
	 * and three trailing bytes. No bytes outside the request are sent.
	 */
	exchange((uint8_t[]){0x81, 3, 8, 8, 0, 0, 1, 0, 0, 0, 71}, 11,
		 (uint8_t[]){0x82, 3, 1, 1}, 4);
	exchange((uint8_t[]){0x81, 2, 1, 0x0c}, 4, (uint8_t[]){0x82, 2, 1, 0x0c}, 4);
	read_memory_packet(page + 1, 64);
	read_memory_packet(page + 65, 7);
	printk("PASS WCH ReadMemory big-endian words across EP82 packets and short tail\n");
	printk("PASS aborted partial page, rejected overlap and unaligned read\n");
	exchange((uint8_t[]){0x81, 2, 1, 2}, 4, (uint8_t[]){0x82, 2, 1, 2}, 4);
	bulk(0x02, (uint8_t[64]){0}, 64);
	CHECK(!usbh_req_set_cfg(dev, 0));
	k_msleep(40);
	CHECK(atomic_get(&probe_ports[0].owner) == PORT_FREE);
	CHECK(!usbh_req_set_cfg(dev, 1));
	k_msleep(20);
	exchange((uint8_t[]){0x81, 0x0d, 1, 2}, 4,
		 (uint8_t[]){0x82, 0x0d, 5, 6, 0x30, 0x70, 5, 0x18}, 8);
	exchange((uint8_t[]){0x81, 0x0d, 1, 0xff}, 4, (uint8_t[]){0x82, 0x0d, 1, 0xff}, 4);
	CHECK(rv_target_restored());
	CHECK(atomic_get(&probe_ports[0].owner) == PORT_FREE);
	printk("PASS RVSWD page program, verify, ACK, readback and detach\n");

	/* WCH OpenOCD selects 02 0b for CH32V305FBP6. Exercise the actual
	 * load address, routine upload length and final short-block ACK.
	 */
	rv_target_linke();
	exchange((uint8_t[]){0x81, 0x0d, 1, 2}, 4,
		 (uint8_t[]){0x82, 0x0d, 5, 6, 0x30, 0x52, 5, 0x18}, 8);
	exchange((uint8_t[]){0x81, 2, 1, 6}, 4, (uint8_t[]){0x82, 2, 1, 6}, 4);
	exchange((uint8_t[]){0x81, 1, 8, 8, 1, 0xff, 0, 0, 0, 2, 0}, 11, (uint8_t[]){0x82, 1, 1, 1},
		 4);
	exchange((uint8_t[]){0x81, 2, 1, 0x0b}, 4, (uint8_t[]){0x81, 0x55, 1, 1}, 4);
	check_linke_image();
	exchange((uint8_t[]){0x81, 0x0d, 1, 0xff}, 4, (uint8_t[]){0x82, 0x0d, 1, 0xff}, 4);
	CHECK(rv_target_restored());
	printk("PASS CH32V305FB LinkE 128 KiB guard, WCH OpenOCD 02 0b and readback\n");
}
#endif

#ifdef CONFIG_PROBE_MANAGEMENT
#define CONSOLE_IF (1 + 2 * PROBE_UARTS)
#define HID_IF (CONSOLE_IF + 2)
#if defined(CONFIG_PROBE_FTDI) && DT_NODE_HAS_PROP(DT_NODELABEL(target_a), tdi_gpios)
#define TEST_VIVADO
#define ID_CAPS 31
#define ID_CAPS_TEXT "1f"
#elif defined(CONFIG_PROBE_LINK_IDENTITIES)
#define ID_CAPS 15
#define ID_CAPS_TEXT "0f"
#else
#define ID_CAPS 9
#define ID_CAPS_TEXT "09"
#endif
#if DT_NODE_HAS_PROP(DT_NODELABEL(target_a), tdi_gpios)
#define MODE_CAPS 0x1f
#define CAPS_TEXT "1f"
#else
#define MODE_CAPS 0x1b
#define CAPS_TEXT "1b"
#endif
static uint8_t console_rx, console_tx;

static void console_command(const char *input, const char *answer)
{
	bulk(console_rx, (const uint8_t *)input, strlen(input));
	k_msleep(10);
	if (answer) {
		size_t got = 0, len = strlen(answer);

		for (int i = 0; got < len && i < len + 2; i++) {
			got += packet(console_tx, (const uint8_t *)answer + got, len - got);
		}
		CHECK(got == len);
	}
}

static void hid_mode(uint8_t set, uint8_t current, uint8_t active, uint8_t result)
{
	static uint8_t seq;
	struct net_buf *buf = usbh_xfer_buf_alloc(dev, 64);

	CHECK(buf);
	if (set != 0xff) {
		uint8_t wire[16] = {1, 'M', 'P', 1, 1, set, ++seq};

		net_buf_add_mem(buf, wire, sizeof(wire));
		CHECK(!usbh_req_setup(dev, 0x21, 9, 0x0301, HID_IF, sizeof(wire), buf));
		net_buf_reset(buf);
	}
	CHECK(!usbh_req_setup(dev, 0xa1, 1, 0x0301, HID_IF, 16, buf));
	uint8_t expected[16] = {1, 'M', 'P', 1, current, active, result, seq, MODE_CAPS};

	CHECK(buf->len == sizeof(expected));
	CHECK(!memcmp(buf->data, expected, sizeof(expected)));
	usbh_xfer_buf_free(dev, buf);
}

static void check_management(void)
{
	struct usb_if_descriptor *hid = (void *)dev->ifaces[HID_IF].dhp;
	struct usb_if_descriptor *data = (void *)dev->ifaces[CONSOLE_IF + 1].dhp;
	struct net_buf *buf = usbh_xfer_buf_alloc(dev, 128);
	const uint8_t *next_ep = (const uint8_t *)data + data->bLength;

	CHECK(buf && data->bInterfaceClass == 10 && data->bNumEndpoints == 2);
	CHECK(dev->ep_in[2].desc && dev->ep_out[2].desc);
	CHECK(dev->ep_out[2].desc->wMaxPacketSize == dev->ep_out[1].desc->wMaxPacketSize);
	CHECK(hid->bInterfaceClass == 3 && hid->bInterfaceSubClass == 0 && hid->bNumEndpoints == 1);
	CHECK(!usbh_req_setup(dev, 0x81, 6, 0x2200, HID_IF, 128, buf));
	CHECK(buf->len >= 20 && !memcmp(buf->data, (uint8_t[]){6, 0x31, 0xff, 9, 1}, 5));
	CHECK(buf->data[buf->len - 3] == 0xb1);
	usbh_xfer_buf_free(dev, buf);
	for (int i = 0; i < 2; i++) {
		const struct usb_ep_descriptor *ep = (const void *)next_ep;

		if (ep->bEndpointAddress & 0x80) {
			console_tx = ep->bEndpointAddress;
		} else {
			console_rx = ep->bEndpointAddress;
		}
		next_ep += ep->bLength;
	}
	CHECK(console_rx && console_tx);
	CHECK(!usbh_req_setup(dev, 0x21, 0x22, 1, CONSOLE_IF, 0, NULL));
	CHECK(dev->dev_desc.idProduct == (PROBE_UARTS ? 0x0206 : 0x0207));
	console_command("sta", NULL);
	console_command("tus\r\n", "OK mode=openocd active=idle caps=" CAPS_TEXT "\r\n");
	console_command("mode swX\bd\r\nmode\n", "OK mode=swd\r\nOK mode=swd active=idle caps=" CAPS_TEXT "\r\n");
	console_command("mode wc", NULL);
	CHECK(!usbh_req_set_cfg(dev, 0));
	k_msleep(40);
	CHECK(!usbh_req_set_cfg(dev, 1));
	k_msleep(20);
	CHECK(!usbh_req_setup(dev, 0x21, 0x22, 1, CONSOLE_IF, 0, NULL));
	console_command("h\n", "ERR command (try help)\r\n");
	console_command("status\n", "OK mode=swd active=idle caps=" CAPS_TEXT "\r\n");
	printk("PASS CDC fragmented and combined lines, editing, USB reconfiguration and mode retention\n");
	console_command("mode swd\r", "OK mode=swd\r\n");
	hid_mode(0xff, 1, 0, 0);
	exchange((uint8_t[]){2, 2}, 2, (uint8_t[]){2, 0}, 2);
	exchange((uint8_t[]){2, 1}, 2, (uint8_t[]){2, 1}, 2);
	hid_mode(4, 1, 1, 1);
	console_command("mode wch\n", "ERR busy\r\n");
	exchange((uint8_t[]){0x81, 0x0d, 1, 2}, 4, (uint8_t[]){0x81, 0x55, 1, 1}, 4);
	exchange((uint8_t[]){3}, 1, (uint8_t[]){3, 0}, 2);
#if DT_NODE_HAS_PROP(DT_NODELABEL(target_a), tdi_gpios)
	hid_mode(2, 2, 0, 0);
	console_command("status\n", "OK mode=jtag active=idle caps=" CAPS_TEXT "\r\n");
	exchange((uint8_t[]){2, 1}, 2, (uint8_t[]){2, 0}, 2);
	exchange((uint8_t[]){2, 2}, 2, (uint8_t[]){2, 2}, 2);
	exchange((uint8_t[]){0x80, 'M', 'P', 1}, 4, (uint8_t[]){0xff}, 1);
	exchange((uint8_t[]){3}, 1, (uint8_t[]){3, 0}, 2);
	hid_mode(99, 2, 0, 2);
#else
	hid_mode(2, 1, 0, 2);
	console_command("mode jtag\n", "ERR unsupported\r\n");
	printk("PASS two-wire CDC and HID reject unavailable JTAG without changing SWD\n");
#endif
	buf = usbh_xfer_buf_alloc(dev, 64);
	CHECK(buf);
	uint8_t bad[16] = {1, 'M', 'P', 1, 1, 1, 99, 1};

	net_buf_add_mem(buf, bad, sizeof(bad));
	CHECK(usbh_req_setup(dev, 0x21, 9, 0x0301, HID_IF, sizeof(bad), buf) != 0);
	usbh_xfer_buf_free(dev, buf);
	hid_mode(0xff, port_has_jtag(&probe_ports[0]) ? 2 : 1, 0, 2);
	printk("PASS invalid HID reserved fields stalled, subsequent GET_REPORT unchanged\n");
	hid_mode(4, 4, 0, 0);
	exchange((uint8_t[]){2, 1}, 2, (uint8_t[]){0xff}, 1);
	exchange((uint8_t[]){0x81, 0x0d, 1, 1}, 4, (uint8_t[]){0x82, 0x0d, 4, 2, 12, 1, 0}, 7);
	console_command("xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxmode swd\n",
			"ERR command (try help)\r\n");
	console_command("mode openocd\r\n", "OK mode=openocd\r\n");
	hid_mode(0, 0, 0, 0);
	/* An absent RVSWD target must never enumerate as a successful TAP. */
	exchange((uint8_t[]){2, 2}, 2, (uint8_t[]){2, 2}, 2);
	CHECK(probe_ports[0].mode == PORT_OFF);
	exchange((uint8_t[]){0x80, 'M', 'P', 1}, 4, (uint8_t[]){0xff}, 1);
	CHECK(atomic_get(&probe_ports[0].owner) == PORT_FREE);
#ifdef CONFIG_PROBE_CDC
	uint8_t scratch[16];

	CHECK(!uart_emul_get_tx_data(test_uarts[0], scratch, sizeof(scratch)));
	printk("PASS console and HID Feature SET/GET, independent UART, SWD/JTAG locks, busy, WCH and missing target\n");
#else
	printk("PASS console and HID without a target UART, busy, WCH and missing target\n");
#endif
}

#ifndef CONFIG_PROBE_TEST_RV_DTM
static void hid_identity(uint8_t set, uint8_t current, uint8_t next, uint8_t result)
{
	static uint8_t seq;
	uint8_t iface_num = current == IDENTITY_VIVADO ? 2 : HID_IF;
	struct net_buf *buf = usbh_xfer_buf_alloc(dev, 64);

	CHECK(buf);
	if (set != 0xff) {
		uint8_t wire[16] = {2, 'M', 'P', 1, 1, set, ++seq};

		net_buf_add_mem(buf, wire, sizeof(wire));
		CHECK(!usbh_req_setup(dev, 0x21, 9, 0x0302, iface_num, sizeof(wire), buf));
		net_buf_reset(buf);
	}
	CHECK(!usbh_req_setup(dev, 0xa1, 1, 0x0302, iface_num, 16, buf));
	uint8_t expected[16] = {2, 'M', 'P', 1, current, next, result, seq, ID_CAPS};

	CHECK(buf->len == sizeof(expected));
	CHECK(!memcmp(buf->data, expected, sizeof(expected)));
	usbh_xfer_buf_free(dev, buf);
}

static void reconnect(void)
{
	/* Wait through the actual disconnect before looking for a new device.
	 * Do not dereference a device after the stack has freed its address. */
	dev = NULL;
	k_msleep(500);
	CHECK(!usbh_device_get_any(&host));
	k_msleep(250);
	for (int i = 0; i < 100; ++i) {
		k_msleep(20);
		dev = usbh_device_get_any(&host);
		if (dev && dev->state == USB_STATE_CONFIGURED) {
			break;
		}
	}
	CHECK(dev && dev->state == USB_STATE_CONFIGURED);
}

static void reenumerate(enum probe_identity id)
{
	bool rv = id == IDENTITY_RV, arm = id == IDENTITY_DAP;
	uint16_t vid = rv || arm ? 0x1a86 : CONFIG_PROBE_VID;
	uint16_t pid = rv ? 0x8010 : arm ? 0x8012 : CONFIG_PROBE_PID;

	reconnect();
	CHECK(dev->dev_desc.idVendor == vid && dev->dev_desc.idProduct == pid);
	CHECK(((struct usb_cfg_descriptor *)dev->cfg_desc)->bNumInterfaces == (PROBE_UARTS ? 6 : 4));
	struct usb_if_descriptor *iface = (void *)dev->ifaces[0].dhp;
	struct usb_ep_descriptor *ep = (void *)((uint8_t *)iface + iface->bLength);
	struct net_buf *buf = usbh_xfer_buf_alloc(dev, 255);

	CHECK(buf && iface->bNumEndpoints == 4 && iface->bInterfaceClass == 0xff);
	CHECK(iface->bInterfaceSubClass == (rv ? 0x80 : 0));
	CHECK(iface->bInterfaceProtocol == (rv ? 0x55 : 0));
	CHECK((iface->iInterface == 0) == rv);
	CHECK(ep[0].bEndpointAddress == (rv ? 0x82 : 1));
	CHECK(ep[1].bEndpointAddress == (rv ? 2 : 0x81));
	CHECK(ep[2].bEndpointAddress == (rv ? 0x81 : 2));
	CHECK(ep[3].bEndpointAddress == (rv ? 1 : arm ? 0x83 : 0x82));
	CHECK(dev->ep_in[arm ? 3 : 2].desc->bmAttributes == USB_EP_TYPE_BULK);
	CHECK(dev->ep_in[arm ? 2 : 3].desc->bmAttributes == USB_EP_TYPE_INTERRUPT);
	CHECK((usbh_req_desc(dev, USB_DESC_BOS, 0, 0, 255, buf) != 0) == rv);
	net_buf_reset(buf);
	CHECK((usbh_req_setup(dev, 0xc0, 0x21, 0, 7, 255, buf) != 0) == rv);
	if (!rv) {
		CHECK(buf->len == 170 && !memcmp(buf->data + 22, "WINUSB", 6));
	}
	usbh_xfer_buf_free(dev, buf);
	CHECK(!usbh_req_setup(dev, 0x21, 0x22, 1, CONSOLE_IF, 0, NULL));
	CHECK(atomic_get(&probe_ports[0].owner) == PORT_FREE);
	printk("PASS USB re-enumerated %04x:%04x identity=%d\n", vid, pid, id);
}

#ifdef CONFIG_PROBE_LINK_IDENTITIES
/* WCH-LinkUserManual V2.8, Table 3. Check both data directions after the
 * endpoint remapping, and ensure the console's own line coding stays put.
 */
static void check_link_vcp(void)
{
	static const uint32_t rates[] = {
		1200, 2400, 4800, 9600, 14400, 19200, 38400, 57600,
		115200, 230400, 460800, 921600,
	};
	struct net_buf *buf = usbh_xfer_buf_alloc(dev, 64);

	CHECK(buf);
	for (int i = 0; i < ARRAY_SIZE(rates); ++i) {
		check_cdc(buf, 0, rates[i]);
		net_buf_reset(buf);
		CHECK(!usbh_req_setup(dev, 0xa1, 0x21, 0, CONSOLE_IF, 7, buf));
		CHECK(buf->len == 7 && sys_get_le32(buf->data) == 115200);
	}
	usbh_xfer_buf_free(dev, buf);
	printk("PASS LinkE VCP %04x:%04x, 12 baud rates, binary TX/RX and isolated console\n",
	       dev->dev_desc.idVendor, dev->dev_desc.idProduct);
}
#endif

#ifdef TEST_VIVADO
#include "vivado_usb.h"
#ifdef CONFIG_PROBE_TEST_FTDI_USB
#include "ftdi_sim.h"
#endif
#endif

static __maybe_unused void check_identities(void)
{
	hid_identity(0xff, 0, 0, 0);
	hid_identity(99, 0, 0, 2);
	exchange((uint8_t[]){2, 1}, 2, (uint8_t[]){2, 1}, 2);
	hid_identity(3, 0, 0, 1);
	console_command("usb maintenance\n", "ERR busy\r\n");
	exchange((uint8_t[]){3}, 1, (uint8_t[]){3, 0}, 2);
#ifdef CONFIG_PROBE_LINK_IDENTITIES
	check_link_vcp();
	console_command("usb\n", "OK usb=multi next=multi caps=" ID_CAPS_TEXT "\r\n");
	hid_identity(1, 0, 1, 0);
	exchange((uint8_t[]){2, 1}, 2, (uint8_t[]){0xff}, 1);
	reenumerate(IDENTITY_RV);
	check_link_vcp();
	hid_identity(0xff, 1, 1, 0);
	console_command("usb\n", "OK usb=wch-native next=wch-native caps=" ID_CAPS_TEXT "\r\n");
	console_command("mode swd\n", "ERR unsupported\r\n");
	exchange((uint8_t[]){0x81, 0x0d, 1, 1}, 4, (uint8_t[]){0x82, 13, 4, 2, 22, 18, 0}, 7);
	exchange((uint8_t[]){0x81, 0xff, 1, 0x52}, 4, (uint8_t[]){0x82, 0x81, 1, 0xff}, 4);
	exchange((uint8_t[]){0x81, 0x0a, 1, 1}, 4, (uint8_t[]){0x82, 0x81, 1, 0xff}, 4);
	exchange((uint8_t[]){0x81, 2, 1, 0x99}, 4, (uint8_t[]){0x82, 0x81, 1, 0xff}, 4);
	exchange((uint8_t[]){0x81, 1, 1, 2}, 4, (uint8_t[]){0x82, 0x81, 1, 0xff}, 4);
	exchange((uint8_t[]){0x81, 13, 1, 0x17}, 4, (uint8_t[]){0x81, 0x55, 1, 1}, 4);
	CHECK(atomic_get(&probe_ports[0].owner) == PORT_FREE);
	exchange((uint8_t[]){0x81, 13, 1, 2}, 4,
		 (uint8_t[]){0x82, 13, 5, 6, 0x30, 0x52, 5, 0x18}, 8);
	hid_identity(2, 1, 1, 1);
	exchange((uint8_t[]){0x81, 13, 1, 0x17}, 4, (uint8_t[]){0x82, 13, 1, 0}, 4);
	exchange((uint8_t[]){0x81, 13, 1, 4}, 4, (uint8_t[]){0x82, 13, 1, 0}, 4);
#ifdef CONFIG_PROBE_CDC
	extern void rv_target_print(uint32_t lo, uint32_t hi);
	extern uint32_t rv_target_mailbox(void);

	CHECK(!usbh_req_setup(dev, 0x21, 0x22, 1, 1, 0, NULL));
	exchange((uint8_t[]){0x81, 13, 2, 0xee, 0}, 5, (uint8_t[]){0x82, 13, 1, 0}, 4);
	CHECK(rv_target_restored());
	rv_target_print(0x43424107, 0x47464544);
	bulk(0x84, (const uint8_t *)"ABCDEFG", 7);
	CHECK(rv_target_mailbox() == 0);
	rv_target_print(0x00005a85, 0);
	bulk(0x84, (const uint8_t *)"Z", 1);
	CHECK(rv_target_mailbox() == 0);
	rv_target_print(0xdeadbeef, 0);
	k_msleep(10);
	CHECK(rv_target_mailbox() == 0xdeadbeef);
	exchange((uint8_t[]){0x81, 13, 2, 0xee, 1}, 5, (uint8_t[]){0x82, 13, 1, 0}, 4);
	rv_target_print(0x00005801, 0);
	k_msleep(10);
	CHECK(rv_target_mailbox() == 0x5801);
	printk("PASS WCH EVT and ch32fun SDI print to target VCP, invalid mailbox and disable\n");
#endif
	exchange((uint8_t[]){0x81, 13, 1, 0xff}, 4, (uint8_t[]){0x82, 13, 1, 0xff}, 4);
	bulk(1, (uint8_t[]){0x81, 0xff, 1, 'A'}, 4);
	reenumerate(IDENTITY_DAP);
	check_link_vcp();
	console_command("usb\n", "OK usb=linkdap next=linkdap caps=" ID_CAPS_TEXT "\r\n");
	console_command("mode rvswd\n", "ERR unsupported\r\n");
	bulk(2, (uint8_t[]){0x81, 13, 1, 1}, 4);
	bulk(0x83, (uint8_t[]){0x82, 13, 4, 2, 22, 18, 1}, 7);
	exchange((uint8_t[]){0, 0xf0}, 2, (uint8_t[]){0, 1, 3}, 3);
	exchange((uint8_t[]){2, 2}, 2, (uint8_t[]){2, 2}, 2);
	exchange((uint8_t[]){0x80, 'M', 'P', 1}, 4, (uint8_t[]){0xff}, 1);
	exchange((uint8_t[]){3}, 1, (uint8_t[]){3, 0}, 2);
	bulk(2, (uint8_t[]){0x81, 0xff, 1, 'R'}, 4);
	reenumerate(IDENTITY_RV);
	console_command("usb maintenance\r", "OK next=maintenance\r\n");
#else
	hid_identity(1, 0, 0, 2);
	console_command("usb linkdap\n", "ERR unsupported\r\n");
	console_command("usb maintenance\n", "OK next=maintenance\r\n");
#endif
	reenumerate(IDENTITY_MAINTENANCE);
	exchange((uint8_t[]){2, 1}, 2, (uint8_t[]){0xff}, 1);
	exchange((uint8_t[]){0x81, 13, 1, 2}, 4, (uint8_t[]){0xff}, 1);
	CHECK(atomic_get(&probe_ports[0].owner) == PORT_FREE);
	hid_identity(0, 3, 0, 0);
	reenumerate(IDENTITY_MULTI);
	hid_identity(0xff, 0, 0, 0);
	console_command("status\n", "OK mode=openocd active=idle caps=" CAPS_TEXT "\r\n");
	exchange((uint8_t[]){0, 0xf0}, 2, (uint8_t[]){0, 1, 3}, 3);
	printk("PASS USB identity loop, ownership, control ports and maintenance\n");
#ifdef TEST_VIVADO
	check_vivado();
#endif
}

static __maybe_unused void check_rv_bridge(void)
{
	hid_mode(3, 3, 0, 0);
	exchange((uint8_t[]){2, 2}, 2, (uint8_t[]){2, 2}, 2);
	console_command("status\n", "OK mode=rvswd active=rvswd caps=" CAPS_TEXT "\r\n");
	exchange((uint8_t[]){0x80, 'M', 'P', 1}, 4, (uint8_t[]){0x80, 0x18, 5, 0x52, 0x30}, 5);
	exchange((uint8_t[]){0x15, 2, 5, 5}, 4, (uint8_t[]){0x15, 0xff}, 2);
	exchange((uint8_t[]){0x15, 1, 4}, 3, (uint8_t[]){0x15, 0xff}, 2);
	exchange((uint8_t[]){0x15, 1, 5}, 3, (uint8_t[]){0x15, 0}, 2);
	exchange((uint8_t[]){0x16, 0}, 2, (uint8_t[]){0x16, 0, 0x01, 0x00, 0x50, 0x4d}, 6);
	hid_mode(0, 3, 3, 1);
	exchange((uint8_t[]){3}, 1, (uint8_t[]){3, 0}, 2);
	hid_mode(0, 0, 0, 0);
	exchange((uint8_t[]){2, 2}, 2, (uint8_t[]){2, 2}, 2);
	exchange((uint8_t[]){0x80, 'M', 'P', 1}, 4, (uint8_t[]){0x80, 0x18, 5, 0x52, 0x30}, 5);
	exchange((uint8_t[]){3}, 1, (uint8_t[]){3, 0}, 2);
	CHECK(rv_target_restored());
	printk("PASS OpenOCD to WCH DTM and forced two-wire mode on the same USB device\n");
}
#endif
#endif

#if defined(CONFIG_PROBE_TEST_RV_DTM) || defined(CONFIG_PROBE_TEST_LINK_USB)
/* Test host only. OpenOCD's TCP framing transports the payload across the
 * process boundary. Every DAP command must then traverse the Zephyr virtual
 * host and device endpoints. There is no probe TCP service in this test.
 */
static bool read_exact(int fd, uint8_t *dst, size_t size)
{
	while (size) {
		ssize_t n = zsock_recv(fd, dst, size, ZSOCK_MSG_DONTWAIT);

		if (n < 0 && errno == EAGAIN) {
			k_msleep(1);
			continue;
		}
		if (n <= 0) {
			return false;
		}
		dst += n;
		size -= n;
	}
	return true;
}

static size_t control_transfer(uint8_t *data, size_t size)
{
	struct net_buf *buf = usbh_xfer_buf_alloc(dev, 64);
	uint16_t report = 0x0300 | data[0];

	CHECK(buf && (data[0] == 1 || data[0] == 2 ||
		      (IS_ENABLED(CONFIG_PROBE_WCH_SWIO) && data[0] == 3)));
	if (size == 16) {
		net_buf_add_mem(buf, data, size);
		CHECK(!usbh_req_setup(dev, 0x21, 9, report, HID_IF, size, buf));
		size = 0;
	} else {
		CHECK(size == 1);
		CHECK(!usbh_req_setup(dev, 0xa1, 1, report, HID_IF, 16, buf));
		CHECK(buf->len == 16);
		size = buf->len;
		memcpy(data, buf->data, size);
	}
	usbh_xfer_buf_free(dev, buf);
	return size;
}

#ifdef CONFIG_PROBE_TEST_LINK_USB
static atomic_t power_rails;

void probe_link_power(bool five_volts, bool enable)
{
	atomic_set_bit_to(&power_rails, five_volts ? 1 : 0, enable);
	printk("Simulated LinkE outputs 3v3=%u 5v=%u\n", (uint32_t)atomic_test_bit(&power_rails, 0),
	       (uint32_t)atomic_test_bit(&power_rails, 1));
}
#endif

static void virtual_debug(void)
{
	extern int rv_target_attach(void);
	struct net_sockaddr_in addr = {.sin_family = NET_AF_INET, .sin_port = net_htons(4441)};
	int listener = zsock_socket(NET_AF_INET, NET_SOCK_STREAM, NET_IPPROTO_TCP);
	int one = 1;

#ifdef CONFIG_PROBE_TEST_LINK_USB
	extern void rv_target_utility(uint32_t chip);
	extern void rv_target_signature(uint32_t id, uint16_t kib);
	extern void rv_target_change(uint32_t chip, bool protect, uint16_t kib);
	extern uint32_t rv_target_state(bool inject);
	extern int rv_target_select(bool arm);
	extern void arm_target_init(uint32_t id, bool protect, bool jtag);
	extern uint32_t arm_target_state(void);
	extern bool arm_target_sample(uint32_t offset, uint8_t *out, size_t len);
	extern bool rv_target_sample(uint32_t offset, uint8_t *out, size_t len);

#ifdef CONFIG_PROBE_WCH_SWIO
	CHECK(!rv_target_attach());
	rv_target_utility(0x00300500);
#else
	rv_target_utility(0x30300514);
#endif
	arm_target_init(0x20004102, false, false);
	console_command("usb wch-native\n", "OK next=wch-native\r\n");
	reenumerate(IDENTITY_RV);
#else
	CHECK(!rv_target_attach());
#endif
	CHECK(listener >= 0);
	CHECK(zsock_inet_pton(NET_AF_INET, "127.0.0.1", &addr.sin_addr) == 1);
	CHECK(!zsock_setsockopt(listener, ZSOCK_SOL_SOCKET, ZSOCK_SO_REUSEADDR, &one, sizeof(one)));
	CHECK(!zsock_bind(listener, (struct net_sockaddr *)&addr, sizeof(addr)));
	CHECK(!zsock_listen(listener, 1));
	printk("Virtual USB host on 127.0.0.1:4441\n");
	for (;;) {
		int fd = zsock_accept(listener, NULL, NULL);
		uint8_t frame[8 + 512];
		uint8_t *data = frame + 8;

		CHECK(fd >= 0);
		while (read_exact(fd, frame, 8)) {
			size_t n = sys_get_le16(frame + 4);

			CHECK(n && n <= 512 && frame[6] == 1 && frame[7] == 0);
			CHECK(read_exact(fd, data, n));
			if (!memcmp(frame, "HID", 4)) {
				n = control_transfer(data, n);
			} else if (!memcmp(frame, "CDC", 4)) {
				CHECK(n < 64 && data[n - 1] == '\n');
				bulk(console_rx, data, n);
				n = 0;
				while (!n || data[n - 1] != '\n') {
					CHECK(n < 128);
					n += transfer(console_tx, NULL, 512 - n, data + n);
				}
#ifdef CONFIG_PROBE_TEST_LINK_USB
			} else if (!memcmp(frame, "ENUM", 4)) {
				/* Close a virtual control handle. Observe a requested detach
				 * before the host tries opening the same probe again. */
				enum probe_identity from = management_identity();
				enum probe_identity to = management_requested();

				if (from != to) {
					reenumerate(to);
					if (from == IDENTITY_DAP || to == IDENTITY_DAP) {
						CHECK(!rv_target_select(to == IDENTITY_DAP));
					}
				}
				n = 0;
			} else if (!memcmp(frame, "DESC", 4)) {
				/* Enumerated descriptors, not a second copy of the device tables. */
				n = sizeof(dev->dev_desc);
				memcpy(data, &dev->dev_desc, n);
			} else if (!memcmp(frame, "CONF", 4)) {
				struct usb_cfg_descriptor *cfg = (void *)dev->cfg_desc;

				n = sys_le16_to_cpu(cfg->wTotalLength);
				CHECK(n >= sizeof(*cfg) && n <= sizeof(frame) - 8);
				memcpy(data, cfg, n);
			} else if (!memcmp(frame, "STR", 3)) {
				struct net_buf *buf = usbh_xfer_buf_alloc(dev, 255);

				CHECK(buf);
				int err = usbh_req_desc(dev, USB_DESC_STRING, frame[3],
							frame[3] ? 0x0409 : 0, 255, buf);

				n = err ? 0 : buf->len;
				memcpy(data, buf->data, n);
				usbh_xfer_buf_free(dev, buf);
			} else if (!memcmp(frame, "CHIP", 4) || !memcmp(frame, "JTAP", 4)) {
				CHECK((n == 4 || n == 5) && atomic_get(&probe_ports[0].owner) == PORT_FREE);
				/* The multi identity can connect to either kind of target. */
				CHECK(!rv_target_select(true));
				arm_target_init(sys_get_le32(data), n == 5 && data[4], frame[0] == 'J');
				n = 0;
			} else if (!memcmp(frame, "ARMS", 4)) {
				sys_put_le32(arm_target_state(), data);
				n = 4;
			} else if (!memcmp(frame, "WAIT", 4)) {
				/* Advance the simulation past the stalled transfer deadline. */
				k_msleep(data[0] ? 10100 : 5100);
				n = 0;
#ifdef CONFIG_PROBE_WCH_SWIO
			} else if (!memcmp(frame, "SWIO", 4)) {
				extern void swio_model_fault(uint8_t fault);
				extern uint32_t swio_model_count(void);
				gpio_flags_t flags;

				CHECK(n == 1 && data[0] <= 4);
				CHECK(!gpio_emul_flags_get_dt(&probe_ports[0].pins->clk, &flags));
				CHECK(!(flags & GPIO_OUTPUT));
				swio_model_fault(data[0]);
				sys_put_le32(swio_model_count(), data);
				n = 4;
#endif
			} else if (!memcmp(frame, "RVST", 4)) {
				CHECK(n == 1 && data[0] <= 1);
				sys_put_le32(rv_target_state(data[0]), data);
				n = 4;
			} else if (!memcmp(frame, "RVCH", 4)) {
				CHECK(n == 7 && data[4] <= 1 &&
				      atomic_get(&probe_ports[0].owner) == PORT_USB);
				rv_target_change(sys_get_le32(data), data[4], sys_get_le16(data + 5));
				n = 0;
			} else if (!memcmp(frame, "RVCP", 4)) {
				CHECK((n == 4 || n == 5 || n == 11) &&
				      atomic_get(&probe_ports[0].owner) == PORT_FREE);
				CHECK(!rv_target_select(false));
				rv_target_utility(sys_get_le32(data));
				rv_target_protect(n >= 5 && data[4]);
				if (n == 11) {
					rv_target_signature(sys_get_le32(data + 5), sys_get_le16(data + 9));
				}
				n = 0;
			} else if (!memcmp(frame, "PWR?", 4)) {
				data[0] = atomic_get(&power_rails);
				n = 1;
			} else if (!memcmp(frame, "ARM", 4)) {
				CHECK(n == 6);
				n = sys_get_le16(data + 4);
				CHECK(n && n <= 512 && arm_target_sample(sys_get_le32(data), data, n));
			} else if (!memcmp(frame, "MEM", 4)) {
				/* Independent postcondition check below the emulated DM. */
				CHECK(n == 6);
				n = sys_get_le16(data + 4);
				CHECK(n && n <= 512 && rv_target_sample(sys_get_le32(data), data, n));
			} else if (!memcmp(frame, "POL", 3)) {
				uint8_t ep = frame[3];
				uint16_t ms = sys_get_le16(data);

				CHECK(n == 2 && ms && ms <= 2000);
				CHECK(ep >= 0x81 && ep <= 0x83 && dev->ep_in[ep & 15].desc);
				n = transfer_wait(ep, NULL, 512, data, ms);
			} else if (!memcmp(frame, "USB", 3)) {
				uint8_t ep = frame[3];

				CHECK(ep == 1 || ep == 2 || ep == 0x81 || ep == 0x82 || ep == 0x83);
				if (ep & 0x80) {
					n = transfer(ep, NULL, 512, data);
				} else {
					CHECK(n <= 64);
					bulk(ep, data, n);
					if (n == 4 && data[0] == 0x81 && data[1] == 0xff &&
					    data[2] == 1 && ((ep == 1 && data[3] == 'A') ||
							     (ep == 2 && data[3] == 'R'))) {
						k_msleep(5);
						if (management_requested() != management_identity()) {
							reenumerate(management_requested());
							CHECK(!rv_target_select(data[3] == 'A'));
						}
					}
					n = 0;
				}
#endif
			} else {
				CHECK(!memcmp(frame, "DAP", 4));
				bulk(0x01, data, n);
				n = transfer(0x81, NULL, 512, data);
			}
			sys_put_le16(n, frame + 4);
			frame[6] = 2;
			CHECK(zsock_send(fd, frame, n + 8, 0) == n + 8);
		}
		CHECK(!zsock_close(fd));
	}
}
#endif

static void run(void *a, void *b, void *c)
{
	ARG_UNUSED(a);
	ARG_UNUSED(b);
	ARG_UNUSED(c);
	for (int i = 0; i < 100; ++i) {
		k_msleep(20);
		dev = usbh_device_get_any(&host);
		if (dev && dev->state == USB_STATE_CONFIGURED) {
			break;
		}
	}
	CHECK(dev && dev->state == USB_STATE_CONFIGURED);
#ifdef CONFIG_PROBE_LINK_BOOT_RV
	/* Exercise the application's cold start, before any management request. */
	CHECK(dev->dev_desc.idVendor == 0x1a86 && dev->dev_desc.idProduct == 0x8010);
	CHECK(dev->dev_desc.bcdUSB == 0x0110);
	CHECK(dev->ifaces[0].dhp && dev->ifaces[HID_IF].dhp);
	CHECK(((struct usb_if_descriptor *)dev->ifaces[0].dhp)->bInterfaceSubClass == 0x80);
	exchange((uint8_t[]){0x81, 13, 1, 1}, 4, (uint8_t[]){0x82, 13, 4, 2, 22, 18, 0}, 7);
	hid_identity(0xff, 1, 1, 0);
	hid_identity(0, 1, 0, 0);
	reenumerate(IDENTITY_MULTI);
	printk("PASS native RV cold start, passive query and HID recovery to multi\n");
#endif
	CHECK(dev->dev_desc.idVendor == CONFIG_PROBE_VID);
	CHECK(dev->dev_desc.idProduct == CONFIG_PROBE_PID);
	CHECK(dev->ifaces[0].dhp);
	struct usb_if_descriptor *iface = (void *)dev->ifaces[0].dhp;
	struct usb_cfg_descriptor *cfg = dev->cfg_desc;

	CHECK(iface->bInterfaceClass == USB_BCC_VENDOR);
	CHECK(iface->bNumEndpoints == (IS_ENABLED(CONFIG_PROBE_WCH_ENGINE) ? 4 : 2));
	CHECK(cfg->bNumInterfaces == (IS_ENABLED(CONFIG_PROBE_CDC) ? 1 + 2 * PROBE_UARTS : 1) +
				     (IS_ENABLED(CONFIG_PROBE_MANAGEMENT) ? 3 : 0));
	CHECK(dev->ep_in[1].desc && dev->ep_out[1].desc);
	uint16_t mps = dev->ep_in[1].desc->wMaxPacketSize;

	CHECK(mps == (DT_ENUM_IDX(DT_NODELABEL(zephyr_udc0), maximum_speed) == 2 ? 512 : 64));
	printk("PASS enumerated %04x:%04x, %u interfaces, MPS %u\n", dev->dev_desc.idVendor,
	       dev->dev_desc.idProduct, cfg->bNumInterfaces, mps);
	struct net_buf *buf = usbh_xfer_buf_alloc(dev, 255);

	CHECK(buf);
	CHECK(!usbh_req_desc(dev, USB_DESC_BOS, 0, 0, 255, buf));
	CHECK(buf->len >= 5 && buf->data[4] == 2);
	net_buf_reset(buf);
	CHECK(!usbh_req_setup(dev, 0xc0, 0x21, 0, 7, 255, buf));
	CHECK(buf->len == sys_get_le16(buf->data + 8));
#if defined(CONFIG_PROBE_CDC) || defined(CONFIG_PROBE_MANAGEMENT)
	CHECK(buf->len == 170 && buf->data[14] == 0);
	CHECK(!memcmp(buf->data + 22, "WINUSB", 6));
	net_buf_reset(buf);
	CHECK(!usbh_req_setup(dev, 0xa1, 0x21, 0, 1, 7, buf));
	CHECK(buf->len == 7 && sys_get_le32(buf->data) == 115200);
#ifdef CONFIG_PROBE_CDC
	for (int i = 0; i < ARRAY_SIZE(test_uarts); ++i) {
		check_cdc(buf, i, 115200);
		check_cdc(buf, i, 921600);
	}
#endif
#else
	CHECK(buf->len == 162 && !memcmp(buf->data + 14, "WINUSB", 6));
#endif
	usbh_xfer_buf_free(dev, buf);
	printk("PASS BOS, MS OS 2.0 and interface descriptors\n");
#if DT_NODE_HAS_PROP(DT_NODELABEL(target_a), vref_good_gpios)
	check_vref();
#endif
	for (int i = 0; i < 2; ++i) {
#ifdef CONFIG_PROBE_USB_DAP
		exchange((uint8_t[]){0, 0xff}, 2, (uint8_t[]){0, 2, mps & 0xff, mps >> 8}, 4);
#if !DT_NODE_HAS_PROP(DT_NODELABEL(target_a), tdi_gpios)
		CHECK(PROBE_PORTS == 1 && PROBE_UARTS == 0);
		CHECK(!probe_ports[0].pins->reset.port && !port_has_jtag(&probe_ports[0]));
#ifdef CONFIG_PROBE_RVSWD_DTM
		/* A virtual TAP may be selected, but a physical scan must fail safely. */
		exchange((uint8_t[]){0, 0xf0}, 2, (uint8_t[]){0, 1, 3}, 3);
		exchange((uint8_t[]){2, 2}, 2, (uint8_t[]){2, 2}, 2);
		/* The two parked inputs can retain their last externally sensed levels. */
		const struct probe_pins *pins = probe_ports[0].pins;
		gpio_flags_t flags;

		CHECK(!gpio_emul_flags_get_dt(&pins->clk, &flags) && !(flags & GPIO_OUTPUT));
		CHECK(!gpio_emul_flags_get_dt(&pins->dio, &flags) && !(flags & GPIO_OUTPUT));
		CHECK(!gpio_emul_input_set_dt(&pins->clk, i));
		CHECK(!gpio_emul_input_set_dt(&pins->dio, !i));
		exchange((uint8_t[]){0x10, 0, 0, 0, 0, 0, 0}, 7,
			 (uint8_t[]){0x10, i ? 0xa1 : 0xa2}, 2);
		exchange((uint8_t[]){0x14, 1, 1, 1}, 4, (uint8_t[]){0x14, 0xff}, 2);
#else
		exchange((uint8_t[]){0, 0xf0}, 2, (uint8_t[]){0, 1, 1}, 3);
		exchange((uint8_t[]){2, 2}, 2, (uint8_t[]){2, 0}, 2);
#endif
		CHECK(atomic_get(&probe_ports[0].owner) == PORT_FREE);
#endif
		exchange((uint8_t[]){2, 1}, 2, (uint8_t[]){2, 1}, 2);
#if !DT_NODE_HAS_PROP(DT_NODELABEL(target_a), reset_gpios)
		exchange((uint8_t[]){0x0a}, 1, (uint8_t[]){0x0a, 0, 0}, 3);
		exchange((uint8_t[]){0x10, 0, 0x80, 0, 0, 0, 0}, 7, (uint8_t[]){0x10, 0xa3}, 2);
		for (int value = 0; value < 4; ++value) {
			exchange((uint8_t[]){0x10, value, 3, 0, 0, 0, 0}, 7,
				 (uint8_t[]){0x10, 0xa0 | value}, 2);
		}
		printk("PASS two-wire pin readback, no physical JTAG or UART, unused reset reads high\n");
#endif
#ifdef CONFIG_PROBE_TCP
		check_ownership();
#endif
		exchange((uint8_t[]){5, 0, 1, 2}, 4, (uint8_t[]){5, 0, 7}, 3);
		exchange((uint8_t[]){0x12, 64, 1}, 3, (uint8_t[]){0x12, 0xff}, 2);
#else
		CHECK(dev->ep_in[2].desc && dev->ep_out[2].desc);
		exchange((uint8_t[]){0x81, 0x0d, 1, 1}, 4, (uint8_t[]){0x82, 0x0d, 4, 2, 12, 1, 0},
			 7);
		exchange((uint8_t[]){0x81, 0x08, 6, 1}, 4, (uint8_t[]){0x82, 0x81, 1, 0xff}, 4);
		exchange((uint8_t[]){0x81, 0x0d, 1, 2}, 4, (uint8_t[]){0x81, 0x55, 1, 1}, 4);
#endif
		CHECK(!usbh_req_set_cfg(dev, 0));
		k_msleep(20);
		CHECK(atomic_get(&probe_ports[0].owner) == PORT_FREE);
		CHECK(!usbh_req_set_cfg(dev, 1));
		k_msleep(20);
	}
#ifdef CONFIG_PROBE_MANAGEMENT
	check_management();
#endif
#if defined(CONFIG_PROBE_TEST_FTDI_USB)
	ftdi_host();
#elif defined(CONFIG_PROBE_TEST_RV_DTM) || defined(CONFIG_PROBE_WCH_SWIO)
	virtual_debug();
#elif defined(CONFIG_PROBE_WCH_ENGINE)
	check_rv();
#ifdef CONFIG_PROBE_MANAGEMENT
	check_rv_bridge();
	check_identities();
#ifdef CONFIG_PROBE_TEST_LINK_USB
	virtual_debug();
#endif
#endif
#endif
	printk("PASS virtual USB bulk traffic, reconfiguration and target release\n");
	nsi_exit(0);
}

static struct k_thread thread;
K_THREAD_STACK_DEFINE(test_stack, 8192);

void virtual_host_start(void)
{
	CHECK(!usbh_init(&host));
	CHECK(!usbh_enable(&host));
	CHECK(!uhc_bus_reset(host.dev));
	CHECK(!uhc_bus_resume(host.dev));
	CHECK(!uhc_sof_enable(host.dev));
	k_thread_create(&thread, test_stack, K_THREAD_STACK_SIZEOF(test_stack), run, NULL, NULL,
			NULL, 3, 0, K_MSEC(1));
}
