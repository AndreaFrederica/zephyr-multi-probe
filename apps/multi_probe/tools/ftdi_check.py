# SPDX-License-Identifier: Apache-2.0
"""Read and check the cable EEPROM after probe_ctl has verified the management HID."""
import ctypes as c
import os
import re
import struct

from probe_usb import FTDI_DUAL


def validate(raw, serial):
    if len(raw) != 128:
        raise ValueError("expected 64 words of cable EEPROM")
    words = struct.unpack("<64H", raw)
    if words[:4] != (0x0801, *FTDI_DUAL, 0x0700) or not (words[5] & 8) or words[12] != 0x46:
        raise ValueError("wrong cable family, serial flag or EEPROM size")
    checksum = 0xaaaa
    for value in words[:-1]:
        checksum ^= value
        checksum = ((checksum << 1) | (checksum >> 15)) & 65535
    if checksum != words[-1]:
        raise ValueError("FTDI EEPROM checksum mismatch")
    strings = []
    for pointer in words[7:10]:
        offset, length = pointer & 0x7f, pointer >> 8
        if (not pointer & 0x80 or offset < 26 or length < 4 or (offset | length) & 1 or
                offset + length > 76 or raw[offset:offset + 2] != bytes((length, 3))):
            raise ValueError("invalid FTDI string descriptor")
        strings.append(raw[offset + 2:offset + length].decode("utf-16-le"))
    if strings != ["Xilinx", "rev1a_22", serial.upper()]:
        raise ValueError("USB serial or Xilinx EEPROM strings disagree")
    if not raw[76:].startswith(b"\x03\x00JXZephyr\x00MPZ\x00"):
        raise ValueError("missing Multi-Probe Xilinx cable identification")
    return checksum


def read_usb(serial, *, release=False):
    import usb.util
    from probe_usb import devices

    candidates = list(devices(*FTDI_DUAL))
    try:
        matches = [d for d in candidates if d.bcdDevice == 0x0700 and
                   (d.serial_number or "").casefold() == serial.casefold()]
        if len(matches) != 1:
            raise ValueError(f"expected one matching FT2232H cable, found {len(matches)}")
        device = matches[0]
        cfg = device.get_active_configuration()
        if cfg.bNumInterfaces != 5:
            raise ValueError("unexpected USB interface count")
        for i in range(2):
            iface = cfg[(i, 0)]
            eps = list(iface)
            if ((iface.bInterfaceClass, iface.bInterfaceSubClass, iface.bInterfaceProtocol) !=
                    (255, 255, 255) or [e.bEndpointAddress for e in eps] != [0x81 + 2 * i, 2 + 2 * i]
                    or any(e.bmAttributes & 3 != 2 or e.wMaxPacketSize not in (64, 512) for e in eps)):
                raise ValueError(f"unexpected FTDI channel {i + 1} endpoints")
        if release:
            # Exclusive ownership is required. Do not detach a kernel driver
            # or reset the USB device (B and the management ports stay up).
            usb.util.claim_interface(device, 0)
        raw = b"".join(bytes(device.ctrl_transfer(0xc0, 0x90, 0, i, 2, timeout=1000))
                       for i in range(64))
        if release:
            validate(raw, serial)
            if device.ctrl_transfer(0x40, 0x0b, 0, 1, b"", timeout=1000) != 0:
                raise ValueError("unexpected response to channel A bit mode reset")
        return raw
    finally:
        for device in candidates:
            usb.util.dispose_resources(device)


def read_d2xx(serial, api=None, *, release=False):
    # Read the serial-qualified A channel using the system's FTDI driver.
    # Never enumerate by sending commands or select the first adapter by index.
    if api is None:
        try:
            api = c.WinDLL("ftd2xx.dll", winmode=0x800)
        except OSError as exc:
            raise RuntimeError("FTDI D2XX was not found in the Windows system directory") from exc
    word, dword, handle = c.c_uint16, c.c_uint32, c.c_void_p

    def call(method, *args):
        result = getattr(api, method)(*args)
        if result:
            raise OSError(f"{method} returned FT_STATUS {result}. Close hw_server and check the FTDI driver")

    total = dword()
    call("FT_CreateDeviceInfoList", c.byref(total))
    matches = []
    for index in range(total.value):
        flags, kind, ident, loc = dword(), dword(), dword(), dword()
        sn, desc, current = c.create_string_buffer(32), c.create_string_buffer(128), handle()
        call("FT_GetDeviceInfoDetail", index, c.byref(flags), c.byref(kind), c.byref(ident),
             c.byref(loc), sn, desc, c.byref(current))
        if (kind.value == 6 and ident.value == 0x04036010 and
                sn.value.upper() == (serial.upper() + "A").encode("ascii")):
            matches.append((sn.value, flags.value))
    if len(matches) != 1 or matches[0][1] & 1:
        raise ValueError("expected a single available FT2232H channel A with the cable serial")
    dev = handle()
    call("FT_OpenEx", c.c_char_p(matches[0][0]), 1, c.byref(dev))
    try:
        raw = bytearray()
        for address in range(64):
            v = word()
            call("FT_ReadEE", dev, address, c.byref(v))
            raw.extend(struct.pack("<H", v.value))
        if release:
            validate(raw, serial)
            call("FT_SetBitMode", dev, 0, 0)
        return bytes(raw)
    finally:
        call("FT_Close", dev)


def check(serial, *, release=False):
    if not re.fullmatch("[0-9a-fA-F]{6}", serial):
        raise ValueError("expected the six-character Multi-Probe cable serial")
    raw = (read_d2xx if os.name == "nt" else read_usb)(serial, release=release)
    checksum = validate(raw, serial)
    backend = "D2XX" if os.name == "nt" else "libusb"
    return f"PASS {backend} FT2232H A, Xilinx 93C46 serial={serial} checksum={checksum:04X}."
