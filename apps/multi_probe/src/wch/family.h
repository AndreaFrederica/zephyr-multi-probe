/* SPDX-License-Identifier: MIT */
#ifndef MULTI_PROBE_WCH_FAMILY_H
#define MULTI_PROBE_WCH_FAMILY_H

#include <stdint.h>

/* AttachChip codes are shared by the device protocol and stock LinkE bridge.
 * The V317 has a distinct code and loader even though it uses a V4 core.
 */
enum wch_family {
    WCH_V20X = 0x05,
    WCH_V30X = 0x06,
    WCH_V003 = 0x09,
    WCH_V317 = 0x86,
    WCH_V205 = 0xce,
};

static inline int wch_is_v003(uint32_t id)
{
    /* DBGMCU_GetCHIPID lists F4P, F4U, A4M and J4M. Ignore only
     * package bits 17:16 and silicon revision bits 7:4. */
    return (id & 0xfffcff0fu) == 0x00300500u;
}

static inline uint8_t wch_rv_family(uint32_t id)
{
    switch (id >> 20) {
#ifdef CONFIG_PROBE_WCH_SWIO
    case 0x003: return wch_is_v003(id) ? WCH_V003 : 0;
#else
    case 0x003: return WCH_V003;
#endif
    case 0x103: return 0x01;
    case 0x203: case 0x208: return WCH_V20X;
    case 0x205:
        /* WCH CH32V205 SDK, DBGMCU_GetCHIPID. Only the revision nibble
         * varies. The new CH32V203CCT also has a V3B flash controller. */
        switch (id & 0xffffff0fu) {
        case 0x20500500: case 0x20510500: case 0x20520500: case 0x20540500:
            return WCH_V205;
        default: return 0;
        }
    case 0x303: case 0x305: case 0x307: return WCH_V30X;
    case 0x317: return WCH_V317;
    default: return 0;
    }
}

static inline int wch_rv_partition_query(uint8_t family)
{
    return family == WCH_V20X || family == WCH_V30X || family == WCH_V317;
}

static inline int wch_rv_debug(uint8_t family)
{
#ifdef CONFIG_PROBE_WCH_SWIO
    if (family == WCH_V003)
        return 1;
#endif
    return family == WCH_V205 || wch_rv_partition_query(family);
}

#endif
