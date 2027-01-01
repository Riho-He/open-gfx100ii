/*
 * GFX100 II v2.50 & v2.51 Live-View (LCD / EVF) Framing & Mask Hooks.
 *
 * Compiled with:
 *   clang --target=aarch64-none-elf -O2 -ffreestanding -fno-builtin
 *         -fno-stack-protector -mgeneral-regs-only -c
 *
 * Invariants:
 *   - Zero FP/AdvSIMD instructions in this translation unit.
 *   - Zero indirect branches (br/blr) — all stock Section-6 calls resolve via
 *     direct AArch64 BL to `liveview_spec.LV_CALLED_FW_FUNCS` (delta = 0).
 *   - Zero libc calls (no memcpy/memset) and zero writable static globals.
 *   - Live-view video scaling and AF/PDAF/face-eye coordinates remain untouched.
 */

#include "rf_crop_shared.h"

/* Stock Section-6 (`stream_02`) helpers (delta = 0 in v2.50 & v2.51),
 * supplied via `liveview_spec.LV_CALLED_FW_FUNCS` at link time:
 *   fw_lv_disp_w      = 0x063EE2D8
 *   fw_lv_disp_h      = 0x063EE320
 *   fw_lv_get_act_x   = 0x05FFF4A4
 *   fw_lv_get_act_y   = 0x05FFF60C
 *   fw_lv_get_act_w   = 0x05FFF804
 *   fw_lv_get_act_h   = 0x05FFF968
 *   fw_lv_evf_adjust  = 0x0600EC9C
 *   fw_lv_scale_x     = 0x06005590
 *   fw_lv_scale_y     = 0x060055DC
 *   fw_lv_draw_widget = 0x05FBA400
 */
extern uint32_t fw_lv_disp_w(void);
extern uint32_t fw_lv_disp_h(void);
extern int32_t  fw_lv_get_act_x(uint32_t aspect);
extern int32_t  fw_lv_get_act_y(uint32_t aspect);
extern int32_t  fw_lv_get_act_w(uint32_t aspect);
extern int32_t  fw_lv_get_act_h(uint32_t aspect);
extern void     fw_lv_evf_adjust(uint32_t *act_w, uint32_t *act_h,
                                 uint32_t *act_x, uint32_t *act_y);
extern uint32_t fw_lv_scale_x(uint32_t px_x);
extern uint32_t fw_lv_scale_y(uint32_t px_y);
extern void     fw_lv_draw_widget(const void *widget_104b);

/* Stock RGBA widget template geometry */
#define RF_WIDGET_SIZE_BYTES    0x68U
#define RF_WIDGET_TMPL_OFF      0x68UL
#define RF_LV_MASK_ALPHA_PCT    58U

/* Exact 256-bit allow-bitmap over Section-6 dispId 0x000..0x0FF.
 * Covers all 119 stills live-view screens (RECSTART*, RECMODE*, OSDOFF*,
 * RECZOOMON/OFF*, RECHISTOGRAM_RGB*, RECS1START*, FOCUSLOCK*, CAFCONTINUOUS*,
 * SELFTIMER, INTERVALTIMER, FOCUS_BKT_TIMER; both LCD/EVF and _H/_V).
 * Explicitly excludes Postview/RecSecPrev (0x0CF..0x0DA), PINTZOOM (0x097..0x0A8),
 * Movie, Panorama, Multi-Exposure, Pixel Shift, Playback, Menu, and WLAN. */
static const uint64_t rf_lv_disp_allow[4] = {
    0xFFE100FFFF0FFFF0ULL, /* dispId 0x00..0x3F */
    0x87F87F8201FFFE1FULL, /* dispId 0x40..0x7F */
    0x790F1E000007F87FULL, /* dispId 0x80..0xBF */
    0x0000000000007878ULL  /* dispId 0xC0..0xFF */
};

static inline uint32_t rf_abs_diff_u32(uint32_t a, uint32_t b)
{
    return (a >= b) ? (a - b) : (b - a);
}

static inline void rf_write_i16_le(uint8_t *buf, uint32_t off, int16_t val)
{
    uint16_t u = (uint16_t)val;
    buf[off]     = (uint8_t)(u & 0xFFU);
    buf[off + 1] = (uint8_t)(u >> 8);
}

static inline void rf_write_u16_le(uint8_t *buf, uint32_t off, uint16_t val)
{
    buf[off]     = (uint8_t)(val & 0xFFU);
    buf[off + 1] = (uint8_t)(val >> 8);
}

static void rf_emit_mask_strip(uint8_t *widget,
                               uint32_t x, uint32_t y,
                               uint32_t w, uint32_t h)
{
    if (w == 0U || h == 0U)
        return;
    rf_write_i16_le(widget, 0x1CU, (int16_t)x);
    rf_write_i16_le(widget, 0x1EU, (int16_t)y);
    rf_write_u16_le(widget, 0x24U, (uint16_t)w);
    rf_write_u16_le(widget, 0x26U, (uint16_t)h);
    fw_lv_draw_widget(widget);
}

/* ---------------------------------------------------------------------------
 * LV1 (`0x06012DB0` is_crop_frame_active)
 * --------------------------------------------------------------------------- */
uint32_t rf_lv_is_active_c(uintptr_t caller_lr)
{
    /* Never override stock aspect-ratio preview on the 9 aspect-override callers */
    if (caller_lr == 0x05FE7A78UL ||
        caller_lr == 0x05FFF5C4UL ||
        caller_lr == 0x05FFF758UL ||
        caller_lr == 0x05FFF92CUL ||
        caller_lr == 0x05FFFA90UL ||
        caller_lr == 0x05FFFBE8UL ||
        caller_lr == 0x05FFFD70UL ||
        caller_lr == 0x05FFFF4CUL ||
        caller_lr == 0x060000C0UL)
        return 0U;

    if (rf_crop_effective_idx() == 0U)
        return 0U;

    uint32_t disp_id = (uint32_t)*(volatile uint16_t *)(uintptr_t)RF_FW_DISP_ID_VA;
    if (disp_id >= 256U)
        return 0U;
    if (((rf_lv_disp_allow[disp_id >> 6] >> (disp_id & 63U)) & 1ULL) == 0ULL)
        return 0U;

    return 1U;
}

/* ---------------------------------------------------------------------------
 * LV2 (`0x06012E08` calc_crop_rect)
 * --------------------------------------------------------------------------- */
void rf_lv_calc_rect_c(uint32_t act_x, uint32_t act_y,
                       uint32_t act_w, uint32_t act_h,
                       uint32_t *out_rect4)
{
    if (!out_rect4)
        return;

    /* Fail-closed default: leave active rect unchanged */
    out_rect4[0] = act_x;
    out_rect4[1] = act_y;
    out_rect4[2] = act_w;
    out_rect4[3] = act_h;

    if (act_w == 0U || act_h == 0U || act_w > 4096U || act_h > 4096U)
        return;

    unsigned mode = rf_crop_idx_to_mode(rf_crop_effective_idx());
    if (mode == RF_OFF)
        return;

    uint32_t aspect = *(volatile uint32_t *)(uintptr_t)RF_FW_STILL_ASPECT_VA;
    if (aspect > RF_7_6)
        return;

    uint32_t disp_w = fw_lv_disp_w();
    uint32_t disp_h = fw_lv_disp_h();

    struct rf_window crop_win;
    uint32_t have_crop = 0U;

    /* Primary path: full-screen LCD (1024x768), EVF Large/Full (2048x1536),
     * or EVF Small (1600x1200) — all exact even 4:3 dimensions. */
    if (disp_w > 0U && disp_h > 0U && disp_w <= 4096U && disp_h <= 4096U &&
        ((disp_w | disp_h) & 1U) == 0U && disp_w * 3U == disp_h * 4U) {
        struct rf_window full_act;
        if (rf_crop_preview(RF_OFF, aspect, disp_w, disp_h, &full_act) == RF_PASS &&
            rf_abs_diff_u32(act_w, (uint32_t)full_act.width) <= 8U &&
            rf_abs_diff_u32(act_h, (uint32_t)full_act.height) <= 8U) {
            if (rf_crop_preview(mode, aspect, disp_w, disp_h, &crop_win) == RF_APPLIED)
                have_crop = 1U;
        }
    }

    /* Sub-window fallback: reconstruct nearest even 4:3 (8k x 6k) sensor canvas
     * directly from the current aspect's unclipped axis so zero double-crop occurs. */
    if (!have_crop) {
        uint32_t k;
        if (aspect == RF_4_3 || aspect == RF_3_2 || aspect == RF_16_9 || aspect == RF_65_24)
            k = (act_w + 4U) / 8U;
        else
            k = (act_h + 3U) / 6U;
        if (k == 0U || k > 512U)
            return;
        if (rf_crop_preview(mode, aspect, k * 8U, k * 6U, &crop_win) != RF_APPLIED)
            return;
    }

    uint32_t cw = (uint32_t)crop_win.width;
    uint32_t ch = (uint32_t)crop_win.height;
    if (cw == 0U || ch == 0U)
        return;
    if (cw > act_w)
        cw = act_w;
    if (ch > act_h)
        ch = act_h;

    out_rect4[0] = act_x + ((act_w - cw) >> 1);
    out_rect4[1] = act_y + ((act_h - ch) >> 1);
    out_rect4[2] = cw;
    out_rect4[3] = ch;
}

/* Trampoline entry matching stock 0x06012E08 ABI:
 *   calc_crop_rect(out_x, out_y, out_w, out_h, act_w, act_h, act_x, act_y)
 * Returns 1 when RF crop handled and populated *out_*, or 0 to fall back to stock. */
uint32_t rf_lv_calc_crop_entry_c(uint32_t *out_x, uint32_t *out_y,
                                 uint32_t *out_w, uint32_t *out_h,
                                 uint32_t act_w, uint32_t act_h,
                                 uint32_t act_x, uint32_t act_y)
{
    if (!rf_lv_is_active_c(0U))
        return 0U;

    uint32_t rect[4];
    rf_lv_calc_rect_c(act_x, act_y, act_w, act_h, rect);
    if (out_x)
        *out_x = rect[0];
    if (out_y)
        *out_y = rect[1];
    if (out_w)
        *out_w = rect[2];
    if (out_h)
        *out_h = rect[3];
    return 1U;
}

/* ---------------------------------------------------------------------------
 * LV3 / LV4 (`0x063C0348` EVF & `0x063C08E0` LCD) outside-frame darkening mask
 * --------------------------------------------------------------------------- */
void rf_lv_draw_mask_c(uintptr_t container_base, int32_t dx, int32_t dy)
{
    if (container_base == 0UL || !rf_lv_is_active_c(0U))
        return;

    uint32_t aspect = *(volatile uint32_t *)(uintptr_t)RF_FW_STILL_ASPECT_VA;
    if (aspect > RF_7_6)
        return;

    int32_t sx = (int32_t)(int16_t)fw_lv_get_act_x(aspect);
    int32_t sy = (int32_t)(int16_t)fw_lv_get_act_y(aspect);
    int32_t sw = (int32_t)(int16_t)fw_lv_get_act_w(aspect);
    int32_t sh = (int32_t)(int16_t)fw_lv_get_act_h(aspect);
    if (sx < 0)
        sx = 0;
    if (sy < 0)
        sy = 0;
    if (sw <= 0 || sh <= 0)
        return;

    uint32_t ax = (uint32_t)sx;
    uint32_t ay = (uint32_t)sy;
    uint32_t aw = (uint32_t)sw;
    uint32_t ah = (uint32_t)sh;
    fw_lv_evf_adjust(&aw, &ah, &ax, &ay);
    if (aw == 0U || ah == 0U || aw > 4096U || ah > 4096U)
        return;

    uint32_t crop[4];
    rf_lv_calc_rect_c(ax, ay, aw, ah, crop);
    if (crop[2] >= aw && crop[3] >= ah)
        return;

    /* Map active rect and crop rect into OSD virtual canvas coordinates */
    uint32_t oax0 = fw_lv_scale_x(ax) & 0xFFFFU;
    uint32_t oay0 = fw_lv_scale_y(ay) & 0xFFFFU;
    uint32_t oax1 = fw_lv_scale_x(ax + aw) & 0xFFFFU;
    uint32_t oay1 = fw_lv_scale_y(ay + ah) & 0xFFFFU;

    uint32_t ocx0 = fw_lv_scale_x(crop[0]) & 0xFFFFU;
    uint32_t ocy0 = fw_lv_scale_y(crop[1]) & 0xFFFFU;
    uint32_t ocw  = fw_lv_scale_x(crop[2]) & 0xFFFFU;
    uint32_t och  = fw_lv_scale_y(crop[3]) & 0xFFFFU;
    uint32_t ocx1 = ocx0 + ocw;
    uint32_t ocy1 = ocy0 + och;

    if (oax1 <= oax0 || oay1 <= oay0)
        return;
    if (ocx0 < oax0)
        ocx0 = oax0;
    if (ocx0 > oax1)
        ocx0 = oax1;
    if (ocx1 < ocx0)
        ocx1 = ocx0;
    if (ocx1 > oax1)
        ocx1 = oax1;
    if (ocy0 < oay0)
        ocy0 = oay0;
    if (ocy0 > oay1)
        ocy0 = oay1;
    if (ocy1 < ocy0)
        ocy1 = ocy0;
    if (ocy1 > oay1)
        ocy1 = oay1;

    /* Copy stock 104 B RGBA rect template onto stack (volatile avoids libc memcpy) */
    uint32_t widget_words[RF_WIDGET_SIZE_BYTES / 4U];
    const volatile uint32_t *tmpl =
        (const volatile uint32_t *)(uintptr_t)(container_base + RF_WIDGET_TMPL_OFF);
    for (uint32_t i = 0U; i < (RF_WIDGET_SIZE_BYTES / 4U); ++i)
        widget_words[i] = tmpl[i];

    uint8_t *widget = (uint8_t *)widget_words;
    rf_write_i16_le(widget, 0x20U, (int16_t)dx);
    rf_write_i16_le(widget, 0x22U, (int16_t)dy);
    widget[0x48U] = 0U;                    /* direct RGBA path at 0x05FBA618 */
    widget[0x4CU] = RF_LV_MASK_ALPHA_PCT;  /* 58% dark outside-frame veil */
    widget[0x4DU] = 0U;                    /* pure black */
    widget[0x4EU] = 0U;
    widget[0x4FU] = 0U;

    /* Emit 4 disjoint strips covering active_rect \ crop_rect (zero corner overlap) */
    rf_emit_mask_strip(widget, oax0, oay0, oax1 - oax0, ocy0 - oay0); /* Top */
    rf_emit_mask_strip(widget, oax0, ocy1, oax1 - oax0, oay1 - ocy1); /* Bottom */
    rf_emit_mask_strip(widget, oax0, ocy0, ocx0 - oax0, ocy1 - ocy0); /* Left */
    rf_emit_mask_strip(widget, ocx1, ocy0, oax1 - ocx1, ocy1 - ocy0); /* Right */
}
