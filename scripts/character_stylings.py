"""Character multi-styling variant cards with master-face reference locking.

Absorbed and adapted from huobao-drama's character-stylings.ts:
- Master character portrait (`face_ref`) locks core facial geometry, eye shape, age
  impression and bone structure.
- Styling variants (`stylings[]`: battle-damaged, disguise, formal gown, flashback, etc.)
  automatically inherit the master face image as reference portrait (垫图锁脸) during
  Stage 9 image generation and inject an explicit face-preservation directive into
  their Stage 8 prompts.
- Stage 9 sorts generation so master face cards always generate before styling variants.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple


FACE_LOCK_DIRECTIVE = (
    "Strictly preserve the exact same facial features, bone structure, eye shape, "
    "age impression, and unique facial anchors from the master face reference portrait; "
    "only update hairstyle, costume, makeup, battle-damage or accessories for this styling variant."
)

FACE_LOCK_DIRECTIVE_ZH = (
    "严格继承主脸参考图的面部骨相、五官比例、眉眼形态、年龄感与面部记忆点，保持同一人物脸部完全一致；"
    "仅按本造型卡要求替换发型、服装、妆造、战损或随身配饰。"
)


def _slug(value: str) -> str:
    text = re.sub(r"[^0-9A-Za-z一-鿿]+", "_", str(value or "").strip()).strip("_")
    return text[:40] or "variant"


def build_anchored_styling_image_prompt(
    base_prompt: str,
    has_reference_portrait: bool = True,
    zh: bool = True,
) -> str:
    """Prepend the face-preservation anchor directive when generating from a master portrait."""
    clean = str(base_prompt or "").strip()
    if not has_reference_portrait or not clean:
        return clean
    directive = FACE_LOCK_DIRECTIVE_ZH if zh else FACE_LOCK_DIRECTIVE
    if directive in clean or FACE_LOCK_DIRECTIVE in clean or FACE_LOCK_DIRECTIVE_ZH in clean:
        return clean
    return f"{directive} {clean}"


def master_face_image_id(asset_id: str, existing_prompts: Sequence[Dict[str, Any]]) -> str:
    """Resolve the master face image_id for a character asset_id."""
    aid = str(asset_id)
    for rec in existing_prompts:
        if not isinstance(rec, dict) or str(rec.get("asset_id") or "") != aid:
            continue
        role = str(rec.get("reference_role") or "").lower()
        img_id = str(rec.get("image_id") or "")
        if role in ("face", "face_ref", "master_face", "portrait") or img_id.endswith("__face_ref"):
            return img_id or f"{aid}__face_ref"
    for rec in existing_prompts:
        if not isinstance(rec, dict) or str(rec.get("asset_id") or "") != aid:
            continue
        role = str(rec.get("reference_role") or "").lower()
        if role not in ("body", "styling_variant"):
            return str(rec.get("image_id") or aid)
    return f"{aid}__face_ref"


def expand_styling_prompts(
    canon: Dict[str, Any],
    prompts: List[Dict[str, Any]],
    style_prefix: str = "",
) -> List[Dict[str, Any]]:
    """Ensure every character `stylings[]` variant has a face-anchored prompt record.

    Preserves all existing prompt records and appends missing styling variant cards
    with `reference_role = "styling_variant"` and `face_anchor_image_id` pointing
    to the character's master face portrait.
    """
    result = [dict(p) for p in prompts if isinstance(p, dict)]
    existing_ids = {str(p.get("image_id") or "") for p in result}

    raw_chars = canon.get("characters") if isinstance(canon, dict) else []
    char_list: List[Dict[str, Any]] = []
    if isinstance(raw_chars, list):
        char_list = [c for c in raw_chars if isinstance(c, dict)]
    elif isinstance(raw_chars, dict):
        for cid, c in raw_chars.items():
            if isinstance(c, dict):
                item = dict(c)
                item.setdefault("asset_id", cid)
                char_list.append(item)

    for idx, ch in enumerate(char_list, 1):
        aid = str(ch.get("asset_id") or ch.get("id") or f"CHR-{idx:03d}")
        char_name = str(ch.get("name") or aid)
        stylings = ch.get("stylings") or []
        if not isinstance(stylings, list) or not stylings:
            continue
        anchor_id = master_face_image_id(aid, result)
        for s_idx, st in enumerate(stylings, 1):
            if not isinstance(st, dict):
                continue
            sid = str(st.get("styling_id") or st.get("id") or _slug(st.get("name") or f"style{s_idx}"))
            sname = str(st.get("name") or sid)
            sdesc = str(
                st.get("styling") or st.get("description") or st.get("costume") or sname
            ).strip()
            image_id = f"{aid}__style_{sid}"
            if image_id in existing_ids:
                # Ensure existing styling prompt carries face-anchor metadata
                for rec in result:
                    if str(rec.get("image_id") or "") == image_id:
                        rec.setdefault("reference_role", "styling_variant")
                        rec.setdefault("styling_id", sid)
                        rec.setdefault("styling_name", sname)
                        rec.setdefault("face_anchor_image_id", anchor_id)
                        rec.setdefault("inherit_master_face", True)
                continue

            body_prompt = (
                f"{char_name}造型变体「{sname}」单人角色定妆参考图，{sdesc}，"
                f"自然站姿，构图干净，光线方向清晰，可见手部结构完整自然。"
            )
            if style_prefix.strip():
                body_prompt = f"{style_prefix.strip()}；{body_prompt}"
            full_prompt = build_anchored_styling_image_prompt(body_prompt, has_reference_portrait=True, zh=True)
            result.append({
                "asset_id": aid,
                "image_id": image_id,
                "kind": "character",
                "reference_role": "styling_variant",
                "styling_id": sid,
                "styling_name": sname,
                "face_anchor_image_id": anchor_id,
                "inherit_master_face": True,
                "episodes": st.get("episodes") or [],
                "prompt": full_prompt,
                "negative": "换脸, 五官改变, 年龄变化, 多余手指, 多人物, 文字, 水印",
                "reference_requirements": f"自动垫图继承主脸参考 {anchor_id}，仅替换本造型服装/发型/战损状态",
            })
            existing_ids.add(image_id)

    return result


def order_prompts_master_face_first(records: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Sort Stage 9 image generation records so master face refs run before styling variants."""
    def _priority(item: Dict[str, Any]) -> Tuple[int, int]:
        role = str(item.get("reference_role") or "").lower()
        img_id = str(item.get("image_id") or "")
        if role in ("face", "face_ref", "master_face", "portrait") or img_id.endswith("__face_ref"):
            return (0, 0)
        if role == "styling_variant" or bool(item.get("inherit_master_face")) or bool(item.get("face_anchor_image_id")):
            return (2, 0)
        return (1, 0)

    indexed = list(enumerate(records))
    indexed.sort(key=lambda pair: (_priority(pair[1]), pair[0]))
    return [pair[1] for pair in indexed]


def resolve_face_anchor_path(
    item: Dict[str, Any],
    generated_by_image_id: Dict[str, Path],
    project: Path,
) -> Optional[Path]:
    """Locate the generated master face image path for a styling variant card."""
    anchor_id = str(item.get("face_anchor_image_id") or "").strip()
    if not anchor_id:
        role = str(item.get("reference_role") or "").lower()
        if role != "styling_variant" and not item.get("inherit_master_face"):
            return None
        aid = str(item.get("asset_id") or "")
        anchor_id = f"{aid}__face_ref"
    if anchor_id in generated_by_image_id and generated_by_image_id[anchor_id].is_file():
        return generated_by_image_id[anchor_id]
    from stage_layout import artifact_path
    cand = artifact_path(project, "asset_image", image_id=anchor_id)
    if cand.is_file():
        return cand
    return None
