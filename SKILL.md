---
name: short-drama-forge
description: 独立自包含的 18 阶段双模（全自动批量 + 精品导演精修）短剧制作 Skill。内置可恢复状态机与完整工具链，集成 MiniMax H3 原生运行时（h3_grid_check/h3_voice_audit/h3-whitemodel 12fps motion proxy → Ref2VA）、导演风格参数库与情境选镜（E01–E15）、角色视觉差异排异矩阵与多造型锁脸卡、场景五宫格、打戏 IAU 负载与 FACS 微表情及 C 系静态机检、GROUP-* 多镜合生与系统面板/手机弹窗图文叠层（Remotion/Pillow+FFmpeg）、视频拉片对标基准、成本预览确认、阶段 6/11/16 单文件离线 HTML 创作台看板，以及阶段 18 零依赖剪映专业版草稿 ZIP 导出。
metadata:
  version: "2.0.0"
  displayName: 短剧锻造厂（双模全链路短剧制作流水线）
  author: local
---

# Short-Drama Forge（短剧锻造厂 · V2.0）

完全独立、自包含的 18 阶段短剧全链路制作 Skill，兼顾「无人值守批量产能」与「导演可控精品精修」，可单独部署或移动至任意目录直接运行。

## 配置文件与凭据安全

- 本目录使用 `config.local.jsonc` 统一管理本地模型路由、凭据、本机工具路径与远端 233 GPU 主机设置；无凭据模板见 `config.example.jsonc`。
- 支持通过命令行 `--config <路径>` 或环境变量 `STORY2DRAMA_CONFIG` 指定自定义配置文件；H3 运行时校验与白模脚本已内置于 `scripts/h3_runtime/`，不依赖任何外部同级项目。
- 所有输出产物、日志、审查报告与交付清单严禁写入任何密钥或密码。

## 核心命令入口

在本目录使用 Python 3.9+ 运行统一入口 `scripts/forge_cli.py`：

```powershell
# 1. 工作站与模型体检（含内置 H3 运行时、Blender 4.5.9、ffmpeg、active/standby/missing 分级）
python scripts/forge_cli.py models-audit --local-only

# 2. 初始化项目（支持 --genre drama|action|xuanhuan、--director-style、--review-gates、--skip-previz、--lipsync-engine）
python scripts/forge_cli.py init --novel <小说.txt> --project <项目目录> --title <项目名> --episode-count 1 --director-style short_drama_sharp
python scripts/forge_cli.py director-styles

# 3. [可选前置] 对标剧视频自动拉片测量（支持 --video/--srt 自动测镜长/切点/音频节奏/接触表，锚定阶段 5/11 节奏）
python scripts/forge_cli.py benchmark --project <项目目录> --title "<对标剧名>" --video <对标EP01.mp4> --srt <对标EP01.srt>
# 亦支持纯手工录入：
python scripts/forge_cli.py benchmark --project <项目目录> --title "<对标剧名>" --source-tier T1 --transferable "0-3秒强冲突开门;15秒一反转" --non-transferable "原剧人物关系照搬"

# 4A. 全自动无人值守模式（硬门禁 + 预算三次止损 + 两遍 -16 LUFS 实测 + 阶段 6/11/16 自动出离线看板 + 阶段 18 自动导剪映草稿）
python scripts/forge_cli.py run --project <项目目录> --auto --to-stage 6
python scripts/forge_cli.py run --project <项目目录> --auto

# 4B. 精品导演精修模式（在阶段 5/6/7/9/12/14/17 自动暂停，等待哈希绑定审批令牌）
python scripts/forge_cli.py run --project <项目目录> --review-gates
python scripts/forge_cli.py approve --project <项目目录> --stage 5 --by "导演" --note "集纲与3秒钩子确认"

# 5. 成本预览确认 / 出稿前 C 系静态机检 / 离线 HTML 创作台 / 剪映草稿导出 / 独立质检
python scripts/forge_cli.py cost-preview --project <项目目录> --stage 9
python scripts/forge_cli.py confirm-cost --project <项目目录> --stage 9 --code <8位确认码> --by "制片"
python scripts/forge_cli.py static-check --project <项目目录> --autofix
python scripts/forge_cli.py dashboard --project <项目目录> --stage 11
python scripts/forge_cli.py dashboard --project <项目目录> --serve --port 8765
python scripts/forge_cli.py export-jianying --project <项目目录>
python scripts/forge_cli.py lint --project <项目目录>
python scripts/forge_cli.py plan-check --project <项目目录>
python scripts/forge_cli.py validate --project <项目目录> --strict
python scripts/forge_cli.py status --project <项目目录>
python scripts/forge_cli.py export --project <项目目录> --out <交付目录>
```

## 18 阶段职责与门禁体系（+ 可选 `00-benchmark/`）

| 阶段 | 目录 | 核心产出与处理机制 | 门禁性质 |
|---|---|---|---|
| 可选前置 | `00-benchmark/` | 对标视频自动拉片（切点/镜长分布/有声占比/LUFS/字幕密度/接触表）与《对标情报卡》`pacing_anchors`，自动锚定阶段 5/11 节奏 | 可选 |
| 1–3 | `01-environment/` ~ `03-init/` | 内置运行时与工具体检（缺失必报 WARNING）、`active/standby/missing` 分级、导演风格参数库绑定、写作/审稿双路由登记、原著切章 | 硬门禁 |
| 4–6 | `04-source-analysis/` ~ `06-script/` | 逐章节拍卡、承载力评估、`premise.json`（五阶门控+竖屏 3s/12s/15s 钩子）、逐集剧本、台词七维诊断 + 去 AI 味指纹 + 合规扫描①；阶段 6 结束后自动生成离线 HTML 看板 `dashboard-stage06.html` | 审批门 5 / 6；指纹与合规默认 WARN |
| 7–9 | `07-visual-setup/` ~ `09-asset-images/` | 14 维画风先行锁 + 资产去重/多造型 `stylings[]` + 阶段 8 角色视觉差异排异矩阵（防网红脸）与 16:9 场景五宫格（左 2/3 鸟瞰 + 右 1/3 四向）+ 阶段 9 主脸优先生成并用主脸图自动垫图锁脸 + 生成前成本预览 `cost-preview.json` | 资产冲突硬阻断；审批门 7 / 9 |
| 10–11 | `10-previs/` & `11-storyboard/` | 接通 `h3_runtime/whitemodel_video.py` + `make_motion_proxy.py` 输出经校验的 12fps 864×480 SAR 1:1 `motion proxy` 供 Ref2VA 绑定；阶段 11 集成 E01–E15 情境选镜、打戏 IAU 负载上限、FACS AU 微表情、`GROUP-*` 多镜合生与 `screen_texts` 叠层定义；接通 `h3_voice_audit.py` 做跨镜 F0 + 频谱质心审计；结束后自动生成 `dashboard-stage11.html` | 单脸/TTS 时长硬门禁；lint 与 F0 默认 WARN |
| 12–14 | `12-video-prompts/` ~ `14-generation/` | H3 方言提示词、出稿前 C 系静态机检（否定词失效改写/工程词清洗/IAU/FACS/画幅一致性/362 帧上限与 481 帧死锁禁令）、阶段 13 成本预览与分级预算 + 同 `prompt_sha256` 连败 3 次硬止损 + 样片先行 | 硬门禁 + 审批门 12 / 14 |
| 15–16 | `15-qa/` & `16-postprocess/` | 阶段 15 接通 `h3_runtime/h3_grid_check.py`（128px 固定网格 `clean/residual/suspected` + 轮廓图）+ 动作近静止 MAD 拦截 + `h3_voice_audit.py` 跨镜声学审计；阶段 16 支持 Remotion / 零依赖 Pillow+FFmpeg 系统面板/任务弹窗/手机消息图文叠层、单脸整帧 Wav2Lip/LatentSync、两遍 `loudnorm`（-16 LUFS）、合规扫描③、原子发布与自动生成 `dashboard-stage16.html` | 硬门禁（ASR/响度/口型/网格/动作静止） |
| 17–18 | `17-review/` & `18-delivery/` | 跨 Provider 独立审稿人引擎产出 `REV-NNN` 问题单与强钩子保护；阶段 18 在 SHA-256 闭环同时零依赖自动导出剪映专业版草稿 ZIP（`18-delivery/jianying/`，含视频/音轨/字幕轨/参考图） | 硬门禁 + 审批门 17 |

## 按需查阅参考文档

- 流水线合同与不变量：[pipeline-contract.md](references/pipeline-contract.md)
- 14 维画风先行锁：[style-lock-protocol.md](references/style-lock-protocol.md)
- 五阶剧作门控与竖屏节拍：[premise-and-gates.md](references/write-screenplay/premise-and-gates.md)
- 台词七维诊断与去 AI 味：[dialogue-doctor.md](references/write-screenplay/dialogue-doctor.md)
- 资产治理、连戏锁与标准锚点：[asset-governance.md](references/asset-governance.md)
- 导演决策、动作白模与量化 QA：[director-decision.md](references/director-decision.md)
- 质量门禁与失败分类：[quality-gates.md](references/quality-gates.md)
