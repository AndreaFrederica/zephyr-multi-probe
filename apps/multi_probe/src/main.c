/* SPDX-License-Identifier: Apache-2.0 */
#include "probe.h"
#include <zephyr/drivers/hwinfo.h>

#if defined(CONFIG_BOARD_WCH_LINKE) && CONFIG_FLASH_LOAD_OFFSET
#define IMAGE_TYPE "slot"
#elif defined(CONFIG_XIP)
#define IMAGE_TYPE "flash"
#else
#define IMAGE_TYPE "ram"
#endif

BUILD_ASSERT(IS_ENABLED(CONFIG_PROBE_USB) || IS_ENABLED(CONFIG_PROBE_TCP) ||
		     IS_ENABLED(CONFIG_PROBE_HOST_UART),
	     "Enable USB, TCP or a dedicated host UART");

const char *probe_id = CONFIG_PROBE_SERIAL_NUMBER;

/* Optional SoC fallback for Zephyr ports without a hwinfo provider. */
__weak int probe_board_id(uint8_t *id, size_t size)
{
	ARG_UNUSED(id);
	ARG_UNUSED(size);
	return -ENOTSUP;
}

static void init_id(void)
{
	uint8_t id[16];
	static char text[sizeof(id) * 2 + 1];
	ssize_t n = IS_ENABLED(CONFIG_HWINFO) ? hwinfo_get_device_id(id, sizeof(id)) : 0;

	if (n <= 0) {
		n = probe_board_id(id, sizeof(id));
	}
	if (n > 0 && n <= sizeof(id) && bin2hex(id, n, text, sizeof(text))) {
		probe_id = text;
	}
}

int main(void)
{
	init_id();
	int err = probe_ports_init();

	if (err) {
		printk("Probe target initialization failed (%d)\n", err);
		return err;
	}
	printk("Multi-probe: %u target port(s) [multi_probe " CONFIG_BOARD_TARGET " " IMAGE_TYPE
	       "]\n",
	       (unsigned int)PROBE_PORTS);
	if (IS_ENABLED(CONFIG_PROBE_HOST_UART)) {
		return probe_host_uart_run();
	}
	if (IS_ENABLED(CONFIG_PROBE_UART)) {
		err = probe_serial_init();
		if (err) {
			printk("Probe serial initialization failed (%d)\n", err);
			return err;
		}
	}
	if (IS_ENABLED(CONFIG_PROBE_TCP)) {
		err = probe_server_start();
		if (err) {
			printk("Probe TCP startup failed (%d)\n", err);
		}
	}
	if (IS_ENABLED(CONFIG_PROBE_USB)) {
#ifdef CONFIG_PROBE_USB_TEST
		extern void virtual_host_start(void);

		virtual_host_start();
#endif
		err = probe_usb_init();
		if (err) {
			printk("Probe USB startup failed (%d)\n", err);
			return err;
		}
		probe_usb_run();
	}
	return err;
}
