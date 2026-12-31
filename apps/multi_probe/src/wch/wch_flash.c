/*
 * CH32V2xx/3xx flash programming through the RISC-V debug module.
 *
 * The flash controller (register layout from the CH32V20x/30x reference
 * manual, procedure checked against the MIT licensed ch32fun driver) has an
 * STM32F1 style interface plus a "fast" mode on 256-byte pages: fast page
 * erase (FTER + STRT) and fast page program (FTPG: 64 words, each gated by
 * WRBSY, then PGSTRT). Standard halfword programming takes about 2.6 ms
 * per halfword and is not used. Hosts pad EP2 to 256 bytes. When the
 * declared region is shorter, preserve the existing end of the last page.
 *
 * Programming needs HCLK <= 60 MHz (datasheet, Fprog): when the target
 * runs from the PLL, the AHB prescaler is set to at least /4 for the
 * session and restored afterwards. The debug interface is clocked from
 * HCLK as well (at HCLK 2 MHz the link fails at full speed), so a slow
 * clock is left alone.
 *
 * Send status every 4096 bytes and at the end on EP 0x82. The status byte
 * is 04 for success, 03 for a programming error and 05 for a mismatch.
 *
 * SPDX-License-Identifier: MIT
 */
#include <string.h>
#include "wch.h"
#include "wch_flash.h"
#include "rvdm.h"
#include "rvswd.h"
#include "hal.h"

#define RCC_CFGR0       0x40021004u
#define SWS_MASK        (3u << 2)
#define SWS_PLL         (2u << 2)
#define HPRE_MASK       (0xFu << 4)
#define HPRE_DIV4       (0x9u << 4)

#define FLASH_BASE      0x40022000u
#define FLASH_KEYR      (FLASH_BASE + 0x04)
#define FLASH_STATR     (FLASH_BASE + 0x0C)
#define FLASH_CTLR      (FLASH_BASE + 0x10)
#define FLASH_ADDR      (FLASH_BASE + 0x14)
#define FLASH_MODEKEYR  (FLASH_BASE + 0x24)

#define KEY1            0x45670123u
#define KEY2            0xCDEF89ABu

#define CTLR_MER        (1u << 2)
#define CTLR_STRT       (1u << 6)
#define CTLR_LOCK       (1u << 7)
#define CTLR_FLOCK      (1u << 15)
#define CTLR_FTPG       (1u << 16)
#define CTLR_FTER       (1u << 17)
#define CTLR_BUFLOAD    (1u << 18)
#define CTLR_BUFRST     (1u << 19)
#define CTLR_PGSTRT     (1u << 21)

#define STATR_BSY       (1u << 0)
#define STATR_WRBSY     (1u << 1)
#define STATR_WRPRTERR  (1u << 4)
#define STATR_EOP       (1u << 5)

#define MAX_PAGE        256u
#ifdef CONFIG_PROBE_WCH_SWIO
#define SWIO_PAGE       64u
#define SWIO_ACK_EVERY  1024u
static uint32_t page_size, ack_every;
#define PAGE            page_size
#define ACK_EVERY       ack_every
#else
#define PAGE            MAX_PAGE
#define ACK_EVERY       4096u
#endif
#define ROUTINE_SIZE    512u

static enum { IDLE, ROUTINE, WRITING, PATCH } state;
static uint32_t routine_left;
static uint32_t base, total, received, acked_at;
/* An unaligned 32-bit instruction can straddle two Flash pages. */
static uint8_t page[2 * MAX_PAGE] __attribute__((aligned(4)));
static uint32_t fill;
static bool session, was_running, ack_due, failed, buffered;
static enum wch_transfer operation;
static uint32_t declared;
static uint32_t saved_cfgr0;

void wch_flash_init(void)
{
#ifdef CONFIG_PROBE_WCH_SWIO
    /* The user can only change wires between sessions. Latch geometry
     * once per new connection, independently of host speed hints. */
    bool single = wch_single_wire();
    page_size = single ? SWIO_PAGE : MAX_PAGE;
    ack_every = single ? SWIO_ACK_EVERY : 4096u;
#endif
    state = IDLE;
    session = false;
    ack_due = failed = false;
}

static bool rd(uint32_t a, uint32_t *v) { return rvdm_mem_read32(a, v); }
static bool wr(uint32_t a, uint32_t v) { return rvdm_mem_write32(a, v); }

static bool wait_idle(void)
{
    uint32_t t = hal_millis(), s;
    do {
        if (!rd(FLASH_STATR, &s))
            return false;
        if (!(s & STATR_BSY)) {
            if (s & (STATR_EOP | STATR_WRPRTERR))
                wr(FLASH_STATR, STATR_EOP | STATR_WRPRTERR);
            return !(s & STATR_WRPRTERR);
        }
    } while (hal_millis() - t < 2000u);
    return false;
}

static bool open_session(void)
{
    if (session)
        return true;
    if (!wch_flash_target(&buffered) || !rvdm_begin(&was_running))
        return false;
    session = true;
    uint32_t c;
#ifdef CONFIG_PROBE_WCH_SWIO
    if (PAGE == SWIO_PAGE) {
        /* V003 has a different clock tree. Do not alter its RCC. */
        saved_cfgr0 = 0xFFFFFFFFu;
    } else
#endif
    if (rd(RCC_CFGR0, &saved_cfgr0)) {
        /* only when running from the PLL: the debug interface runs on HCLK
         * too, and slowing an 8 MHz HSI clock down breaks the link */
        uint32_t h = saved_cfgr0 & HPRE_MASK;
        if ((saved_cfgr0 & SWS_MASK) == SWS_PLL && h < HPRE_DIV4)
        {
            if (!wr(RCC_CFGR0, (saved_cfgr0 & ~HPRE_MASK) | HPRE_DIV4))
                return false;
        }
        else
            saved_cfgr0 = 0xFFFFFFFFu;
    } else {
        saved_cfgr0 = 0xFFFFFFFFu;
        return false;
    }
    return wr(FLASH_KEYR, KEY1) && wr(FLASH_KEYR, KEY2) &&
           wr(FLASH_MODEKEYR, KEY1) && wr(FLASH_MODEKEYR, KEY2) &&
           rd(FLASH_CTLR, &c) && !(c & (CTLR_LOCK | CTLR_FLOCK));
}

static bool close_session_halted(bool stay_halted)
{
    if (!session)
        return true;
    session = false;
    /* Includes cancellation and a timeout between bursts. Never write
     * this session's clock or scratch registers to a different MCU. */
    if (!wch_confirm_target())
        return false;
    bool ok = wr(FLASH_CTLR, CTLR_LOCK | CTLR_FLOCK);
    if (saved_cfgr0 != 0xFFFFFFFFu)
        ok = wr(RCC_CFGR0, saved_cfgr0) && ok;
    return rvdm_end(ok && was_running && !stay_halted) && ok;
}

static bool ctlr_op(uint32_t bits)
{
    return wr(FLASH_CTLR, bits) && wr(FLASH_CTLR, bits | CTLR_STRT) &&
           wait_idle() && wr(FLASH_CTLR, 0);
}

bool wch_flash_mass_erase(void)
{
    bool ok = open_session() && ctlr_op(CTLR_MER);
    return close_session_halted(true) && ok;  /* never resume into erased flash */
}

/* The V003 and QingKe V3B FPEC latch each word with BUFLOAD. The V4 fast
 * path's WRBSY polling and PGSTRT bit do not exist on this device.
 * Follow the CH32V205 SDK's FLASH_ROM_WRITE sequence, with bounded
 * status checks and explicit write-protection error reporting. */
static bool write_buffered_page(uint32_t addr, const uint8_t *p)
{
    if (!wr(FLASH_CTLR, CTLR_FTPG) ||
        !wr(FLASH_CTLR, CTLR_FTPG | CTLR_BUFRST) || !wait_idle())
        return false;
    for (uint32_t i = 0; i < PAGE; i += 4) {
        uint32_t word = p[i] | ((uint32_t)p[i + 1] << 8) |
                        ((uint32_t)p[i + 2] << 16) | ((uint32_t)p[i + 3] << 24);
        if (!wr(addr + i, word) || !wr(FLASH_CTLR, CTLR_FTPG | CTLR_BUFLOAD) ||
            !wait_idle())
            return false;
    }
    return wr(FLASH_ADDR, addr) && wr(FLASH_CTLR, CTLR_FTPG | CTLR_STRT) &&
           wait_idle() && wr(FLASH_CTLR, 0);
}

static bool write_page(uint32_t addr, const uint8_t *p)
{
    /* V3B buffer loads must use the physical CodeFlash address. */
    if (buffered)
        addr |= 0x08000000u;
    /* fast page erase */
    if (!wr(FLASH_CTLR, CTLR_FTER) || !wr(FLASH_ADDR, addr) ||
        !wr(FLASH_CTLR, CTLR_FTER | CTLR_STRT) || !wait_idle() ||
        !wr(FLASH_CTLR, 0))
        return false;
    if (buffered)
        return write_buffered_page(addr, p);
    /* fast page program: 64 words into the page buffer (BSY stays set,
     * WRBSY gates each word), then PGSTRT */
    bool ok = wr(FLASH_CTLR, CTLR_FTPG) &&
              rvdm_mem_stream32(addr, p, PAGE / 4u, FLASH_STATR, STATR_WRBSY) &&
              wr(FLASH_CTLR, CTLR_FTPG | CTLR_PGSTRT) && wait_idle();
    return wr(FLASH_CTLR, 0) && ok;
}

static bool verify_page(uint32_t addr, const uint8_t *p, uint32_t len)
{
    for (uint32_t i = 0; i < len; i += 4) {
        uint32_t w, v;
        v = (uint32_t)p[i] | ((uint32_t)p[i + 1] << 8) |
            ((uint32_t)p[i + 2] << 16) | ((uint32_t)p[i + 3] << 24);
        uint32_t mask = len - i >= 4 ? UINT32_MAX : (1u << (8 * (len - i))) - 1;
        if (!rd(addr + i, &w) || ((w ^ v) & mask))
            return false;
    }
    return true;
}

/* Snapshot before the page erase. The first preserved byte can be in the
 * middle of a word. On a read failure the old page is left intact. */
static bool preserve_tail(uint32_t addr, uint32_t count)
{
    for (uint32_t i = count & ~3u; i < PAGE; i += 4) {
        uint32_t w;
        if (!rd(addr + i, &w))
            return false;
        for (unsigned int b = 0; b < 4; b++) {
            if (i + b >= count)
                page[i + b] = (uint8_t)(w >> (8 * b));
        }
    }
    return true;
}

/* WCH OpenOCD uses WriteNonFullPage for software breakpoints, including
 * Z1 on some V203 chips. Only permit a halfword-aligned EBREAK/C.EBREAK
 * insertion or removal. Preserve both surrounding pages, even if the
 * instruction crosses a boundary. Never resume from this operation.
 */
static bool patch_instruction(const uint8_t *data, uint32_t len)
{
    static const uint8_t ebreak[] = {0x73, 0x00, 0x10, 0x00};
    static const uint8_t c_ebreak[] = {0x02, 0x90};
    const uint8_t *trap = len == 2 ? c_ebreak : ebreak;
    uint32_t offset = base % PAGE;
    uint32_t first = (base | 0x08000000u) - offset;
    uint32_t bytes = offset + len > PAGE ? 2 * PAGE : PAGE;
    bool run;

    if (!wch_flash_region_allowed(base, len) || !rvdm_begin(&run))
        return false;
    bool ok = !run;
    for (uint32_t i = 0; ok && i < bytes; i += 4) {
        uint32_t word;
        ok = rd(first + i, &word);
        if (ok) {
            for (unsigned b = 0; b < 4; ++b)
                page[i + b] = (uint8_t)(word >> (8 * b));
        }
    }
    if (!rvdm_end(false) || !ok || (memcmp(data, trap, len) && memcmp(page + offset, trap, len)))
        return false;
    if (!memcmp(page + offset, data, len))
        return true;

    memcpy(page + offset, data, len);
    ok = open_session() && !was_running;
    for (uint32_t i = 0; ok && i < bytes; i += PAGE)
        ok = write_page(first + i, page + i) && verify_page(first + i, page + i, PAGE);
    if (ok)
        ok = rvdm_fence_i();
    return close_session_halted(true) && ok;
}

static bool patch_data(const uint8_t *data, uint32_t len)
{
    /* A breakpoint must not clear a debugger's pending command error.
     * rvdm_begin/end guard autoexec and preserve DATA0 and PROGBUF. */
    uint32_t status;
    if (len != declared || (len != 2 && len != 4) || (base & 1u) ||
        !rvdm_is_halted() || rvdm_read(DM_ABSTRACTCS, &status) != DMI_OK || (status & 0x1700u))
        return false;
    return patch_instruction(data, len);
}

void wch_flash_patch_start(uint32_t addr, uint8_t len)
{
#ifdef CONFIG_PROBE_WCH_SWIO
    /* wch_riscv_write_by_any_size keeps the Flash base for family 09.
     * WriteNonFullPage adds it a second time. Accept that spelling only
     * for V003 breakpoints. The normal region and live ID checks still
     * run on the complete instruction before any page can be erased. */
    if (PAGE == SWIO_PAGE && addr - 0x10000000u < 16u * 1024u)
        addr -= 0x08000000u;
#endif
    base = addr;
    declared = len;
    operation = WCH_WRITE_VERIFY;
    failed = ack_due = false;
    state = PATCH;
}

void wch_flash_routine_upload(void)
{
    state = ROUTINE;
    routine_left = ROUTINE_SIZE;
}

bool wch_flash_finish_short_routine(void)
{
    /* V317: hathach/openocd sends the unpadded 440-byte flash_opv317
     * (6 x 64 + 56). WCH OpenOCD sends its 448-byte flash_op317.
     * The caller has checked the attached family and the start command.
     */
    if (state != ROUTINE || (routine_left != ROUTINE_SIZE - 440u &&
                             routine_left != ROUTINE_SIZE - 448u))
        return false;
    routine_left = 0;
    state = IDLE;
    return true;
}

bool wch_flash_write_start(uint32_t addr, uint32_t len, enum wch_transfer op)
{
    /* CH32V2xx/3xx user flash and its zero-based boot alias only. Never
     * feed option byte, SRAM or peripheral addresses to a page operation.
     */
    uint32_t offset = addr >= 0x08000000u ? addr - 0x08000000u : addr;
    if (!len || (addr & (PAGE - 1u)) || offset >= 512u * 1024u || len > 512u * 1024u - offset)
        return false;
    if (state == WRITING && received == 0 && base == addr && declared == len &&
        operation == WCH_WRITE) {
        operation = op;
        return !failed;
    }
    if (session || state != IDLE)
        return false;
    operation = op;
    base = addr;
    declared = len;
    total = (len + PAGE - 1u) & ~(PAGE - 1u);
    received = acked_at = fill = 0;
    ack_due = failed = false;
    /* Defer unlocking until the data arrives. F11 in WCH-LinkUtility
     * starts with the same 02 07 preamble as OpenOCD programming. */
    state = WRITING;
    return true;
}

bool wch_flash_active(void)
{
    return state != IDLE;
}

bool wch_flash_write_end(void)
{
    bool ok = !failed && state == IDLE;
    if (state == WRITING || state == PATCH)
        failed = true;
    state = IDLE;
    ack_due = false;
    return close_session_halted(!ok) && ok;
}

bool wch_flash_detach(void)
{
    /* A failed F11 compare did not change flash. A failed or interrupted
     * program may have changed a reset vector and must not be resumed. */
    bool compare_failed = operation == WCH_COMPARE && failed;
    return wch_flash_write_end() || compare_failed;
}

bool wch_flash_wants_data(void)
{
    return state == ROUTINE || ((state == WRITING || state == PATCH) && !ack_due);
}

void wch_flash_data(const uint8_t *buf, uint16_t len)
{
    if (state == PATCH && !ack_due) {
        failed = !patch_data(buf, len);
        ack_due = true;
        return;
    }
    if (state == ROUTINE) {
        /* Do not round an overrun down to a complete routine. A malformed
         * upload stays invalid until end, detach or the session timeout. */
        if (routine_left > ROUTINE_SIZE || len > routine_left) {
            routine_left = UINT32_MAX;
            return;
        }
        routine_left -= len;
        if (!routine_left)
            state = IDLE;
        return;
    }
    if (state != WRITING)
        return;
    if (len > total - received || ack_due) {
        failed = true;
        wch_flash_write_end();
        return;
    }
    while (len) {
        uint32_t n = PAGE - fill;
        if (n > len)
            n = len;
        memcpy(&page[fill], buf, n);
        fill += n;
        buf += n;
        len -= n;
        received += n;
        if (fill == PAGE) {
            uint32_t a = base + received - PAGE;
            uint32_t count = received > declared ? PAGE - (received - declared) : PAGE;
            /* A host can pause between the command and EP02. Recheck
             * capacity and protection before consuming the first page.
             * Once the session owns the debug registers, use only DMI
             * to detect a different target between pages. */
            if (!failed) {
                failed = received == PAGE ? !wch_flash_region_allowed(base, declared) :
                                            !wch_confirm_target();
                if (failed)
                    close_session_halted(true);
            }
            if (!failed && operation == WCH_COMPARE) {
                bool run;
                if (!rvdm_begin(&run)) {
                    failed = true;
                } else {
                    bool match = verify_page(a, page, count);
                    failed = !rvdm_end(run) || !match;
                }
            } else if (!failed && (!open_session() || !preserve_tail(a, count) ||
                       !write_page(a, page) ||
                       ((operation == WCH_WRITE_VERIFY || buffered) && !verify_page(a, page, PAGE)))) {
                failed = true;
                close_session_halted(true);
            }
            fill = 0;
        }
    }
    /* Drain the rest of the current USB burst on failure, without touching
     * any further pages. Otherwise the host can block on OUT before it
     * gets to read the error. WCH OpenOCD only accepts status 02 or 04. */
    if (received - acked_at >= ACK_EVERY || received >= total) {
        /* MounRiver may omit 02 08. Report a restore/relock failure in
         * this final ACK, before it is queued on the IN endpoint. */
        if ((received >= total || failed) && !close_session_halted(failed))
            failed = true;
        acked_at = received;
        ack_due = true;
    }
}

bool wch_flash_ack_pending(uint8_t ack[4])
{
    if (!ack_due)
        return false;
    ack[0] = 0x41; ack[1] = 0x01; ack[2] = 0x01;
    ack[3] = !failed ? (state == PATCH ? 0x02 : 0x04) : operation == WCH_COMPARE ? 0x05 : 0x03;
    return true;
}

uint16_t wch_flash_optional_padding(void)
{
    /* Older WCH OpenOCD writes a full 4 KiB burst even for the last
     * partial block. New releases stop at the page boundary instead.
     * Both must receive the same final ACK. Never extend the flash range. */
    return ack_due && received == total && operation == WCH_WRITE ?
           (uint16_t)((0u - total) & (ACK_EVERY - 1u)) : 0;
}

void wch_flash_ack_sent(void)
{
    ack_due = false;
    if (state == PATCH)
        state = IDLE;
    if (state == WRITING && (received >= total || failed))
        state = IDLE;
}
