# 模型与工具路由

## 文本模型

文本严格采用 **OpenCode Go → 阿里云 MaaS（aili）→ ChatGPT 兼容服务 → 233 Ollama** 的优先级：

1. OpenCode `deepseek-v4.1-flash`（`reasoning_effort=max`）
2. aili `deepseek-v4.1-flash-1017`（`reasoning_effort=max`；网关拒绝该字段时去掉后重试一次）
3. ChatGPT `gpt-6.2-astra`（`reasoning_effort=max`）
4. ChatGPT `gpt-6.2-sol`（`reasoning_effort=max`）
5. 233 上的 Ollama `qwen3:32b` 仅作最后回退

完整 API key、直接调用示例、会话请求头和环境变量覆盖见 [文本模型配置与使用方式](text-providers.md)。凭据正本为 [config.local.jsonc](../config.local.jsonc)。

## 生图模型

生图严格采用 **新 ChatGPT 图片服务 → 旧图片服务 → 233 队列** 的优先级：

1. `gpt-image-2.6-sunburst`，`quality=max`
2. `gpt-image-2.6-flare`，`quality=max`
3. 旧服务 `gpt-image-2.6`
4. 233 上的 Qwen-Image 2.1 → Z-Image Turbo → FLUX.1-dev

新主服务完整接口为 `https://ai.fukoai.xyz/v1/images/generations`。这里的 `max` 是 `quality`，不是 `reasoning_effort`。直接调用和环境变量覆盖见 [生图模型配置与使用方式](image-providers.md)。

## 环境变量

凭据、`tool_paths`、`commands`、`remote_media` 和 `postprocess` 集中在 [config.local.jsonc](../config.local.jsonc)，并附中文字段注释。`--config` 放在 `run` 等子命令前；相对工具路径相对配置文件解析。下列环境变量按字段覆盖配置，显式空命令可禁用适配器。配置示例在 [config.example.jsonc](../config.example.jsonc)，不含凭据。

文本 provider 使用 `STORY2DRAMA_OPENCODE_*`、`STORY2DRAMA_CHATGPT_*` 和 `STORY2DRAMA_TEXT_REASONING_EFFORT`，详见上述文本配置文档。其余工具变量如下。

| 变量 | 用途 |
|---|---|
| `STORY2DRAMA_IMAGE_PRIMARY_URL` | 新生图主服务完整接口，默认 `https://ai.fukoai.xyz/v1/images/generations` |
| `STORY2DRAMA_IMAGE_PRIMARY_API_KEY` | 新生图主服务 API key，默认使用 skill 本地配置 |
| `STORY2DRAMA_IMAGE_PRIMARY_MODELS` | 新主服务模型及顺序，默认 `gpt-image-2.6-sunburst,gpt-image-2.6-flare` |
| `STORY2DRAMA_IMAGE_PRIMARY_QUALITY` | 新主服务图片质量，默认 `max` |
| `STORY2DRAMA_API_BASE` | 旧图片回退服务的 OpenAI 兼容接口，默认 `http://192.0.2.10:3000/v1` |
| `STORY2DRAMA_API_DOCS` | 旧图片回退服务接口文档，默认 `http://192.0.2.10:3000/docs` |
| `STORY2DRAMA_API_BEARER` | 旧图片回退服务 Authorization Bearer 值，默认使用 skill 本地配置 |
| `STORY2DRAMA_API_KEY` | 旧图片回退服务 API key，默认使用 skill 本地配置 |
| `STORY2DRAMA_REMOTE_TEXT_MODEL` | 233 上的最后文本回退模型，默认 `qwen3:32b` |
| `STORY2DRAMA_REMOTE_OLLAMA_URL` | 233 上 Ollama 地址，默认 `http://127.0.0.1:11434/api/chat` |
| `STORY2DRAMA_IMAGE_BASE` | 旧图片回退服务兼容接口，默认跟随 `STORY2DRAMA_API_BASE` |
| `STORY2DRAMA_IMAGE_BEARER` | 旧图片回退请求的 Bearer 值，默认跟随 `STORY2DRAMA_API_BEARER` |
| `STORY2DRAMA_IMAGE_KEY` | 旧图片回退请求的 API key，默认跟随 `STORY2DRAMA_API_KEY` |
| `STORY2DRAMA_IMAGE_MODEL` | 旧图片回退模型，默认 `gpt-image-2.6` |
| `H3LITE_ROOT` | h3lite 仓库根目录 |
| `H3LITE_COMFYUI` | ComfyUI 根目录 |
| `H3_BASE_URL` | ComfyUI API 地址，默认 `http://127.0.0.1:8188` |
| `FFMPEG_BIN` | ffmpeg 路径，默认从 PATH 查找 |
| `FFPROBE_BIN` | ffprobe 路径，默认从 PATH 查找 |
| `BLENDER_BIN` | Blender 可执行文件路径，用于阶段 10 白模/预演 |
| `STORY2DRAMA_VOICE_COMMAND` | 建角色基准干声的命令；占位符 `{description}/{out}/{voice_id}/{engine}/{character}/{text}`。情绪库需预先放入 `production/emotion-refs/manifest.json` |
| `STORY2DRAMA_INDEXTTS_COMMAND` | IndexTTS-2.5 主配音命令；占位符 `{text}/{out}/{ref}/{voice}/{voice_id}/{emotion}/{emotion_ref}/{tags}/{speaker}/{line_id}/{engine}` |
| `STORY2DRAMA_FISH_COMMAND` | FishAudio S2-Pro 句内表演命令；占位符同上 |
| `STORY2DRAMA_TTS_COMMAND` | IndexTTS/Fish 的旧兜底命令；未配置专用命令时使用 |
| `STORY2DRAMA_SFX_COMMAND` | MOSS-SoundEffect v2.0 拟音命令；占位符 `{prompt}/{out}/{duration}/{sfx_id}/{episode}` |
| `STORY2DRAMA_MUSIC_COMMAND` | ACE-Step 1.5 配乐命令（可选）；对应 `commands.music` |
| `STORY2DRAMA_WAV2LIP_COMMAND` | 逐句整帧 Wav2Lip；占位符 `{face}/{audio}/{out}/{shot}/{episode}/{key}/{fps}`，audio 为已经对齐的 WAV；需保持几何并返回真实嘴部质量回执 |
| `STORY2DRAMA_ASR_COMMAND` | 成片/逐句 ASR 命令；未配置时尝试 `WHISPER_BIN` |
| `WHISPER_BIN` | Whisper 可执行文件路径，作为 ASR 回退 |
| `STORY2DRAMA_FACE_REVIEW_COMMAND` | 人脸数量/嘴部可见度复核命令；占位符 `{video}/{output}/{shot}`（可指向 `remote_media.py face-review`） |
| `STORY2DRAMA_REMOTE_HOST` | 233 机器 SSH 主机，默认 `192.0.2.20` |
| `STORY2DRAMA_REMOTE_USER` | 233 机器 SSH 用户，默认 `root` |
| `STORY2DRAMA_REMOTE_PASSWORD` | 233 机器 SSH 密码，默认使用 skill 本地配置 |
| `STORY2DRAMA_REMOTE_MODELS_ROOT` | 233 统一模型仓库根目录，默认 `/home/models` |
| `STORY2DRAMA_PROBE_REMOTE` | 设为 `1` 时阶段 1 自动通过 SSH 巡检 233 GPU 与 `/home/models` 缺口 |
| `STORY2DRAMA_REMOTE_IMAGE_MODEL` | 233 图片回退优先模型，默认 `Qwen-Image 2.1` |
| `STORY2DRAMA_REMOTE_IMAGE_COMMAND` | 可选的 233 图片队列处理命令；对应 `commands.remote_image` |

### 图片与远程默认连接配置

完整凭据集中保存在 [config.local.jsonc](../config.local.jsonc)。

- 新生图主接口：`https://ai.fukoai.xyz/v1/images/generations`
- 新生图模型：`gpt-image-2.6-sunburst` → `gpt-image-2.6-flare`，均为 `quality=max`
- 旧图片回退 API base：`http://192.0.2.10:3000/v1`
- 旧图片 Authorization Bearer：`<在 config.local.jsonc 中填写>`
- 旧图片 API key：`<在 config.local.jsonc 中填写>`
- 旧图片回退模型：`gpt-image-2.6`
- 233 图片回退连接统一读取 `ssh_233`，主机、账户和密码在该节维护。
- 既有备用密码统一保存在 `ssh_233.alternate_passwords_from_111_txt`，脚本与文档不再保存副本。
- 图片回退模型顺序：Qwen-Image 2.1 → Z-Image Turbo → FLUX.1-dev

两个新模型和旧 `gpt-image-2.6` 均失败时，阶段 9 会生成 `runtime/fallback-queue.jsonl` 和 `runtime/remote-image-dispatch.json`。如果 233 上已有图片 worker，可通过 `STORY2DRAMA_REMOTE_IMAGE_COMMAND` 接入该命令。未配置 worker 命令时，阶段保持 `blocked`，避免伪造远程生成结果。

这些凭据只用于 skill 的 provider 连接。运行时不会复制到项目的 `project.json`、prompt、manifest、日志或交付包。项目中只记录 provider 名称、base URL、模型名、主机和任务状态。

## 默认路由

| 任务 | 主路由 | 回退路由 | 选择依据 |
|---|---|---|---|
| 原著分析、故事开发、剧本、提示词 | OpenCode：DeepSeek V4.1 Flash | aili：DeepSeek V4.1 Flash 1017；ChatGPT：GPT-6.2 Astra → GPT-6.2 Sol；最后才到 233 Ollama `qwen3:32b` | 每次请求按固定顺序故障切换，推理强度按模型配置 |
| 视觉资产 | `gpt-image-2.6-sunburst`（max）→ `gpt-image-2.6-flare`（max） | 旧 `gpt-image-2.6`，继而进入 233 机器 Qwen-Image 2.1 / Z-Image Turbo / FLUX.1-dev 队列 | 云端模型不可用、额度不足、响应无图片或生成失败时逐模型切换 |
| 视频 | MiniMax H3 FL2VA / Ref2VA / I2VA | 233 上的 Wan 2.2 I2V 或人工排队 | 角色身份、首尾帧和 233 显存 |
| 角色音色库 | VoxCPM2 文本描述建声 → Qwen3-TTS VoiceDesign | 已确认的真人基准干声 | 10–20 条强对比基准干声，固定为配角音色；只建库，不直接配台词 |
| 配音 | IndexTTS-2.5（逐句、字幕计时、多音字/生僻字、情绪参考） | FishAudio S2-Pro（仅带 `[laugh]`/`[whisper]`/`[sigh]` 的句内表演） | 音色与情绪参考分离；Fish 只处理句内语气爆发 |
| 拟音/环境声 | MOSS-SoundEffect v2.0（48 kHz，中文提示词，单条≤30 秒） | MMAudio、HunyuanVideo-Foley | 耳光、玻璃碎裂、脚步、雨夜雷声等拟音与 ambience |
| 配乐 | ACE-Step 1.5 | 已确认音乐素材 | 情绪、时长和风格 |
| 补帧/超分 | RIFE / FILM / GMFSS / 4x-UltraSharp | 保持原始清晰度 | 只在验收需要时开启 |

## H3 路由

- `REF2VA` 用于角色身份敏感或多参考图镜头。
- `FL2VA` 用于已采用首帧和尾帧的连续动作。
- `I2VA` 用于单首帧或单场景参考。
- `T2VA` 只在没有真实图片参考且当前 workflow 支持时使用。
- 竖屏默认 9:16。尺寸按 32 对齐。文戏常用 3–5 秒镜头，动作戏以 5 秒和动作事件数规划。
- 单段超过约 15 秒、跨场景、台词超载或动作事件过多时拆条。一个 H3 分镜段落只绑定一个场景。

## 音频路由

- **角色音色库**：用 VoxCPM2 或 Qwen3-TTS VoiceDesign 按文字描述生成 10–20 条强对比“基准干声”，写入 `production/voices/manifest.json`。每条必须有 `voice_id`、`engine`、`description`、`path`，并固定给配角使用。音色库只提供音色，不直接配台词。
- **主配音**：日常对白、按字幕计时、生僻字/多音字全部走 IndexTTS-2.5。`tts.engine=IndexTTS-2.5`，`tts.voice_id` 指向音色库，`tts.emotion_ref` 指向通用情绪库。先跑 TTS，再用真实时长写镜头时长。
- **句内表演爆发**：只有需要 `[laugh]`、`[whisper]`、`[sigh]` 的句子改走 FishAudio S2-Pro；标签只写这三种。带标签却写 IndexTTS 视为非法路由。
- **通用演技情绪库**：约 10 条强情绪真人参考（怒吼、哽咽、冷笑、气声威胁、狂喜等），写入 `production/emotion-refs/manifest.json`。角色音色 + 情绪参考组合使用，不得用情绪参考替换角色音色。
- **拟音/环境声**：MOSS-SoundEffect v2.0 接收中文提示词，输出 48 kHz，单条最长 30 秒，用于耳光、玻璃碎裂、脚步、雨夜雷声等。计划写入 `production/sfx/plan.json`，生成结果写入 `production/sfx/manifest.json`。
- 命令入口：`STORY2DRAMA_VOICE_COMMAND`（建角色基准干声）、`STORY2DRAMA_INDEXTTS_COMMAND`（主配音）、`STORY2DRAMA_FISH_COMMAND`（Fish S2-Pro）、`STORY2DRAMA_SFX_COMMAND`（MOSS-SoundEffect）。情绪库没有单独生成命令，需按 `production/emotion-refs/manifest.json` 预先放入真人参考。旧 `STORY2DRAMA_TTS_COMMAND` 仍作为 IndexTTS/Fish 的兜底。

## 按阶段模型清单

| 阶段 | 主模型或主后端 | 回退模型或辅助模型 | 说明 |
|---|---|---|---|
| 1 环境与模型准备 | 无固定生成模型 | 检测 OpenCode/aili/ChatGPT 文本模型、Qwen3-VL 4B/8B/32B、GPT Image 2.6 Sunburst/Flare、233 机器 Qwen-Image 2.1 / Z-Image Turbo / FLUX.1-dev、MiniMax H3、Whisper、VoxCPM2、Qwen3-TTS VoiceDesign、IndexTTS-2.5、FishAudio S2-Pro、MOSS-SoundEffect v2.0、MMAudio、HunyuanVideo-Foley、ACE-Step 1.5 | 使用 `h3_doctor.py`、Python、ffmpeg/ffprobe、ComfyUI、Blender 和 provider 连接检查可用能力 |
| 2 设置模型或工具 | OpenCode → aili → ChatGPT 的文本路由，图片为 `gpt-image-2.6-sunburst` / `gpt-image-2.6-flare`（均为 max） | 其余 OpenCode/aili/ChatGPT 模型、233 机器图片回退、Wan 2.2 I2V | 本阶段建立路由，不生成内容 |
| 3 初始化设置 | 无固定生成模型 | 可调用 Python 文件处理能力 | 复制原文、建索引、计算 SHA-256 和创建项目合同 |
| 4 原著分析与选材 | OpenCode → aili → ChatGPT 的文本路由 | 已配置的 API 回退模型，继而是 233 的 Ollama 文本模型 | 逐章或逐段读取原文，生成章卡、全书归纳和改编取舍 |
| 5 故事开发与分集 | OpenCode → aili → ChatGPT 的文本路由 | 同阶段 4 | 前置制作圣经、分卷或故事弧集数预算、逐集大纲 |
| 6 单集剧本 | OpenCode → aili → ChatGPT 的文本路由 | 同阶段 4 | 回读来源、逐集创作视听本、模拟观众盲读与必要修订，共用现有文本调用入口 |
| 7 视觉设定与资产盘点 | OpenCode → aili → ChatGPT 的文本路由 | Qwen3-VL 8B/32B | 建立角色、场景、道具资产目录与 `canon.json` |
| 8 资产提示词 | OpenCode → aili → ChatGPT 的文本路由 | 233 上的 Qwen3-32B | 生成角色脸部特写与去头身体参考、场景空镜和道具白底图提示词 |
| 9 资产图生成 | GPT Image 2.6 Sunburst → GPT Image 2.6 Flare（均为 max） | 旧 GPT Image 2.6，继而是 Qwen-Image 2.1、Z-Image Turbo、FLUX.1-dev、4x-UltraSharp | 生成和放大正式资产图 |
| 10 3D 白模与预演 | Blender、`h3-whitemodel` | Blender Python、布局代理或白模预演工具 | 主要是几何、走位、机位和遮挡处理，没有固定语言模型 |
| 11 分镜与镜头表 | OpenCode → aili → ChatGPT 的文本路由 | Qwen3-VL 8B/32B；VoxCPM2 / Qwen3-TTS VoiceDesign 建音色库 | 先定导演决策与音色库、再锁分镜镜头时长与白模运动参考 |
| 12 视频提示词 | OpenCode → aili → ChatGPT 的文本路由 | 233 上的 Qwen3-32B | 生成 H3 可执行提示词，目标视频模型为 MiniMax H3 |
| 13 生成前校验 | 无生成模型 | Python、`h3_contract.py`、`h3_show_validate.py`、ffprobe | 编译业务分镜为 H3 合同，进行确定性结构、路径、尺寸、时长和资源校验 |
| 14 视频生成 | MiniMax H3 | Wan 2.2 I2V 14B | 使用 H3 T2VA、I2VA、FL2VA、Ref2VA，组件包括 H3 VAE、H3 Turbo LoRA 和 Qwen3-VL 文本编码器 |
| 15 质检与失败恢复 | Qwen3-VL 8B/32B | Whisper large-v3、Whisper small、ffprobe、抽帧检查 | 视觉、对白、音频流、动作完成态和连戏检查，失败镜头由 H3 单镜重跑 |
| 16 剪辑、声音、字幕 | IndexTTS-2.5、FishAudio S2-Pro、MOSS-SoundEffect v2.0、ACE-Step 1.5 | Whisper large-v3/small、MMAudio、HunyuanVideo-Foley、RIFE、FILM、GMFSS、4x-UltraSharp | 逐句配音、句内语气爆发、拟音/环境声、配乐、字幕识别、补帧和超分 |
| 17 审查与验收 | OpenCode → aili → ChatGPT 的文本路由、Qwen3-VL 8B/32B | Whisper、ffprobe | 文本、画面、音频、字幕、容器和交付规格审查 |
| 18 导出与交付 | 无生成模型 | Python、SHA-256、ffprobe | 生成 `manifest.json`、`checksums.sha256` 并校验交付目录 |

### H3 生成模式与适用模型

- `T2VA`：MiniMax H3 文本到视频，只有在没有可靠图片参考且 workflow 支持时使用。
- `I2VA`：MiniMax H3 单首帧到视频，用于单场景或单参考图镜头。
- `FL2VA`：MiniMax H3 首尾帧到视频，用于连续动作和明确起止状态。
- `Ref2VA`：MiniMax H3 多参考图到视频，用于角色身份、服装和道具一致性要求高的镜头。
- H3 运行组件：MiniMax H3 FL2VA、MiniMax H3 Ref2VA、H3 VAE、H3 Turbo LoRA、Qwen3-VL 文本编码器。

## 运行 233 本地模型与 H3

“本地模型”在本 skill 中专指 233 机器上的模型。优先通过 SSH 访问 233 的 Ollama、ComfyUI、音频工作站与媒体工作器，不把当前 Windows 机器上的 Ollama 视为默认后端。优先复用现有 h3lite 脚本，不重新实现 ComfyUI 提交逻辑。

### 233 统一模型仓 `/home/models`

233 主机全部模型实体统一存放于 `/home/models`（位于 3.6TB `/home` NVMe 分区，原路径保留软链以兼容 ComfyUI、Ollama 与既有脚本）：

| 目录 | 对应模型与用途 | 原兼容软链 |
|---|---|---|
| `/home/models/comfyui/` | MiniMax H3（FL2VA/Ref2VA/VAE/Turbo LoRA/ClipProj）、Wan 2.2（I2V/S2V/LightX2V）、Qwen3-VL（4B/8B/32B）、Qwen-Image 2.1、Z-Image Turbo、FLUX.1-dev（含 clip_l/t5xxl/ae）、ACE-Step 1.5、MMAudio v2、HunyuanVideo-Foley、4x-UltraSharp | `/home/shortdrama_studio/ComfyUI/models`（以及 `/home/node/ComfyUI/models/{unet,clip}` 中 FLUX 权重） |
| `/home/models/voice/` | VoxCPM2、Qwen3TTS-VoiceDesign、IndexTTS-2.5、Fish-S2-Pro、MOSS-SoundEffect-v2 | `/home/ai_studio/voice/models` |
| `/home/models/cosyvoice/` | Fun-CosyVoice3-0.5B、CosyVoice-300M-SFT、ttsfrd（历史兼容） | `/home/shortdrama_studio/CosyVoice/pretrained_models` |
| `/home/models/ollama/` | Ollama 模型库（`qwen3:32b`，`ollama.service` 已指向此目录） | `/home/shortdrama_studio/ollama_models` |
| `/home/models/llm/` | 独立 GGUF 权重（`Qwen3-32B-Q4_K_M.gguf`） | `/home/shortdrama_studio/models/llm` |
| `/home/models/whisper/` | Whisper `large-v3.pt`、`small.pt` | `/home/shortdrama_studio/models/whisper` |
| `/home/models/lipsync/wav2lip/` | `wav2lip_gan.pth`、`s3fd.pth`（预留 `latentsync/`、`musetalk/` 目录） | `/home/shortdrama_studio/lipsync/Wav2Lip/{checkpoints,face_detection/detection/sfd}` |
| `/home/models/face/` | `face_landmarker.task`、`GFPGANv1.4.pth`（已从 `/` 根分区迁出） | `/root/shortdrama-postprocess/models/` |
| `/home/models/upscale/` | 预留后续独立视频超分/补帧权重（如 SeedVR2、RIFE） | — |
| `/home/models/caches/` | `huggingface` 与 `modelscope` 模型缓存（已从 `/` 根分区迁出） | `/root/.cache/{huggingface,modelscope}` |

模型仓审计、缺失对比与迁移归口命令：

```powershell
python scripts/novel_to_drama.py models-audit
python scripts/novel_to_drama.py models-audit --json --output models-audit.json
python scripts/novel_to_drama.py models-migrate          # 仅预览仍在 /home/models 之外的模型
python scripts/novel_to_drama.py models-migrate --apply  # 移动并保留原路径软链
```

远端媒体与音频适配器 `scripts/remote_media.py` 统一支持 7 类 233 任务：

- `voice-design`（VoxCPM2 / Qwen3-TTS VoiceDesign 建基准干声）
- `indextts`（IndexTTS-2.5 常规逐句配音 + 情绪参考）
- `fish`（FishAudio S2-Pro `[laugh]/[whisper]/[sigh]` 句内表演）
- `sfx`（MOSS-SoundEffect v2.0 48kHz 中文拟音）
- `face-review`（SFD + MediaPipe 逐帧单脸与嘴部可见度复核）
- `asr`（常驻 Whisper large-v3 空闲自动释放显存）
- `wav2lip`（整帧 Wav2Lip + 嘴唇并集回贴 + GFPGAN 细节恢复）

> 显存提示：233 为单卡 RTX 5090 D（32GB）。Fish S2-Pro 约占 20GB、MOSS 约占 10GB，与常驻 ComfyUI 并发可能 OOM；需要自动串行释放 ComfyUI 显存时，可在 `config.local.jsonc` 将 `remote_media.manage_comfyui_vram` 设为 `true`。

```powershell
python $env:H3LITE_ROOT\scripts\h3_doctor.py --json --report-file <project>\runtime\doctor.json
python $env:H3LITE_ROOT\scripts\h3_plan.py --doctor-json <project>\runtime\doctor.json --aspect portrait --video-seconds 5 --json
python $env:H3LITE_ROOT\scripts\h3_preflight.py --doctor-json <project>\runtime\doctor.json --require-audio --json
python $env:H3LITE_ROOT\qoder-plugin\skills\h3-generate\scripts\h3_showrunner.py --spec <project>\episodes\EP001\show.json --resume --strict --json
```

脚本路径不存在时不要伪造生成结果。将阶段置为 `blocked`，并在 `next_action` 写明需要设置的路径或替代后端。
