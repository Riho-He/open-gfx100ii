"""Optimal 2-bit-tag LZSS compressor & in-place decode verifier for Section-4 boot staging."""

from __future__ import annotations

from typing import Any, Dict, List, Tuple


def lzss_2bit_compress(data: bytes) -> bytes:
    """Optimal dynamic-programming encoder for the 2-bit-tag AArch64 boot-staging LZSS format."""
    n = len(data)
    inf = 10**9
    dp = [inf] * (n + 1)
    choice: List[Tuple[int, int, int]] = [(0, 1, 0)] * n
    dp[n] = 0

    for i in range(n - 1, -1, -1):
        best = 10 + dp[i + 1]
        bc = (0, 1, 0)

        if i + 1 < n:
            b0, b1 = data[i], data[i + 1]
            # tag 01: short match dist 1..64, len 2..5 (10 bits)
            for d in range(1, min(65, i + 1)):
                if data[i - d] == b0 and data[i - d + 1] == b1:
                    l = 2
                    while l < 5 and i + l < n and data[i - d + l] == data[i + l]:
                        l += 1
                    for ll in range(2, l + 1):
                        c = 10 + dp[i + ll]
                        if c < best:
                            best = c
                            bc = (1, ll, d)

            # tag 11: stride-4 match dist 68..320 (step 4), len 2..5 (10 bits)
            for k in range(64):
                d = (k + 17) * 4
                if d > i:
                    break
                if data[i - d] == b0 and data[i - d + 1] == b1:
                    l = 2
                    while l < 5 and i + l < n and data[i - d + l] == data[i + l]:
                        l += 1
                    for ll in range(2, l + 1):
                        c = 10 + dp[i + ll]
                        if c < best:
                            best = c
                            bc = (3, ll, d)

            # tag 10: long match dist 1..4096, len 2..17 (18 bits)
            st = max(0, i - 4096)
            ml = min(17, n - i)
            pat = data[i : i + 2]
            p = data.rfind(pat, st, i)
            seen = 0
            while p != -1:
                l = 2
                while l < ml and data[p + l] == data[i + l]:
                    l += 1
                if l > seen:
                    for ll in range(max(2, seen + 1), l + 1):
                        c = 18 + dp[i + ll]
                        if c < best:
                            best = c
                            bc = (2, ll, i - p)
                    seen = l
                    if l == ml:
                        break
                p = data.rfind(pat, st, p)

        dp[i] = best
        choice[i] = bc

    out = bytearray()
    i = 0
    while i < n:
        fp = len(out)
        out.append(0)
        fl = 0
        for b in range(4):
            if i >= n:
                break
            k, l, d = choice[i]
            fl |= k << (2 * b)
            if k == 0:
                out.append(data[i])
                i += 1
            elif k == 1:
                out.append(((l - 2) << 6) | (d - 1))
                i += l
            elif k == 3:
                out.append(((l - 2) << 6) | (d // 4 - 17))
                i += l
            else:
                tok = ((d - 1) << 4) | (l - 2)
                out.append(tok & 0xFF)
                out.append((tok >> 8) & 0xFF)
                i += l
        out[fp] = fl
    return bytes(out)


def lzss_2bit_verify_inplace(comp: bytes, orig: bytes, cave_cap: int = 3744) -> Dict[str, Any]:
    """Verify exact bit-for-bit decompression AND strict non-overlapping in-place decode margin."""
    src_start = cave_cap - len(comp)
    if src_start < 0:
        raise ValueError(f"Compressed blob {len(comp)} B exceeds cave_cap {cave_cap} B")
    buf = bytearray(cave_cap)
    buf[src_start:] = comp
    si, di = src_start, 0
    min_gap = src_start
    n = len(orig)
    while di < n:
        if si < di:
            return {"ok": False, "min_gap_bytes": si - di}
        fl = buf[si]
        si += 1
        for b in range(4):
            if di >= n:
                break
            min_gap = min(min_gap, si - di)
            if si < di:
                return {"ok": False, "min_gap_bytes": si - di}
            tag = (fl >> (2 * b)) & 3
            if tag == 0:
                buf[di] = buf[si]
                si += 1
                di += 1
            elif tag == 1:
                v = buf[si]
                si += 1
                d = (v & 0x3F) + 1
                l = (v >> 6) + 2
                for _ in range(l):
                    buf[di] = buf[di - d]
                    di += 1
            elif tag == 3:
                v = buf[si]
                si += 1
                d = ((v & 0x3F) + 17) * 4
                l = (v >> 6) + 2
                for _ in range(l):
                    buf[di] = buf[di - d]
                    di += 1
            else:
                tok = buf[si] | (buf[si + 1] << 8)
                si += 2
                d = (tok >> 4) + 1
                l = (tok & 0xF) + 2
                for _ in range(l):
                    buf[di] = buf[di - d]
                    di += 1
    if bytes(buf[:n]) != orig:
        raise ValueError("lzss_2bit roundtrip mismatch")
    if si != cave_cap:
        raise ValueError(f"Unexpected trailing compressed bytes: si={si}, cave_cap={cave_cap}")
    return {"ok": True, "min_gap_bytes": min_gap, "compressed_bytes": len(comp), "raw_bytes": n}
