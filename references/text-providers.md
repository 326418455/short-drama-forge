# 文本模型配置与使用方式

本 skill 的原著分析、分集、剧本、资产拆解、分镜、视频提示词和文本审查统一走 `llm_json()`。每次文本请求按下面的顺序独立尝试，前一个模型请求失败或没有返回可解析的 JSON 时才尝试下一个。

## 默认优先级

| 顺序 | Provider | 模型 | 推理强度 | Base URL |
|---|---|---|---|---|
| 1 | OpenCode Go | `deepseek-v4.1-flash` | `max` | `https://opencode.ai/zen/go` |
| 2 | 阿里云 MaaS（aili） | `deepseek-v4.1-flash-1017` | `max` | `https://ws-your-workspace-id.cn-beijing.maas.aliyuncs.com/compatible-mode/v1` |
| 3 | ChatGPT 兼容服务 | `gpt-6.2-astra` | `max` | `https://ai.fukoai.xyz/v1` |
| 4 | ChatGPT 兼容服务 | `gpt-6.2-sol` | `max` | `https://ai.fukoai.xyz/v1` |

所有模型发送 `reasoning_effort=max`；若 aili 网关拒绝该字段，自动去掉后重试一次。

四个云端模型都失败时，才使用原有 233 机器上的 Ollama `qwen3:32b` 作为最后回退。旧 `192.0.2.10` 服务不再承担默认文本生成，仅作为新增生图模型之后的图片回退服务。

完整配置和 API key 已按任务要求直接保存在 [config.local.jsonc](../config.local.jsonc)。不要把包含凭据的 skill 公开分发；项目文件、日志、提示词、manifest 和交付包仍不得复制这些 key。

## 自动流水线中的使用方式

无需额外安装 SDK。运行 `run --auto` 或只运行文本阶段时，脚本会自动：

1. 从 `config.local.jsonc` 读取三组 provider。
2. 严格按 OpenCode 一个模型、aili 一个模型、ChatGPT 两个模型的顺序调用。
3. 请求严格 JSON；连接错误、HTTP 错误、响应结构错误或 JSON 解析错误会触发下一模型。
4. OpenCode 请求自动附带稳定的 `x-opencode-session` 和明确的 `User-Agent`；aili 使用 OpenAI 兼容的 Bearer 认证。
5. 如果 aili 返回 400/422 并拒绝 `reasoning_effort`，脚本会对同一模型去掉该字段重试一次，再切到下一个模型。
6. 项目运行时文件只记录 provider、base URL、模型和配置状态，不记录 API key。

```powershell
python scripts/novel_to_drama.py run --project <项目目录> --from-stage 4 --to-stage 6 --auto
```

实际请求地址由 base URL 自动规范化：

- OpenCode：`https://opencode.ai/zen/go/v1/chat/completions`
- aili：`https://ws-your-workspace-id.cn-beijing.maas.aliyuncs.com/compatible-mode/v1/chat/completions`
- ChatGPT：`https://ai.fukoai.xyz/v1/chat/completions`

## OpenCode Go 直接调用

认证方式为 `Authorization: Bearer <api_key>`。OpenCode Go 还要求客户端标识和稳定会话 ID；同一次创作会话应复用同一个 `x-opencode-session`，不要每次随机生成。

下面示例使用 `deepseek-v4.1-flash`，也是当前 OpenCode 默认唯一模型。

```powershell
$headers = @{
  Authorization = "Bearer $env:STORY2DRAMA_OPENCODE_API_KEY"
  "Content-Type" = "application/json"
  "User-Agent" = "short-drama-forge/1.0.0"
  "x-opencode-session" = "short-drama-forge-manual-001"
}
$body = @{
  model = "deepseek-v4.1-flash"
  reasoning_effort = "max"
  response_format = @{ type = "json_object" }
  messages = @(
    @{ role = "system"; content = "你是短剧编剧，只返回严格 JSON。" },
    @{ role = "user"; content = "输出 {\"summary\":\"一句话故事\"}，故事主题为久别重逢。" }
  )
} | ConvertTo-Json -Depth 8
$response = Invoke-RestMethod `
  -Method Post `
  -Uri "https://opencode.ai/zen/go/v1/chat/completions" `
  -Headers $headers `
  -Body ([System.Text.Encoding]::UTF8.GetBytes($body))
$response.choices[0].message.content
```

## 阿里云 MaaS（aili）直接调用

`aili` 是 OpenAI Chat Completions 兼容服务，认证方式为 `Authorization: Bearer <api_key>`，不需要 `x-opencode-session`。模型名必须使用部署名 `deepseek-v4.1-flash-1017`，推理强度为 `max`。部分网关会拒绝 `reasoning_effort` 字段；自动流水线遇到 400/422 时会对同一模型去掉该字段重试一次。

```powershell
$headers = @{
  Authorization = "Bearer $env:STORY2DRAMA_AILI_API_KEY"
  "Content-Type" = "application/json"
  "User-Agent" = "short-drama-forge/1.0.0"
}
$body = @{
  model = "deepseek-v4.1-flash-1017"
  reasoning_effort = "max"
  response_format = @{ type = "json_object" }
  messages = @(
    @{ role = "system"; content = "你是短剧编剧，只返回严格 JSON。" },
    @{ role = "user"; content = "输出 {\"summary\":\"一句话故事\"}，故事主题为久别重逢。" }
  )
} | ConvertTo-Json -Depth 8
$response = Invoke-RestMethod `
  -Method Post `
  -Uri "https://ws-your-workspace-id.cn-beijing.maas.aliyuncs.com/compatible-mode/v1/chat/completions" `
  -Headers $headers `
  -Body ([System.Text.Encoding]::UTF8.GetBytes($body))
$response.choices[0].message.content
```

## ChatGPT 兼容服务直接调用

同样使用 OpenAI Chat Completions 格式和 Bearer 认证，不需要 `x-opencode-session`。下面示例使用 `gpt-6.2-astra`，也可以把模型名换成 `gpt-6.2-sol`。

```powershell
$headers = @{
  Authorization = "Bearer $env:STORY2DRAMA_CHATGPT_API_KEY"
  "Content-Type" = "application/json"
}
$body = @{
  model = "gpt-6.2-astra"
  reasoning_effort = "max"
  response_format = @{ type = "json_object" }
  messages = @(
    @{ role = "system"; content = "你是短剧编剧，只返回严格 JSON。" },
    @{ role = "user"; content = "输出 {\"summary\":\"一句话故事\"}，故事主题为久别重逢。" }
  )
} | ConvertTo-Json -Depth 8
$response = Invoke-RestMethod `
  -Method Post `
  -Uri "https://ai.fukoai.xyz/v1/chat/completions" `
  -Headers $headers `
  -Body ([System.Text.Encoding]::UTF8.GetBytes($body))
$response.choices[0].message.content
```

## 环境变量覆盖

skill 内置配置可直接使用。需要临时替换服务、key 或模型顺序时，使用以下环境变量；逗号分隔的模型列表会覆盖对应 provider 的全部默认模型。

| 变量 | 用途 |
|---|---|
| `STORY2DRAMA_OPENCODE_BASE_URL` | 覆盖 OpenCode base URL，默认 `https://opencode.ai/zen/go` |
| `STORY2DRAMA_OPENCODE_API_KEY` | 覆盖 OpenCode API key |
| `STORY2DRAMA_OPENCODE_MODELS` | 覆盖 OpenCode 模型及顺序，默认 `deepseek-v4.1-flash` |
| `STORY2DRAMA_AILI_BASE_URL` | 覆盖 aili base URL，默认 `https://ws-your-workspace-id.cn-beijing.maas.aliyuncs.com/compatible-mode/v1` |
| `STORY2DRAMA_AILI_API_KEY` | 覆盖 aili API key |
| `STORY2DRAMA_AILI_MODELS` | 覆盖 aili 模型及顺序，默认 `deepseek-v4.1-flash-1017` |
| `STORY2DRAMA_CHATGPT_BASE_URL` | 覆盖 ChatGPT base URL，默认 `https://ai.fukoai.xyz/v1` |
| `STORY2DRAMA_CHATGPT_API_KEY` | 覆盖 ChatGPT API key |
| `STORY2DRAMA_CHATGPT_MODELS` | 覆盖 ChatGPT 模型及顺序，默认 `gpt-6.2-astra,gpt-6.2-sol` |
| `STORY2DRAMA_TEXT_REASONING_EFFORT` | 显式覆盖所有模型的推理强度；未设置时使用逐模型配置 |

```powershell
$env:STORY2DRAMA_OPENCODE_MODELS = "deepseek-v4.1-flash"
$env:STORY2DRAMA_CHATGPT_MODELS = "gpt-6.2-sol,gpt-6.2-astra"
python scripts/novel_to_drama.py run --project <项目目录> --from-stage 4 --to-stage 4 --force
```

`max` 可能增加响应时间和推理 token 消耗。只有明确需要覆盖服务端能力时才设置 `STORY2DRAMA_TEXT_REASONING_EFFORT`，以免把不支持 `max` 的模型强制设为同一档位。
