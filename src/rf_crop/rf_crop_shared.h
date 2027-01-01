#ifndef GFX_RF_CROP_SHARED_H
#define GFX_RF_CROP_SHARED_H

#include <stddef.h>
#include <stdint.h>
#include "rf_crop.h"

/* ---------------------------------------------------------------------------
 * Frozen Shared Volatile RAM State (0x00DB1060, 32 B zero-init = cold OFF)
 * Identical across GFX100 II v2.50 & v2.51 (POST_SEC1_RWX_CAVITY STATE_VA).
 * --------------------------------------------------------------------------- */
#define RF_STATE_VA             0x00DB1060UL
#define RF_SHOT_SLOT_COUNT      512U
#define RF_FRAME_ID_MAX         511U  /* valid FrameId range: 0..0x1FE */

/* installed_mask bit definitions */
#define RF_INSTALLED_MENU_SEC5  (1U << 0)  /* 0x01: base Sec5 menu hooks */
#define RF_INSTALLED_SEC6_MSG   (1U << 1)  /* 0x02: base Sec6 msg hooks */
#define RF_INSTALLED_STILLS     (1U << 2)  /* 0x04: stills Sec5 H1a..H4 */
#define RF_INSTALLED_LIVEVIEW   (1U << 3)  /* 0x08: liveview Sec6 LV1..LV4 */
#define RF_INSTALLED_ALL_REQ    0x0FU
#define RF_INSTALLED_PUBLISHED  (1U << 4)  /* 0x10: SHOOTING row 17 published */

/* Canonical native menu & message IDs (identical in v2.50 & v2.51) */
#define RF_CUSTOM_ITEM_ID       0x0271U
#define RF_CUSTOM_SETP_ID       0x0DE4U
#define RF_CUSTOM_NODE_ID       0x068AU
#define RF_STOCK_SENTINEL_ITEM  0x7FFFFFFEU

#define RF_MSG_HELP_80          0x0CB1U
#define RF_MSG_DISABLE          0x0CE1U
#define RF_MSG_HELP_OFF         0x0D07U
#define RF_MSG_TITLE            0x0D2CU
#define RF_MSG_RF45             0x0D36U
#define RF_MSG_RF63             0x0D38U
#define RF_MSG_RF80             0x0D39U
#define RF_MSG_HELP_45          0x0D3CU
#define RF_MSG_HELP_63          0x0D3EU
#define RF_MSG_STOCK_OFF        0x0DF5U

/* Verified live camera RAM addresses (100% identical in v2.50 & v2.51) */
#define RF_FW_DISP_DEV_VA       0x0297019CUL  /* u32 display device */
#define RF_FW_UI_LANG_VA        0x029701B8UL  /* u32 UI language (5=ZH-S, 6=ZH-T) */
#define RF_FW_REC_MODE_VA       0x0297C028UL  /* u32 0x21..0x24 = Still P/S/A/M */
#define RF_FW_DRIVE_MODE_VA     0x0297C038UL  /* u32 0=Single, 1=CL/CH, >=2 blocked */
#define RF_FW_STILL_SIZE_VA     0x0297C138UL  /* u32 0=L, 1=M, 2=S, 4=35mm */
#define RF_FW_JPEG_QUAL_VA      0x0297C140UL  /* u32 0=N, 1=F, 2=SF, 4=RAW, 5..7=TIFF */
#define RF_FW_STILL_ASPECT_VA   0x0297C144UL  /* u32 0..6 = 4:3..7:6 */
#define RF_FW_RAW_MODE_VA       0x0297C148UL  /* u32 0=JPEG/HEIF, 1=RAW-only, 2=RAW+J/H */
#define RF_FW_HEIF_MODE_VA      0x0297C150UL  /* u32 0=JPEG, 1=HEIF */
#define RF_FW_MULTI_EXP_VA      0x0297C184UL  /* u32 eMultiExposureMode: 0=OFF, 1=ON */
#define RF_FW_35MM_ACTIVE_VA    0x0297C618UL  /* u32 0=off, 1=active (ON or AUTO+FF) */

/* Capture-snapshot global block (0x0260BAD0, copied to ctx+0x3F48 at S2) */
#define RF_FW_SNAP_BASE_VA      0x0260BAD0UL
#define RF_FW_SNAP_DRIVE_VA     0x0260BAD4UL  /* +0x004 -> ctx+0x3F4C */
#define RF_FW_SNAP_ALT_YC_VA    0x0260BAD8UL  /* +0x008 -> ctx+0x3F50 (0=normal) */
#define RF_FW_SNAP_REC_MODE_VA  0x0260BAE0UL  /* +0x010 -> ctx+0x3F58 */
#define RF_FW_SNAP_LIVE_QUAL_VA 0x0260BB24UL  /* +0x054 -> ctx+0x3F9C (eQuality) */
#define RF_FW_SNAP_QUAL_VA      0x0260C08CUL  /* +0x5BC -> ctx+0x4504 (5/6/7=TIFF) */

/* Per-shot stills ctx pool & live-view globals (identical in v2.50 & v2.51) */
#define RF_FW_CTX_POOL_PTR_VA   0x051BAD70UL  /* *(uint64_t *) = ctx pool base */
#define RF_FW_CTX_STRIDE        0x81B8UL
#define RF_FW_EVF_SMALL_VA      0x05E41548UL  /* u32 EVF Small flag */
#define RF_FW_DISP_ID_VA        0x05ED7798UL  /* u16 current screen dispId */

/* Per-shot ctx offsets (verified identical in v2.50 & v2.51) */
#define RF_CTX_OFF_DRIVE_MODE   0x3F4CUL  /* 0=Single, 1=CL/CH */
#define RF_CTX_OFF_ALT_YC       0x3F50UL  /* 0=normal main YC (+0x3450) */
#define RF_CTX_OFF_REC_MODE     0x3F58UL  /* 0x21..0x24 = Still P/S/A/M */
#define RF_CTX_OFF_SIZE_RAW     0x3F78UL  /* 0=L, 4=35mm */
#define RF_CTX_OFF_ASPECT       0x3F80UL  /* 0..6 */
#define RF_CTX_OFF_LIVE_QUAL    0x3F9CUL  /* 0=N, 1=F, 2=SF, 3=Basic, 4=RAW, 5..7=TIFF */
#define RF_CTX_OFF_REC_KIND     0x4010UL  /* 0=JPEG/HEIF, 1=RAW-only, 2=RAW+J/H */
#define RF_CTX_OFF_IMG_QUAL     0x4504UL  /* <5 JPEG, 5/6/7 TIFF */
#define RF_CTX_OFF_HEIF         0x4530UL  /* 0=JPEG, 1=HEIF */
#define RF_CTX_OFF_REC_SIZE     0x4714UL  /* 0=L (resolved by 0x031D47A4) */

enum rf_disable_reason {
    RF_DIS_NONE          = 0,
    RF_DIS_NOT_STILL     = 1,
    RF_DIS_35MM_ACTIVE   = 2,
    RF_DIS_SIZE_OR_ASP   = 3,
    RF_DIS_RAW_ONLY      = 4,
    RF_DIS_HEIF_OR_QUAL  = 5,
    RF_DIS_DRIVE_OR_MODE = 6
};

enum rf_shot_slot_state {
    RF_SLOT_EMPTY   = 0,
    RF_SLOT_LOCKED  = 1,
    RF_SLOT_APPLIED = 2
};

struct rf_crop_state {
    uint32_t selected_idx;     /* +0x00: 0=OFF, 1=RF45, 2=RF63, 3=RF80 (commit-only) */
    uint32_t commit_seq;       /* +0x04: bumped on every valid OK commit */
    uint32_t installed_mask;   /* +0x08: RF_INSTALLED_* bitmask */
    uint32_t applied_count;    /* +0x0C: telemetry counter for RF_APPLIED shots */
    uint64_t shot_slots_va;    /* +0x10: 4 KiB-aligned struct rf_shot_slot[512] */
    uint64_t publish_row17_va; /* +0x18: &shooting_children[17] for atomic publish */
};

struct rf_shot_slot {
    uint16_t out_w;    /* committed dims_copy.width from rf_crop_xp5 */
    uint16_t out_h;    /* committed dims_copy.height from rf_crop_xp5 */
    uint8_t  mode_idx; /* 0..3 snapshotted at capture start */
    uint8_t  aspect;   /* 0..6 snapshotted at capture start */
    uint8_t  size_l;   /* 1 iff [ctx+0x3f78]==0 at capture start */
    uint8_t  state;    /* enum rf_shot_slot_state (stlr/ldar atomic byte) */
};

_Static_assert(sizeof(struct rf_crop_state) == 32, "rf_crop_state must be 32 B");
_Static_assert(offsetof(struct rf_crop_state, selected_idx) == 0x00, "selected_idx off");
_Static_assert(offsetof(struct rf_crop_state, commit_seq) == 0x04, "commit_seq off");
_Static_assert(offsetof(struct rf_crop_state, installed_mask) == 0x08, "installed_mask off");
_Static_assert(offsetof(struct rf_crop_state, applied_count) == 0x0C, "applied_count off");
_Static_assert(offsetof(struct rf_crop_state, shot_slots_va) == 0x10, "shot_slots_va off");
_Static_assert(offsetof(struct rf_crop_state, publish_row17_va) == 0x18, "publish_row17_va off");
_Static_assert(sizeof(struct rf_shot_slot) == 8, "rf_shot_slot must be 8 B");

#define RF_STATE ((volatile struct rf_crop_state *)(uintptr_t)RF_STATE_VA)

/* Link-time symbol provided by src/rf_crop/builder.py (--defsym rf_crop_node_sym=<node_va>) */
extern const uint8_t rf_crop_node_sym[];

/* ---------------------------------------------------------------------------
 * Shared Eligibility, State & Stills Processing Hooks (rf_stills_hooks.c)
 * --------------------------------------------------------------------------- */
uint32_t rf_crop_disable_reason(void);
uint32_t rf_crop_effective_idx(void);
unsigned rf_crop_idx_to_mode(uint32_t idx);
void     rf_try_publish_row17(uint32_t set_bit);
void     rf_try_publish_row17_with_node(uint32_t set_bit, uint64_t node_va);

void     rf_clear_shot_slot(uint32_t fid);
void     rf_lock_shot(uintptr_t ctx);
uint32_t rf_center_hook(uint32_t size, uint32_t aspect,
                        struct rf_xp5_buffer *buf, uintptr_t ctx);
uint64_t rf_rec_size_check(uintptr_t ctx);

/* ---------------------------------------------------------------------------
 * Live-View Framing Hooks (rf_liveview_hooks.c)
 * --------------------------------------------------------------------------- */
uint32_t rf_lv_is_active_c(uintptr_t caller_lr);
void     rf_lv_calc_rect_c(uint32_t act_x, uint32_t act_y,
                           uint32_t act_w, uint32_t act_h,
                           uint32_t *out_rect4);
void     rf_lv_draw_mask_c(uintptr_t container_base, int32_t dx, int32_t dy);

/* ---------------------------------------------------------------------------
 * Native Menu & Bilingual Message Hooks (rf_menu_hooks.c)
 * --------------------------------------------------------------------------- */
int32_t   rf_menu_gate_c(uint32_t setp, uint32_t val);
int32_t   rf_menu_get_c(uint32_t setp);
int32_t   rf_menu_commit_c(uint32_t setp, uint32_t val);
uintptr_t rf_menu_msg_lookup_c(uint32_t msg_id);

#endif /* GFX_RF_CROP_SHARED_H */
