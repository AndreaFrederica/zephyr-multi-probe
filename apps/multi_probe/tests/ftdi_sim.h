/* SPDX-License-Identifier: Apache-2.0 */
/* One local test connection. Hand every EP0 or bulk transaction to the
 * virtual USB host. There are no FTDI command handlers in this fixture. */
static bool host_read(int fd, uint8_t *p, size_t len)
{
	while (len) {
		ssize_t n = zsock_recv(fd, p, len, ZSOCK_MSG_DONTWAIT);

		if (n < 0 && errno == EAGAIN) {
			k_msleep(1);
			continue;
		}
		if (n <= 0) {
			return false;
		}
		p += n;
		len -= n;
	}
	return true;
}

static void ftdi_host(void)
{
	struct net_sockaddr_in addr = {.sin_family = NET_AF_INET};
	int listener = zsock_socket(NET_AF_INET, NET_SOCK_STREAM, NET_IPPROTO_TCP);
	int one = 1;
	uint8_t frame[8], reply[514];
	uint16_t mps = dev->ep_in[1].desc->wMaxPacketSize;

	addr.sin_port = net_htons(mps == 64 ? 4478 : 4477);
	console_command("usb vivado\n", "OK next=vivado\r\n");
	reconnect();
	CHECK(dev->dev_desc.idVendor == 0x0403 && dev->dev_desc.idProduct == 0x6010);
	fpga_attach();
	CHECK(listener >= 0);
	CHECK(zsock_inet_pton(NET_AF_INET, "127.0.0.1", &addr.sin_addr) == 1);
	CHECK(!zsock_setsockopt(listener, ZSOCK_SOL_SOCKET, ZSOCK_SO_REUSEADDR, &one, sizeof(one)));
	CHECK(!zsock_bind(listener, (struct net_sockaddr *)&addr, sizeof(addr)));
	CHECK(!zsock_listen(listener, 1));
	printk("Virtual FTDI USB host ready, MPS %u\n", mps);
	int fd = zsock_accept(listener, NULL, NULL);

	CHECK(fd >= 0);
	while (host_read(fd, frame, sizeof(frame))) {
		uint16_t len = sys_get_le16(frame + 6);
		int result = 0;

		CHECK(len <= 512);
		if (frame[0] == 0xf1) {
			/* Out-of-band fixture selection, before any USB transfer. */
			CHECK(!tap.clocks && !len);
			tap.with_arm = frame[1] & BIT(7);
			tap.ir_bits = frame[1] & 0x7f;
			tap.id = sys_get_le32(frame + 2);
			CHECK(tap.ir_bits >= 6 && tap.ir_bits <= 38 && (tap.id & 1));
			CHECK(!tap.with_arm || tap.ir_bits == 6);
		} else if (frame[0] == 2) {
			CHECK(len <= mps && host_read(fd, reply + 2, len));
			bulk(2, reply + 2, len);
		} else if (frame[0] == 0x81) {
			result = transfer(0x81, NULL, mps, reply + 2);
		} else if (frame[0] == 0x80 || frame[0] == 0xc0 || frame[0] == 0x40) {
			struct net_buf *buf = len ? usbh_xfer_buf_alloc(dev, len) : NULL;

			CHECK(len ? buf != NULL && frame[0] != 0x40 : frame[0] == 0x40);
			if (usbh_req_setup(dev, frame[0], frame[1], sys_get_le16(frame + 2),
					   sys_get_le16(frame + 4), len, buf)) {
				result = -1;
			} else if (buf) {
				result = buf->len;
				memcpy(reply + 2, buf->data, result);
			}
			if (buf) {
				usbh_xfer_buf_free(dev, buf);
			}
		} else {
			CHECK(false);
		}
		sys_put_le16(result, reply);
		int total = 2 + MAX(0, result);

		CHECK(zsock_send(fd, reply, total, 0) == total);
	}
	k_msleep(100);
	printk("TAP clocks=%u JPROGRAM=%u CFG_IN=%u mismatches=%u\n", tap.clocks, tap.programs,
	       tap.config_bits, tap.errors);
	printk("TAP IR=%u BYPASS_BITS=%u\n", tap.ir_bits, tap.bypass_bits);
	CHECK(!zsock_close(fd));
	CHECK(!zsock_close(listener));
	CHECK(!tap.errors && (tap.ir_bits == 6 ? (tap.programs && tap.config_bits) :
			      (!tap.programs && !tap.config_bits && tap.bypass_bits)));
}
