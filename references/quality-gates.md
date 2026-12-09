# 门禁与失败分类

## 硬门禁

以下项目确定性失败时阻断阶段：文件不存在、路径越界或为符号链接，JSON 无法解析，ID 重复或悬空，镜头缺字段、`duration` 不在 3–15 秒或台词按 `tts.duration+0.5` 放不进镜头（旧项目无 `tts.duration` 时才按 4.5 字/秒估算并给 WARNING），`dialogue.text` 与剧本不一致，提示词数量与镜头数不符，`characters`/`props` 引用悬空，H3 合同编译或原生校验不通过，输出文件无法读取，视频缺少合同要求的流或校验和不匹配，自然补帧超出 `-2…max(2,min(16,ceil(预期帧×0.08)))`，原生对白无 ASR 证据或相似度<0.80，样片未通过，交付目录含未列出文件或哈希不一致，已有相同配置任务仍在运行。

以下情况同样硬失败：对白镜头 `face_count≠1`、`characters` 不是恰好 1 个、`speaker_visibility≠in_frame`、`dialogue` 不是恰好 1 条、`line_id` 缺失或重复、`lip_sync_method≠wav2lip_full_frame`；`tts.duration` 缺失、`duration < tts.duration + 0.5` 或 `duration` 不在 3–15 秒；`tts.tempo`/`lip_sync.tempo` >1.02；`edit` 字段缺失、handle<6 帧、切点落在 handle 外、相邻同景别同角度、方向翻转没有 `reverse_angle` 标记；`qa/cuts` 缺失或方向/视线/道具/声音接缝失败；逐句 ASR<0.90 或成片 ASR<0.88；Wav2Lip 输出检测到 0 张或 >1 张脸。

音频路由的硬失败：`tts.engine` 不是 `IndexTTS-2.5` 或 `FishAudio S2-Pro`；把 VoxCPM2/Qwen3-TTS VoiceDesign 写进台词 `tts.engine`；带 `[laugh]`/`[whisper]`/`[sigh]` 却不是 Fish；出现三种之外的语气标签；`voice_id`/`emotion_ref` 引用不存在或参考 wav 缺失；角色音色库 `engine`、`description`、`path` 不合格；情绪库 `label` 或 `path` 缺失；`production/sfx/plan.json` 的 `sfx_id` 重复、中文提示词为空、`duration>30`、`sample_rate≠48000` 或音效文件缺失；MOSS-SoundEffect 生成失败；音色、情绪、TTS 或音效路径越出项目目录。`validate` 会独立校验已存在的音色库、情绪库和拟音计划，不需要重跑阶段 11。

阶段 4/5 的硬门禁还包括：全季“目标+转折+钩子”重复、故事弧无法归一化覆盖入选章节、集数超过源材料承载力却未标 `original_expansion`。阶段 9 的 `content-qa.json` 缺失或 `no_text_watermark` 未通过时阻断；`title.png`/`end.png` 永不进入参考包、manifest、checksums 或导出。

## 软门禁

以下问题输出 `WARNING`/`PASS_WITH_NOTES`，交给内容审查或人工复核：人物脸部漂移、手部接触、表演节奏、语义保真、情绪强度、构图审美、对白自然度、背景文字可读性、镜头切点是否最好、音色是否足够区分、情绪参考是否过火、音效是否盖过对白。旧项目缺少 `production/voices/plan.json`、`production/emotion-refs/manifest.json`、`production/sfx/plan.json` 或沿用 `CosyVoice3` 等旧引擎时，只给迁移提示，不把缺失的新字段当硬错误；但一旦文件存在，就必须通过对应合同。手部互动镜头缺少 `qa/hand-review.json` 时写 `hand_review_missing`；发现多余手指写 `hand_error`，不得静默接收。切点节奏是否最好、动作交接是否自然、Wav2Lip 嘴角/牙齿是否有轻微伪影、表演是否连贯，写 `WARNING`/`PASS_WITH_NOTES`；但“多人同框对白”“锁最大脸”“加速台词”不是软问题，直接硬失败。

编剧阶段分别检查可验证的来源、集数、场景与对白字段，以及需要读剧本判断的叙事问题。第 6 阶段的观众盲读记录观众看到的转折、困惑和有意留到后续的悬念。用这份反馈修订明确的因果缺口，评分仅作为创作参考。

## 失败分类

| 类别 | 证据 | 恢复动作 |
|---|---|---|
| `input` | 原文缺失、章节索引损坏、缺少用户规格 | 修复输入，重跑当前阶段 |
| `provider` | API 4xx/5xx、模型不可用、额度不足 | 按路由切换，记录 provider 与错误 |
| `schema` | 模型返回无法解析或缺必需字段 | 用同一输入重试一次，随后缩小请求或人工修复 |
| `reference` | 参考文件缺失、哈希不匹配、主体映射错误 | 修复资产或引用，不改变镜头归属 |
| `runtime` | GPU、显存、页面文件、ComfyUI 或 ffmpeg 问题 | 先体检、换 profile 或切回退后端 |
| `media` | 黑帧、静态、无音频、时长异常、容器损坏 | 只重跑失败镜头，单次只改一个变量 |
| `continuity` | 身份、服装、方向、道具状态跨镜不一致 | 回查 canon 和首尾帧，必要时重做受影响镜头 |
| `edit` | 切点落在 handle 外、方向翻转、视线错位、道具换手、环境声断裂 | 回查 coverage plan 和相邻镜头，重做受影响镜头或调整入出点 |
| `lipsync` | 对白镜头多脸、Wav2Lip 锁错脸、嘴部遮挡、逐句 ASR 低、嘴唇撕裂 | 重生成单人 H3 镜头，重跑该句 Wav2Lip，不改整片 |
| `voice` | 音色库 engine/描述/文件不合格、voice_id 悬空、情绪参考缺失 | 重做该角色基准干声或情绪参考，不临时改台词 |
| `tts_route` | 普通句误走 Fish、语气标签句误走 IndexTTS、标签非法 | 按句改回 IndexTTS-2.5 或 FishAudio S2-Pro，只重跑该句 |
| `sfx` | 中文提示词为空、时长>30 秒、采样率不对、音效缺失或混音失败 | 重写该条 MOSS-SoundEffect 提示词或只重跑该音效 |
| `delivery` | 清单、字幕、响度、校验和或路径不一致 | 修复交付阶段，不重做上游创作 |

## 重试边界

同一输入和同一参数最多自动重试 2 次。每次重试写入 `recovery-log.jsonl`。改变模型、参考图、时长、分辨率、声音策略或收费路由时，建立新的 `attempt_id`，不得覆盖旧结果。
