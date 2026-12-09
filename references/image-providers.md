# 生图模型配置与使用方式

阶段 9 的每个资产按固定顺序尝试云端模型。只有当前模型请求失败、返回结构错误、没有图片数据或图片下载失败时，才尝试下一个模型。

## 默认优先级

| 顺序 | Provider | 模型 | 请求质量 | 接口 |
|---|---|---|---|---|
| 1 | ChatGPT 兼容服务 | `gpt-image-2.6-sunburst` | `quality=max` | `https://ai.fukoai.xyz/v1/images/generations` |
| 2 | ChatGPT 兼容服务 | `gpt-image-2.6-flare` | `quality=max` | `https://ai.fukoai.xyz/v1/images/generations` |
| 3 | 旧图片服务 | `gpt-image-2.6` | 不额外指定 | `http://192.0.2.10:3000/v1/images/generations` |
| 4 | 233 回退队列 | Qwen-Image 2.1 → Z-Image Turbo → FLUX.1-dev | 按远程 worker 配置 | SSH `192.0.2.20` |

这里的 `max` 是图片质量档位，请求字段为 `quality`，不要写成文本模型使用的 `reasoning_effort`。`max` 可能增加生成延迟和费用。

新模型与 API key 已按任务要求写入 [config.local.jsonc](../config.local.jsonc) 的 `image_primary`。运行时不会把 key 复制到项目文件、prompt、manifest、日志或交付包。

## 自动流水线中的使用方式

完成阶段 8 的资产提示词后，运行：

```powershell
python scripts/novel_to_drama.py run --project <项目目录> --from-stage 9 --to-stage 9 --auto
```

脚本自动执行以下行为：

1. 对每个资产生成任务，先请求 Sunburst，再请求 Flare。
2. 两个新模型都失败时，尝试旧 `gpt-image-2.6`。
3. 三个云端模型都失败时，写入 `runtime/fallback-queue.jsonl` 和 `runtime/remote-image-dispatch.json`，然后阻断阶段 9，不伪造图片。
4. 成功后在 `assets/generated/manifest.json` 的每个资产记录中保存实际 `provider`、`model`、`quality`、路径、哈希和状态。
5. 已存在的资产文件继续复用，不重复调用模型。

## 直接调用 Sunburst 或 Flare

下面示例使用 Sunburst。使用 Flare 时只需把 `model` 改为 `gpt-image-2.6-flare`，仍保留 `quality="max"`。

```powershell
$headers = @{
  Authorization = "Bearer $env:STORY2DRAMA_IMAGE_PRIMARY_API_KEY"
  "Content-Type" = "application/json"
  "User-Agent" = "short-drama-forge/1.0.0"
}
$body = @{
  model = "gpt-image-2.6-sunburst"
  quality = "max"
  prompt = "一位年轻侠客的脸部特写参考图，只含一个角色，正面近景，统一服装，纯白背景，无文字水印"
  size = "1024x1024"
  n = 1
} | ConvertTo-Json -Depth 6
$response = Invoke-RestMethod `
  -Method Post `
  -Uri "https://ai.fukoai.xyz/v1/images/generations" `
  -Headers $headers `
  -Body ([System.Text.Encoding]::UTF8.GetBytes($body)) `
  -TimeoutSec 600

$image = $response.data[0]
$out = Join-Path (Get-Location) "sunburst.png"
if ($image.b64_json) {
  [System.IO.File]::WriteAllBytes($out, [System.Convert]::FromBase64String($image.b64_json))
} elseif ($image.url) {
  Invoke-WebRequest -Uri $image.url -OutFile $out -TimeoutSec 180
} else {
  throw "接口没有返回 b64_json 或 url"
}
Write-Output $out
```

## 环境变量覆盖

| 变量 | 用途 |
|---|---|
| `STORY2DRAMA_IMAGE_PRIMARY_URL` | 覆盖新主服务完整生成接口，默认 `https://ai.fukoai.xyz/v1/images/generations` |
| `STORY2DRAMA_IMAGE_PRIMARY_API_KEY` | 覆盖新主服务 API key |
| `STORY2DRAMA_IMAGE_PRIMARY_MODELS` | 覆盖新主服务模型及顺序，默认 `gpt-image-2.6-sunburst,gpt-image-2.6-flare` |
| `STORY2DRAMA_IMAGE_PRIMARY_QUALITY` | 覆盖新主服务质量档位，默认逐模型使用 `max`；可按服务端能力改为 `xhigh`、`high` 等 |
| `STORY2DRAMA_IMAGE_BASE` | 覆盖旧回退服务 base URL，默认跟随 `STORY2DRAMA_API_BASE` |
| `STORY2DRAMA_IMAGE_BEARER` | 覆盖旧回退服务 Bearer |
| `STORY2DRAMA_IMAGE_KEY` | 覆盖旧回退服务 API key |
| `STORY2DRAMA_IMAGE_MODEL` | 覆盖旧回退模型，默认 `gpt-image-2.6` |

```powershell
$env:STORY2DRAMA_IMAGE_PRIMARY_MODELS = "gpt-image-2.6-flare,gpt-image-2.6-sunburst"
$env:STORY2DRAMA_IMAGE_PRIMARY_QUALITY = "max"
python scripts/novel_to_drama.py run --project <项目目录> --from-stage 9 --to-stage 9 --force
```
