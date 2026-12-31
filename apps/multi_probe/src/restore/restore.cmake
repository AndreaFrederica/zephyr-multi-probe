# SPDX-License-Identifier: Apache-2.0
# The worker must have no references to the Zephyr image it replaces. Link
# against a private 32 KiB SRAM region, without libc or the application stack.
set(rdir ${CMAKE_CURRENT_LIST_DIR})
set(worker ${CMAKE_CURRENT_BINARY_DIR}/linke-restore)
get_filename_component(restore_compiler_dir "${CMAKE_C_COMPILER}" DIRECTORY)
get_filename_component(restore_toolchain "${restore_compiler_dir}" DIRECTORY)
add_custom_command(OUTPUT ${worker}.bin ${worker}.elf
  COMMAND ${CMAKE_C_COMPILER} -march=rv32imac_zicsr_zifencei -mabi=ilp32
          -msmall-data-limit=0 -mno-relax -ffreestanding -fno-builtin -nostdlib
          -fno-pie -fno-stack-protector -ffunction-sections -fdata-sections
          -fdebug-prefix-map=${restore_toolchain}=/sdk/toolchain
          -fdebug-prefix-map=${CMAKE_CURRENT_BINARY_DIR}=/build/restore
          -fdebug-prefix-map=${rdir}=/zephyr/apps/multi_probe/src/restore
          -std=c11 -Os -g -Wall -Wextra -Werror
          -Wl,--gc-sections,--no-relax,--no-undefined,--build-id=none
          -Wl,-T,${rdir}/sram.ld -o ${worker}.elf
          ${rdir}/usb.c ${rdir}/flash.c ${rdir}/transfer.c ${rdir}/sha256.c
  COMMAND ${CMAKE_OBJCOPY} -O binary ${worker}.elf ${worker}.bin
  DEPENDS ${rdir}/usb.c ${rdir}/flash.c ${rdir}/transfer.c ${rdir}/sha256.c
          ${rdir}/worker.h ${rdir}/sram.ld VERBATIM)
set_source_files_properties(${rdir}/launch.S PROPERTIES OBJECT_DEPENDS "${worker}.bin"
  COMPILE_DEFINITIONS "RESTORE_IMAGE=\"${worker}.bin\"")
target_sources(app PRIVATE ${rdir}/launch.S)
zephyr_linker_sources(SECTIONS ${rdir}/loader.ld)
