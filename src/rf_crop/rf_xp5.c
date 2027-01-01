#include "rf_crop.h"
#include <stddef.h>

_Static_assert(sizeof(struct rf_xp5_buffer) == 0x30, "XP5 YC layout");
_Static_assert(offsetof(struct rf_xp5_buffer, width_x2) == 0x24, "XP5 width");
_Static_assert(offsetof(struct rf_xp5_dims, width) == 4, "XP5 output size");
_Static_assert(sizeof(struct rf_xp5_dims) == 16, "XP5 dimension prefix");

int rf_crop_still(unsigned mode, unsigned aspect, const struct rf_frame *src,
                  struct rf_frame *out)
{
    struct rf_window r, base;
    int status = rf_crop_plan(mode, aspect, &r);
    if (status != RF_APPLIED)
        return status;
    if (!src || !out)
        return RF_INVALID;
    if (src->width != 11648 || src->height != 8736) {
        rf_crop_plan(RF_OFF, aspect, &base);
        if (src->width != base.width || src->height != base.height)
            return RF_INVALID;
        r.x -= base.x;
        r.y -= base.y;
    }
    return rf_crop_view(src, &r, out);
}

/* Match the 0x100402 and 0x100802 branches of 0x0317a77c. Unlike the
   bounded rf_crop_view, firmware stores a nominal input chroma span.
   This field is NOT a readable length from the advanced C pointer. */
int rf_crop_xp5(unsigned mode, unsigned size, unsigned aspect,
                struct rf_xp5_buffer *buf, struct rf_xp5_dims *dims)
{
    if (mode == RF_OFF || size != 0 || aspect > RF_7_6)
        return RF_PASS;
    struct rf_window r, base;
    if (rf_crop_plan(mode, aspect, &r) != RF_APPLIED || !buf || !dims)
        return RF_INVALID;
    rf_crop_plan(RF_OFF, aspect, &base);
    if (dims->kind > 1 || dims->width != base.width || dims->height != base.height ||
        dims->raw_width != 11808 || dims->raw_height != 8754 ||
        dims->active_width != 11648 || dims->active_height != 8736 || !buf->y)
        return RF_INVALID;

    /* Only after 0x317a88c normalizes the initial bordered allocation.
       Never infer the visible area from the row pitch. */
    if (buf->width_x2 != 2 * 11648 || buf->height != 8736)
        return RF_INVALID;

    /* The successful resize path sets bits 24 and 25 together at 0x3182ce0.
       Preserve this pair, reject partial/unknown tags and packed 0x80402. */
    uint32_t format = buf->flags & ~0x1000u;
    if ((format & 0x03000000u) == 0x03000000u)
        format &= ~0x03000000u;
    if (format != 0x100402 && format != 0x100802)
        return RF_INVALID;
    unsigned planar = format == 0x100802;
    unsigned step = planar ? 1 : 2;
    uint64_t span = (uint64_t)buf->stride * buf->height;
    if (buf->stride < (buf->width_x2 / 2) * step || buf->stride % step ||
        span > buf->y_span || buf->y > UINT64_MAX - span)
        return RF_INVALID;
    if (planar && (!buf->c || span / 2 > buf->c_span ||
                   buf->c > UINT64_MAX - span / 2))
        return RF_INVALID;

    uint32_t row_offset = r.y * buf->stride;
    buf->y += row_offset + r.x * step;
    buf->c = planar ? buf->c + row_offset / 2 + r.x : 0;
    buf->y_span = buf->stride * r.height;
    buf->c_span = planar ? (uint32_t)(span / 2) : 0;
    buf->width_x2 = 2 * r.width;
    buf->height = r.height;
    buf->flags &= ~0x1000u;
    dims->width = r.width;
    dims->height = r.height;
    return RF_APPLIED;
}
