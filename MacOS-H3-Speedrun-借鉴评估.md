# MacOS-H3-Speedrun 借鉴评估

> 仓库：<https://github.com/EvolvingLMMs-Lab/MacOS-H3-Speedrun>
> 定位：Apple Silicon 上的 MiniMax H3 ComfyUI 加速工作流集，不是 Agent skill。
> 对我们的价值：**比前几个 skill 更直接**，因为目标硬件就是 Mac，且给了 96–128GB 档。

## 一、它是什么

- 按统一内存自动选工作流：24 / 32 / 48 / 64 / 96 / 192GB
- 我们 M5 Max 128GB 对应 **96–128GB 档**
- 96–128GB 用 **BF16-pruned 标准 ComfyUI 图**，不再走 MLX
- 三种模式：
  - **Turbo 4 Fast**：4 步，草稿
  - **Turbo 8 Balanced**：8 步，平衡
  - **Full 20 Quality**：20 步，无 Turbo，FBC + SolAttn
- 依赖节点：
  - `ComfyUI-MiniMax-H3-Staged`
  - `ComfyUI-MiniMax-H3-Turbo`
  - `ComfyUI-MiniMaxH3-FirstBlockCache`
  - `ComfyUI-Spectrum-MiniMax-H3`
  - `ComfyUI-SolAttn-MPS`
  - `ComfyUI-MiniMax-H3-MLX-SolAttn`（MLX 档用，96+ 不需要）
- 模型：
  - qwen3vl 32B **BF16**（51GB）
  - fl2va pruned BF16（40GB）
  - video/audio VAE
  - **Turbo v4-600 LoRA**（779MB）
- 96–128GB 档峰值约 **63.35GB**
- 官方建议 ComfyUI 启动加 `--use-pytorch-cross-attention`
- 明确警告：**不要 `--force-fp16` / `--fp16-unet` / `--fp16-text-enc`**；错误精度会 NaN/花屏，甚至报 `SaveVideo: avcodec_send_frame() returned 22`

## 二、和我们现在的差别

| 项 | Speedrun | 我们 |
|---|---|---|
| 底模 | fl2va pruned BF16 | fl2va pruned BF16（B 方式用 ref2va 还没切） |
| 文本编码 | qwen3vl 32B BF16 51GB | Qwen3VL 32B GGUF 14GB |
| Turbo LoRA | v4-600（779MB） | v1.0 8-step（1.9GB） |
| 采样器 | `MiniMaxH3TurboSampler` | `SamplerCustomAdvanced` + res_multistep |
| 步数 | 4 / 8 / 20 三档 | 固定 6 步 |
| 加速 | SolAttn MPS | 无 |
| Full20 | FBC + SolAttn | 无 |
| 启动 | `--use-pytorch-cross-attention` | 未显式加 |
| 精度 | BF16，禁 force-fp16 | BF16，未 force-fp16（这点没走错） |

## 三、我们走弯的地方

### 1. 固定 6 步，没有模式梯度

我们所有镜头都用 6 步，既不是 Turbo4，也不是 Turbo8，也不是 Full20。

- 草稿应该用 **Turbo4**（4 步）
- 平衡用 **Turbo8**（8 步）
- 最终对比用 **Full20**（20 步，无 Turbo）
- 6 步卡在中间，速度不如 4，质量不如 8/20

这不是“错”，但**没有把速度/质量档位化**，导致每次都在同一个点试。

### 2. 没用 SolAttn

Speedrun 的 96–128GB 档直接开 SolAttn，README 给的 480p 5.17s 数据：

- Native MPS SDPA：4分39秒
- SolAttn：**3分14秒**

我们 5.17s 大约 6 分钟；差距可能来自 SolAttn + Turbo4 + TurboSampler。

### 3. Turbo LoRA / Sampler 不是同一个

Speedrun 用：

- `MiniMaxH3TurboLoRA`（v4-600）
- `MiniMaxH3TurboSampler`

我们用：

- `LoraLoaderModelOnly`（v1.0 8-step）
- `SamplerCustomAdvanced` + `res_multistep`

这两套不是等价替换；v4-600 + 专用 sampler 才是它测过的组合。

### 4. Full20 没有 FBC

Speedrun 的 Full20 用 `ApplyMiniMaxH3FirstBlockCache`：

- `H3 Safe — 0.08 / max 2`
- 20 步、euler、SolAttn

我们的 20 步（如果跑）没有 FBC，会明显更慢。

### 5. 精度警告正好对上我们之前的 SaveVideo 错误

Speedrun README 明确写：

> 错误精度会在第一步产生 NaN/花屏，并可能最终显示为 `SaveVideo: avcodec_send_frame() returned 22`

我们 243 帧那次就是 `avcodec_send_frame() returned 22`。虽然不一定是精度问题，但这条值得排查：确认没有 force-fp16、没有 fp16-unet/text-enc。

## 四、值得吸收

### 立刻可做

1. **工作台加三档模式**
   - `fast`：4 步，Turbo v4，草稿
   - `balanced`：8 步，Turbo v4
   - `quality`：20 步，无 Turbo，FBC + SolAttn
2. **启动 ComfyUI 加 `--use-pytorch-cross-attention`**
3. **确认没有 force-fp16 / fp16-unet / fp16-text-enc**
4. **先不换 qwen BF16**：51GB 太大，现有 GGUF 14GB 先跑；SolAttn/Turbo 节点如果能兼容 GGUF，再考虑

### 中期可做

5. **装 SolAttn-MPS + Turbo 节点**，用 480p 5s 做一次 4/8/20 对比
6. **Turbo LoRA 换 v4-600**
7. **Full20 加 FBC**

### 不建议

- 不要装 24/32/48/64GB 的 MLX 档（我们是 128GB）
- 不要为了 96GB 档再下 qwen BF16 51GB，除非确认 GGUF 不兼容
- 不要直接把 Speedrun 工作流当 Ref2VA 用：它只有 fl2va t2v/i2v，没有 ref2va
- 不要 6 步 + SolAttn 混搭后当“最终质量”；先按 4/8/20 分档

## 五、和 H3 整合包的关系

| | H3 终极整合包 | MacOS-H3-Speedrun |
|---|---|---|
| 目标 | 全流程（生图/改图/视频/插帧/放大） | Mac 上 H3 速度/质量档 |
| 硬件 | CUDA/INT8 为主 | Apple Silicon |
| H3 模型 | fl2va + ref2va INT8 | fl2va BF16 |
| 加速 | TE-Speed + Sage | SolAttn + FBC + Turbo |
| 适合我们 | 借 ref2va / 后期 / 图片编辑 | **借 4/8/20 模式 + SolAttn** |

## 六、建议下一步

**P9.1 先做零风险项（✅ 已完成基础版）**

- 检查 ComfyUI 启动参数
- 工作台加 4/8/20 三档（先不改模型）

**P9.2 再装 SolAttn + Turbo 节点**

- 只装 `ComfyUI-SolAttn-MPS`、`ComfyUI-MiniMax-H3-Turbo`
- 不动 qwen BF16
- 用 480p 5s、同一提示词，跑 Turbo4 vs 我们 6 步

**P9.3 最后再考虑 Full20 + FBC**

- 如果 Turbo4/8 质量不够，再上 20 步
- 20 步 + FBC 是最终质量档，不是日常档

## 七、结论

**这个仓库比前几个 skill 更值得吸收，因为它就是 Mac H3 的实测配置。**

我们没走错精度（没用 force-fp16），但确实少了两块：

1. **Turbo4/8/20 分档**
2. **SolAttn + TurboSampler + FBC**

Ref2VA 仍然要单独换 `ref2va` 模型；Speedrun 只覆盖 fl2va，不解决 B 方式。
