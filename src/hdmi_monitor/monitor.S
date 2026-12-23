// GFX100 II Open Gate HDMI 4:3 centered monitoring (Slot 2 RAM-only).
// In the Section 5 install chain, preserve w19 and x30, then branch to `next_target` (or ret).
.text
install:
    cbnz w19, next
    ldr w1, site
    adr x6, expected
    ldp x2, x3, [x1]
    ldp x4, x5, [x6]
    cmp x2, x4
    ccmp x3, x5, #0, eq
    b.ne next
    ldp x2, x3, [x1, #16]
    ldp x4, x5, [x6, #16]
    cmp x2, x4
    ccmp x3, x5, #0, eq
    b.ne next
    ldr w2, branch
    str w2, [x1]
    dc cvac, x1
    dsb ish
    ic ivau, x1
    dsb ish
    ic ialluis
    dsb ish
    isb
next:
    b next_target

// MOVDC reads one 36-byte destination record from x1 + 36*w19.
// w0 and w2 are overwritten immediately after the replaced instruction.
// Never modify the shared table, source descriptor, or frame pointers.
select_window:
    ldr w0, [sp, #0x6c]         // display channel
    cmp w0, #2
    b.ne original
    ldr w0, movie_page
    ldr w2, [x0, #0x28]
    cmp w2, #0x2d               // Movie
    b.ne original
    ldr w2, [x0, #0x13c]
    cmp w2, #15                 // 35mm 4.8K
    b.ne original
    ldr w2, [x0, #0x144]
    cmp w2, #1                  // donor slot 3:2
    b.ne original
    ldr w2, [x0, #0x690]
    sub w2, w2, #1
    cmp w2, #3                  // 23.98 / 24 / 25 / 29.97
    b.hi original
    ldr w2, [x0, #0x6e4]
    cbnz w2, original           // eModeHdmiRawOut must be OFF
    ldr w0, [sp, #0x90]
    cmp w0, #7                  // exclude unknown timings, interlace and SD
    b.hi original
    ldr w0, [sp, #0x8c]
    cmp w0, #1                  // type 0 = FHD, 1 = UHD
    b.hi original
    adr x1, windows
    mov w19, w0
original:
    mov w19, w19
    b resume
code_end:
.balign 8
site: .word 0x034cc930
branch: .word 0
movie_page: .word 0x0297c000
windows:
    .word 240, 0, 1440, 1080, 0, 0, 0, 0, 0
    .word 480, 0, 2880, 2160, 0, 0, 0, 0, 0
.balign 8
expected: .space 32
