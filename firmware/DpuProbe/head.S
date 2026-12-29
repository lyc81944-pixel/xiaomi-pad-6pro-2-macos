// SPDX-License-Identifier: BSD-2-Clause-Patent
// 小米平板 6 Pro (liuqin) 纯内存只读 DPU/DSI 刷新率探测镜像启动汇编：
//   - 标准 ARM64 Linux Image 头部（兼容高通 ABL header v4 + Image.gz-dtb）
//   - 自重定位 PIE 支持，运行位置无关
//   - 带异常恢复机制的安全 32 位 MMIO 读取（同步 Data Abort 与 SError 均不会静默重启）

	.section .head, "ax"
	.globl _head
_head:
	b	begin
	.long	0
	.quad	0xa7100000		// 与 BootShim / StartStage 一致的 text_offset
	.globl image_bytes
image_bytes:
	.quad	probe_end - _head	// 镜像解压后的总占用字节数（含数据与栈）
	.quad	0, 0, 0, 0
	.ascii	"ARM\x64"
	.long	0
	.fill	0x100 - 0x40, 1, 0

	.section .text, "ax"
begin:
	mov	x19, x0			// 保存 ABL 传入的 FDT 物理地址
	msr	daifset, #15		// 初始屏蔽所有中断与异步异常

	// 检查运行级别（高通 Gunyah 下固定在 EL1）
	mrs	x9, CurrentEL
	lsr	x9, x9, #2
	and	x9, x9, #3
	cmp	x9, #1
	b.ne	halt_forever

	// 若进入前 MMU/Cache 意外已开，先安全关闭以便自重定位与新建页表
	mrs	x9, sctlr_el1
	tbz	x9, #0, 0f
	mov	x14, #0x1005		// M, C, I
	bic	x9, x9, x14
	dsb	sy
	msr	sctlr_el1, x9
	isb
	tlbi	vmalle1
	ic	iallu
	dsb	sy
	isb

0:	// 设置临时栈指针
	adrp	x9, stack_end
	add	x9, x9, :lo12:stack_end
	mov	sp, x9

	// 清理 ABL 写入镜像时可能残留在缓存中的行
	bl	drop_probe

	// 对所有 R_AARCH64_RELATIVE 重定位项叠加实际加载基址
	adrp	x20, _head
	adrp	x10, rela_start
	add	x10, x10, :lo12:rela_start
	adrp	x11, rela_end
	add	x11, x11, :lo12:rela_end
1:	cmp	x10, x11
	b.hs	2f
	ldp	x12, x13, [x10], #16	// offset, info
	ldr	x14, [x10], #8		// addend
	cmp	x13, #1027		// R_AARCH64_RELATIVE
	b.ne	1b
	add	x14, x14, x20
	str	x14, [x20, x12]
	b	1b

2:	bl	drop_probe
	ic	iallu
	dsb	sy
	isb

	// 安装 EL1 异常向量表
	adrp	x9, vectors
	add	x9, x9, :lo12:vectors
	msr	vbar_el1, x9
	isb

	// 进入 C 主函数：probe_main(fdt, image_base)
	mov	x0, x19
	mov	x1, x20
	bl	probe_main

halt_forever:
	wfe
	b	halt_forever

// 清理整个探测镜像范围的 D-Cache，确保开/关 MMU 前后内存一致
drop_probe:
	adrp	x10, _head
	adrp	x11, probe_end
	add	x11, x11, :lo12:probe_end
	mrs	x12, ctr_el0
	ubfx	x12, x12, #16, #4
	mov	x13, #4
	lsl	x12, x13, x12
1:	dc	civac, x10
	add	x10, x10, x12
	cmp	x10, x11
	b.lo	1b
	dsb	sy
	ret

// 带异常恢复的安全 32 位 MMIO 读取：
//   int probe_safe_read32(uint64_t addr, uint32_t *out)
//   返回 0 表示成功；返回 -1 表示发生 Sync Abort 或 SError（详情写入 g_last_fault_*）
	.globl probe_safe_read32
probe_safe_read32:
	mov	x2, #0
	dsb	sy
	isb
	msr	daifclr, #4		// 临时解除 SError 屏蔽，让异步总线错误在当前屏障点即刻落网
	isb
probe_safe_read_start:
	ldr	w3, [x0]
	dsb	sy
	isb
probe_safe_read_end:
	msr	daifset, #4		// 恢复屏蔽 SError
	isb
	str	w3, [x1]
	mov	x0, #0
	ret

// 带异常恢复的安全 32 位 MMIO 写入（仅用于必要时临时开启并复原统计计数器）：
//   int probe_safe_write32(uint64_t addr, uint32_t val)
	.globl probe_safe_write32
probe_safe_write32:
	dsb	sy
	isb
	msr	daifclr, #4
	isb
probe_safe_write_start:
	str	w1, [x0]
	dsb	sy
	isb
probe_safe_write_end:
	msr	daifset, #4
	isb
	mov	x0, #0
	ret

probe_safe_read_fault:
	msr	daifset, #4
	isb
	cbz	x1, 1f
	str	wzr, [x1]
1:	mov	x0, #-1
	ret

probe_safe_write_fault:
	msr	daifset, #4
	isb
	mov	x0, #-1
	ret

// 公共异常入口：x13 保存异常类别（0=Sync, 1=IRQ, 2=FIQ, 3=SError）
// 注意：在安全读/写窗口内恢复时，绝不能破坏调用者寄存器 x0/x1/x19..x30/sp
handle_exception_sync:
	stp	x10, x11, [sp, #-32]!
	stp	x12, x13, [sp, #16]
	mov	x13, #0
	b	handle_exception_common

handle_exception_irq:
	stp	x10, x11, [sp, #-32]!
	stp	x12, x13, [sp, #16]
	mov	x13, #1
	b	handle_exception_common

handle_exception_fiq:
	stp	x10, x11, [sp, #-32]!
	stp	x12, x13, [sp, #16]
	mov	x13, #2
	b	handle_exception_common

handle_exception_serror:
	stp	x10, x11, [sp, #-32]!
	stp	x12, x13, [sp, #16]
	mov	x13, #3

handle_exception_common:
	mrs	x10, elr_el1
	adrp	x11, probe_safe_read_start
	add	x11, x11, :lo12:probe_safe_read_start
	cmp	x10, x11
	b.lo	check_write_window
	adrp	x11, probe_safe_read_end
	add	x11, x11, :lo12:probe_safe_read_end
	cmp	x10, x11
	b.hi	check_write_window
	adrp	x12, probe_safe_read_fault
	add	x12, x12, :lo12:probe_safe_read_fault
	b	recover_window

check_write_window:
	adrp	x11, probe_safe_write_start
	add	x11, x11, :lo12:probe_safe_write_start
	cmp	x10, x11
	b.lo	fatal_exception
	adrp	x11, probe_safe_write_end
	add	x11, x11, :lo12:probe_safe_write_end
	cmp	x10, x11
	b.hi	fatal_exception
	adrp	x12, probe_safe_write_fault
	add	x12, x12, :lo12:probe_safe_write_fault

recover_window:
	// 命中安全访问异常窗口：记录 ESR/FAR/ELR/KIND 并重定向返回至恢复点
	adrp	x11, g_last_fault_elr
	add	x11, x11, :lo12:g_last_fault_elr
	str	x10, [x11]
	msr	elr_el1, x12
	mrs	x12, esr_el1
	adrp	x11, g_last_fault_esr
	add	x11, x11, :lo12:g_last_fault_esr
	str	x12, [x11]
	mrs	x12, far_el1
	adrp	x11, g_last_fault_far
	add	x11, x11, :lo12:g_last_fault_far
	str	x12, [x11]
	adrp	x11, g_last_fault_kind
	add	x11, x11, :lo12:g_last_fault_kind
	str	x13, [x11]

	ldp	x12, x13, [sp, #16]
	ldp	x10, x11, [sp], #32
	eret

fatal_exception:
	// 非安全读窗口内的致命异常：将现场交给 C 函数打印在屏幕并停机
	mrs	x0, esr_el1
	mrs	x1, far_el1
	mrs	x2, elr_el1
	mov	x3, x13
	adrp	x9, fault_stack_end
	add	x9, x9, :lo12:fault_stack_end
	mov	sp, x9
	bl	probe_fatal_fault
	b	halt_forever

	// 标准 AArch64 EL1 异常向量表（16 项，每项 128 字节，2048 字节对齐）
	.balign	2048
vectors:
	// Current EL with SP0
	b	handle_exception_sync
	.balign	128
	b	handle_exception_irq
	.balign	128
	b	handle_exception_fiq
	.balign	128
	b	handle_exception_serror
	.balign	128
	// Current EL with SPx
	b	handle_exception_sync
	.balign	128
	b	handle_exception_irq
	.balign	128
	b	handle_exception_fiq
	.balign	128
	b	handle_exception_serror
	.balign	128
	// Lower EL using AArch64
	b	handle_exception_sync
	.balign	128
	b	handle_exception_irq
	.balign	128
	b	handle_exception_fiq
	.balign	128
	b	handle_exception_serror
	.balign	128
	// Lower EL using AArch32
	b	handle_exception_sync
	.balign	128
	b	handle_exception_irq
	.balign	128
	b	handle_exception_fiq
	.balign	128
	b	handle_exception_serror
	.balign	128

	.section .data, "aw"
	.balign	8
	.globl g_last_fault_esr, g_last_fault_far, g_last_fault_elr, g_last_fault_kind
g_last_fault_esr:	.quad	0
g_last_fault_far:	.quad	0
g_last_fault_elr:	.quad	0
g_last_fault_kind:	.quad	0

	.balign	16
	.fill	32768, 1, 0
stack_end:
	.balign	16
	.fill	8192, 1, 0
fault_stack_end:
