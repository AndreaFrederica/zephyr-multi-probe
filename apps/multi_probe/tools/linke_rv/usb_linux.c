/* SPDX-License-Identifier: Apache-2.0 */
/* Only use the RV command pipe. Leave VCP, HID and device configuration alone. */
#include <libusb.h>
#include <stdio.h>
#include "usb_linux.h"

static libusb_context *ctx;
static libusb_device_handle *handle;
static bool claimed;

static bool rv_interface(const struct libusb_config_descriptor *cfg)
{
	const uint8_t bulk[] = {0x01, 0x81, 0x02, 0x82};
	unsigned int present = 0;

	if (!cfg->bNumInterfaces || cfg->interface[0].num_altsetting != 1) {
		return false;
	}
	const struct libusb_interface_descriptor *intf = cfg->interface[0].altsetting;

	if (intf->bInterfaceNumber || intf->bAlternateSetting ||
	    intf->bInterfaceClass != LIBUSB_CLASS_VENDOR_SPEC || intf->bNumEndpoints != 4) {
		return false;
	}
	for (size_t i = 0; i < intf->bNumEndpoints; i++) {
		const struct libusb_endpoint_descriptor *ep = &intf->endpoint[i];

		if ((ep->bmAttributes & LIBUSB_TRANSFER_TYPE_MASK) != LIBUSB_TRANSFER_TYPE_BULK ||
		    ep->wMaxPacketSize != 64) {
			return false;
		}
		for (size_t j = 0; j < ARRAY_SIZE(bulk); j++) {
			if (ep->bEndpointAddress == bulk[j]) {
				present |= BIT(j);
			}
		}
	}
	return present == BIT(ARRAY_SIZE(bulk)) - 1;
}

void link_close(void)
{
	if (claimed) {
		libusb_release_interface(handle, 0);
		claimed = false;
	}
	if (handle) {
		libusb_close(handle);
		handle = NULL;
	}
	if (ctx) {
		libusb_exit(ctx);
		ctx = NULL;
	}
}

bool link_open(void)
{
	libusb_device **list = NULL, *selected = NULL;
	struct libusb_config_descriptor *config = NULL;
	int rc = libusb_init(&ctx);

	if (rc < 0) {
		goto done;
	}
	ssize_t n = libusb_get_device_list(ctx, &list);
	if (n < 0) {
		rc = (int)n;
		goto done;
	}
	for (ssize_t i = 0; i < n; i++) {
		struct libusb_device_descriptor desc;

		if (libusb_get_device_descriptor(list[i], &desc) < 0 ||
		    desc.idVendor != 0x1a86 || desc.idProduct != 0x8010) {
			continue;
		}
		if (selected) {
			fprintf(stderr, "Multiple 1a86:8010 adapters, connect exactly one\n");
			goto done;
		}
		selected = list[i];
	}
	if (!selected) {
		fprintf(stderr, "No WCH-Link RV adapter (1a86:8010) found\n");
		goto done;
	}
	rc = libusb_get_active_config_descriptor(selected, &config);
	if (rc < 0) {
		goto done;
	}
	if (!rv_interface(config)) {
		fprintf(stderr, "Expected the WCH RV bulk endpoints on interface 0\n");
		goto done;
	}
	rc = libusb_open(selected, &handle);
	if (rc == 0) {
		rc = libusb_claim_interface(handle, 0);
		claimed = rc == 0;
	}
done:
	if (config) {
		libusb_free_config_descriptor(config);
	}
	if (list) {
		libusb_free_device_list(list, 1);
	}
	if (!claimed) {
		if (rc < 0) {
			fprintf(stderr, "Cannot open WCH-Link RV interface: %s\n", libusb_error_name(rc));
		}
		link_close();
	}
	return claimed;
}

bool link_transfer(uint8_t *q, size_t len, uint8_t *r, size_t size)
{
	uint8_t reply[64];
	int n;

	if (len > 64 || size > sizeof(reply) ||
	    libusb_bulk_transfer(handle, 0x01, q, len, &n, 1500) || n != (int)len ||
	    libusb_bulk_transfer(handle, 0x81, reply, sizeof(reply), &n, 1500) || n != (int)size) {
		return false;
	}
	memcpy(r, reply, size);
	return true;
}
