// AArch64, stream_00. All origins are VAs. No linker, relocation or new BSS.
// Only reached from the instruction sites checked by build.py.
.text
.equ base, 0x013d4e4c
start:

    // Same x1 = 0x029a3000 + 0x77ec8. Capture with the original LR,
    // after x20 was saved and before any possible debug logging.
    adrp x1, #0x1646000
    b capture
capture_done:
    add x1, x1, #0xec8

.org 0x01419a64 - base
    // Reserve two zero words in the refresh frame for this invocation only.
    strh wzr, [sp, #0x46]             // original adjacent byte clears
    str xzr, [sp, #0x30]

    // Two original pairs of zero arguments, with one extra load each.
    // x21/x22 survive the intervening calls per AAPCS64.
.org 0x01419dbc - base
    ldr x21, [sp, #0x58]              // refresh caller's saved LR
    ldp w0, w1, [sp, #0x30]
.org 0x01419dcc - base
    ldr w22, [x19, #0x690]            // before vendor refresh
    ldp w0, w1, [sp, #0x30]

.org 0x0141a290 - base
    // Non-Movie: w0 is still eRecordMode. Movie enters via 0x141a868.
    bl . + (0x014078bc - base - (. - start))
    b . + (0x0141a29c - base - (. - start))
commit:
    bl . + (0x013d67f0 - base - (. - start))

.org 0x0141b89c - base
    cbz w0, mode_pair

.org 0x0141c3b4 - base
    // When 0x54f == 1, the vendor would round 48/50 to 60 and
    // 80 to 60, 100/120 to 125. Protect a matched follow or its manual handoff.
    ldr w1, [sp, #0x30]
    cbnz w1, . + (0x0141b894 - base - (. - start))
    bl . + (0x013d67f0 - base - (. - start))
    b . + (0x0141b894 - base - (. - start))
mode_pair:
    adrp x0, #0x1560000               // 0x0297c000 - 0x0141c000
    ldp w0, w1, [x0, #0x28]          // original adjacent mode, option

// 0x1422828 still computes the vendor choice first. Repack its duplicate
// selector calls to fit the volatile overlay in the original function.
.macro call_va dest
    bl . + (\dest - base - (. - start))
.endm
.org 0x0142283c - base
    adrp x19, #0x15f4000             // 0x02a16000
    ldr w0, [x19, #0x1b0]
    call_va 0x011f68d8
    mov w1, #0
    call_va 0x011f3604
    mov w20, w0
    ldr w22, [x19, #0x1b0]
    bl silent
    mov w0, w22
    call_va 0x011f6978
    mov w22, w0
    ldr w19, [x19, #0x1b0]
    bl silent
    mov w0, w19
    call_va 0x011f6938
    adrp x1, #0x155a000              // 0x0297c000
    ldp w1, w2, [x1, #0x28]
    cmp w1, #0x12
    b.eq bulb_mode
    cbnz w20, manual
    mov w0, #0
    b resolved
manual:
    cmp w1, #0x22
    ccmp w2, #2, #4, ne
    b.eq read_speed
    cmp w1, #0x24
    ccmp w2, #3, #4, ne
    b.ne fallback
    mov w0, w22
    b read_speed
bulb_mode:
    mov w0, #0x948
read_speed:
    mov w1, #0
    call_va 0x011f3604
    mov w19, w0
    b temporary
fallback:
    mov w19, #1                    // mode 0x12 already took bulb_mode
temporary:
    mov w3, w19                       // base preference, before transient copy
    adrp x0, #0x15f4000
    ldr w1, [x0, #0x88]
    cbz w1, normal
    ldr w19, [x0, #0x8c]
normal:
    mov w0, #-1
    cbz w19, resolved
    call_va 0x01422814
    sub w19, w19, #1
    add w0, w19, w0
resolved:
    // Only the Movie commit consumes the extra caller-saved results.
    // w1: retained shutter or zero, w2: stock REC-1, w3: identity.
    mov w1, #0
    sub w2, w0, #1
    adrp x19, #0x9d3000              // 0x01df5000 (initialized RW)
    ldr w20, [x19, #0xffc]
    adrp x21, #0x155a000
    ldp w22, w4, [x21, #0x28]
    cmp w22, #0x2d
    b.ne forget
    orr w3, w4, w3, lsl #16
    ldr w22, [x21, #0x690]
    orr w3, w3, w22, lsl #8
    cbz w20, read_done
    cmp w2, #74
    ldr w22, [x21, #0x910]
    cbnz w22, forget
    adrp x22, #0x15f4000
    ldr w22, [x22, #0x180]
    ccmp w22, #1, #0, ls              // valid manual REC and HS off
    b.ne forget
    // High byte zero: the user owns the shutter. Keep the vendor result
    // (w0), marking it exact only while option, FPS and preference match.
    cmp w3, w20
    b.eq exact
    ldr w22, [x21, #0x18c]
    // 0x1417814 resets the live shutter to REC 1 during mode rebuild.
    cmp w22, #1
    b.ne compare_live
    lsr w22, w20, #24
compare_live:
    orr w21, w3, w22, lsl #24
    cmp w21, w20
    b.ne forget
    mov w0, w22
exact:
    mov w1, w0
    b read_done
forget:
    cbz w20, read_done
    str wzr, [x19, #0xffc]
read_done:
    ldp x19, x20, [sp, #0x10]
    ldp x21, x22, [sp, #0x20]
    ldp x29, x30, [sp], #0x30
    ret
stamp:
    orr w3, w3, w0, lsl #24
    adrp x20, #0x9d3000
    str w3, [x20, #0xffc]
    str w0, [sp, #0x30]
    b commit
end_getter:

.org 0x014229bc - base
    adrp x19, #0x15f4000
    ldr w23, [x19, #0x1b0]
    bl silent
    mov w0, w23
    call_va 0x011f6978
    mov w23, w0
    ldr w19, [x19, #0x1b0]
    bl silent
    mov w0, w19
    call_va 0x011f6938
    mov w19, w0
    b . + (0x01422a30 - base - (. - start))
silent:
    stp x29, x30, [sp, #-16]!
    mov x29, sp
    mov w1, #0
    mov w0, #0x883
    call_va 0x011f3604
    mov w3, #0
    mov w2, #1
    mov w1, w0
    mov w0, #0x883
    call_va 0x011f59d4
    mov w1, w0
    ldp x29, x30, [sp], #16
    ret
handoff:
    ldr w0, [x3, #0xffc]
    cbz w0, . + (0x01422a84 - base - (. - start))
    // Little-endian: keep option/FPS, replace preference and clear the
    // automatic target together. A normal REC fits in the low byte of w1.
    strh w1, [x3, #0xffe]
    b . + (0x01422a84 - base - (. - start))
end_silent:

.org 0x01422a58 - base
    // Temporary copies do not count as a manual command.
    adrp x3, #0x15f4000
    ldr w0, [x3, #0x88]
    cbnz w0, temporary_save
    adrp x3, #0x9d3000
    b handoff
temporary_save:
    str w1, [x3, #0x8c]

.org 0x016ea6ec - base
movie:
    // Original Movie-only edge after 0x1407084. Reproduce the two calls
    // of 0x14078bc, inserting a one-shot filter *between* them.
    bl . + (0x01422828 - base - (. - start))
    str w1, [sp, #0x30]
    cmp w2, #74                       // same domain as 0x15e6b30
    b.hi submit                       // Auto=0, BULB=-1, invalid
    b filter

.org 0x016eb724 - base
capture_lr: .word 0x0301b6d4

.org 0x016eb7dc - base
capture:
    // Accept exactly 0x301b6d4 (FPS) and 0x301b9c4 (pixel mode).
    ldr w20, capture_lr
    sub x20, x30, x20
    cbz x20, save_old
    sub x20, x20, #0x2f0
    cbnz x20, exit_capture
save_old:
    adrp x20, #0x1291000
    ldr w20, [x20, #0x690]
    str w20, [sp, #0x68]              // 0x20 + dispatcher's unused 0x48
exit_capture:
    b capture_done

.org 0x016eb8e4 - base
snapshot:
    // The two matching post-commit sites are 0x301b7e0 and 0x301ba58.
    ldr w20, refresh_lr
    sub x21, x21, x20
    cbz x21, from_dispatch
    sub x21, x21, #0x278
    cbnz x21, refresh
from_dispatch:
    ldr w22, [sp, #0xb8]             // 0x50 + 0x20 + 0x48
refresh:
    b . + (0x01405e1c - base - (. - start))

.org 0x016ebab8 - base
speeds:
    .byte 0, 0, 43, 43, 44, 45, 48, 49

.org 0x016ebc84 - base
filter:
    // x19 = 0x0297c000, w22 = old FPS minus one. Each CCMP false
    // result fails the next condition. The input in w0 survives bypass.
    ldr w21, [x19, #0x2c]
    sub w21, w21, #2
    cmp w21, #1                        // LS iff S or M
    adrp x20, #0x132b000              // 0x02a16000 - 0x016eb000
    ldr w20, [x20, #0x180]
    ccmp w20, #1, #0, ls              // eHsMovieMode OFF
    ldr w20, [x19, #0x910]
    ccmp w20, #0, #0, eq              // high-frequency flickerless OFF
    ldr w21, [x19, #0x690]
    sub w21, w21, #1
    ccmp w22, #5, #2, eq              // previous FPS in 1..6
    ccmp w22, w21, #4, ls              // real transition
    ccmp w21, #5, #2, ne               // new FPS in 1..6
    b.hi submit
    b select

.org 0x016ebe94 - base
refresh_lr: .word 0x0301b7e0

.org 0x016f53f0 - base
select:
    adr x20, speeds + 2
    ldrb w0, [x20, w21, uxtw]
    b stamp
submit:
    b commit
