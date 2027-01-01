"""Clean-room GFX100 II v2.50/v2.51 Global UI Responsiveness Boost (`ui-turbo`).

Pure RAM-only Slot 2 payload residing in `[0x00EF8000, 0x00F00000)` (~21 KiB),
strictly disjoint from the Plan B Native Menu & RF Crop cavity `[0x00DB1000, 0x00E00000)`.
Zero NOR/NVRAM writes, zero EEPROM mirror mutation, zero FP/SIMD instructions.
"""

from .builder import (
    INSTALL as UI_TURBO_INSTALL,
    LOAD as UI_TURBO_LOAD,
    SUPPORTED_UI_TURBO_MODES,
    build_ui_turbo,
    loaders as ui_turbo_loaders,
)
from .core import BASE as UI_TURBO_BASE, LIMIT as UI_TURBO_LIMIT, PatchSet as UiTurboPatchSet

__all__ = (
    "SUPPORTED_UI_TURBO_MODES",
    "UI_TURBO_BASE",
    "UI_TURBO_INSTALL",
    "UI_TURBO_LIMIT",
    "UI_TURBO_LOAD",
    "UiTurboPatchSet",
    "build_ui_turbo",
    "ui_turbo_loaders",
)
