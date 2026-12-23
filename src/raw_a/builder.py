"""Clean-room RAW-A v1.0 daily-driver uncompressed 12-bit Bayer RAW recorder builder (v2.50 / v2.51).

Builds the verified pure-integer AArch64 RAW-A v1.0 recorder directly from user-supplied official
GFX100 II `.DAT` streams:
  - Power-cycle-safe anti-overwrite numbering (`A:\\G50000.FRW..G59999.FRW` + `O50000.BIN..O59999.BIN`).
  - Uncapped duration & clip count with graceful card-full / I/O-error recovery.
  - Per-frame live camera metadata extension (`RM6E` + `RA5F` 128 B tail: WB, ISO, shutter, aperture, FPS, sync tick).
  - Supports Open Gate 3840x2880 (23.98P / 24.00P / 25.00P; 29.97P conservatively guarded to avoid silent drops)
    and 4K 16:9 (23.98 / 24 / 25 / 29.97P), auto-skipping 8K/5.8K.
  - Guarded in-place LZSS boot leaf (`0x016F5D38`) that coexists cleanly with all R3 modules AND optional HDMI 4:3.
"""

from __future__ import annotations

import hashlib
import json
import struct
from typing import Any, Dict, List, Optional, Tuple

from ..aarch64 import enc_bl
from ..firmware_dat import FirmwareImage
from ..hdmi_monitor.builder import HDMI_SITE, assemble_hdmi_sec5_runtime
from ..video_layout import video_layout
from .compiler import compile_and_link_c
from .lzss import lzss_2bit_compress, lzss_2bit_verify_inplace

U32 = struct.Struct("<I")

# Verified GFX100 II v2.50 & v2.51 memory contracts (identical across both versions)
CAVE_BASE = 0x02D13060
CAVE_SIZE_RA_ONLY = 0x02D13F00 - CAVE_BASE   # 3,744 B (V12C_BOOT_COPY_CAVE)
CAVE_SIZE_WITH_HDMI = 0x02D14000 - CAVE_BASE  # 4,000 B (contiguous page-0 RX cave)
BSS_BASE = 0x02D12680
BSS_END = 0x02D13000
RA10_META_BYTES = 1792
RA10_TAIL_BYTES = 128
RA10_BSS_INIT_BYTES = RA10_META_BYTES + RA10_TAIL_BYTES  # 1,920 B (leaves 448 B + 64 B canary)
RA10_CANARY_BASE = 0x02D12FC0
RA10_CANARY_BYTES = 64

RA5A_MAGIC = 0x41354152  # "RA5A"
RA5F_MAGIC = 0x46354152  # "RA5F"
RM6E_MAGIC = 0x45364D52  # "RM6E"
RA10_VERSION = 10
RA10_MAX_CLIPS_DEFAULT = 10000
RA10_SD_FAIL_LIMIT = 4
RA10_DMAC_CHUNK = 4 * 1024 * 1024
RA10_LOG_FRAMES = 160
RA10_MAX_FRAME_BYTES = 20 * 1024 * 1024
RA10_OG_GUARD_BYTES = 15 * 1024 * 1024  # separates Open Gate (~17.64 MB) from 4K (~13.39 MB)
RA10_MAX_BATCH_FRAMES = 4
RA10_DRAIN_TIMEOUT_MS = 8000

VA_TICK10 = 0x00060720
VA_UI_MOVIE_FPS = 0x0297C690
VA_RECMR_POOL_TBL = 0x037E0160
VA_RECMR_RING_PTRS = 0x045EC790
VA_RECMR_PROFILE = 0x04739570
VA_MOVIE_CTX_PTR = 0x051ABC10
VA_CCD_ID = 0x05873938

# Section-4 leaf placement (strictly disjoint from R3 quartet and shutter-180)
LEAF_HELPER_BASE = 0x016F5D38
LEAF_HELPER_END = 0x016F5F00
LEAF_META_BASE = 0x016F5FA0
LEAF_META_END = 0x016F6000
SEC4_DATA_TAILS_BASE: Tuple[Tuple[int, int], ...] = (
    (0x01CABC70, 0x01CAC000),  # 912 B (.rodata tail)
    (0x01D02CE0, 0x01D03000),  # 800 B (tail 2)
    (0x01DF5A80, 0x01DF5FF0),  # 1,392 B (RW tail, preserves shutter-180 state @ 0x01DF5FFC)
)
SEC4_DATA_TAILS_EXT: Tuple[Tuple[int, int], ...] = (
    (0x01CABC70, 0x01CAC000),  # 912 B
    (0x01D02CE0, 0x01D03000),  # 800 B
    (0x01DF5A80, 0x01DF5FF8),  # 1,400 B (preserves 4 B guard + shutter-180 @ 0x01DF5FFC)
)

# Clean-room SHA-256 (16-hex) digests of the 16-byte stock entry prologues (identical in v2.50 & v2.51)
EXTERNAL_PROLOGUE_SHA256: Dict[str, str] = {
    "fw_align_raw_slot": "0ec6087477aa796e",
    "fw_raw_dma_submit": "632f626cb0147e76",
    "fw_raw_frame_post": "8ac597aff33c0e1e",
    "fw_recmvf_dmac_copy": "3c11ae51f679cc4f",
    "fw_recmvf_post_close": "4432b33610cd0203",
    "fw_dmac_copy_sync": "dcb6f0782943c7aa",
    "fw_sd_dump_buf": "fae2d5934b56b729",
    "fw_tick_ms": "72f07ffb50ce63fd",
    "fw_fs_open_nondcf": "53916dd6f5c3b704",
    "fw_fs_write_nondcf": "f39fa612c78d243d",
    "fw_fs_close_nondcf": "a066fe0cd02fe9ae",
    "fw_cache_civac": "4432b33610cd0203",
    "fw_dly_tsk": "98019dd95077acd1",
}

FW_PROFILES: Dict[str, Dict[str, Any]] = {
    "2.50": {
        "fw_ver_num": 250,
        "external_calls": {
            "fw_align_raw_slot": 0x03172C9C,
            "fw_raw_dma_submit": 0x032EEF88,
            "fw_raw_frame_post": 0x03462BAC,
            "fw_recmvf_dmac_copy": 0x03223A54,
            "fw_recmvf_post_close": 0x03220AE8,
            "fw_dmac_copy_sync": 0x03246AE0,
            "fw_sd_dump_buf": 0x03322F28,
            "fw_tick_ms": 0x01634650,
            "fw_fs_open_nondcf": 0x011C299C,
            "fw_fs_write_nondcf": 0x011C2A3C,
            "fw_fs_close_nondcf": 0x011C2AEC,
            "fw_cache_civac": 0x015C760C,
            "fw_dly_tsk": 0x015C3F00,
        },
    },
    "2.51": {
        "fw_ver_num": 251,
        "external_calls": {
            "fw_align_raw_slot": 0x03172C9C,
            "fw_raw_dma_submit": 0x032EEF88,
            "fw_raw_frame_post": 0x03462BAC,
            "fw_recmvf_dmac_copy": 0x03223A54,
            "fw_recmvf_post_close": 0x03220AE8,
            "fw_dmac_copy_sync": 0x03246AE0,
            "fw_sd_dump_buf": 0x03322F28,
            "fw_tick_ms": 0x01634658,
            "fw_fs_open_nondcf": 0x011C299C,
            "fw_fs_write_nondcf": 0x011C2A3C,
            "fw_fs_close_nondcf": 0x011C2AEC,
            "fw_cache_civac": 0x015C7614,
            "fw_dly_tsk": 0x015C3F08,
        },
    },
}

HOOK_SITES: Tuple[Tuple[str, int, int, str], ...] = (
    ("align_raw_slot_call", 0x0321070C, 0x03172C9C, "ra10_hook_align_raw_slot"),
    ("raw_dma_submit_call", 0x03481D9C, 0x032EEF88, "ra10_hook_raw_dma_submit"),
    ("raw_frame_cb_call", 0x034828F8, 0x03462BAC, "ra10_hook_raw_frame_cb"),
    ("recmvf_dmac_copy_call", 0x0321DFE0, 0x03223A54, "ra10_hook_recmvf_dmac_copy"),
    ("recmvf_post_close_call", 0x0321E4C8, 0x03220AE8, "ra10_hook_recmvf_close"),
)


def make_raw_a_v10_c(
    *,
    fw_ver_num: int = 250,
    max_clips: int = RA10_MAX_CLIPS_DEFAULT,
    sd_fail_limit: int = RA10_SD_FAIL_LIMIT,
) -> str:
    """Generate freestanding integer AArch64 C source for RAW-A v1.0 daily-driver recorder."""
    return f"""
#include <stdint.h>

extern uint64_t fw_align_raw_slot(uint32_t ccd, void *slot_req);
extern uint32_t fw_raw_dma_submit(uint32_t a0, uint32_t a1, const void *a2, const void *a3,
                                  uint32_t a4, uint32_t a5, uint32_t a6);
extern uint64_t fw_raw_frame_post(uint32_t a0, uint64_t a1, uint64_t a2, uint64_t a3, uint32_t a4);
extern void     fw_recmvf_dmac_copy(void *recmv_ctx);
extern uint32_t fw_recmvf_post_close(const void *recmv_ctx);
extern uint32_t fw_dmac_copy_sync(uint64_t dst, uint64_t src, uint32_t len);
extern int32_t  fw_sd_dump_buf(uint32_t drive, const void *buf, uint32_t len, void *cb, const char *suffix);
extern uint32_t fw_tick_ms(void);
extern int32_t  fw_fs_open_nondcf(const char *path, uint32_t mode, void *cb, uint32_t *out_fd);
extern int32_t  fw_fs_write_nondcf(const void *buf, uint32_t len, uint32_t fd, void *cb, uint32_t *out_written);
extern int32_t  fw_fs_close_nondcf(uint32_t fd, void *cb);
extern void     fw_cache_civac(uint64_t addr, uint64_t len);
extern int32_t  fw_dly_tsk(uint32_t ms);

typedef struct {{
    uint64_t araw_addr;
    uint32_t seq;
    uint32_t tick10;
}} IsrFrameEntry;

typedef struct {{
    uint32_t magic;
    uint32_t frame_seq;
    uint32_t tick10;
    uint32_t src_lead;
    uint64_t dma_src_phys_addr;
    uint32_t frame_bytes;
    uint32_t copy_len;
    uint16_t width_px;
    uint16_t height_rows;
    uint32_t stride_bytes;
    uint32_t ccd_id;
    uint16_t recmr_slot_idx;
    uint16_t ring_depth;
    uint32_t dropped_total;
    uint32_t clip_index;
    uint32_t dmac_ms;
    uint32_t crc32;
}} Ra5fFooter64;

typedef struct {{
    uint32_t ext_magic;
    uint16_t ext_version;
    uint16_t meta_flags;
    uint16_t wb_g;
    uint16_t wb_r;
    uint16_t wb_b;
    uint16_t aperture_f100;
    uint32_t iso;
    int32_t  shutter_tv_x100;
    uint16_t iso_sv_x100;
    uint16_t focal_raw;
    uint32_t fps_idx;
    uint32_t fw_ver_num;
    uint32_t rec_start_tick10;
    uint32_t stop_reason;
    uint32_t reserved[4];
    uint32_t ext_crc32;
}} Ra10MetaExt64;

typedef struct __attribute__((aligned(64))) {{
    Ra10MetaExt64 ext;
    Ra5fFooter64  ft;
}} Ra10Tail128;

_Static_assert(sizeof(Ra5fFooter64) == 64, "Ra5fFooter64 must be 64 B");
_Static_assert(sizeof(Ra10MetaExt64) == 64, "Ra10MetaExt64 must be 64 B");
_Static_assert(sizeof(Ra10Tail128) == {RA10_TAIL_BYTES}, "Ra10Tail128 must be 128 B");

typedef struct {{
    uint32_t magic;
    uint32_t version;
    uint32_t fw_ver_num;
    uint32_t clip_index;
    uint32_t session_seq;
    uint32_t sd_failures;
    uint32_t stopped;
    uint32_t isr_active;
    uint32_t stream_state;
    uint32_t skip_reason;
    uint32_t ccd_id;
    uint32_t recmr_profile;
    uint32_t align_ccd;
    uint32_t align_packing;
    uint32_t max_frames_cap;
    uint32_t io_fatal;

    uint32_t h_top;
    uint32_t h_bot;
    uint32_t w_left;
    uint32_t w_right;
    uint32_t width_px;
    uint32_t height_rows;
    uint32_t stride_bytes;
    uint32_t frame_bytes;
    uint32_t copy_len;
    uint32_t frame_rec_bytes;
    uint32_t frames_per_aav;
    uint32_t pad_geom;

    uint32_t orig_aav_max_slots;
    uint32_t shrunk_aav_active;
    uint32_t ring_cap;
    uint32_t aav_slot_cap;
    uint64_t aav_hdr_va;
    uint64_t aav_slot_addrs[4];
    uint64_t pad_pool;
    uint32_t raw_fd;
    int32_t  open_rc;
    int32_t  close_rc;
    int32_t  first_io_err;
    uint32_t last_written_len;
    uint32_t pad_io;

    uint64_t align_addrs[10];

    uint32_t start_tick_ms;
    uint32_t first_frame_tick_ms;
    uint32_t last_frame_tick_ms;
    uint32_t close_tick_ms;
    uint32_t drain_elapsed_ms;
    uint32_t isr_frames_seen;
    uint32_t pump_calls;
    uint32_t frames_dmac_ok;
    uint32_t frames_written_ok;
    uint32_t frames_dropped_ring;
    uint32_t frames_dropped_isr;
    uint32_t dmac_errors;
    uint32_t write_errors;
    uint32_t peak_ring_depth;
    uint32_t max_dmac_ms;
    uint32_t total_dmac_ms;
    uint32_t max_write_ms;
    uint32_t total_write_ms;
    uint32_t ring_head;
    uint32_t prev_tick10;
    uint32_t isr_head;
    uint32_t isr_tail;
    uint64_t total_bytes_written;
    uint32_t ring_tail;
    uint32_t fs_inflight;
    uint32_t fs_kick_tick;
    uint32_t pad_cnt;

    uint32_t last_write_cb_err;
    uint32_t async_cb_count;
    uint32_t sync_drain_count;
    uint32_t drain_timed_out;
    IsrFrameEntry isr_q[16];

    uint16_t frame_dt_ms[{RA10_LOG_FRAMES}];
    uint8_t  frame_ring_depth[{RA10_LOG_FRAMES}];
    uint8_t  frame_write_ms[{RA10_LOG_FRAMES}];

    uint32_t reserved[121];
    uint32_t crc32;
}} RawA5AMeta;

_Static_assert(sizeof(RawA5AMeta) == {RA10_META_BYTES}, "RawA5AMeta size must be 1792 B");
_Static_assert(__builtin_offsetof(RawA5AMeta, crc32) == 0x6FC, "crc32 offset");

static inline RawA5AMeta *ra10_state(void) {{
    uintptr_t p = (uintptr_t){BSS_BASE}ULL;
    __asm__("" : "+r"(p));
    return (RawA5AMeta *)p;
}}

__attribute__((noinline, minsize))
static RawA5AMeta *ra10_ready_state(void) {{
    RawA5AMeta *st = ra10_state();
    if (st->magic != {RA5A_MAGIC}U || st->stopped != 0U || st->clip_index >= {max_clips}U) {{
        return (RawA5AMeta *)0;
    }}
    return st;
}}

__attribute__((minsize))
static const volatile uint8_t *ra10_movie_ctx(void) {{
    uint64_t mctx = *(const volatile uint64_t *)(uintptr_t){VA_MOVIE_CTX_PTR}ULL;
    if (((mctx >> 26) - 1U) < 31U && (mctx & 7ULL) == 0ULL) {{
        return (const volatile uint8_t *)(uintptr_t)mctx;
    }}
    return (const volatile uint8_t *)0;
}}

__attribute__((noinline, minsize))
static void ra10_zero(void *dst, uint32_t n) {{
    volatile uint32_t *p = (volatile uint32_t *)dst;
    uint32_t w = n >> 2;
    #pragma clang loop unroll(disable)
    for (uint32_t i = 0; i < w; ++i) {{
        p[i] = 0U;
    }}
}}

__attribute__((noinline, minsize))
static uint32_t crc32_buf(const uint8_t *data, uint32_t n) {{
    uint32_t crc = 0xFFFFFFFFU;
    #pragma clang loop unroll(disable)
    for (uint32_t i = 0; i < n; ++i) {{
        crc ^= (uint32_t)data[i];
        #pragma clang loop unroll(disable)
        for (uint32_t b = 0; b < 8U; ++b) {{
            uint32_t mask = (uint32_t)-(int32_t)(crc & 1U);
            crc = (crc >> 1) ^ (0xEDB88320U & mask);
        }}
    }}
    return ~crc;
}}

__attribute__((noinline, minsize))
static void ra10_fmt_dec4(char *dst, uint32_t idx) {{
    uint32_t i = 4U;
    #pragma clang loop unroll(disable)
    do {{
        uint32_t q = idx / 10U;
        dst[--i] = (char)('0' + (idx - q * 10U));
        idx = q;
    }} while (i != 0U);
}}

__attribute__((noinline, minsize))
static void ra10_restore_aav(RawA5AMeta *st) {{
    if (st->shrunk_aav_active != 0U) {{
        volatile uint32_t *ring = (volatile uint32_t *)(uintptr_t)st->aav_hdr_va;
        __atomic_store_n(&ring[3], st->orig_aav_max_slots, __ATOMIC_RELEASE);
        st->shrunk_aav_active = 0U;
    }}
}}

__attribute__((noinline, minsize))
static void ra10_record_io_err(RawA5AMeta *st, int32_t err) {{
    st->write_errors++;
    if (st->first_io_err == 0) {{
        st->first_io_err = err;
    }}
    st->reserved[13] = 1U;
    __atomic_store_n(&st->io_fatal, 1U, __ATOMIC_RELEASE);
}}

__attribute__((noinline, minsize))
static uint64_t ra10_ring_slot_addr(const RawA5AMeta *st, uint32_t logical_idx, uint32_t *out_rem) {{
    uint32_t fpa = st->frames_per_aav;
    uint32_t lidx = logical_idx % st->ring_cap;
    uint32_t sidx = lidx / fpa;
    uint32_t foff = lidx - sidx * fpa;
    *out_rem = fpa - foff;
    return st->aav_slot_addrs[sidx] + (uint64_t)foff * (uint64_t)st->frame_rec_bytes;
}}

void ra10_fs_write_cb(uint32_t fd, uint32_t written, uint32_t err);

__attribute__((noinline, minsize))
static void ra10_kick(RawA5AMeta *st, uint32_t from_cb) {{
    if (from_cb == 0U && __atomic_exchange_n(&st->fs_inflight, 1U, __ATOMIC_ACQ_REL) != 0U) {{
        return;
    }}
    uint32_t rtail = __atomic_load_n(&st->ring_tail, __ATOMIC_ACQUIRE);
    uint32_t rhead = __atomic_load_n(&st->ring_head, __ATOMIC_ACQUIRE);
    if (__atomic_load_n(&st->io_fatal, __ATOMIC_ACQUIRE) != 0U || rtail >= rhead) {{
        __atomic_store_n(&st->fs_inflight, 0U, __ATOMIC_RELEASE);
        return;
    }}
    uint32_t slot_rem = 1U;
    uint64_t buf_va = ra10_ring_slot_addr(st, rtail, &slot_rem);
    uint32_t pending = rhead - rtail;
    uint32_t batch = (pending < slot_rem) ? pending : slot_rem;
    if (batch > {RA10_MAX_BATCH_FRAMES}U) {{
        batch = {RA10_MAX_BATCH_FRAMES}U;
    }}
    st->fs_kick_tick = fw_tick_ms();
    st->reserved[2] = batch;
    int32_t rc = fw_fs_write_nondcf(
        (const void *)(uintptr_t)buf_va,
        batch * st->frame_rec_bytes,
        st->raw_fd,
        (void *)ra10_fs_write_cb,
        (uint32_t *)0
    );
    if (rc != 0) {{
        ra10_record_io_err(st, rc);
        __atomic_store_n(&st->fs_inflight, 0U, __ATOMIC_RELEASE);
    }} else if (from_cb != 0U) {{
        st->sync_drain_count++;
    }}
}}

__attribute__((minsize))
void ra10_fs_write_cb(uint32_t fd, uint32_t written, uint32_t err) {{
    (void)fd;
    RawA5AMeta *st = ra10_state();
    uint32_t batch = st->reserved[2];
    uint32_t wms = fw_tick_ms() - st->fs_kick_tick;
    if (err != 0U || written != batch * st->frame_rec_bytes) {{
        ra10_record_io_err(st, (err != 0U) ? (int32_t)err : -2);
    }} else {{
        uint32_t ci = st->async_cb_count;
        if (ci < {RA10_LOG_FRAMES}U) {{
            uint32_t pf = wms / batch;
            st->frame_write_ms[ci] = (pf > 255U) ? 255U : (uint8_t)pf;
            st->frame_ring_depth[ci] = (uint8_t)batch;
        }}
        st->async_cb_count = ci + 1U;
        st->frames_written_ok += batch;
        st->total_bytes_written += (uint64_t)written;
        st->total_write_ms += wms;
        if (wms > st->max_write_ms) {{
            st->max_write_ms = wms;
        }}
    }}
    __atomic_store_n(&st->ring_tail, st->ring_tail + batch, __ATOMIC_RELEASE);
    ra10_kick(st, 1U);
}}

__attribute__((noinline, minsize))
static void ra10_copy_geom(RawA5AMeta *st, const volatile uint8_t *sr) {{
    uint32_t ht = *(const volatile uint16_t *)(sr + 0x08U);
    uint32_t hb = *(const volatile uint16_t *)(sr + 0x0AU);
    uint32_t wl = *(const volatile uint16_t *)(sr + 0x0CU);
    uint32_t wr = *(const volatile uint16_t *)(sr + 0x0EU);
    st->h_top = ht;
    st->h_bot = hb;
    st->w_left = wl;
    st->w_right = wr;
    st->height_rows = ht + hb;
    st->width_px = (wl + wr + 1U) & ~1U;
    st->stride_bytes = *(const volatile uint32_t *)(sr + 0x10U);
    st->frame_bytes = *(const volatile uint32_t *)(sr + 0x14U);
}}

__attribute__((minsize))
uint64_t ra10_hook_align_raw_slot(uint32_t ccd, void *slot_req) {{
    uint32_t packing = slot_req ? *(const volatile uint32_t *)((const uint8_t *)slot_req + 0x20U) : 0U;
    uint64_t rc = fw_align_raw_slot(ccd, slot_req);
    RawA5AMeta *st = ra10_ready_state();
    if (!st || __atomic_load_n(&st->stream_state, __ATOMIC_ACQUIRE) == 1U || !slot_req) {{
        return rc;
    }}
    uint32_t slot = (st->align_ccd != ccd) ? 0U : st->reserved[0];
    st->align_ccd = ccd;
    const volatile uint8_t *sr = (const volatile uint8_t *)slot_req;
    st->align_addrs[slot] = *(const volatile uint64_t *)(sr + 0x00U);
    if (slot == 0U) {{
        st->align_packing = packing;
        ra10_copy_geom(st, sr);
    }}
    slot += 1U;
    st->reserved[0] = (slot >= 10U) ? 0U : slot;
    return rc;
}}

__attribute__((minsize))
uint32_t ra10_hook_raw_dma_submit(uint32_t a0, uint32_t a1, const void *a2, const void *a3,
                                  uint32_t a4, uint32_t a5, uint32_t a6) {{
    uint32_t rc = fw_raw_dma_submit(a0, a1, a2, a3, a4, a5, a6);
    RawA5AMeta *st = ra10_ready_state();
    if (st && rc == 0U && __atomic_load_n(&st->stream_state, __ATOMIC_ACQUIRE) == 0U) {{
        st->session_seq++;
        st->isr_frames_seen = 0U;
        st->frames_dropped_isr = 0U;
        st->isr_head = 0U;
        st->isr_tail = 0U;
        st->reserved[1] = 0U;
        st->reserved[13] = 0U;
        __atomic_store_n(&st->io_fatal, 0U, __ATOMIC_RELEASE);
        st->reserved[3] = *(const volatile uint32_t *)(uintptr_t){VA_TICK10}ULL;
        st->reserved[4] = fw_tick_ms();
        const volatile uint32_t *mm = (const volatile uint32_t *)0xFF948000ULL;
        st->reserved[5]  = mm[0x34];
        st->reserved[6]  = mm[0x33];
        st->reserved[7]  = mm[0x36];
        st->reserved[8]  = mm[0x41];
        st->reserved[9]  = mm[0x40];
        st->reserved[10] = mm[0x43];
        st->reserved[12] = 0U;
        __atomic_store_n(&st->isr_active, 1U, __ATOMIC_RELEASE);
    }}
    return rc;
}}

__attribute__((minsize))
uint64_t ra10_hook_raw_frame_cb(uint32_t a0, uint64_t a1, uint64_t a2, uint64_t a3, uint32_t a4) {{
    uint64_t rc = fw_raw_frame_post(a0, a1, a2, a3, a4);
    RawA5AMeta *st = ra10_ready_state();
    if (!st || __atomic_load_n(&st->isr_active, __ATOMIC_ACQUIRE) == 0U) {{
        return rc;
    }}
    if (a0 != 0U) {{
        __atomic_store_n(&st->isr_active, 0U, __ATOMIC_RELEASE);
        return rc;
    }}
    uint64_t addr = 0ULL;
    if (((a1 >> 32) - 1ULL) < 3ULL) {{
        #pragma clang loop unroll(disable)
        for (uint32_t i = 0; i < 10U; ++i) {{
            if (st->align_addrs[i] == a1) {{
                addr = a1;
                break;
            }}
        }}
    }}
    if (addr == 0ULL) {{
        uint32_t si = st->reserved[1];
        addr = st->align_addrs[si];
        si += 1U;
        st->reserved[1] = (si >= 10U) ? 0U : si;
        if (addr == 0ULL) {{
            return rc;
        }}
    }}
    uint32_t seq = ++st->isr_frames_seen;
    uint32_t ih = st->isr_head;
    uint32_t it = __atomic_load_n(&st->isr_tail, __ATOMIC_ACQUIRE);
    if ((ih - it) >= 16U) {{
        st->frames_dropped_isr++;
        return rc;
    }}
    IsrFrameEntry *e = &st->isr_q[ih & 15U];
    e->araw_addr = addr;
    e->seq = seq;
    e->tick10 = *(const volatile uint32_t *)(uintptr_t){VA_TICK10}ULL;
    __atomic_store_n(&st->isr_head, ih + 1U, __ATOMIC_RELEASE);
    return rc;
}}

__attribute__((minsize))
static void ra10_lazy_open(RawA5AMeta *st) {{
    ra10_zero(&st->orig_aav_max_slots, 88U);
    ra10_zero(&st->start_tick_ms, 128U);
    st->skip_reason = 0U;
    st->start_tick_ms = fw_tick_ms();
    st->prev_tick10 = st->reserved[3];
    st->first_frame_tick_ms = st->reserved[4];
    uint32_t prof = *(const volatile uint32_t *)(uintptr_t){VA_RECMR_PROFILE}ULL;
    uint32_t ccd = *(const volatile uint32_t *)(uintptr_t){VA_CCD_ID}ULL;
    st->ccd_id = ccd;
    st->recmr_profile = prof;

    uint32_t fbytes = st->frame_bytes;
    if (st->align_packing == 1U && ccd != st->align_ccd && ccd != 0U &&
        (uint32_t)(fbytes - 1U) >= {RA10_MAX_FRAME_BYTES}U) {{
        uint8_t qreq[64];
        ra10_zero(qreq, 64U);
        *(uint64_t *)(qreq + 0x00U) = st->align_addrs[0];
        *(uint32_t *)(qreq + 0x20U) = 1U;
        fw_align_raw_slot(ccd, qreq);
        uint32_t qfb = *(const volatile uint32_t *)(qreq + 0x14U);
        if ((uint32_t)(qfb - 1U) < {RA10_MAX_FRAME_BYTES}U) {{
            ra10_copy_geom(st, qreq);
            st->align_ccd = ccd;
            fbytes = qfb;
        }}
    }}
    uint32_t sb = st->stride_bytes;
    if (sb != 0U && st->align_addrs[0] != 0ULL) {{
        const uint32_t *r = st->reserved;
        uint64_t hw_a = (r[10] == sb) ? (((uint64_t)r[9] << 32) | (uint64_t)r[8])
                      : (r[7]  == sb) ? (((uint64_t)r[6] << 32) | (uint64_t)r[5])
                                      : 0ULL;
        if (hw_a != 0ULL && hw_a != st->align_addrs[0]) {{
            int64_t delta = (int64_t)hw_a - (int64_t)st->align_addrs[0];
            if ((uint64_t)(delta + 0x100000LL) < 0x200000ULL) {{
                #pragma clang loop unroll(disable)
                for (uint32_t i = 0; i < 10U; ++i) {{
                    st->align_addrs[i] = (uint64_t)((int64_t)st->align_addrs[i] + delta);
                }}
                st->reserved[12] = (uint32_t)delta;
            }}
        }}
    }}
    const volatile uint8_t *mc = ra10_movie_ctx();
    uint32_t fps = *(const volatile uint32_t *)(uintptr_t){VA_UI_MOVIE_FPS}ULL
                 | (mc ? *(const volatile uint32_t *)(mc + 0x3FA0U) : 0U);
    uint32_t max_fb = ((fps - 1U) > 2U)
        ? {RA10_OG_GUARD_BYTES}U : {RA10_MAX_FRAME_BYTES}U;
    uint32_t fail_code = 1U;
    if (st->align_packing != 1U || (uint32_t)(fbytes - 1U) >= max_fb || prof >= 32U) {{
        goto skip_out;
    }}
    fail_code = 2U;
    uint64_t ent = {VA_RECMR_POOL_TBL}ULL + ((uint64_t)(prof * 26U + 0x0FU) * 32ULL);
    uint32_t cnt = *(const volatile uint32_t *)(uintptr_t)ent;
    uint64_t ptr = *(const volatile uint64_t *)(uintptr_t)(ent + 8ULL);
    if (cnt < 5U || (ptr - 0x02D13000ULL) >= 0x0158C000ULL) {{
        goto skip_out;
    }}
    uint32_t keep = 2U + (uint32_t)(cnt >= 7U);
    uint32_t own  = keep + 1U;
    uint32_t slot_cap = *(const volatile uint32_t *)(uintptr_t)(ptr + 24ULL);
    uint32_t clen = ((fbytes + 63U) & ~63U) + 64U;
    uint32_t rec_bytes = clen + {RA10_TAIL_BYTES}U;
    uint32_t fpa = slot_cap / rec_bytes;
    uint64_t aav_hdr = ((const volatile uint64_t *)(uintptr_t){VA_RECMR_RING_PTRS}ULL)[0x0FU];
    if (fpa < 4U || (aav_hdr >> 30) != 1ULL) {{
        goto skip_out;
    }}
    volatile uint32_t *ring = (volatile uint32_t *)(uintptr_t)aav_hdr;
    uint32_t r_max = ring[3];
    if (r_max < 5U || (ring[0] | ring[1] | ring[2]) >= keep) {{
        fail_code = 3U;
        goto skip_out;
    }}

    st->aav_hdr_va = aav_hdr;
    st->aav_slot_cap = slot_cap;
    st->orig_aav_max_slots = r_max;
    st->frames_per_aav = fpa;
    st->ring_cap = fpa * own;
    __atomic_store_n(&ring[3], keep, __ATOMIC_RELEASE);
    st->shrunk_aav_active = 1U;

    uint64_t pslot = ptr + (uint64_t)(keep * 48U + 8U);
    #pragma clang loop unroll(disable)
    for (uint32_t i = 0; i < own; ++i) {{
        st->aav_slot_addrs[i] = *(const volatile uint64_t *)(uintptr_t)pslot;
        pslot += 48ULL;
    }}
    st->copy_len = clen;
    st->frame_rec_bytes = rec_bytes;

    /* Construct "A:\\G5____.FRW\\0" on stack (zero .rodata section; digits filled by ra10_fmt_dec4) */
    union {{ uint64_t u[2]; char s[16]; }} path;
    path.u[0] = 0x00000035475C3A41ULL;
    path.u[1] = 0x0000005752462E00ULL;
    uint32_t ci = st->clip_index;
    while (ci < {max_clips}U) {{
        uint32_t pfd = 0U;
        ra10_fmt_dec4(path.s + 5, ci);
        if (fw_fs_open_nondcf(path.s, 0U, (void *)0, &pfd) != 0) break;
        if (pfd != 0U) fw_fs_close_nondcf(pfd, (void *)0);
        ci++;
    }}
    st->clip_index = ci;
    if (ci >= {max_clips}U) {{
        fail_code = 4U;
        goto skip_out;
    }}

    uint32_t fd = 0U;
    int32_t orc = fw_fs_open_nondcf(path.s, 1U, (void *)0, &fd);
    st->open_rc = orc;
    st->raw_fd = fd;
    if (orc != 0 || fd == 0U) {{
        fail_code = 4U;
        goto skip_out;
    }}
    __atomic_store_n(&st->stream_state, 1U, __ATOMIC_RELEASE);
    return;

skip_out:
    st->skip_reason = fail_code;
    __atomic_store_n(&st->stream_state, 2U, __ATOMIC_RELEASE);
    ra10_restore_aav(st);
}}

__attribute__((minsize))
static void ra10_fill_meta_ext(const RawA5AMeta *st, Ra10MetaExt64 *ex) {{
    ex->ext_magic = {RM6E_MAGIC}U;
    ex->ext_version = 1U;
    ex->fw_ver_num = {fw_ver_num}U;
    ex->rec_start_tick10 = st->prev_tick10;
    ex->stop_reason = st->reserved[13];

    const volatile uint8_t *mc = ra10_movie_ctx();
    if (mc != (const volatile uint8_t *)0) {{
        const volatile uint8_t *mc4 = mc + 0x4000U;
        const volatile uint16_t *wb = (const volatile uint16_t *)(mc + 0x6390U);
        __asm__("" : "+r"(mc4), "+r"(wb));
        ex->wb_g = wb[0];
        ex->wb_r = wb[1];
        ex->wb_b = wb[2];
        ex->aperture_f100 = *(const volatile uint16_t *)(mc4 + 0x72CU);
        ex->iso = *(const volatile uint32_t *)(mc4 + 0x9C4U);
        ex->shutter_tv_x100 = *(const volatile int32_t *)(mc4 + 0x718U);
        ex->iso_sv_x100 = *(const volatile uint16_t *)(mc4 + 0x9CAU);
        ex->focal_raw = *(const volatile uint16_t *)(mc4 + 0x9C8U);
        ex->fps_idx = *(const volatile uint32_t *)(mc + 0x3FA0U);
        ex->meta_flags = 0x3FU;
    }}
    ex->ext_crc32 = crc32_buf((const uint8_t *)ex, 60U);
}}

__attribute__((minsize))
static void ra10_dmac_enqueue_frame(RawA5AMeta *st, const IsrFrameEntry *fe) {{
    uint32_t rhead = st->ring_head;
    uint32_t depth = rhead - __atomic_load_n(&st->ring_tail, __ATOMIC_ACQUIRE);
    if (depth >= st->ring_cap) {{
        st->frames_dropped_ring++;
        return;
    }}

    uint64_t src_raw = fe->araw_addr;
    uint64_t src_aligned = src_raw & ~63ULL;
    Ra10Tail128 *tail = (Ra10Tail128 *)(st + 1);
    Ra5fFooter64 *ft = &tail->ft;

    uint32_t dummy_rem = 0U;
    uint64_t rec_va = ra10_ring_slot_addr(st, rhead, &dummy_rem);
    uint32_t clen = st->copy_len;
    uint32_t t0 = fw_tick_ms();
    if (st->frames_dmac_ok == 0U) st->last_frame_tick_ms = t0;

    for (uint32_t off = 0U; off < clen; ) {{
        uint32_t rem = clen - off;
        uint32_t chunk = (rem > {RA10_DMAC_CHUNK}U) ? {RA10_DMAC_CHUNK}U : rem;
        if (fw_dmac_copy_sync(rec_va + (uint64_t)off, src_aligned + (uint64_t)off, chunk) != 1U) {{
            goto dmac_err;
        }}
        off += chunk;
    }}

    uint32_t dms = fw_tick_ms() - t0;
    uint32_t d1 = depth + 1U;
    ra10_zero(tail, {RA10_TAIL_BYTES}U);
    ra10_fill_meta_ext(st, &tail->ext);

    ft->magic = {RA5F_MAGIC}U;
    ft->frame_seq = fe->seq;
    ft->tick10 = fe->tick10;
    ft->src_lead = (uint32_t)(src_raw - src_aligned);
    ft->dma_src_phys_addr = src_raw;
    ft->frame_bytes = st->frame_bytes;
    ft->copy_len = clen;
    ft->width_px = (uint16_t)st->width_px;
    ft->height_rows = (uint16_t)st->height_rows;
    ft->stride_bytes = st->stride_bytes;
    ft->ccd_id = st->ccd_id;
    ft->ring_depth = (uint16_t)d1;
    ft->clip_index = st->clip_index;
    ft->dmac_ms = dms;
    ft->crc32 = crc32_buf((const uint8_t *)ft, 60U);

    uint64_t tail_va = (uint64_t)(uintptr_t)tail;
    fw_cache_civac(tail_va, {RA10_TAIL_BYTES}U);
    if (fw_dmac_copy_sync(rec_va + (uint64_t)clen, tail_va, {RA10_TAIL_BYTES}U) != 1U) {{
dmac_err:
        st->dmac_errors++;
        return;
    }}

    st->frames_dmac_ok++;
    if (d1 > st->peak_ring_depth) st->peak_ring_depth = d1;
    __atomic_store_n(&st->ring_head, rhead + 1U, __ATOMIC_RELEASE);
}}

__attribute__((noinline, minsize))
static void ra10_pump(RawA5AMeta *st) {{
    st->pump_calls++;
    if (st->stream_state == 0U) {{
        ra10_lazy_open(st);
    }}
    if (st->stream_state != 1U) {{
        return;
    }}

    while (st->isr_tail != __atomic_load_n(&st->isr_head, __ATOMIC_ACQUIRE)) {{
        uint32_t it = st->isr_tail;
        IsrFrameEntry fe = st->isr_q[it & 15U];
        __atomic_store_n(&st->isr_tail, it + 1U, __ATOMIC_RELEASE);
        if (st->max_frames_cap == 0U || st->frames_dmac_ok < st->max_frames_cap) {{
            ra10_dmac_enqueue_frame(st, &fe);
        }}
    }}
    ra10_kick(st, 0U);
}}

__attribute__((minsize))
void ra10_hook_recmvf_dmac_copy(void *recmv_ctx) {{
    fw_recmvf_dmac_copy(recmv_ctx);

    RawA5AMeta *st = ra10_ready_state();
    if (!st || __atomic_load_n(&st->io_fatal, __ATOMIC_ACQUIRE) != 0U) {{
        return;
    }}
    ra10_pump(st);
}}

__attribute__((minsize))
uint32_t ra10_hook_recmvf_close(const void *recmv_ctx) {{
    uint32_t rc = fw_recmvf_post_close(recmv_ctx);

    RawA5AMeta *st = ra10_ready_state();
    if (!st) {{
        return rc;
    }}

    __atomic_store_n(&st->stream_state, 3U, __ATOMIC_RELEASE);
    uint32_t t_close = fw_tick_ms();
    st->close_tick_ms = t_close;

    if (st->raw_fd != 0U) {{
        while (1) {{
            ra10_kick(st, 0U);
            uint32_t fatal = __atomic_load_n(&st->io_fatal, __ATOMIC_ACQUIRE);
            if (!__atomic_load_n(&st->fs_inflight, __ATOMIC_ACQUIRE) &&
                (fatal || __atomic_load_n(&st->ring_tail, __ATOMIC_ACQUIRE) >= st->ring_head)) break;
            if ((fw_tick_ms() - t_close) >= {RA10_DRAIN_TIMEOUT_MS}U) {{ st->drain_timed_out = 1U; goto drain_done; }}
            fw_dly_tsk(2U);
        }}
        st->close_rc = fw_fs_close_nondcf(st->raw_fd, (void *)0);
drain_done:
        st->raw_fd = 0U;
    }}

    ra10_restore_aav(st);

    st->crc32 = 0U;
    st->crc32 = crc32_buf((const uint8_t *)st, {RA10_META_BYTES}U);

    char meta_suf[7];
    meta_suf[0] = 'O'; meta_suf[1] = '5'; meta_suf[6] = '\\0';
    ra10_fmt_dec4(meta_suf + 2, st->clip_index);
    if (fw_sd_dump_buf(13U, (const void *)st, {RA10_META_BYTES}U, (void *)0, meta_suf) != 0) {{
        if (++st->sd_failures >= {sd_fail_limit}U) st->stopped = 1U;
    }} else {{
        st->sd_failures = 0U;
    }}
    st->clip_index++;
    __atomic_store_n(&st->stream_state, 0U, __ATOMIC_RELEASE);
    return rc;
}}
"""


def compile_raw_a_recorder(gfx: FirmwareImage, version: str = "2.50") -> Dict[str, Any]:
    """Compile and audit the RAW-A v1.0 recorder binary for GFX100 II v2.50 or v2.51."""
    if version not in FW_PROFILES:
        raise ValueError(f"Unsupported firmware version: {version}")
    prof = FW_PROFILES[version]
    ext_calls: Dict[str, int] = prof["external_calls"]

    if gfx.read(CAVE_BASE, CAVE_SIZE_RA_ONLY) != bytes(CAVE_SIZE_RA_ONLY):
        raise ValueError(f"v{version} Section-5 cave {CAVE_BASE:#x}+{CAVE_SIZE_RA_ONLY} is non-zero")

    for sym, va in ext_calls.items():
        actual_16 = gfx.read(va, 16)
        got_sha = hashlib.sha256(actual_16).hexdigest()[:16]
        want_sha = EXTERNAL_PROLOGUE_SHA256[sym]
        if got_sha != want_sha:
            raise ValueError(f"v{version} prologue digest mismatch for {sym} @ {va:#x}: {got_sha} != {want_sha}")

    c_src = make_raw_a_v10_c(fw_ver_num=prof["fw_ver_num"])
    linked = compile_and_link_c(
        c_src,
        extern_syms=ext_calls,
        cave_va=CAVE_BASE,
        cave_cap=CAVE_SIZE_RA_ONLY,
    )

    hooks: List[Dict[str, Any]] = []
    for name, site, stock_tgt, fn_name in HOOK_SITES:
        old_word = enc_bl(site, stock_tgt)
        actual_word = gfx.unpack("<I", site)[0]
        if actual_word != old_word:
            raise ValueError(f"v{version} hook {name} @ {site:#x}: got {actual_word:#x}, want {old_word:#x}")
        hook_entry = linked["symbols"][fn_name]
        hooks.append(
            {
                "name": name,
                "site": site,
                "old_word": old_word,
                "new_word": enc_bl(site, hook_entry),
                "hook_entry": hook_entry,
            }
        )

    return {
        "version": version,
        "fw_ver_num": prof["fw_ver_num"],
        "linked": linked,
        "hooks": hooks,
        "cave_base": CAVE_BASE,
        "cave_size_used": linked["size"],
        "bss_base": BSS_BASE,
        "bss_size": RA10_BSS_INIT_BYTES,
        "payload_sha256": linked["sha256"],
    }


def _assemble_lzss_leaf_helper(
    *,
    fw_ver_num: int,
    hooks_va: int,
    chunks_va: int,
    cave_cap: int,
    raw_len: int,
    src_off: int,
    zero_tail_32: bool,
) -> Dict[str, Any]:
    """Assemble the pure-leaf guarded LZSS boot decompressor at `LEAF_HELPER_BASE`."""
    bss_words = RA10_BSS_INIT_BYTES // 4
    cave_words = cave_cap // 4
    bss_delta = CAVE_BASE - BSS_BASE  # 0x9E0 (single `sub` instruction)
    tail_zero_insns = (
        ["stp xzr, xzr, [x16]", "stp xzr, xzr, [x16, #16]"]
        if zero_tail_32
        else ["str xzr, [x16]"]
    )
    if chunks_va >= hooks_va:
        load_chunks_insn = [f"add x9, x8, #{chunks_va - hooks_va}"]
    else:
        load_chunks_insn = [f"sub x9, x8, #{hooks_va - chunks_va}"]
    asm = [
        "cbnz w19, 9f",
        f"movz x8, #{hooks_va & 0xffff}",
        f"movk x8, #{hooks_va >> 16}, lsl #16",
        "mov x9, x8",
        "1: ldp w10, w11, [x9], #12",
        "cbz w10, 2f",
        "ldr w12, [x10]",
        "cmp w12, w11",
        "b.ne 9f",
        "b 1b",
        f"2: movz x14, #{CAVE_BASE & 0xffff}",
        f"movk x14, #{CAVE_BASE >> 16}, lsl #16",
        "mov x10, x14",
        f"mov w13, #{cave_words}",
        "3: ldr w11, [x10], #4",
        "cbnz w11, 9f",
        "subs w13, w13, #1",
        "b.ne 3b",
        f"sub x10, x14, #{bss_delta}",
        "mov x15, x10",
        f"mov w13, #{bss_words}",
        "4: str wzr, [x10], #4",
        "subs w13, w13, #1",
        "b.ne 4b",
        f"movz x11, #{RA5A_MAGIC & 0xffff}",
        f"movk x11, #{RA5A_MAGIC >> 16}, lsl #16",
        f"movk x11, #{RA10_VERSION}, lsl #32",
        f"mov w12, #{fw_ver_num}",
        "stp x11, x12, [x15]",
        *load_chunks_insn,
        f"add x11, x14, #{src_off}",
        "mov x15, x11",
        "5: ldp w10, w13, [x9], #8",
        "cbz w10, 7f",
        "6: ldr w12, [x10], #4",
        "str w12, [x11], #4",
        "subs w13, w13, #1",
        "b.ne 6b",
        "b 5b",
        "7: mov x11, x14",
        f"add x16, x14, #{raw_len}",
        "10: ldrb w12, [x15], #1",
        "mov w17, #4",
        "11: cmp x11, x16",
        "b.hs 18f",
        "and w10, w12, #3",
        "lsr w12, w12, #2",
        "ldrb w13, [x15], #1",
        "cbnz w10, 12f",
        "strb w13, [x11], #1",
        "b 16f",
        "12: cmp w10, #2",
        "b.eq 14f",
        "and w9, w13, #0x3f",
        "lsr w13, w13, #6",
        "add w13, w13, #2",
        "add w9, w9, #1",
        "tbz w10, #1, 15f",
        "add w9, w9, #16",
        "lsl w9, w9, #2",
        "b 15f",
        "14: ldrb w9, [x15], #1",
        "orr w9, w13, w9, lsl #8",
        "and w13, w9, #0xf",
        "add w13, w13, #2",
        "lsr w9, w9, #4",
        "add w9, w9, #1",
        "15: sub x10, x11, w9, uxtw",
        "17: ldrb w9, [x10], #1",
        "strb w9, [x11], #1",
        "subs w13, w13, #1",
        "b.ne 17b",
        "16: subs w17, w17, #1",
        "b.ne 11b",
        "b 10b",
        "18:",
        *tail_zero_insns,
        "mov x10, x14",
        "19: dc cvac, x10",
        "add x10, x10, #32",
        "cmp x10, x16",
        "b.ls 19b",
        "mov x9, x8",
        "20: ldr w10, [x9], #8",
        "cbz w10, 9f",
        "ldr w11, [x9], #4",
        "str w11, [x10]",
        "dc cvac, x10",
        "b 20b",
        "9: dsb ish",
        "ic ialluis",
        "ret",
    ]
    c_src = f"""
        #include <stdint.h>
        __attribute__((naked)) void install_ra10_leaf(void) {{
            __asm__ volatile({json.dumps(chr(10).join(asm))});
        }}
    """
    return compile_and_link_c(
        c_src,
        extern_syms={},
        cave_va=LEAF_HELPER_BASE,
        cave_cap=LEAF_HELPER_END - LEAF_HELPER_BASE,
    )


def build_raw_a_leaf(
    gfx: FirmwareImage,
    version: str = "2.50",
    *,
    with_hdmi: bool = False,
    cached_compiled: Optional[Dict[str, Any]] = None,
    extra_rx_pools: Optional[List[Tuple[int, int]]] = None,
) -> Dict[str, Any]:
    """Build the guarded LZSS Section-4 leaf installer for RAW-A v1.0 (optionally co-packed with HDMI 4:3)."""
    compiled = cached_compiled if cached_compiled is not None else compile_raw_a_recorder(gfx, version=version)
    fw_ver_num: int = compiled["fw_ver_num"]
    ra_blob: bytes = compiled["linked"]["bytes"]

    hooks: List[Tuple[int, int, int]] = [
        (h["site"], h["old_word"], h["new_word"]) for h in compiled["hooks"]
    ]
    hdmi_runtime_va: Optional[int] = None

    if with_hdmi:
        cave_cap = CAVE_SIZE_WITH_HDMI
        if gfx.read(CAVE_BASE, cave_cap) != bytes(cave_cap):
            raise ValueError(f"v{version} extended page-0 cave {CAVE_BASE:#x}+{cave_cap} is non-zero")
        hdmi_runtime_va = CAVE_BASE + len(ra_blob)
        hdmi_rt, hdmi_old, hdmi_new = assemble_hdmi_sec5_runtime(gfx, hdmi_runtime_va)
        payload = ra_blob + hdmi_rt
        hooks.append((HDMI_SITE, hdmi_old, hdmi_new))
    else:
        cave_cap = CAVE_SIZE_RA_ONLY
        payload = ra_blob

    raw_len = len(payload)
    tail_zero_bytes = 32 if with_hdmi else 8
    if raw_len + tail_zero_bytes > cave_cap:
        raise RuntimeError(
            f"RAW-A payload + {tail_zero_bytes} B tail-zero ({raw_len + tail_zero_bytes} B) "
            f"exceeds cave capacity ({cave_cap} B)"
        )
    comp = lzss_2bit_compress(payload)
    pad_len = (4 - (len(comp) % 4)) % 4
    comp_padded = comp + bytes(pad_len)
    ip = lzss_2bit_verify_inplace(comp, payload, cave_cap=cave_cap - pad_len)
    if not ip["ok"]:
        raise RuntimeError(f"In-place LZSS overlap: {ip}")
    src_off = cave_cap - len(comp_padded)

    # Hook table lives at LEAF_META_BASE (0x016F5FA0): 64 B (5 hooks) or 76 B (6 hooks)
    hook_words: List[int] = []
    old_hooks: Dict[int, int] = {}
    new_hooks: Dict[int, int] = {}
    for site, ow, nw in hooks:
        old_hooks[site] = ow
        new_hooks[site] = nw
        hook_words.extend((site, ow, nw))
    hook_words.append(0)
    hook_bytes = len(hook_words) * 4
    meta_rem_start = LEAF_META_BASE + hook_bytes
    if meta_rem_start > LEAF_META_END:
        raise RuntimeError(f"Hook metadata overflow: {hook_bytes} B > {LEAF_META_END - LEAF_META_BASE} B")

    # Compile helper once to measure exact size (chunks_va uses immediate add/sub from x8 so size is invariant)
    probe_helper = _assemble_lzss_leaf_helper(
        fw_ver_num=fw_ver_num,
        hooks_va=LEAF_META_BASE,
        chunks_va=LEAF_HELPER_BASE + 0x180,
        cave_cap=cave_cap,
        raw_len=raw_len,
        src_off=src_off,
        zero_tail_32=with_hdmi,
    )
    helper_size = probe_helper["size"]
    after_helper = LEAF_HELPER_BASE + helper_size

    # Decide chunk table placement & available Section-4 chunk pools
    if not with_hdmi:
        # Classic 3-chunk layout: chunk table fits right after hooks in 0x016F5FA0..0x016F5FFC (92 B / 96 B)
        chunks_va = meta_rem_start
        chunk_pools: List[Tuple[int, int]] = list(SEC4_DATA_TAILS_BASE)
        chunks_cap = LEAF_META_END - chunks_va
    else:
        # 6-in-1 layout: chunk table sits right after helper (up to 5 chunks = 44 B);
        # remaining owned RX tails (after chunk_table + after 6 hooks) absorb the small LZSS spill.
        chunks_va = after_helper
        chunks_cap = min(44, LEAF_HELPER_END - chunks_va)
        rx_spill_start = chunks_va + chunks_cap
        chunk_pools = list(SEC4_DATA_TAILS_EXT)
        if meta_rem_start < LEAF_META_END:
            chunk_pools.append((meta_rem_start, LEAF_META_END))
        if rx_spill_start < LEAF_HELPER_END:
            chunk_pools.append((rx_spill_start, LEAF_HELPER_END))
        if extra_rx_pools:
            for s, e in extra_rx_pools:
                if e - s >= 4:
                    chunk_pools.append((s, e))

    # Allocate compressed payload across verified all-zero Section-4 pools
    chunk_table: List[Tuple[int, int]] = []
    words: Dict[int, Tuple[int, int]] = {}
    off = 0
    for s, e in chunk_pools:
        if off >= len(comp_padded):
            break
        take = min(len(comp_padded) - off, e - s)
        take -= take % 4
        if take <= 0:
            continue
        if gfx.read(s, take) != bytes(take):
            raise ValueError(f"Non-zero stock chunk {s:#x}+{take} in v{version}")
        chunk_table.append((s, take // 4))
        for i in range(0, take, 4):
            (w,) = U32.unpack_from(comp_padded, off + i)
            if w != 0:
                words[s + i] = (0, w)
        off += take
    if off != len(comp_padded):
        raise RuntimeError(
            f"Compressed payload {len(comp_padded)} B exceeds Section-4 pools ({off} B available)"
        )

    chunk_words: List[int] = []
    for src, nw in chunk_table:
        chunk_words.extend((src, nw))
    chunk_words.append(0)
    if len(chunk_words) * 4 > chunks_cap:
        raise RuntimeError(f"Chunk table {len(chunk_words) * 4} B exceeds {chunks_cap} B")

    # Assemble final helper with exact `chunks_va`
    helper = _assemble_lzss_leaf_helper(
        fw_ver_num=fw_ver_num,
        hooks_va=LEAF_META_BASE,
        chunks_va=chunks_va,
        cave_cap=cave_cap,
        raw_len=raw_len,
        src_off=src_off,
        zero_tail_32=with_hdmi,
    )
    if helper["size"] != helper_size:
        raise RuntimeError(f"Helper size changed on final pass: {helper_size} -> {helper['size']}")

    # Verify zero stock bytes and write helper + hooks + chunks into Section-4 map
    for base, data_words in (
        (LEAF_META_BASE, hook_words),
        (chunks_va, chunk_words),
    ):
        nbytes = len(data_words) * 4
        if gfx.read(base, nbytes) != bytes(nbytes):
            raise ValueError(f"Non-zero stock metadata at {base:#x}+{nbytes} in v{version}")
        for i, w in enumerate(data_words):
            if w != 0:
                addr = base + i * 4
                if addr in words:
                    raise ValueError(f"Metadata overlap @ {addr:#x}")
                words[addr] = (0, w)

    if gfx.read(LEAF_HELPER_BASE, helper["size"]) != bytes(helper["size"]):
        raise ValueError(f"Non-zero helper range {LEAF_HELPER_BASE:#x}+{helper['size']} in v{version}")
    for i in range(0, helper["size"], 4):
        (w,) = U32.unpack_from(helper["bytes"], i)
        if w != 0:
            addr = LEAF_HELPER_BASE + i
            if addr in words:
                raise ValueError(f"Helper overlap @ {addr:#x}")
            words[addr] = (0, w)

    return {
        "entry": helper["symbols"]["install_ra10_leaf"],
        "helper_size": helper["size"],
        "words": words,
        "chunk_table": chunk_table,
        "compressed_bytes": len(comp),
        "raw_bytes": raw_len,
        "cave_cap": cave_cap,
        "inplace_min_gap_bytes": ip["min_gap_bytes"],
        "old_hooks": old_hooks,
        "new_hooks": new_hooks,
        "blob": payload,
        "with_hdmi": with_hdmi,
        "hdmi_runtime_va": hdmi_runtime_va,
        "payload_sha256": hashlib.sha256(payload).hexdigest(),
    }


def build_raw_a_standalone(
    gfx: FirmwareImage,
    version: str = "2.50",
) -> Tuple[List[dict], dict]:
    """Build standalone RAW-A v1.0 Section-4 manifest (48 B trampoline + LZSS leaf)."""
    layout = video_layout(gfx, version)
    leaf = build_raw_a_leaf(gfx, version=version, with_hdmi=False)

    tramp_va = 0x016F5400
    if gfx.read(tramp_va, 48) != bytes(48):
        raise ValueError(f"Minimal trampoline range {tramp_va:#x}+48 non-zero in v{version}")
    boot_old = enc_bl(layout.sec5_hook_addr, layout.sec5_loader_target)
    if gfx.unpack("<I", layout.sec5_hook_addr)[0] != boot_old:
        raise ValueError(f"Unexpected Section-5 loader call @ {layout.sec5_hook_addr:#x}")

    tramp_insns = [
        0xA9BE7BFD,
        0xF9000BF3,
        enc_bl(tramp_va + 0x08, layout.sec5_loader_target),
        0x2A0003F3,
        0x35000080,
        enc_bl(tramp_va + 0x14, leaf["entry"]),
        0xD5033B9F,
        0xD5033FDF,
        0x2A1303E0,
        0xF9400BF3,
        0xA8C27BFD,
        0xD65F03C0,
    ]
    by_addr: Dict[int, Tuple[int, int]] = {
        layout.sec5_hook_addr: (boot_old, enc_bl(layout.sec5_hook_addr, tramp_va)),
    }
    for i, w in enumerate(tramp_insns):
        by_addr[tramp_va + i * 4] = (0, w)
    for a, pair in leaf["words"].items():
        if a in by_addr:
            raise ValueError(f"RAW-A standalone overlap @ {a:#x}")
        by_addr[a] = pair

    words = [{"address": a, "old": by_addr[a][0], "new": by_addr[a][1]} for a in sorted(by_addr)]
    meta = {
        "version": version,
        "helper_bytes": leaf["helper_size"],
        "compressed_bytes": leaf["compressed_bytes"],
        "raw_bytes": leaf["raw_bytes"],
        "hooks": len(leaf["new_hooks"]),
        "words": len(words),
        "payload_sha256": leaf["payload_sha256"],
    }
    return words, meta
