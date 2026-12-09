"""Stage 5: build the story bible and episode outlines."""

from __future__ import annotations


def run(app, project):
    return app.stage_llm(project, 5)