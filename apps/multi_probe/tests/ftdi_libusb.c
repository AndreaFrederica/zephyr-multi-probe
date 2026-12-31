/* SPDX-License-Identifier: Apache-2.0 */
/* Linux test backend for one OpenOCD process. Only the inherited socket
 * reaches the native_sim USB host. No physical USB devices are enumerated.
 * The Zephyr device supplies descriptors, SIO replies and all bulk data.
 */
#include <assert.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <unistd.h>
#include <libusb-1.0/libusb.h>

static int fd = -1;
static int token;
static libusb_device *devices[] = {(libusb_device *)&token, NULL};
static struct libusb_transfer *pending[2];
static uint16_t packet_size;

static int transaction(int type, int op, int value, int index, uint8_t *data, size_t size)
{
	unsigned char wire[8 + 512] = {type, op, value, value >> 8, index, index >> 8,
				       size, size >> 8};
	size_t n = 8;

	assert(size <= 512 && fd >= 0);
	if (type == 2) {
		memcpy(wire + n, data, size);
		n += size;
	}
	assert(send(fd, wire, n, MSG_NOSIGNAL) == (ssize_t)n);
	assert(recv(fd, wire, 2, MSG_WAITALL) == 2);
	n = wire[0] | (wire[1] << 8);
	if (n == 0xffff) {
		return LIBUSB_ERROR_PIPE;
	}
	assert(n <= size);
	if (n) {
		assert(recv(fd, data, n, MSG_WAITALL) == (ssize_t)n);
	}
	return type == 2 ? (int)size : (int)n;
}

int libusb_init(libusb_context **ctx)
{
	const char *channel = getenv("FTDI_TEST_SOCKET");

	assert(channel != NULL && atoi(channel) >= 3);
	fd = atoi(channel);
	*ctx = (libusb_context *)&token;
	return 0;
}

void libusb_exit(libusb_context *ctx) {}
void libusb_close(libusb_device_handle *handle) {}
void libusb_free_device_list(libusb_device **list, int unref) {}
void libusb_free_config_descriptor(struct libusb_config_descriptor *cfg) {}

ssize_t libusb_get_device_list(libusb_context *ctx, libusb_device ***list)
{
	*list = devices;
	return 1;
}

int libusb_get_device_descriptor(libusb_device *dev, struct libusb_device_descriptor *d)
{
	return transaction(0x80, 6, 0x100, 0, (uint8_t *)d, 18) == 18 ? 0 : -1;
}

int libusb_open(libusb_device *dev, libusb_device_handle **handle)
{
	*handle = (libusb_device_handle *)dev;
	return 0;
}

libusb_device *libusb_get_device(libusb_device_handle *handle)
{
	return (libusb_device *)handle;
}

int libusb_get_config_descriptor(libusb_device *dev, uint8_t index,
				 struct libusb_config_descriptor **out)
{
	static struct libusb_config_descriptor cfg;
	static struct libusb_interface ifs[8];
	static struct libusb_interface_descriptor alt[8];
	static struct libusb_endpoint_descriptor ep[8][4];
	uint8_t raw[512];
	int n = transaction(0x80, 6, 0x200, 0, raw, 255);
	int current = -1, count = 0;

	assert(index == 0 && n >= 9 && raw[4] <= 8 && n == raw[2] + 256 * raw[3]);
	memcpy(&cfg, raw, 9);
	cfg.interface = ifs;
	for (int pos = 9; pos < n; pos += raw[pos]) {
		assert(raw[pos] >= 2 && pos + raw[pos] <= n);
		if (raw[pos + 1] == LIBUSB_DT_INTERFACE) {
			current = raw[pos + 2];
			assert(current < cfg.bNumInterfaces && raw[pos] == 9);
			ifs[current].altsetting = &alt[current];
			ifs[current].num_altsetting = 1;
			memcpy(&alt[current], raw + pos, 9);
			alt[current].endpoint = ep[current];
			count = 0;
		} else if (raw[pos + 1] == LIBUSB_DT_ENDPOINT) {
			assert(current >= 0 && count < 4 && raw[pos] == 7);
			memcpy(&ep[current][count++], raw + pos, 7);
		}
	}
	packet_size = ep[0][0].wMaxPacketSize;
	assert(packet_size == 512 || packet_size == 64);
	*out = &cfg;
	return 0;
}

int libusb_get_configuration(libusb_device_handle *dev, int *configuration)
{
	*configuration = 1;
	return 0;
}

int libusb_detach_kernel_driver(libusb_device_handle *dev, int iface)
{
	return LIBUSB_ERROR_NOT_FOUND;
}

int libusb_claim_interface(libusb_device_handle *dev, int iface)
{
	return iface ? LIBUSB_ERROR_NOT_FOUND : 0;
}

int libusb_control_transfer(libusb_device_handle *dev, uint8_t type, uint8_t request,
			    uint16_t value, uint16_t index, unsigned char *data,
			    uint16_t len, unsigned int timeout)
{
	return transaction(type, request, value, index, data, len);
}

int libusb_submit_transfer(struct libusb_transfer *tr)
{
	int dir = tr->endpoint >> 7;

	assert(tr->endpoint == 0x81 || tr->endpoint == 2);
	assert(pending[dir] == NULL);
	pending[dir] = tr;
	return 0;
}

int libusb_handle_events_timeout_completed(libusb_context *ctx, struct timeval *tv, int *done)
{
	/* Complete one packet at a time, including status-only packets.
	 * OpenOCD decides when to resubmit or stop each transfer. */
	int dir = !pending[0];
	struct libusb_transfer *tr = pending[dir];

	assert(tr && tr->length > 0);
	pending[dir] = NULL;
	int n = tr->length < packet_size ? tr->length : packet_size;

	tr->actual_length = transaction(tr->endpoint, 0, 0, 0, tr->buffer, n);
	assert(tr->actual_length > 0);
	tr->status = LIBUSB_TRANSFER_COMPLETED;
	tr->callback(tr);
	return 0;
}
