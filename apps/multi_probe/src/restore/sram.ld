/* SPDX-License-Identifier: Apache-2.0 */
OUTPUT_ARCH("riscv")
ENTRY(restore_main)
MEMORY { RAM (rwx) : ORIGIN = 0x20000000, LENGTH = 32K }
SECTIONS {
    .code : {
        KEEP(*(.text.restore_main))
        *(.text .text.* .rodata .rodata.* .srodata .srodata.*)
        *(.data .data.* .sdata .sdata.*)
        . = ALIGN(4);
    } > RAM
    .bss (NOLOAD) : {
        *(.bss .bss.* .sbss .sbss.* COMMON)
        . = ALIGN(4);
    } > RAM
    ASSERT(restore_main == ORIGIN(RAM), "unexpected recovery entry")
    ASSERT(. <= 0x20007000, "leave 4 KiB for recovery stack")
}
