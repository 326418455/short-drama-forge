"""Human-in-the-loop approval gates with artifact SHA-256 binding.

Supports dual execution modes:
- ``--auto``: writes ``mode=auto`` audit trail and continues uninterrupted.
- ``--review-gates``: pauses at stages 5, 6, 7, 9, 12, 14, 17 until an explicit
  ``approve --stage N --by <name> --note ...`` token matches current artifact hashes.
"""

from __future__ import annotations

import hashlib
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Sequence

from pipeline_io import StageBlocked, read_json, write_json
from stage_layout import artifact_path, artifact_rel, stage_dir


REVIEW_GATE_STAGES = (5, 6, 7, 9, 12, 14, 17)

GATE_LABELS: Dict[int, str] = {
    5: "分集大纲与前提钩子（episode-map / premise）",
    6: "逐集剧本与台词诊断（script / dialogue-review）",
    7: "14 维画风锁与资产设定（style-lock / canon）",
    9: "资产采用图与内容质检（asset images / content-qa）",
    12: "导演决策、视频提示词与生成预算（prompts / budget）",
    14: "样片与批量生成结果（smoke / shot-score）",
    17: "跨模型独立审稿结论（final-review / REV- 问题单）",
}


def _utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def compute_stage_artifact_hash(project: Path, stage_id: int, explicit_outputs: Sequence[str] = ()) -> str:
    """Compute deterministic SHA-256 across a stage's key output files."""
    root = Path(project).resolve()
    files: List[Path] = []
    if explicit_outputs:
        for rel in explicit_outputs:
            p = (root / rel).resolve()
            if p.is_file():
                files.append(p)
    if not files:
        sdir = stage_dir(root, stage_id)
        if sdir.is_dir():
            for p in sorted(sdir.rglob("*")):
                if p.is_file() and p.name != "stage-result.json" and "cache" not in p.parts:
                    files.append(p)

    hasher = hashlib.sha256()
    for p in sorted(set(files)):
        rel = p.relative_to(root).as_posix()
        hasher.update(rel.encode("utf-8"))
        hasher.update(b"\0")
        with p.open("rb") as fh:
            for chunk in iter(lambda: fh.read(65536), b""):
                hasher.update(chunk)
        hasher.update(b"\n")
    return hasher.hexdigest()


def approval_path(project: Path, stage_id: int) -> Path:
    return Path(project) / "approvals" / ("stage-%02d.json" % int(stage_id))


def write_approval(
    project: Path,
    stage_id: int,
    approved_by: str,
    note: str = "",
    mode: str = "human",
    explicit_outputs: Sequence[str] = (),
) -> Dict[str, Any]:
    """Write a hash-bound approval token for ``stage_id``."""
    stage_num = int(stage_id)
    if stage_num not in REVIEW_GATE_STAGES:
        raise ValueError(f"阶段 {stage_num} 不是审批门节点（合法节点：{REVIEW_GATE_STAGES}）")
    artifact_sha = compute_stage_artifact_hash(project, stage_num, explicit_outputs)
    token = {
        "stage": stage_num,
        "label": GATE_LABELS.get(stage_num, f"Stage {stage_num}"),
        "mode": mode,
        "approved_by": str(approved_by or ("auto" if mode == "auto" else "")).strip(),
        "approved_at": _utc_now(),
        "artifact_sha256": artifact_sha,
        "note": str(note or "").strip(),
    }
    target = approval_path(project, stage_num)
    write_json(target, token)
    return token


def check_approval_gate(
    project: Path,
    stage_id: int,
    review_gates: bool,
    explicit_outputs: Sequence[str] = (),
) -> Dict[str, Any]:
    """Enforce approval gate when ``review_gates=True``; auto-record when ``False``."""
    stage_num = int(stage_id)
    if stage_num not in REVIEW_GATE_STAGES:
        return {"status": "not_applicable", "stage": stage_num}

    current_sha = compute_stage_artifact_hash(project, stage_num, explicit_outputs)
    token_file = approval_path(project, stage_num)

    if not review_gates:
        # Preserve an existing valid human approval; otherwise record auto mode.
        if token_file.is_file():
            existing = read_json(token_file, {})
            if existing.get("mode") == "human" and existing.get("artifact_sha256") == current_sha:
                return {"status": "approved", "mode": "human", "token": existing}
        token = write_approval(project, stage_num, approved_by="auto", note="auto mode", mode="auto", explicit_outputs=explicit_outputs)
        return {"status": "approved", "mode": "auto", "token": token}

    # --review-gates mode: require valid human approval matching current artifact_sha256
    cmd_hint = (
        f"python scripts/forge_cli.py approve --project \"{Path(project)}\" "
        f"--stage {stage_num} --by <审阅人> --note \"<确认说明>\""
    )
    if not token_file.is_file():
        raise StageBlocked(
            f"awaiting_approval: 阶段 {stage_num}（{GATE_LABELS[stage_num]}）等待人工审批确认",
            cmd_hint,
        )
    token = read_json(token_file, {})
    if token.get("mode") != "human" or not str(token.get("approved_by") or "").strip():
        raise StageBlocked(
            f"awaiting_approval: 阶段 {stage_num} 尚无有效人工审批（当前 mode={token.get('mode')}）",
            cmd_hint,
        )
    if token.get("artifact_sha256") != current_sha:
        raise StageBlocked(
            f"awaiting_approval: 阶段 {stage_num} 产物已变更，原有审批令牌已失效，需重新确认",
            cmd_hint,
        )
    return {"status": "approved", "mode": "human", "token": token}
