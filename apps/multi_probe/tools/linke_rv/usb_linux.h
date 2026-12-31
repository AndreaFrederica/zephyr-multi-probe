/* SPDX-License-Identifier: Apache-2.0 */
#ifndef LINKE_USB_LINUX_H
#define LINKE_USB_LINUX_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

bool link_open(void);
bool link_transfer(uint8_t *q, size_t len, uint8_t *r, size_t size);
void link_close(void);

#endif
