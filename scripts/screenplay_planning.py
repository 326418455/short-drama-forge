"""Full-text chapter cards, adaptation decisions, series bible and episode outlines."""

import bisect
import difflib
import hashlib
import json
import math

from pipeline_io import StageBlocked, atomic_write_text, read_json, write_json
from stage_layout import artifact_path, artifact_rel, planning_cache_path


SOURCE_CHUNK = 9000
BRIEF_CHARS = 12000
ROLES = {"opening": 1.25, "build": 1.0, "midpoint": 1.25, "sweet": 0.8,
         "crisis": 1.25, "climax": 1.2, "resolution": 1.0}
CHOICES = {"core", "merge", "montage", "cut"}
ORIGINS = {"source_adaptation", "original_expansion"}
OUTLINE_PRIOR_LIMIT = 8
DUPLICATE_SIMILARITY = 0.97


def normalized_text(value):
    return "".join(char.lower() for char in str(value or "") if char.isalnum())


def outline_signature(row):
    """The acceptance unit: one goal + one turn + one closing hook."""
    return "|".join(normalized_text(row.get(key)) for key in ("goal", "turn", "hook"))


def duplicate_outline_errors(rows, threshold=DUPLICATE_SIMILARITY):
    errors = []
    seen = {}
    signatures = []
    for index, row in enumerate(rows):
        label = row.get("episode_id") or f"row[{index}]"
        signature = outline_signature(row)
        if not signature.strip("|"):
            errors.append(f"{label}: 目标/转折/钩子为空，无法去重")
            continue
        if signature in seen:
            errors.append(f"{label}: 目标+转折+钩子与 {seen[signature]} 完全重复")
            continue
        seen[signature] = label
        for previous_label, previous in signatures:
            if difflib.SequenceMatcher(None, signature, previous).ratio() >= threshold:
                errors.append(f"{label}: 目标+转折+钩子与 {previous_label} 近似重复")
                break
        signatures.append((label, signature))
    return errors


def encoded(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def require(condition, message):
    if not condition:
        raise ValueError(message)


def fields(record, names):
    require(isinstance(record, dict), "必须返回 JSON 对象")
    for key in names.split():
        require(key in record and record[key] is not None, f"缺少 {key}")


def nonempty(record, names):
    fields(record, names)
    for key in names.split():
        require(isinstance(record[key], str) and record[key].strip(), f"{key} 必须为非空文本")


def arrays(record, names):
    fields(record, names)
    for key in names.split():
        require(isinstance(record[key], list), f"{key} 必须是数组")


def request(project, ask, task, instruction, data, validate):
    """Cache validated responses per creative unit. Invalid output gets one correction."""
    instruction = f"[screenplay/{task}]\n" + instruction
    context = encoded(data)
    key = hashlib.sha256(encoded([instruction, context, getattr(ask, "cache_salt", "")]).encode()).hexdigest()
    path = planning_cache_path(project, task, key)
    if path.is_file():
        try:
            value = read_json(path)
            validate(value)
            return value
        except (ValueError, TypeError, KeyError):
            pass
    directive = instruction
    for attempt in range(2):
        value = ask(directive, context)
        try:
            validate(value)
        except (ValueError, TypeError, KeyError) as exc:
            if attempt:
                raise StageBlocked(f"编剧步骤 {task} 收到不符合契约的结果：{exc}",
                                   "核对项目设定或模型输出后重跑本阶段，已通过的单元会复用。") from exc
            directive = instruction + f"\n上次返回未通过校验：{exc}。请修正并返回完整 JSON。"
            continue
        write_json(path, value)
        return value


def batches(records, limit=BRIEF_CHARS, count=16):
    group = []
    length = 0
    for record in records:
        size = len(encoded(record))
        if group and (len(group) >= count or length + size > limit):
            yield group
            group, length = [], 0
        group.append(record)
        length += size
    if group:
        yield group


def project_brief(project):
    cfg = read_json(project / "project.json")
    brief = {key: cfg[key] for key in ("title", "format", "episodes", "assumptions", "adaptation_mode",
                                       "production_profile", "genre", "style", "platform") if key in cfg}
    # The IDs are derived from count and can occupy the whole context on a long serial.
    brief["episodes"] = {key: value for key, value in cfg["episodes"].items() if key != "selected"}
    return brief


def valid_book(record):
    nonempty(record, "summary")
    arrays(record, "source_facts characters world_rules unresolved_items arc_landmarks")
    require(len(encoded(record)) <= BRIEF_CHARS // 2, "摘要过长，请再压缩并保留各部分的关键因果")


def book_brief(project, ask, records):
    """Hierarchical summaries cover every input; detailed cards remain available by chapter."""
    while True:
        next_level = []
        for group in batches(records):
            value = request(project, ask, "book",
                            "据有序材料综合为短摘要，保留首尾、因果、人物变化、伏笔兑现和故事弧转折的章号。"
                            "返回 {summary,source_facts:[],characters:[],world_rules:[],unresolved_items:[],arc_landmarks:[]}。"
                            "以上为创作检索索引、总量尽量在1500字以内。详卡另存，明确未解项。",
                            {"records": group}, valid_book)
            next_level.append(value)
        if len(next_level) == 1:
            return next_level[0]
        records = next_level


def valid_card(card):
    nonempty(card, "summary function keep reason")
    arrays(card, "beats characters world_rules info_changes props")
    require(card["keep"] in CHOICES, "keep 须取 core/merge/montage/cut")
    require(type(card.get("hook_strength")) is int and 1 <= card["hook_strength"] <= 5,
            "hook_strength 须为 1–5")


def chapter_card(project, ask, chapter, brief):
    sequence = chapter["sequence"]
    source = read_json(artifact_path(project, "source_chapter", seq=sequence))
    raw = source["text"] if source else ""
    if not raw.strip():
        raise StageBlocked(f"第 {sequence} 章缺少正文。", "核对 source/novel.txt 和章节索引后重跑。")
    data = {"chapter": chapter, "project": brief}
    middle = len(raw) // 2
    anchors = {"opening": raw[:180], "middle": raw[max(0, middle - 90):middle + 90], "ending": raw[-180:]}
    if len(raw) <= SOURCE_CHUNK:
        data["text"] = raw
    else:
        notes = []
        for start in range(0, len(raw), SOURCE_CHUNK):
            piece = request(project, ask, "chapter-part",
                            "通读这一段原文，只摘取可考的因果、人物、关键物态和未兑现伏笔。返回"
                            "{summary,beats:[],characters:[],world_rules:[],info_changes:[],props:[]}。保留章号与人物名。",
                            {"sequence": sequence, "start": start, "text": raw[start:start + SOURCE_CHUNK]},
                            valid_part)
            notes.append({"sequence": sequence, "start": start, **piece})
        data["parts"] = notes if len(encoded(notes)) <= BRIEF_CHARS else book_brief(project, ask, notes)
        data["source_anchors"] = anchors
    card = request(project, ask, "chapter",
                   "L1 章节节拍卡。核对开头、中段和真实章尾，区分原著事实与取舍判断。返回 "
                   "{summary,beats:[],function,keep,reason,hook_strength,info_changes:[],props:[],characters:[],world_rules:[]}。"
                   "function 为叙事作用，keep 选 core/merge/montage/cut，reason 给依据，hook_strength 为1–5整数。"
                   "beats 是可拍事件，记录信息差与伏笔，人物、道具可无。", data, valid_card)
    return {**card, "sequence": sequence, "title": chapter["title"], "source_anchors": anchors,
            "line_start": chapter["line_start"], "line_end": chapter["line_end"]}


def valid_part(part):
    nonempty(part, "summary")
    arrays(part, "beats characters world_rules info_changes props")


def card_brief(card):
    return {key: card[key] for key in ("sequence", "title", "summary", "beats", "function", "keep",
                                       "reason", "hook_strength", "info_changes", "props", "characters", "world_rules")}


def valid_decisions(result, numbers, one_to_one):
    arrays(result, "decisions")
    decisions = result["decisions"]
    for entry in decisions:
        nonempty(entry, "keep reason")
        require(type(entry.get("sequence")) is int, "decisions.sequence 应为整数序号")
        require(entry["keep"] in ({"core"} if one_to_one else CHOICES), "改编决定不符合本项目模式")
    require(sorted(d["sequence"] for d in decisions) == sorted(numbers), "每个输入章号应恰有一项取舍")


def assess_capacity(cards, decisions, count, target_seconds=90, one_to_one=False, source_characters=0):
    """Estimate how many episodes the source can carry before original expansion is required."""
    selected = [entry["sequence"] for entry in decisions if entry.get("keep") != "cut"]
    by_sequence = {card.get("sequence"): card for card in cards}
    event_count = sum(len(by_sequence[n].get("beats") or []) for n in selected if n in by_sequence)
    chapter_count = len(selected)
    # A 60–120 s episode normally needs at least two visible source events; a chapter may split.
    event_capacity = max(1, math.ceil(event_count / 2)) if event_count else 1
    supported = max(1, chapter_count, event_capacity)
    if one_to_one:
        route = "one_to_one"
        supported = max(1, chapter_count)
        expansion = 0
    elif count > supported:
        route = "original_expansion"
        expansion = count - supported
    else:
        route = "compress"
        expansion = 0
    if route == "original_expansion":
        message = (f"源材料约可支持 {supported} 集（{chapter_count} 章、{event_count} 个可拍事件、"
                   f"{source_characters} 字），目标 {count} 集；第 {supported + 1} 集起为原创扩写，"
                   "必须沿用原著人物、世界规则与因果，不得冒充原著事实。")
    elif one_to_one:
        message = f"逐章改编：{chapter_count} 章对应 {count} 集。"
    else:
        message = f"源材料可支持约 {supported} 集，目标 {count} 集，按压缩改编执行。"
    return {
        "source_chapters": chapter_count,
        "source_characters": source_characters,
        "filmable_events": event_count,
        "target_episodes": count,
        "supported_episodes": supported,
        "expansion_episodes": expansion,
        "target_seconds": target_seconds,
        "route": route,
        "content_origin": "original_expansion" if route == "original_expansion" else "source_adaptation",
        "message": message,
    }


def plan_source(project, ask):
    brief = project_brief(project)
    rows = read_json(artifact_path(project, "source_index"))["chapters"]
    if not rows:
        raise StageBlocked("章节索引为空。", "检查原文和章节索引。")
    one_to_one = brief.get("adaptation_mode") == "one-to-one"
    if one_to_one and brief["episodes"]["count"] != len(rows):
        raise StageBlocked("逐章改编的集数与原著章数不一致。", "校正 project.json 的 episodes.count 和 selected 后重跑。")
    cards, outputs = [], []
    for row in rows:
        card = chapter_card(project, ask, row, brief)
        relative = artifact_rel(project, "chapter_analysis", seq=row["sequence"])
        write_json(project / relative, card)
        outputs.append(relative)
        cards.append(card_brief(card))
    book = book_brief(project, ask, cards)
    decisions = []
    for group in batches(cards):
        numbers = [c["sequence"] for c in group]
        result = request(project, ask, "triage",
                         "L2 压缩与外化。结合全书因果，把每个输入章指定为 core 保留、merge 合并、montage 浓缩或 cut 删除。"
                         "若项目 one-to-one，所有章 keep=core，只做章内提纯。返回 {decisions:[{sequence,keep,reason,"
                         "merge_with,externalization,continuity}]}，记录支线/人物/场地取舍及决定依据、心理外化与伏笔影响。",
                         {"project": brief, "book": book, "cards": group},
                         lambda value: valid_decisions(value, numbers, one_to_one))
        decisions.extend(sorted(result["decisions"], key=lambda entry: entry["sequence"]))
    selected = [d["sequence"] for d in decisions if d["keep"] != "cut"]
    if not selected:
        # A succession of locally reasonable cuts must still leave a filmable central conflict.
        numbers = [c["sequence"] for c in cards]
        def valid_rescue(result):
            arrays(result, "decisions")
            require(result["decisions"], "需恢复至少一章作为全书主线")
            chosen = set()
            for item in result["decisions"]:
                nonempty(item, "keep reason")
                n = item.get("sequence")
                require(type(n) is int and n in numbers and n not in chosen and item["keep"] == "core",
                        "只能按有效且唯一的章号恢复 core 主线")
                chosen.add(n)
        rescue = request(project, ask, "triage",
                         "各批局部取舍误删全书。从全书摘要选择使主线因果成立的最少章节，恢复为 core。"
                         "返回 {decisions:[{sequence,keep,reason}]}，仅列要恢复的原章号和具体保留依据。",
                         {"project": brief, "book": book, "available_chapters": numbers}, valid_rescue)
        restored = {d["sequence"]: d for d in rescue["decisions"]}
        decisions = [restored.get(d["sequence"], d) for d in decisions]
        selected = sorted(restored)
    story_units = [{"sequence": c["sequence"], "summary": c["summary"], "beats": c["beats"]} for c in cards]
    source_characters = 0
    for sequence in selected:
        source = read_json(artifact_path(project, "source_chapter", seq=sequence), {})
        source_characters += len(str(source.get("text", "")))
    capacity = assess_capacity(
        cards, decisions, int(brief["episodes"]["count"]),
        float(brief["episodes"].get("target_seconds", 90)), one_to_one, source_characters,
    )
    analysis = dict(book, selected_chapters=selected, adaptation_triage=decisions,
                    story_units=story_units, capacity_assessment=capacity)
    artifacts = {
        artifact_rel(project, "novel_analysis"): analysis,
        artifact_rel(project, "story_units"): story_units,
        artifact_rel(project, "source_characters"): book["characters"],
        artifact_rel(project, "source_world"): book["world_rules"],
        artifact_rel(project, "adaptation_triage"): decisions,
        artifact_rel(project, "capacity_assessment"): capacity,
    }
    for path, value in artifacts.items():
        write_json(project / path, value)
    return outputs + list(artifacts)


def valid_season(value, selected, count):
    fields(value, "story_bible production_bible arcs")
    require(isinstance(value["story_bible"], dict) and value["story_bible"], "故事圣经不能为空")
    arrays(value["production_bible"], "characters locations props wardrobe")
    arrays(value, "arcs")
    arcs = value["arcs"]
    require(0 < len(arcs), "故事弧不能为空")
    for arc in arcs:
        nonempty(arc, "name role")
        require(arc["role"] in ROLES, "未知故事弧叙事作用")
        lo, hi = arc.get("first_chapter"), arc.get("last_chapter")
        require(type(lo) is int and type(hi) is int and lo <= hi, "故事弧需要递增的整数起止章号")


def normalize_arcs(arcs, selected, max_arcs=None):
    """Sort, merge and repartition arcs so they cover the selected chapters contiguously."""
    working = [dict(arc) for arc in arcs]
    working.sort(key=lambda arc: (arc["first_chapter"], arc["last_chapter"], str(arc["name"])))
    repairs = []
    ceiling = max(1, min(len(selected), int(max_arcs if max_arcs is not None else len(selected))))
    while len(working) > ceiling:
        gap, index = min(
            ((max(0, working[i + 1]["first_chapter"] - working[i]["last_chapter"]), i)
             for i in range(len(working) - 1)), key=lambda item: (item[0], item[1]),
        )
        left, right = working[index], working[index + 1]
        merged = dict(left)
        merged["last_chapter"] = max(left["last_chapter"], right["last_chapter"])
        merged["name"] = f"{left['name']}+{right['name']}"
        repairs.append({"type": "merged", "arcs": [left["name"], right["name"]],
                        "into": merged["name"], "gap_chapters": gap})
        working[index:index + 2] = [merged]
    if not working:
        raise ValueError("没有可用的故事弧")
    count, total = len(working), len(selected)
    boundaries = [0]
    for index, arc in enumerate(working):
        if index == 0:
            continue
        lower = boundaries[-1] + 1
        upper = total - (count - index)
        boundaries.append(min(max(bisect.bisect_left(selected, arc["first_chapter"]), lower), upper))
    result = []
    for index, arc in enumerate(working):
        start = boundaries[index]
        end = boundaries[index + 1] if index + 1 < count else total
        chapters = selected[start:end]
        assigned = [chapters[0], chapters[-1]]
        declared = [arc["first_chapter"], arc["last_chapter"]]
        if declared != assigned:
            repairs.append({"type": "repartition", "arc": arc["name"], "declared": declared,
                            "assigned": assigned, "chapters": chapters})
        result.append(dict(arc, first_chapter=assigned[0], last_chapter=assigned[1],
                           source_chapters=list(chapters), normalization="assigned"))
    return result, repairs


def allocate(arcs, selected, count, one_to_one):
    # Chapter counts × original screenplay arc-role weights, with one episode per arc minimum.
    budget = []
    for arc in arcs:
        chapters = [n for n in selected if arc["first_chapter"] <= n <= arc["last_chapter"]]
        budget.append(dict(arc, source_chapters=chapters))
    if one_to_one:
        sizes = [len(arc["source_chapters"]) for arc in budget]
    else:
        scores = [len(a["source_chapters"]) * ROLES[a["role"]] for a in budget]
        total = sum(scores)
        quotas = [score / total * count for score in scores]
        sizes = [max(1, math.floor(quota)) for quota in quotas]
        while sum(sizes) > count:
            reducible = [n for n in range(len(sizes)) if sizes[n] > 1]
            if not reducible:
                raise ValueError("故事弧数量超过目标集数，无法为每弧至少分配一集")
            i = max(reducible, key=lambda n: sizes[n] - quotas[n])
            sizes[i] -= 1
        for i in sorted(range(len(quotas)), key=lambda n: quotas[n] - sizes[n], reverse=True)[:count - sum(sizes)]:
            sizes[i] += 1
    first = 1
    for arc, size in zip(budget, sizes):
        arc.update(first_episode=first, last_episode=first + size - 1, episodes=size)
        first += size
    return budget


def outline_groups(arc, cards, one_to_one):
    """Bound each writing request. Prefer a strong original cliffhanger at a batch boundary."""
    chapters = arc["source_chapters"]
    total = arc["episodes"]
    start = 0
    for offset in range(0, total, 5):
        size = min(5, total - offset)
        if one_to_one:
            subset = chapters[offset:offset + size]
        elif len(chapters) < math.ceil(total / 5):
            lo = offset * len(chapters) // total
            hi = math.ceil((offset + size) * len(chapters) / total)
            subset = chapters[lo:hi]
        elif offset + size == total:
            subset = chapters[start:]
        else:
            target = round((offset + size) * len(chapters) / total)
            last = len(chapters) - math.ceil((total - offset - size) / 5)
            target = min(last, max(start + 1, target))
            candidates = range(max(start + 1, target - 2), min(last, target + 2) + 1)
            end = max(candidates, key=lambda n: (cards[chapters[n-1]]["hook_strength"], -abs(n-target)))
            subset, start = chapters[start:end], end
        ids = [f"EP{ep:03d}" for ep in range(arc["first_episode"] + offset, arc["first_episode"] + offset + size)]
        yield ids, subset


def valid_outline(result, ids, chapters, one_to_one, prior_rows=None, expansion=False):
    arrays(result, "episode_map")
    rows = result["episode_map"]
    require(all(isinstance(row, dict) for row in rows), "每张集卡须为 JSON 对象")
    require([row.get("episode_id") for row in rows] == ids, "集号和集数必须与本批预算一致")
    covered = set()
    allowed = set(chapters)
    for i, row in enumerate(rows):
        nonempty(row, "title open_payoff goal obstacle turn climax hook hook_type")
        arrays(row, "source_chapters scenes")
        require(row["scenes"] and row.get("info_state"), "场次和信息差不能为空")
        require(type(row.get("hook_strength")) is int and 1 <= row["hook_strength"] <= 5, "集尾钩子强度应为1–5")
        seconds = row.get("estimated_seconds")
        require(type(seconds) in (float, int) and math.isfinite(seconds) and seconds > 0, "单集时长应为正数")
        origin = row.get("content_origin")
        require(origin is None or origin in ORIGINS, "content_origin 须为 source_adaptation 或 original_expansion")
        require(not one_to_one or origin != "original_expansion", "逐章改编不得标记原创扩写")
        numbers = row["source_chapters"]
        require(numbers and all(type(n) is int and n in allowed for n in numbers), "集卡来源章号超出本批范围")
        require(len(set(numbers)) == len(numbers), "同一集重复引用相同章号")
        require(not one_to_one or numbers == [chapters[i]], "逐章改编需要逐集匹配唯一来源章")
        covered.update(numbers)
    require(covered == allowed, f"有入选章尚未编入分集（{sorted(allowed-covered)}）")
    duplicates = duplicate_outline_errors(list(prior_rows or []) + rows)
    if duplicates:
        raise ValueError(duplicates[0])


def plan_episodes(project, ask):
    brief = project_brief(project)
    count = brief["episodes"]["count"]
    one_to_one = brief.get("adaptation_mode") == "one-to-one"
    analysis = read_json(artifact_path(project, "novel_analysis"))
    decisions = analysis["adaptation_triage"]
    selected = analysis["selected_chapters"]
    if type(count) is not int or count <= 0 or (one_to_one and count != len(decisions)):
        raise StageBlocked("集数必须为正整数，逐章模式要求集数等于原著章数。", "核对 project.json 的 episodes.count 和 adaptation_mode。")
    capacity = analysis.get("capacity_assessment") or {}
    expansion = capacity.get("content_origin") == "original_expansion" or capacity.get("route") == "original_expansion"
    supported = int(capacity.get("supported_episodes", count)) if expansion else count
    book = {key: analysis[key] for key in ("summary", "source_facts", "characters", "world_rules", "unresolved_items", "arc_landmarks")}
    decision_notes = decisions if len(encoded(decisions)) <= BRIEF_CHARS else book_brief(project, ask, decisions)
    season = request(project, ask, "season",
                     "先建立 L2.5 制作圣经，再定 L3 故事弧（可按卷合并）。返回 {story_bible:{premise,theme,arc},"
                     "production_bible:{characters:[],locations:[],props:[],wardrobe:[]},arcs:[{name,role,first_chapter,last_chapter}]}。"
                     "角色含名字、欲望/需要/误信/弧线、声音、视觉与表演锚点；造型、场地和分态道具须可引用。"
                     "区分改编补写。故事弧须按章号顺序给出连续起止章，覆盖所有入选章节；角色为 opening/build/midpoint/sweet/"
                     "crisis/climax/resolution。已删章可处在范围内，编排时自动排除。",
                     {"project": brief, "book": book, "adaptation_decisions": decision_notes,
                      "selected_chapters": selected, "capacity_assessment": capacity},
                     lambda value: valid_season(value, selected, count))
    normalized_arcs, arc_repairs = normalize_arcs(season["arcs"], selected,
                                                  max_arcs=min(len(selected), count))
    budget = allocate(normalized_arcs, selected, count, one_to_one)
    cards = {}
    for decision in decisions:
        n = decision["sequence"]
        if decision["keep"] != "cut":
            card = read_json(artifact_path(project, "chapter_analysis", seq=n))
            cards[n] = dict(card_brief(card), decision=decision)
    rows = []
    for arc in budget:
        for ids, numbers in outline_groups(arc, cards, one_to_one):
            chapter_details = [cards[n] for n in numbers]
            if len(encoded(chapter_details)) > BRIEF_CHARS:
                chapter_details = book_brief(project, ask, chapter_details)
            previous = rows[-1] if rows else {}
            prior_episodes = [{key: row.get(key) for key in ("episode_id", "title", "goal", "turn", "hook")}
                              for row in rows[-OUTLINE_PRIOR_LIMIT:]]
            data = {"project": brief, "story_bible": season["story_bible"], "production_bible": season["production_bible"],
                    "arc": arc["name"], "episode_ids": ids, "source_chapters": numbers, "chapter_details": chapter_details,
                    "capacity_assessment": capacity, "prior_episodes": prior_episodes,
                    "previous_hook": previous.get("hook"), "previous_info_state": previous.get("info_state")}
            result = request(project, ask, "outline",
                             "L4 分集卡。只输出本批指定集，合计覆盖本批所有来源章（只填整数序号）；"
                             "one-to-one 时每集只对应一个章。遵循人物、物态、因果和分卷目标。先找戏眼和真章尾再断集。"
                             "上一集遗留悬念在下一集的 open_payoff 给出可拍兑现（首集为开场切入）。"
                             "prior_episodes 是本批之前已定的目标、转折和钩子；本批任何一集都不得与它们或本批另一集"
                             "出现相同的“目标+转折+钩子”组合，也不得只换名字复述同一场戏。"
                             "capacity_assessment.route=original_expansion 时，超过 supported_episodes 的集数标"
                             " content_origin=original_expansion：沿用原著人物、世界规则和因果写新冲突，不得冒充原著事实；"
                             "其余集标 source_adaptation。无论哪种来源，source_chapters 都必须给出可追溯的章号锚点。"
                             "返回 {episode_map:[{episode_id,title,source_chapters:[],content_origin,open_payoff,goal,obstacle,turn,climax,"
                             "hook,hook_type,hook_strength,estimated_seconds,scenes:[],info_state}]}。"
                             "hook 为具体画面或话，强度1–5。info_state 给观众和角色的认知差，scenes 给场次。"
                             "预计时长以项目目标和对白实速为依据。", data,
                             lambda value: valid_outline(value, ids, numbers, one_to_one,
                                                         prior_rows=rows, expansion=expansion))
            for row in result["episode_map"]:
                row.setdefault("content_origin", "source_adaptation")
                if expansion and not one_to_one:
                    try:
                        ordinal = int(str(row.get("episode_id", ""))[2:])
                    except ValueError:
                        ordinal = 0
                    if ordinal > supported:
                        row["content_origin"] = "original_expansion"
            rows.extend(result["episode_map"])
    duplicates = duplicate_outline_errors(rows)
    if duplicates:
        raise StageBlocked("分集目标/转折/钩子重复：" + "; ".join(duplicates[:6]),
                           "重写重复集的目标、转折或钩子，保留来源章锚点后重跑阶段 5。")
    artifacts = {
        artifact_rel(project, "story_bible"): season["story_bible"],
        artifact_rel(project, "production_bible"): season["production_bible"],
        artifact_rel(project, "adaptation_strategy"): {
            "mode": brief.get("adaptation_mode", "compress"),
            "route": capacity.get("route", brief.get("adaptation_mode", "compress")),
            "content_origin": capacity.get("content_origin", "source_adaptation"),
            "capacity": capacity, "decisions": decisions,
        },
        artifact_rel(project, "episode_budget"): {
            "total_episodes": count, "arcs": budget,
            "arc_normalization": arc_repairs, "capacity": capacity,
        },
    }
    for path, value in artifacts.items():
        write_json(project / path, value)
    path = artifact_rel(project, "episode_map")
    atomic_write_text(project / path, "".join(encoded(row) + "\n" for row in rows))
    return list(artifacts) + [path]
