"""Per-shot generation budget, same-hash 3-strike stop-loss, and 5D human scorecard.

Prevents runaway GPU spend in --auto mode while supporting explicit 5-dimension
human scoring under --review-gates.
"""

from __future__ import annotations

import hashlib
from typing import Any, Dict, List, Optional, Sequence


DEFAULT_BUDGET_LIMITS: Dict[str, int] = {
    "hero": 6,        # 4-8 attempts
    "transition": 3,  # 2-3 attempts
    "complex": 10,    # 6-12 attempts
}
DEFAULT_SAME_HASH_STOP_LOSS = 3


def prompt_hash(prompt_text: str) -> str:
    return hashlib.sha256(str(prompt_text or "").strip().encode("utf-8")).hexdigest()


def classify_shot_tier(shot: Dict[str, Any]) -> str:
    """Infer generation budget tier: hero / transition / complex."""
    explicit = str(shot.get("budget_tier") or "").strip().lower()
    if explicit in DEFAULT_BUDGET_LIMITS:
        return explicit
    category = str(shot.get("shot_category") or "").lower()
    role = str((shot.get("edit") or {}).get("role") or "").lower()
    if category in ("action_combat", "complex_blocking") or shot.get("needs_whitemodel_proxy") or shot.get("hand_constraints"):
        return "complex"
    if role in ("insert", "transition", "establishing", "cutaway") and not shot.get("dialogue"):
        return "transition"
    return "hero"


def build_generation_budget(
    shows: Sequence[Dict[str, Any]],
    budget_config: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Build Stage 13 production/generation-budget.json across all selected episodes."""
    cfg = budget_config if isinstance(budget_config, dict) else {}
    tier_limits = {
        "hero": int(cfg.get("hero_max_attempts", DEFAULT_BUDGET_LIMITS["hero"])),
        "transition": int(cfg.get("transition_max_attempts", DEFAULT_BUDGET_LIMITS["transition"])),
        "complex": int(cfg.get("complex_max_attempts", DEFAULT_BUDGET_LIMITS["complex"])),
    }
    stop_loss = max(1, int(cfg.get("same_hash_stop_loss", DEFAULT_SAME_HASH_STOP_LOSS)))

    entries: Dict[str, Dict[str, Any]] = {}
    total_max_attempts = 0
    for show in shows:
        ep = str(show.get("episode_id") or "EP001")
        for shot in show.get("shots") or []:
            if not isinstance(shot, dict):
                continue
            sid = str(shot.get("shot_id") or shot.get("id") or "")
            if not sid:
                continue
            key = f"{ep}/{sid}"
            tier = classify_shot_tier(shot)
            override = shot.get("max_attempts")
            max_attempts = int(override) if isinstance(override, int) and override > 0 else tier_limits[tier]
            entries[key] = {
                "episode_id": ep,
                "shot_id": sid,
                "tier": tier,
                "max_attempts": max_attempts,
                "same_hash_stop_loss": stop_loss,
            }
            total_max_attempts += max_attempts

    return {
        "schema_version": "1.0",
        "tier_defaults": tier_limits,
        "same_hash_stop_loss": stop_loss,
        "shot_count": len(entries),
        "total_max_attempts": total_max_attempts,
        "shots": entries,
    }


def check_attempt_guard(
    shot_key: str,
    current_prompt_sha256: str,
    prior_attempts: Sequence[Dict[str, Any]],
    budget: Dict[str, Any],
) -> Dict[str, Any]:
    """Check whether submitting a new generation attempt is allowed or blocked.

    Rules:
    1. Total attempts for ``shot_key`` must be < ``max_attempts``.
    2. Consecutive failures sharing ``current_prompt_sha256`` must be < ``same_hash_stop_loss`` (default 3).
    """
    shot_cfg = (budget.get("shots") or {}).get(shot_key, {})
    max_attempts = int(shot_cfg.get("max_attempts", DEFAULT_BUDGET_LIMITS["hero"]))
    stop_loss = int(shot_cfg.get("same_hash_stop_loss", budget.get("same_hash_stop_loss", DEFAULT_SAME_HASH_STOP_LOSS)))

    relevant = [a for a in prior_attempts if isinstance(a, dict) and str(a.get("shot_key") or "") == shot_key]
    total_count = len(relevant)
    if total_count >= max_attempts:
        return {
            "allowed": False,
            "reason": f"镜头 {shot_key} 已达到尝试预算上限（{total_count}/{max_attempts}），禁止继续抽卡",
            "next_action": "检查分镜设计、参考图或改用白模预演；如需扩大预算请在 generation-budget.json 显式提高 max_attempts。",
            "total_attempts": total_count,
            "max_attempts": max_attempts,
            "consecutive_same_hash_failures": 0,
        }

    # Count trailing consecutive failures with identical prompt_sha256
    consecutive = 0
    for item in reversed(relevant):
        status = str(item.get("status") or "").lower()
        phash = str(item.get("prompt_sha256") or "")
        if status in ("failed", "rejected", "retry") and phash == current_prompt_sha256:
            consecutive += 1
        else:
            break

    if consecutive >= stop_loss:
        return {
            "allowed": False,
            "reason": (
                f"镜头 {shot_key} 相同提示词（sha256={current_prompt_sha256[:10]}...）"
                f"已连续失败 {consecutive} 次（止损阈值 {stop_loss}），触发三次止损"
            ),
            "next_action": "必须修改提示词、参考图、机位或白模中的至少一个变量后再重新提交，禁止原样重抽。",
            "total_attempts": total_count,
            "max_attempts": max_attempts,
            "consecutive_same_hash_failures": consecutive,
        }

    return {
        "allowed": True,
        "reason": "",
        "next_action": "",
        "total_attempts": total_count,
        "max_attempts": max_attempts,
        "consecutive_same_hash_failures": consecutive,
    }


def evaluate_shot_score(
    scores: Dict[str, Any],
    tier: str = "hero",
) -> Dict[str, Any]:
    """Evaluate 5D human scorecard (face/lighting/space/motion/acting, 1-5 each).

    Thresholds:
    - Any dimension == 1 -> reject
    - face / lighting / space < 3 -> reject
    - hero / complex: total >= 17 and acting >= 4
    - transition: total >= 12 and face >= 3
    """
    dims = ("face", "lighting", "space", "motion", "acting")
    parsed: Dict[str, int] = {}
    for d in dims:
        raw = scores.get(d)
        if isinstance(raw, bool) or not isinstance(raw, (int, float)) or not (1 <= int(raw) <= 5):
            return {
                "verdict": "invalid",
                "total": 0,
                "reasons": [f"维度 '{d}' 必须为 1–5 整数评分"],
            }
        parsed[d] = int(raw)

    total = sum(parsed.values())
    reasons: List[str] = []
    for d, val in parsed.items():
        if val == 1:
            reasons.append(f"维度 '{d}' 为 1 分（一票否决）")
    for core_d in ("face", "lighting", "space"):
        if parsed[core_d] < 3:
            reasons.append(f"核心稳定性维度 '{core_d}'={parsed[core_d]} < 3")

    norm_tier = str(tier or "hero").lower()
    if norm_tier == "transition":
        if total < 12:
            reasons.append(f"过场镜总分 {total} < 12")
    else:
        if total < 17:
            reasons.append(f"主镜/复杂镜总分 {total} < 17")
        if parsed["acting"] < 4:
            reasons.append(f"主镜/复杂镜表演分 acting={parsed['acting']} < 4")

    return {
        "verdict": "accept" if not reasons else "retry",
        "tier": norm_tier,
        "scores": parsed,
        "total": total,
        "reasons": reasons,
    }
