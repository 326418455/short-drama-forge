"""Pre-delivery C-series static machine check & autofix for H3 video prompts.

Absorbed and adapted from manju-laoli's validate_prompt.py (C-series),
sd-feed-engine/gate_check.py + autofix_feed.py, and combat-rhythm-and-load-guardrails.md
(IAU load cap, negation-failure rewriting, engineering-language cleanup, FACS checks).
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Sequence, Tuple

from director_rules import suggest_facs_rewrites


# ---------------------------------------------------------------------------
# Combat IAU (Independent Action Unit) lexicon & load cap
# ---------------------------------------------------------------------------

COMBAT_IAU_TERMS: Tuple[str, ...] = (
    "撩斩", "斩中", "劈中", "劈碎", "劈开", "挑刺", "刺中", "捅入", "横扫", "竖劈",
    "剪斩", "扫腿", "扫堂", "踢中", "踹中", "顶中", "肘击", "膝顶", "点中", "拍中",
    "砸中", "撞中", "撞碎", "扑击", "砸在", "撞在", "劈在",
    "抓住", "揪住", "扼住", "勒住", "擒住", "抓住脚踝", "抓住手腕",
    "格挡", "架住", "架开", "格开", "磕开", "硬接", "硬扛", "对撞", "交击", "兵器相击", "拳掌相交",
)

COMBAT_IAU_CATEGORIES: Dict[str, Tuple[str, ...]] = {
    "strike_limb": ("扫腿", "扫堂", "踢中", "踹中", "顶中", "肘击", "膝顶", "拍中", "砸中", "拳掌相交"),
    "blade_weapon": ("撩斩", "斩中", "劈中", "劈碎", "劈开", "挑刺", "刺中", "捅入", "横扫", "竖劈", "剪斩", "兵器相击"),
    "grapple": ("抓住", "揪住", "扼住", "勒住", "擒住", "抓住脚踝", "抓住手腕"),
    "defense": ("格挡", "架住", "架开", "格开", "磕开", "硬接", "硬扛", "对撞", "交击"),
    "collision": ("撞中", "撞碎", "扑击", "砸在", "撞在", "劈在"),
}

# Engineering / workflow terms that leak into model prompts and cause artifacts (C12)
ENGINEERING_JARGON_RE = re.compile(
    r"(?:末态继承|拼接节点|换机位|切机位|切到|切回|镜头切换|转换镜头|"
    r"J-cut|L-cut|Whip\s*Pan|Match\s*Cut|Sound\s*Bridge|视线匹配|"
    r"★?[一二三123]级冲击帧|投喂单元|状态机|【接续状态】|分段接续|A1\s*雷区|B\s*类雷区)",
    re.I,
)

# AI assistant handover chatter that must never enter prompts (Gate 4)
HANDOVER_CHATTER_RE = re.compile(
    r"(?:以下是为您生成的|以下是本镜|希望对你有帮助|如需调整请告诉我|好的，我将|下面为您输出|```(?:json|text|prompt)?)",
    re.I,
)

# Negation patterns inside positive visual prose that video models often invert ("pink elephant" problem)
# Note: Boilerplate anti-subtitle/anti-watermark guards required by H3 contract are explicitly whitelisted!
NEGATION_PATTERNS: Tuple[Tuple[re.Pattern, str], ...] = (
    (re.compile(r"不要笑|没有笑|不要微笑|别笑"), "神情冷峻紧绷、嘴角平直抿紧"),
    (re.compile(r"不要哭|没有哭"), "强忍眼眶泛红、下巴微顶绷紧"),
    (re.compile(r"不要动|不要晃动|不要乱动|没有移动"), "保持稳固静止站姿"),
    (re.compile(r"没有杂物|不要杂物"), "台面整洁空旷"),
    (re.compile(r"没有路人|没有行人|不要路人|不要其他人出现"), "空旷无人的背景街道"),
    (re.compile(r"不要模糊|没有模糊"), "焦点清晰锐利"),
    (re.compile(r"不要穿帮|避免穿帮"), ""),
    (re.compile(r"不要慢动作|禁止慢动作"), "保持凌厉实速连贯动作"),
)

# Whitelisted H3 anti-subtitle / single-speaker negative guards (required by production_contracts)
WHITELISTED_NEGATION_SNIPPETS = (
    "no subtitles", "no captions", "no on-screen text", "no watermark",
    "不得出现任何字幕", "没有字幕", "没有第二个人", "没有其他人说话",
    "无文字", "无水印", "无遮挡", "嘴部无遮挡", "不出现字幕",
)

# Aspect ratio orientation conflict hints (C6b)
LANDSCAPE_ONLY_TERMS = ("三分线左右站位", "横向大跨度位移", "宽银幕左右对峙")
PORTRAIT_ONLY_TERMS = ("垂直安全区", "上下叠压构图", "竖屏纵向留白")

# Dialogue voice-quality terms accidentally placed inside pure visual prose (C16)
AUDIO_LEAK_IN_VISUAL_TERMS = ("声音嘶哑", "音色低沉", "语速极快", "音量陡增", "磁性嗓音")

# Speed-phase signals for combat intra-shot rhythm (C22b)
COMBAT_SPEED_PHASES = {
    "windup": ("蓄势", "沉肩", "拧腰", "踏步", "收肘", "起势", "拉满"),
    "burst": ("骤然", "暴起", "猛然", "疾斩", "瞬发", "爆发", "闪身", "突进"),
    "impact": ("震屏", "火星", "碎屑", "气浪", "闷响", "倒飞", "顿帧", "崩裂", "溅射"),
    "recovery": ("落稳", "收刃", "滑退", "喘息", "稳住重心", "卸力"),
}


def iau_cap_for_duration(duration_seconds: float) -> int:
    """Return manju-laoli's empirical IAU cap for a shot duration."""
    d = float(duration_seconds or 0.0)
    if d <= 2.5:
        return 2
    if d <= 3.5:
        return 2
    if d <= 5.5:
        return 3
    return 4 + max(0, int((d - 6.0) // 3.0))


def analyze_combat_iau(text: str, duration_seconds: float) -> Dict[str, Any]:
    """Count deduplicated combat IAU terms, action-category diversity, and speed phases."""
    src = str(text or "")
    matched = [term for term in COMBAT_IAU_TERMS if term in src]
    # Deduplicate overlapping synonyms by keeping unique matched terms
    unique_terms = list(dict.fromkeys(matched))
    categories_hit = [
        cat for cat, terms in COMBAT_IAU_CATEGORIES.items()
        if any(t in src for t in terms)
    ]
    phases_hit = [
        phase for phase, terms in COMBAT_SPEED_PHASES.items()
        if any(t in src for t in terms)
    ]
    cap = iau_cap_for_duration(duration_seconds)
    overloaded = len(unique_terms) > cap
    multi_task = len(categories_hit) >= 3
    return {
        "iau_count": len(unique_terms),
        "iau_cap": cap,
        "matched_terms": unique_terms,
        "categories_hit": categories_hit,
        "speed_phases_hit": phases_hit,
        "overloaded": overloaded,
        "multi_task": multi_task,
    }


def _strip_whitelisted_guards(text: str) -> str:
    cleaned = text
    for snippet in WHITELISTED_NEGATION_SNIPPETS:
        cleaned = re.sub(re.escape(snippet), " ", cleaned, flags=re.I)
    return cleaned


def rewrite_negations_and_jargon(prompt: str) -> Tuple[str, List[str]]:
    """Safely rewrite negation-failure phrases & clean AI chatter / engineering tags.

    Preserves mandatory H3 contract lines (No subtitles..., integrated_multimodal_description:,
    <Picture 1>, etc.) untouched.
    """
    text = str(prompt or "")
    fixes: List[str] = []

    # 1. Strip AI handover chatter / stray markdown code fences
    new_text = HANDOVER_CHATTER_RE.sub("", text)
    if new_text != text:
        fixes.append("已清除提示词中残留的 AI 交接话术或多余代码围栏")
        text = new_text

    # 2. Rewrite known negation-failure expressions in visual description
    for pat, replacement in NEGATION_PATTERNS:
        if pat.search(text):
            before = text
            text = pat.sub(replacement, text)
            if text != before:
                fixes.append(f"否定词失效改写：{pat.pattern} -> '{replacement or '(已移除)'}'")

    # 3. Clean engineering workflow tags that H3 cannot render
    eng_replacements = (
        (re.compile(r"★?三级冲击帧(?:\s*\+\s*3帧白闪)?"), "强震屏伴随冲击波环炸开与短暂强光闪"),
        (re.compile(r"★?二级冲击帧"), "明显震屏与碎屑冲击波飞散"),
        (re.compile(r"★?一级冲击帧"), "瞬间硬直与局部火花轻震"),
        (re.compile(r"【接续状态】[^\n]*"), ""),
    )
    for pat, rep in eng_replacements:
        if pat.search(text):
            text = pat.sub(rep, text)
            fixes.append(f"已将工程标记转译为画面物理描述（{pat.pattern}）")

    # Collapse redundant blank lines
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    return text, fixes


def check_prompt_static(
    prompt_text: str,
    shot: Optional[Dict[str, Any]] = None,
    *,
    aspect_ratio: str = "9:16",
    fps: float = 24.0,
    route: Optional[str] = None,
    director_style: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Run C-series pre-delivery static machine checks on a single H3 video prompt.

    Returns ``{status: PASS|WARN|FAIL, errors: [...], warnings: [...], iau: {...}, facs_suggestions: [...]}``.
    """
    text = str(prompt_text or "")
    shot_obj = shot if isinstance(shot, dict) else {}
    sid = str(shot_obj.get("shot_id") or shot_obj.get("id") or "SHOT")
    dur = float(shot_obj.get("duration") or shot_obj.get("expected_duration") or 0.0)
    eff_route = str(route or shot_obj.get("route") or "ref2va").lower()
    is_action = (
        str(shot_obj.get("shot_category") or "").lower() == "action_combat"
        or bool(shot_obj.get("needs_whitemodel_proxy"))
    )

    errors: List[Dict[str, Any]] = []
    warnings: List[Dict[str, Any]] = []

    # C01: H3 duration & frame physical guard (<= 362 frames, NEVER 481)
    if dur > 0:
        frames = int(round(dur * float(fps or 24.0)))
        if frames == 481:
            errors.append({"code": "C01_H3_DEADLOCK_481", "shot_id": sid, "message": "严禁提交 481 帧（触发 H3 48W 自旋死锁）"})
        elif frames > 362:
            errors.append({"code": "C01_H3_FRAME_OVERFLOW", "shot_id": sid, "message": f"镜长 {dur:.2f}s（{frames} 帧）超过 H3 单段 362 帧硬上限"})
        elif dur > 6.5 and not is_action and shot_obj.get("dialogue"):
            warnings.append({"code": "C10_SINGLE_SHOT_LONG", "shot_id": sid, "message": f"对白单镜 {dur:.1f}s > 6.5s，存在站桩念稿风险"})

    # C04: Prompt character length budget
    if len(text) > 3600:
        warnings.append({"code": "C04_PROMPT_TOO_LONG", "shot_id": sid, "message": f"单镜提示词 {len(text)} 字符过长（建议 ≤3000），易稀释模型注意力"})
    elif len(text.strip()) < 30:
        errors.append({"code": "C04_PROMPT_TOO_SHORT", "shot_id": sid, "message": "单镜提示词过短（<30 字符），缺少有效视觉/声景指令"})

    # C05: H3 multimodal anchor & slot checks
    if eff_route == "ref2va" and "<Picture 1>" not in text:
        errors.append({"code": "C05_MISSING_PICTURE_ANCHOR", "shot_id": sid, "message": "ref2va 提示词缺少 <Picture 1> 主体参考锚点"})
    if eff_route == "ref2va" and isinstance(shot_obj.get("ref_images"), list) and len(shot_obj["ref_images"]) >= 2 and "<Picture 2>" not in text:
        warnings.append({"code": "C05B_MISSING_SCENE_PICTURE_ANCHOR", "shot_id": sid, "message": "本镜已绑定 ≥2 张参考图但提示词未显式引用 <Picture 2> 锁定实景背景，易退化为纯灰棚拍背景"})
    if re.search(r"<Audio\s*\d+>", text) and not shot_obj.get("ref_audios"):
        errors.append({"code": "C05_DANGLING_AUDIO_REF", "shot_id": sid, "message": "提示词含 <Audio N> 但本镜未绑定参考音频 ref_audios"})
    refs = shot_obj.get("ref_images") or shot_obj.get("refs") or []
    if isinstance(refs, list) and len(refs) > 9:
        errors.append({"code": "C05_REF_SLOT_OVERFLOW", "shot_id": sid, "message": f"单镜参考图 {len(refs)} 张超过 H3 上限 9 张"})

    # C06b: Aspect ratio orientation conflict
    ar = str(aspect_ratio or "9:16").strip()
    if ar == "9:16":
        hits = [t for t in LANDSCAPE_ONLY_TERMS if t in text]
        if hits:
            warnings.append({"code": "C06B_ASPECT_MISMATCH", "shot_id": sid, "message": f"9:16 竖屏提示词出现横屏构图词 {hits}"})
    elif ar in ("16:9", "21:9"):
        hits = [t for t in PORTRAIT_ONLY_TERMS if t in text]
        if hits:
            warnings.append({"code": "C06B_ASPECT_MISMATCH", "shot_id": sid, "message": f"{ar} 横屏提示词出现竖屏构图词 {hits}"})

    # C11 / C12: Engineering jargon, internal cut words & handover chatter
    eng_hits = sorted(set(ENGINEERING_JARGON_RE.findall(text)))
    if eng_hits:
        # Internal cut words are hard FAIL for H3 single-clip contract
        cut_hits = [h for h in eng_hits if any(k in h for k in ("切到", "切回", "切机位", "镜头切换", "转换镜头", "【接续状态】"))]
        if cut_hits:
            errors.append({"code": "C12_INTERNAL_CUT_OR_STALE_TAG", "shot_id": sid, "message": f"提示词含禁用的段内切镜/废止栏目词：{cut_hits}"})
        other_eng = [h for h in eng_hits if h not in cut_hits]
        if other_eng:
            warnings.append({"code": "C12_ENGINEERING_JARGON", "shot_id": sid, "message": f"提示词残留剪辑/工程术语 {other_eng}，应转译为画面物理表现"})

    if HANDOVER_CHATTER_RE.search(text):
        errors.append({"code": "C04_AI_HANDOVER_CHATTER", "shot_id": sid, "message": "提示词含 AI 交接话术或未剥离的代码围栏"})

    # C12b: Negation-failure detection outside whitelisted H3 guard phrases
    stripped = _strip_whitelisted_guards(text)
    neg_hits = [pat.pattern for pat, _ in NEGATION_PATTERNS if pat.search(stripped)]
    if neg_hits:
        warnings.append({
            "code": "C12B_NEGATION_FAILURE_RISK",
            "shot_id": sid,
            "patterns": neg_hits,
            "message": f"正向画面描写出现易失效否定词（{len(neg_hits)} 处），建议改写为正向视觉状态描述",
        })

    # C16: Sound words misplaced in visual section
    vis_section = text.split("overall_soundscape:")[0] if "overall_soundscape:" in text else text
    audio_leaks = [w for w in AUDIO_LEAK_IN_VISUAL_TERMS if w in vis_section]
    if audio_leaks:
        warnings.append({"code": "C16_AUDIO_IN_VISUAL", "shot_id": sid, "message": f"画面段混入声音属性词 {audio_leaks}，应移至 overall_soundscape"})

    # C22a/b: Combat IAU load guardrail & speed phases
    iau = analyze_combat_iau(text, dur if dur > 0 else 4.0)
    if is_action or iau["iau_count"] >= 2:
        if iau["overloaded"]:
            warnings.append({
                "code": "C22A_COMBAT_IAU_OVERLOAD",
                "shot_id": sid,
                "iau_count": iau["iau_count"],
                "iau_cap": iau["iau_cap"],
                "message": f"打戏动作负载过载：{dur:.1f}s 含 {iau['iau_count']} 个独立动作单元 > 上限 {iau['iau_cap']}（{iau['matched_terms']}），易导致后半段动作坍塌",
            })
        if iau["multi_task"]:
            warnings.append({
                "code": "C22A_COMBAT_MULTI_TASK",
                "shot_id": sid,
                "categories": iau["categories_hit"],
                "message": f"单镜混杂 {len(iau['categories_hit'])} 类打击任务（{iau['categories_hit']}），违反一镜一主任务原则",
            })
        if is_action and len(iau["speed_phases_hit"]) < 2:
            warnings.append({
                "code": "C22B_COMBAT_UNIFORM_SPEED",
                "shot_id": sid,
                "phases": iau["speed_phases_hit"],
                "message": "动作镜缺少镜内速度层次（建议至少含蓄势/爆发/命中反馈中的两拍，避免匀速撞击）",
            })

    # C23: Director style targeted-ban check (if preset attached)
    if isinstance(director_style, dict):
        bans_str = str((director_style.get("slots") or {}).get("targeted_bans") or "")
        for token in re.findall(r"禁([^、·，,\s]{2,8})", bans_str):
            if token in stripped:
                warnings.append({
                    "code": "C23_DIRECTOR_STYLE_BAN_HIT",
                    "shot_id": sid,
                    "message": f"提示词命中导演风格 '{director_style.get('name')}' 针对性禁项：'{token}'",
                })

    # C24: Vague emotion words -> FACS AU visual suggestions
    facs_suggestions = suggest_facs_rewrites(vis_section)
    if facs_suggestions:
        warnings.append({
            "code": "C24_VAGUE_EMOTION_USE_FACS",
            "shot_id": sid,
            "suggestions": facs_suggestions,
            "message": f"画面段含抽象情绪词 {[s['vague'] for s in facs_suggestions]}，建议改用 FACS AU 可见肌肉形态描写",
        })

    status = "FAIL" if errors else ("WARN" if warnings else "PASS")
    return {
        "shot_id": sid,
        "status": status,
        "error_count": len(errors),
        "warning_count": len(warnings),
        "errors": errors,
        "warnings": warnings,
        "iau": iau,
        "facs_suggestions": facs_suggestions,
    }


def check_prompts_batch(
    prompts: Sequence[Dict[str, Any]],
    shots_by_key: Optional[Dict[Tuple[str, str], Dict[str, Any]]] = None,
    *,
    aspect_ratio: str = "9:16",
    fps: float = 24.0,
    director_style: Optional[Dict[str, Any]] = None,
    autofix: bool = False,
) -> Dict[str, Any]:
    """Run C-series static checks across all compiled prompts (with optional safe autofix)."""
    shot_lookup = shots_by_key or {}
    items: List[Dict[str, Any]] = []
    all_errors: List[Dict[str, Any]] = []
    all_warnings: List[Dict[str, Any]] = []
    applied_fixes: List[Dict[str, Any]] = []

    for rec in prompts or []:
        if not isinstance(rec, dict):
            continue
        ep = str(rec.get("episode_id") or "EP001")
        sid = str(rec.get("shot_id") or "S001")
        shot = shot_lookup.get((ep, sid)) or shot_lookup.get(("", sid)) or {
            "shot_id": sid,
            "duration": rec.get("expected_duration"),
            "route": rec.get("route"),
            "refs": rec.get("refs"),
        }
        prompt_text = str(rec.get("prompt") or "")
        if autofix and prompt_text:
            fixed_text, fixes = rewrite_negations_and_jargon(prompt_text)
            if fixes:
                rec["prompt"] = fixed_text
                prompt_text = fixed_text
                applied_fixes.append({"episode_id": ep, "shot_id": sid, "fixes": fixes})
        res = check_prompt_static(
            prompt_text,
            shot,
            aspect_ratio=aspect_ratio,
            fps=fps,
            route=rec.get("route"),
            director_style=director_style,
        )
        res["episode_id"] = ep
        items.append(res)
        all_errors.extend(res["errors"])
        all_warnings.extend(res["warnings"])

    status = "FAIL" if all_errors else ("WARN" if all_warnings else "PASS")
    return {
        "status": status,
        "checked_count": len(items),
        "error_count": len(all_errors),
        "warning_count": len(all_warnings),
        "autofix_applied_count": len(applied_fixes),
        "autofixes": applied_fixes,
        "errors": all_errors,
        "warnings": all_warnings,
        "items": items,
    }
