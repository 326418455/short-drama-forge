"""Stage 4: analyze the source novel and select chapters."""

from __future__ import annotations


def run(app, project):
    return app.stage_llm(project, 4)