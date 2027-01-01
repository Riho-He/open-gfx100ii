#ifndef GFX_RF_CROP_H
#define GFX_RF_CROP_H

#include <stdint.h>

/* RF selector labels. These do not replace the mounted lens focal length. */
enum rf_mode { RF_OFF = 0, RF_45 = 45, RF_63 = 63, RF_80 = 80 };
enum rf_aspect {
    RF_4_3 = 0, RF_3_2, RF_16_9, RF_1_1, RF_65_24, RF_5_4, RF_7_6,
    RF_3_4 = 12, RF_17_6 = 13
};
enum rf_result { RF_INVALID = -1, RF_PASS = 0, RF_APPLIED = 1 };

struct rf_window { uint16_t x, y, width, height; };

/* Linear, already developed pixels only. No tiled, RAW or bitstream data. */
enum rf_format {
    RF_GRAY8 = 1, RF_RGB24, RF_YUV422, RF_NV12, RF_NV16, RF_P010
};
struct rf_plane {
    const uint8_t *data;
    uint32_t bytes;  /* accessible span starting at data */
    uint32_t stride; /* bytes between starts of successive rows */
};
struct rf_frame {
    uint32_t width, height, format;
    /* RF_YUV422 is packed, NV12/NV16/P010 have interleaved UV in plane 1.
       Unused plane is zero. P010 stores each component in 16 bits. */
    struct rf_plane plane[2];
};

/* Optical center in the full 11648 x 8736 active area, before orientation. */
int rf_crop_plan(unsigned mode, unsigned aspect, struct rf_window *out);

/* A borrowed view. No writes to pixels. Reject truncated rows and chroma shifts. */
int rf_crop_view(const struct rf_frame *src, const struct rf_window *roi,
                 struct rf_frame *out);

/* Full uncropped active frame or L frame already at the requested aspect.
   On PASS or INVALID the caller must use its original path. out is unchanged. */
int rf_crop_still(unsigned mode, unsigned aspect, const struct rf_frame *src,
                  struct rf_frame *out);

/* Project the shot window into the active area of a full 4:3 preview. */
int rf_crop_preview(unsigned mode, unsigned aspect, unsigned width, unsigned height,
                    struct rf_window *out);

/* GFX100 II v2.50/v2.51. Only the first 16 bytes of the dimensions record.
   Keep both records private to the same shot until the call returns. */
struct rf_xp5_dims {
    uint32_t kind;
    uint16_t width, height, raw_width, raw_height, active_width, active_height;
};
struct rf_xp5_buffer {
    uint64_t opaque, y, c;
    uint32_t y_span, c_span, stride, width_x2, height, flags;
};

/* Still recording path only, before stock centering. Success replaces that
   step. Never run stock centering a second time on a cropped descriptor. */
int rf_crop_xp5(unsigned mode, unsigned size, unsigned aspect,
                struct rf_xp5_buffer *buf, struct rf_xp5_dims *dims);

#endif
