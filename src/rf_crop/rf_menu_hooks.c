/* GFX100 II v2.50 & v2.51 RF Digital Crop native menu & bilingual message hooks.
 *
 * Strictly freestanding pure-integer AArch64 (`-mgeneral-regs-only`, zero FP/NEON,
 * zero libc calls, zero writable static storage, ZERO NVRAM/NOR writes).
 */

#include "rf_crop_shared.h"

/* Stock 16-byte message entry returned by VA_MSG_GET_ENTRY (0x063F4DB4):
 *   meta = ((nlines & 0xFF) << 16) | (maxw & 0xFFFF)
 *   line_desc_va -> NULL-terminated array of { u64 str_va, u16 100, u16 100, u32 0 }
 */
struct rf_msg_entry {
    uint32_t meta;
    uint32_t pad;
    uint64_t line_desc_va;
};

/* Binary layout generated in SHADOW_TBL (< 0x00F00000) by `menu_strings.py`. */
struct rf_msg_table {
    struct rf_msg_entry opt_rf45;       /* +0x000 */
    struct rf_msg_entry opt_rf63;       /* +0x010 */
    struct rf_msg_entry opt_rf80;       /* +0x020 */
    struct rf_msg_entry title[3];       /* +0x030: [0]=EN, [1]=ZH-Hans, [2]=ZH-Hant */
    struct rf_msg_entry help[3][4][7];  /* +0x060: [lang][mode_idx 0..3][aspect 0..6] */
    struct rf_msg_entry disable[3][7];  /* +0x5A0: [lang][reason 0..6] */
};

_Static_assert(sizeof(struct rf_msg_entry) == 16, "rf_msg_entry must be 16 B");
_Static_assert(offsetof(struct rf_msg_table, title) == 0x030, "title offset");
_Static_assert(offsetof(struct rf_msg_table, help) == 0x060, "help offset");
_Static_assert(offsetof(struct rf_msg_table, disable) == 0x5A0, "disable offset");
_Static_assert(sizeof(struct rf_msg_table) == 0x6F0, "rf_msg_table header size");

/* Link-time symbol placed in SHADOW_TBL by `src/rf_crop/builder.py`. */
extern const struct rf_msg_table rf_msg_table_sym;

static inline uint32_t rf_rd32(uintptr_t va)
{
    __asm__("" : "+r"(va));
    return *(const volatile uint32_t *)va;
}

static inline uint32_t rf_all_installed(void)
{
    uint32_t mask = __atomic_load_n(&RF_STATE->installed_mask, __ATOMIC_ACQUIRE);
    return ((mask & RF_INSTALLED_ALL_REQ) == RF_INSTALLED_ALL_REQ) ? 1U : 0U;
}

int32_t rf_menu_gate_c(uint32_t setp, uint32_t val)
{
    if (!rf_all_installed()) {
        return 3; /* Hidden until Sec5 menu + Sec6 msg + stills + LV all install */
    }

    if (setp == 0x0AU && val == RF_CUSTOM_ITEM_ID) {
        /* 0 = normal white & openable; 1 = greyed out, highlightable for footer reason,
         * and drawer open blocked by stock 0x02D68ABC -> 0x02D61864 (gate == 0 check). */
        return (rf_crop_disable_reason() == RF_DIS_NONE) ? 0 : 1;
    }

    if (setp == RF_CUSTOM_SETP_ID) {
        if (val == 0U) {
            return 0; /* OFF always selectable */
        }
        if (val <= 3U) {
            /* 2 = greyed out & skipped inside drawer if camera entered unsupported mode */
            return (rf_crop_disable_reason() == RF_DIS_NONE) ? 0 : 2;
        }
        return 3;
    }

    return 3;
}

int32_t rf_menu_get_c(uint32_t setp)
{
    if (setp != RF_CUSTOM_SETP_ID) {
        return 0;
    }
    return (int32_t)rf_crop_effective_idx();
}

int32_t rf_menu_commit_c(uint32_t setp, uint32_t val)
{
    if (setp != RF_CUSTOM_SETP_ID) {
        return -1;
    }
    if (!rf_all_installed()) {
        return -1;
    }
    if (val > 3U) {
        return -1;
    }
    if (val != 0U && rf_crop_disable_reason() != RF_DIS_NONE) {
        return -1; /* Reject arming in unsupported mode; never mutate state or NVRAM */
    }

    /* Pure volatile RAM commit (cold boot = 0 / OFF, ZERO NVRAM/stock setter calls). */
    __atomic_store_n(&RF_STATE->selected_idx, val, __ATOMIC_RELEASE);
    RF_STATE->commit_seq = RF_STATE->commit_seq + 1U;
    return -1;
}

uintptr_t rf_menu_msg_lookup_c(uint32_t msg_id)
{
    /* Dynamic language selection from live UI language ID (0x029701B8):
     *   5 = ZH-Hans (FONT_GB.FDL), 6 = ZH-Hant (FONT_BIG5.FDL),
     *   all other 33 languages = pure printable ASCII EN (safe in FONT_LATIN/JIS/KSC/etc). */
    uint32_t lang = rf_rd32(RF_FW_UI_LANG_VA);
    uint32_t lang_slot = 0U;
    if (lang == 5U) {
        lang_slot = 1U;
    } else if (lang == 6U) {
        lang_slot = 2U;
    }

    uint32_t asp = rf_rd32(RF_FW_STILL_ASPECT_VA);
    if (asp > 6U) {
        asp = 0U;
    }

    switch (msg_id) {
    case RF_MSG_TITLE:
        return (uintptr_t)&rf_msg_table_sym.title[lang_slot];
    case RF_MSG_RF45:
        return (uintptr_t)&rf_msg_table_sym.opt_rf45;
    case RF_MSG_RF63:
        return (uintptr_t)&rf_msg_table_sym.opt_rf63;
    case RF_MSG_RF80:
        return (uintptr_t)&rf_msg_table_sym.opt_rf80;
    case RF_MSG_HELP_OFF:
        return (uintptr_t)&rf_msg_table_sym.help[lang_slot][0][asp];
    case RF_MSG_HELP_45:
        return (uintptr_t)&rf_msg_table_sym.help[lang_slot][1][asp];
    case RF_MSG_HELP_63:
        return (uintptr_t)&rf_msg_table_sym.help[lang_slot][2][asp];
    case RF_MSG_HELP_80:
        return (uintptr_t)&rf_msg_table_sym.help[lang_slot][3][asp];
    case RF_MSG_DISABLE: {
        uint32_t reason = rf_crop_disable_reason();
        if (reason > 6U) {
            reason = 6U;
        }
        return (uintptr_t)&rf_msg_table_sym.disable[lang_slot][reason];
    }
    default:
        return 0U;
    }
}
