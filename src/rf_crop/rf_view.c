#include "rf_crop.h"

int rf_crop_view(const struct rf_frame *src, const struct rf_window *roi,
                 struct rf_frame *out)
{
    if (!src || !roi || !out)
        return RF_INVALID;

    const uint32_t x = roi->x, y = roi->y, w = roi->width, h = roi->height;
    const uint32_t fmt = src->format;
    if (fmt < RF_GRAY8 || fmt > RF_P010 || !w || !h ||
        x + w > src->width || y + h > src->height)
        return RF_INVALID;

    const unsigned half_height = fmt == RF_NV12 || fmt == RF_P010;
    if ((fmt >= RF_YUV422 && ((src->width | x | w) & 1)) ||
        (half_height && ((src->height | y | h) & 1)))
        return RF_INVALID;

    const unsigned planes = fmt >= RF_NV12 ? 2 : 1;
    if (planes == 1 && (src->plane[1].data || src->plane[1].bytes || src->plane[1].stride))
        return RF_INVALID;

    /* UV has half as many pairs as Y has samples, with the same row byte count. */
    const unsigned bpp = fmt == RF_RGB24 ? 3 : (fmt == RF_YUV422 || fmt == RF_P010 ? 2 : 1);
    struct rf_plane view[2];
    for (unsigned i = 0; i < planes; ++i) {
        const struct rf_plane *p = &src->plane[i];
        const unsigned shift = i && half_height;
        const uint64_t row = (uint64_t)src->width * bpp;
        if (!p->data || row > p->stride ||
            (uintptr_t)p->data > UINTPTR_MAX - p->bytes ||
            (fmt == RF_P010 && (((uintptr_t)p->data | p->stride) & 1)))
            return RF_INVALID;

        /* A final scanline need not include padding. Once this fits in bytes,
           every subwindow offset and span also fits in uint32_t. */
        const uint64_t last = (uint64_t)((src->height >> shift) - 1) * p->stride;
        if (last + row > p->bytes)
            return RF_INVALID;
        view[i].data = p->data + ((y >> shift) * p->stride + x * bpp);
        view[i].stride = p->stride;
        view[i].bytes = ((h >> shift) - 1) * p->stride + w * bpp;
    }

    /* Commit only after validating every plane, including in-place calls. */
    out->width = w;
    out->height = h;
    out->format = fmt;
    out->plane[0] = view[0];
    out->plane[1] = planes == 2 ? view[1] : (struct rf_plane){0};
    return RF_APPLIED;
}
