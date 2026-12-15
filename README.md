# MiniMax-H3 全自动出片工作流（MindFrame 本地视频工作台）

> 仓库：<https://github.com/Alex-Van26/h3-workbench>

把「一份 prompt 清单」跑成「一组成片」的无人值守流水线，并带一个 8199 的可视化工作台（分镜 / 资产 / 出片 / 审片 / 素材箱 / 返工 / 装配）。
基于 MiniMax-H3 与 ComfyUI（MPS，Apple Silicon 实测），只做**编排与守护**，不改模型、不改工作流结构、不绕过硬约束。

> **公开源码仓说明**：本仓库只含代码、文档、模板与测试；**不含**模型权重、生成视频、项目素材与第三方工具（Wav2Lip 等）。
> 这些内容受各自许可与体积限制，需自行准备。许可证：MIT（见 `LICENSE`）。

## 环境要求

- macOS（Apple Silicon + MPS），128 GB 统一内存推荐；
- ComfyUI（实测 0.46.3 / 0.47.4），MiniMax-H3 原生节点；
- MiniMax-H3 资产：fl2va / ref2va bf16、Qwen3VL-32B GGUF 文本编码器、video/audio VAE、Turbo LoRA（见 `当前条件清单.md`）；
- Python 3.9+（`/usr/bin/python3` 即可，核心只用标准库）；
- 可选：llama.cpp（提示词扩写）、ComfyUI-GGUF 与 ComfyUI-MiniMaxH3-PrefixStream 节点。

```bash
cd ~/minimaxh3工作流

# 1) 环境自检（会自动拉起 Comfy Desktop 并等后端就绪）
/usr/bin/python3 h3_runner.py --check

# 2) 先干跑，核对参数换算（不提交、不占显存）
/usr/bin/python3 h3_runner.py --jobs jobs.example.csv --dry-run

# 3) 正式批量
/usr/bin/python3 h3_runner.py --jobs jobs.example.csv --batch tokyo_v1
```

产物落在 `outputs/<batch>/`，含 mp4、`manifest.jsonl`、`state.json`、`runner.log`。

---

## 1. 目录

| 文件 | 作用 |
|---|---|
| `h3_core.py` | 核心库：参数守卫、预检、提交、轮询、产物归位、清单。纯标准库，兼容 `/usr/bin/python3` 3.9 |
| `h3_runner.py` | 批量入口：清单解析、串行调度、重试、续跑、汇总 |
| `h3_project.py` | MindFrame 项目模板适配器：new / plan / check / run / status |
| `h3_prompt.py` | H3 官方六段式生成器 + 校验器（Ref2VA / 台词语法 / 关键帧句） |
| `PrefixStream-接入与素材箱.md` | 长视频续写节点安装、兼容性核验与素材箱说明 |
| `MindFrame参考项目对照报告.md` | 9 个 GitHub 项目的源码级评估与移植清单 |
| `workbench/` | 8199 工作台：分镜/资产/出片/审片/素材箱/返工队列/装配 |
| `项目模板-H3对接说明.md` | 模板字段映射、分段规则、串联机制、命令流 |
| `templates/` | 从 MindFrame v1.0 复制来的 long / shorts 两套项目骨架 |
| `projects/` | 实际项目（每个项目 16 个目录 + 出片产物） |
| `qwen3vl-server.sh` | 可选提示词引擎（llama.cpp，8080）的启停脚本，已修正模型路径与别名 |
| `jobs.example.csv` / `jobs.example.jsonl` | 清单模板（文生视频 / 图生视频 + 扩写） |
| `jobs.smoke.csv` | 端到端冒烟用例（480×288×22 帧，几分钟出片） |
| `tests/test_core.py` | 18 条纯函数单测，不碰网络不占显存 |
| `交接-H3工作台.md` | **交接入口**：启动/自检/约束/协作规则/故障排查 |
| `当前条件清单.md` | 当前环境/资产/实测基准/能力边界的单页速查（14:31 核验） |
| `outputs/<batch>/` | 每批次产物 + 留痕文件 |

---

## 1.5 项目模板模式（MindFrame）

把"项目管理"和"出片"串起来，适合有分镜表的多镜头项目：

```bash
/usr/bin/python3 h3_project.py new MF-2026-002_MyFilm --format long
# 填 03_Storyboard/storyboard.csv，首帧放 06_First_Frames/
/usr/bin/python3 h3_project.py check projects/MF-2026-002_MyFilm
/usr/bin/python3 h3_project.py run   projects/MF-2026-002_MyFilm --batch v1
```

规则要点（详见 [项目模板-H3对接说明.md](<~/minimaxh3工作流/项目模板-H3对接说明.md>)）：

- 一行动镜 → 按 `duration_sec × fps` 换算帧数，再守 `17k+5` 与 6 万 tokens
- 720p 单段上限 56 帧（2.33 s），超了自动拆段并命名 `SH001-A/B/C…`
- 同镜头第 2 段起默认**首帧串联**（抽上一段尾帧），失败自动退化为文生视频
- 需要更稳的段间衔接时用 `--continuation prefix --overlap 22`（AV latent 续接，见 PrefixStream 文档；代价是约 50% 以上耗时）
- 产物落 `08_H3_Raw_Output/<批次>/SH001-A_seed<N>.mp4`，并自动追加 `09_Shot_Assembly/assembly_log.csv`

---

## 1.6 两条调用路径（别混用）

| 场景 | 用哪个 | 原因 |
|---|---|---|
| 批量、控分辨率/时长、多段串联、项目模板 | `h3_runner.py` / `h3_project.py` | 同时改节点 11 与 12，守 `17k+5`、6 万 tokens、串联与续跑 |
| 单发试片、对话里快速验证 | ComfyUI 工作流库（`comfyui_workflow`） | 库里 2 条 H3 工作流只开放 `prompt/seed/steps`；分辨率固定，避免节点 11/12 不一致 |

库里的两条：`MiniMax-H3 本机出片（704×384×124）` 与 `MiniMax-H3 冒烟（480×288×22）`。要改尺寸或跑 720p，仍然走 runner。

---

## 1.7 后端单实例策略（2026-11-29 起）

**本机只允许一个 ComfyUI 实例，固定 8188。**

- 启动方式改为**直启** `main.py`（带 Desktop 的 `instance-model-paths` 配置），不再依赖 Comfy Desktop——Desktop 在 8188 被占时会自己改绑 8189，造成双实例。
- `h3_runner.py` 预检会扫描 `8188–8197`；发现第二个实例直接 **exit 2** 并提示关掉，除非显式 `--allow-multi-instance`。
- 8188 不在时，runner 默认**直启**（`--direct-start` 默认开）；`--no-direct-start` 可关掉。
- 关掉多余实例：`lsof -ti tcp:8189 | xargs kill`。

实测：关掉 8189 后空闲内存从约 39 GB 回到 **66.5 GB**。

---

## 2. 任务清单格式

**CSV**（表头必须含 `prompt`，其余列可省略）：

```csv
id,prompt,width,height,length,steps,seed,image,prefix,enhance
tokyo,"rainy Tokyo street at night, neon reflections",704,384,124,6,1234,,h3_tokyo,
coast,"a red sports car on a coastal road at sunset",704,384,124,6,,,h3_coast,
night768,"aerial night city flyover, light trails",1344,768,56,6,777,,h3_night,
```

**JSONL**（一行一条，支持 `image` 图生视频与 `enhance` 扩写）：

```json
{"id":"i2v","prompt":"晨雾中的松树","image":"~/ComfyUI-Shared/input/h3_tree.png","length":124,"seed":42}
```

**TXT**：一行一个 prompt，其余走命令行默认值。

字段优先级：任务行 > 命令行默认值。`seed` 留空时按 `--seed-mode` 决定（默认 `job`：有则用，无则随机）。

---

## 3. 主要参数

| 参数 | 默认 | 说明 |
|---|---|---|
| `--jobs` | — | 清单路径（`.csv/.jsonl/.json/.txt`） |
| `--out` / `--batch` | `./outputs` / 时间戳 | 产物根目录 / 批次名（同时是续跑键） |
| `-w/--width` `--height` `-l/--length` | 704 / 384 / 124 | 全局默认；自动对齐 32 与 `17k+5` |
| `-s/--steps` | 6 | 硬上限 8，超出直接报错（手册 D6） |
| `--align` | 32 | 宽高对齐步长。`16` 仅纯文生视频可用；**图生视频必须 32**（first_frame 走 2×2 patch，奇数列会报 shape invalid） |
| `--fit/--no-fit` | 开 | 超 token 预算时等比降分辨率 / 直接拒绝 |
| `--seed-mode` | `job` | `job` / `random` / `fixed`（配合 `--seed`） |
| `--enhance` | 关 | 调 Qwen3-VL 扩写；引擎不可用自动回退原文 |
| `--start-qwen` | 关 | 需要扩写时先尝试启动 8080 |
| `--timeout` | 7200 | 单任务超时（秒）；超时按可重试失败处理 |
| `--retries` | 1 | 仅对网络/超时/丢失重试；`execution_error` 不重试 |
| `--cooldown` | 10 | 任务间隔，给 MPS 释放显存 |
| `--exclusive` | 开 | 提交前等队列清空，避免与手动任务抢显存 |
| `--start/--no-start` | 开 | 后端未运行则拉起 Comfy Desktop |
| `--direct-start` | 关 | Desktop 拉不起来时兜底直启 `main.py` |
| `--resume/--no-resume` | 开 | 已完成跳过、已提交续查 |
| `--stop-on-error` | 关 | 默认跑完全部，最后汇总 |
| `--check` / `--dry-run` | — | 只自检 / 只换算不提交 |

退出码：`0` 全成功，`1` 有失败，`2` 预检失败，`3` 清单/参数错误，`130` 人工中断。

---

## 4. 流水线做了什么

```
读清单 → 参数守卫 → 预检(后端/节点/五件套) → [逐条] 扩写 → 上传首帧
      → 提交 → 轮询(心跳) → 取产物 → 复制归位 → 写 manifest → 冷却
```

**参数守卫**（`h3_core.plan`）
- `length` 向上取 `17k+5`；分辨率向上取 32 的倍数（只增不减）。
- `tokens = (w/16)(h/16)ceil(L/4) ≤ 60000`；超限时 `--fit` 等比降档并**明确打印**，`--no-fit` 直接拒绝。
- `steps ∈ [1,8]`，否则报错而不是"试一试"。

**预检**（`h3_core.preflight`）
- 后端存活 + `devices[0].name` 含 `mps`。
- 17 个必需节点逐个查 `/object_info`，缺任一即停（多半是 ComfyUI-GGUF 没加载）。
- 五件套**逐字节**比对大小，不符即停——防止用半截文件出噪声。
- 输出目录从 `Comfy Desktop/settings.json` 的 `outputDir` 读取，不硬编码。

**串行与续跑**
- 同一时刻只允许一条 H3 任务占用 MPS；提交前 `--exclusive` 会等队列清空。
- 每条任务提交后把 `prompt_id` 落盘到 `state.json`；中断后同 `--batch` 再跑，已完成的跳过、已提交的直接续查结果，不会重复烧卡。

**留痕**（满足手册 §9）
- `manifest.jsonl` 每行一条：`job_id/status/seed/w×h×length/steps/tokens/prompt/prompt_raw/enhanced/comfy_prompt_id/comfy_outputs/outputs/elapsed_s/error`。
- 产物命名 `NNN_<jobid>_<seed>.mp4`，按批次归档，不覆盖既有文件（冲突自动追加 `_2`）。

---

## 5. 本次对既有资产的修正

| # | 原问题 | 处理 |
|---|---|---|
| 1 | ComfyUI 后端未运行时脚本直接退出 | `ensure_backend()` 用 `open -b com.todesktop.241012ess7yxs0e` 拉起并轮询；实测 6 秒就绪。兜底 `--direct-start` 直启 venv 的 `main.py` |
| 2 | Qwen3-VL 模型从 `~/Downloads` 移到 `~/Models`，旧脚本路径失效 | `qwen3vl-server.sh` 指向 `~/Models/Qwen3-VL-32B/`，可用 `H3_QWEN_MODEL` 覆盖 |
| 3 | 服务端别名 `qwen3-vl-32b` 与 `run_h3.py` 写死的 `qwen3-vl` 不一致 | 服务端保持 `qwen3-vl-32b`（与并行会话《Qwen3-VL-32B 本地服务手册》契约一致：2 槽 / 总 ctx 32768）；H3 侧改为 `qwen_model_id()` 从 `/v1/models` 动态取真实 id，不再写死 |
| 4 | 两处脚本副本内容不同，跑错副本就失败 | 本目录为唯一维护源；`agent_assets` 需手工同步（见 §8） |
| 5 | `run_h3.py` 无超时/无重试/无清单/不预检 | 全部由 `h3_runner.py` 承担；`run_h3.py` 保持原样可单发出片 |

---

## 6. 与操作手册禁止项（D1–D9）的对应

| 条款 | 落地位置 |
|---|---|
| D1 只用 bf16 UNET | `M_UNET` 常量 + 五件套字节校验；图里没有 fp8 文件名 |
| D2 `codec=h264` | `build_workflow` 节点 17 显式 `format=auto, codec=h264`（单测断言） |
| D3 必须 `_vis` 版文本编码器 | `M_CLIP` 常量 + 单测 |
| D4 `CLIPLoaderGGUF.type=minimax` | `build_workflow` 节点 1（单测断言） |
| D5 视频/音频 VAE 分离 | 节点 2/3 分别挂 `VAEDecode` 与 `VAEDecodeAudio`（单测断言） |
| D6 steps ≤ 8 | `plan()` 抛 `ValueError` |
| D7 反量化/校验用 venv python | 只用于 `--direct-start`；出片逻辑纯标准库 |
| D8 不升级 ComfyUI | 只调 HTTP API，从不改 `ComfyUI-Installs` 代码 |
| D9 不重下五件套 | 预检只读 `stat`，缺失即报错 |

---

## 7. 运维手册

```bash
# 看进度（另开窗口）
tail -f outputs/<batch>/runner.log

# 中断后原样续跑（同 --batch 才会命中 state.json）
/usr/bin/python3 h3_runner.py --jobs jobs.csv --batch <batch> --resume

# 只看某批次的产物与失败明细
ls -lh outputs/<batch>/*.mp4
grep '"status": "failed"' outputs/<batch>/manifest.jsonl
```

**耗时基线（本机实测，非手册旧值）**

| 分辨率×帧数 | tokens | 实测耗时 | 折算每秒成片 |
|---|---|---|---|
| 480×288×22 | 3,240 | 1m55s | 约 2 分钟/秒 |
| 1280×720×56 | 50,400 | 4m20s / 5m20s（两次） | 约 1.9–2.3 分钟/秒 |

> 手册 §8 写的「704×384×124 需 40–90 分钟」明显偏保守，本轮 5 万 tokens 的真实耗时为 4–5 分钟。批量前仍建议先 `--dry-run` 核对 tokens。

**失败对照**

| 现象 | 含义 | 处理 |
|---|---|---|
| `预检失败：缺失节点` | ComfyUI-GGUF 未加载 | 重启 Comfy Desktop 后重跑 |
| `模型异常：大小不符` | 文件损坏/未下完 | 停手，按手册 §2 核对，不要继续出片 |
| `execution_error ... Float8` | 误用了 fp8 主模型 | 检查是否有人改过工作流，恢复 bf16 |
| `avcodec_send_frame() returned 22` | SaveVideo 参数被改 | 恢复 `codec=h264` |
| 成片是花屏噪点 | tokens 超 6 万 | 看 `manifest.jsonl` 的 `tokens` 列，降档重跑 |
| `lost` 反复出现 | 后端重启/队列被清 | 脚本已自动重提；持续出现则查 `runner.log` 与 ComfyUI 日志 |

---

### 720p 与 20 秒长片（实测结论）

**720p 单条上限是 2.33 秒**：1280×720 每个 latent 3600 tokens，
`56 帧=50,400 tokens`（可用），`73 帧=68,400 tokens`（超 6 万安全线，会静默出噪声）。
所以 **20 秒不可能一次生成**（480 帧 ≈ 432,000 tokens，超预算 7.2 倍），必须分段。

| 方案 | 分段 | 总帧数/时长 | 预估耗时 | 画质 |
|---|---|---|---|---|
| **原生 720p**（推荐） | 8×56 + 39 = 9 段 | 487 帧 / 20.3s | **40–50 分钟** | 最好 |
| 540p 拍完再上采样 | 960×540×107 ×5 段 | 484 帧 / 20.2s | 25–35 分钟 | 轻微变软 |
| 480p 拍完再上采样 | 480×288×124 ×4 段 | 496 帧 / 20.7s | 12–18 分钟 | 明显变软 |

- 每段之间要**接得上**：把上一段最后一帧作为下一段 `first_frame`（节点 12 已支持 `last_frame`），
  否则 9 段硬切会明显跳变。
- 拼接用 PyAV（本机没有 ffmpeg CLI，但 ComfyUI venv 里有 `av 19.0.2`，含 libx264/aac）。
- 磁盘占用：720p 20 秒约 20 MB。


## 8. 让其他会话/Agent 也用上（可选）

长期目录需手工同步（当前会话沙箱只允许写本工作目录）：

```bash
cp ~/minimaxh3工作流/{h3_core.py,h3_runner.py,qwen3vl-server.sh} \
   ~/ComfyUI-Shared/agent_assets/
```

---

## 9. 验证记录（2026-11-28 实测，非模拟）

| 项 | 结果 |
|---|---|
| 单测 | `tests/test_core.py` 34/34 通过 |
| 预检 `--check` | 后端在线 / mps；五件套字节全匹配；输出目录识别为 `~/ComfyUI-Shared/output` |
| 720p 基准（2 次） | 1280×720×56 = 50,400 tokens，首次 4m20s、紧接着 5m20s；产物 2.333s、AAC 2ch，抽帧无噪点 |
| 720p 尺寸两种模式 | 纯文生视频 `--align 16` 输出严格 1280×720；**图生视频必须 32 对齐 → 1280×736，交付裁 16 行**（实测 720p i2v 报 shape invalid） |
| 项目模板联调 | MF-2026-001_Demo720：2 镜头 → 3 段全部成功，10m01s；串联边界帧差 2.46/255 |
| i2v 尺寸约束 | 1280×720 图生视频报 `shape invalid`；改 1280×736 后正常（2m15s 验证） |
| 文生视频冒烟 | 480×288×22，`prompt_id=b49ff993`，**1m55s** 出片 → `001_smoke_1234.mp4`（55KB，0.9167s，AAC 2ch 32kHz） |
| 图生视频 + 扩写冒烟 | `h3_tree.png` 首帧上传 → 中文提示词经 Qwen 扩写为英文 → **38s** 出片 `001_i2v_enh_7.mp4`（0.9167s，含音轨） |
| 续跑 | 同 `--batch` 加 `--resume`，命中 `state.json`，0s 跳过已完成任务 |
| 预算守卫 | 1344×768×124 + `--no-fit` → 拒绝并报 124,992 tokens，退出码 1，manifest 记 `failed` |
| 后端自动拉起 | 停机状态下 `open -b com.todesktop.241012ess7yxs0e` → **6s** 就绪（本轮实测；`ensure_backend` 走的是同一命令 + 轮询） |
| 提示词引擎 | `qwen3vl-server.sh restart` → 8s 就绪，`/props` 显示 `alias=qwen3-vl-32b slots=2 ctx=16384`，扩写实测通过 |

证据目录：`outputs/smoke_001/`、`outputs/smoke_i2v/`（含 mp4、manifest、state、runner.log）。

---

## 10. 已知限制

- **串行**：同一时刻只跑一条；3 条 5 秒片批量约 2–4.5 小时，排之前先 `--dry-run` 看 tokens。
- **无百分比进度**：ComfyUI 没有 HTTP 进度端点，runner 每 5 分钟打一条心跳（排队/采样 + 队列长度），够判断是否卡死。
- **对齐策略向上取整**：480×272 → 480×288（`run_h3.py` 用 round 会得到 480×256）。方向是"不擅自降分辨率"。
- **超时处理**：先 `/interrupt` + 从队列移除，再决定是否重试；若后端被系统强杀，只能靠 `history` 兜底。
- **提示词引擎与 H3 争内存**：手册 §7 建议不要同时开；runner 只在提交前探活，不会并发调用。
- **受限沙箱**：默认日志 `~/Library/Logs/qwen3vl-server.log` 可能不可写，用 `H3_QWEN_LOG=<路径>` 覆盖（`--start-qwen` 已自动指到批次目录）。

---

## 许可

MIT License，见 [LICENSE](LICENSE)。

本仓库不包含任何模型权重、生成视频或第三方工具代码；使用时请遵守 MiniMax-H3、ComfyUI、PrefixStream 等各自项目的许可。
