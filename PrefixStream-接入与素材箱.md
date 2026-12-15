# PrefixStream 接入与素材箱改造

> 时间：2026-11-30
> 对象：`ComfyUI-MiniMaxH3-PrefixStream`（knoic，MIT，229★）
> 结论：**已安装并验证加载**；工作台新增「素材箱」页面，支持跨批次浏览、评分/标签、尾帧接力。

---

## 1. 它是什么

海报与官方 README 说的是同一件事：一套面向 **MiniMax H3 长视频续写**的 ComfyUI 节点包。

| 能力 | 说明 |
|---|---|
| 低侵入接入 | 不改 ComfyUI 源码、不 monkey-patch DiT，只在续写处插入 Config / Applier 节点 |
| Native Masked AV | 把上一段干净的音视频 latent 复制到下一段开头，用原生 video/audio denoise mask 分别保护 |
| Safe Native | 兼容备选：不复制 latent，只做关键帧条件 |
| Clip Bin | 片段归档（预览、评分、镜头标签、提示词、血缘），画廊里选中即可接力 |
| 裁切与拼接 | `Trim Prefix` 裁掉重叠开头；`Long Video Stitcher` 做亮度匹配 + 余弦交叉淡化 |
| 帧网格 | 支持 5/22/39/56/…/192；默认 39 帧 = 1.625s / 65 个音频 tick |
| 磁盘流式 | `Disk Video Stream` 逐段落盘再合成，避免内存里堆全部画面 |

关键点：**它不替代我们的 runner**。它解决的是"段与段之间的 latent 级续接"，我们解决的是"批量、参数守卫、项目归档"。

---

## 2. 本机兼容性核验

| 检查 | 结果 |
|---|---|
| ComfyUI 版本 | 0.46.3（cab5f4e，2026-11-24） |
| 是否含 AV 遮罩 API | ✅ `comfy/model_base.py` 有 `audio_denoise_mask` / `denoise_mask` 分流 |
| 依赖 | `torch / safetensors / pillow` —— venv 全部已满足 |
| 许可 | MIT |
| 网络 | 直连 `git clone` 超时，但 `codeload` 可下载 zip（364 KB） |

**判断：Native Masked AV 路径可用，不需要升级 ComfyUI。**

---

## 3. 已做的安装

```bash
# 下载（git 直连被墙，走 codeload）
curl -sL -o pfx.zip https://codeload.github.com/knoic/ComfyUI-MiniMaxH3-PrefixStream/zip/refs/heads/main
unzip -q pfx.zip -d /tmp/pfx-src
cp -R /tmp/pfx-src/ComfyUI-MiniMaxH3-PrefixStream-main \
      ~/ComfyUI-Installs/ComfyUI/ComfyUI/custom_nodes/ComfyUI-MiniMaxH3-PrefixStream
```

- 重启 8188（直启方式），**6 秒**就绪；
- 导入日志：`0.0 seconds: .../custom_nodes/ComfyUI-MiniMaxH3-PrefixStream`，无报错；
- 注册节点 12 个：`MiniMaxPrefixCacheConfig` / `MiniMaxPrefixCacheApplier` / `MiniMaxTrimPrefix` / `MiniMaxTrimPrefixLatent` / `MiniMaxLongVideoStitcher` / `MiniMaxClipBinSaver` / `MiniMaxClipBinPicker` / `MiniMaxClipBinTreePicker` / `MiniMaxVideoChunkSlicer` / `MiniMaxVideoPatchReassembler` / `MiniMaxSafeVAEDecode(Audio)` / `MiniMaxCacheMonitor`；
- 附带注册了若干 LTX / Wan 续写节点（未使用）；
- 单实例策略仍成立（8188 唯一），`h3_runner --check` 通过。

**回滚**：删掉 `custom_nodes/ComfyUI-MiniMaxH3-PrefixStream`，重启 8188 即可。

---

## 4. 在 ComfyUI 里怎么用

1. 打开 `custom_nodes/ComfyUI-MiniMaxH3-PrefixStream/examples/MiniMaxH3_PrefixStream_v1.0.json`（42 节点完整示例），拖入画布；
2. 第一段按普通 H3 生成，结束后用 `Clip Bin Saver` 归档；
3. 第二段在 `Continuation Config` 里选 **Native Masked AV**、`continuation_frames=39`；
4. `Clip Bin Picker` 选中上一段 → Applier 生成 `masked_latent` → 原生采样；
5. 用 `Trim Prefix` 裁掉重叠开头，`Long Video Stitcher` 拼接。

注意：它按 H3 帧网格工作；720p 段仍受 56 帧 / 6 万 token 限制，长视频靠"多段 + 重叠"累积，不是单段变长。

---

## 5. 工作台改了什么

新增「素材箱」页（左侧胶片图标）：

| 功能 | 行为 | 接口 |
|---|---|---|
| 跨批次片段列表 | 扫描 `08_H3_Raw_Output/*/*.mp4`，显示镜头/批次/时长/分辨率/seed | `GET /api/projects/:id/clips` |
| 头尾帧缩略图 | 用随包 ffmpeg 抽首帧/尾帧，320px JPEG，缓存到 `07_H3_Jobs/_thumbs/` | 同上（base64 内嵌） |
| 评分 | 1–5 星，点击即存 | `POST /api/projects/:id/clips/meta` |
| 标签 | 逗号分隔，失焦保存 | 同上 |
| 尾帧接力 | 抽该片段尾帧写入 `06_First_Frames/<segment>_tail_*.png`，并绑定为该镜头首帧 | `POST /api/projects/:id/clips/bind` |
| 播放 | 复用现有 media Range 播放器 | `/media` |

评分/标签存 `workbench/clips.json`（按项目相对路径键），头尾帧缓存在项目内，不污染原始片段。

**边界**：工作台只做"素材管理与首帧接力"，**不做 latent 注入**；真正无缝续写要在 ComfyUI 里用 PrefixStream 节点。两条路互补：工作台负责挑片、评分、批量；ComfyUI 负责段间衔接。

---

## 6. 验证记录

- 安装后 8188 重启 6 秒，节点全部注册；
- `h3_runner --check` exit 0；
- 素材箱接口：`CMP_B_V4` 返回 7 条片段，头/尾帧均生成，耗时 0.25s（缓存后）；
- 评分写入后再次读取为 4 分，持久化正常；
- 尾帧接力在临时副本上实测：生成 `06_First_Frames/S01-A_tail_184726.png`，文件存在。

---

## 7. 还可以往下做

1. **把 PrefixStream 接进 runner 的 workflow builder**：批量任务也能用 Masked AV 续接（目前只在 ComfyUI 画布）；
2. **Clip Bin 与 ComfyUI 互通**：读它的 `.safetensors` 索引，让两边的素材箱看到同一批片段；
3. **拼接加交叉淡化**：把 `Long Video Stitcher` 的余弦淡化思路搬到我们装配页的 ffmpeg 参数；
4. **评分驱动返工**：低于 3 星的片段自动进返工队列。

---

## 8. 已接入 runner：`--continuation prefix`（2026-11-30）

项目模式下多段镜头现在有两种续接方式：

```bash
# 默认：尾帧当首帧（快，720p 20 秒约 9 段）
/usr/bin/python3 h3_project.py run projects/CCZQ --batch v1

# 新：AV latent 续接（Native Masked AV，720p 20 秒约 14 段）
/usr/bin/python3 h3_project.py run projects/CCZQ --batch v2 --continuation prefix --overlap 22
```

实现链路：

1. `h3_core.split_prefix()` 重新分段：首段满长，后续每段 = `overlap + 新增帧`；
2. 首段工作流追加 `MiniMaxSaveLatent`，把 AV latent 存到 output；
3. 后续段用 `MiniMaxLoadLatent` + `MiniMaxPrefixCacheConfig` + `MiniMaxPrefixCacheApplier` 接上；
4. 解码后经 `MiniMaxTrimPrefixLatent` 裁掉重叠开头，再进 `CreateVideo`；
5. runner 用 `save_latent` / `continuation_from` 串起来，latent 文件名落 `state.json`，支持续跑。

**实测（480×288，4 步，热后端）**

| 段 | 参数 | 耗时 | 输出 |
|---|---|---|---|
| A | 22 帧 / 3,240 tokens | 15 s | 22 帧 / 0.92 s |
| B | 39 帧 / 5,400 tokens（22 重叠 + 17 新增） | 20 s | **17 帧**（Trim 生效） |

边界连续性：A 末帧与 B 首帧平均像素差 **9.87/255**（约 4%），运动接得上，但不是逐像素复制。

**成本对照（720p，单段上限 56 帧）**

| 方式 | 每段新增 | 20 秒需要 |
|---|---|---|
| 尾帧串联 | 56 帧 | 约 9 段 |
| latent 续接，overlap 5 | 51 帧 | 约 10 段 |
| latent 续接，overlap 22 | 34 帧 | 约 14 段 |
| latent 续接，overlap 39 | 17 帧 | 约 27 段 |

结论：**prefix 续接画质更稳，但同分辨率下要多花 50%–200% 的生成时间**；480p 长镜头（上限 141 帧）才划算。720p 20 秒建议先用 `overlap 5` 试，接不上再加到 22。

**注意**：prefix 依赖已安装的 PrefixStream 节点；删掉节点后该模式会提交失败，需回退到 `--continuation frame`。参考图（r2v）与 latent 续接互斥，计划层会忽略续接。

