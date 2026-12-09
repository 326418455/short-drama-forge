# 导演决策层、动作白模与 H3 物理交付规范

> L1 导演决策层、动作实证与 Blender 4.5.9 白模产线、量化 QA、跨模型独立审稿与平台合规体系。

## 一、L1 导演决策层（阶段 11 前置 `director-decision.json`）
在拆分每场分镜前，先对每个节拍做机位决策，杜绝临场盲选：
1. **情境映射（E01–E15）**：按冲突压迫、情绪反转、秘密揭晓、孤立无援、高光反击、冷酷审视等 15 类情境确定核心组合（80% 锁死）+ 辅助锚点（15%）+ 情绪峰值增强项（5%，每段最多 1 镜）。
2. **构图雷区 A/B 白名单**：
   - **A 类（需白名单解锁）**：正面居中对称（仅仪式感/压迫宣告解锁）、纯背影（必须保留发型/服装线索或已有双人继承参考）。
   - **B 类（永不解锁）**：物体穿身、服装突变、多出路人、画面文字水印。
3. **12 条 H3 兼容软门禁（`scripts/script_lint.py`）**：文戏单镜 ≤6s、禁 ≥70% 雷同镜长、对话密度 ≥2 字/s、禁连续 ≥3 镜固定或同运镜族、景别与身体部位匹配、画面必含背景+光向、多人镜必含前中后景层次、动作镜事件密度达标。

## 二、动作戏与 Blender 4.5.9 动态白模闭环（阶段 10/11 联动）
1. **H3 动作实证法则**：
   - 默认 **5 秒一个动作单元**，编排 **5–7 个主要动作事件**（起势 → 位移 → 接触 → 受力回执 → 新劣势），少于 5 个事件 H3 会自动填入慢放与对峙。
   - **严禁多张动作相位关键帧 + Add Guide**（会导致钉帧与硬切）。
   - **32px 画布对齐、362 帧单段硬上限、481 帧自旋死锁强制禁止**（由 `h3_contract.py` 硬拦截）。
2. **两段式白模闭环（修复 H2 时序倒挂）**：
   - **阶段 10（`10-previs/`）**：依据剧本与 `canon.json` 生成每场景 3D 坐标系、180° 轴线机位侧与初始站位 `spatial-layout.json`。
   - **阶段 11 后置钩子（`whitemodel_runner.py`）**：对标记 `needs_whitemodel_proxy=true` 的复杂打斗/走位镜头，自动调用本机 `E:\Blender\blender-4.5.9-windows-x64\blender.EXE` 渲染灰模并压制 **12fps 864×480 SAR 1:1 `motion proxy`** 存入 `10-previs/proxies/`，自动回写 `shot["white_model"]` 供阶段 12 绑定 H3 `Ref2VA` `<Video 1>`（白模只控动作与运镜，身份始终由角色原图负责）。纯文戏可传 `--skip-previz` 跳过。

## 三、声画量化验收（阶段 11 / 15 / 16）
- **声学 F0 审计（`voice_f0_audit.py`）**：同角色跨镜 F0 极差 ≤2.0 半音；同场不同角色 F0 间距 ≥3.0 半音或 ≥25 Hz（初版软门禁 WARN）。
- **网格与动作静止 QA（`grid_and_motion_qa.py`）**：128px 固定网格严格区分 `clean / residual / suspected`（绝不把 `residual` 改写成 `clean`）；动作段近静止比例（帧间 MAD < 1.0）> 20% 或连续静止 > 0.5s 判 `slow_motion_suspected`，禁止用后期变速掩盖。
- **两遍 `loudnorm` 实测（`postprocess.py`）**：沿用配置目标 **-16 LUFS**（`TP -1.5`、`LRA 11`），移除 `alimiter` 防压闷；编码后实测 `|I - (-16)| ≤ 0.7 dB` 且 `TP ≤ -1.0 dBTP` 写入 `evidence.json`。

## 四、平台合规与跨模型独立审稿（阶段 6 / 12 / 16 / 17）
- **合规扫描（`compliance_scanner.py`）**：扫描剧本、视频提示词与 SRT 字幕，命中高风险词给出保留剧情功能的物理替换描写；默认 WARN，支持 `approved_risks[]` 豁免。
- **独立审稿（`independent_review.py`）**：自动从 `config.local.jsonc` 的 4 条文本路由中避开阶段 6 写作 Provider，输出 `REV-NNN` 问题单（`craft_default`/`taste_option` 最高只许 `minor`/`note`）、四态结论（`APPROVE / APPROVE_WITH_NOTES / PROVISIONAL / REVISE`）及 `## 被删的强钩子` 保护列表。
