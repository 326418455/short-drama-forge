# 核心数据结构

字段可以扩展，但不得删除以下正本字段。所有时间使用秒，所有 ID 在所属项目内唯一。

## project.json

```json
{
  "schema_version": "1.0",
  "project_id": "shortdrama-...",
  "title": "",
  "source": {"path": "source/novel.txt", "sha256": "", "chapters": 0},
  "format": {"aspect_ratio": "9:16", "width": 768, "height": 1344, "fps": 24, "language": "zh-CN"},
  "episodes": {"count": 1, "target_seconds": 90, "selected": ["EP001"]},
  "adaptation_mode": "compress",
  "production_profile": {"video_model": "minimax-h3", "prompt_language": "zh-CN", "reference_mode": "fl2va",
    "audio_profile": {"voice_design": "VoxCPM2/Qwen3-TTS", "dialogue": "IndexTTS-2.5",
      "expressive": "FishAudio S2-Pro", "foley": "MOSS-SoundEffect v2.0", "music": "ACE-Step 1.5"}},
  "assumptions": [],
  "created_at": "",
  "updated_at": ""
}
```

旧项目未指定 `adaptation_mode` 时沿用 `compress`。新项目也可选 `one-to-one`，此时第 N 集映射到第 N 章。

## capacity-assessment.json

```json
{
  "source_chapters": 6,
  "source_characters": 42000,
  "filmable_events": 24,
  "target_episodes": 80,
  "supported_episodes": 12,
  "expansion_episodes": 68,
  "target_seconds": 120,
  "route": "original_expansion",
  "content_origin": "original_expansion",
  "message": "源材料约可支持 12 集……第 13 集起为原创扩写。"
}
```

`route=original_expansion` 时，`story/episode-map.jsonl` 中超过 `supported_episodes` 的集必须带 `content_origin=original_expansion`，并保留 `source_chapters` 作为可追溯锚点。`story/episode-budget.json` 记录 `arc_normalization`，说明故事弧被合并或重分区的章号。

## pipeline_state.json

```json
{
  "schema_version": "1.0",
  "current_stage": 1,
  "stages": [{"id": 1, "name": "环境与模型准备", "status": "pending", "attempts": 0, "input_sha256": "", "output_sha256": "", "reason": "", "next_action": ""}],
  "updated_at": ""
}
```

## 从集纲到剧本

阶段 4 的章卡用 `sequence`、`line_start`、`line_end` 和 `source_anchors` 将判断关联到章首、章中、章尾。章卡中的 `keep` 和 `reason` 为初步取舍。阶段 4 汇总全书后，以 `source-analysis/adaptation-triage.json` 记录各章的最终取舍。

第 5 阶段在 `story/episode-map.jsonl` 中逐行保存集纲，使用 `episode_id` 标识一集，`source_chapters` 引用章节索引里的整数序号。`open_payoff` 是本集开场如何承接，`hook` 是本集收尾，`info_state` 说明观众与角色的信息差。`content_origin` 取 `source_adaptation` 或 `original_expansion`；同一集的目标、转折和钩子组合在全季内不得重复。剧本、确认的对白和连戏状态按集号交接。

| 产物 | 下游读取方式 |
|---|---|
| `episodes/EPxxx/script.json` | `source_chapters` 指向本集取材，`estimated_seconds` 为集纲的预算。场景 `scenes[]` 带 `scene_id`、内外景、地点、时间、`geo`、`ambient_sound` 和 `beats[]`。每拍读取动作和 `dialogue[].speaker/text`，可选 `subtext` 供导演理解。 |
| 各集 `script.md` | 从该集 JSON 渲染的导演稿，包含空间地标、相对间距、轴线、主光与现场声。 |
| 各集 `continuity.json` | `changes` 给出本集公开事件与人物知情范围、关系、道具、造型的变化，`closing_state` 保存合并后的四张状态表。 |
| 各集 `viewer-review.json` | `readings` 保存每次盲读的复述、困惑和修订反馈，`remaining_issues` 保存末次复读仍发现的具体理解障碍。 |
| `story/continuity-ledger.json` | `episodes` 按集记录变化，`closing_state` 保存全季末状态。查询某一中途集的状态时，读取该集的 `continuity.json`。 |

## shot card

```json
{
  "shot_id": "EP001-S003",
  "scene_id": "EP001-SC001",
  "duration": 3.00,
  "shot_size": "close",
  "camera_angle_deg": 30,
  "camera_move": "fixed",
  "primary_action": "洪憨仙叫出马二姓名，嘴唇闭合",
  "characters": ["CHR-HH"],
  "props": [],
  "face_count": 1,
  "speaker_visibility": "in_frame",
  "lip_sync_method": "wav2lip_full_frame",
  "lip_sync": {
    "method": "wav2lip_full_frame",
    "engine": "Wav2Lip",
    "checkpoint": "wav2lip_gan.pth",
    "source_audio": "production/tts/EP001/L00.wav",
    "tempo": 1.0
  },
  "dialogue": [{
    "line_id": "L00",
    "speaker": "洪憨仙",
    "text": "马纯上先生。",
    "mode": "dialogue",
    "tts": {
      "engine": "IndexTTS-2.5",
      "ref": "hong",
      "voice_id": "VOICE-HONG-01",
      "voice_source": "VoxCPM2",
      "emotion_ref": "EMO-COLD-LAUGH",
      "tags": [],
      "duration": 2.4265,
      "path": "production/tts/EP001/L00.wav",
      "tempo": 1.0
    }
  }],
  "edit": {
    "role": "single",
    "sequence": 3,
    "cut_in": {"type": "action_cut", "match_on": "eyeline", "action_phase": "mid", "handle_frames": 8},
    "cut_out": {"type": "action_cut", "match_on": "gesture", "action_phase": "late", "handle_frames": 10},
    "screen_direction": "left_to_right",
    "axis_id": "EP001-SC001-AXIS",
    "audio_bridge": "j_cut",
    "ambience": "room_tone_continue"
  },
  "sound": {"environment": [], "action": [], "music": "", "sfx": ["SFX-EP001-001"]},
  "route": "ref2va",
  "acceptance": ["单人单脸", "口型 Wav2Lip", "ASR≥0.90"]
}
```

说明：

- 有对白时：`dialogue` 恰好 1 条；`face_count=1`；`characters` 只有说话人；`speaker_visibility=in_frame`；`lip_sync_method=wav2lip_full_frame`。
- `tts.engine` 只能是 `IndexTTS-2.5`（日常/字幕计时/情绪参考）或 `FishAudio S2-Pro`（句内含 `[laugh]`/`[whisper]`/`[sigh]`）。VoxCPM2 和 Qwen3-TTS 只用于 `production/voices/manifest.json`，不得写进台词的 `tts.engine`。
- `tts.voice_id` 指向角色音色库；`tts.emotion_ref` 指向通用演技情绪库。两者可同时出现，音色由角色库决定，情绪只覆盖表演。
- `sound.sfx` 可选引用 `production/sfx/plan.json` 的 `sfx_id`，用于耳光、玻璃碎裂、脚步、雨夜雷声等；字段缺失按旧项目处理。
- 无对白时：`dialogue=[]`；`lip_sync` 可省略；多人 master/OTS/反应镜仍要写 `edit`。
- `duration` 必须 ≥ `tts.duration + 0.5`，且在 3–15 秒内。
- 拆句时同一条 `line_id` 可出现两次，用 `part_index`/`part_count` 标记；校验时按 `line_id` 合并后再和剧本比对。

## production/voices/manifest.json

```json
{
  "status": "READY",
  "design_engine": "VoxCPM2",
  "voices": [{
    "voice_id": "VOICE-HONG-01",
    "character_id": "CHR-HH",
    "engine": "VoxCPM2",
    "description": "五十岁男声，沙哑偏低，语速慢，尾音下压，带旧式读书人的矜持。",
    "path": "production/voices/EP001/VOICE-HONG-01.wav",
    "reference_text": "基准干声文本",
    "contrast_group": "老年男声-沙哑低音",
    "status": "READY"
  }]
}
```

- 一个项目建 10–20 条强对比基准干声，配角必须固定复用，不允许每集临时换音色。
- `engine` 只能是 `VoxCPM2` 或 `Qwen3-TTS`；`description` 必须写年龄、性别、音高、音色、语速、口音/气质。
- 文件不存在或描述为空时阶段 11 阻塞。

## production/emotion-refs/manifest.json

```json
{
  "status": "READY",
  "emotions": [{
    "emotion_id": "EMO-COLD-LAUGH",
    "label": "冷笑",
    "description": "压着气的鼻腔冷笑，不带喜悦，尾音收干。",
    "path": "production/emotion-refs/EMO-COLD-LAUGH.wav",
    "intensity": "high",
    "status": "READY"
  }]
}
```

- 约 10 条强情绪真人参考，覆盖怒吼、哽咽、冷笑、气声威胁、狂喜、恐惧、哀求、讥讽、崩溃、压低怒意。
- 情绪库只影响表演，不能替换角色音色；文件缺失时阶段 11 阻塞。

## production/sfx/plan.json 与 manifest.json

```json
{
  "status": "DRAFT",
  "items": [{
    "sfx_id": "SFX-EP001-001",
    "episode_id": "EP001",
    "scene_id": "EP001-SC003",
    "kind": "foley",
    "engine": "MOSS-SoundEffect v2.0",
    "prompt": "一记清脆响亮的耳光，近距离，带少量衣料摩擦，无音乐。",
    "start_seconds": 4.2,
    "duration": 1.5,
    "sample_rate": 48000,
    "gain_db": -6,
    "path": "production/sfx/EP001/SFX-EP001-001.wav"
  }]
}
```

`production/sfx/manifest.json` 由阶段 16 生成，逐条记录 `sfx_id`、`engine=MOSS-SoundEffect v2.0`、`sample_rate=48000`、`duration≤30`、`path` 和 `status=READY`。`kind` 取 `foley`/`ambience`/`effect`。`timeline_scope=episode`，`start_seconds` 是所属 `episode_id` 分集时间线内的相对秒数（0 起算，不得超过本集时长）；旧合集全局秒数计划需按逐集帧数迁移为分集相对秒数后才可混音。旧项目没有该文件时阶段 16 直接跳过，不报错。

## coverage-plan.json

```json
{
  "episode_id": "EP001",
  "scenes": [{
    "scene_id": "EP001-SC003",
    "axis_id": "EP001-SC003-AXIS",
    "master_shot": "EP001-S011",
    "shots": [
      {"shot_id": "EP001-S011", "role": "master", "subject": "宴厅空间与四长随", "shot_size": "wide", "camera_angle_deg": 0},
      {"shot_id": "EP001-S012", "role": "single", "subject": "洪憨仙", "shot_size": "medium_close", "camera_angle_deg": 30},
      {"shot_id": "EP001-S013", "role": "single", "subject": "马二先生", "shot_size": "close", "camera_angle_deg": -30}
    ],
    "cuts": [
      {"from": "EP001-S011", "to": "EP001-S012", "type": "j_cut", "match_on": "sound", "handle_frames": 8, "reason": "环境声先入，切到洪憨仙单人"},
      {"from": "EP001-S012", "to": "EP001-S013", "type": "action_cut", "match_on": "eyeline", "handle_frames": 10, "reason": "洪憨仙说完，切马二抬眼"}
    ]
  }]
}
```

## qa/cuts

```json
{
  "cut_id": "EP001-C001",
  "from_shot": "EP001-S012",
  "to_shot": "EP001-S013",
  "cut_frame": 78,
  "type": "action_cut",
  "match_on": "eyeline",
  "handle_in_frames": 8,
  "handle_out_frames": 10,
  "screen_direction": {"from": "left_to_right", "to": "left_to_right", "ok": true},
  "eyeline": {"ok": true},
  "light": {"ok": true},
  "prop_state": {"ok": true},
  "audio": {"room_tone_continuous": true, "click": false, "gap_frames": 0},
  "status": "PASS"
}
```

## qa/lipsync

```json
{
  "shot_id": "EP001-S003",
  "line_id": "L00",
  "method": "wav2lip_full_frame",
  "face_count_min": 1,
  "face_count_max": 1,
  "mouth_visibility": 0.98,
  "tempo": 1.0,
  "asr_similarity": 0.97,
  "identity": "PASS",
  "artifacts": [],
  "status": "PASS"
}
```

## H3 编译产物

业务 `episodes/EPxxx/show.json` 不是 H3 的可执行合同。阶段 12/13 用 `h3_contract.py` 在项目根生成：

- `h3-EPxxx.show.json`：`schema_version=1`、`project`、`deliverable`、`defaults`、`canon`、`version_lock`、`shots`；路径相对项目根，`cover=false`。
- `h3-EPxxx.canon.json`：角色 `identity`/`voice`/`ref_images` 的唯一正本。
- `refs.sha256`：所有参考资产的冻结哈希；`version_lock.reference_pack_sha256` 指向该文件。
- `h3-smoke.show.json`：阶段 14 首轮样片的单镜头独立合同。

编译后必须通过 h3lite 原生 `h3_show_validate.py --strict --check-sha`。

## QA 与媒体证据

- `assets/generated/content-qa.json`：逐 `image_id` 记录 `single_subject`、`checks.{identity,shape,no_text_watermark,hands,scene_no_people}` 和 `approved_deviations`。
- `production/smoke/receipt.json`：`status` 为 `PASS`/`POST_DUB_REQUIRED`/`BLOCKED`，记录候选镜头、probe、首/中/尾帧、ASR、`audio_policy`、源 show 与提示词哈希。
- `production/tts/manifest.json`：逐句记录 `engine`、`voice_id`、`voice_source`、`emotion_ref`、`tags`、真实 `duration`、`path`；阶段 11 生成，阶段 16 以它为对白轨正本。
- `production/voices/manifest.json`：角色音色库，`engine` 限 VoxCPM2/Qwen3-TTS，含 `description` 和基准干声 `path`。
- `production/emotion-refs/manifest.json`：通用演技情绪库，含 `emotion_id`、`label` 和真人参考 `path`。
- `production/sfx/plan.json`：阶段 11/16 的中文拟音计划，`timeline_scope=episode`，每条 `episode_id` 对应本集 `start_seconds`，`gain_db=0` 有效，`duration≤30`、`sample_rate=48000`；`production/sfx/manifest.json` 记录生成结果和 `status=READY`。旧合集计划迁移时记录 `source_episode_start_frames`、`source_global_start_seconds` 和来源哈希。
- `qa/shots/*.json`：真实 ffprobe、帧抽样、ASR、`timing`、`lip_sync`、手部复核和最终 `status`；只有 `PASS`/`PASS_WITH_NOTES` 进入剪辑。
- `qa/cuts/EPxxx/*.json`：`from_shot`/`to_shot`、`cut_frame`、`type`/`match_on`、`handle_in_frames`/`handle_out_frames`、`screen_direction`/`eyeline`/`light`/`prop_state` 的 `ok`、`audio.room_tone_continuous`/`click`/`gap_frames` 和 `status`；方向、视线、道具或声音接缝失败不得 accepted。
- `qa/lipsync/EPxxx/*.json`：逐句 `method=wav2lip_full_frame`、`face_count_min/max=1`、`mouth_visibility≥0.90`、`tempo≤1.02`、`asr_similarity≥0.90`、`identity` 与 `artifacts`；阶段 15 写初始记录，阶段 16 Wav2Lip 后补齐。
- `qa/hand-review.json`：按 `shot_id` 记录手部/道具接触复核；`hand_error` 为软质检失败，必须显式记录。
- `qa/final-evidence.json`：`media_probe`、`frame_review`、`asr_review`（含数值 `similarity` 且≥0.88），视频哈希位于 `media_probe.probe.video_sha256`；逐集正本位于 `qa/postprocess/episodes/EPxxx/evidence.json`，合集正本位于 `qa/postprocess/final/evidence.json`。阶段 17 的审查回执绑定当前视频哈希，不读取 `PENDING_MODEL_REVIEW` 作为通过。

## 口型生成回执与交付时间轴

`production/lipsync/EPxxx/shot_id.json` 与同名视频成对发布。包含 `episode_id`、`shot_id`、`source`、`aligned_audio`、`source_sha256`、`audio_sha256`、`video_sha256`、`fingerprint`、`worker_sha256`、模型哈希、`width/height/fps/actual_frames`、`settings`、`mouth_only_blend_applied=true` 和 `status`。CUDA 证据为 `cuda_peak_allocated_mib` 与 `cuda_peak_reserved_mib`；单位是 MiB。

- `mouth_quality.method=perioral_texture_and_measured_lip_boundary_profile_sharpness_after_encoding`；`minimum_ratio` 对应配置阈值。
- 每个 `mouth_quality.samples` 包含 `frame`、`reference_source_frame`、`box`、`perioral_detail_ratio`、`lip_edge_detail_ratio`、原始及输出嘴唇轮廓、可测剖面数和 `detail_ratio=min(两项比例)`。每帧都须达标。
- `whole_roi_detail_ratio`、`lip_core_energy_ratio` 仅供诊断。
- `source_intro_repair` 包含 `status`、`replaced_frames`、`source_frame_indices`、原始逐帧检测结果与 `audio_timeline_changed=false`。
- `preserved_original_silent_frames` 记录满足实测静音和闭嘴条件、保留原像素的帧号。

`delivery/editing-sheet.json` 的 `schema_version=1.2`，记录 `episodes`、`shots`、按 `EPxxx/shot_id` 索引的 `trim`、`fps`、`actual_frames`、`duration`、`dialogue_source=aligned_per_line_tts`、`dialogue_lead_seconds`、`burn_subtitles`、`audio_routing` 与证据路径。`episodes` 每项记录本集视频、字幕、帧数、时长及在合集中的 `start_seconds`。正式文件为 `delivery/episodes/EPxxx.mp4`、`delivery/subtitles/EPxxx.srt`、`delivery/final.mp4` 和 `delivery/final.srt`；被替换的文件与证据进入 `backup/<版本>/`。

## asset record

```json
{
  "asset_id": "CHR-001",
  "kind": "character",
  "name": "",
  "description": "",
  "locked_phrases": [],
  "allowed_drift": [],
  "appearances": ["EP001-SC001"],
  "parent_asset_id": null,
  "prompt_path": "assets/prompts/CHR-001.json",
  "accepted_media": [],
  "qa": {"status": "pending", "notes": []}
}
```
