# 18 阶段执行手册

阶段 4–6 使用内置 `references/write-screenplay/` 全书改编与导演视听本流程；制作环节统一采用结构化资产、阶段责任、连戏锁、show/canon 合同、预检与恢复机制。每个阶段只写自己的正式产物，后续阶段通过稳定 ID 引用。

## 阶段 1：环境与模型准备

**输入**：当前操作系统、Python、GPU、显存、内存、交换空间、磁盘、ffmpeg、ComfyUI、模型目录和自定义节点。

**执行**：运行 `h3_doctor.py --json`，记录 GPU 进程、页面文件、模型扫描和节点扫描。检测 OpenCode/aili/ChatGPT 文本 API、Sunburst/Flare 新生图 API 和旧 `gpt-image-2.6` 回退 API、音频环境、Blender、Whisper 和本地字体。把 `root@192.0.2.20` 作为图片回退，按 Qwen-Image 2.1、Z-Image Turbo、FLUX.1-dev 的顺序处理，不把凭据写入项目产物。

**产物**：`runtime/environment.json`，包括版本、绝对路径、可用能力、风险、扫描时间和报告哈希。

**硬门禁**：Python 不可用、项目盘不可写或目标输出盘空间不足时阻断。显存不足、没有 Blender 或缺少某个可选音频模型写 WARNING。

**恢复**：先修环境或切换到远程/API 后端，再只重跑本阶段。

## 阶段 2：设置模型或工具

**输入**：阶段 1 报告和用户指定模型。

**执行**：建立任务到后端的路由表。文本依次使用 OpenCode 的 `deepseek-v4.1-flash`，再使用阿里云 MaaS（aili）的 `deepseek-v4.1-flash-1017`，最后使用 ChatGPT 的 `gpt-6.2-astra`、`gpt-6.2-sol`；四个云端模型都失败后才通过 SSH 调用 233 上的 Ollama `qwen3:32b`。图片优先使用 `https://ai.fukoai.xyz/v1/images/generations` 的 `gpt-image-2.6-sunburst`，失败后使用 `gpt-image-2.6-flare`，两者均为 `quality=max`；再回退到旧 `gpt-image-2.6`，三个云端模型均不可用时才通过 SSH `192.0.2.20` 使用 Qwen-Image 2.1、Z-Image Turbo 或 FLUX.1-dev。视频按 T2VA、I2VA、FL2VA、Ref2VA 选择。音频固定为“音色库→主配音→句内表演→拟音→配乐”：VoxCPM2 或 Qwen3-TTS VoiceDesign 建角基准干声，IndexTTS-2.5 配日常对白与情绪参考，FishAudio S2-Pro 只接 `[laugh]`/`[whisper]`/`[sigh]` 句内爆发，MOSS-SoundEffect v2.0 出 48 kHz 拟音/环境声，ACE-Step 1.5 出配乐。记录模型名、尺寸限制、原生音频能力、参考图能力、单段时长、可用命令和预计成本。

**产物**：`runtime/toolchain.json`。

**硬门禁**：每个任务类型必须有主路由或明确的 `blocked` 原因。默认凭据从 skill 的 `config.local.jsonc` 读取，环境变量可覆盖，项目产物不保存凭据。

## 阶段 3：初始化设置

**输入**：小说文件、项目名、集数、章节范围、画幅、语言、单集时长和风格。

归档原文到 `source/novel.txt`，计算 SHA-256，建立章节索引并保存每章正文。建立 `project.json`、`pipeline_state.json` 和项目目录，记录项目的叙事类型、美术风格、提示词语言、语速和交付版本。压缩改编使用配置的目标集数。用户指定一章一集时，按章节数确定集数。

**产物**：项目合同和章节索引。

**硬门禁**：索引章节边界不能重叠或断裂。输入修改后必须重建索引。

<a id="screenplay-flow"></a>

## 阶段 4　原著分析与选材

读取阶段 3 的章节索引和逐章正文。按原文顺序建立节拍卡，长章分段读完再归纳。每张卡应能回答“谁采取了什么行动，改变了什么，章尾留下什么”，并区分原著事实、人物掌握的信息、道具状态和改编建议。回查原文的开头、中段、结尾，避免把细纲或模型推测当作已经发生的事。

按人物、伏笔和因果联系汇总全书。压缩模式记录保留、合并、浓缩与删节的理由，例如两场试探戏功能相同时可合并，但必须保留让后续揭示成立的那次信息转移。一章一集模式按原章顺序提纯，保留各章的戏核和结尾。逐章卡保存在 `source-analysis/chapters/ch-NNN-analysis.json`，全书结论和取舍保存在 `source-analysis/novel-analysis.json`、`source-analysis/adaptation-triage.json`。同时写入 `source-analysis/capacity-assessment.json`：章数、字数、可拍事件数、可支持集数、目标集数与 `route`（`compress` / `original_expansion` / `one_to_one`）。目标集数超过可支持集数时，明确写出“第 N+1 集起为原创扩写”，不得把扩写冒充原著。完成时应能按来源章号追溯全书各章。[章卡与压缩决策](write-screenplay/chapter-cards.md)

## 阶段 5　故事开发与分集 / 集纲

使用阶段 4 的章卡、取舍、人物和世界观，读取 `project.json` 中的语言、画幅、目标集数和单集时长。先建立故事设定与制作圣经。人物写明目标、矛盾和声线，造型和道具区分固定特征与剧情触发的变化，场景明确可拍的物理空间。这份前置设定供编剧使用。第 7 阶段负责生成正式资产 ID 与参考关系。

单集试拍围绕一个核心冲突取材。多集压缩改编先给故事弧分配集数，再展开逐集大纲。一章一集模式按顺序使用对应的原章。每集指向来源章号，交代人物目标、阻碍、转折、高潮、集末悬念和预计秒数。非首集交代上集悬念如何兑现。支线合并时检查原有伏笔是否仍在揭示之前出现。最终集数要与项目合同相符。自动模式按项目参数和原文完成取舍，无需逐集等待确认。

每批集纲请求都携带 `prior_episodes`（集号、标题、目标、转折、钩子），禁止与已定集纲重复同一组“目标+转折+钩子”。全部集纲写完后再次做全季重复检测，完全重复或近似重复直接失败。故事弧先按章号排序；模型给出重叠、缺漏或越界时，`normalize_arcs` 按入选章号确定性重分区，把修复写入 `story/episode-budget.json` 的 `arc_normalization`。`capacity_assessment.route=original_expansion` 时，超过 `supported_episodes` 的集标记 `content_origin=original_expansion`，仍须给出来源章锚点，便于每集追溯。

正式产物为 `story/story-bible.json`、`story/production-bible.json`、`story/adaptation-strategy.json`、`story/episode-budget.json`、`story/episode-map.jsonl`。[集数预算、悬念承接和前置设定](write-screenplay/episode-planning.md)

## 阶段 6　单集剧本

按集纲顺序逐集动笔。回读本集来源章节，带入制作圣经、上集实际结尾和已发生的状态变化。以具体子空间分场，先交代能辨认的地标、人物位置、轴线和主光，再写动作和对白。把关键心理变化变成可拍的因果，例如对方刚说出藏钱的地点，正在缝衣的角色便停下手里的针。由题材和语言决定对白节奏，留出听者反应和动作所需时间。中文对白一律采用现代口语化大白话（古装或历史原著同样将文言与书面语转译为自然现代口语，仅留必要称谓与器物名），允许符合情绪的停顿、省略和抢话；适当使用大众易懂的现代网络热词，每集严格控制在 0–1 次，不堆砌、不生硬玩梗。

集纲标记 `content_origin=original_expansion` 时，只沿用原著人物、世界规则、时代和因果写新的可拍冲突，不把原创情节说成原著事实，也不改写既有结局；`source_adaptation` 的关键事实要能在来源章找到依据。剧本 `script.json` 保留 `content_origin`，供后续审查区分原著与扩写。

可听对白注明说话人，环境声、动作声和导演注记分别记录。角色只能依据自己掌握的信息行动；若安排观众先于角色知情，用画面或声音交代相应线索。对跨段伤势、湿衣、左右手持物或动作余势留下承接提示，交给第 11、12 阶段确定正式镜头、时码和 H3 提示词。

**对白覆盖**：写对白时同时标 `line_id` 和 `coverage`。默认 `coverage=single`：一句台词只给说话人一张脸；需要双人反应时，另写一个无对白的 reaction 拍。不要把两个人的对白写进同一个镜头，也不要把台词写成“画外音 + 双人同框”来省镜头。每句台词在阶段 11 会单独生成一条 H3 单人镜和一条 IndexTTS 音频。

写完每集后，用相同的 OpenCode → aili → ChatGPT 文本路由做一次观众盲读。只提供观众已经知道的前情和本集能看见、听见的内容，检查新观众能否复述人物选择和转折。遇到明确的因果缺口时修订一次并复读。刻意保留的悬念与主观评分作为反馈。每集更新人物知情范围、关系、造型和道具。下一集从实际收尾状态和观众看过的前情接续。

每集交付 `episodes/EPxxx/script.json`、`script.md`、`continuity.json` 和 `viewer-review.json`。可读稿供审阅，结构化剧本保留场景、动作与带说话人的对白，供资产和分镜阶段读取。全季账本在 `story/continuity-ledger.json`。[导演视听本写法](write-screenplay/director-script.md) · [观众视角复读](write-screenplay/viewer-read.md)

## 阶段 7：视觉设定与资产盘点

**输入**：逐集剧本、前置制作圣经、连续性账本，以及剧本中的场景、道具和声音需求。

**执行**：建立唯一资产目录。角色记录身份锚点、锁定词、服装、声音、允许变化和出场场次。场景记录空间结构、出入口、时间变化和光线。道具记录材质、具体形状、状态、持有者和状态变化。为每个资产建立 `asset_id`，声明基础资产与衍生资产关系。角色脸和身体要分成独立 `image_id`，一图只承担一个主体、一个用途。

**产物**：`assets/catalog.json`、`canon.json`、每集 `visual-bible.json`。

**验收**：同一角色、场景、道具不重复建 ID。只有不随剧情变化的外观写入连戏锁，受伤、湿身、换装等状态写入镜头级变化。

## 阶段 8：资产提示词

**输入**：资产目录、视觉风格和模型能力。

**执行**：角色参考拆成脸部特写与去头身体两张独立图，各自只有一个主体、一个用途，不用一张多视图拼版混绑脸和身体。场景使用无人物广角空镜，写清前景、中景、后景、出入口、地面、墙面和陈设相对位置。道具使用纯白背景单品产品图，并写清具体形状（例如银锭为传统舟形、中央椭圆凸起，不是现代银条或手机）。每条提示词记录模型、语言、参考要求、负向约束和父资产；负向约束显式排除多余手、文字和水印。

**产物**：`assets/prompts/*.jsonl`。

**验收**：提示词可以独立执行，不使用“同上”“见角色设定”等省略语。提示词中的名称必须与 `canon.json` 一致。

## 阶段 9：资产图生成

**输入**：资产提示词和图片路由。

**执行**：先生成主角、主场景和关键道具，再按复用关系批量生成。每个资产按 Sunburst（max）→ Flare（max）→ 旧 GPT Image 2.6 顺序切换，全部失败后才进入 233 队列。每次任务写 manifest，记录 prompt 哈希、实际 provider、模型、质量、尺寸、seed、输入参考、输出文件和状态。候选图与采用图分开，采用图才进入 `canon.json` 的正式引用。`title` 和 `end` 不建立图片资产，`title.png`、`end.png` 即使在旧提示词中出现也直接排除。

生成后逐图做内容级 QA，写入 `assets/generated/content-qa.json`：`single_subject` 必须为 true；检查 `identity`（脸/体型/年龄与制作圣经一致）、`shape`（道具具体形状）、`scene_no_people`（场景无人）、`no_text_watermark`（有文字或水印必须裁除后重检）和 `hands`。任一检查失败必须重做，或在 `approved_deviations` 中由批准人写明理由；未记录偏差不得进入 H3 参考包。

**产物**：`assets/generated/manifest.json`、`assets/generated/content-qa.json` 和媒体文件。

**验收**：角色脸、发型、服装一致；场景没有人物；道具完整入镜、比例和形状准确；参考图不含文字、水印、多主体或多余手。

## 阶段 10：3D 白模 / 预演

**输入**：场景布局、资产参考、剧本和镜头草案。

**执行**：优先使用 Blender 或 h3-whitemodel。建立粗几何、角色站位、门窗和主要道具，输出机位、焦段近似、遮挡、屏幕方向和动作路径。没有 Blender 时生成可审看的布局代理，并明确标注 `layout-proxy`，不冒充完成白模。

**产物**：`production/previz/previz-manifest.json`、每集 `previz-layout.json`、白模或预演视频。

**验收**：确认走位可见、机位不穿模、关键道具可到达、相邻镜头屏幕方向连续。

## 阶段 11：分镜 / 镜头表

**输入**：剧本、预演、视觉圣经、canon。

**执行**：先写导演规划，再拆片段和镜头。每镜记录 `shot_id`、场景、时长、景别、角度、一个主运镜、一个主动作、完成态、站位、视线、首帧、尾帧、角色、道具、声音、路由和验收条件。文戏可以把 3–4 拍压进一个 H3 段落。动作戏按动作事件数拆，不按“一拳一镜”拆。复杂手部交互改成道具特写或插入镜头，并写清可见手数量、归属和动作。至少安排一个 3–5 秒、单人单脸、单说话人、短对白的 `smoke_candidate` 镜头，供阶段 14 首轮样片使用。

**覆盖与切点**：每个场景先写 `episodes/EPxxx/coverage-plan.json`：`scene_id`、`axis_id`、`master_shot`、按顺序排列的 `shots`（`role` 取 `master`/`single`/`ots`/`insert`/`reaction`）和 `cuts`。每个镜头写 `edit`：`role`、`sequence`、`cut_in`、`cut_out`、`screen_direction`、`axis_id`、`audio_bridge`、`ambience`。`cut_in`/`cut_out` 至少包含 `type`（`hard_cut`/`action_cut`/`match_cut`/`j_cut`/`l_cut`）、`match_on`（`action`/`gesture`/`eyeline`/`prop`/`light`/`sound`）、`action_phase`（`start`/`mid`/`late`）和 `handle_frames`（≥6）。相邻镜头必须差 30° 以上或一个景别；反打保持视线方向；场景内环境声连续。

**TTS 先行**：阶段 11 先建 `production/voices/manifest.json`（10–20 条强对比基准干声，`engine` 只用 VoxCPM2 或 Qwen3-TTS VoiceDesign）和 `production/emotion-refs/manifest.json`（约 10 条强情绪真人参考）。然后按句路由：普通对白、字幕计时、生僻字/多音字和带情绪参考的句子走 IndexTTS-2.5；只有含 `[laugh]`/`[whisper]`/`[sigh]` 的句子走 FishAudio S2-Pro。每句写 `production/tts/EPxxx/Lxx.wav`，`tts` 记录 `engine`、`voice_id`、`emotion_ref`、`tags`、`duration`、`tempo`（默认 1.0）、`path`。镜头时长 = `max(3.0, tts.duration + 0.5)`，上限 15 秒；超过 15 秒按标点拆成 `Lxxa`/`Lxxb` 两镜。阶段 16 复用这批音频，不重新生成。

**拟音计划**：同时写 `production/sfx/plan.json`，逐条列 `sfx_id`、`episode_id`、`scene_id`、`kind`（`foley`/`ambience`/`effect`）、中文 `prompt`、`start_seconds`、`duration`（≤30 秒）、`sample_rate=48000` 和 `path`。`timeline_scope=episode`，`start_seconds` 是所属 `episode_id` 分集时间线内的相对秒数（0 起算，不得超过该集总时长）。耳光、玻璃碎裂、脚步、雨夜雷声等具体动作声必须单列，不混进对白提示词。旧项目没有该文件时跳过，不阻塞。

**单机位**：一个 H3 段落只写一个机位、一个主动作、一个主运镜，不写“切到/切回”，不把一个场景压进一个片段。需要多机位就拆成多条 shot，在阶段 16 按 `edit` 合同剪。

**产物**：`shot-list.json`、`show.json`、`coverage-plan.json`、`production/tts/manifest.json`、`production/voices/manifest.json`、`production/emotion-refs/manifest.json`、`production/sfx/plan.json`、`canon.json`。

**验收**：一个段落只发生在一个场景。单段 3–15 秒，台词时长加表演余量不能超过段落时长。字段、正数时长、canon ID 引用、允许路由和逐字台词由 `production_contracts.validate_shot_contract` 硬校验；缺字段、截断台词、时长为 0 或引用悬空都是失败。`edit` 字段缺失、handle<6 帧、相邻同景别同角度、方向翻转无 `reverse_angle` 标记、对白镜头 `face_count≠1`、`dialogue` 不是恰好 1 条、`tts.duration` 缺失或 `duration < tts.duration + 0.5`、`tempo>1.02`、`tts.engine` 不是 IndexTTS-2.5/FishAudio S2-Pro、带 `[laugh]`/`[whisper]`/`[sigh]` 却没用 Fish、引用不存在的 `voice_id`/`emotion_ref`，都按硬错误处理。

## 阶段 12：视频提示词

**输入**：show、canon、首尾帧和真实参考文件。

**执行**：按 H3 路由写信息头、时间线、空间建立、动作推进、对白、OS/VO、环境声和结束状态。使用精确 `@角色`、`@场景`、`@道具` 引用。首尾帧模式写起止状态，多参考模式写参考用途和顺序。原剧本没有的台词不能新增；`dialogue.text` 是唯一台词来源，必须逐字完整保留。每条提示词显式包含 `integrated_multimodal_description`、`overall_soundscape`、`non_diegetic_music`；`ref2va` 用 `<Picture 1>` 指向唯一主体参考，没有参考音频时不要写 `<Audio N>`。

**单人台词镜头**：每条对白提示词必须写明“画面中只有@说话人一人、近景/中近景、正面或 3/4 侧脸、嘴部无遮挡、没有第二个人、没有其他人说话、没有字幕”。时间线按“0–0.2 秒静默起幅 → 0.2 秒到台词结束 → 结束后 0.3 秒闭口收尾”写；一个片段只用一个机位，不写“切到/切回”。多人 master/OTS 提示词必须写 `dialogue=[]`，只写环境声和动作。

**产物**：`prompts/EPxxx/Sxxx.txt`、`prompts/index.json`、项目根编译后的 `h3-EPxxx.show.json` 与 `h3-EPxxx.canon.json`。

**验收**：时间段连续无重叠，引用真实存在，每段至少一个锚点，动作可在时长内完成。提示词数量必须等于本集镜头数，每个镜头恰好一条；数量、镜头引用或完整台词不一致时 `validate_prompt_contract` 直接失败。对白镜头还必须写明只有唯一说话人、没有第二个人、没有字幕，且不得出现“切到/切回”。

## 阶段 13：生成前校验

**输入**：全部生产规格、资产、show、canon、运行报告。

**执行**：先跑 `validate_project(strict=True)` 和 `compile_h3_specs`，把业务 `episodes/*/show.json` 编译成项目根 `h3-EPxxx.show.json`、`h3-EPxxx.canon.json` 和 `refs.sha256`；再运行原生 `h3_show_validate.py --strict --check-sha`。校验路径、哈希、镜头字段、模板、单段帧数（≤362）、参考图数量、音频策略、提示词字段和输出目录。只把确定性错误设为阻断，其余写 WARNING；strict 模式下警告也阻断。

**产物**：`qa/preflight.json`、`qa/h3-preflight.json`、编译后的 H3 合同与 `refs.sha256`。

**验收**：两份报告均 `PASS` 才允许提交 GPU。相同配置有 queued/running manifest 时复用原任务。

## 阶段 14：视频生成

**输入**：通过预检的 H3 合同、canon、prompt 和参考包。

**执行**：先做 single-shot smoke，再做批量。样片只选一个 3–5 秒、单人单脸、单说话人的中文对白镜头，编译为独立的 `h3-smoke.show.json`，使用 `production/smoke/` 下的独立 manifest 和 run-root，不混入正式镜头。样片必须同时通过媒体容器、首/中/尾帧和 ASR（相似度≥0.80）：低于阈值时写 `audio_policy=post_dub` 并允许批量；媒体/帧/ASR 工具缺失或容器失败时停止，不提交整批。失败只改一个变量并写 `qa/recovery-log.jsonl`。

样片通过后使用 `h3_showrunner.py --resume --strict --check-sha` 逐集提交编译后的合同，记录 prompt ID、run manifest 和输出；失败只重跑失败镜头，旧版本保留。原生中文对白不因“有音频流”判通过，最终策略由样片 ASR 决定。

**产物**：`production/smoke/receipt.json`、`production/videos/`、`production/show_manifest.json`、每镜运行 manifest。

**验收**：样片 `PASS` 或 `POST_DUB_REQUIRED` 才可批量；视频文件可读，帧数、帧率、画幅和音频流符合合同。

## 阶段 15：质检与失败恢复

**输入**：逐镜视频、提示词、参考图、canon、验收条件和样片音频策略。

**执行**：按提示词、参考、路由、参数、环境五层定位失败。ffprobe 读取真实时长、帧数、帧率和音轨；抽取首帧、中帧、尾帧，检查黑帧、静态输出、脸漂移、手部、道具接触、动作完成态、左右方向和字幕空间。自然补帧按 `-2 ≤ 实际帧−预期帧 ≤ max(2, min(16, ceil(预期帧×0.08)))` 判定，超出即失败；正补帧必须在接受前写入显式接收记录。

声音检查对白清晰、口型归属、音频流和接缝。原生音频路线必须做 ASR 文本比对，相似度<0.80 不能标记通过；`post_dub` 路线或对白镜头 `wav2lip_full_frame` 把逐镜 ASR 标为 `DEFERRED_TO_STAGE16_WAV2LIP`，由阶段 16 用 IndexTTS 单句音频重绘后复核。多人物镜头只允许存在于无对白的 master/OTS/反应/插入镜；有对白的镜头出现 `face_count≠1` 直接失败。手部互动镜头读取 `qa/hand-review.json`，发现多余手指写 `hand_error` 软质检，未复核写 `hand_review_missing`，不得静默接收。

**切点与口型**：每个切点写 `qa/cuts/EPxxx/from-to.json`，记录 `from_shot`、`to_shot`、`cut_frame`、`type`、`match_on`、`handle_in_frames`、`handle_out_frames`、`screen_direction`/`eyeline`/`light`/`prop_state` 的 `ok`、`audio` 接缝和 `status`。方向翻转、视线错位、道具换手、音频断裂或 click、handle<6 帧均不得 accepted。每个对白镜头写 `qa/lipsync/EPxxx/shot_id.json`：`face_count_min/max` 必须都是 1，`mouth_visibility≥0.90`，`tempo≤1.02`，`asr_similarity≥0.90`，身份漂移和嘴唇撕裂写入 `artifacts`；任一硬项失败即 FAIL。阶段 15 对通过镜头先写 `qa/cuts` 与 `qa/lipsync` 初始记录（切点与人脸/嘴部），阶段 16 Wav2Lip 后再补逐句 ASR；两处缺失都只生成 `PENDING_REVIEW` 模板，不伪造通过。

**产物**：`qa/shots/*.json`、`qa/cuts/EPxxx/*.json`、`qa/lipsync/EPxxx/*.json`、`qa/frames/`、`qa/recovery-log.jsonl`。

**验收**：通过镜头标记 `accepted`；每次重试只改变一个变量，并记录 before/after。存在 FAIL 镜头时阶段阻塞。对白镜头必须单人单脸单说话人；逐句 ASR≥0.90，成片 ASR≥0.88；多人物同框对白和锁最大脸一律硬失败。

## 阶段 16：后期：剪辑 / 声音 / 字幕

**输入**：选中集所有通过 QA 的镜头、当前逐句 TTS、拟音计划、样片音频策略和剪口证据。

**执行**：按集分组、按 `edit.sequence` 排序，以 `EPxxx/shot_id` 为唯一键。实测每条 TTS，并补前 0.2 秒静音与镜头尾部，生成 `production/tts-aligned/EPxxx/shot_id.wav`；口型与最终对白轨使用同一 WAV，并按相同帧号裁剪。整帧 Wav2Lip 保持画幅、帧率和帧数，只回贴原始与生成嘴唇轮廓并集。需要时用已配置的恢复模型，并核验编码后的嘴周纹理与归一化嘴唇边缘；不使用旧指纹的口型视频。所有对白镜头均需单脸和逐句 ASR，即使旧镜头缺少 `edit`。

字幕有真实 TTS 词级时间戳时按词计时；否则按实测逐句时长生成，记录计时来源。默认烧录同一份字幕并生成 SRT，不跨镜头。逐镜画面只编码一次，分集与合集直接拼接画面；对白以 PCM 采样拼接，避免 AAC 累计填充误差。`post_dub` 不叠加 H3 原生对白，也不再依赖旧的整体 dub-manifest。拟音由 `production/sfx/plan.json` 生成，48 kHz、单条≤30 秒，按本集的 `start_seconds`、`gain_db` 混音；0 dB 保留有效，混音后做峰值与响度处理。

**产物**：`delivery/episodes/EPxxx.mp4`、`delivery/subtitles/EPxxx.srt`、`delivery/final.mp4`、`delivery/final.srt`、`delivery/editing-sheet.json`、`qa/postprocess/episodes/EPxxx/`、`qa/postprocess/final/`、兼容索引 `qa/final-evidence.json` 与 `production/postprocess/`。

**验收**：逐句 ASR≥0.90，逐集与合集 ASR≥0.88；字幕、帧数、采样数和音视频时长与同一时间轴一致。必须包含每个选中集的所有镜头。全部检查通过后一起发布成片、中间文件与证据，旧文件进入 `backup/<版本>/`；失败恢复现有版本。不生成独立 `title.png`、`end.png`。

## 阶段 17：审查 / 验收

**输入**：成片、剪辑单、字幕、QA 和项目合同。

**执行**：分别审查剧情保真、人物与道具连戏、空间轴线、画面质量、动作、声音、字幕、时长、画幅、帧率和媒体容器。审查只写 findings，不直接修改上游正本。最终状态只接受 `PASS` 或 `PASS_WITH_NOTES`；`PENDING_MODEL_REVIEW` 不算通过，模型审查失败时必须依赖已存在的抽帧、ASR 和媒体探针证据，否则阻塞。

**产物**：`qa/final-review.json`，状态为 `PASS`、`PASS_WITH_NOTES` 或 `REVISE`。

**验收**：`REVISE` 必须回到实际受影响阶段。旧产物保留，修订版本增加版本号。`qa/final-evidence.json` 必须包含 `media_probe`、`frame_review`、`asr_review` 且 ASR 有数值相似度≥0.88。

## 阶段 18：导出与交付

**输入**：通过验收的成片、字幕、manifest 和源工程。

**执行**：只复制已采用和已验收版本。生成 `delivery/manifest.json` 与 `checksums.sha256`，记录源小说哈希、集数、镜头、模型、参考包哈希、QA 结论和文件规格。导出前复核 `pipeline_state.json` 的 18 个阶段全部 `passed`、`current_stage=18`，并逐项比对 manifest、checksums 与交付目录的文件集合和哈希。交付目录拒绝符号链接和越界文件。

**产物**：成片、字幕、交付清单、校验和和必要的工程源文件。明确排除 `title.png`、`end.png`；旧项目中的同名文件不进入 manifest、checksums 或导出目录。

**验收**：逐文件校验哈希，确认目标机器可打开成片，交付回执写明绝对路径、时长、画幅、帧率、音轨、响度、字幕和剩余风险。`delivery_errors` 非空时不得导出。
