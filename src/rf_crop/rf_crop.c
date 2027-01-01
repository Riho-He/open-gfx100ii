#include "rf_crop.h"

/* Measured RF v1.20 L raster sizes in setting-ID order. The display labels
   are nominal focal lengths, not exact rational crop factors. */
struct raster { uint16_t width, height; };
static const struct raster sizes[9][4] = {
    /* OFF           45            63            80 */
    {{11648,8736}, {9056,6792}, {6448,4840}, {5120,3840}},
    {{11648,7768}, {9056,6040}, {6448,4304}, {5120,3416}},
    {{11648,6552}, {9056,5096}, {6448,3624}, {5120,2880}},
    {{ 8736,8736}, {6784,6784}, {4832,4832}, {3840,3840}},
    {{11648,4304}, {9056,3344}, {6448,2384}, {5120,1888}},
    {{10928,8736}, {8496,6792}, {6048,4840}, {4800,3840}},
    {{10192,8736}, {7920,6792}, {5648,4840}, {4480,3840}},
    {{ 6544,8736}, {5088,6792}, {3616,4840}, {2864,3840}},
    {{11648,4112}, {9056,3192}, {6448,2272}, {5120,1808}}
};

int rf_crop_plan(unsigned mode, unsigned aspect, struct rf_window *out)
{
    if (!out)
        return RF_INVALID;
    if (aspect == RF_3_4 || aspect == RF_17_6)
        aspect -= 5;
    else if (aspect > RF_7_6)
        return RF_INVALID;

    unsigned column;
    switch (mode) {
    case RF_OFF: column = 0; break;
    case RF_45:  column = 1; break;
    case RF_63:  column = 2; break;
    case RF_80:  column = 3; break;
    default: return RF_INVALID;
    }
    struct raster r = sizes[aspect][column];
    *out = (struct rf_window){
        (11648 - r.width) / 2, (8736 - r.height) / 2, r.width, r.height
    };
    return mode == RF_OFF ? RF_PASS : RF_APPLIED;
}

/* Choose the nearest centered, chroma-aligned edges. Input excludes bars. */
int rf_crop_preview(unsigned mode, unsigned aspect, unsigned width, unsigned height,
                    struct rf_window *out)
{
    struct rf_window r;
    int status = rf_crop_plan(mode, aspect, &r);
    if (status < 0 || !out || width > UINT16_MAX || height > UINT16_MAX ||
        ((width | height) & 1) || width * 3 != height * 4)
        return RF_INVALID;
    unsigned x = 2 * ((width * r.x + 11648) / (2 * 11648));
    unsigned y = 2 * ((height * r.y + 8736) / (2 * 8736));
    if (x * 2 >= width || y * 2 >= height)
        return RF_INVALID;
    *out = (struct rf_window){x, y, width - 2*x, height - 2*y};
    return status;
}
