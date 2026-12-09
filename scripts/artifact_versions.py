"""Publish current outputs atomically; previous files belong under backup/."""

from __future__ import annotations

import hashlib
import os
import shutil
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable, List, Tuple


def version_id() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ") + "-" + uuid.uuid4().hex[:8]


def contained_path(project: Path, path: Path) -> Path:
    root = project.resolve()
    resolved = path.resolve()
    if resolved == root or root not in resolved.parents:
        raise ValueError("output path must be inside the project: " + str(path))
    return resolved


def _digest(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def backup_existing(project: Path, path: Path, run_id: str = "") -> Path:
    path = contained_path(project, path)
    relative = path.relative_to(project.resolve())
    if relative.parts[0] == "backup":
        raise ValueError("cannot back up an existing backup")
    target = contained_path(project, project / "backup" / (run_id or version_id()) / relative)
    if path.exists():
        if target.exists():
            raise FileExistsError("backup destination already exists: " + str(target))
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(path), str(target))
    return target


def publish_file(project: Path, staged: Path, target: Path, run_id: str = "") -> Path:
    """An unsuccessful producer cannot destroy the last successful file."""
    staged = contained_path(project, staged)
    target = contained_path(project, target)
    if staged == target or staged in target.parents or target in staged.parents:
        raise ValueError("staged and current output paths must not overlap")
    if not staged.is_file() or staged.stat().st_size == 0:
        raise ValueError("producer did not create a nonempty file: " + str(staged))
    if target.is_file() and _digest(staged) == _digest(target):
        staged.unlink()
        return target
    prior = backup_existing(project, target, run_id) if target.exists() else None
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.replace(staged, target)
    except OSError:
        if prior is not None and prior.exists() and not target.exists():
            os.replace(prior, target)
        raise
    return target


def publish_directory(project: Path, staged: Path, target: Path, run_id: str = "") -> Path:
    staged = contained_path(project, staged)
    target = contained_path(project, target)
    if staged == target or staged in target.parents or target in staged.parents:
        raise ValueError("staged and current output paths must not overlap")
    if not staged.is_dir() or not any(staged.iterdir()):
        raise ValueError("producer did not create an output directory")
    prior = backup_existing(project, target, run_id) if target.exists() else None
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.replace(staged, target)
    except OSError:
        if prior is not None and prior.exists() and not target.exists():
            os.replace(prior, target)
        raise
    return target


def publish_bundle(project: Path, entries: Iterable[Tuple[Path, Path]], run_id: str = "") -> List[Path]:
    """Replace related outputs together, restoring every prior path on failure.

    Producers and reviewers run before this function. A failed rename cannot
    leave a new delivery paired with evidence from the previous delivery.
    """
    pairs = [(contained_path(project, source), contained_path(project, target))
             for source, target in entries]
    paths = [path for pair in pairs for path in pair]
    if len(set(paths)) != len(paths) or any(
            a in b.parents for i, a in enumerate(paths) for b in paths[i + 1:]) \
            or any(b in a.parents for i, a in enumerate(paths) for b in paths[i + 1:]):
        raise ValueError("publication paths must be distinct and must not overlap")
    for source, _ in pairs:
        if not source.exists() or (source.is_dir() and not any(source.iterdir())):
            raise ValueError("missing staged output: " + str(source))
    run_id = run_id or version_id()
    prior = []
    installed = []
    try:
        for source, target in pairs:
            saved = backup_existing(project, target, run_id) if target.exists() else None
            prior.append((target, saved))
            target.parent.mkdir(parents=True, exist_ok=True)
            os.replace(source, target)
            installed.append((source, target))
    except OSError:
        for source, target in reversed(installed):
            if target.exists():
                try:
                    source.parent.mkdir(parents=True, exist_ok=True)
                    os.replace(target, source)
                except OSError:
                    pass
        for target, saved in reversed(prior):
            if saved is not None and saved.exists() and not target.exists():
                try:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    os.replace(saved, target)
                except OSError:
                    pass
        raise
    return [target for _, target in pairs]


def prune_backups(project: Path, keep: int = 10) -> List[Path]:
    """Retain at most ``keep`` newest version folders under ``backup/``."""
    if keep <= 0:
        return []
    backup_root = project.resolve() / "backup"
    if not backup_root.is_dir():
        return []
    versions = sorted(
        (entry for entry in backup_root.iterdir() if entry.is_dir()),
        key=lambda entry: entry.name,
    )
    if len(versions) <= keep:
        return []
    removed: List[Path] = []
    for obsolete in versions[:-keep]:
        try:
            contained = contained_path(project, obsolete)
            shutil.rmtree(contained)
            removed.append(contained)
        except (OSError, ValueError):
            continue
    return removed
