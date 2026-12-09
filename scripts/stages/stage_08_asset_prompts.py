"""Stage 8: write per-asset image prompts."""

from __future__ import annotations


def run(app, project):
    return app.stage_llm(project, 8)