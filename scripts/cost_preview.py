"""Pre-generation cost & resource preview + content-bound confirmation token.

Absorbs drama-skills' confirmed-production safety gate (`prepare-batch` / `confirm`):
- Computes an itemized estimate BEFORE Stage 9 (Asset Image Generation) and
  Stage 14 (Video Generation / TTS / SFX) showing counts, durations, GPU time,
  and configurable unit costs.
- Binds a short SHA-256 fingerprint (`CONFIRM STAGE<N> <code>`) to the exact
  current prompt/show artifacts; if upstream prompts change, the previous
  confirmation automatically invalidates.
- In `--auto` mode logs the preview transparently; in `--review-gates` or when
  `require_cost_confirmation=True`, blocks until explicitly confirmed.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from pipeline_io import read_json, write_json
from stage_layout import artifact_path, artifact_rel, glob_shows

DEFAULT_UNIT_PRICES = {
    "image_usd": 0.04,          # Per cloud asset image (or 0.0 if local)
    "video_second_usd": 0.08,   # Per H3 / cloud video second (or 0.0 if local GPU)
    "tts_line_usd": 0.005,      # Per dialogue TTS line
    "sfx_item_usd": 0.005,      # Per SFX item
    "gpu_seconds_per_video_sec": 18.0,  # Approx H3 local GPU render time per output second
}


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _fingerprint(payload: Any) -> str:
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def build_cost_preview(
    project: Path,
    stage_id: int,
    unit_prices: Optional[Dict[str, float]] = None,
) -> Dict[str, Any]:
    """Build itemized resource & cost preview for Stage 9 (images) or Stage 14 (video)."""
    root = Path(project).resolve()
    prices = dict(DEFAULT_UNIT_PRICES)
    if isinstance(unit_prices, dict):
        for k, v in unit_prices.items():
            try:
                prices[k] = float(v)
            except (TypeError, ValueError):
                pass

    items: List[Dict[str, Any]] = []
    summary: Dict[str, Any] = {}

    if int(stage_id) == 9:
        prompt_file = artifact_path(root, "asset_prompts")
        records = []
        if prompt_file.is_file():
            for line in prompt_file.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    try:
                        records.append(json.loads(line))
                    except json.JSONDecodeError:
                        continue
        pending = 0
        cached = 0
        by_role: Dict[str, int] = {}
        for rec in records:
            img_id = str(rec.get("image_id") or rec.get("asset_id") or "")
            role = str(rec.get("reference_role") or rec.get("kind") or "asset")
            by_role[role] = by_role.get(role, 0) + 1
            exists = artifact_path(root, "asset_image", image_id=img_id).is_file()
            if exists:
                cached += 1
            else:
                pending += 1
            items.append({
                "image_id": img_id,
                "asset_id": rec.get("asset_id"),
                "role": role,
                "cached": exists,
                "face_anchor": rec.get("face_anchor_image_id"),
            })
        est_usd = round(pending * prices["image_usd"], 4)
        summary = {
            "total_images": len(records),
            "pending_images": pending,
            "cached_images": cached,
            "by_role": by_role,
            "estimated_cost_usd": est_usd,
        }
    elif int(stage_id) in (13, 14):
        shows = [read_json(p, {}) for p in glob_shows(root, production=True)]
        total_shots = 0
        total_groups = 0
        total_seconds = 0.0
        dialogue_lines = 0
        action_proxies = 0
        for show in shows:
            ep = str(show.get("episode_id") or "EP001")
            groups = [g for g in (show.get("shot_groups") or []) if isinstance(g, dict)]
            total_groups += len(groups)
            for sh in show.get("shots") or []:
                if not isinstance(sh, dict):
                    continue
                total_shots += 1
                dur = float(sh.get("duration") or 0.0)
                total_seconds += dur
                dl = [d for d in (sh.get("dialogue") or []) if isinstance(d, dict) and d.get("text")]
                dialogue_lines += len(dl)
                if sh.get("needs_whitemodel_proxy") or sh.get("white_model"):
                    action_proxies += 1
                items.append({
                    "episode_id": ep,
                    "shot_id": sh.get("shot_id"),
                    "duration": dur,
                    "route": sh.get("route", "ref2va"),
                    "dialogue_count": len(dl),
                })
        sfx_plan = read_json(artifact_path(root, "sfx_plan"), {})
        sfx_count = len(sfx_plan.get("items") or []) if isinstance(sfx_plan, dict) else 0
        est_gpu_min = round((total_seconds * prices["gpu_seconds_per_video_sec"]) / 60.0, 1)
        est_usd = round(
            total_seconds * prices["video_second_usd"]
            + dialogue_lines * prices["tts_line_usd"]
            + sfx_count * prices["sfx_item_usd"],
            4,
        )
        summary = {
            "episodes": len(shows),
            "total_shots": total_shots,
            "shot_groups": total_groups,
            "total_video_seconds": round(total_seconds, 2),
            "dialogue_tts_lines": dialogue_lines,
            "sfx_items": sfx_count,
            "whitemodel_proxies": action_proxies,
            "estimated_gpu_minutes": est_gpu_min,
            "estimated_cost_usd": est_usd,
        }
    else:
        raise ValueError(f"cost preview only applies to stage 9 or 13/14, got {stage_id}")

    fp = _fingerprint({"stage": int(stage_id), "summary": summary, "items": items})
    short_code = fp[:8].upper()
    preview = {
        "schema_version": "1.0",
        "stage_id": int(stage_id),
        "generated_at": _utc_now(),
        "fingerprint": fp,
        "confirm_code": short_code,
        "confirm_command": f"CONFIRM STAGE{int(stage_id):02d} {short_code}",
        "unit_prices": prices,
        "summary": summary,
        "items": items,
    }
    key = "stage09_cost_preview" if int(stage_id) == 9 else "stage13_cost_preview"
    rel = artifact_rel(root, key)
    write_json(root / rel, preview)
    preview["artifact_rel"] = rel
    return preview


def confirm_cost_preview(
    project: Path,
    stage_id: int,
    code: str,
    confirmed_by: str = "creator",
    note: str = "",
) -> Dict[str, Any]:
    """Verify code against current preview fingerprint and persist confirmation receipt."""
    root = Path(project).resolve()
    preview = build_cost_preview(root, stage_id)
    expected = preview["confirm_code"]
    supplied = str(code or "").strip().upper()
    # Accept either bare 8-char code or full "CONFIRM STAGE09 XXXXXXXX"
    if supplied.startswith("CONFIRM "):
        supplied = supplied.split()[-1]
    if supplied != expected:
        raise ValueError(
            f"确认码不匹配（收到 '{code}'，当前最新预览确认码为 '{expected}'）；上游提示词或分镜已变化，请重新核对预览后再确认。"
        )
    receipt = {
        "schema_version": "1.0",
        "stage_id": int(stage_id),
        "status": "confirmed",
        "confirm_code": expected,
        "fingerprint": preview["fingerprint"],
        "confirmed_by": confirmed_by,
        "note": note,
        "confirmed_at": _utc_now(),
        "summary": preview["summary"],
    }
    key = "stage09_cost_confirm" if int(stage_id) == 9 else "stage13_cost_confirm"
    rel = artifact_rel(root, key)
    write_json(root / rel, receipt)
    receipt["artifact_rel"] = rel
    return receipt


def check_cost_confirmation(
    project: Path,
    stage_id: int,
    *,
    require_confirmation: bool = False,
) -> Dict[str, Any]:
    """Generate fresh cost preview; if confirmation is required, verify valid receipt."""
    root = Path(project).resolve()
    preview = build_cost_preview(root, stage_id)
    if not require_confirmation:
        return {"status": "preview_logged", "confirmed": False, "preview": preview}

    key = "stage09_cost_confirm" if int(stage_id) == 9 else "stage13_cost_confirm"
    receipt = read_json(artifact_path(root, key), {})
    if isinstance(receipt, dict) and receipt.get("fingerprint") == preview["fingerprint"] and receipt.get("status") == "confirmed":
        return {"status": "confirmed", "confirmed": True, "preview": preview, "receipt": receipt}

    return {
        "status": "confirmation_required",
        "confirmed": False,
        "preview": preview,
        "reason": (
            f"阶段 {int(stage_id)} 成本与算力预览待确认（预估 ${preview['summary'].get('estimated_cost_usd', 0):.2f}，"
            f"确认码：{preview['confirm_code']}）"
        ),
        "next_action": (
            f"请先核对 {preview['artifact_rel']}，确认后执行："
            f"python scripts/forge_cli.py confirm-cost --project \"{root}\" --stage {int(stage_id)} --code {preview['confirm_code']}"
        ),
    }
