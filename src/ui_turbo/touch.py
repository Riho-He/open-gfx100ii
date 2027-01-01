"""Local UI timer edits. Leave shared timer services and persisted preferences intact."""

# Caller addresses of the OSD mute helper, including both retry paths in its callback.
OSD_CALLS = {
    500: (0x02FDC064, 0x02FDC72C),
    600: (0x02FCDCF4, 0x02FCDD00, 0x02FFB1AC, 0x02FFB6D0),
    800: (0x02FCD984, 0x02FCDC88, 0x02FEDEA0, 0x02FEE038),
}
# Only EEPROM[0x11BA9] * 10 calls. Other callers pass an explicit first delay.
REPEAT_TIMERS = (
    (0x02FF3280, (0x02E504A4, 0x02E6B4A0)),  # timer 0x5D
    (0x02FF4418, (0x02DD4580, 0x02E4798C, 0x02E6B8E4, 0x02FCCAD4)),  # 0x63
)
STUB = 0x00EFB000


def apply(p) -> None:
    delta = 8 if p.version == "2.51" else 0
    hw_start = 0x015891A0 + delta
    p.check(0x030D44F0, f"bl #{hw_start:#x}")
    p.check(0x02FCD804, "mov w3, #0x65")
    p.check(0x02FCD818, "bl #0x2f2e468")
    for ms, calls in OSD_CALLS.items():
        for call in calls:
            p.check(call, "bl #0x2fcd7ec")
            p.replace(call - 4, f"mov w0, #{ms}", "mov w0, #300")

    p.check(0x02FCDD5C, "mov w3, #0x68")
    p.check(0x02FCDD70, "bl #0x2f2e468")
    p.replace(0x02FCDD68, "mov w1, #400", "mov w1, #180")

    p.check(0x015C346C + delta, f"bl #{hw_start:#x}")
    p.check(0x015C3488 + delta, "mov w0, #25")
    p.replace(0x015C3468 + delta, "mov w0, #100", "mov w0, #50")

    # Cap both the initial value and subsequent runtime loads (10 ms units).
    # X4 is caller-saved and dead between two OS calls. X1 is still needed for
    # the remaining four products. Preserve zero (disabled) and shorter delays.
    p.data(0x01DCC398, 900, 500)
    p.check(0x0150FE1C, "adrp x3, #0x1dcc000")
    p.check(0x0150FE28, "mov w1, #10")
    p.check(0x0150FE2C, "mul w2, w2, w1")
    p.replace(0x0150FE30, "str w2, [x3, #0x398]", f"b #{STUB:#x}")
    p.stub(STUB, """
        mov w4, #500
        cmp w2, w4
        csel w2, w2, w4, ls
        str w2, [x3, #0x398]
        b @0x0150fe34
    """)

    # A 16 ms periodic event increments before the signed <= comparison.
    p.check(0x0150F6A0, "mov w0, #16")
    p.check(0x0150F6A4, f"bl #{hw_start:#x}")
    p.check(0x0150F6F8, "add w0, w0, #1")
    p.check(0x0150F704, "b.le #0x150fb14")
    p.replace(0x0150F700, "cmp w0, #3", "cmp w0, #2")

    for n, (timer, calls) in enumerate(REPEAT_TIMERS, 1):
        stub = STUB + n * 0x20
        # Tail-call the single-argument timer wrapper with its original LR.
        p.stub(stub, f"""
            mov w1, #60
            cmp w0, w1
            csel w0, w0, w1, ls
            b @{timer:#x}
        """)
        for call in calls:
            p.check(call - 24, "mov w0, #0x1ba9")
            p.check(call - 20, "movk w0, #1, lsl #16")
            p.check(call - 16, f"bl #{0x0158E25C + delta:#x}")
            p.check(call - 12, "and w0, w0, #0xff")
            p.check(call - 8, "mov w1, #10")
            p.check(call - 4, "mul w0, w0, w1")
            p.replace(call, f"bl #{timer:#x}", f"bl #{stub:#x}")
