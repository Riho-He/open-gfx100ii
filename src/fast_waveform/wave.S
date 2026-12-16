// GXUP0006 Slot 2 Fast Waveform patch (30 ms / up to 30 fps).
// - Default (standalone): runs stock Section 5 loader first, verifies 32-byte fingerprint, installs branch.
// - With TAIL_INSTALL=1 (chained after the oversampling helper): leaf tail-call; caller already ran load_section5
//   and preserves its status in w19; x30 holds return address to the trampoline epilogue.
.text
install:
.ifdef TAIL_INSTALL
    cbnz w19, done
.else
    stp x29, x30, [sp, #-16]!
    mov x29, sp
    bl load_section5
    cbnz w0, done
.endif

    // Compare 32 bytes including the version-specific BL to the 16-bit reader.
    // Preserve w0 (standalone) or w19 (tail-chained). Never change a partial or foreign sequence.
    ldr w1, site_base
    adr x6, expected
    ldp x2, x3, [x1]
    ldp x4, x5, [x6]
    cmp x2, x4
    ccmp x3, x5, #0, eq
    b.ne done
    ldp x2, x3, [x1, #16]
    ldp x4, x5, [x6, #16]
    cmp x2, x4
    ccmp x3, x5, #0, eq
    b.ne done
    add x1, x1, #12
    ldr w2, new_branch
    str w2, [x1]
    dc cvac, x1
    dsb ish
    ic ivau, x1
    dsb ish
    ic ialluis
    dsb ish
    isb
done:
.ifndef TAIL_INSTALL
    ldp x29, x30, [sp], #16
.endif
    ret

// Only Waveform reaches this instruction. The stock CMP overwrites NZCV.
// No calls, data writes, scratch registers or stack use on the display path.
.if (WAVE_MS != 30) && (WAVE_MS != 60)
    .error "Unsupported Waveform interval"
.endif
wave_limit:
    and w1, w0, #0xffff
    cmp w1, #WAVE_MS
    b.ls resume
    mov w1, #WAVE_MS
resume:
    b wave_continue
code_end:
    .balign 8
site_base:
    .word 0x034dc9a0
new_branch:
    .word 0
expected:
    .space 32
