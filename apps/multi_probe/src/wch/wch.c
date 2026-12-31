/*
 * WCH-Link compatible command set (as observed on WCH-Link firmware 2.12,
 * docs/wch.md §3), on top of RVSWD and the RISC-V debug module.
 *
 * Request  81 CMD LEN payload     reply  82 CMD LEN payload
 * Integers are big endian. Unknown commands get 82 81 01 ff.
 *
 * SPDX-License-Identifier: MIT
 */
#include <string.h>
#include "wch.h"
#include "rvswd.h"
#include "rvdm.h"
#include "wch_flash.h"
#include "family.h"
#include "hal.h"


#define CMD_SET_WRITE_REGION 0x01
#define CMD_PROGRAM          0x02
#define CMD_SET_READ_REGION  0x03
#define CMD_PROTECT          0x06
#define CMD_DMI              0x08
#define CMD_FLASH_PATCH      0x0a
#define CMD_RESET            0x0b
#define CMD_SPEED            0x0c
#define CMD_CONTROL          0x0d
#define CMD_CHIP_INFO        0x11

#define FW_MAJOR 2
#define FW_MINOR 12
#define PROBE_TYPE_CH549 1
#define PROBE_TYPE_LINKE 0x12

/* ESIG and flash option status. */
#define ESIG_V003_ID    0x1FFFF7C4u
#define ESIG_CHIP_ID    0x1FFFF704u
#define ESIG_FLASH_SIZE 0x1FFFF7E0u
#define ESIG_UID        0x1FFFF7E8u
#define FLASH_OBR       0x4002201Cu
#define FLASH_OBR_RDPRT (1u << 1)

static uint32_t chip_id;
static uint32_t wr_addr, wr_len, rd_addr, rd_len;

/* reading memory out on EP 0x82 (02 0c) */
static uint32_t rd_pos;
static bool reading;

bool wch_target_attached(void)
{
    return chip_id != 0;
}

bool wch_transfer_active(void)
{
    return reading || wch_flash_active();
}

void wch_forget_target(void)
{
    reading = false;
    chip_id = wr_len = rd_len = 0;
}

static uint16_t reply(uint8_t *r, uint8_t cmd, const uint8_t *p, uint8_t n)
{
    r[0] = 0x82;
    r[1] = cmd;
    r[2] = n;
    memcpy(&r[3], p, n);
    return 3u + n;
}

static uint16_t reply1(uint8_t *r, uint8_t cmd, uint8_t v)
{
    return reply(r, cmd, &v, 1);
}

uint16_t wch_link_info(bool dap, uint8_t *r)
{
    const uint8_t payload[] = { 2, 22, PROBE_TYPE_LINKE, dap ? 1 : 0 };
    return reply(r, CMD_CONTROL, payload, sizeof(payload));
}

/* error replies start with 81 (community notes; not seen on fw 2.12) */
static uint16_t error_reply(uint8_t *r, uint8_t reason)
{
    r[0] = 0x81; r[1] = reason; r[2] = 0x01; r[3] = 0x01;
    return 4;
}

static uint16_t unknown(uint8_t *r)
{
    return reply1(r, 0x81, 0xFF);
}

static uint32_t be32(const uint8_t *p)
{
    return ((uint32_t)p[0] << 24) | ((uint32_t)p[1] << 16) | ((uint32_t)p[2] << 8) | p[3];
}

static void put_be32(uint8_t *p, uint32_t v)
{
    p[0] = v >> 24; p[1] = v >> 16; p[2] = v >> 8; p[3] = v;
}

/* speed codes: 1 high, 2 medium, 3 low (as wlink names them) */
static void set_speed(uint8_t s)
{
    static const uint8_t delay[] = { 0, 0, 3, 40 };
    rvswd_set_delay(s < sizeof delay ? delay[s] : 0);
}

void wch_init(void)
{
    wch_forget_target();
    rvswd_init();
    set_speed(1);
    wch_flash_init();
}

static bool same_target(void)
{
    uint32_t live;
    return chip_id && rvdm_read(DM_WCH_CHIPID, &live) == DMI_OK && live == chip_id;
}

static bool read_obr(uint32_t *obr)
{
    bool run;
    if (!same_target() || !rvdm_begin(&run))
        return false;
    bool ok = rvdm_mem_read32(FLASH_OBR, obr);
    return rvdm_end(run) && ok;
}

static int protected(void)
{
    uint32_t obr;
    return read_obr(&obr) && !(obr & 1u) ? (obr & FLASH_OBR_RDPRT) != 0 : -1;
}

static uint16_t chip_info(uint8_t requested, uint8_t *r)
{
    bool run;
    uint32_t w[4];
    if (requested != wch_rv_family(chip_id) || !same_target() || !rvdm_begin(&run))
        return error_reply(r, 0x55);
    bool ok = rvdm_mem_read32(ESIG_FLASH_SIZE, &w[0]) &&
              rvdm_mem_read32(ESIG_UID, &w[1]) &&
              rvdm_mem_read32(ESIG_UID + 4, &w[2]) &&
              rvdm_mem_read32(ESIG_UID + 8, &w[3]);
    if (!rvdm_end(run) || !ok)
        return error_reply(r, 0x55);
    for (int i = 0; i < 4; i++)
        put_be32(&r[4 * i], w[i]);
    put_be32(&r[16], chip_id);
    return 20;                                  /* this reply has no header */
}

/* 0d ff, detach: the genuine link lets the hart run (hosts such as WCH's
 * OpenOCD after "reset" and wlink after a dump send no resume of their
 * own). A halted hart is resumed unless the flash is erased: running
 * erased flash can leave the debug module unreachable. */
#define FLASH_ERASED 0xE339E339u

static void detach(void)
{
    bool run;
    uint32_t v = FLASH_ERASED;
    if (!same_target() || !rvdm_is_halted() || !rvdm_begin(&run))
        return;
    bool ok = rvdm_mem_read32(0x00000000u, &v);
    if (rvdm_end(false) && ok && v != FLASH_ERASED && v != UINT32_MAX)
        rvdm_resume();
}

static uint16_t control(uint8_t sub, uint8_t *r)
{
    uint8_t p[5];
    switch (sub) {
    case 0x01:
        p[0] = FW_MAJOR; p[1] = FW_MINOR;
        p[2] = IS_ENABLED(CONFIG_BOARD_WCH_LINKE) ? PROBE_TYPE_LINKE : PROBE_TYPE_CH549;
        p[3] = 0;
        return reply(r, CMD_CONTROL, p, 4);
    case 0x02:
        chip_id = wr_len = rd_len = 0;
        if (!rvdm_attach(&chip_id)) {
            chip_id = 0;
            return error_reply(r, 0x55);         /* cannot connect */
        }
        p[0] = wch_rv_family(chip_id);
        put_be32(&p[1], chip_id);
        return reply(r, CMD_CONTROL, p, 5);
#ifdef CONFIG_PROBE_WCH_SWIO
    case 0x03:
        return wch_confirm_target() ? reply1(r, CMD_CONTROL, sub) : error_reply(r, 0x55);
#endif
    case 0x04: case 0x17: {
        /* CH32FV2x/V3x FLASH_OBR.SRAM_CODE_MODE. The older query uses
         * bits 9:8, the extended form includes bit 7 (128K + 192K). */
        uint32_t obr;
        if (!wch_rv_partition_query(wch_rv_family(chip_id)) || !read_obr(&obr))
            return error_reply(r, 0x55);
        return reply1(r, CMD_CONTROL, sub == 0x17 ? (obr >> 7) & 7 : (obr >> 8) & 3);
    }
    case 0xFF:
        reading = false;
        wch_usb_data_cancel();
        if (wch_flash_detach() && chip_id)
            detach();
        wch_forget_target();
        return reply1(r, CMD_CONTROL, sub);
    default:
        return unknown(r);
    }
}

static uint16_t dmi(const uint8_t *p, uint8_t *r)
{
    uint8_t out[6];
    uint32_t v = be32(&p[1]);
    uint8_t st = DMI_OK;
    switch (p[5]) {
    case DMI_OP_NOP: v = 0; break;
    case DMI_OP_READ:  st = rvdm_read(p[0], &v); break;
    case DMI_OP_WRITE: st = rvdm_write(p[0], v); break;
    default: return unknown(r);
    }
    out[0] = p[0];
    put_be32(&out[1], v);
    out[5] = st;
    return reply(r, CMD_DMI, out, 6);
}

static uint16_t protect(uint8_t sub, uint8_t *r)
{
    int prot;
    switch (sub) {
    case 0x01:
        prot = protected();
        if (prot < 0)
            return error_reply(r, 0x55);
        return reply1(r, CMD_PROTECT, prot == 1 ? 0x01 : 0x02);
    case 0x04:
        prot = protected();
        if (prot < 0)
            return error_reply(r, 0x55);
        return reply1(r, CMD_PROTECT, prot == 1 ? 0x01 : 0x00);
    default:
        return unknown(r);
    }
}

/* Protocol 0c is a speed hint, not permission to use a flash algorithm.
 * Recheck the actual DM identity immediately before opening a write
 * session, including after a gap between the command and EP2 data. */
bool wch_confirm_target(void)
{
    return wch_rv_debug(wch_rv_family(chip_id)) && same_target();
}

bool wch_flash_target(bool *buffered)
{
    if (!wch_confirm_target())
        return false;
    *buffered = wch_rv_family(chip_id) == WCH_V205;
#ifdef CONFIG_PROBE_WCH_SWIO
    *buffered |= wch_is_v003(chip_id);
#endif
    return true;
}

/* Validate actual silicon before the host can start a page erase. A 305FB
 * uses 128 KiB even if a host offers it a larger V30x image. ESIG on the
 * configurable V30x models reports only the zero-wait portion.
 */
static uint32_t code_size(void)
{
#ifdef CONFIG_PROBE_WCH_SWIO
    if (wch_single_wire()) {
        uint32_t size, id;
        bool run;
        if (!wch_is_v003(chip_id) || !rvdm_begin(&run))
            return 0;
        bool ok = rvdm_mem_read32(ESIG_V003_ID, &id) && id == chip_id &&
                  rvdm_mem_read32(ESIG_FLASH_SIZE, &size) && (size & 0xffffu) == 16;
        return rvdm_end(run) && ok ? 16u * 1024u : 0;
    }
#endif
    switch (chip_id & 0xffffff0fu) {
    case 0x30520508: case 0x305b0508: case 0x30500508:
    case 0x30330504: case 0x30320504: case 0x30720508:
        return 128u * 1024u;
    case 0x30300504: case 0x30310504:
    case 0x30700508: case 0x30710508: case 0x30730508:
    case 0x3170b508: case 0x3173b508: case 0x3175b508:
        return 480u * 1024u;
    default:
        if (wch_rv_family(chip_id) == WCH_V20X || wch_rv_family(chip_id) == WCH_V205) {
            uint32_t size, id;
            bool run;
            if (!rvdm_begin(&run))
                return 0;
            bool ok = rvdm_mem_read32(ESIG_FLASH_SIZE, &size);
            if (wch_rv_family(chip_id) == WCH_V205)
                ok = ok && (size & 0xffffu) == 256u && rvdm_mem_read32(ESIG_CHIP_ID, &id) &&
                     id == chip_id;
            return rvdm_end(run) && ok && (size & 0xffffu) <= 256u ? (size & 0xffffu) * 1024u : 0;
        }
        return 0;
    }
}

bool wch_flash_region_allowed(uint32_t addr, uint32_t len)
{
    uint32_t offset = addr >= 0x08000000u ? addr - 0x08000000u : addr;

    if (!len || !wch_confirm_target())
        return false;
    uint32_t size = code_size();
    return offset < size && len <= size - offset && protected() == 0;
}

static uint16_t program(uint8_t sub, uint8_t *r)
{
    if (!chip_id)
        return error_reply(r, 0x55);
    switch (sub) {
    case 0x01:                                  /* full erase */
        if (!wch_flash_region_allowed(0, 1) || !wch_flash_mass_erase())
            return error_reply(r, 0x55);
        break;
    case 0x05:                                  /* flash routine follows */
        wch_flash_routine_upload();
        break;
    case 0x0b:                                  /* WCH OpenOCD page erase, e.g. 305FB */
    case 0x02: case 0x07:                       /* start writing */
    case 0x03:                                  /* compare with existing flash */
    case 0x04:                                  /* ... with verify */
        /* Validate the region before arming an EP2 transfer. */
        if ((!wch_flash_active() && !wch_flash_region_allowed(wr_addr, wr_len)) ||
            !wch_flash_write_start(wr_addr, wr_len, sub == 3 ? WCH_COMPARE :
                                   sub == 4 ? WCH_WRITE_VERIFY : WCH_WRITE))
            return error_reply(r, 0x55);
        break;
    case 0x08:                                  /* end */
        reading = false;
        wch_usb_data_cancel();
        if (!wch_flash_write_end())
            return error_reply(r, 0x55);
        break;
    case 0x0c:                                  /* read region out on EP 0x82 */
        if (!rd_len || protected() != 0)
            return error_reply(r, 0x55);
        rd_pos = 0;
        reading = rd_len != 0;
        break;
    case 0x06:
        break;
    default:
        return unknown(r);
    }
    return reply1(r, CMD_PROGRAM, sub);
}

uint16_t wch_execute(const uint8_t *q, uint16_t len, uint8_t *r)
{
    if (len < 3 || q[0] != 0x81)
        return unknown(r);
    const uint8_t *p = &q[3];
    uint16_t n = len - 3u;
    /* V317 hosts may terminate the discarded loader at 440 or 448 bytes.
     * Only an actual V317 and a valid start command can finish it early.
     * Return to IDLE before program() checks the region and protection.
     */
    if (q[1] == CMD_PROGRAM && n == 1 && (p[0] == 7 || p[0] == 0x0b) &&
        wch_rv_family(chip_id) == WCH_V317 && wch_flash_finish_short_routine())
        wch_usb_data_cancel();
    /* A page holds saved target registers and a temporary clock setting.
     * Do not allow another memory operation to overwrite that context. */
    if (wch_transfer_active()) {
        bool control_ok = q[1] == CMD_CONTROL && n && (p[0] == 1 || p[0] == 0xff);
        bool end = q[1] == CMD_PROGRAM && n && p[0] == 8;
        bool repeat = !reading && q[1] == CMD_PROGRAM && n && p[0] >= 2 && p[0] <= 4;
        if (!control_ok && !end && !repeat)
            return error_reply(r, 0x55);
    }
    switch (q[1]) {
    case CMD_CONTROL:
        return n >= 1 ? control(p[0], r) : unknown(r);
    case CMD_SPEED:
        if (n < 2)
            return unknown(r);
        set_speed(p[1]);
        return reply1(r, CMD_SPEED, 0x01);
    case CMD_DMI:
        return n >= 6 ? dmi(p, r) : unknown(r);
    case CMD_FLASH_PATCH:
        if (n != 5 || !chip_id)
            return unknown(r);
        /* WCH OpenOCD ignores the first response and always sends the
         * instruction on EP2. Return the definitive status there. */
        wch_flash_patch_start(be32(p), p[4]);
        return reply1(r, CMD_FLASH_PATCH, 1);
    case CMD_RESET:
        if (n < 1)
            return unknown(r);
        /* 01 wlink_quitreset, 02 wlink_chip_reset before verify,
         * 03 wlink_reset (wlink_reset_halt in the OpenOCD driver). */
        if (!rvdm_reset(p[0] == 0x02 || p[0] == 0x03))
            return error_reply(r, 0x55);
        return reply1(r, CMD_RESET, p[0]);
    case CMD_CHIP_INFO:
        return n == 1 ? chip_info(p[0], r) : unknown(r);
    case CMD_PROTECT:
        return n >= 1 ? protect(p[0], r) : unknown(r);
    case CMD_SET_WRITE_REGION:
        if (n == 8) {
            wr_addr = be32(p);
            wr_len = be32(p + 4);
            if (wr_len > UINT32_MAX - wr_addr) {
                wr_len = 0;
                return unknown(r);
            }
        } else {
            return unknown(r);
        }
        return reply1(r, CMD_SET_WRITE_REGION, 0x01);
    case CMD_SET_READ_REGION:
        if (n < 8)
            return unknown(r);
        rd_addr = be32(p);
        rd_len = be32(p + 4);
        if (rd_len > UINT32_MAX - rd_addr) {
            rd_len = 0;
            return unknown(r);
        }
        return reply1(r, CMD_SET_READ_REGION, 0x01);
    case CMD_PROGRAM:
        return n >= 1 ? program(p[0], r) : unknown(r);
    default:
        return unknown(r);
    }
}

bool wch_data_wanted(void)
{
    return wch_flash_wants_data();
}

void wch_data_out(const uint8_t *buf, uint16_t len)
{
    wch_flash_data(buf, len);
}

void wch_task(void)
{
    uint8_t ack[4];
    if (wch_flash_ack_pending(ack) && wch_usb_data_in(ack, 4))
        wch_flash_ack_sent();
    if (!reading || wch_usb_data_in_busy())
        return;
    uint8_t buf[WCH_PACKET_SIZE];
    uint32_t n = rd_len - rd_pos;
    if (n > sizeof buf)
        n = sizeof buf;
    bool run;
    if (!same_target() || !rvdm_begin(&run)) {
        reading = false;
        return;
    }
    for (uint32_t i = 0; i < n;) {
        uint32_t addr = rd_addr + rd_pos + i;
        uint32_t w = 0;
        if (!rvdm_mem_read32(addr & ~3u, &w)) {
            reading = false;
            rvdm_end(run);
            return;
        }
        for (unsigned b = addr & 3u; b < 4 && i < n; ++b) {
            /* ReadMemory on EP82 sends each complete word MSB first.
             * Index from the requested start, including unaligned reads.
             * Leave a non-standard short tail in address order. A packet
             * is 64 bytes, so only the last one can have a partial word. */
            buf[i < (n & ~3u) ? (i ^ 3u) : i] = (uint8_t)(w >> (8 * b));
            ++i;
        }
    }
    if (!rvdm_end(run)) {
        reading = false;
        return;
    }
    if (!wch_usb_data_in(buf, (uint16_t)n))
        return;
    rd_pos += n;
    if (rd_pos >= rd_len)
        reading = false;
}
