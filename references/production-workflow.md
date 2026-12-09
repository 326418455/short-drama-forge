# 分阶段制作规范

## 1–3 环境、路由和初始化

运行 `h3_doctor.py`、`h3_plan.py` 和 `h3_preflight.py`（存在时），探测当前环境，并通过 SSH 检查 233 上的 GPU、Ollama、ComfyUI、模型和节点。注册 OpenCode 主路由、aili 次路由、ChatGPT 第三路由与 233 最后回退路由，写入 `runtime/environment.json` 和 `runtime/toolchain.json`。然后复制原著到 `source/novel.txt`，计算 SHA-256，建立章节索引，冻结项目目录与交付规格。

## 4–6 原著分析、分集和剧本

从全书到逐集剧本采用内置 `references/write-screenplay/` 编剧规范。阶段 4 按章节索引读完整部小说，为每章建立节拍卡并记录选材理由；同时按章数、字数、可拍事件数写入 `source-analysis/capacity-assessment.json`，估算源材料能支持多少集。阶段 5 先确定人物、服装、道具及空间设定，再按目标集数编排故事弧和集纲。目标集数超过源材料承载力时，路线自动标为 `original_expansion`，超出 `supported_episodes` 的集数标 `content_origin=original_expansion`，只能沿用原著人物、世界规则和因果写新冲突，不得冒充原著事实。每批集纲都携带 `prior_episodes`，并对全季做“目标+转折+钩子”重复检测；故事弧重叠或缺漏由 `normalize_arcs` 按章号确定性重分区并记录修复。阶段 6 按集回读来源章节，把动机、转折写成观众看得到的行动或听得到的对白，逐集保存剧本、盲读反馈和连续性账本。

单集试拍围绕一个完整的戏剧冲突写导演视听本。多集项目用分卷预算、上集悬念的兑现和逐集账本维持长线。所有写作、盲读和修订均经 OpenCode 优先、aili 其次、ChatGPT 第三的文本路由及已配置的回退处理。运行步骤和文件位置见[阶段 4–6 执行手册](stage-playbook.md#screenplay-flow)。

## 7–9 视觉设定、提示词和资产图

建立角色、场景、道具、声音和连戏锚点的唯一清单。每个资产有稳定 ID、别名、出场范围、父资产和允许变化。角色参考拆成脸部特写与去头身体两条独立 `image_id`，一图只承担一个主体和一个用途，不用多视图拼版混绑脸和身体；场景提示词使用无人广角建立镜头，前景/中景/后景/出入口/地面/墙面和陈设相对位置完整；道具提示词使用白底单品产品图并写清具体形状。具体模板见 [prompt-playbook.md](prompt-playbook.md)。

资产图生成后写入来源、参数、哈希、用途和 QA 状态。候选图与正式采用图分开。每张参考图必须只有一个主体承担一个角色/用途；角色脸和身体分成两条 `image_id` 记录，不用多视图拼版。`assets/generated/content-qa.json` 逐图记录脸/体型/年龄、道具具体形状、场景是否有人、文字水印和手部检查；有文字或水印的图先裁除再进 H3 参考包。文字与制作圣经冲突时重做，或在 QA 中由批准人显式记录偏差。图片失败只重试失败资产，改变一个变量并写入恢复日志。

## 10–12 预演、分镜和视频提示词

先用 Blender 或 h3-whitemodel 生成走位、机位、遮挡和动作参考，再建立镜头表。每个镜头有 `shot_id`、3–15 秒、场景、角色、道具、按路由需要的首帧/尾帧、主动作、主运镜、声音、H3 路由和验收条件。动作与视线遵守轴线和方向连续。

每个场景先写 `coverage-plan.json`：一个 master 建立空间，再排 singles、OTS、inserts、reactions。每个镜头还要有 `edit` 切点合同：`role`、`sequence`、`cut_in`/`cut_out`（类型、`match_on`、`action_phase`、`handle_frames`）、`screen_direction`、`axis_id`、`audio_bridge`、`ambience`。相邻镜头必须差 30° 以上或一个景别，不允许同景别同角度直切；切点落在动作中段，前后各留至少 6 帧 handle；场景内环境声连续，换场用 J-cut 或 L-cut。

一个 H3 段落只写一个机位，不写“切到”“切回”，内部不再分子镜头。需要多机位就生成多条片段，在阶段 16 按 `edit` 合同剪。段落 3–15 秒，台词按 TTS 真实时长计时。

有对白的镜头必须一人一句：`face_count=1`、`characters` 只有说话人、`speaker_visibility=in_frame`、`lip_sync_method=wav2lip_full_frame`。多人画面只能做无对白的 master、OTS、反应或插入镜。先跑 IndexTTS 逐句音频，镜头时长 = TTS 时长 + 0.5 秒（前 0.2、后 0.3），最短 3 秒、最长 15 秒；超过 15 秒按标点拆成两句两镜，不允许 atempo 加速。

视频提示词按 H3 方言写时间线、动作完成态、镜头、对白、OS/VO、环境声和参考映射，每段只保留一个主动作和一个主要运镜。提示词里必须写清“画面中只有说话人一人、没有第二个人、没有其他人说话、没有字幕”；手部互动写明 `hand_constraints`。

## 13–15 生成前校验、视频生成和失败恢复

生成前同时校验结构、镜头字段、完整台词、`edit` 合同、单人单脸规则、TTS 时长、参考文件、模板、长度、成本、磁盘、重复任务、原生音频策略和 `show.json`/`canon.json`。业务 `episodes/*/show.json` 先由 `h3_contract.py` 编译为项目根的 `h3-EPxxx.show.json`、`h3-EPxxx.canon.json` 和 `refs.sha256`，再交给 h3lite 原生校验器 `h3_show_validate.py --strict --check-sha`。

视频生成前必须通过 single-shot smoke：只生成一个 3–5 秒、单人单脸、单说话人的中文对白镜头，独立写入 `production/smoke/`。样片必须同时通过媒体容器、首/中/尾抽帧和 Whisper/ASR 对白比对（相似度≥0.80）才允许批量；低于阈值时自动切 `post_dub`。失败时只改提示词→参考图→路线→参数中的一个变量并写 `qa/recovery-log.jsonl`，不提交整批。

质检按提示词、参考包、模型路线、参数、环境五层定位问题。阶段 15 用 ffprobe 读取真实时长/帧数/音轨，按 H3 规则 `-2 ≤ 实际帧−预期帧 ≤ max(2, min(16, ceil(预期帧×0.08)))` 判定自然补帧，并在接受前写入显式补帧接收记录。多人物镜头只允许存在于无对白的 master/OTS/反应/插入镜；有对白的镜头出现 `face_count≠1` 直接失败。对白镜头必须逐帧检查人脸数量、嘴部可见度，并写 `qa/lipsync/EPxxx/*.json`。每个切点写 `qa/cuts/EPxxx/*.json`，检查屏幕方向、视线、光位、道具状态和声音接缝。手部互动镜头读取 `qa/hand-review.json`，多余手指写 `hand_error` 软质检。画面静帧、黑帧、身份漂移、动作未完成、无音频和字幕越界都必须记录。每轮只改变一个变量，保留旧文件和 attempt manifest，只把通过 QA 的版本标记为 `accepted`。

## 16–18 后期、验收和交付

阶段 16 按 `project.json` 的选中集或集数读取全部 `episodes/EPxxx/show.json`，逐镜核对当前 QA 与视频哈希。镜头以 `EPxxx/shot_id` 为键，按本集的 `edit.sequence` 排序并按帧裁剪。每个对白镜头将实测 TTS 补前 0.2 秒静音并补齐源视频长度，写入 `production/tts-aligned/EPxxx/shot_id.wav`；Wav2Lip 与最终对白轨都使用该音频，再按相同入出帧裁剪。保留原画幅、帧率与帧数，不叠加 H3 原生对白，也不靠加速配音修正时长。

口型输出只回贴实测原嘴唇与生成嘴唇轮廓的并集，保留嘴周皮肤、胡须、鼻子和眼睛。`postprocess.face_restore_enabled` 可启用已配置的恢复模型，并以原始清晰脸部作为上下文。逐帧检测使用独立的人脸关键点确认 SFD 候选，不按最大脸选择；远景可逐候选裁剪复核。编码后独立检测实际嘴唇轮廓，沿原始与输出轮廓的法线采样亮度剖面，用中心梯度峰值除以局部对比度测量边缘宽度。嘴周纹理和嘴唇边缘的两个相对比例均须达到 `minimum_mouth_detail_ratio`，每一帧都要通过。整块嘴部方差与嘴唇核心梯度能量只作诊断，因为张嘴、闭嘴会改变牙齿边缘。

实测静音窗口的 RMS<0.001、峰值<0.005，且原嘴部开口小于嘴宽的 0.06 时，保留原始闭嘴像素。若仅片头短暂缺少可用嘴部，`repair_invalid_intro_enabled` 可用第一个实测完整嘴部帧替换该片头；默认最多 0.5 秒且不超过本镜头的 25%，记录每一帧对应的原始帧号。原素材保留，帧数与对白时间轴不变。中间或结尾缺失、没有完整嘴部帧、片头超限时必须失败并修复源镜头。

逐句口型回执绑定源视频、对齐音频、配置、模型与适配器指纹；旧回执不能验证新视频。远端工作器核验上传文件与模型哈希，完成后重新读取编码视频，并记录 CUDA 的峰值分配量和保留量。GPU 并发按当前可用显存与真实任务峰值选择；采样的 `nvidia-smi` 最大值可能漏掉短时分配峰值，不能单独用于放大并发数。

字幕优先使用与台词逐字一致的真实 TTS 词级时间戳；没有词级时间戳时使用实测逐句时长，记录 `measured-tts-duration`，不编造词级对齐。默认将同一份 ASS 字幕烧录进画面，并自动输出分集 SRT 与合集 SRT。镜头只编码一次，分集及合集画面按同一顺序直接拼接；对白用 PCM 采样拼接，避免累积 AAC 填充误差。拟音读取 `production/sfx/plan.json`，`timeline_scope=episode`，按本集的 `start_seconds` 和 `gain_db` 混入；0 dB 是合法设置。旧合集音效计划只有在逐集帧数证明原起点时才能迁移为分集时间，保留来源哈希与转换记录。输出 48 kHz、单条≤30 秒，混音后做响度处理。

正式输出为 `delivery/episodes/EPxxx.mp4`、`delivery/subtitles/EPxxx.srt`、`delivery/final.mp4`、`delivery/final.srt` 与 `delivery/editing-sheet.json`。逐集媒体/抽帧/ASR 证据在 `qa/postprocess/episodes/EPxxx/`，合集证据在 `qa/postprocess/final/`，兼容索引为 `qa/final-evidence.json`。逐句 ASR≥0.90、成片 ASR≥0.88，视频与音频时长必须匹配。缺失任何选中镜头或任何检查失败时保留当前交付；所有新成片、中间文件与证据一起发布，旧版本进入 `backup/<版本>/`。H3 自带的粗剪预览只写入 `production/h3-preview/EPxxx/`。

最终审查覆盖剧情、连戏、画面、声音、字幕、时长、容器和文件完整性，并绑定当前成片哈希。只有 `PASS` 或 `PASS_WITH_NOTES` 才允许导出，`PENDING_MODEL_REVIEW` 阻塞。交付包必须包含成片、字幕、manifest、校验和以及未解决项，不包含 `title.png` 或 `end.png`。

