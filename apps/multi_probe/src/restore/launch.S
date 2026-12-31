/* SPDX-License-Identifier: Apache-2.0 */
	.option norvc
	.option norelax
	.section .linke_recovery,"ax",@progbits
	.fill 256, 1, 0xff
	.global linke_restore_reset
	.type linke_restore_reset, @function
linke_restore_reset:
	/* The only reset instructions in the body are the three words in
	 * page zero. Never depend on page one, SP or GP during recovery. */
	lui t0, 0x801d
	lw t0, 0(t0)
	li t1, 0x52504d31
	beq t0, t1, linke_restore_launch
	/* Normal path matches qingke_v4f/vector.S for a zero-offset XIP. */
	li a0, 0xf
	csrw mtvec, a0
	j __initialize
	.size linke_restore_reset, . - linke_restore_reset

	.global linke_restore_launch
	.type linke_restore_launch, @function
linke_restore_launch:
	csrci mstatus, 8
	li t0, 0xe000f000
	sw zero, 0(t0)              /* stop SysTick */
	la t0, linke_restore_blob
	la t1, .Lblob_end
	li t2, 0x20000000
	mv t3, t2
.Lcopy:
	lw t4, 0(t0)
	sw t4, 0(t2)
	addi t0, t0, 4
	addi t2, t2, 4
	bltu t0, t1, .Lcopy
	li sp, 0x20008000
.Lclear:
	sw zero, 0(t2)
	addi t2, t2, 4
	bltu t2, sp, .Lclear
	fence.i
	jr t3
	.size linke_restore_launch, . - linke_restore_launch
	.balign 4
	.global linke_restore_blob
linke_restore_blob:
	.incbin RESTORE_IMAGE
	.balign 4
.Lblob_end:
