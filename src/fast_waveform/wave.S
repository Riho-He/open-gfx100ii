// GXUP0006 Slot 2 All-Scopes 30 fps patch (Waveform, White/RGB Parade, Vectorscope -> 30 ms / up to 30 fps).
// - Hooks 0x034DC9B0, the unique convergence point of Waveform (mode=1), White Parade (mode=2),
//   RGB Parade (mode=3), and Vectorscope (mode=4). OFF (mode=0) and invalid modes (>4) bypass 0x034DC9B0.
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

    // Compare 32 bytes [0x034DC9A0..0x034DC9C0) including the version-specific BL to the 16-bit reader.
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
    add x1, x1, #16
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

// All four active scopes converge at 0x034DC9B0 with w1 already masked to 16 bits.
// The stock ADRP at 0x034DC9B0 overwrote x0, and the stock CMP at 0x034DC9BC overwrites NZCV.
// No calls, data writes, scratch registers, FP/NEON, or stack use on the display path.
.if (WAVE_MS != 30) && (WAVE_MS != 60)
    .error "Unsupported Waveform interval"
.endif
wave_limit:
    cmp w1, #WAVE_MS
    b.ls resume
    mov w1, #WAVE_MS
resume:
    adrp x0, last_tick_page
    b wave_continue
code_end:
    .balign 8
site_base:
    .word 0x034dc9a0
new_branch:
    .word 0
expected:
    .space 32
