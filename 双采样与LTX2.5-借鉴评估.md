# 双采样 / H3+LTX2.5 长视频方案 · 调研与借鉴评估

> 调研时间：2026-11-29
> 目标：判断「H3 双采样」和「ComfyUI + LTX2.5 + H3」两种模式，哪些能用于完善当前工作台。

## 0. 先说结论

| 方案 | 对当前工作台的价值 | 建议 |
|---|---|---|
| **H3 原生双采样**（低清一采 → 高清二采） | 高：同模型、同音频、同角色，不需要新模型 | **优先试点** |
| **H3 → LTX2.5 latent 适配 + LTX 精修** | 中：能上 1080p/4K、速度快，但要 35GB+ 新模型和自定义节点 | 作为第二阶段备选 |
| **H3 / LTX 双引擎切换** | 低：偏创作选择，不是长视频刚需 | 暂不做 |
| **AutoContext / Director 这类现成节点** | 高：已经封装了分段、二采、接缝、面部修复、缓存 | **先评估接入，避免重复造轮子** |

---

## 1. 查到的资料

| 资料 | 关键内容 |
|---|---|
| [H3 长视频实战（AIGC秋叶）](https://mp.weixin.qq.com/s/tLJNClxKk3HpqwIoP5lKCA) | 每段 10 秒、latent 接力；Subject 定义 + 时间码；Ref2VA 3–4 张参考图；243 帧 |
| [H3 双采原理与痛点根治](http://mp.weixin.qq.com/s?__biz=Mzg5NjY0MTI0OQ==&mid=2247483693&idx=1&sn=a146970cd9fd548de7a68af2ef644e49) | 一采低清、二采高清；SplitSigmas 高低频；解决单采糊、脸崩、接缝；兼容秋叶包 + 导演台 |
| [8G 显存跑 H3 + LTX2.5 二采长视频](http://mp.weixin.qq.com/s?__biz=MzY4OTMyODY2NA==&mid=2247484973&idx=1&sn=69fc6cd95167f801fb9d2af4e720cc16) | H3 一采出底片，LTX2.5 二采放大；10 秒竖屏一条流水线；0.4→0.8 百万像素、Multiple=32、15 秒 |
| [AutoContext 节点](https://github.com/supElement/ComfyUI_MinimaxH3_AutoContext) | 分段推理 + 段间锚定 + 提示词时间轴切片 + 二采 + 接缝修正 + 面部修复 + latent 缓存 |
| [H3 Director](https://github.com/AiMixer/ComfyUI_MiniMaxH3_Director) | 多段导演台；Refine 支持 refine / upscale / latent_upscale；可换二采 UNET；`images_pre_refine` 对比 |
| [H3-to-LTX Adapter](https://github.com/shinrali/ComfyUI-H3-to-LTX-Adapter) | 把 H3 latent 直接转成 LTX-2.5 VAE latent，跳过解码/重编码；不转换音频 |
| [Dual Engine H3+LTX25](https://huggingface.co/joeygambino/Dual-Engine-H3-LTX25) | 同一脚本/图，开关切换 H3 或 LTX；LTX 可单次 385 帧 1920×1088 |
| [H3 放大六路线](https://huggingface.co/AI-KSK/minimax-h3-video-upscale-six-routes-294) | LTX2.5 V2V、Ref2VA 2/3 阶段、通用单采等多种放大路线 |

> 两篇微信公众号正文被微信验证页挡住，以上依据可检索摘要与开源实现文档整理。

---

## 2. H3 双采样到底在做什么

一句话：**一采只负责“动起来”，二采负责“变清楚”**。

```
一采（低分辨率，0.4MP 左右）
  → 画面/动作/音频先成立
  → latent 放大（插值 / H3 3D latent upscaler / 换模型）
  → 二采（高分辨率，denoise 0.4–0.6，锁音频）
  → 细节、皮肤、材质、边缘变清晰
```

关键参数（来自 AutoContext / Director 文档）：

- `latent_input`：接入一采 latent 即进入二采
- 二采分辨率以输入 latent 为准，忽略 width/height
- `lock_audio`：二采只重画视频，复用一采音频
- `SplitSigmas`：只跑低 sigma 段提细节，速度快、少改动作
- `video_context_denoise`：二采续接强度；接 SplitSigmas 时设 1.0 防花屏，接缝不连续可降 0.3–0.5
- `Minimax_H3_Seam_Correction`：段间像素域接缝修正
- 面部修复：Face Cut / Resample / Blend，专门救小脸崩坏
- latent 缓存：按分段缓存，中断后可跳过已跑分段

## 3. H3 + LTX2.5 模式在做什么

两条常见路线：

### 3.1 H3 一采 → LTX2.5 二采放大

```
H3 低清底片（带音频）
  → H3 latent 分离音视频
  → H3→LTX Adapter 转成 LTX latent
  → LTX2.5 3-step refiner / V2V 放大到 1080p/4K
  → 音频单独保留，最后与 LTX 画面 mux
```

优点：

- LTX2.5 原生高分辨率、速度快
- 不用把 H3 解码成 RGB 再用 LTX VAE 重编码（Adapter 直接转 latent）
- 适合低显存：H3 只管低清，LTX 管高清

风险：

- **Adapter 不转换音频**，必须自己分离、保留、重新封装
- LTX 精修可能改脸/改细节，需要低 denoise + 参考约束
- 需要 LTX2.5 模型（约 35GB+）、Adapter、自定义节点
- M5 Max 上的实测数据还没有

### 3.2 H3 / LTX 双引擎切换

同一份脚本，开关决定用 H3 还是 LTX：

- H3：一镜到底、音画同步、角色参考强
- LTX：多镜一次生成、高分辨率、帧率高

这不是“长视频接力”，更像“同一剧本两种拍法”，对当前工作台优先级不高。

---

## 4. 当前工作台缺什么

| 能力 | 现状 | 差距 |
|---|---|---|
| 一采 | H3 720p / 480p 已通 | 无低清快速底片模式 |
| 二采 | 无 | 缺 latent 放大 + 二采工作流 |
| 接缝 | `chain_from` 尾帧 | 无像素域接缝修正 |
| 面部修复 | 无 | 长镜头小脸会崩 |
| latent 缓存 | 无 | 中断要重跑 |
| 长视频分段 | 平台自动拆 56 帧 | 无 context 锚定、无时间轴切片 |
| 高分辨率 | 720p 上限 | 无 1080p/4K 路线 |
| 提示词 | 短句 60–90 词 | 无 Subject / 时间码长模板 |

本地已有可用的 H3 原生节点：

- `MiniMaxH3ContextWindows`：窗口 124 / 重叠 39，可能让长序列不爆显存
- `MiniMaxH3AddGuide`：把上一段结尾 22/39 帧锚到下一段，强于单张尾帧
- `MiniMaxH3LatentUpscaleWithModel`：需要 3D upscaler 权重（本地没有）

本地没有：

- LTX2.5 模型、LTX VAE、H3→LTX Adapter
- AutoContext / Director 自定义节点
- `latent_upscale_models` 权重
- 文章里的 Motion Context 保存/加载节点

---

## 5. 建议的落地顺序

### P5.2a H3 原生二采试点（优先）

目标：不引入 LTX，先把“低清一采 → 720p 二采”跑通。

1. 一采：480×864 / 124 帧 / 6 步 → 底片
2. latent 放大：先用简单 `LatentUpscale` 到 720×1280，再评估是否需要 3D upscaler 权重
3. 二采：H3 同模型，denoise 0.45–0.6，锁音频
4. 对比：一采 vs 二采的清晰度、脸、动作变化、耗时
5. 成功则加「精修」开关：先生成底片 take，再手动/自动二采，产出 `_refined` take

**不需要新模型，风险最低，建议先做。**

### P5.2b AutoContext / Director 接入评估

如果二采效果成立，再评估现成节点：

- AutoContext 已经做了：分段、context 锚定、时间轴切片、二采、接缝、面部修复、缓存
- Director 已经做了：多段导演台、Refine、upscale/latent_upscale、二采换 UNET

优点：省去自研分段/接缝/缓存；缺点：第三方节点、依赖多、要适配 M5。

建议：先在独立 ComfyUI 测试环境装一个，跑一条 10 秒 720p，评估稳定性后再决定是否接进工作台。

### P5.2c LTX2.5 二采（按需）

只有满足以下条件才做：

- 需要 1080p/4K 交付
- 愿意下载 35GB+ LTX 模型
- 接受 Adapter 不转音频、需要单独 mux
- 愿意做 identity A/B（LTX 可能改脸）

---

## 6. 实验矩阵

| 实验 | 输入 | 观察 |
|---|---|---|
| A. H3 一采 480p 5s | 124 帧 | 基线：动作/音频/耗时 |
| B. A → 二采 720p denoise 0.5 | 同 latent | 清晰度、脸、动作偏移、耗时 |
| C. B 加 SplitSigmas | 低 sigma | 是否更快、是否花屏 |
| D. 二采 + 接缝修正 | 多段 | 接缝是否消失 |
| E. 二采 + 面部修复 | 小脸镜头 | 脸是否稳住 |
| F. AutoContext 同参数 | 10s 720p | 对比自研流程 |
| G. LTX2.5 二采 | 同底片 | 速度/清晰度/identity/音频 |

验收：

- 二采后人物身份不漂移
- 音频不变
- 接缝 ≤1 帧
- 耗时可接受（≤1.5× 一采）

---

## 7. 最终建议

1. **先做 H3 原生二采**：同模型、同音频、同角色，最贴合当前工作台，不需要 LTX 的 35GB。
2. **同时评估 AutoContext**：它已经把分段、二采、接缝、面部修复、缓存做完了，可能比自研快。
3. **LTX2.5 作为高分辨率备选**：等 720p 二采跑通、确有 1080p/4K 需求再上。
4. **长视频连续性**：优先用 `ContextWindows` + `AddGuide` 做同机位接力；换场景断链。
