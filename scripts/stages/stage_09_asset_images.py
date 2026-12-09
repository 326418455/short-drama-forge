"""Stage 9: generate asset images through the configured image routes."""

from __future__ import annotations


def run(app, project):
    return app.stage_images(project)