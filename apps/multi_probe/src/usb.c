/* SPDX-License-Identifier: Apache-2.0 */
/* Zephyr device_next. The USB stack thread queues completions only. The main
 * thread clocks the target, so a WAIT or a flash page never blocks EP0/CDC.
 */
#include <string.h>
#include <zephyr/usb/usbd.h>
#include <zephyr/drivers/usb/udc.h>
#include "probe.h"
#include "winusb.h"
#ifdef CONFIG_PROBE_FTDI
#include "ftdi_usb.h"
#endif
#ifdef CONFIG_PROBE_USB_DAP
#include "dap.h"
#define PRODUCT   "Multi-Probe CMSIS-DAP"
#define INTERFACE "CMSIS-DAP v2"
static struct dap_session dap;
#else
#define PRODUCT   "WCH-Link"
#define INTERFACE "WCH-Link"
BUILD_ASSERT(!USBD_SUPPORTS_HIGH_SPEED, "Use profiles/wch.conf to force USB Full Speed");
#endif
#ifdef CONFIG_PROBE_MANAGEMENT
#include "management.h"
#ifdef CONFIG_PROBE_LINK_IDENTITIES
#include "wch/linkdap.h"
#endif
#endif
#ifdef CONFIG_PROBE_WCH_ENGINE
#include "wch/adapter.h"
#include "wch/wch.h"
#include "wch/wch_flash.h"
#define CHANNELS 2
#else
#define CHANNELS 1
#endif

#define MAX_PACKET (USBD_SUPPORTS_HIGH_SPEED ? 512 : 64)
BUILD_ASSERT(CONFIG_PROBE_USB_TARGET < PROBE_PORTS, "USB target not present");
static struct probe_port *const target = &probe_ports[CONFIG_PROBE_USB_TARGET];
USBD_DEVICE_DEFINE(usb, DEVICE_DT_GET(DT_NODELABEL(zephyr_udc0)), CONFIG_PROBE_VID,
		   CONFIG_PROBE_PID);
USBD_DESC_LANG_DEFINE(language);
#ifdef CONFIG_PROBE_MANAGEMENT
/* The stack keeps descriptor pointers for its lifetime. Only modify the
 * backing stores and their lengths while the controller is disconnected. */
#define VARIABLE_STRING(name, kind, initial)                                                       \
	static char name##_text[34] = initial;                                                   \
	static struct usbd_desc_node name = {                                                    \
		.str = {.utype = kind, .ascii7 = true},                                          \
		.bDescriptorType = USB_DESC_STRING,                                              \
		.bLength = USB_STRING_DESCRIPTOR_LENGTH(initial), .ptr = name##_text,             \
	}
VARIABLE_STRING(manufacturer, USBD_DUT_STRING_MANUFACTURER, "Multi-Probe");
VARIABLE_STRING(product, USBD_DUT_STRING_PRODUCT, PRODUCT);
VARIABLE_STRING(iface_name, USBD_DUT_STRING_INTERFACE, INTERFACE);
#else
USBD_DESC_MANUFACTURER_DEFINE(manufacturer, "Multi-Probe");
USBD_DESC_PRODUCT_DEFINE(product, PRODUCT);
USBD_DESC_STRING_DEFINE(iface_name, INTERFACE, USBD_DUT_STRING_INTERFACE);
#endif
USBD_CONFIGURATION_DEFINE(fs_config, 0, 50, NULL);
USBD_CONFIGURATION_DEFINE(hs_config, 0, 50, NULL);
static uint8_t serial_text[63];
static struct usbd_desc_node serial = {
	.str = {.utype = USBD_DUT_STRING_SERIAL_NUMBER, .ascii7 = true},
	.bDescriptorType = USB_DESC_STRING,
	.ptr = serial_text,
};

static struct usb_bos_capability_lpm usb2 = {
	.bLength = sizeof(usb2),
	.bDescriptorType = USB_DESC_DEVICE_CAPABILITY,
	.bDevCapabilityType = USB_BOS_CAPABILITY_EXTENSION,
};
USBD_DESC_BOS_DEFINE(extension, sizeof(usb2), &usb2);

static struct usb_if_descriptor iface = {
	.bLength = sizeof(iface),
	.bDescriptorType = USB_DESC_INTERFACE,
	.bNumEndpoints = CHANNELS * 2,
	.bInterfaceClass = USB_BCC_VENDOR,
#ifdef CONFIG_PROBE_USB_WCH
	.bInterfaceSubClass = 0x80,
	.bInterfaceProtocol = 0x55,
#endif
};

#define BULK(addr, size)                                                                           \
	{.bLength = sizeof(struct usb_ep_descriptor),                                              \
	 .bDescriptorType = USB_DESC_ENDPOINT,                                                     \
	 .bEndpointAddress = (addr),                                                               \
	 .bmAttributes = USB_EP_TYPE_BULK,                                                         \
	 .wMaxPacketSize = sys_cpu_to_le16(size)}

static struct usb_ep_descriptor fs_ep[] = {
	BULK(0x01, 64),
	BULK(0x81, 64),
#ifdef CONFIG_PROBE_WCH_ENGINE
	BULK(0x02, 64),
	BULK(0x82, 64),
#endif
};
static struct usb_ep_descriptor hs_ep[] = {
	BULK(0x01, 512), BULK(0x81, 512),
#ifdef CONFIG_PROBE_MANAGEMENT
	BULK(0x02, 512), BULK(0x82, 512),
#endif
};
static const struct usb_desc_header end;
#define DESC(v) ((const struct usb_desc_header *)&(v))
static const struct usb_desc_header *fs_desc[] = {
	DESC(iface),    DESC(fs_ep[0]), DESC(fs_ep[1]),
#ifdef CONFIG_PROBE_WCH_ENGINE
	DESC(fs_ep[2]), DESC(fs_ep[3]),
#endif
	&end,
};
static const struct usb_desc_header *hs_desc[] = {
	DESC(iface),
	DESC(hs_ep[0]),
	DESC(hs_ep[1]),
#ifdef CONFIG_PROBE_MANAGEMENT
	DESC(hs_ep[2]), DESC(hs_ep[3]),
#endif
	&end,
};

#ifdef CONFIG_PROBE_FTDI
static const char *cable_serial;
static bool cable_layout;
#define FT_INTERFACE(num)                                                                          \
	{.bLength = sizeof(struct usb_if_descriptor), .bDescriptorType = USB_DESC_INTERFACE,       \
	 .bInterfaceNumber = num, .bNumEndpoints = 2, .bInterfaceClass = USB_BCC_VENDOR,           \
	 .bInterfaceSubClass = 0xff, .bInterfaceProtocol = 0xff}
static struct usb_if_descriptor ft_if[] = {FT_INTERFACE(0), FT_INTERFACE(1)};
#define FT_DESCS(name, mps)                                                                        \
	static struct usb_ep_descriptor name##_ep[] = {                                          \
		BULK(FTDI_A_IN, mps), BULK(FTDI_A_OUT, mps),                                      \
		BULK(FTDI_B_IN, mps), BULK(FTDI_B_OUT, mps),                                      \
	};                                                                                       \
	static const struct usb_desc_header *name[] = {                                          \
		DESC(ft_if[0]), DESC(name##_ep[0]), DESC(name##_ep[1]),                            \
		DESC(ft_if[1]), DESC(name##_ep[2]), DESC(name##_ep[3]), &end,                      \
	}
FT_DESCS(ft_fs, 64);
FT_DESCS(ft_hs, 512);
#endif

static void *descriptors(struct usbd_class_data *cls, enum usbd_speed speed)
{
	ARG_UNUSED(cls);
#ifdef CONFIG_PROBE_FTDI
	if (cable_layout) {
		return speed == USBD_SPEED_HS ? ft_hs : ft_fs;
	}
#endif
	return speed == USBD_SPEED_HS ? hs_desc : fs_desc;
}

struct completion {
	struct net_buf *buf;
	int err;
#ifdef CONFIG_PROBE_FTDI
	atomic_val_t stamp;
#endif
};

/* Only the worker owns these buffers. A generation change invalidates every
 * in-flight transfer, including delayed completions from a previous host.
 */
struct channel {
	struct net_buf *active;
	atomic_val_t generation;
	size_t pending;
	bool sending;
	bool cancelled;
};
static struct channel channels[CHANNELS];
static uint8_t command_reply[MAX_PACKET];
#ifdef CONFIG_PROBE_WCH_ENGINE
/* The physical HS OUT buffer must accept 512 bytes, but a WCH reply
 * is always at most one 64-byte record, including on HS. */
static uint8_t data_reply[WCH_PACKET_SIZE];
static uint32_t wch_last_packet;
/* While the final status is available on 82, an older WCH writer may
 * continue sending padding on 02. Keep its receive buffer separate from
 * the normal data channel. These bytes cannot reach the flash engine. */
static struct net_buf *padding_rx;
static uint16_t padding_left;
static atomic_val_t padding_epoch;
#endif
static atomic_t generation;
static atomic_t online;
K_MSGQ_DEFINE(done, sizeof(struct completion), CHANNELS + IS_ENABLED(CONFIG_PROBE_WCH_ENGINE) +
	      IS_ENABLED(CONFIG_PROBE_FTDI) * 4,
	      sizeof(void *));
static K_SEM_DEFINE(wake, 0, 1);

static int complete(struct usbd_class_data *cls, struct net_buf *buf, int err)
{
	ARG_UNUSED(cls);
	struct completion item = {.buf = buf, .err = err};
#ifdef CONFIG_PROBE_FTDI
	item.stamp = ftdi_usb_stamp(udc_get_buf_info(buf)->ep);
#endif
	int rc = k_msgq_put(&done, &item, K_NO_WAIT);

	/* One completion per buffer, including an optional padding OUT. */
	__ASSERT_NO_MSG(rc == 0);
	k_sem_give(&wake);
	return rc;
}

static void enable(struct usbd_class_data *cls)
{
	ARG_UNUSED(cls);
#ifdef CONFIG_PROBE_FTDI
	if (cable_layout) {
		ftdi_usb_enable();
	}
#endif
#ifdef CONFIG_PROBE_MANAGEMENT
	/* Rearm only when enabling. During disable, the next CDC class may
	 * still be marked enabled even though its endpoints are already gone. */
	management_reset();
#endif
	atomic_inc(&generation);
	atomic_set(&online, 1);
	k_sem_give(&wake);
}

static void disable(struct usbd_class_data *cls)
{
	ARG_UNUSED(cls);
	atomic_clear(&online);
#ifdef CONFIG_PROBE_LINK_POWER
	probe_link_power(false, false);
	probe_link_power(true, false);
#endif
	atomic_inc(&generation);
	k_sem_give(&wake);
}

static int class_init(struct usbd_class_data *cls)
{
	ARG_UNUSED(cls);
	/* The OS descriptor and WCH tools both expect interface zero. */
	return iface.bInterfaceNumber == 0 ? 0 : -EINVAL;
}

#ifdef CONFIG_PROBE_FTDI
static const struct usbd_cctx_vendor_req ftdi_requests =
	USBD_VENDOR_REQ(0, 1, 2, 3, 4, 5, 6, 7, 9, 10, 11, 12, 0x90);
#define PROBE_REQUESTS (&ftdi_requests)
#else
#define PROBE_REQUESTS NULL
#endif

static struct usbd_class_api api = {
#ifdef CONFIG_PROBE_FTDI
	.control_to_dev = ftdi_usb_set,
	.control_to_host = ftdi_usb_get,
#endif
	.init = class_init,
	.request = complete,
	.get_desc = descriptors,
	.enable = enable,
	.disable = disable,
};
USBD_DEFINE_CLASS(probe_bulk, &api, NULL, PROBE_REQUESTS);

#ifdef CONFIG_PROBE_MANAGEMENT
#ifdef CONFIG_PROBE_LINK_IDENTITIES
/* LinkDAP uses OUT 02 / IN 83 for vendor commands. Reuse the target CDC
 * notification address to stay within seven IN endpoints on the V303.
 * Check the stack's actual allocation on each speed before advertising it. */
struct link_map {
	struct usbd_class_node *bulk;
	struct usbd_class_node *cdc;
	struct usb_ep_descriptor *notify;
#ifdef CONFIG_PROBE_FTDI
	struct usbd_class_node *console, *hid;
	struct usb_ep_descriptor *console_out;
	struct usb_if_descriptor *hid_if;
	uint16_t cdc_size;
#endif
};
static struct link_map maps[2];

#ifdef CONFIG_UDC_WCH_USBHS
bool udc_wch_usbhs_force_fs(const struct device *dev);

bool udc_wch_usbhs_force_fs(const struct device *dev)
{
	enum probe_identity id = management_identity();

	return dev == usb.dev && (id == IDENTITY_RV || id == IDENTITY_DAP);
}
#endif

static bool fits_ep(const struct usb_ep_descriptor *ep, uint8_t addr)
{
	uint16_t size = sys_le16_to_cpu(ep->wMaxPacketSize);

	return !udc_ep_try_config(usb.dev, addr, ep->bmAttributes, &size, ep->bInterval) &&
	       size == sys_le16_to_cpu(ep->wMaxPacketSize);
}

static bool map_speed(struct usbd_config_node *cfg, enum usbd_speed speed)
{
	struct link_map *m = &maps[speed == USBD_SPEED_HS];
	struct usbd_class_node *c;

	SYS_SLIST_FOR_EACH_CONTAINER(&cfg->class_list, c, node) {
		if (c->c_data == &probe_bulk) {
			m->bulk = c;
		} else if (c->iface_bm & BIT(1)) {
			struct usb_desc_header **list = c->c_data->api->get_desc(c->c_data, speed);

			m->cdc = c;
			for (; *list && (*list)->bLength; ++list) {
				if ((*list)->bDescriptorType == USB_DESC_ENDPOINT) {
					m->notify = (void *)*list;
					break;
				}
			}
		}
	}
	return m->bulk && m->cdc && m->notify && m->notify->bEndpointAddress == 0x83 &&
	       m->notify->bmAttributes == USB_EP_TYPE_INTERRUPT && fits_ep(m->notify, 0x82) &&
	       fits_ep(speed == USBD_SPEED_HS ? &hs_ep[3] : &fs_ep[3], 0x83);
}

#ifdef CONFIG_PROBE_FTDI
/* Keep the management CDC at interfaces 3/4 and move HID into the gap
 * between the two FTDI interfaces and the console. This leaves the CDC
 * union, call-management and IAD interface numbers intact at both speeds.
 */
static bool cable_supported(struct usbd_config_node *cfg, enum usbd_speed speed)
{
	bool hs = speed == USBD_SPEED_HS;
	struct link_map *m = &maps[hs];
	struct usbd_class_node *c;
	struct usb_ep_descriptor *eps = hs ? ft_hs_ep : ft_fs_ep;
	struct usb_cfg_descriptor *configuration = cfg->desc;

	if (!m->bulk || !m->cdc || configuration->bNumInterfaces != 6 ||
	    sys_slist_peek_next(&m->bulk->node) != &m->cdc->node) {
		return false;
	}
	for (int i = 0; i < ARRAY_SIZE(ft_fs_ep); i++) {
		if (!fits_ep(&eps[i], eps[i].bEndpointAddress)) {
			return false;
		}
	}
	SYS_SLIST_FOR_EACH_CONTAINER(&cfg->class_list, c, node) {
		struct usb_desc_header **list = c->c_data->api->get_desc(c->c_data, speed);

		for (; *list && (*list)->bLength; ++list) {
			if (c == m->cdc) {
				m->cdc_size += (*list)->bLength;
			} else if (c->iface_bm == (BIT(3) | BIT(4)) &&
				   (*list)->bDescriptorType == USB_DESC_ENDPOINT) {
				struct usb_ep_descriptor *ep = (void *)*list;

				if (ep->bEndpointAddress == FTDI_B_OUT && fits_ep(ep, 3)) {
					m->console = c;
					m->console_out = ep;
				}
			} else if (c->iface_bm == BIT(5) &&
				   (*list)->bDescriptorType == USB_DESC_INTERFACE) {
				m->hid = c;
				m->hid_if = (void *)*list;
			}
		}
	}
	return m->cdc_size && m->console && m->hid &&
	       sys_slist_peek_next(&m->cdc->node) == &m->console->node &&
	       sys_slist_peek_next(&m->console->node) == &m->hid->node &&
	       m->bulk->ep_assigned == (BIT(1) | BIT(2) | BIT(17) | BIT(18)) &&
	       m->console->ep_assigned == (BIT(4) | BIT(21) | BIT(22)) &&
	       m->hid->ep_assigned == BIT(23);
}

static void cable_map(struct usbd_config_node *cfg, bool hs, bool enable)
{
	struct link_map *m = &maps[hs];
	struct usb_cfg_descriptor *config = cfg->desc;
	int delta = (int)sizeof(struct usb_if_descriptor) - m->cdc_size;

	/* Called only after usbd_disable(). The stack owns both class lists.
	 * Restore their original ordering before returning to a DAP/WCH ID. */
	if (enable) {
		sys_slist_remove(&cfg->class_list, &m->bulk->node, &m->cdc->node);
		sys_slist_remove(&cfg->class_list, &m->console->node, &m->hid->node);
		sys_slist_insert(&cfg->class_list, &m->bulk->node, &m->hid->node);
	} else {
		sys_slist_remove(&cfg->class_list, &m->bulk->node, &m->hid->node);
		sys_slist_insert(&cfg->class_list, &m->bulk->node, &m->cdc->node);
		sys_slist_insert(&cfg->class_list, &m->console->node, &m->hid->node);
	}
	config->bNumInterfaces = enable ? 5 : 6;
	config->wTotalLength = sys_cpu_to_le16(sys_le16_to_cpu(config->wTotalLength) +
					      (enable ? delta : -delta));
	m->hid_if->bInterfaceNumber = enable ? FTDI_HID_IF : 5;
	m->hid->iface_bm = BIT(m->hid_if->bInterfaceNumber);
	m->console_out->bEndpointAddress = enable ? 3 : FTDI_B_OUT;
	m->console->ep_assigned ^= BIT(3) | BIT(4);
	m->bulk->iface_bm = enable ? BIT(0) | BIT(1) : BIT(0);
	m->bulk->ep_assigned ^= BIT(1) | BIT(4) | BIT(18) | BIT(19);
}
#endif

static void map_identity(bool hs, enum probe_identity id)
{
	struct link_map *m = &maps[hs];
	struct usb_ep_descriptor *eps = hs ? hs_ep : fs_ep;
	const struct usb_desc_header **desc = hs ? hs_desc : fs_desc;
	uint8_t in = id == IDENTITY_DAP ? 0x83 : 0x82;

	if (eps[3].bEndpointAddress != in) {
		/* Both classes are disabled. Change their ownership bitmaps together
		 * with the descriptors used for endpoint setup and CDC callbacks. */
		m->notify->bEndpointAddress = eps[3].bEndpointAddress;
		eps[3].bEndpointAddress = in;
		m->bulk->ep_assigned ^= BIT(18) | BIT(19);
		m->cdc->ep_assigned ^= BIT(18) | BIT(19);
	}
	for (int i = 0; i < 4; i++) {
		/* The RV driver enumerates the data pair first. DAP requires OUT/IN. */
		desc[i + 1] = DESC(eps[id == IDENTITY_RV ? 3 - i : i]);
	}
}
#endif

static int apply_identity(enum probe_identity id)
{
	bool rv = id == IDENTITY_RV;
	bool arm = id == IDENTITY_DAP;
	bool maint = id == IDENTITY_MAINTENANCE;
	bool cable = IS_ENABLED(CONFIG_PROBE_FTDI) && id == IDENTITY_VIVADO;
	bool hs = USBD_SUPPORTS_HIGH_SPEED && usbd_caps_speed(&usb) == USBD_SPEED_HS;
	uint16_t vid = rv || arm ? 0x1a86 : CONFIG_PROBE_VID;
	uint16_t pid = rv ? 0x8010 : arm ? 0x8012 : CONFIG_PROBE_PID;
	uint16_t rev = rv || arm ? 0x0222 : 0x0100;
	const char *prod = rv ? "WCH-Link" : arm ? "WCH-Link CMSIS-DAP" :
			   maint ? "Multi-Probe Maintenance" : PRODUCT;
	const char *maker = rv || arm ? "wch.cn" : "Multi-Probe";

#ifdef CONFIG_PROBE_FTDI
	if (cable) {
		vid = FTDI_VID;
		pid = FTDI_PID;
		rev = FTDI_REV;
		maker = FTDI_MANUFACTURER;
		prod = FTDI_PRODUCT;
	}
#endif
	int err = usbd_device_set_vid(&usb, vid);

	if (!err) {
		err = usbd_device_set_pid(&usb, pid);
	}
	if (!err) {
		err = usbd_device_set_bcd_device(&usb, rev);
	}
	if (!err) {
		err = usbd_device_set_bcd_usb(&usb, USBD_SPEED_FS, rv ? 0x0110 :
					      cable ? 0x0200 : 0x0210);
	}
	if (!err && hs) {
		err = usbd_device_set_bcd_usb(&usb, USBD_SPEED_HS, rv || cable ? 0x0200 : 0x0210);
	}
#ifdef CONFIG_PROBE_FTDI
	for (int i = 0; !err && i <= (int)hs; i++) {
		err = usbd_device_set_code_triple(&usb, i ? USBD_SPEED_HS : USBD_SPEED_FS,
						  cable ? 0 : USB_BCC_MISCELLANEOUS,
						  cable ? 0 : 2, cable ? 0 : 1);
	}
#endif
	if (err) {
		return err;
	}
#ifdef CONFIG_PROBE_LINK_IDENTITIES
#ifdef CONFIG_PROBE_FTDI
	if (cable_layout != cable) {
		if (cable) {
			probe_serial_reset();
			if (serial_open(0)) {
				return -EBUSY;
			}
		} else {
			serial_purge(true, true);
			serial_close(0);
		}
		cable_map(&fs_config, false, cable);
		if (hs) {
			cable_map(&hs_config, true, cable);
		}
		cable_layout = cable;
		const char *sn = cable ? cable_serial : probe_id;
		size_t n = MIN(strlen(sn), sizeof(serial_text) - 1);

		memcpy(serial_text, sn, n);
		serial_text[n] = 0;
		serial.bLength = 2 + 2 * n;
	}
#endif
	native_driver = rv || cable;
	map_identity(false, id);
	if (hs) {
		map_identity(true, id);
	}
#endif
	iface.bInterfaceSubClass = rv ? 0x80 : 0;
	iface.bInterfaceProtocol = rv ? 0x55 : 0;
	iface.iInterface = rv ? 0 : usbd_str_desc_get_idx(&iface_name);
	strcpy(product_text, prod);
	strcpy(manufacturer_text, maker);
	strcpy(iface_name_text, cable ? "Target UART" : maint ? "Maintenance" : INTERFACE);
	manufacturer.bLength = 2 + 2 * strlen(manufacturer_text);
	product.bLength = 2 + 2 * strlen(product_text);
	iface_name.bLength = 2 + 2 * strlen(iface_name_text);
	management_switched(id);
	return 0;
}

/* A request can originate in an EP0 callback. Give the host time to fetch
 * the result before disconnecting, and run all stack changes in the worker. */
static bool switch_if_requested(void)
{
	static bool waiting;
	static uint32_t requested_at;
	enum probe_identity id = management_requested();

#ifdef CONFIG_PROBE_LINKE_RESTORE
	if (linke_restore_button(id == IDENTITY_MAINTENANCE && id == management_identity() &&
				 atomic_get(&online))) {
		/* The loader takes ownership of all RAM. Stop DMA and disconnect
		 * before leaving Zephyr. No code flash has been changed yet. */
		if (!usbd_disable(&usb)) {
			k_msleep(350);
			irq_lock();
			linke_restore_launch();
		}
		return true;
	}
#endif
	if (id == management_identity()) {
		waiting = false;
		return false;
	}
	if (!waiting) {
		waiting = true;
		requested_at = k_uptime_get_32();
		return false;
	}
	if (k_uptime_get_32() - requested_at < 350U) {
		return false;
	}
	waiting = false;
	int err = usbd_disable(&usb);

	if (err == -EALREADY) {
		management_switched(management_identity());
		return true;
	}
	k_msleep(350);
	if (!err) {
		err = apply_identity(id);
	}
	if (!err) {
		err = usbd_enable(&usb);
	}
	if (err) {
		printk("USB identity change failed (%d)\n", err);
		if (!apply_identity(IDENTITY_MULTI)) {
			usbd_enable(&usb);
		}
	}
	return true;
}
#endif

static bool high_speed(void)
{
	return USBD_SUPPORTS_HIGH_SPEED && usbd_bus_speed(&usb) == USBD_SPEED_HS;
}

static void start_request(int idx, atomic_val_t epoch)
{
	struct channel *ch = &channels[idx];
	int ep_idx = 2 * idx + (ch->pending != 0);
	uint8_t addr = (high_speed() ? hs_ep : fs_ep)[ep_idx].bEndpointAddress;
	struct net_buf *buf = usbd_ep_buf_alloc(&probe_bulk, addr, high_speed() ? 512 : 64);

	if (!buf) {
		return; /* Retry after the next completion or poll. */
	}
	ch->sending = ch->pending != 0;
	ch->cancelled = false;
	if (ch->sending) {
		const uint8_t *reply = command_reply;

#ifdef CONFIG_PROBE_WCH_ENGINE
		if (idx == 1) {
			reply = data_reply;
		}
#endif
		net_buf_add_mem(buf, reply, ch->pending);
	}
	ch->generation = epoch;
	ch->active = buf;
	if (epoch != atomic_get(&generation) || !atomic_get(&online) ||
	    usbd_ep_enqueue(&probe_bulk, buf)) {
		ch->active = NULL;
		usbd_ep_buf_free(&usb, buf);
	}
}

#ifdef CONFIG_PROBE_WCH_ENGINE
static void cancel_padding(void)
{
	bool armed = padding_left != 0;

	padding_left = 0;
	if (armed && padding_rx && atomic_get(&online) && padding_epoch == atomic_get(&generation)) {
		usbd_ep_dequeue(&usb, 0x02);
	}
}

static void receive_padding(atomic_val_t epoch)
{
	if (!padding_left || padding_rx || !channels[1].active || !channels[1].sending) {
		return;
	}
	padding_rx = usbd_ep_buf_alloc(&probe_bulk, 0x02, high_speed() ? 512 : 64);
	if (!padding_rx) {
		return;
	}
	padding_epoch = epoch;
	if (epoch != atomic_get(&generation) || !atomic_get(&online) ||
	    usbd_ep_enqueue(&probe_bulk, padding_rx)) {
		usbd_ep_buf_free(&usb, padding_rx);
		padding_rx = NULL;
	}
}

void wch_usb_data_cancel(void)
{
	struct channel *ch = &channels[1];

	cancel_padding();
	/* EP2 OUT may be waiting for the rest of an abandoned page. Discard
	 * even a completion already queued before the EP1 abort command.
	 * The buffer remains owned by the UDC until its completion arrives.
	 */
	ch->pending = 0;
	if (ch->active && !ch->cancelled) {
		ch->cancelled = true;
		if (atomic_get(&online) && ch->generation == atomic_get(&generation)) {
			/* LinkDAP moves the data IN endpoint to 0x83. 0x82 then
			 * belongs to the target CDC notification pipe. */
			struct usb_ep_descriptor *eps = high_speed() ? hs_ep : fs_ep;

			usbd_ep_dequeue(&usb, eps[ch->sending ? 3 : 2].bEndpointAddress);
		}
	}
}

bool wch_usb_data_in_busy(void)
{
	return channels[1].active || channels[1].pending || padding_rx;
}

bool wch_usb_data_in(const uint8_t *buf, uint16_t len)
{
	if (wch_usb_data_in_busy() || len > WCH_PACKET_SIZE) {
		return false;
	}
	memcpy(data_reply, buf, len);
	padding_left = wch_flash_optional_padding();
	channels[1].pending = len;
	return true;
}
#endif

#ifdef CONFIG_PROBE_MANAGEMENT
/* Both engines share the WinUSB handle and EP1. WCH uses 0x81, in the
 * CMSIS-DAP vendor range. A client cannot take over a different live session,
 * even though both engines run in the USB worker and use PORT_USB.
 */
static size_t dispatch(int channel, const uint8_t *q, size_t len, uint8_t *r)
{
	enum probe_identity id = management_identity();
	bool link = id == IDENTITY_RV || (id == IDENTITY_DAP && channel == 1);
	bool streaming = false;

#ifdef CONFIG_PROBE_LINK_IDENTITIES
	streaming = id == IDENTITY_DAP && linkdap_active();
	if (streaming && !channel) {
		r[0] = 0xff;
		return 1;
	}
#endif

	/* These two vendor requests never select a target or touch its pins.
	 * The switch is a write-only request, on different pipes in each mode. */
	if (link && !streaming && len == 4 && q[0] == 0x81 && q[2] == 1) {
		if (q[1] == 0x0d && q[3] == 1) {
			return wch_link_info(id == IDENTITY_DAP, r);
		}
		if (q[1] == 0xff && q[3] == (id == IDENTITY_RV ? 'A' : 'R') &&
		    management_switch(id == IDENTITY_RV ? IDENTITY_DAP : IDENTITY_RV)) {
			return 0;
		}
		if (q[1] == 0x0d && q[3] >= 9 && q[3] <= 12) {
			memcpy(r, (uint8_t[]){0x82, 13, 1, 0xff}, 4);
#ifdef CONFIG_PROBE_LINK_POWER
			if (!dap.mode && !wch_transfer_active() && !wch_port &&
			    atomic_get(&target->owner) == PORT_FREE && management_begin() != ROUTE_COUNT) {
				/* Do not interrupt a live target, including an RV debug session. */
				if (atomic_get(&online) && !port_acquire(target, PORT_USB, PORT_OFF)) {
					probe_link_power(q[3] >= 11, q[3] & 1);
					if (!atomic_get(&online)) {
						probe_link_power(q[3] >= 11, false);
					} else {
						r[3] = q[3];
					}
					port_release(target, PORT_USB);
				}
				management_end(0);
			}
#endif
			return 4;
		}
	}
	if (id == IDENTITY_DAP && channel == 1) {
#ifdef CONFIG_PROBE_LINK_IDENTITIES
		if (!dap.mode) {
			enum probe_route route = management_begin();

			if (route == ROUTE_OPENOCD || route == ROUTE_SWD) {
				size_t n = linkdap_command(&dap, q, len, r);

				management_end(linkdap_active() ? ROUTE_SWD : 0);
				return n;
			}
			if (route != ROUTE_COUNT) {
				management_end(0);
			}
		}
#endif
		memcpy(r, (uint8_t[]){0x82, 0x81, 1, 0xff}, 4);
		return 4;
	}
	enum probe_route route = management_begin();
	size_t n;

	if (route == ROUTE_COUNT) {
		r[0] = 0xff;
		return 1;
	}
	if (q[0] == 0x81 && id != IDENTITY_DAP) {
		if (dap.mode || (route != ROUTE_OPENOCD && route != ROUTE_WCH)) {
			memcpy(r, (uint8_t[]){0x81, 0x55, 1, 1}, 4);
			n = 4;
#ifdef CONFIG_PROBE_LINK_IDENTITIES
		} else if (id == IDENTITY_RV && len == 5 && q[1] == 13 && q[2] == 2 &&
			   q[3] == 0xee && q[4] <= 1 && !wch_transfer_active()) {
			/* The GUI leaves its handle open and does not detach after this
			 * command. Finish the attach first so the application can print. */
			bool on = q[4] == 0;
			bool ok = !on || wch_target_attached();

			if (wch_port) {
				wch_command(target, (uint8_t[]){0x81, 13, 1, 0xff}, 4, r);
			}
			probe_sdi_enable(on && ok);
			memcpy(r, (uint8_t[]){0x82, 13, 1, ok ? 0 : 0xff}, 4);
			n = 4;
#endif
		} else {
			n = wch_command(target, q, len, r);
		}
	} else if (wch_port || route == ROUTE_WCH) {
		r[0] = 0xff;
		n = 1;
	} else {
		dap.route = route;
		dap.physical_only = id == IDENTITY_DAP;
		n = dap_execute(&dap, q, len, r);
	}
	/* A JTAG reservation on a two-wire board can only become an RVSWD session. */
	bool bridge = dap.dtm.enabled || (dap.mode == PORT_JTAG && !port_has_jtag(target));

	management_end(wch_port ? ROUTE_WCH : bridge ? ROUTE_RVSWD :
		       dap.mode == PORT_JTAG ? ROUTE_JTAG : dap.mode == PORT_SWD ? ROUTE_SWD : 0);
	return n;
}
#endif

static void finish_request(const struct completion *item, atomic_val_t epoch)
{
	struct net_buf *buf = item->buf;

#ifdef CONFIG_PROBE_FTDI
	if (ftdi_usb_complete(buf, item->err, epoch, item->stamp)) {
		return;
	}
#endif
#ifdef CONFIG_PROBE_WCH_ENGINE
	if (buf == padding_rx) {
		padding_rx = NULL;
		if (padding_epoch == epoch && !item->err && buf->len && buf->len <= padding_left) {
			padding_left -= buf->len;
		} else {
			padding_left = 0;
		}
		usbd_ep_buf_free(&usb, buf);
		return;
	}
#endif
	for (int i = 0; i < CHANNELS; ++i) {
		struct channel *ch = &channels[i];

		if (ch->active != buf) {
			continue;
		}
		ch->active = NULL;
		if (ch->cancelled || ch->generation != epoch || epoch != atomic_get(&generation) ||
		    !atomic_get(&online)) {
			break;
		}
#ifdef CONFIG_PROBE_WCH_ENGINE
		wch_last_packet = k_uptime_get_32();
		if (i == 1 && ch->sending) {
			cancel_padding();
		}
#endif
		if (item->err || ch->sending) {
			ch->pending = 0;
			break;
		}
		if (buf->len) {
			if (i == 0) {
#ifdef CONFIG_PROBE_MANAGEMENT
				ch->pending = dispatch(0, buf->data, buf->len, command_reply);
#elif defined(CONFIG_PROBE_USB_DAP)
				ch->pending = dap_execute(&dap, buf->data, buf->len, command_reply);
#else
				ch->pending =
					wch_command(target, buf->data, buf->len, command_reply);
#endif
			}
#ifdef CONFIG_PROBE_MANAGEMENT
			else if (management_identity() == IDENTITY_DAP) {
				ch->pending = dispatch(1, buf->data, buf->len, data_reply);
			}
#endif
#ifdef CONFIG_PROBE_WCH_ENGINE
			else if (wch_port && wch_data_wanted() && !port_check(target)) {
				if (buf->len <= WCH_PACKET_SIZE) {
					wch_data_out(buf->data, buf->len);
				} else {
					/* Never interpret a malformed HS burst as multiple writes. */
					wch_close(target);
#ifdef CONFIG_PROBE_MANAGEMENT
					management_end(0);
#endif
				}
			}
#endif
		}
		break;
	}
	usbd_ep_buf_free(&usb, buf);
}

void probe_usb_run(void)
{
	atomic_val_t epoch = -1;

	for (;;) {
		struct completion item;

#ifdef CONFIG_PROBE_LINK_IDENTITIES
		bool fast_poll = probe_sdi_enabled() && !wch_port;

#ifdef CONFIG_PROBE_FTDI
		fast_poll |= cable_layout;
#endif
		k_sem_take(&wake, K_MSEC(fast_poll ? 1 : 20));
#else
		k_sem_take(&wake, K_MSEC(20));
#endif
		if (epoch != atomic_get(&generation) ||
		    (atomic_get(&target->owner) == PORT_USB && port_check(target))) {
			epoch = atomic_get(&generation);
#ifdef CONFIG_PROBE_FTDI
			ftdi_usb_reset();
#endif
#ifdef CONFIG_PROBE_LINK_IDENTITIES
			probe_sdi_enable(false);
			linkdap_reset();
#endif
#ifdef CONFIG_PROBE_WCH_ENGINE
			if (wch_port) {
				wch_close(target);
			}
#endif
#ifdef CONFIG_PROBE_USB_DAP
			port_release(target, PORT_USB);
			dap_init(&dap, target, PORT_USB, high_speed() ? 512 : 64);
#endif
#ifdef CONFIG_PROBE_MANAGEMENT
			management_end(0);
#endif
			for (int i = 0; i < CHANNELS; ++i) {
				channels[i].pending = 0;
			}
		}
		while (k_msgq_get(&done, &item, K_NO_WAIT) == 0) {
			finish_request(&item, epoch);
		}
#ifdef CONFIG_PROBE_MANAGEMENT
		if (switch_if_requested()) {
			continue;
		}
#endif
		if (!atomic_get(&online) || epoch != atomic_get(&generation)) {
			continue;
		}
#ifdef CONFIG_PROBE_FTDI
		if (cable_layout) {
			if (ftdi_usb_service(high_speed() ? 512 : 64, epoch, command_reply)) {
				k_sem_give(&wake);
			}
			continue;
		}
#endif
#ifdef CONFIG_PROBE_MANAGEMENT
		/* The auxiliary LinkDAP pair carries both commands and data. During
		 * readback, schedule the next IN before accepting another OUT. */
#ifdef CONFIG_PROBE_LINK_IDENTITIES
		if (linkdap_expired()) {
			wch_usb_data_cancel();
			linkdap_reset();
			management_end(0);
		}
#endif
		if (management_identity() == IDENTITY_DAP && !channels[1].active && !padding_rx) {
#ifdef CONFIG_PROBE_LINK_IDENTITIES
			if (!channels[1].pending && linkdap_active()) {
				channels[1].pending = linkdap_next(data_reply);
				if (!linkdap_active()) {
					management_end(0);
				}
			}
#endif
			start_request(1, epoch);
		}
#endif
#ifdef CONFIG_PROBE_WCH_ENGINE
		if (wch_port && atomic_get(&target->owner) == PORT_USB) {
			/* Recover an abandoned data transfer, including a queued final
			 * status. Never time out an idle debugger with no data phase. */
			if ((wch_transfer_active() || wch_usb_data_in_busy()) &&
			    k_uptime_get_32() - wch_last_packet >= 10000U) {
				wch_close(target);
#ifdef CONFIG_PROBE_MANAGEMENT
				management_end(0);
#endif
				continue;
			}
			wch_task();
			if (!channels[1].active && !padding_rx && (channels[1].pending || wch_data_wanted())) {
				start_request(1, epoch);
			}
			receive_padding(epoch);
		}
#endif
		if (!channels[0].active) {
			start_request(0, epoch);
		}
#ifdef CONFIG_PROBE_LINK_IDENTITIES
		if (!wch_port && !dap.mode && probe_sdi_enabled() &&
		    management_identity() == IDENTITY_RV && management_begin() != ROUTE_COUNT) {
			probe_sdi_poll(target);
			management_end(0);
		}
#endif
	}
}

static void usb_event(struct usbd_context *ctx, const struct usbd_msg *msg)
{
	int err = 0;

	switch (msg->type) {
	case USBD_MSG_VBUS_READY:
		if (usbd_can_detect_vbus(ctx)) {
			err = usbd_enable(ctx);
		}
		break;
	case USBD_MSG_VBUS_REMOVED:
#ifdef CONFIG_PROBE_CDC
		probe_serial_reset();
#endif
		if (usbd_can_detect_vbus(ctx)) {
			err = usbd_disable(ctx);
		}
		break;
#ifdef CONFIG_PROBE_CDC
	case USBD_MSG_CONFIGURATION:
		if (!msg->status) {
			probe_serial_reset();
		}
		break;
	case USBD_MSG_RESET:
		probe_serial_reset();
		break;
	case USBD_MSG_CDC_ACM_LINE_CODING:
	case USBD_MSG_CDC_ACM_CONTROL_LINE_STATE:
		probe_serial_lines(msg->dev, msg->type == USBD_MSG_CDC_ACM_LINE_CODING);
		break;
#endif
	case USBD_MSG_UDC_ERROR:
	case USBD_MSG_STACK_ERROR:
		err = msg->status;
		break;
	default:
		break;
	}
	if (err) {
		printk("Probe USB event %d failed (%d)\n", msg->type, err);
	}
}

static int add_speed(enum usbd_speed speed, struct usbd_config_node *cfg)
{
	int err = usbd_add_configuration(&usb, speed, cfg);

	if (!err) {
		err = usbd_register_class(&usb, "probe_bulk", speed, 1);
	}
#if defined(CONFIG_PROBE_CDC) || defined(CONFIG_PROBE_MANAGEMENT)
	/* Keep interface zero for WinUSB. CDC interface pairs follow in DT order. */
	for (int i = 0; !err && i < DT_NUM_INST_STATUS_OKAY(zephyr_cdc_acm_uart); ++i) {
		char name[20];

		int idx = i;

#if defined(CONFIG_PROBE_MANAGEMENT) && defined(CONFIG_PROBE_CDC)
		/* Expose the target first, independent of DT instance order. */
		if (DT_SAME_NODE(DT_INST(0, zephyr_cdc_acm_uart), DT_NODELABEL(probe_console))) {
			idx ^= 1;
		}
#endif
		snprintk(name, sizeof(name), "cdc_acm_%d", idx);
		err = usbd_register_class(&usb, name, speed, 1);
	}
#ifdef CONFIG_PROBE_MANAGEMENT
	if (!err) {
		err = usbd_register_class(&usb, "hid_0", speed, 1);
	}
#endif
	if (!err) {
		err = usbd_device_set_code_triple(&usb, speed, USB_BCC_MISCELLANEOUS, 2, 1);
	}
#else
	if (!err) {
		err = usbd_device_set_code_triple(&usb, speed, 0, 0, 0);
	}
#endif
	return err ? err : usbd_device_set_bcd_usb(&usb, speed, 0x0210);
}

int probe_usb_init(void)
{
	struct usbd_desc_node *descs[] = {
		&language, &manufacturer, &product, &serial, &iface_name, &extension,
	};
	size_t n = MIN(strlen(probe_id), sizeof(serial_text) - 1);

#ifdef CONFIG_PROBE_MANAGEMENT
	int rc = management_init();

	if (rc) {
		return rc;
	}
#endif
	memcpy(serial_text, probe_id, n);
	serial.bLength = 2 + n * 2;
	for (int i = 0; i < ARRAY_SIZE(descs); ++i) {
		int err = usbd_add_descriptor(&usb, descs[i]);

		if (err) {
			return err;
		}
	}
	iface.iInterface = usbd_str_desc_get_idx(&iface_name);
	int err = winusb_init(&usb);

	if (!err && USBD_SUPPORTS_HIGH_SPEED && usbd_caps_speed(&usb) == USBD_SPEED_HS) {
		err = add_speed(USBD_SPEED_HS, &hs_config);
	}
	if (!err) {
		err = add_speed(USBD_SPEED_FS, &fs_config);
	}
	if (!err) {
		err = usbd_device_set_bcd_device(&usb, IS_ENABLED(CONFIG_PROBE_USB_WCH) ? 0x0212
											: 0x0100);
	}
	if (!err) {
		err = usbd_msg_register_cb(&usb, usb_event);
	}
	if (!err) {
		err = usbd_init(&usb);
	}
#ifdef CONFIG_PROBE_WCH_ENGINE
	for (int i = 0; i < ARRAY_SIZE(fs_ep); ++i) {
		uint8_t required = (1 + i / 2) | ((i & 1) ? 0x80 : 0);

		if (fs_ep[i].bEndpointAddress != required ||
		    (USBD_SUPPORTS_HIGH_SPEED && hs_ep[i].bEndpointAddress != required)) {
			return -ENOTSUP;
		}
	}
#endif
#ifdef CONFIG_PROBE_LINK_IDENTITIES
	if (!err) {
		bool supported = map_speed(&fs_config, USBD_SPEED_FS);

		if (USBD_SUPPORTS_HIGH_SPEED && usbd_caps_speed(&usb) == USBD_SPEED_HS) {
			supported = supported && map_speed(&hs_config, USBD_SPEED_HS);
		}
		management_link_supported(supported);
#ifdef CONFIG_PROBE_FTDI
		cable_serial = ftdi_usb_init(&probe_bulk);
		ft_if[0].iInterface = usbd_str_desc_get_idx(&product);
		ft_if[1].iInterface = usbd_str_desc_get_idx(&iface_name);
		bool ft = supported && cable_supported(&fs_config, USBD_SPEED_FS);

		if (USBD_SUPPORTS_HIGH_SPEED && usbd_caps_speed(&usb) == USBD_SPEED_HS) {
			ft = ft && cable_supported(&hs_config, USBD_SPEED_HS);
		}
		management_vivado_supported(ft);
#endif
		if (IS_ENABLED(CONFIG_PROBE_LINK_BOOT_RV)) {
			err = supported ? apply_identity(IDENTITY_RV) : -ENOTSUP;
		}
	}
#endif
	if (!err && !usbd_can_detect_vbus(&usb)) {
		err = usbd_enable(&usb);
	}
	return err;
}
