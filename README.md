# Short-Drama Forge（短剧锻造厂）

> 独立自包含的 18 阶段双模（全自动批量 + 精品导演精修）短剧制作 Skill，覆盖小说 → 剧本 → 分镜 → 生成 → 审片 → 交付全链路。

完整说明见 **[SKILL.md](SKILL.md)**。

## 快速开始

需要 Python 3.9+。

```powershell
# 1. 工作环境体检（H3 运行时 / Blender / ffmpeg）
python scripts/forge_cli.py models-audit --local-only

# 2. 初始化项目
python scripts/forge_cli.py init --novel <小说.txt> --project <项目目录> --title <剧名> --episode-count 1

# 3. 无人值守全自动运行
python scripts/forge_cli.py run --project <项目目录> --auto

# 3'. 或导演精修模式（关键阶段等待审批令牌）
python scripts/forge_cli.py run --project <项目目录> --review-gates
```

## 目录结构

| 路径 | 说明 |
| --- | --- |
| `SKILL.md` | Skill 主入口与完整用法 |
| `agents/` | Agent 配置 |
| `references/` | 阶段手册、提示词手册、质量门禁等参考文档 |
| `scripts/` | 统一 CLI `forge_cli.py`、18 个阶段模块、H3 运行时与工具链 |
| `tests/` | 回归测试 |
| `config.example.jsonc` | 配置模板（无凭据） |

## 配置与凭据

复制 `config.example.jsonc` 为 `config.local.jsonc` 后填入本机模型路由、工具路径与远端主机信息。
`config.local.jsonc` 已在 `.gitignore` 中排除，请勿提交任何密钥或密码。

## 许可证

未声明许可证前，保留所有权利。