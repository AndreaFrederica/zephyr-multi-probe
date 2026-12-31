/* SPDX-License-Identifier: Apache-2.0 */
/* Part of the native_sim virtual USB host, never linked into board images. */
#include "vivado_tap.h"

static void cable_read(uint8_t ep, uint8_t *result, size_t length)
{
	uint8_t packet_data[512];
	size_t offset = 0;

	for (int poll = 0; poll < 128 && offset < length; ++poll) {
		size_t n = transfer(ep, NULL, sizeof(packet_data), packet_data);

		CHECK(n >= 2 && packet_data[0] == 0x32 && packet_data[1] == 0x60);
		CHECK(n - 2 <= length - offset);
		memcpy(result + offset, packet_data + 2, n - 2);
		offset += n - 2;
	}
	CHECK(offset == length);
}

static void cable_set(uint8_t request, uint16_t value, uint16_t index)
{
	CHECK(!usbh_req_setup(dev, 0x40, request, value, index, 0, NULL));
}

static void check_cable_eeprom(struct net_buf *buf)
{
	uint8_t image[128];
	uint16_t checksum = 0xaaaa;

	for (int i = 0; i < 64; i++) {
		net_buf_reset(buf);
		CHECK(!usbh_req_setup(dev, 0xc0, 0x90, 0, i, 2, buf));
		CHECK(buf->len == 2);
		memcpy(image + 2 * i, buf->data, 2);
		if (i < 63) {
			checksum ^= sys_get_le16(buf->data);
			checksum = (checksum << 1) | (checksum >> 15);
		}
	}
	CHECK(sys_get_le16(image + 126) == checksum);
	CHECK(sys_get_le16(image) == 0x0801);
	CHECK(sys_get_le16(image + 2) == 0x0403 && sys_get_le16(image + 4) == 0x6010);
	CHECK(sys_get_le16(image + 6) == 0x0700 && image[24] == 0x46);
	CHECK(!memcmp(image + 76, (uint8_t[]){3, 0, 'J', 'X'}, 4));
	for (int i = 0; i < 3; i++) {
		uint8_t pos = image[14 + 2 * i] & 0x7f;
		uint8_t len = image[15 + 2 * i];

		CHECK(len >= 4 && pos + len <= 76);
		net_buf_reset(buf);
		CHECK(!usbh_req_desc(dev, USB_DESC_STRING, i + 1, 0x0409, 64, buf));
		CHECK(buf->len == len && !memcmp(buf->data, image + pos, len));
	}
	CHECK(usbh_req_setup(dev, 0x40, 0x91, 0xffff, 0, 0, NULL) != 0);
	CHECK(usbh_req_setup(dev, 0x40, 0x92, 0, 0, 0, NULL) != 0);
	printk("PASS FT2232H read-only 93C46 all 64 words, strings and checksum\n");
}

static void check_cable_uart(void)
{
	uint8_t msg[] = {0x81, 0, 0xff, 0x4b, 0xaa, 0x55, 0x0d, 0x0a};
	uint8_t got[sizeof(msg)];
	struct uart_config cfg;

	cable_set(0, 0, 2);
	cable_set(3, 26, 2); /* 3 MHz / 26 */
	cable_set(4, 8, 2);
	CHECK(!uart_config_get(test_uarts[0], &cfg) && cfg.baudrate == 115385);
	CHECK(cfg.data_bits == UART_CFG_DATA_BITS_8 && cfg.parity == UART_CFG_PARITY_NONE);
	bulk(4, msg, sizeof(msg));
	k_msleep(20);
	CHECK(uart_emul_get_tx_data(test_uarts[0], got, sizeof(got)) == sizeof(got));
	CHECK(!memcmp(msg, got, sizeof(msg)));
	CHECK(uart_emul_put_rx_data(test_uarts[0], msg, sizeof(msg)) == sizeof(msg));
	cable_read(0x83, got, sizeof(got));
	CHECK(!memcmp(msg, got, sizeof(msg)));
	printk("PASS FTDI B UART line coding and binary traffic during MPSSE\n");
}

static void check_vivado(void)
{
	uint8_t saved_rx = console_rx;
	uint16_t mps = dev->ep_in[1].desc->wMaxPacketSize;
	uint8_t got[640];

	console_command("usb vivado\n", "OK next=vivado\r\n");
	reconnect();
	CHECK(dev->dev_desc.idVendor == 0x0403 && dev->dev_desc.idProduct == 0x6010);
	CHECK(dev->dev_desc.bcdDevice == 0x0700 && dev->dev_desc.bcdUSB == 0x0200);
	CHECK(((struct usb_cfg_descriptor *)dev->cfg_desc)->bNumInterfaces == 5);
	for (int i = 0; i < 2; i++) {
		struct usb_if_descriptor *iface = (void *)dev->ifaces[i].dhp;
		struct usb_ep_descriptor *ep = (void *)((uint8_t *)iface + iface->bLength);

		CHECK(iface->bInterfaceNumber == i && iface->bNumEndpoints == 2);
		CHECK(iface->bInterfaceClass == 255 && iface->bInterfaceSubClass == 255 &&
		      iface->bInterfaceProtocol == 255);
		CHECK(ep[0].bEndpointAddress == 0x81 + 2 * i && ep[1].bEndpointAddress == 2 + 2 * i);
		CHECK(ep[0].wMaxPacketSize == mps && ep[1].wMaxPacketSize == mps);
	}
	CHECK(((struct usb_if_descriptor *)dev->ifaces[2].dhp)->bInterfaceClass == 3);
	CHECK(!usbh_req_setup(dev, 0x21, 0x22, 1, CONSOLE_IF, 0, NULL));
	console_rx = 3;
	console_command("usb\n", "OK usb=vivado next=vivado caps=1f\r\n");
	console_command("mode swd\n", "ERR unsupported\r\n");
	console_command("status\n", "OK mode=jtag active=idle caps=04\r\n");
	hid_identity(0xff, 4, 4, 0);
	struct net_buf *buf = usbh_xfer_buf_alloc(dev, 255);

	CHECK(buf);
	CHECK(usbh_req_setup(dev, 0xc0, 0x21, 0, 7, 255, buf) != 0);
	check_cable_eeprom(buf);
	cable_set(0, 0, 1);
	cable_set(9, 2, 1);
	cable_set(9, 7, 2);
	for (int i = 1; i <= 2; i++) {
		net_buf_reset(buf);
		CHECK(!usbh_req_setup(dev, 0xc0, 10, 0, i, 1, buf));
		CHECK(buf->len == 1 && buf->data[0] == (i == 1 ? 2 : 7));
	}
	CHECK(usbh_req_setup(dev, 0x40, 11, 0x020b, 2, 0, NULL) != 0);
	CHECK(usbh_req_setup(dev, 0x40, 11, 0x020b, 3, 0, NULL) != 0);
	usbh_xfer_buf_free(dev, buf);
	fpga_attach();
	cable_set(11, 0x020b, 1);
	cable_set(0, 1, 1);
	cable_set(0, 2, 1);
	bulk(2, (uint8_t[]){0xaa, 0xab, 0x87}, 3);
	cable_read(0x81, got, 4);
	CHECK(!memcmp(got, (uint8_t[]){0xfa, 0xaa, 0xfa, 0xab}, 4));
	bulk(2, (uint8_t[]){0x80, 8, 11, 0x82, 0x10, 0x31, 0x81, 0x83, 0x87}, 9);
	cable_read(0x81, got, 2);
	CHECK((got[0] & 0xfb) == 0xd8 && got[1] == 0xde);
	hid_identity(0, 4, 4, 1);
	console_command("usb multi\n", "ERR busy\r\n");
	check_cable_uart();
	/* Reset, idle, select DR, capture and scan 31 bits + last bit on TMS. */
	uint8_t idcode[] = {0x8a, 0x97, 0x8d, 0x86, 29, 0, 0x80, 8, 11, 0x85,
			    0x4b, 4, 0x1f, 0x4b, 3, 2, 0x28, 2, 0, 0x2a, 6,
			    0x6b, 0, 1, 0x4b, 1, 1, 0x87};

	bulk(2, idcode, 4);
	bulk(2, idcode + 4, 13);
	bulk(2, idcode + 17, sizeof(idcode) - 17);
	cable_read(0x81, got, 5);
	uint32_t code = sys_get_le24(got) | ((uint32_t)(got[3] >> 1) << 24) |
			((uint32_t)(got[4] & 128) << 24);

	printk("Vivado fixture IDCODE 0x%08x, %u TCK rising edges\n", code, tap.clocks);
	CHECK(code == FPGA_ID && tap.clocks == 43 && tap.state == 1);
	/* An entire read-only transfer can outlive the OUT buffer that started it. */
	bulk(2, (uint8_t[]){0x84, 0x80, 2, 11, 0x28, 0x7f, 2, 0x87}, 8);
	cable_read(0x81, got, sizeof(got));
	for (int i = 0; i < sizeof(got); i++) {
		CHECK(got[i] == 0xff);
	}
	bulk(2, (uint8_t[]){0x19, 0xff, 0xff, 1, 2, 3}, 6);
	k_msleep(5);
	cable_set(0, 2, 1);
	bulk(2, (uint8_t[]){0x3b, 2, 5, 0x87}, 4);
	cable_read(0x81, got, 1);
	CHECK(got[0] == 0xa0);
	cable_set(11, 0, 1);
	k_msleep(10);
	CHECK(atomic_get(&probe_ports[0].owner) == PORT_FREE);
#ifndef PROBE_FTDI_FAST_TAP
	CHECK(!gpio_remove_callback(fpga_tck.port, &fpga_callback));
#endif
	hid_identity(2, 4, 2, 0);
	console_rx = saved_rx;
	reenumerate(IDENTITY_DAP);
	check_link_vcp();
	hid_identity(4, 2, 4, 0);
	reconnect();
	CHECK(dev->dev_desc.idVendor == 0x0403 && dev->dev_desc.idProduct == 0x6010);
	hid_identity(0, 4, 0, 0);
	reenumerate(IDENTITY_MULTI);
	console_command("usb\n", "OK usb=multi next=multi caps=1f\r\n");
	exchange((uint8_t[]){0, 0xf0}, 2, (uint8_t[]){0, 1, 3}, 3);
	printk("PASS FTDI A TMS, IDCODE, streaming, purge, HID/CDC and LinkDAP round trip MPS %u\n",
	       mps);
}
