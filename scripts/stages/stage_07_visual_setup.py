"""Stage 7: freeze the visual canon and asset catalog."""

from __future__ import annotations


def run(app, project):
    return app.stage_llm(project, 7)