# 18 阶段流水线合同

项目是一个可恢复状态机。阶段状态只能是 `pending`、`running`、`passed`、`blocked`、`failed`、`skipped`。`blocked` 和 `failed` 必须记录原因、最后尝试时间、尝试次数和下一步。

新项目（`layout_version: "2.0"`，默认）将每个阶段的生成物与 `stage-result.json` 独立放入带编号的阶段目录（`01-environment/` 至 `18-delivery/`），根目录仅保留 `project.json`、`pipeline_state.json`、`backup/`、`archive/`。既有 v1 项目自动兼容原有相对路径。

| 阶段 | 阶段目录（v2） | 输入 | 正式产物 | 完成条件 |
|---|---|---|---|---|
| 1 | `01-environment/` | 操作系统、GPU、磁盘、Python、ffmpeg、ComfyUI | `01-environment/environment.json` | 资源、路径、版本可追溯，缺失项明确 |
| 2 | `02-toolchain/` | 环境报告、用户配置、环境变量 | `02-toolchain/toolchain.json` | 文本、图片、视频、音色库、主配音、句内表演、拟音、配乐均有主路由与回退路由 |
| 3 | `03-init/` | 小说文件、项目参数 | `project.json`、`pipeline_state.json`、`03-init/source/novel.txt`、`03-init/source-index.json`、`03-init/chapters/ch-NNN.json` | 来源哈希、章节边界、目录、画幅、时长和交付规格冻结 |
| 4 | `04-source-analysis/` | 逐章正文、章节索引 | `04-source-analysis/chapters/ch-NNN-analysis.json`、`novel-analysis.json`、`adaptation-triage.json`、`capacity-assessment.json` | 每一章有节拍卡，能追溯本章事件与改编取舍；给出源材料可支持集数和扩写路线 |
| 5 | `05-episode-planning/` | 全书章卡和取舍、项目集数和时长 | `05-episode-planning/` 下的 `story-bible.json`、`production-bible.json`、`adaptation-strategy.json`、`episode-budget.json`、`episode-map.jsonl` | 集数预算与合同相符，每集有来源章节、核心冲突、剧情转折和悬念承接；全季无重复“目标+转折+钩子”，故事弧已归一化，扩写集有 `content_origin` |
| 6 | `06-script/` | 逐集大纲、对应章节正文、前置制作圣经、上集收尾状态 | `06-script/EPxxx/{script.json,script.md,continuity.json,viewer-review.json}`、`06-script/continuity-ledger.json` | 按集交付可拍剧本、盲读反馈和连续性记录，结构化剧本可供下游读取 |
| 7 | `07-visual-setup/` | 剧本、前置制作圣经、人物和场景清单 | `07-visual-setup/canon.json`、`catalog.json`、`EPxxx/visual-bible.json` | 角色、场景、道具、声音、连戏锁和复用关系明确 |
| 8 | `08-asset-prompts/` | 资产清单、模型语言、参考槽位 | `08-asset-prompts/assets.jsonl` | 角色脸/身体分开的 `image_id`、场景空镜、道具白底提示词可直接执行 |
| 9 | `09-asset-images/` | 资产提示词、图片路由 | `09-asset-images/images/*.png`、`manifest.json`、`content-qa.json`、`asset-content-review.json` | 每个 `image_id` 有稳定 ID、来源、哈希、用途和逐图 QA；不含 `title.png`/`end.png` |
| 10 | `10-previs/` | 资产、分镜草案、场景布局 | `10-previs/previz-manifest.json`、`EPxxx/previz-layout.json` | 走位、机位、遮挡、动作方向可审看 |
| 11 | `11-storyboard/` | 剧本、预演、视觉圣经 | `11-storyboard/EPxxx/{shot-list,show,coverage-plan}.json`、`voices/`、`emotion-refs/`、`tts/`、`sfx/plan.json` | 每镜有 ID、3–15 秒、`edit` 切点合同、单人单脸对白、TTS 时长、逐句音频路由、音色/情绪引用、拟音计划、参考、手部约束和验收；至少一个 `smoke_candidate` |
| 12 | `12-video-prompts/` | `show.json`、`canon.json`、H3 路由 | `12-video-prompts/EPxxx/*.txt`、`index.json`、`h3-EPxxx.{show,canon}.json`、`refs.sha256` | 每镜恰好一条提示词，单机位、一个主动作、一个主运镜、逐字对白与声音；对白镜头写明只有说话人一人 |
| 13 | `13-preflight/` | 全部规格、资产、环境报告 | `13-preflight/preflight.json`、`13-preflight/h3-preflight.json` | 业务合同已编译并通过原生 `h3_show_validate.py --strict --check-sha` |
| 14 | `14-generation/` | 预检、编译后的 H3 合同 | `14-generation/smoke/`、`14-generation/videos/EPxxx/`、`14-generation/show_manifest.json`、`h3-preview/` | 单镜样片先过媒体/帧/ASR，再批量；音频策略写入 manifest |
| 15 | `15-qa/` | 逐镜视频、参考包、验收条件 | `15-qa/shots/*.json`、`cuts/EPxxx/*.json`、`lipsync/EPxxx/*.json`、`hand-review.json`、`recovery-log.jsonl` | ffprobe/帧/ASR/补帧/口型/切点/手部均有结论；对白镜头全程单脸 |
| 16 | `16-postprocess/` | 选中集全部通过 QA 的镜头和音频 | `16-postprocess/delivery/{episodes/EPxxx.mp4,subtitles/EPxxx.srt,final.mp4,final.srt,editing-sheet.json}`、`tts-aligned/`、`lipsync/`、`lipsync-qa/`、`evidence/`、`sfx/` | 按帧与采样剪辑；口型、对白与字幕共用对齐 TTS；逐句/逐集/合集均核验；全部通过后发布并备份旧版本 |
| 17 | `17-review/` | 成片、编辑单、QA | `17-review/content-review.json`、`17-review/final-review.json` | 只接受 `PASS`/`PASS_WITH_NOTES`；媒体证据和数值 ASR 齐备 |
| 18 | `18-delivery/` | 通过审查的文件 | `18-delivery/manifest.json`、`18-delivery/checksums.sha256` | 18 阶段全部 passed，交付目录只含已验收版本，清单与校验和闭合 |

## 关键不变量

- `project.json` 是项目级配置唯一正本，`show.json` 是镜头调度唯一正本，`canon.json` 是身份、服装、声音和参考槽位唯一正本。
- 所有路径相对项目根。跨磁盘文件必须 staging 到项目目录。拒绝符号链接和越界路径。
- 每个镜头只允许一个 `primary_action` 和一个 `camera_move`。动作戏以动作事件拆镜，不用后期变速掩盖动作缺失。
- `native` 音频镜头必须有音频流和数值 ASR（相似度≥0.80）。独立配音是后期轨道，不能冒充 H3 原生对白；`post_dub` 合成只取原片画面和配音轨，不叠加原生对白。对白镜头走 `wav2lip_full_frame` 时，阶段 15 把原生 ASR 标为延后，阶段 16 用 IndexTTS 单句音频重绘后逐句复核≥0.90。
- 同一角色跨镜复用 `subject_id`、身份描述、服装描述和声音描述。变化写入 `allowed_drift`。每张参考图只承担一个主体/用途。
- 一句台词只对应一个对白镜头：`dialogue` 恰好 1 条、`face_count=1`、`characters` 只有说话人、`speaker_visibility=in_frame`、`lip_sync_method=wav2lip_full_frame`。多人画面只能无对白。
- 先有 IndexTTS 逐句音频，再有 H3 镜头时长；`duration = max(3.0, tts.duration + 0.5)`。台词放不下时延长 H3 或拆句，不允许 `atempo>1.02`。
- 台词音频路由是二选一：IndexTTS-2.5 或 FishAudio S2-Pro。VoxCPM2/Qwen3-TTS 只建角色音色库；`voice_id` 决定音色，`emotion_ref` 只追加表演；`[laugh]`/`[whisper]`/`[sigh]` 只允许出现在 Fish 句。
- 拟音/环境声统一由 MOSS-SoundEffect v2.0 生成，48 kHz、中文提示词、单条≤30 秒；混音以对白为锚点，音效不得盖过台词。旧项目没有 `production/sfx/plan.json` 时跳过拟音，不报错。
- 一个 H3 片段只允许一个机位；需要多机位就生成多条片段，按 `edit` 合同在阶段 16 剪。
- 每个切点必须有 `qa/cuts/EPxxx/` 证据：方向、视线、光位、道具、声音接缝；每个对白镜头必须有 `qa/lipsync/EPxxx/` 证据：单脸、嘴部可见、tempo、逐句 ASR 和绑定当前视频的清晰度回执。旧镜头没有 `edit` 时也不能跳过口型验收。
- 成片、字幕、口型与证据只在固定路径保留当前版本，替换前将旧文件转入 `backup/<版本>/`；发布失败恢复所有旧版本。自动分集不允许漏镜头或跨集同名镜头相互覆盖。
- 手部互动镜头必须有 `hand_constraints`；`qa/hand-review.json` 的 `hand_error` 作为软质检失败显式记录，不静默接收。
- 自然补帧窗口为 `-2 ≤ 实际帧−预期帧 ≤ max(2, min(16, ceil(预期帧×0.08)))`；正补帧需要显式接收记录才能接受。
- 失败重跑保留旧文件，新版本写入新的 `attempt_id`，manifest 只把通过 QA 的版本标记为 `accepted`。样片失败时只改一个变量，不提交整批。
- `title.png` 和 `end.png` 不是正式资产或交付物：阶段 9 不生成，阶段 18 不写入清单或校验和，导出时忽略旧项目中的同名文件。镜头首尾帧不受此限制。

## 恢复规则

1. 读取 `pipeline_state.json`，定位最后一个 `running`、`failed` 或 `blocked` 阶段。
2. 检查该阶段的 `stage-result.json`、输入哈希和输出哈希。
3. 输入未变化且输出通过门禁时将阶段标为 `passed`，不重复调用模型。
4. 输入变化时从该阶段顺序重跑下游。旧版本移入 `archive/<UTC 时间>/`。
5. GPU 任务使用 `show_manifest.json` 和单镜 manifest 续跑。相同配置仍在运行时返回原任务 ID。
