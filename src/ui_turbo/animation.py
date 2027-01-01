"""GFX100 II Section 6 one-shot animation policy, applied after vendor decoding."""

# One join (0x05FE6FAC) handles both compiled durations and nonzero overrides
# read by the firmware. Validate the defaults without rewriting the settings.
_DURATIONS = {
    0x05FE6760: 280, 0x05FE6CF8: 140,  # through
    0x05FE67BC: 240, 0x05FE6818: 120,  # value / value OK slide
    0x05FE6874: 280, 0x05FE68D0: 140,  # child
    0x05FE6974: 280, 0x05FE69D0: 280,  # value OK blink / blink
    0x05FE6A10: 280, 0x05FE6A90: 150,  # drawer / zoom
    0x05FE6BE0: 500, 0x05FE6F20: 500,  # fades
    0x05FE6C48: 100, 0x05FE6C94: 760,  # cursor / freeze
}
_TIMING = 0x00EF9000
_INITIAL_STEP = 0x00EF9040
_CANCEL_STEP = 0x00EF9080
# w19 is the resolved engine kind (menu requests 1, 4, 8 map to 2, 5, 3).
# Only value, child, through, drawer slides and explanation zoom interpolate.
_MOTION = (2, 3, 5, 6, 11, 12, 14, 16)


def apply(p, mode: str, single: bool) -> None:
    if mode not in ("instant", "fast"):
        raise ValueError("Expected instant or fast animation policy")
    for site, duration in _DURATIONS.items():
        p.check(site, f"mov w20, #{duration}")
    p.check(0x05FE6A44, "mov w12, #1")
    p.check(0x05FE6A50, "mov w20, #5000")
    p.check(0x05FE6FA8, "str w12, [sp]")
    p.check(0x063ED130, "b.ls #0x63ed438")
    p.check(0x063ED148, "strh w25, [x0, #0xe62]")
    p.check(0x063ED160, "str w1, [x0, #0x14]")
    p.check(0x063ECED0, "cmp w1, w0")
    p.check(0x063ECEF0, "blr x0")
    p.check(0x05FE5FBC, "str w0, [x19, #0x1bc]")

    if mode == "instant":
        # Kind 15 is a repeating five-second vertical scroll. Preserve the
        # original minimum and timing path for it. The stack flag is copied to +0x14.
        p.replace(0x063ED12C, "cmp w25, #29", f"b #{_TIMING:#x}")
        p.stub(_TIMING, """
            ldr w0, [sp, #0x50]
            cbnz w0, 1f
            mov w25, #1
            b @0x63ed144
        1:
            cmp w25, #29
            b @0x63ed130
        """)
    else:
        # Filter after duration overrides. Use a 64-bit shift so kinds
        # 32..39 cannot alias low-numbered slides. 1 ms selects the stock
        # one-step path on both clocks, with the one-based start below.
        p.check(0x05FE670C, "mov w19, w0")
        p.check(0x05FE6F7C, "str w19, [x11, #0x1c4]")
        p.check(0x063ED12C, "cmp w25, #29")
        p.check(0x063ED43C, "mov w1, #1")
        p.check(0x063ED440, "strh w1, [x0, #0xe62]")
        mask = sum(1 << kind for kind in _MOTION)
        p.replace(0x05FE6FAC, "mov w5, w20", f"b #{_TIMING:#x}")
        p.stub(_TIMING, f"""
            mov w5, w20
            cbnz w12, 2f
            movz w5, #{mask & 0xffff}
            movk w5, #{mask >> 16}, lsl #16
            lsr x5, x5, x19
            tbnz w5, #0, 1f
            mov w5, #1
            b 2f
        1:  mov w5, #64
        2:  b @0x5fe6fb0
        """)
        # On cancellation the firmware compares the count of frames already
        # rendered with N. Convert the next 1-based sample to that count,
        # so cancelling just before the last frame still snaps to the end.
        p.check(0x063ECFB4, "cmp w0, w1")
        p.check(0x063ECFB8, "b.hs #0x63ecfe0")
        p.replace(0x063ECFB0, "ldrh w0, [x0, #0x18]", f"b #{_CANCEL_STEP:#x}")
        p.stub(_CANCEL_STEP, """
            ldr w2, [x0, #0x14]
            ldrh w0, [x0, #0x18]
            cbnz w2, 1f
            sub w0, w0, #1
        1:
            b @0x63ecfb4
        """)

    if single:
        # Also scales the recurring scroll when one-shots are instant.
        p.replace(0x063ED134, "mov w0, #0x8889", "lsr w25, w25, #4")
        p.replace(0x063ED138, "movk w0, #0x8888, lsl #16", "b #0x63ed144")

    # Sample one-shots at 1..N. After increment, skip done while N >= cur
    # in fast mode. Instant reaches N+1 on its first and only submit.
    p.replace(0x063ED184, "strh wzr, [x0, #0x18]", f"b #{_INITIAL_STEP:#x}")
    p.stub(_INITIAL_STEP, """
        ldr w1, [x0, #0x14]
        cmp w1, #0
        cset w1, eq
        strh w1, [x0, #0x18]
        b @0x63ed188
    """)
    cond = "hi" if mode == "instant" else "hs"
    p.replace(0x063ECED4, "b.ne #0x63ecdc4", f"b.{cond} #0x63ecdc4")

    # BLINK toggles visibility when (step+1) % period == 0. The original
    # period hides the only frame in both policies.
    p.replace(0x063ED350, "mov w2, #2", "mov w2, #6")
