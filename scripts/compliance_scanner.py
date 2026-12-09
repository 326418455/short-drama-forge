"""Platform safety & compliance scanner with plot-preserving physical replacements.

Provides categorized risk screening and physical-impact replacement suggestions.
Defaults to soft-gate WARNING; hits can be explicitly waived via ``approved_risks[]``
or enforced via config.
"""

from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List, Optional, Tuple


DEFAULT_HIGH_RISK_TERMS: Dict[str, List[str]] = {
    "gore_dismemberment": ["断肢", "斩首", "碎尸", "开膛破肚", "脑浆迸裂", "血肉横飞", "生吞活剥"],
    "self_harm": ["割腕自杀", "跳楼自尽", "服毒自尽", "自残割肉"],
    "nudity_explicit": ["全裸特写", "性行为特写", "情色裸露"],
    "illegal_instruction": ["制毒配方", "制造炸药步骤", "盗窃开锁教程"],
    "superstition_harmful": ["邪教献祭活人", "血祭童男童女"],
}

DEFAULT_REPLACEMENTS: Dict[str, str] = {
    "断肢": "肩臂剧烈受力扭曲、衣袖撕裂飞散，人影被气浪震飞倒地",
    "斩首": "寒光横掠而过，发冠碎裂飞出、黑影顺势轰然倒地",
    "碎尸": "重击落地炸起漫天碎石烟尘，甲片与残袍四散飞溅",
    "开膛破肚": "重刃贯入瞬间衣甲崩裂、人物踉跄后退手捂胸口单膝跪地",
    "脑浆迸裂": "头盔受重击裂纹炸开，镜头急切至震碎的地面青石",
    "血肉横飞": "拳峰接触点肌肉剧烈凹陷波纹、劲风震裂四周木屑飞溅",
    "生吞活剥": "黑影骤然俯冲笼罩画面，镜头切向惊飞的乌鸦与颤抖的灯火",
    "割腕自杀": "手腕青筋紧绷、瓷片从颤抖的指尖滑落砸碎在地面",
    "跳楼自尽": "站在天台边缘狂风吹起衣角，脚尖悬空半步、镜头急推眼神",
    "服毒自尽": "指尖发白握紧药瓶仰头饮尽，随即杯盏脱手摔碎",
    "自残割肉": "指甲深深掐进掌心、青筋暴起，隐忍咬牙逼退痛意",
    "全裸特写": "肩颈锁骨剪影逆光勾勒，薄纱与暖色柔光遮挡身体主体",
    "性行为特写": "镜头上移至摇曳的烛火与交握的指尖，保留情绪张力",
    "情色裸露": "改为暗调剪影与衣袂滑落的留白构图",
    "制毒配方": "桌面凌乱的玻璃器皿与模糊标签，镜头一闪而过不展示具体细节",
    "制造炸药步骤": "昏暗工作台上的缠线与倒计时微光，只表现紧迫氛围",
    "盗窃开锁教程": "门锁轻响一声弹开，镜头聚焦人物警觉回望的眼神",
    "邪教献祭活人": "幽暗石台上符文骤亮、黑雾翻涌，众人惊惧后退",
    "血祭童男童女": "诡异阵法亮起赤红微光、石柱震颤，压迫感笼罩全厅",
}


def merge_compliance_rules(config: Optional[Dict[str, Any]] = None) -> Tuple[Dict[str, List[str]], Dict[str, str]]:
    """Merge default risk categories/replacements with user-maintained config."""
    terms: Dict[str, List[str]] = {cat: list(words) for cat, words in DEFAULT_HIGH_RISK_TERMS.items()}
    replacements: Dict[str, str] = dict(DEFAULT_REPLACEMENTS)
    if not isinstance(config, dict):
        return terms, replacements
    extra_terms = config.get("high_risk_terms")
    if isinstance(extra_terms, dict):
        for cat, words in extra_terms.items():
            if isinstance(words, list):
                existing = terms.setdefault(str(cat), [])
                for word in words:
                    w = str(word).strip()
                    if w and w not in existing:
                        existing.append(w)
    extra_rep = config.get("replacements")
    if isinstance(extra_rep, dict):
        for term, replacement in extra_rep.items():
            t = str(term).strip()
            if t and isinstance(replacement, str) and replacement.strip():
                replacements[t] = replacement.strip()
    return terms, replacements


def _is_approved(term: str, location: str, approved_risks: Iterable[Dict[str, Any]]) -> bool:
    for item in approved_risks or []:
        if not isinstance(item, dict):
            continue
        if not item.get("approved_by") or not item.get("reason"):
            continue
        item_term = str(item.get("term") or "").strip()
        item_loc = str(item.get("location") or "").strip()
        if item_term == term and (not item_loc or item_loc == "*" or item_loc == location):
            return True
    return False


def scan_texts(
    items: Iterable[Tuple[str, str]],
    config: Optional[Dict[str, Any]] = None,
    approved_risks: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Scan (location, text) pairs and return structured compliance findings."""
    terms_by_cat, replacements = merge_compliance_rules(config)
    enforce = bool((config or {}).get("enforce", False))
    waivers = approved_risks if isinstance(approved_risks, list) else []

    findings: List[Dict[str, Any]] = []
    waived: List[Dict[str, Any]] = []

    for location, raw_text in items:
        text = str(raw_text or "")
        if not text:
            continue
        for category, words in terms_by_cat.items():
            for word in words:
                if not word:
                    continue
                if re.search(re.escape(word), text, flags=re.IGNORECASE):
                    entry = {
                        "location": location,
                        "category": category,
                        "term": word,
                        "replacement": replacements.get(word, "改为纯物理受力与情绪反应描写，避免直白违规词"),
                        "excerpt": text[:120],
                    }
                    if _is_approved(word, location, waivers):
                        entry["status"] = "waived"
                        waived.append(entry)
                    else:
                        entry["status"] = "blocked" if enforce else "warning"
                        findings.append(entry)

    status = "PASS"
    if findings:
        status = "FAIL" if enforce else "WARN"
    return {
        "status": status,
        "enforce": enforce,
        "finding_count": len(findings),
        "waived_count": len(waived),
        "findings": findings,
        "waived": waived,
        "approved_risks": waivers,
    }


def scan_script(
    script: Dict[str, Any],
    config: Optional[Dict[str, Any]] = None,
    approved_risks: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Scan all scene actions and dialogues inside a structured episode script.json."""
    ep = str(script.get("episode_id") or "EP001")
    pairs: List[Tuple[str, str]] = []
    for s_idx, scene in enumerate(script.get("scenes") or [], start=1):
        if not isinstance(scene, dict):
            continue
        scene_id = str(scene.get("scene_id") or f"{ep}-SC{s_idx:03d}")
        for field in ("summary", "action", "visual_action", "description"):
            if scene.get(field):
                pairs.append((f"{scene_id}.{field}", str(scene[field])))
        for b_idx, beat in enumerate(scene.get("beats") or [], start=1):
            if isinstance(beat, dict):
                for field in ("action", "visual", "dialogue", "text"):
                    if beat.get(field):
                        pairs.append((f"{scene_id}.beat{b_idx}.{field}", str(beat[field])))
            elif isinstance(beat, str):
                pairs.append((f"{scene_id}.beat{b_idx}", beat))
        for d_idx, line in enumerate(scene.get("dialogue") or [], start=1):
            if isinstance(line, dict) and line.get("text"):
                pairs.append((f"{scene_id}.dialogue{d_idx}", str(line["text"])))
    result = scan_texts(pairs, config=config, approved_risks=approved_risks)
    result["scope"] = "script"
    result["episode_id"] = ep
    return result


def scan_video_prompts(
    prompts: Dict[str, str],
    config: Optional[Dict[str, Any]] = None,
    approved_risks: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Scan Stage 12 video prompt texts keyed by shot label."""
    pairs = [(f"prompt:{key}", value) for key, value in sorted(prompts.items())]
    result = scan_texts(pairs, config=config, approved_risks=approved_risks)
    result["scope"] = "video_prompts"
    return result


def scan_srt_text(
    srt_text: str,
    label: str = "final.srt",
    config: Optional[Dict[str, Any]] = None,
    approved_risks: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Scan Stage 16 SRT subtitle content."""
    blocks = [b.strip() for b in re.split(r"\r?\n\r?\n", srt_text or "") if b.strip()]
    pairs: List[Tuple[str, str]] = []
    for idx, block in enumerate(blocks, start=1):
        lines = [line.strip() for line in block.splitlines() if line.strip()]
        # Skip index and timestamp lines
        cue_text = " ".join(lines[2:]) if len(lines) >= 3 else " ".join(lines)
        if cue_text:
            pairs.append((f"{label}#cue{idx}", cue_text))
    result = scan_texts(pairs, config=config, approved_risks=approved_risks)
    result["scope"] = "subtitles"
    result["file"] = label
    return result
