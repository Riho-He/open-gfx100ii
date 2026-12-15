"""Section 4 code locations shared by Open Gate, 8K oversampling and their bundles.

Only these code paths move. Do not shift the cave, data tables or overlay addresses.
"""

from dataclasses import dataclass
from typing import Dict

from .firmware_dat import FirmwareImage, SUPPORTED_FIRMWARES


@dataclass(frozen=True)
class VersionLayout:
    version: str
    tag: str
    sec5_hook_addr: int
    sec5_loader_target: int
    sec6_hook_addr: int
    sec6_loader_target: int
    og_asp_hook: int
    asp_4_3_target: int
    asp_hook_addr: int
    asp_16_9_target: int
    af_box_sec4_hook: int


LAYOUTS: Dict[str, VersionLayout] = {
    "2.50": VersionLayout(
        version="2.50",
        tag="v250",
        sec5_hook_addr=0x015D71FC,
        sec5_loader_target=0x0158F288,
        sec6_hook_addr=0x015D73AC,
        sec6_loader_target=0x0158F478,
        og_asp_hook=0x015EA0C8,
        asp_4_3_target=0x015EA100,
        asp_hook_addr=0x015EA0EC,
        asp_16_9_target=0x015EA114,
        af_box_sec4_hook=0x015E8164,
    ),
    "2.51": VersionLayout(
        version="2.51",
        tag="v251",
        sec5_hook_addr=0x015D7204,
        sec5_loader_target=0x0158F290,
        sec6_hook_addr=0x015D73B4,
        sec6_loader_target=0x0158F480,
        og_asp_hook=0x015EA0D0,
        asp_4_3_target=0x015EA108,
        asp_hook_addr=0x015EA0F4,
        asp_16_9_target=0x015EA11C,
        af_box_sec4_hook=0x015E816C,
    ),
}


def video_layout(gfx: FirmwareImage, version: str) -> VersionLayout:
    if version not in LAYOUTS or gfx.spec != SUPPORTED_FIRMWARES[f"gfx100ii-{version}"]:
        raise ValueError(f"Unsupported or mismatched GFX100 II firmware for v{version}")
    return LAYOUTS[version]
