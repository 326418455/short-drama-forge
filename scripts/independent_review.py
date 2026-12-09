"""Independent cross-provider review engine with REV-NNN issue tracking & hook guard.

Core review governance:
- Cross-provider model separation (author provider != reviewer provider)
- Structured REV-NNN issues with Blocker / Major / Minor / Note severities
- Strict rule-tier ceilings (craft_default / taste_option cannot trigger REVISE)
- Conclusion mapping: APPROVE / APPROVE_WITH_NOTES / PROVISIONAL / REVISE
- Deleted strong-hook protection between drafts
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Sequence


VALID_SEVERITIES = ("blocker", "major", "minor", "note")
VALID_CONCLUSIONS = ("APPROVE", "APPROVE_WITH_NOTES", "PROVISIONAL", "REVISE")
SOFT_ONLY_TIERS = {"craft_default", "taste_option"}
REV_ID_PATTERN = re.compile(r"^REV-(?:[A-Z0-9]+-)?\d{3,}$")


def select_reviewer_route(
    routes: Sequence[Dict[str, Any]],
    author_provider: Optional[str] = None,
) -> Dict[str, Any]:
    """Select an independent text route different from ``author_provider`` whenever available."""
    available = [r for r in routes if isinstance(r, dict) and r.get("name")]
    if not available:
        return {"route": None, "mode": "unavailable", "reason": "无可用文本服务路由"}

    author_norm = str(author_provider or "").strip().lower()
    if author_norm:
        for r in available:
            if str(r.get("name") or "").strip().lower() != author_norm:
                return {
                    "route": r,
                    "mode": "independent_model",
                    "author_provider": author_provider,
                    "reviewer_provider": r.get("name"),
                }
        return {
            "route": available[0],
            "mode": "self_fallback",
            "author_provider": author_provider,
            "reviewer_provider": available[0].get("name"),
            "reason": "仅有一个可用文本后端，降级为同源复核并已如实标注",
        }
    return {
        "route": available[0],
        "mode": "independent_model",
        "author_provider": None,
        "reviewer_provider": available[0].get("name"),
    }


def validate_and_conclude_review(
    issues: Sequence[Dict[str, Any]],
    missing_materials: Sequence[str] = (),
    reviewer_mode: str = "independent_model",
    reviewer_provider: str = "",
    deleted_strong_hooks: Sequence[Dict[str, Any]] = (),
) -> Dict[str, Any]:
    """Validate REV-NNN issue cards and compute deterministic review conclusion."""
    schema_errors: List[str] = []
    seen_ids = set()
    normalized_issues: List[Dict[str, Any]] = []

    has_blocker = False
    has_unwaived_major = False
    has_notes_or_minor = False

    for idx, raw in enumerate(issues or [], start=1):
        if not isinstance(raw, dict):
            schema_errors.append(f"第 {idx} 条问题单不是对象")
            continue
        rid = str(raw.get("id") or "").strip()
        if not REV_ID_PATTERN.match(rid):
            schema_errors.append(f"问题单编号不合规（须形如 REV-001 或 REV-EP001-001）：'{rid}'")
        elif rid in seen_ids:
            schema_errors.append(f"问题单编号重复：{rid}")
        else:
            seen_ids.add(rid)

        sev = str(raw.get("severity") or "").strip().lower()
        if sev not in VALID_SEVERITIES:
            schema_errors.append(f"问题单 {rid or idx} 严重度非法：'{sev}'")
            continue

        rule_tier = str(raw.get("rule_tier") or "reviewed_invariant").strip().lower()
        # Rule ceiling enforcement: craft_default / taste_option cannot be blocker/major
        if rule_tier in SOFT_ONLY_TIERS and sev in ("blocker", "major"):
            schema_errors.append(
                f"问题单 {rid} 的规则等级为 {rule_tier}，严禁定级为 {sev}（最高仅允许 minor/note）"
            )

        for req_field in ("location", "evidence", "impact", "fix"):
            if not str(raw.get(req_field) or "").strip():
                schema_errors.append(f"问题单 {rid or idx} 缺少必填字段：{req_field}")

        waived = bool(raw.get("waived", False)) and bool(str(raw.get("waived_by") or "").strip())
        if sev == "blocker":
            has_blocker = True
        elif sev == "major":
            if not waived:
                has_unwaived_major = True
            else:
                has_notes_or_minor = True
        else:
            has_notes_or_minor = True

        normalized_issues.append({
            "id": rid,
            "severity": sev,
            "title": str(raw.get("title") or "").strip(),
            "location": str(raw.get("location") or "").strip(),
            "evidence": str(raw.get("evidence") or "").strip(),
            "impact": str(raw.get("impact") or "").strip(),
            "fix": str(raw.get("fix") or "").strip(),
            "rule": str(raw.get("rule") or rule_tier).strip(),
            "rule_tier": rule_tier,
            "waived": waived,
            "waived_by": str(raw.get("waived_by") or "").strip(),
        })

    missing_list = [str(m).strip() for m in (missing_materials or []) if str(m).strip()]

    if has_blocker or has_unwaived_major:
        conclusion = "REVISE"
    elif missing_list:
        conclusion = "PROVISIONAL"
    elif has_notes_or_minor:
        conclusion = "APPROVE_WITH_NOTES"
    else:
        conclusion = "APPROVE"

    return {
        "schema_valid": not schema_errors,
        "schema_errors": schema_errors,
        "conclusion": conclusion,
        "delivery_allowed": (not schema_errors) and conclusion in ("APPROVE", "APPROVE_WITH_NOTES"),
        "reviewer": {
            "mode": reviewer_mode,
            "provider": reviewer_provider,
        },
        "missing_materials": missing_list,
        "issue_counts": {
            s: sum(1 for item in normalized_issues if item["severity"] == s)
            for s in VALID_SEVERITIES
        },
        "issues": normalized_issues,
        "deleted_strong_hooks": list(deleted_strong_hooks or []),
    }


def detect_deleted_strong_hooks(
    previous_lines: Sequence[Dict[str, Any]],
    current_lines: Sequence[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """Detect high-impact hooks/punchlines present in an earlier draft but removed in revision."""
    current_blob = "\n".join(str(item.get("text") or "") for item in current_lines if isinstance(item, dict))
    deleted: List[Dict[str, Any]] = []
    for idx, item in enumerate(previous_lines or [], start=1):
        if not isinstance(item, dict):
            continue
        text = str(item.get("text") or "").strip()
        if not text:
            continue
        is_marked_hook = bool(item.get("is_hook") or item.get("tag") in ("hook", "cliffhanger", "punchline"))
        is_opening_or_ending = idx <= 2 or idx >= len(previous_lines) - 1
        if (is_marked_hook or is_opening_or_ending) and text not in current_blob:
            deleted.append({
                "location": str(item.get("location") or f"line#{idx}"),
                "text": text,
                "reason": "高钩子位/标记金句在修订稿中消失，请执笔人确认是否误删",
            })
    return deleted


def render_review_markdown(review_doc: Dict[str, Any], episode_id: str = "EP001") -> str:
    """Render human-readable review Markdown in structured REV-NNN format."""
    reviewer = review_doc.get("reviewer") or {}
    mode_label = "独立审稿" if reviewer.get("mode") == "independent_model" else "同源复核/自检"
    lines = [
        f"# {episode_id} 审查报告",
        "",
        f"- 结论：{review_doc.get('conclusion', 'PROVISIONAL')}",
        f"- 复核方式：{mode_label}（provider: {reviewer.get('provider') or 'local'}）",
        f"- 交付放行：{'是' if review_doc.get('delivery_allowed') else '否'}",
        "",
    ]
    missing = review_doc.get("missing_materials") or []
    if missing:
        lines.append("## 待补充受审材料")
        for m in missing:
            lines.append(f"- {m}")
        lines.append("")

    for issue in review_doc.get("issues") or []:
        sev_title = issue["severity"].capitalize()
        title = issue.get("title") or issue.get("rule") or "审查问题"
        lines.extend([
            f"## {sev_title} · {issue['id']} · {title}",
            f"- 位置：{issue['location']}",
            f"- 证据：{issue['evidence']}",
            f"- 影响：{issue['impact']}",
            f"- 修改要求：{issue['fix']}",
            f"- 规则：{issue['rule']} · {issue['rule_tier']}",
            "",
        ])

    hooks = review_doc.get("deleted_strong_hooks") or []
    if hooks:
        lines.append("## 被删的强钩子")
        for h in hooks:
            lines.append(f"- [{h.get('location', '?')}] 「{h.get('text', '')}」 — {h.get('reason', '')}")
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"
