/* SPDX-License-Identifier: Apache-2.0 */
/* Microsoft OS 2.0 descriptor set, associated with the vendor interface only.
 * Leave the CDC interfaces to usbser.sys. The vendor interface is registered
 * first, both at full speed and at high speed.
 */
#ifndef MULTI_PROBE_WINUSB_H
#define MULTI_PROBE_WINUSB_H

#include <zephyr/usb/bos.h>
#include <zephyr/usb/msos_desc.h>

#ifdef CONFIG_PROBE_LINK_IDENTITIES
/* bcdUSB < 2.01 suppresses the entire BOS as well. */
static bool native_driver;
#endif

#define MS_VENDOR_CODE 0x21U
#define WIN_VERSION    sys_cpu_to_le32(0x06030000U)
#define LE_SIZE(s)     sys_cpu_to_le16(sizeof(s))

static struct probe_os_set {
	struct msosv2_descriptor_set_header header;
#if defined(CONFIG_PROBE_CDC) || defined(CONFIG_PROBE_MANAGEMENT)
	struct msosv2_function_subset_header function;
#endif
	struct msosv2_compatible_id compat;
	struct msosv2_guids_property guids;
} __packed os_set = {
	.header =
		{
			.wLength = LE_SIZE(os_set.header),
			.dwWindowsVersion = WIN_VERSION,
			.wTotalLength = LE_SIZE(os_set),
		},
#if defined(CONFIG_PROBE_CDC) || defined(CONFIG_PROBE_MANAGEMENT)
	.function =
		{
			.wLength = LE_SIZE(os_set.function),
			.wDescriptorType = sys_cpu_to_le16(MS_OS_20_SUBSET_HEADER_FUNCTION),
			.bFirstInterface = 0,
			.wSubsetLength = sys_cpu_to_le16(sizeof(os_set) - sizeof(os_set.header)),
		},
#endif
	.compat =
		{
			.wLength = LE_SIZE(os_set.compat),
			.wDescriptorType = sys_cpu_to_le16(MS_OS_20_FEATURE_COMPATIBLE_ID),
			.CompatibleID = "WINUSB",
		},
	.guids =
		{
			.wLength = LE_SIZE(os_set.guids),
			.wDescriptorType = sys_cpu_to_le16(MS_OS_20_FEATURE_REG_PROPERTY),
			.wPropertyDataType = sys_cpu_to_le16(MS_OS_20_PROPERTY_DATA_REG_MULTI_SZ),
			.wPropertyNameLength = LE_SIZE(os_set.guids.PropertyName),
			.PropertyName = {DEVICE_INTERFACE_GUIDS_PROPERTY_NAME},
			.wPropertyDataLength = LE_SIZE(os_set.guids.bPropertyData),
		},
};

static struct probe_platform {
	struct usb_bos_platform_descriptor platform;
	struct usb_bos_capability_msos cap;
} __packed ms_cap = {
	.platform =
		{
			.bLength = sizeof(ms_cap),
			.bDescriptorType = USB_DESC_DEVICE_CAPABILITY,
			.bDevCapabilityType = USB_BOS_CAPABILITY_PLATFORM,
			.PlatformCapabilityUUID =
				{
					0xdf,
					0x60,
					0xdd,
					0xd8,
					0x89,
					0x45,
					0xc7,
					0x4c,
					0x9c,
					0xd2,
					0x65,
					0x9d,
					0x9e,
					0x64,
					0x8a,
					0x9f,
				},
		},
	.cap =
		{
			.dwWindowsVersion = WIN_VERSION,
			.wMSOSDescriptorSetTotalLength = LE_SIZE(os_set),
			.bMS_VendorCode = MS_VENDOR_CODE,
		},
};

static int get_ms_set(const struct usbd_context *ctx, const struct usb_setup_packet *setup,
		      struct net_buf *buf)
{
	ARG_UNUSED(ctx);
#ifdef CONFIG_PROBE_LINK_IDENTITIES
	if (native_driver) {
		return -ENOTSUP;
	}
#endif
	if (setup->bRequest != MS_VENDOR_CODE || setup->wIndex != MS_OS_20_DESCRIPTOR_INDEX) {
		return -ENOTSUP;
	}
	net_buf_add_mem(buf, &os_set, MIN(net_buf_tailroom(buf), sizeof(os_set)));
	return 0;
}

USBD_DESC_BOS_VREQ_DEFINE(probe_msos, sizeof(ms_cap), &ms_cap, MS_VENDOR_CODE, get_ms_set, NULL);

static int winusb_init(struct usbd_context *ctx)
{
#ifdef CONFIG_PROBE_USB_DAP
	static const char guid[] = "{CDB3B5AD-293B-4663-AA36-1AAE46463776}";
#else
	static const char guid[] = "{D3AA2E04-56D8-4F0F-9982-4C1797F96F78}";
#endif
	BUILD_ASSERT((sizeof(guid) + 1) * 2 == sizeof(os_set.guids.bPropertyData));
	for (int i = 0; i < sizeof(guid); ++i) {
		os_set.guids.bPropertyData[2 * i] = guid[i];
	}
	return usbd_add_descriptor(ctx, &probe_msos);
}

#endif
