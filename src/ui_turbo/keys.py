"""Slot-0 scan cadence, cached input sampler and 80-row repeat counters."""

POLL = 0x00EF8000
AUX = 0x00EF8020
ELAPSED = 0x00EF8040
RESET = 0x00EF8080
LIMIT = 0x00EF80C0
DOWN = 0x00EF8200
EXPIRE = 0x00EF8280
HOLD = 0x00EF8300
PHASE = 0x00EF8FC0
REMAINDER = PHASE + 4
LONG_INIT = PHASE + 8      # 16 aligned halfword descriptors
LONG_ACTIVE = PHASE + 40   # 16 remaining-block counters


def _state(reg: int, address: int) -> str:
    return f"movz x{reg}, #{address & 65535}\nmovk x{reg}, #{address >> 16}, lsl #16"


def _lever_index(key: str, skip: str) -> str:
    """Map either physical lever to w8 = 0..15. Others branch to skip."""
    return f"""
        sub w8, {key}, #0x31
        cmp w8, #7
        b.ls 8f
        sub w8, {key}, #0x5d
        cmp w8, #7
        b.hi {skip}
        add w8, w8, #8
    8:
    """


def apply(p) -> None:
    # Timer registration, slot and hardware dispatch. The adjacent 2 ms
    # encoder timer is independent. Never write a debounce field.
    shift = 8 if p.version == "2.51" else 0
    p.check(0x1501098, "add x2, x2, #0x508")
    p.check(0x15010A0, "mov w0, #0")
    p.check(0x15010A4, "bl #0x15030bc")
    p.check(0x15033C0, "cbnz w2, #0x1503400")
    p.check(0x1503424, f"bl #{0x15891A0 + shift:#x}")
    p.check(0x1502588, "mov w1, #2")
    p.replace(0x150109C, "mov w1, #25", "mov w1, #12")
    p.replace(0x1500630, "cmp w0, #20", "cmp w0, #42")

    # Slot 0 is the sole caller. Keep its ADC refresh and the entire body
    # lever path on every tick. The first BL in the sampler toggles phase.
    # On odd ticks tail-call the stock reader with its original LR. On even
    # ticks skip both commands AND the consumptive 0x41 event decoder.
    p.check(0x1500524, "bl #0x14ff168")
    p.check(0x1500528, "bl #0x14ffbb4")
    p.check(0x150052C, "bl #0x14fef70")
    p.check(0x14FFBB4, "stp x29, x30, [sp, #-0x50]!")
    p.check(0x14FFBCC, "mov w0, #0")
    p.check(0x14FFC44, "adrp x0, #0x21fb000")
    p.check(0x14FFC48, "ldrh w21, [x0, #0xe1c]")
    p.check(0x14FFC70, "bl #0x14cbc5c")
    p.check(0x14FFE88, "bl #0x14ff970")
    p.replace(0x14FFBD0, "bl #0x14cbc5c", f"bl #{POLL:#x}")
    p.stub(POLL, f"""
        {_state(9, PHASE)}
        ldr w10, [x9]
        eor w10, w10, #1
        str w10, [x9]
        cbz w10, 1f
        b @0x14cbc5c
    1:  b @0x14ffc44
    """)

    # All body states converge here. Never count a cached auxiliary
    # direction twice as two independent samples. Use the stock epilogue.
    p.check(0x1500078, "mov w20, w0")
    p.check(0x15003C8, "ldp x19, x20, [sp, #0x10]")
    p.check(0x15003D0, "ldp x29, x30, [sp], #0x50")
    p.replace(0x1500074, "bl #0x14cba20", f"bl #{AUX:#x}")
    p.stub(AUX, f"""
        {_state(9, PHASE)}
        ldr w10, [x9]
        cbz w10, 1f
        b @0x14cba20
    1:  b @0x15003c8
    """)

    # Only the optional centre/direction hold timer uses wall time.
    # Preserve its 8 slow ticks without slowing the two-sample decision.
    p.check(0x1500014, "ldr w0, [x0, #0xd98]")
    p.check(0x1500024, "str w0, [x1, #0xd98]")
    p.replace(0x150001C, "sub w0, w0, #1", f"b #{HOLD:#x}")
    p.stub(HOLD, f"""
        {_state(9, PHASE)}
        ldr w10, [x9]
        sub w0, w0, w10
        b @0x1500020
    """)

    # HW 0x0c has a separate conditional elapsed counter. Keep its unit
    # at 25 ms by integrating actual scheduled ticks, including both
    # reset paths. Always run the stock reset predicate at 0x1500848.
    p.replace(0x150083C, "ldr w0, [x1, #0xdc4]", f"b #{ELAPSED:#x}")
    p.stub(ELAPSED, f"""
        {_state(9, REMAINDER)}
        ldr w10, [x9]
        add w10, w10, #12
        subs w11, w10, #25
        csel w10, w11, w10, hs
        str w10, [x9]
        b.lo 1f
        ldr w0, [x1, #0xdc4]
        b @0x1500840
    1:  b @0x1500848
    """)
    p.check(0x1500868, "b #0x1500880")
    for site in (0x1500864, 0x150087C):
        p.replace(site, "str wzr, [x0, #0xdc4]", f"b #{RESET:#x}")
    p.stub(RESET, f"""
        {_state(9, REMAINDER)}
        str wzr, [x9]
        str wzr, [x0, #0xdc4]
        b @0x1500880
    """)

    # UI -> HW lookup at 0x142edd8 maps the four directions to 0x15..18
    # (absent in the stock 80-row scan table), and the 8-way lever to
    # two banks. Leave the centre buttons and dial events out. Preserve
    # zero init (= use interval), zero interval and faster stock settings.
    # 0x1223070 identifies 0/1/9 as NORMAL/PLAY/MENU. Leave preview
    # and focus-area timings alone. The stock PREVIEW path can request
    # u16 * 5 ms for the first repeat, longer than 255 * 12 ms. Encode
    # those delays as 1..255 ticks followed by N blocks of 255 ticks.
    # One aligned descriptor per lever direction. A changed descriptor
    # cancels stale blocks. A new key-down always reloads the counter.
    p.check(0x13F7954, "adrp x1, #0x21c9000")
    p.check(0x13F7958, "ldr w20, [x1, #0x1c8]")
    p.check(0x13F87D8, "ldrh w1, [x19, #0x196]")
    p.replace(0x1501318, "mov w19, w1", f"b #{LIMIT:#x}")
    p.stub(LIMIT, f"""
        mov w3, #3060
        mov w4, #3060
        cmp w2, #0
        b.le 2f
        sub w5, w0, #0x15
        cmp w5, #3
        b.ls 1f
        {_lever_index('w0', '2f')}
    1:  {_state(5, 0x21C91C8)}
        ldr w5, [x5]
        cmp w5, #1
        b.ls 3f
        cmp w5, #9
        b.ne 2f
    3:  mov w3, #200
        mov w4, #60
    2:  cmp w1, w3
        csel w19, w1, w3, le
        cmp w2, w4
        csel w2, w2, w4, le
        {_lever_index('w0', '5f')}
        mov w6, #0
        cmp w1, #3060
        b.le 4f
        cmp w3, #200
        b.eq 4f
        sub w5, w1, #1
        mov w7, #12
        udiv w5, w5, w7
        mov w7, #255
        udiv w6, w5, w7
        cmp w6, #255
        csel w6, w6, wzr, ls
        b.hi 4f
        msub w5, w6, w7, w5
        add w5, w5, #1
        orr w6, w6, w5, lsl #8
    4:  {_state(9, LONG_INIT)}
        ldrh w10, [x9, x8, lsl #1]
        cmp w10, w6
        b.eq 5f
        strh w6, [x9, x8, lsl #1]
        add x9, x9, #{LONG_ACTIVE - LONG_INIT}
        strb wzr, [x9, x8]
    5:  b @0x150131c
    """)

    p.replace(0x14FDD74, "ldrb w0, [x19, #0x26]", f"b #{DOWN:#x}")
    p.stub(DOWN, f"""
        ldrb w0, [x19, #0x26]
        ldr w7, [x19]
        {_lever_index('w7', '1f')}
        {_state(9, LONG_INIT)}
        ldrh w10, [x9, x8, lsl #1]
        add x9, x9, #{LONG_ACTIVE - LONG_INIT}
        strb w10, [x9, x8]
        cbz w10, 1f
        lsr w0, w10, #8
    1:  b @0x14fdd78
    """)
    p.replace(0x14FDDDC, "ldr w0, [x19, #4]", f"b #{EXPIRE:#x}")
    p.stub(EXPIRE, f"""
        ldr w7, [x19]
        {_lever_index('w7', '1f')}
        {_state(9, LONG_ACTIVE)}
        ldrb w10, [x9, x8]
        cbz w10, 1f
        sub w10, w10, #1
        strb w10, [x9, x8]
        mov w0, #255
        strb w0, [x19, #0x25]
        b @0x14fdc94
    1:  ldr w0, [x19, #4]
        b @0x14fdde0
    """)

    # Signed quotient and remainder must use the SAME divisor. For the
    # positive range above, ceil(2**33 / 12) * ms >> 33 is floor(ms / 12).
    # Keep stock sign correction and round-up-on-nonzero-remainder.
    for site, reg in ((0x1501328, 3), (0x1501370, 2)):
        p.replace(site, f"mov w{reg}, #0x851f", f"mov w{reg}, #0xaaab")
        p.replace(site + 4, f"movk w{reg}, #0x51eb, lsl #16", f"movk w{reg}, #0x2aaa, lsl #16")
        p.replace(site + 12, f"asr x{reg}, x{reg}, #35", f"asr x{reg}, x{reg}, #33")
        p.replace(site + 20, f"mov w{reg - 1}, #25", f"mov w{reg - 1}, #12")
