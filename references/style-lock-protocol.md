# 14 维画风先行锁协议（Style Lock Protocol）

> 14 维画风先行锁与风格解耦规范，适配 `config.local.jsonc` 中的 `gpt-image-2.6-sunburst` / `-flare`。

## 一、核心原则
1. **画风先行，未锁不动笔**：阶段 7 在批量生成任何角色/场景/道具资产图之前，先冻结 `07-visual-setup/style-lock.json` 并用 `gpt-image-2.6-sunburst`（`quality=max`）出 **1 张画风定调确认图**（`07-visual-setup/style-lock-confirm.png`）。
2. **三铁律**：
   - **单值律**：每个维度只选 1 个明确值，禁止“写实带一点二次元”式模糊混写。
   - **可观察律**：只写镜头可见的材质、光比、色温、景深、笔触，不写抽象形容词（如“高级感”“电影感”）。
   - **去指针律**：正文禁用导演名、影视剧名、工作室名，转译为客观视觉参数。
3. **只贴资产图，绝不污染视频提示词**：`style-lock.json` 的 `frozen_style_prompt` 由 `asset_governance.apply_style_lock_prefix()` 自动前置注入阶段 8 资产图提示词；**阶段 12 视频提示词严禁重复堆砌长画风词**（画风由 Ref2VA / I2VA 参考图稳定带入，把 token 留给动作、构图、台词与声音）。

## 二、14 维画风轴（`07-visual-setup/style-lock.json` 字段）
1. `medium`（影像基底：写实影视 / 3D 国漫 / 2D 动态漫 / 水墨仙侠 / 赛博霓虹）
2. `aspect_ratio`（画幅：9:16 / 16:9）
3. `color_palette`（主色盘与点缀色）
4. `saturation`（饱和度档位）
5. `contrast_ratio`（光比，如 `1:5` 单侧硬光 / `1:2` 柔光）
6. `key_light_temp`（主光色温：冷青 / 暖钨丝 / 自然日光）
7. `lens_language`（常规焦段与景深区间，如 35–85mm 中浅景深）
8. `skin_texture`（肤质与面部细节处理）
9. `costume_material`（服装材质质感：亚麻/丝绸/做旧皮革/战甲反光）
10. `environment_density`（环境细节密度与空气介质：雨雾/微尘/干净室内）
11. `line_or_shading`（勾线/着色方式：无勾线写实 / 细墨线赛璐璐 / 厚涂体积光）
12. `grain_finish`（颗粒与胶片/数字收尾质感）
13. `forbidden_artifacts`（禁止项：无文字水印、无字幕、无网红磨皮塑料脸）
14. `frozen_style_prompt`（由上述维度压缩而成的一段纯正面画风前缀，≤120 字）
