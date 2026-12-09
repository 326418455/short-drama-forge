"""Write one director's screenplay at a time with the pipeline's text-model callback."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any, Callable

from pipeline_io import StageBlocked, atomic_write_text, read_json, write_json
from stage_layout import artifact_path, artifact_rel


STATE_TABLES = ("knowledge", "relationships", "props", "appearance")
READ_WINDOW = 14000
READ_SOURCE = """[本集原文回读] 为本集逐段回读所附完整原文。只选与集纲有关的因果、角色知情边界、动作/道具状态和能保留的短对白，
保留章节及片段标签。若与本集无关也请说明。返回 {"evidence":"简明的本集取材依据"}，1000字以内。"""
MERGE_SOURCE = """[本集证据归并] 根据本集任务，合并各段带来源编号的阅读笔记；保住因果、动作、台词及其出处。
返回 {"evidence":"用于逐集写作的合并依据"}，1000字以内。"""
WRITE = """[逐集写作] 只写本集导演视听本。依项目画幅、语言、时代、题材与时长，把本集来源和集纲转译成观众能看懂的戏。
从观众已经见过的前情兑现开场回钩；集尾呈现集纲约定的抉择、悬念或结局。原著事实、改编和新增过渡分清。
若集纲 content_origin=original_expansion，只能沿用原著人物、世界规则、时代与因果写新的可拍冲突，不得把原创情节冒充原著事实，也不得改写既有结局；source_adaptation 则每个关键事实都要能在来源章找到依据。
使用制作圣经的人名、声线、道具和衣着，并从期初状态续写。物理子空间改变即换场，GEO 标地标/距离/轴线/主光。
动作和听者的预反应外化内心，关键伏笔必须可见/可听。写出环境底声、关键物理音效，配乐留给整集后期。
中文对白一律采用现代口语化表达，像当下短视频观众在现场脱口而出的真实交流，不像朗读小说、念古文或解释剧情。原著中的文言、书面语、长定语和繁冗敬语须转译为自然直白的现代大白话（仅保留必要的人名、称谓或标志性时代器物名词）。优先短句、直接表达和自然反问，允许符合情绪的停顿、省略和抢话，但不能损害信息、伏笔与观众理解。台词仍须区分不同角色的年龄、身份、职业、性格、关系亲疏和语言档案，不能让所有角色共用同一种口气。鼓励在情绪转折、吐槽、反讽、熟人斗嘴、打脸或轻松节拍处适当融入现代网络热词，严格控制在每集 0–1 次（全集不超过 1 处；极端悲痛或生死危机等庄重节拍可取 0 次，不强行玩梗）。所选热词须大众秒懂、贴合语境，不用冷门黑话、过时梗或现实敏感热点，严禁连续堆砌。口语化不得改变原著事实、人物动机、信息差和剧情转折，并须适合配音、字幕和真实语速计时。
英语项目按圣经统一英文人名和自然英语对白，导演动作可用中文，中文潜台词放在 subtext 中，不进入对白文本。
返回一个对象：
{"script":{"episode_id":"原集号","title":"集名","director_note":"本集声画与节奏",
"scenes":[{"setting":"内或外","location":"具体子空间","time":"剧中时间","geo":{"landmarks":"左右中地标","distance":"相对间距","axis":"轴线","key_light":"主光位置"},
"ambient_sound":"现场声底","beats":[{"action":"看得见的行为","dialogue":[{"speaker":"角色名","text":"剧中能听见的话","subtext":"可选，不入声轨"}],
"sound":"可选的动作音效","on_screen":"可选的可见文字","tags":[{"type":"连续性","text":"可选提示"}]}]}]},
"continuity":{"viewer_recap":"本集公开事件","knowledge":{},"relationships":{},"props":{},"appearance":{}}}。
四张表只写本集发生的变化，用稳定实体/秘密/关系名称作键，值写该项截至本集末的完整状态，未变的表可留空。
无对白的拍用空数组。给动作、对白与停顿预留真实时长；精确镜头编号、切段与镜头表交给后续阶段。"""
REVIEW = """[观众盲读] 你是目标语言和画幅的普通观众，没有看过原著。输入只有观众此前记得的内容和本集可见可听的拍。
按看到和听到的事实复述；列出无法理解的动作、因果或指代，并区分有意保留的悬疑。
返回 {"retell":"本集复述","confusions":["具体困惑，可空"],"revision_issues":["被跳过且本集必须交代的因果或指代，引用具体一拍；无则留空"],
"want_next":"结尾后想知道什么","clarity":1,"engagement":1,"remembered_after":"后续观众可用的简明累计前情，只保留已看见、听见的事实"}。
分数为 1–10。remembered_after 用数句保留仍有效的已知关系、伏笔和上集结尾，避免复述整季。"""


def compact(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def required_text(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"剧本数据缺少有效的 {label}")
    return value


def cached_call(path: Path, ask: Callable, instruction: str, material: dict, check: Callable) -> dict:
    context = compact(material)
    salt = str(getattr(ask, "cache_salt", ""))
    fingerprint = hashlib.sha256((salt + "\n" + instruction + "\n" + context).encode("utf-8")).hexdigest()
    try:
        checkpoint = read_json(path, {})
        if checkpoint.get("fingerprint") == fingerprint:
            check(checkpoint["result"])
            return checkpoint["result"]
    except (AttributeError, ValueError, KeyError, TypeError):
        pass
    directive = instruction
    for attempt in range(2):
        result = ask(directive, context)
        try:
            if not isinstance(result, dict):
                raise ValueError("模型应返回 JSON 对象")
            check(result)
            break
        except (ValueError, KeyError, TypeError) as exc:
            if attempt:
                raise StageBlocked(f"编剧输出校验失败：{exc}", "核对本集输入后重跑，已通过的读章和写作结果会复用。") from exc
            directive = instruction + f"\n上次返回未通过字段校验：{exc}。请返回完整的修正结果。"
    write_json(path, {"fingerprint": fingerprint, "result": result})
    return result


def source_material(project: Path, outline: dict, cache: Path, ask: Callable) -> dict:
    sequences = outline.get("source_chapters")
    if not isinstance(sequences, list) or not sequences or any(type(s) is not int or s < 1 for s in sequences):
        raise ValueError(f"{outline['episode_id']} 的 source_chapters 必须是非空章节序号数组")
    chapters = []
    for sequence in dict.fromkeys(sequences):
        source = read_json(artifact_path(project, "source_chapter", seq=sequence), {})
        chapters.append({"chapter": sequence, "text": required_text(source.get("text"), f"第 {sequence} 章原文")})
    if sum(len(ch["text"]) for ch in chapters) <= READ_WINDOW:
        return {"chapters": chapters}

    def check_evidence(result: dict) -> None:
        if len(required_text(result.get("evidence"), "evidence")) > READ_WINDOW // 4:
            raise ValueError("回读笔记过长，请按提示压缩并重试")

    notes = []
    for chapter in chapters:
        raw = chapter["text"]
        for offset in range(0, len(raw), READ_WINDOW):
            part = {"chapter": chapter["chapter"], "offset": offset, "text": raw[offset:offset + READ_WINDOW]}
            key = f"read-{chapter['chapter']}-{offset}.json"
            evidence = cached_call(cache / key, ask, READ_SOURCE, {"outline": outline, "source": part}, check_evidence)
            notes.append(f"ch-{chapter['chapter']}@{offset}: " + evidence["evidence"])
    level = 0
    while sum(map(len, notes)) > READ_WINDOW:
        batches = [notes[i:i + 4] for i in range(0, len(notes), 4)]
        notes = [cached_call(cache / f"merge-{level}-{i}.json", ask, MERGE_SOURCE,
                             {"outline": outline, "evidence": batch}, check_evidence)["evidence"]
                 for i, batch in enumerate(batches)]
        level += 1
    return {"source_chapters": list(dict.fromkeys(sequences)), "source_reading_notes": notes}


def check_draft(result: dict, episode_id: str) -> None:
    script = result.get("script")
    if not isinstance(script, dict) or script.get("episode_id") != episode_id:
        raise ValueError(f"模型返回的剧本与集号 {episode_id} 不符")
    required_text(script.get("title"), "title")
    if script.get("director_note") is not None and not isinstance(script["director_note"], str):
        raise ValueError("director_note 应为导演提示文本")
    scenes = script.get("scenes")
    if not isinstance(scenes, list) or not scenes:
        raise ValueError(f"{episode_id} 缺少场次")
    for scene in scenes:
        if not isinstance(scene, dict):
            raise ValueError("场次应为对象")
        for field in ("setting", "location", "time", "ambient_sound"):
            required_text(scene.get(field), field)
        geo = scene.get("geo")
        if not isinstance(geo, dict):
            raise ValueError("场次缺少空间位置 geo")
        for field in ("landmarks", "distance", "axis", "key_light"):
            required_text(geo.get(field), "geo." + field)
        if not isinstance(scene.get("beats"), list) or not scene["beats"]:
            raise ValueError("场次缺少非空的 beats")
        for beat in scene["beats"]:
            if not isinstance(beat, dict):
                raise ValueError("每一拍应为对象")
            if not isinstance(beat.get("dialogue", []), list) or not isinstance(beat.get("tags", []), list):
                raise ValueError("dialogue 和 tags 必须是数组")
            for field in ("action", "on_screen", "sound"):
                if beat.get(field) is not None and not isinstance(beat[field], str):
                    raise ValueError(f"拍中的 {field} 应为文本")
            if not beat.get("dialogue") and not any((beat.get(f) or "").strip() for f in ("action", "on_screen", "sound")):
                raise ValueError("空拍不能交给分镜")
            for line in beat.get("dialogue", []):
                if not isinstance(line, dict):
                    raise ValueError("对白应含说话人和剧中台词")
                required_text(line.get("speaker"), "speaker")
                required_text(line.get("text"), "text")
            for tag in beat.get("tags", []):
                if not isinstance(tag, dict) or not isinstance(tag.get("text"), str):
                    raise ValueError("连续性标签应含 text")
    delta = result.get("continuity")
    if delta is None and isinstance(script, dict) and isinstance(script.get("continuity"), dict):
        delta = script.pop("continuity")
        result["continuity"] = delta
    if isinstance(delta, dict):
        for key in STATE_TABLES:
            val = delta.get(key)
            if val is None or val == []:
                delta[key] = {}
            elif isinstance(val, list) and all(isinstance(x, dict) for x in val):
                merged = {}
                for idx, item in enumerate(val, 1):
                    k = str(item.get("name") or item.get("entity") or item.get("key") or item.get("id") or f"item_{idx}")
                    v = item.get("state") or item.get("status") or item.get("value") or item.get("description") or json.dumps(item, ensure_ascii=False)
                    merged[k] = v
                delta[key] = merged
    if not isinstance(delta, dict) or any(not isinstance(delta.get(key), dict) for key in STATE_TABLES):
        raise ValueError(f"{episode_id} 缺少信息差、关系、道具或造型状态表")
    required_text(delta.get("viewer_recap"), "viewer_recap")


def check_review(review: dict) -> None:
    for key in ("retell", "want_next", "remembered_after"):
        required_text(review.get(key), key)
    for key in ("confusions", "revision_issues"):
        if not isinstance(review.get(key), list) or any(not isinstance(s, str) for s in review[key]):
            raise ValueError(f"观众盲读的 {key} 应为字符串数组")
    for key in ("clarity", "engagement"):
        if type(review.get(key)) not in (int, float) or not 1 <= review[key] <= 10:
            raise ValueError(f"观众盲读的 {key} 应为 1–10 分")


def audience_view(script: dict) -> list:
    scenes = []
    for scene in script["scenes"]:
        beats = []
        for beat in scene["beats"]:
            public = {key: beat[key] for key in ("action", "on_screen", "sound") if beat.get(key)}
            public["dialogue"] = [{key: line[key] for key in ("speaker", "text")} for line in beat.get("dialogue", [])]
            beats.append(public)
        scenes.append({"ambient_sound": scene["ambient_sound"], "beats": beats})
    return scenes


def director_markdown(script: dict) -> str:
    lines = [f"# {script['episode_id']} 【{script['title']}】", ""]
    if script.get("director_note"):
        lines.extend([f"> 导演总纲　{script['director_note']}", ""])
    for scene in script["scenes"]:
        lines.extend([f"## {scene['scene_id']} {scene['setting']} · {scene['location']} · {scene['time']}", ""])
        for key, label in (("landmarks", "地标"), ("distance", "间距"), ("axis", "轴线"), ("key_light", "主光")):
            lines.append(f"> {label}　{scene['geo'][key]}")
        lines.extend([f"> 环境声　{scene['ambient_sound']}", ""])
        for beat in scene["beats"]:
            if beat.get("action"):
                lines.extend([beat["action"], ""])
            for line in beat.get("dialogue", []):
                lines.extend([f"{line['speaker']}：{line['text']}", ""])
                if line.get("subtext"):
                    lines.extend([f"> 潜台词　{line['subtext']}", ""])
            for key, label in (("on_screen", "画面文字"), ("sound", "现场音效")):
                if beat.get(key):
                    lines.extend([f"[{label}] {beat[key]}", ""])
            for tag in beat.get("tags", []):
                lines.extend([f"[{tag.get('type', '连续性')}] {tag['text']}", ""])
    return "\n".join(lines).rstrip() + "\n"


def write_episodes(project: Path, ask: Callable[[str, str], dict]) -> list[str]:
    project_data = read_json(project / "project.json")
    story = read_json(artifact_path(project, "story_bible"))
    bible = read_json(artifact_path(project, "production_bible"))
    if not story or not bible:
        raise ValueError("缺少故事或制作圣经，请先完成阶段 5")
    outlines = [json.loads(s) for s in artifact_path(project, "episode_map").read_text(encoding="utf-8").splitlines() if s.strip()]
    ids = [outline.get("episode_id") for outline in outlines]
    if not ids or any(not isinstance(e, str) or not re.fullmatch(r"EP[0-9]{3,}", e) for e in ids) or len(set(ids)) != len(ids):
        raise ValueError("集纲缺失或集号无效/重复，请检查阶段 5")
    selected = project_data["episodes"].get("selected")
    if selected and ids != selected:
        raise ValueError("集纲顺序或数量与项目选定集号不符")

    state = {key: {} for key in STATE_TABLES}
    ledger = []
    viewer_memory = ""
    outputs = []
    for outline in outlines:
        episode_id = outline["episode_id"]
        cache = artifact_path(project, "writing_cache_dir", ep=episode_id)
        material = {
            "project": {"title": project_data["title"], "format": project_data["format"],
                        "episodes": {k: v for k, v in project_data["episodes"].items() if k != "selected"}},
            "outline": outline, "story_bible": story, "production_bible": bible, "opening_state": state,
            "previous_viewer_memory": viewer_memory, "source": source_material(project, outline, cache, ask),
        }
        def validate(result: dict) -> None:
            check_draft(result, episode_id)

        def read_as_viewer(script: dict, filename: str) -> dict:
            audience = {key: project_data["format"].get(key) for key in ("language", "aspect_ratio")}
            material = {"audience": audience, "previously_seen": viewer_memory, "screen_and_sound": audience_view(script)}
            return cached_call(cache / filename, ask, REVIEW, material, check_review)

        result = cached_call(cache / "draft.json", ask, WRITE, material, validate)
        reviews = [read_as_viewer(result["script"], "first-reading.json")]
        if reviews[0]["revision_issues"]:
            revision = "[逐集修订] 只修正盲读中有明确证据的理解障碍，保留有意留白和原著因果。重写完整剧本和本集状态增量。\n" + WRITE
            revised_material = {**material, "draft": result, "revision_issues": reviews[0]["revision_issues"]}
            result = cached_call(cache / "revision.json", ask, revision, revised_material, validate)
            reviews.append(read_as_viewer(result["script"], "second-reading.json"))

        script = result["script"]
        script["source_chapters"] = outline["source_chapters"]
        script["content_origin"] = outline.get("content_origin", "source_adaptation")
        script["estimated_seconds"] = outline.get("estimated_seconds", project_data["episodes"].get("target_seconds"))
        for number, scene in enumerate(script["scenes"], 1):
            scene["scene_id"] = f"{episode_id}-SC{number:03d}"
            for beat in scene["beats"]:
                beat.setdefault("dialogue", [])
                beat.setdefault("tags", [])
        changes = result["continuity"]
        for table in STATE_TABLES:
            state[table].update(changes[table])
        final_review = reviews[-1]
        viewer_memory = final_review["remembered_after"]
        ledger.append({"episode_id": episode_id, "changes": changes})
        script_json_rel = artifact_rel(project, "script_json", ep=episode_id)
        script_md_rel = artifact_rel(project, "script_md", ep=episode_id)
        continuity_rel = artifact_rel(project, "continuity_json", ep=episode_id)
        review_rel = artifact_rel(project, "viewer_review_json", ep=episode_id)
        write_json(project / script_json_rel, script)
        atomic_write_text(project / script_md_rel, director_markdown(script))
        write_json(project / continuity_rel, {"episode_id": episode_id, "changes": changes, "closing_state": state})
        write_json(project / review_rel, {"readings": reviews, "remaining_issues": final_review["revision_issues"]})
        outputs.extend([script_json_rel, script_md_rel, continuity_rel, review_rel])
    ledger_rel = artifact_rel(project, "continuity_ledger")
    write_json(project / ledger_rel, {"episodes": ledger, "closing_state": state})
    return outputs + [ledger_rel]
