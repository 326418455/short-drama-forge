"""Stage 1: detect the runtime and write environment.json into stage 01 folder."""

from __future__ import annotations

from stage_layout import artifact_rel


def run(app, project):
    report = app.discover_runtime(project)
    target_rel = artifact_rel(project, "environment")
    app.write_json(project / target_rel, report)
    return [target_rel]