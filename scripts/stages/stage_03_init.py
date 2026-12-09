"""Stage 3: freeze project.json, pipeline state and the source index."""

from __future__ import annotations

from stage_layout import artifact_rel


def run(app, project):
    # init_project already wrote these files; the stage only confirms them.
    return ["project.json", "pipeline_state.json", artifact_rel(project, "source_index")]