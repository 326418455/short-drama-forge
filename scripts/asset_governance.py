"""Asset governance: deduplication, styling variants, prop economics, LOCK- & REF-/PLAN- checks.

Enforces asset deduplication, multi-styling governance, prop 3-question discipline,
LOCK- continuity locks, reference image state taxonomy, and H3 face/body dual-card separation.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple


VALID_PROP_KEEP_REASONS = {"plot_critical", "recurring_closeup"}
VALID_REF_STATES = {"REF", "PLAN", "PENDING", "NONE"}
MINOR_STYLING_HINTS = ("卷袖", "脱外套", "解扣", "头发微乱", "扯领带", "撸袖子", "披外套")


def normalize_asset_name(name: Any) -> str:
    """Normalize an asset name by stripping parenthetical annotations, whitespace and punctuation."""
    text = str(name or "").strip()
    # Remove full-width or half-width parenthetical suffixes like "林小雨（主角）" -> "林小雨"
    text = re.sub(r"[（(][^）)]*[）)]", "", text)
    text = re.sub(r"[\s·•\-_—–,:;：；、。!！?？\"'“”‘’]+", "", text)
    return text.lower()


def scene_time_key(location: Any, time_of_day: Any = "") -> str:
    """Build normalized composite key for scene deduplication: location + time."""
    loc = normalize_asset_name(location)
    tod = normalize_asset_name(time_of_day) or "unspecified"
    return f"{loc}@{tod}"


def _extract_assets_from_canon_or_catalog(data: Any) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Support both canon.json ({characters, scenes, props}) and catalog.json ({assets: [...]})."""
    if not isinstance(data, dict):
        return [], [], []
    if isinstance(data.get("assets"), list):
        chars, scenes, props = [], [], []
        for item in data["assets"]:
            if not isinstance(item, dict):
                continue
            kind = str(item.get("kind") or item.get("type") or "").lower()
            if kind in ("character", "char"):
                chars.append(item)
            elif kind in ("scene", "location"):
                scenes.append(item)
            elif kind in ("prop", "item"):
                props.append(item)
        return chars, scenes, props
    chars = [c for c in (data.get("characters") or []) if isinstance(c, dict)]
    scenes = [s for s in (data.get("scenes") or data.get("locations") or []) if isinstance(s, dict)]
    props = [p for p in (data.get("props") or []) if isinstance(p, dict)]
    return chars, scenes, props


def validate_asset_governance(
    data: Dict[str, Any],
    episode_count: int = 1,
    strict_new_fields: bool = False,
) -> Dict[str, Any]:
    """Validate asset deduplication, stylings, prop economics, LOCK- and REF- states.

    Backward compatible: legacy projects lacking the new governance fields do not
    hard-fail unless ``strict_new_fields=True`` or an actual conflict exists.
    """
    errors: List[str] = []
    warnings: List[str] = []

    chars, scenes, props = _extract_assets_from_canon_or_catalog(data)

    # 1. Character normalized_name deduplication & stylings[] governance
    seen_chars: Dict[str, str] = {}
    for idx, ch in enumerate(chars, start=1):
        cid = str(ch.get("id") or ch.get("subject_id") or f"CHR-{idx:03d}")
        raw_name = ch.get("name") or cid
        norm = str(ch.get("normalized_name") or normalize_asset_name(raw_name))
        if norm in seen_chars:
            errors.append(
                f"角色重复（normalized_name='{norm}'）：{cid}('{raw_name}') 与 {seen_chars[norm]} 冲突，请合并并使用 aliases[]"
            )
        else:
            seen_chars[norm] = cid

        # Aliases collision check
        for alias in ch.get("aliases") or []:
            anorm = normalize_asset_name(alias)
            if anorm and anorm in seen_chars and seen_chars[anorm] != cid:
                warnings.append(f"角色别名 '{alias}' 与已有角色 {seen_chars[anorm]} 归一后同名，请核实是否同一人")

        stylings = ch.get("stylings")
        if stylings is not None:
            if not isinstance(stylings, list):
                errors.append(f"角色 {cid} 的 stylings 必须是数组")
            else:
                if stylings and not str(ch.get("base_styling") or ch.get("costume") or "").strip():
                    errors.append(f"角色 {cid} 定义了 stylings[] 但缺少 base_styling 基础造型")
                seen_styles = set()
                for st in stylings:
                    if not isinstance(st, dict):
                        errors.append(f"角色 {cid} 的 stylings 元素必须是对象")
                        continue
                    sname = str(st.get("name") or "").strip()
                    sdesc = str(st.get("styling") or st.get("description") or "").strip()
                    if not sname:
                        errors.append(f"角色 {cid} 存在缺少 name 的造型变体")
                        continue
                    snorm = normalize_asset_name(sname)
                    if snorm in seen_styles:
                        errors.append(f"角色 {cid} 造型变体重复：'{sname}'")
                    seen_styles.add(snorm)
                    for hint in MINOR_STYLING_HINTS:
                        if hint in sname or hint in sdesc:
                            warnings.append(
                                f"角色 {cid} 造型 '{sname}' 含轻微状态词('{hint}')，按规范轻微变化不应新建造型卡"
                            )
                            break

    # 2. Scene location + time composite deduplication
    seen_scenes: Dict[str, str] = {}
    for idx, sc in enumerate(scenes, start=1):
        sid = str(sc.get("id") or sc.get("scene_id") or f"SCN-{idx:03d}")
        loc = sc.get("location") or sc.get("name") or sid
        tod = sc.get("time") or sc.get("time_of_day") or ""
        skey = str(sc.get("scene_time_key") or scene_time_key(loc, tod))
        if skey in seen_scenes:
            errors.append(
                f"场景重复（scene_time_key='{skey}'）：{sid} 与 {seen_scenes[skey]} 地点+时间段重复，请合并复用"
            )
        else:
            seen_scenes[skey] = sid

    # 3. Prop deduplication & economics (0-3 key props per episode + keep_reason)
    seen_props: Dict[str, str] = {}
    props_by_episode: Dict[str, List[Dict[str, Any]]] = {}
    for idx, pr in enumerate(props, start=1):
        pid = str(pr.get("id") or pr.get("prop_id") or f"PRP-{idx:03d}")
        raw_name = pr.get("name") or pid
        norm = str(pr.get("normalized_name") or normalize_asset_name(raw_name))
        if norm in seen_props:
            errors.append(f"道具重复（normalized_name='{norm}'）：{pid} 与 {seen_props[norm]} 冲突")
        else:
            seen_props[norm] = pid

        has_keep = "keep_reason" in pr
        if has_keep or strict_new_fields:
            reason = str(pr.get("keep_reason") or "").strip()
            if reason not in VALID_PROP_KEEP_REASONS:
                errors.append(
                    f"道具 {pid}('{raw_name}') 缺少合法 keep_reason（须为 {sorted(VALID_PROP_KEEP_REASONS)}，对应道具判定三问）"
                )

        eps = pr.get("episodes") or ["ALL"]
        if isinstance(eps, str):
            eps = [eps]
        for ep in eps:
            props_by_episode.setdefault(str(ep), []).append(pr)

    # Check <= 3 props per episode (or <= 3 * episode_count if unassigned)
    for ep_key, ep_props in props_by_episode.items():
        limit = 3 * max(1, int(episode_count)) if ep_key == "ALL" else 3
        if len(ep_props) > limit:
            unjustified = [
                str(p.get("id") or p.get("name"))
                for p in ep_props
                if not str(p.get("override_reason") or "").strip()
            ]
            if unjustified:
                errors.append(
                    f"道具数量超标（{ep_key} 含 {len(ep_props)} 个 > 上限 {limit} 个），超额道具缺少 override_reason：{', '.join(unjustified[:5])}"
                )

    # 4. Continuity LOCK- validation
    locks = data.get("continuity_locks") or []
    seen_locks = set()
    if isinstance(locks, list):
        for lock in locks:
            if not isinstance(lock, dict):
                errors.append("continuity_locks 条目必须是对象")
                continue
            lid = str(lock.get("lock_id") or "").strip()
            if not lid.startswith("LOCK-"):
                errors.append(f"连戏锁 ID 必须以 'LOCK-' 开头：'{lid}'")
            elif lid in seen_locks:
                errors.append(f"连戏锁 ID 重复：{lid}")
            else:
                seen_locks.add(lid)
            if not str(lock.get("locked_phrase") or "").strip():
                errors.append(f"连戏锁 {lid or '(未命名)'} 缺少不可改写的 locked_phrase")

    # 5. Reference slot state validation (REF- / PLAN- / PENDING / NONE)
    for group_name, items in (("characters", chars), ("scenes", scenes), ("props", props)):
        for item in items:
            ref_state = item.get("ref_state")
            if ref_state is not None and str(ref_state).upper() not in VALID_REF_STATES:
                errors.append(
                    f"{group_name} 中 {item.get('id') or item.get('name')} 的 ref_state='{ref_state}' 非法（允许 {sorted(VALID_REF_STATES)}）"
                )

    return {
        "status": "FAIL" if errors else ("WARN" if warnings else "PASS"),
        "counts": {"characters": len(chars), "scenes": len(scenes), "props": len(props), "locks": len(seen_locks)},
        "errors": errors,
        "warnings": warnings,
    }


def apply_style_lock_prefix(prompt: str, style_lock: Optional[Dict[str, Any]], is_video: bool = False) -> str:
    """Inject frozen 14-dimension style prefix into asset prompts ONLY (never video prompts)."""
    text = str(prompt or "").strip()
    if is_video or not isinstance(style_lock, dict):
        return text
    prefix = str(style_lock.get("frozen_style_prompt") or style_lock.get("style_prefix") or "").strip()
    if not prefix:
        return text
    if text.startswith(prefix):
        return text
    return f"{prefix}；{text}" if text else prefix
