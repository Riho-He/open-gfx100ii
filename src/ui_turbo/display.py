"""Schedule UILIB behind VGLIB. Optionally signal both channels on their first VSYNC."""


def scheduling(p) -> None:
    delta = 8 if p.version == "2.51" else 0
    for start, tid, old, new in (
        (0x05FC8DD4, 95, 9, 7),
        (0x015728E8 + delta, 144, 7, 6),
    ):
        # create_task reads priority from descriptor+16. The CPU selector
        # comes from a separate table, 0 -> affinity mask 1 (core 0).
        if p.gfx.unpack("<I", 0x01C5DA70 + (tid - 1) * 4)[0] != 0:
            raise ValueError(f"Unexpected affinity for task {tid}")
        p.check(start, f"mov w0, #{tid:#x}")
        p.check(start + 24, "str w0, [sp, #0x28]")
        p.check(start + 56, f"bl #{0x015C39A0 + delta:#x}")
        p.replace(start + 20, f"mov w0, #{old}", f"mov w0, #{new}")

    # Both readers poll the same busy word (0x029701A8). Its writer
    # clears before invoking the completion callback. Keep a blocking delay.
    p.check(0x063ED5F8, "str wzr, [x0, #0x1950]")
    for delay, call in ((0x063EE8F0, 0x063EE8FC), (0x063F45FC, 0x063F4610)):
        p.check(call, f"bl #{0x015C3F00 + delta:#x}")
        p.replace(delay, "mov w20, #3", "mov w20, #1")

    # TBZ #1 yields twice per four increments. TBZ #3 would create
    # eight consecutive non-yields at the new, higher priority.
    p.check(0x01571A80 + delta, f"tbz w1, #1, #{0x01571AEC + delta:#x}")


def vsync(p, single: bool) -> None:
    delta = 8 if p.version == "2.51" else 0
    # The driver drains the first VSYNC callback slots at 0x0152CC30.
    # The second registration API and both first registrations stay put
    # on 2.51 even though VGLIB and the RTOS wrappers moved.
    p.check(0x0152CC30, "blr x0")
    p.check(0x015725A4 + delta, "bl #0x151332c")
    p.check(0x01572724 + delta, "bl #0x1513360")
    p.check(0x015725BC + delta, "mov w0, #0xfefe")
    p.check(0x01572734 + delta, "mov w0, #0xfffe")
    p.check(0x01572748 + delta, "mov w0, #0xfefe")
    for entry, registration, signal, bits in (
        (0x01571810, 0x01571854, 0x015717D8, 0xFEFE),
        (0x01571790, 0x015717C0, 0x01571774, 0x0100),
    ):
        p.check(registration + delta, "bl #0x15311b8")
        p.check(signal + delta + 8, f"mov w1, #{bits:#x}")
        p.check(signal + delta + 12, "mov w0, #0x90")
        p.check(signal + delta + 16, f"bl #{0x015C4480 + delta:#x}")
        # Tail branch BEFORE the prologue. Both original flag writers
        # return to the driver's callback loop with SP and LR intact.
        prologue = "stp x29, x30, [sp, #-0x40]!"
        if single:
            p.replace(entry + delta, prologue, f"b #{signal + delta:#x}")
        else:
            p.check(entry + delta, prologue)


def apply(p, single: bool) -> None:
    scheduling(p)
    vsync(p, single)
