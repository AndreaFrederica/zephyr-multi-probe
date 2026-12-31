/* SPDX-License-Identifier: Apache-2.0 */
/* Reserve one page for a transaction marker and keep the independent
 * loader beyond the end of every accepted stock release. */
.linke_recovery 0x0801d000 : {
    KEEP(*(.linke_recovery))
} > ROM
/* The QingKe zero-offset vector jumps to __start at offset 8. Place that
 * destination outside the replaceable body without changing the BSP. */
__start = linke_restore_reset;
ASSERT(ADDR(rom_start) == 0x08000000, "LinkE self-restore requires zero-offset XIP")
ASSERT(__start == 0x0801d100, "invalid LinkE reset guard")
ASSERT(linke_restore_launch == 0x0801d120, "invalid LinkE restore launcher")
ASSERT(SIZEOF(.linke_recovery) <= 0x2c00, "LinkE recovery exceeds Flash allocation")
