/* SPDX-License-Identifier: Apache-2.0 */
#ifndef MULTI_PROBE_FTDI_USB_H
#define MULTI_PROBE_FTDI_USB_H

#include <zephyr/usb/usbd.h>
#include "ftdi.h"

#define FTDI_A_IN  0x81
#define FTDI_A_OUT 0x02
#define FTDI_B_IN  0x83
#define FTDI_B_OUT 0x04
#define FTDI_HID_IF 2

const char *ftdi_usb_init(struct usbd_class_data *cls);
void ftdi_usb_enable(void);
void ftdi_usb_reset(void);
atomic_val_t ftdi_usb_stamp(uint8_t ep);
bool ftdi_usb_complete(struct net_buf *buf, int err, atomic_val_t epoch, atomic_val_t stamp);
bool ftdi_usb_service(uint16_t mps, atomic_val_t epoch, uint8_t *reply);
int ftdi_usb_set(struct usbd_class_data *cls, const struct usb_setup_packet *setup,
		 const struct net_buf *buf);
int ftdi_usb_get(struct usbd_class_data *cls, const struct usb_setup_packet *setup,
		 struct net_buf *buf);

#endif
