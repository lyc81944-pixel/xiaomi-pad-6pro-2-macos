/* 裸机探测镜像链接脚本：将头部、代码、只读数据、重定位表、数据段、BSS 与栈打包为单一平坦镜像 */
ENTRY(_head)
SECTIONS {
  . = 0;
  .head : { *(.head) }
  .text : { *(.text .text.*) }
  .rodata : { *(.rodata .rodata.*) }
  .rela.dyn : { rela_start = .; *(.rela .rela.*) rela_end = .; }
  .data : ALIGN(4096) {
    *(.data .data.*)
    *(.got .got.plt)
    *(.bss .bss.* COMMON)
    . = ALIGN(4096);
    probe_end = .;
  }
  /DISCARD/ : {
    *(.dynsym) *(.dynstr) *(.hash) *(.gnu.hash) *(.dynamic)
    *(.interp) *(.comment) *(.note*) *(.eh_frame*) *(.ARM*)
  }
}
