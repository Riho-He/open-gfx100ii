/* GFX100 II v2.50 / v2.51 Stills RF Digital Crop Runtime Hooks & State Gates.
 *
 * Strictly freestanding AArch64 (-mgeneral-regs-only, zero FP/NEON, zero libc,
 * zero writable static storage inside .text/.rodata). All mutable state lives
 * in zero-initialized volatile RAM at RF_STATE_VA (0x00DB1060) and the 4 KiB
 * per-FrameId shot-slot table at RF_STATE->shot_slots_va.
 */

#include "rf_crop_shared.h"

static inline int32_t rf_ctx_to_fid(uintptr_t ctx)
{
    if (ctx == 0U)
        return -1;
    uint64_t pool_base = *(volatile uint64_t *)(uintptr_t)RF_FW_CTX_POOL_PTR_VA;
    if (pool_base == 0U || (uint64_t)ctx < pool_base)
        return -1;
    uint64_t diff = (uint64_t)ctx - pool_base;
    if (diff >= (uint64_t)RF_FRAME_ID_MAX * RF_FW_CTX_STRIDE)
        return -1;
    uint64_t fid = diff / RF_FW_CTX_STRIDE;
    if (fid * RF_FW_CTX_STRIDE != diff)
        return -1;
    return (int32_t)fid;
}

static inline uint32_t rf_ctx_u32(uintptr_t ctx, uintptr_t off)
{
    return *(volatile uint32_t *)(ctx + off);
}

static inline uint32_t rf_ctx_gates_ok(uintptr_t ctx, uint32_t aspect, int check_rec_size)
{
    uint32_t rec_mode = rf_ctx_u32(ctx, RF_CTX_OFF_REC_MODE);
    if ((rec_mode - 0x21U) > 3U)
        return 0U;

    uint32_t drive = rf_ctx_u32(ctx, RF_CTX_OFF_DRIVE_MODE);
    if (drive > 1U)
        return 0U;

    if (rf_ctx_u32(ctx, RF_CTX_OFF_ALT_YC) != 0U)
        return 0U;

    if (rf_ctx_u32(ctx, RF_CTX_OFF_SIZE_RAW) != 0U)
        return 0U;

    if (check_rec_size && rf_ctx_u32(ctx, RF_CTX_OFF_REC_SIZE) != 0U)
        return 0U;

    uint32_t ctx_aspect = rf_ctx_u32(ctx, RF_CTX_OFF_ASPECT);
    if (ctx_aspect > (uint32_t)RF_7_6 || ctx_aspect != aspect)
        return 0U;

    uint32_t rec_kind = rf_ctx_u32(ctx, RF_CTX_OFF_REC_KIND);
    if ((rec_kind & ~2U) != 0U) /* only 0 (JPEG) or 2 (RAW+JPEG) */
        return 0U;

    if (rf_ctx_u32(ctx, RF_CTX_OFF_LIVE_QUAL) > 2U) /* only Normal/Fine/SuperFine */
        return 0U;

    if (rf_ctx_u32(ctx, RF_CTX_OFF_IMG_QUAL) >= 5U) /* reject TIFF 5/6/7 */
        return 0U;

    if (rf_ctx_u32(ctx, RF_CTX_OFF_HEIF) != 0U) /* reject HEIF */
        return 0U;

    return 1U;
}

uint32_t rf_crop_disable_reason(void)
{
    uint32_t rec_mode = *(volatile uint32_t *)(uintptr_t)RF_FW_REC_MODE_VA;
    if ((rec_mode - 0x21U) > 3U)
        return (uint32_t)RF_DIS_NOT_STILL;

    uint32_t f35 = *(volatile uint32_t *)(uintptr_t)RF_FW_35MM_ACTIVE_VA;
    uint32_t sz  = *(volatile uint32_t *)(uintptr_t)RF_FW_STILL_SIZE_VA;
    if (f35 != 0U || sz == 4U)
        return (uint32_t)RF_DIS_35MM_ACTIVE;

    uint32_t asp = *(volatile uint32_t *)(uintptr_t)RF_FW_STILL_ASPECT_VA;
    if (sz != 0U || asp > (uint32_t)RF_7_6)
        return (uint32_t)RF_DIS_SIZE_OR_ASP;

    uint32_t raw_mode = *(volatile uint32_t *)(uintptr_t)RF_FW_RAW_MODE_VA;
    if (raw_mode == 1U || raw_mode > 2U)
        return (uint32_t)RF_DIS_RAW_ONLY;

    uint32_t heif      = *(volatile uint32_t *)(uintptr_t)RF_FW_HEIF_MODE_VA;
    uint32_t qual      = *(volatile uint32_t *)(uintptr_t)RF_FW_JPEG_QUAL_VA;
    uint32_t snap_qual = *(volatile uint32_t *)(uintptr_t)RF_FW_SNAP_QUAL_VA;
    if (heif != 0U || qual > 2U || snap_qual >= 5U)
        return (uint32_t)RF_DIS_HEIF_OR_QUAL;

    uint32_t drive     = *(volatile uint32_t *)(uintptr_t)RF_FW_DRIVE_MODE_VA;
    uint32_t multi_exp = *(volatile uint32_t *)(uintptr_t)RF_FW_MULTI_EXP_VA;
    if (drive > 1U || multi_exp != 0U)
        return (uint32_t)RF_DIS_DRIVE_OR_MODE;

    return (uint32_t)RF_DIS_NONE;
}

uint32_t rf_crop_effective_idx(void)
{
    volatile struct rf_crop_state *st = RF_STATE;
    if ((__atomic_load_n(&st->installed_mask, __ATOMIC_ACQUIRE) & RF_INSTALLED_ALL_REQ)
            != RF_INSTALLED_ALL_REQ)
        return 0U;
    uint32_t idx = __atomic_load_n(&st->selected_idx, __ATOMIC_ACQUIRE);
    if (idx == 0U || idx > 3U)
        return 0U;
    if (rf_crop_disable_reason() != (uint32_t)RF_DIS_NONE)
        return 0U;
    return idx;
}

unsigned rf_crop_idx_to_mode(uint32_t idx)
{
    switch (idx) {
    case 1U: return (unsigned)RF_45;
    case 2U: return (unsigned)RF_63;
    case 3U: return (unsigned)RF_80;
    default: return (unsigned)RF_OFF;
    }
}

void rf_try_publish_row17_with_node(uint32_t set_bit, uint64_t node_va)
{
    volatile struct rf_crop_state *st = RF_STATE;
    uint32_t mask = __atomic_or_fetch(&st->installed_mask, set_bit, __ATOMIC_ACQ_REL);
    if ((mask & RF_INSTALLED_ALL_REQ) == RF_INSTALLED_ALL_REQ &&
        (mask & RF_INSTALLED_PUBLISHED) == 0U) {
        uint64_t row_va = st->publish_row17_va;
        if (row_va != 0U && node_va != 0U) {
            volatile uint32_t *item  = (volatile uint32_t *)(uintptr_t)row_va;
            volatile uint32_t *pad   = (volatile uint32_t *)(uintptr_t)(row_va + 4U);
            volatile uint64_t *child = (volatile uint64_t *)(uintptr_t)(row_va + 8U);
            *pad   = 0U;
            *child = node_va;
            __asm__ volatile("dsb sy" ::: "memory");
            __atomic_store_n(item, RF_CUSTOM_ITEM_ID, __ATOMIC_RELEASE);
            __asm__ volatile("dsb sy" ::: "memory");
            __atomic_or_fetch(&st->installed_mask, RF_INSTALLED_PUBLISHED, __ATOMIC_RELEASE);
        }
    }
}

void rf_try_publish_row17(uint32_t set_bit)
{
    rf_try_publish_row17_with_node(set_bit, (uint64_t)(uintptr_t)rf_crop_node_sym);
}

void rf_clear_shot_slot(uint32_t fid)
{
    if (fid >= RF_FRAME_ID_MAX)
        return;
    uint64_t slots_va = RF_STATE->shot_slots_va;
    if (slots_va == 0U)
        return;
    volatile struct rf_shot_slot *slot =
        &((volatile struct rf_shot_slot *)(uintptr_t)slots_va)[fid];
    __atomic_store_n(&slot->state, (uint8_t)RF_SLOT_EMPTY, __ATOMIC_RELEASE);
    slot->out_w    = 0U;
    slot->out_h    = 0U;
    slot->mode_idx = 0U;
    slot->aspect   = 0xFFU;
    slot->size_l   = 0U;
    __atomic_store_n(&slot->state, (uint8_t)RF_SLOT_EMPTY, __ATOMIC_RELEASE);
}

void rf_lock_shot(uintptr_t ctx)
{
    int32_t fid = rf_ctx_to_fid(ctx);
    if (fid < 0)
        return;
    uint64_t slots_va = RF_STATE->shot_slots_va;
    if (slots_va == 0U)
        return;
    volatile struct rf_shot_slot *slot =
        &((volatile struct rf_shot_slot *)(uintptr_t)slots_va)[(uint32_t)fid];

    /* Invalidate first so any interrupted lock fails closed as EMPTY. */
    __atomic_store_n(&slot->state, (uint8_t)RF_SLOT_EMPTY, __ATOMIC_RELEASE);

    uint32_t eff_idx    = rf_crop_effective_idx();
    uint32_t ctx_aspect = rf_ctx_u32(ctx, RF_CTX_OFF_ASPECT);
    uint32_t ctx_size_r = rf_ctx_u32(ctx, RF_CTX_OFF_SIZE_RAW);

    if (eff_idx != 0U && !rf_ctx_gates_ok(ctx, ctx_aspect, 0))
        eff_idx = 0U;

    slot->out_w    = 0U;
    slot->out_h    = 0U;
    slot->mode_idx = (uint8_t)eff_idx;
    slot->aspect   = (ctx_aspect <= (uint32_t)RF_7_6) ? (uint8_t)ctx_aspect : 0xFFU;
    slot->size_l   = (ctx_size_r == 0U) ? 1U : 0U;

    __atomic_store_n(&slot->state, (uint8_t)RF_SLOT_LOCKED, __ATOMIC_RELEASE);
}

uint32_t rf_center_hook(uint32_t size, uint32_t aspect,
                        struct rf_xp5_buffer *buf, uintptr_t ctx)
{
    if (!buf || ctx == 0U)
        return 0U;

    volatile struct rf_crop_state *st = RF_STATE;
    uint64_t slots_va = st->shot_slots_va;
    if (slots_va == 0U)
        return 0U;

    int32_t fid = rf_ctx_to_fid(ctx);
    if (fid < 0)
        return 0U;

    volatile struct rf_shot_slot *slot =
        &((volatile struct rf_shot_slot *)(uintptr_t)slots_va)[(uint32_t)fid];
    uint8_t cur_state = __atomic_load_n(&slot->state, __ATOMIC_ACQUIRE);

    /* Idempotent guard: if this exact shot was already cropped and *buf
       already carries the committed cropped dimensions, skip stock centering. */
    if (cur_state == (uint8_t)RF_SLOT_APPLIED) {
        uint32_t ow = slot->out_w;
        uint32_t oh = slot->out_h;
        if (ow != 0U && oh != 0U &&
            buf->width_x2 == (ow << 1) && buf->height == oh) {
            return 1U;
        }
        return 0U;
    }

    if (cur_state != (uint8_t)RF_SLOT_LOCKED)
        return 0U;

    uint32_t mode_idx      = slot->mode_idx;
    uint32_t locked_aspect = slot->aspect;
    uint32_t size_l        = slot->size_l;
    if (mode_idx == 0U || mode_idx > 3U || size_l != 1U)
        return 0U;
    if (size != 0U || aspect > (uint32_t)RF_7_6 || locked_aspect != aspect)
        return 0U;

    if (!rf_ctx_gates_ok(ctx, aspect, 1))
        return 0U;

    unsigned mode = rf_crop_idx_to_mode(mode_idx);
    if (mode == (unsigned)RF_OFF)
        return 0U;

    struct rf_window base;
    if (rf_crop_plan((unsigned)RF_OFF, aspect, &base) != RF_PASS)
        return 0U;

    /* Private non-overlapping stack copies (explicit field copies -> zero libc). */
    struct rf_xp5_buffer buf_copy;
    buf_copy.opaque   = buf->opaque;
    buf_copy.y        = buf->y;
    buf_copy.c        = buf->c;
    buf_copy.y_span   = buf->y_span;
    buf_copy.c_span   = buf->c_span;
    buf_copy.stride   = buf->stride;
    buf_copy.width_x2 = buf->width_x2;
    buf_copy.height   = buf->height;
    buf_copy.flags    = buf->flags;

    struct rf_xp5_dims dims_copy;
    dims_copy.kind          = 0U;
    dims_copy.width         = base.width;
    dims_copy.height        = base.height;
    dims_copy.raw_width     = 11808U;
    dims_copy.raw_height    = 8754U;
    dims_copy.active_width  = 11648U;
    dims_copy.active_height = 8736U;

    int ret = rf_crop_xp5(mode, size, aspect, &buf_copy, &dims_copy);
    if (ret == RF_APPLIED &&
        dims_copy.width != 0U && dims_copy.height != 0U &&
        dims_copy.width == (buf_copy.width_x2 >> 1) &&
        dims_copy.height == buf_copy.height &&
        dims_copy.raw_width == 11808U && dims_copy.raw_height == 8754U &&
        dims_copy.active_width == 11648U && dims_copy.active_height == 8736U) {
        buf->opaque   = buf_copy.opaque;
        buf->y        = buf_copy.y;
        buf->c        = buf_copy.c;
        buf->y_span   = buf_copy.y_span;
        buf->c_span   = buf_copy.c_span;
        buf->stride   = buf_copy.stride;
        buf->width_x2 = buf_copy.width_x2;
        buf->height   = buf_copy.height;
        buf->flags    = buf_copy.flags;

        slot->out_w = dims_copy.width;
        slot->out_h = dims_copy.height;
        __atomic_store_n(&slot->state, (uint8_t)RF_SLOT_APPLIED, __ATOMIC_RELEASE);
        __atomic_add_fetch(&st->applied_count, 1U, __ATOMIC_RELAXED);
        return 1U;
    }

    return 0U;
}

uint64_t rf_rec_size_check(uintptr_t ctx)
{
    if (ctx == 0U)
        return 0ULL;
    uint64_t slots_va = RF_STATE->shot_slots_va;
    if (slots_va == 0U)
        return 0ULL;

    int32_t fid = rf_ctx_to_fid(ctx);
    if (fid < 0)
        return 0ULL;

    volatile struct rf_shot_slot *slot =
        &((volatile struct rf_shot_slot *)(uintptr_t)slots_va)[(uint32_t)fid];
    if (__atomic_load_n(&slot->state, __ATOMIC_ACQUIRE) != (uint8_t)RF_SLOT_APPLIED)
        return 0ULL;

    uint32_t ow = slot->out_w;
    uint32_t oh = slot->out_h;
    if (ow == 0U || oh == 0U)
        return 0ULL;

    /* Low 32 bits -> w20 (expected width_x2), High 32 bits -> w0 (expected height). */
    return ((uint64_t)oh << 32) | ((uint64_t)ow << 1);
}
