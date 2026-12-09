"""Soft-gate screenplay & storyboard lint (12 H3-compatible visual/pacing rules + dialogue AI-smell).

All findings are strictly WARNING (non-blocking soft gate) to guide revision and
independent review without causing false-positive hard stops in --auto runs.
"""

from __future__ import annotations

import re
from collections import Counter
from typing import Any, Dict, List, Optional, Sequence


# Formal written-Chinese connectors that signal stiff "AI-smell" dialogue
WRITTEN_STIFF_WORDS = (
    "因此", "然而", "尽管如此", "总而言之", "值得注意的是",
    "不仅如此", "与此同时", "综上所述", "毫无疑问", "事实上", "归根结底",
)
COLLOQUIAL_PARTICLES = ("啊", "呀", "呢", "吧", "嘛", "呗", "哦", "哈", "哼", "呵", "哎", "喂", "嗯", "罢", "哇", "喽")
PAUSE_PUNCT = re.compile(r"[，。！？、；：…—,.!?;:\s]")

LIGHT_KEYWORDS = ("光", "逆光", "侧光", "顶光", "日光", "月光", "灯光", "暖光", "冷光", "阴影", "lighting", "light", "backlight", "rim light", "sunlight", "shadow")
BG_KEYWORDS = ("背景", "墙", "窗", "门", "街", "屋", "室", "林", "山", "桌", "椅", "雨", "雾", "background", "wall", "window", "room", "street", "corridor", "courtyard", "rain")
DEPTH_KEYWORDS = ("前景", "中景", "后景", "虚焦", "景深", "foreground", "midground", "background", "bokeh", "shallow depth", "out of focus")
LOWER_BODY_WORDS = ("双脚", "脚踝", "脚步", "膝盖", "全身走动", "奔跑全景", "feet", "ankles", "full body")
FORBIDDEN_COMP_HINTS = ("正面居中", "绝对对称", "完全背影", "dead center", "symmetrical front")


def _camera_family(move: str) -> str:
    text = str(move or "").strip().lower()
    if not text or any(k in text for k in ("固定", "static", "locked", "still", "静止")):
        return "static"
    if any(k in text for k in ("推", "拉", "push", "pull", "dolly", "zoom")):
        return "dolly"
    if any(k in text for k in ("摇", "pan", "tilt")):
        return "pan_tilt"
    if any(k in text for k in ("跟", "移", "track", "truck", "orbit", "环绕", "手持", "handheld")):
        return "track"
    return text.split()[0]


def validate_premise_gates(premise: Dict[str, Any]) -> Dict[str, Any]:
    """Validate Stage 5 premise.json against the 5-stage screenplay gate formula."""
    warnings: List[Dict[str, str]] = []
    if not isinstance(premise, dict):
        return {"status": "WARN", "warnings": [{"code": "P00_MISSING_PREMISE", "message": "缺少 story/premise.json 前提门控文件"}]}

    required_formula = {
        "protagonist": "主角核心身份与初始状态",
        "desire": "主角明确欲望/目标",
        "obstacle": "核心阻碍/反派压力",
        "fatal_cost": "失败的致命代价",
        "hook_type": "开场 3 秒黄金钩子类型",
        "act_ratio": "单集三幕比例（建议 30/50/20）",
        "cliffhanger": "集尾卡点/悬念钩子",
    }
    for key, desc in required_formula.items():
        val = premise.get(key)
        if not val or (isinstance(val, str) and not val.strip()):
            warnings.append({"code": f"P_MISSING_{key.upper()}", "message": f"前提门控缺少 '{key}'（{desc}）"})

    p30 = str(premise.get("premise_30") or "").strip()
    if p30 and len(p30) > 80:
        warnings.append({"code": "P_PREMISE_TOO_LONG", "message": f"一句话前提过长（{len(p30)} 字），建议压缩至 30–60 字直击冲突"})

    return {
        "status": "WARN" if warnings else "PASS",
        "warning_count": len(warnings),
        "warnings": warnings,
    }


def lint_dialogue_naturalness(script: Dict[str, Any]) -> Dict[str, Any]:
    """Check dialogue lines for AI-smell mechanical fingerprints (all WARN)."""
    warnings: List[Dict[str, Any]] = []
    catchphrase_counter: Counter = Counter()
    all_lines: List[Dict[str, Any]] = []

    for s_idx, scene in enumerate(script.get("scenes") or [], start=1):
        if not isinstance(scene, dict):
            continue
        sid = str(scene.get("scene_id") or f"SC{s_idx:03d}")
        for d_idx, line in enumerate(scene.get("dialogue") or [], start=1):
            if isinstance(line, dict) and line.get("text"):
                all_lines.append({
                    "loc": f"{sid}.dialogue{d_idx}",
                    "speaker": str(line.get("speaker") or line.get("character") or ""),
                    "text": str(line["text"]).strip(),
                })

    for item in all_lines:
        text = item["text"]
        loc = item["loc"]
        # 1. Written stiff connectors
        hits = [w for w in WRITTEN_STIFF_WORDS if w in text]
        if hits:
            warnings.append({
                "code": "D01_WRITTEN_STIFF",
                "location": loc,
                "message": f"台词含书面虚词 {hits}，建议改为带情绪与动作潜台词的口语表达",
                "excerpt": text[:60],
            })
        # 2. >=20 chars without pause punctuation
        longest_run = max((len(seg) for seg in PAUSE_PUNCT.split(text) if seg), default=0)
        if longest_run >= 20:
            warnings.append({
                "code": "D02_NO_BREATH_PAUSE",
                "location": loc,
                "message": f"连续 {longest_run} 字无停顿标点（≥20 字），朗读缺气口且易显 AI 朗诵腔",
                "excerpt": text[:60],
            })
        # 3. >=40 chars without colloquial particles
        if len(text) >= 40 and not any(p in text for p in COLLOQUIAL_PARTICLES):
            warnings.append({
                "code": "D03_LONG_MONOTONE",
                "location": loc,
                "message": f"长台词（{len(text)} 字）缺少口语语气词或短句断奏，建议拆句增强对峙感",
                "excerpt": text[:60],
            })
        # 4. Collect short repeated catchphrases (2-4 char chunks)
        for seg in PAUSE_PUNCT.split(text):
            seg = seg.strip()
            if 2 <= len(seg) <= 5:
                catchphrase_counter[seg] += 1

    for phrase, count in catchphrase_counter.items():
        if count > 3:
            warnings.append({
                "code": "D04_REPEATED_CATCHPHRASE",
                "location": str(script.get("episode_id") or "episode"),
                "message": f"短句/口头禅「{phrase}」单集出现 {count} 次（>3 次），疑似模板重复",
            })

    return {
        "status": "WARN" if warnings else "PASS",
        "line_count": len(all_lines),
        "warning_count": len(warnings),
        "warnings": warnings,
    }


def lint_storyboard(
    show: Dict[str, Any],
    script: Optional[Dict[str, Any]] = None,
    director_decision: Optional[Dict[str, Any]] = None,
    benchmark_card: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Run the 12+ H3-compatible visual/pacing/combat/benchmark soft-gate lint rules (all WARN)."""
    warnings: List[Dict[str, Any]] = []
    shots = [s for s in (show.get("shots") or []) if isinstance(s, dict)]
    if not shots:
        return {"status": "PASS", "shot_count": 0, "warning_count": 0, "warnings": []}

    ep = str(show.get("episode_id") or "EP001")
    unlocked_zones = set()
    if isinstance(director_decision, dict):
        for z in director_decision.get("unlocked_forbidden_zones") or []:
            if isinstance(z, dict) and z.get("shot_id"):
                unlocked_zones.add(str(z["shot_id"]))

    durations: List[float] = []
    camera_families: List[str] = []
    dialogue_chars = 0
    dialogue_duration = 0.0
    dialogue_turns = 0
    static_count = 0

    prev_speaker: Optional[str] = None
    consecutive_same_speaker = 0

    for shot in shots:
        sid = str(shot.get("shot_id") or shot.get("id") or "SHOT")
        dur = float(shot.get("duration") or 0.0)
        durations.append(dur)
        shot_size = str(shot.get("shot_size") or shot.get("framing") or "").lower()
        cam_move = str(shot.get("camera_move") or "")
        cam_fam = _camera_family(cam_move)
        camera_families.append(cam_fam)
        if cam_fam == "static":
            static_count += 1

        visual_text = " ".join(str(shot.get(k) or "") for k in ("visual", "primary_action", "prompt", "description", "lighting", "background"))
        dialogue_lines = [d for d in (shot.get("dialogue") or []) if isinstance(d, dict) and str(d.get("text") or "").strip()]
        is_action = str(shot.get("shot_category") or "").lower() == "action_combat"

        # L01: Dialogue / drama single shot > 6s
        if dialogue_lines and not is_action and dur > 6.0:
            warnings.append({"code": "L01_LONG_DIALOGUE_SHOT", "shot_id": sid, "message": f"对白/文戏单镜时长 {dur:.1f}s > 6s，易显拖沓"})

        # Collect dialogue metrics & L05 speaker monopoly
        if dialogue_lines:
            dialogue_turns += len(dialogue_lines)
            dialogue_duration += dur
            for dl in dialogue_lines:
                dialogue_chars += len(re.sub(r"\s+", "", str(dl.get("text") or "")))
            cur_speaker = str(dialogue_lines[0].get("speaker") or dialogue_lines[0].get("character") or "")
            if cur_speaker and cur_speaker == prev_speaker:
                consecutive_same_speaker += 1
                if consecutive_same_speaker >= 2:
                    warnings.append({
                        "code": "L05_SPEAKER_MONOPOLY",
                        "shot_id": sid,
                        "message": f"说话人 '{cur_speaker}' 连续 {consecutive_same_speaker + 1} 镜独占开口，建议穿插反应/反打镜",
                    })
            else:
                prev_speaker = cur_speaker
                consecutive_same_speaker = 0
        else:
            prev_speaker = None
            consecutive_same_speaker = 0

        # L06: Framing vs body part mismatch
        is_cu = any(k in shot_size for k in ("特写", "close-up", "closeup", "cu", "ecu"))
        if is_cu and any(w in visual_text.lower() for w in LOWER_BODY_WORDS):
            warnings.append({"code": "L06_FRAMING_BODY_MISMATCH", "shot_id": sid, "message": f"景别 '{shot_size}' 为特写却描述了下肢/全身动作，景别与动作冲突"})

        # L09: Missing background or lighting direction
        if visual_text.strip():
            vlow = visual_text.lower()
            has_bg = any(k in vlow for k in BG_KEYWORDS)
            has_light = any(k in vlow for k in LIGHT_KEYWORDS)
            if not has_bg or not has_light:
                missing_parts = ([] if has_bg else ["背景环境"]) + ([] if has_light else ["光线方向"])
                warnings.append({
                    "code": "L09_MISSING_BG_OR_LIGHT",
                    "shot_id": sid,
                    "message": f"画面描述缺少 {'/'.join(missing_parts)}，易导致 H3 背景漂移或光位跳变",
                })

        # L10: Multi-character shot missing depth/foreground layering
        chars = shot.get("characters") or []
        if isinstance(chars, list) and len(chars) >= 2:
            if not any(k in visual_text.lower() for k in DEPTH_KEYWORDS):
                warnings.append({
                    "code": "L10_MULTI_CHAR_NO_DEPTH",
                    "shot_id": sid,
                    "message": f"多人物镜头（{len(chars)} 人）未标明前景/中景/后景或虚焦层次，易拍成站桩排排坐",
                })

        # L11: Action shot event density (< 5 events per 5s unit)
        if is_action:
            events = shot.get("action_events") or []
            expected_min = max(3, int(round((dur / 5.0) * 5))) if dur >= 4.0 else 1
            if isinstance(events, list) and len(events) < expected_min:
                warnings.append({
                    "code": "L11_ACTION_EVENT_SPARSE",
                    "shot_id": sid,
                    "message": f"动作镜 {dur:.1f}s 仅编排 {len(events)} 个动作事件（建议 ≥{expected_min} 个），H3 易填补慢放/对峙",
                })

        # L12: Forbidden composition hint without explicit whitelist unlock
        if any(h in visual_text.lower() for h in FORBIDDEN_COMP_HINTS) and sid not in unlocked_zones:
            warnings.append({
                "code": "L12_FORBIDDEN_COMPOSITION_UNMARKED",
                "shot_id": sid,
                "message": "命中构图雷区提示词（正面居中/纯背影等）且未在导演决策表中标注白名单解锁理由",
            })

    # L02: Monotonous shot duration (>=4 shots and >=70% identical rounded seconds)
    if len(durations) >= 4:
        rounded = [round(d) for d in durations]
        most_common_dur, count = Counter(rounded).most_common(1)[0]
        if count / len(rounded) >= 0.70:
            warnings.append({
                "code": "L02_MONOTONOUS_DURATION",
                "shot_id": ep,
                "message": f"镜长高度雷同：{count}/{len(rounded)} 镜均为 ~{most_common_dur}s（≥70%），缺乏长短呼吸节奏",
            })

    # L03 & L04: Dialogue density (< 2 chars/sec) & turns (< 6 turns / 15s)
    if dialogue_duration >= 10.0:
        density = dialogue_chars / dialogue_duration
        if density < 2.0:
            warnings.append({
                "code": "L03_LOW_DIALOGUE_DENSITY",
                "shot_id": ep,
                "message": f"对话段台词密度 {density:.2f} 字/秒 < 2.0 字/秒，短剧信息节奏偏慢",
            })
        turns_per_15s = dialogue_turns * (15.0 / dialogue_duration)
        if turns_per_15s < 6.0:
            warnings.append({
                "code": "L04_SPARSE_TURNS",
                "shot_id": ep,
                "message": f"对话段开口频次 {turns_per_15s:.1f} 次/15s < 6 次/15s，来回拉扯偏弱",
            })

    # L07: Static camera overuse (>10% or 3 consecutive)
    if len(shots) >= 4 and (static_count / len(shots)) > 0.10:
        warnings.append({
            "code": "L07_STATIC_CAMERA_OVERUSE",
            "shot_id": ep,
            "message": f"固定镜头占比 {static_count}/{len(shots)}（{static_count * 100 // len(shots)}% > 10%），画面易显静态PPT感",
        })
    for idx in range(len(camera_families) - 2):
        window = camera_families[idx:idx + 3]
        if window[0] == window[1] == window[2]:
            code = "L07_STATIC_CAMERA_OVERUSE" if window[0] == "static" else "L08_REPEATED_CAMERA_FAMILY"
            msg = (
                f"连续 3 镜均为固定机位（{shots[idx].get('shot_id')}–{shots[idx + 2].get('shot_id')}）"
                if window[0] == "static"
                else f"连续 3 镜同运镜族 '{window[0]}'（{shots[idx].get('shot_id')}–{shots[idx + 2].get('shot_id')}）"
            )
            warnings.append({"code": code, "shot_id": str(shots[idx + 2].get("shot_id") or ep), "message": msg})

    # L13: Compare episode pacing against 00-benchmark pacing_anchors when available
    if isinstance(benchmark_card, dict) and durations:
        anchors = benchmark_card.get("pacing_anchors") or benchmark_card.get("metrics") or {}
        target_avg = anchors.get("target_avg_shot_seconds") or anchors.get("avg_shot_seconds")
        tol = float(anchors.get("avg_shot_tolerance_ratio") or 0.35)
        if target_avg and float(target_avg) > 0:
            actual_avg = sum(durations) / len(durations)
            drift = abs(actual_avg - float(target_avg)) / float(target_avg)
            if drift > tol:
                warnings.append({
                    "code": "L13_BENCHMARK_PACING_DRIFT",
                    "shot_id": ep,
                    "actual_avg_shot_seconds": round(actual_avg, 2),
                    "target_avg_shot_seconds": float(target_avg),
                    "message": (
                        f"本集平均镜长 {actual_avg:.2f}s 偏离对标拉片锚点 {float(target_avg):.2f}s "
                        f"达 {int(drift * 100)}%（容差 {int(tol * 100)}%），建议按对标节奏调整剪辑密疏"
                    ),
                })

    # L14 & L15: Combat IAU overload & vague emotion FACS hints on shot visuals
    try:
        from prompt_static_check import analyze_combat_iau
        from director_rules import suggest_facs_rewrites
        for shot in shots:
            sid = str(shot.get("shot_id") or shot.get("id") or "SHOT")
            dur = float(shot.get("duration") or 0.0)
            vtxt = " ".join(str(shot.get(k) or "") for k in ("visual", "primary_action", "prompt", "description"))
            if str(shot.get("shot_category") or "").lower() == "action_combat":
                iau = analyze_combat_iau(vtxt, dur if dur > 0 else 4.0)
                if iau["overloaded"]:
                    warnings.append({
                        "code": "L14_COMBAT_IAU_OVERLOAD",
                        "shot_id": sid,
                        "message": f"打戏分镜 {dur:.1f}s 含 {iau['iau_count']} 个 IAU 动作单元 > 上限 {iau['iau_cap']}，易导致动作坍塌",
                    })
            facs_hits = suggest_facs_rewrites(vtxt)
            if facs_hits:
                warnings.append({
                    "code": "L15_VAGUE_EMOTION_FACS",
                    "shot_id": sid,
                    "message": f"分镜含空泛情绪词 {[h['vague'] for h in facs_hits]}，建议改为 FACS AU 肌肉形态描写",
                })
            # L17: Overly terse/stub primary_action that causes H3 to hallucinate unrelated actions
            pa = str(shot.get("primary_action") or "").strip()
            if pa and len(pa) < 6:
                warnings.append({
                    "code": "L17_VAGUE_ACTION_STUB",
                    "shot_id": sid,
                    "message": f"primary_action 过于简略（'{pa}' < 6字），易导致视频模型脑补与台词脱节的动作，请写清具体物理动作",
                })
    except Exception:
        pass

    # L16: Scene missing establishing / master shot for spatial geography
    by_scene: Dict[str, List[Dict[str, Any]]] = {}
    for shot in shots:
        sc_id = str(shot.get("scene_id") or "")
        if sc_id:
            by_scene.setdefault(sc_id, []).append(shot)
    for sc_id, sc_shots in by_scene.items():
        if len(sc_shots) >= 3:
            has_est = any(
                str((s.get("edit") or {}).get("role") or "").lower() == "master"
                or any(k in str(s.get("shot_size") or "").lower() for k in ("wide", "full", "master", "全景", "远景"))
                for s in sc_shots
            )
            if not has_est:
                warnings.append({
                    "code": "L16_MISSING_ESTABLISHING_SHOT",
                    "shot_id": sc_id,
                    "message": f"场次 {sc_id}（共 {len(sc_shots)} 镜）缺少全景/建立镜（master），人物切镜易产生空间割裂感",
                })

    dialogue_report = lint_dialogue_naturalness(script) if isinstance(script, dict) else None
    return {
        "status": "WARN" if (warnings or (dialogue_report and dialogue_report["warning_count"])) else "PASS",
        "episode_id": ep,
        "shot_count": len(shots),
        "warning_count": len(warnings),
        "warnings": warnings,
        "dialogue_lint": dialogue_report,
    }
