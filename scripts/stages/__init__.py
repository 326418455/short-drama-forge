"""Independent per-stage pipeline modules.

Every module exposes ``run(app, project)``.  ``app`` is the live
``novel_to_drama`` module, passed explicitly instead of imported, so helper
lookups and test monkeypatches stay on the same module object even when the
CLI runs as ``__main__``.
"""

from __future__ import annotations

import importlib
from types import ModuleType

STAGE_MODULES = {
    1: "stages.stage_01_environment",
    2: "stages.stage_02_toolchain",
    3: "stages.stage_03_init",
    4: "stages.stage_04_source_analysis",
    5: "stages.stage_05_episode_planning",
    6: "stages.stage_06_script",
    7: "stages.stage_07_visual_setup",
    8: "stages.stage_08_asset_prompts",
    9: "stages.stage_09_asset_images",
    10: "stages.stage_10_previs",
    11: "stages.stage_11_storyboard",
    12: "stages.stage_12_video_prompts",
    13: "stages.stage_13_preflight",
    14: "stages.stage_14_generation",
    15: "stages.stage_15_qa",
    16: "stages.stage_16_post",
    17: "stages.stage_17_review",
    18: "stages.stage_18_delivery",
}


def module_for(stage_id: int) -> ModuleType:
    """Import the module that owns ``stage_id``."""
    name = STAGE_MODULES.get(int(stage_id))
    if not name:
        raise RuntimeError("unknown stage %s" % stage_id)
    return importlib.import_module(name)