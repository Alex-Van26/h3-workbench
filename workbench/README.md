# H3 片场 · 本地视频工作台

把 MindFrame 项目目录、H3 批次、产出与日志放进一个浏览器界面：
**P0 看板 + P1 可写**（改分镜、绑首帧、从界面出片）+ **P2 审片回写与装配导出**。

- 地址：<http://127.0.0.1:8199>
- 栈：Python 3.9 标准库 + 原生 HTML/CSS/JS（无依赖、无构建、无数据库）
- 界面：浅色玻璃拟态（macOS 风）；导航选中底是玻璃胶囊，滑动 + 沿移动方向拉伸 + 回弹（JS 弹簧，尊重 `prefers-reduced-motion`）
- 自适应：全屏/宽窗口时卡片、菜单、字号一起放大，窄窗口自动缩小；根字号 `clamp(14px, 0.55vw + 8.6px, 23px)`，其余尺寸全部 rem（1440 宽约 16.5px，2560 宽约 22.7px）；内容宽度 `min(96vw, 120rem)`
- 数据真源：`projects/<id>/` 下的文件；工作台不建第二套数据库

## 启动 / 停止

```bash
# 双击
workbench/start.command

# 或终端
cd ~/minimaxh3工作流/workbench
/usr/bin/python3 server.py --port 8199

# 停止
lsof -ti tcp:8199 | xargs kill
```

参数：`--host 127.0.0.1`（默认只监听本机）、`--port 8199`；`H3_WORKSPACE` 可换工作区。

## P1 能做什么

| 能力 | 行为 |
|---|---|
| **分镜编辑** | 检查器里改画面/台词/声音/时长/景别运镜/场景角色/提示词状态/步数/seed；保存写回 `storyboard.csv` |
| **写保护** | 临时文件 + `os.replace` 原子替换；写前备份 `.bak`；带 `mtime` 冲突检测（CLI 同时改过会 409 并提示刷新） |
| **守卫** | 保存后重算：分段数、总帧数、tokens、32 对齐、i2v 首帧缺失、超单段上限等，直接显示在“执行计划”里 |
| **首帧绑定** | 从 `06_First_Frames` 选图绑定到镜头（写 `h3_first_frame` + `first_frame_required=yes` + `h3_i2v`），可清除 |
| **出片** | 三种范围：当前镜头 / 整个项目 / 冒烟（480×288×22）；批次名可改；可选 Qwen 扩写、可选不自动启动 ComfyUI |
| **运行面板** | 出片页顶部显示当前任务：状态、耗时、日志尾（2s 刷新）、取消；运行记录落 `workbench/runs.json`，重启后仍可查 |
| **产物归档** | 运行结束自动把 `manifest/state/runner.log` 复制到 `07_H3_Jobs/`，产出落 `08_H3_Raw_Output/<batch>/` |

写操作只碰这些文件：`03_Storyboard/storyboard.csv`、`07_H3_Jobs/jobs_<batch>.jsonl`、`ui_<batch>.log`、`runs.json`，以及 runner 自己写的 `state_*/manifest_*/runner_*`。**不改模型、不改 ComfyUI、不改工作流结构。**


## P2 能做什么

| 能力 | 行为 |
|---|---|
| **审片回写** | 审片页每条 take 上的「通过 / NG」直接写 `review_status`；NG 可填原因，追加到 `notes`（带日期） |
| **NG 重跑** | 回写时可勾选换 seed（API `reseed`），或在分镜里改 `h3_seed` 后出片 |
| **装配计划** | 按分镜顺序收集每个 segment 的最新 take，列出缺口、分辨率、总时长；缺片/混分辨率会拦下 |
| **导出成片** | 两种模式：`-c copy` 直接拼接（快、无损）或重编码（兼容不同参数）；产物落 `14_Final/<name>.mp4` |
| **字幕烧入** | 勾选后走 libass：`subtitles=<srt>:force_style=...`（PingFang SC / 白字黑边 / MarginV 28），自动强制重编码 |
| **assembly_log 回填** | 成功后按镜头更新 `09_Shot_Assembly/assembly_log.csv`：segment_ids / 来源 / assembled_file / review_status / P2.1 备注 |
| **装配任务持久化** | 任务与日志落 `workbench/assemblies.json`，重启后仍能看到最近 20 条 |
| **取消 / 重跑** | 运行中可取消（`SIGTERM` 进程组，状态置 canceled）；结束/失败/取消后可一键重跑（沿用原名与参数） |
| **字幕时间轴检查** | 解析 SRT：超出成片时长、结束≤开始、过短、阅读速度 >9 字/秒、cue 重叠、跨镜头边界；装配页实时显示 |
| **装配面板** | 新「装配」页：KPI、镜头顺序、take 明细、导出表单、ffmpeg 日志、成片预览 |

装配用的 ffmpeg 随包放在 `workbench/bin/ffmpeg`（47MB，LGPL 构建），不依赖系统 PATH。

## 参考生视频（Ref2VA）

绑定参考资产后，计划会自动把该镜头切成 `r2v` 任务（`MiniMaxH3ReferenceToVideo`）：

1. 分镜 → 检查器 →「参考资产」勾选（顺序即 `<Picture 1>`…）
2. 出片时无需选模式：`h3_project.build_plan()` 检测到可解析的参考图就走 Ref2VA
3. 提示词里用 `<Picture 1>` / `<Picture 2>` 指代参考图；不写标签模型也可能忽略
4. 也可在 `storyboard.csv` 加 `h3_refs` 列，直接写路径或资产 ID（分号分隔），优先级高于 `reference_asset_ids`

约束与实测：

- 参考图 1–9 张；官方节点没有首帧槽，**参考图与首帧/串联互斥**，计划会自动忽略 `image/chain_from`
- 参考音频/视频：`h3_ref_audios` / `h3_ref_videos` 列（路径，`;` 分隔，各最多 3），也可在编辑表单里填
- 参考视频按 24fps 取帧（node 约定），时长 2–15s；其原声会自动作为同编号的 `<Audio j>`
- `ref_image_size` 默认 `match`（按生成分辨率缩放），`max` 更清晰但慢数倍
- 实测（M5 Max / MPS，热后端）：
  - 480×288 × 22 帧，1 图 + 1 音频 + 1 视频：25 秒
  - 704×384 × 56 帧，2 图：60 秒
  - **1280×736 × 56 帧，2 图：8 分 17 秒**（约同尺寸 t2v 的 2 倍，批量前先算账）
- 参考音视频必须搭配至少 1 张参考图，否则计划只给警告并回退 i2v/t2v

## 图片生成（Z-Image Turbo）

左侧「图片」：把云端大模型写好的提示词批量变成角色三视图 / 场景图，直接进资产库。

- **目标项目**：选已有项目，或「＋ 新建项目」（填名称/ID，生成时自动建）
- **任务格式**：每行 `ID | 类型 | 提示词`
  - 例：`CHAR_001 | character | character reference sheet, three views: front, side, back, ...`
  - 省略 ID 会自动编号；类型只能是 `character` / `scene`
- **角色三视图**：默认勾选「自动三等分」，生成 1024×1024 拼图后裁成 `front/side/back` 三张资产
- **场景**：单张，存为 `<LOC_ID>.wide`
- 画幅：1:1 / 16:9 / 9:16 / 4:3 / 3:4；清晰度：1K≈1MP / 2K≈4MP / 4K≈8MP（16 的倍数）
  - 16:9 → 1328×752 / 2672×1504 / 3840×2160
  - 1:1 → 1008×1008 / 2000×2000 / 2880×2880
  - 4:3 → 1152×864 / 2304×1728 / 3328×2496，9:16、3:4 同理
  - 8 步、cfg 1；seed 留空随机，填了可复现
  - **4K 约 8MP，明显更慢且可能爆显存，先跑 2K 验证**
- 结果写 `05_References/characters|scenes/<ID>/...`，重建索引，分镜里立即可绑定
- 结果表的缩略图、资产页的缩略图都可以**点开大图**（Esc 或「关闭」退出）；生成后图片在「资产」页也能看到
- **角色表情批量**：填角色 ID + 基础描述，勾选表情，基于该角色已有的 `front.png` 做 img2img（保脸），强度可选轻微/标准/夸张
  - 需要先有 `CHAR_x.front`；每个表情约 10–15 秒（1024），结果存为 `CHAR_x.expr_*`
- 生成记录追加到 `05_References/generated.json`（提示词/seed/尺寸）

实测（M5 Max / MPS）：热跑 **12–15 秒/张**，冷启动约 1 分钟；Z-Image 约 11.5GB，**不要和 H3 同时跑**。

## 新建项目向导

总览页「新建项目」，三步：

1. **项目信息**：名称、ID（留空自动生成）、画幅 + 清晰度、fps、长视频/短视频模板
   - 画幅：16:9 / 9:16 / 1:1 / 4:3 / 3:4
   - 清晰度：480p / 720p / 1K / 2K / 4K
   - 480p/720p 按标准短边算：16:9 → 854×480 / 1280×720；9:16 → 480×854 / 720×1280
   - 1K 以上按总像素算，H3 token 会超限，平台会拆段或降分辨率，不建议项目级使用
   - 从 `templates/<template>_template` 复制骨架，写 `project.json`，生成 28 列空分镜表
2. **批量资产**：多选图片 → 逐张上传到 `05_References/_inbox/` → 表格确认类型/ID/变体
   - 卡片上有 **Qwen VL 启动 / 停止 / 重新识别全部**：只在识别时启动，用完停掉，避免和 H3 抢内存
   - Qwen 运行时逐张视觉识别（人物/场景、视角/表情/景别），置信度标「视觉」；未启动时回退文件名规则
   - 文件名规则：`CHAR_007_正面` → `CHAR_007.front`、`LOC_002_全景` → `LOC_002.wide`
   - 表格里可改类型（角色/场景）、ID、变体，确认后 move 到 `05_References/characters|scenes/...`
3. **上传分镜**：粘贴/选择 JSON，预览错误与条数，创建时一并导入

注意：

- 第 1 步就会建目录；中途取消会留下空项目（需手动删目录）
- 单图 ≤24MB，支持 png/jpg/webp；批量是逐张上传，避免一次请求过大
- 自动识别只基于文件名，不调用视觉模型；识别错了直接在表格里改
- 接口：`POST /api/projects`、`POST /assets/inbox`、`POST /assets/commit`

## 分镜导入（云端 JSON）

分镜页「导入分镜」：粘贴 JSON 或选文件 → 预览 → 合并/追加/替换。

- 接受裸数组、`{"shots":[...]}`、`{"storyboard":[...]}`
- 字段别名做了兼容：`id/shot`、`duration/duration_s`、`action/prompt`、`dialogue/vo`、`sound/sfx`、`refs/references`、`steps/seed` 等
- 自动参考：`characters` / `refs` 为空时，按提示词里出现的角色/场景名匹配资产；导入后还可以点分镜页「自动绑定资产」补空
- 没有匹配到参考资产的镜头会给 info 提示，出片走 t2v
- 默认 `review_status=pending`、`h3_prompt_status=approved`、`generation_method=h3_t2v`
- 校验：shot_id 唯一/合法、时长 0.1–600、步数 1–8、参考图 ≤9、音视频 ≤3
- 写入前对比 `mtime_ns`，冲突返回 409；写 `.bak` 并原子替换

接口：`POST /import/preview`、`POST /import/storyboard`（`data` / `mode` / `expected_mtime_ns`）。

## 资产库（方案 B：项目文件 + 轻索引）

```
05_References/
  characters/CHAR_001/{front,side,back,expr_smile}.png
  scenes/LOC_001/{wide,medium,detail}.png
  asset_index.json          # 生成物：id / path / sha256 / 尺寸 / mtime
```

- 资产 ID：`CHAR_001.front`、`LOC_001.wide`；分镜用 `reference_asset_ids` 绑定（`;` 分隔）
- ComfyUI 只当执行缓存：上传时用 `h3asset_<sha8>_<原名>`，按内容去重，input 清空不影响资产
- 索引可删：`重建索引` 或 `?refresh=1` 会重新扫描
- 上传走 base64 JSON（≤24MB），只接受 png/jpg/webp
- 绑定后会真正进入 Ref2VA 计划；未绑定的镜头仍走 t2v/i2v/串联

## P3 能做什么

| 能力 | 行为 |
|---|---|
| **⌘K 命令面板** | 全局唤起；跳六个页面、刷新、出片当前镜头、打开装配、批次对比，或直接搜镜头跳转；↑↓ 选择、⏎ 执行 |
| **Qwen 扩写** | 分镜编辑里一键把中文/短描述扩成 H3 友好英文；调用本地 8080 引擎，3–4 秒返回；引擎未启动会明确提示 |
| **批次对比** | 审片页「批次对比」：按镜头/段列出所有批次的 take（seed、时长、分辨率、文件），点一行直接播放，便于挑片 |

## 素材箱（2026-11-30 新增）

左侧胶片图标。跨批次浏览 `08_H3_Raw_Output` 里的片段：

- 头/尾帧缩略图（随包 ffmpeg 抽帧，缓存 `07_H3_Jobs/_thumbs/`）
- 1–5 星评分、逗号标签（存 `workbench/clips.json`）
- **尾帧接力**：抽该片段尾帧写入 `06_First_Frames/<segment>_tail_*.png` 并绑定为该镜头首帧

接口：`GET /api/projects/:id/clips`、`POST /api/projects/:id/clips/meta`、`POST /api/projects/:id/clips/bind`。

### 返工队列（2026-11-30）

- **入队规则**：评分 1–2 的片段自动进队；评分 0 视为未评，不参与；点「忽略」写 `dismissed=true` 后不再出现。
- **重跑换 seed**：按当前分镜重新提交该镜头的全部分段，seed 全部换新（`p1.start_run` 的 `reseed`）。
- **落盘**：每次读取队列会同步写 `13_QA/rework_queue.csv`，便于人工追踪。
- 接口：`GET /api/projects/:id/rework?threshold=2`、`POST .../rework/dismiss`、`POST .../rework/rerun`。
工作台只做素材管理与首帧接力，**不做 latent 注入**；真正无缝续写在 ComfyUI 的 PrefixStream 节点里（见 `../PrefixStream-接入与素材箱.md`）。

## 六个界面

| 界面 | 内容 |
|---|---|
| **总览** | 镜头数 / 已出片 / 审片通过 / 素材时长；最新批次队列；最近产出；日志尾；环境条 |
| **分镜** | 上方分镜表，下方全宽检查器（左：字段/编辑表单；右：执行计划 + 首帧）；编辑表单两列排布 |
| **资产** | 角色/场景资产组、变体缩略图、上传、重建索引；分镜里可多选绑定参考资产 |
| **出片** | 运行面板、批次切换、任务表、日志 |
| **审片** | 按镜头筛 take，点击播放（Range 拖动）；P2 才写回判定 |
| **装配** | 装配计划、take 明细、导出（copy/重编码）、日志、成片预览 |
| **设置** | 工作区、端口、帧率、守卫阈值、数据来源 |

环境条：ComfyUI `:8188/system_stats`、Qwen `:8080/health`、内存（`sysctl` + `vm_stat`）、磁盘。

## API

```
GET  /api/projects                          项目列表
GET  /api/projects/:id                      详情 + 计数（KPI 只统计分镜内镜头）
GET  /api/projects/:id/storyboard           分镜行 + mtime_ns
GET  /api/projects/:id/plan                 执行计划（build_plan，纯本地）
GET  /api/projects/:id/first-frames         06_First_Frames 列表
GET  /api/projects/:id/queue|takes|logs     批次 / 产出 / 日志
GET  /api/runs[?project=]                   运行记录（含持久化历史）
GET  /api/runs/:id                          单条运行 + 日志尾
POST /api/projects/:id/storyboard/save      改单元格（需 expected_mtime_ns）
POST /api/projects/:id/first-frame          绑定/清除首帧
POST /api/projects/:id/runs                 出片（scope=shots|all|smoke）
GET  /api/projects/:id/assembly             装配计划（顺序/缺口/分辨率/时长）
POST /api/projects/:id/assemble             导出成片（name/mode）
POST /api/projects/:id/review               审片回写（approved/ng + reason）
GET  /api/assemblies[?project=]             装配任务列表
GET  /api/assemblies/:id                    装配任务状态 + 日志尾
POST /api/assemblies/:id/cancel             终止 ffmpeg
POST /api/assemblies/:id/rerun              沿用参数重跑
GET  /api/projects/:id/subtitle-check       字幕时间轴检查（?file=）
GET  /api/projects/:id/batches              批次 take 矩阵
GET  /api/projects/:id/assets               资产列表 + 分组（?refresh=1 重建索引）
POST /api/projects/:id/assets/upload        上传资产（base64，png/jpg/webp）
POST /api/projects/:id/assets/bind          绑定参考资产到镜头
POST /api/projects/:id/assets/comfy         把资产按哈希名上传到 ComfyUI input
POST /api/projects/:id/import/preview       分镜导入预览（校验/统计）
POST /api/projects/:id/import/storyboard    应用导入（merge/append/replace）
POST /api/projects/:id/enhance              Qwen 扩写（需 8080 引擎）
POST /api/runs/:id/cancel                   终止 runner 进程
GET  /api/env                               环境探测
GET  /media?project=&path=                  媒体流（Range）
```

## 出片是怎么执行的

- `scope=all`：直接调 `h3_project.py run <project> --batch <batch>`（它负责 plan、调 runner、归档、写 assembly_log）
- `scope=shots|smoke`：`h3_project.build_plan()` 生成 jobs → 过滤所选镜头（或单条冒烟）→ 写 `07_H3_Jobs/jobs_<batch>.jsonl` → 调 `h3_runner.py --out 08_H3_Raw_Output --batch <batch>`；结束后归档 manifest/state/log
- 冒烟默认 480×288×22、6 步，单条约 20–60 秒（后端已热）

## 快捷键

| 键 | 作用 |
|---|---|
| `⌘K` / `Ctrl+K` | 打开/关闭命令面板 |
| `↑` `↓` | 面板内选择 |
| `⏎` | 执行 |
| `Esc` | 关闭面板/弹窗 |

## 首尾帧与参考用途（P6.2）

- 检查器可分别绑定 **首帧** 和 **尾帧**（都来自 `06_First_Frames`）
- 首帧 + 尾帧同时存在 → 计划走 `fl2v`（first+last frame），锁开始/结束构图
- 首尾帧模式与 Ref2VA 互斥；同时绑参考图时会忽略参考图并给警告
- 绑定参考资产时可选用途：`subject / scene / prop / start_frame / end_frame / composition`
  - 写入 `reference_roles`（JSON），例如 `{"COCARDO.front":"subject","FREEZER.wide":"scene"}`
  - 没有声明用途时计划会给警告

## 生成模式（P9.1）

分镜编辑里可选三档：

| 模式 | 步数 | LoRA | 用途 |
|---|---|---|---|
| `fast` | 4 | Turbo | 草稿 |
| `balanced` | 8 | Turbo | 平衡 |
| `quality` | 20 | 无 Turbo | 最终质量，慢 |
| `custom` | 看 h3_steps | Turbo | 旧行为，默认 6 |

- `quality` 会绕过 Turbo LoRA，用基础模型跑 20 步
- `fast`/`balanced` 继续用 Turbo LoRA
- 换模式不需要换模型；`quality` 只是去掉 LoRA、增加步数

ComfyUI 启动参数已加 `--use-pytorch-cross-attention`；不要加 `--force-fp16` / `--fp16-unet` / `--fp16-text-enc`。

## 出片前六条闸门（P6.3）

`/plan` 会在出片前检查：

1. 提示词里的 `<Picture n>` 与绑定参考图数量一致
2. 参考图不超过 9 张
3. 时长/台词能否装下（中文按 4.1 字/秒 + 1.3s 起音）
4. 9:16 三人以上群戏必须有站位/纵深
5. 有参考图必须有 `<Picture n>` 指代
6. 有 `<Picture n>` 必须绑参考图

另外会警告：单镜超过 3 拍、单镜超过 2 个角色、升格/滑动变焦/摇臂、穿门穿窗动作、正文中文过多、全片图槽顺序不一致。

首帧/首尾帧的镜头会自动在正文前加 H3 指令行：

- I2V：`For the target video, at 0.00 seconds ... <Picture 1> ... fully referenced.`
- FL2VA：`How the reference pictures align ... Picture 1 ... 0.00 ... Picture 2 ... X.XXs ...`

### 图槽锁定（P7.1）

- 分镜检查器底部「锁定全片图槽」：用本镜参考图顺序作为全片顺序
- 锁定后，任何镜头的参考图顺序/数量不一致 → **硬错误**，不允许出片
- 「按本镜更新」改顺序，「解除」取消锁定
- 只锁定顺序，不改变实际 refs

### 词数预算（P7.2）

- 单镜 45–70 词健康
- 75–100 词警告
- **>100 词硬错误**：H3 会先丢机位再丢后半动作
- <35 词警告：可能交代过薄
- 只数 `detailed_description` / `TIMELINE`，不数六段定义

### 尾帧定格（P7.3）

- 有尾帧或尾帧承接时，正文必须有 `movement stops / holds still / stays still / freeze`
- 缺失只警告，不阻止出片

### PSNR 验证（P7.4）

审片卡片新增「PSNR」按钮：

- 取 20% / 50% / 80% 三帧，中心裁切 60%
- 输出三组 PSNR 和平均值
- >35dB 基本没变，<30dB 变化明显
- 全画面，不是人脸专用

问题会出现在分镜检查器的「执行计划」里；硬错误会阻止出片，软警告只提示。

## 素材形态 M0/M1/M2（P6.4）

项目头会显示 `素材 M0/M1/M2`：

- **M0**：纯提示词，忽略参考图和首/尾帧，走 t2v
- **M1**：编号占位，参考图未入库；解析到实图时会提示可改 M2
- **M2**：资产库已入库（默认）

新建项目时可选；已有项目默认 M2。

## 长镜头提示词

- 分镜编辑里点「长镜头模板」，会按 `refs` + `reference_roles` 生成 `<Picture n>` 骨架，并按 `duration_sec` 切时间码
- 适合 **480p 项目 4–5.5 秒镜头**；720p 当前单段 2.33 秒，短句更稳
- 七段结构：`FRAME_AND_STYLE / SCENE_ASSETS / SUBJECTS / BLOCKING / TIMELINE / SOUNDSCAPE / CONSTRAINTS`
- 每拍带 `景别 · 焦段 · 机位角 · 运镜`；`SCENE_ASSETS` 末尾写光影基准
- 提示词上限 7000 字符
- 台词写成 `<d>[Chinese] 逐字台词</d>`，放在 `TIMELINE` 里
- 完整模板与示例见根目录 `长镜头提示词模板.md`
- 只写正向结果；同一角色只定义一个 Subject；外观交给参考图

## 出片队列

- 分镜页顶部「出片」默认：有勾选 → **选中镜头**；没勾选 → **整个项目**
- 单个镜头仍可用检查器里的「出片此镜」
- 一个批次内的任务按顺序执行；已有任务在跑时，新请求自动排队（返回排队位置），当前任务结束后自动开始
- H3 在单张 MPS 上并发不会更快，ComfyUI 本身也会串行；两个 H3 同时驻留还可能爆内存，所以默认顺序执行
- 排队在内存里，重启工作台会丢失；重要批次请等它开始跑再离开

## 删除

- **项目**：总览页「删除项目」→ 输入项目 ID 二次确认；整个项目目录会被删除
- **资产**：资产页每组「删除组」，单张缩略图悬停右上角「×」；已绑定到镜头的引用会失效
- **分镜镜头**：分镜检查器「删除镜头」；表头/行首复选框可多选，顶部「删除选中 (N)」批量删；只删 `storyboard.csv` 行，不删已生成的 take / 资产
- **生成结果**：图片页结果行「删除」，会删掉该任务产出的全部资产
- **运行保护**：项目有正在跑的出片/装配任务时，删除项目和资产都会被拒绝（409），不会影响正在出片的分镜
- 删除是永久的，没有回收站；重要项目先备份

## 已知限制 / 注意

1. **Comfy Desktop 已退役，改为直启 8188（2026-11-29）**：Desktop 在 8188 被占时会自己改绑 8189，造成双实例、双份模型吃内存。
   - 生产模式：`workbench/comfy-direct.command`，或用 `h3_runner`（`--direct-start` 默认开）自动直启，带 `instance-model-paths` 共享 models/output/input。
   - 守卫：runner 预检扫描 8188–8197，发现多个实例直接拒绝（`--allow-multi-instance` 可越过）。
   - 若要再用 Desktop：它会绑定 8189，属于第二实例，出片会被拒绝；不建议。
2. **取消是“终止 runner 进程”**：已提交给 ComfyUI 的 prompt 可能继续跑完；下一批会等队列清空，不会撞车，但显存不会立刻释放。
3. **审片不写回**：`review_status` 的通过/NG 属于 P2；现在审片页只读。
4. **运行记录持久化但不含进度**：`state_*.json` 只有最终状态，没有“第 3/6 步”的中间进度；进度只能从日志文本看。
5. **单并发**：同一时间只允许一个出片任务（H3 独占显存）；再点会 409。
6. **装配 copy 模式的前提**：所有 take 的编码参数/分辨率必须一致（同一批 H3 输出基本满足）；不一致请选“重新编码”。concat 时 ffmpeg 可能报 `Non-monotonic DTS` 警告，不影响播放，但极端情况下音画接缝会有几十毫秒偏差。
7. **字幕字体告警**：libass 在 macOS 上会打印 `Error opening font: PingFangUI.ttc`，属于回退告警，字幕仍正常渲染；介意可换 `FontName`。
8. **字幕必须有内容**：`11_Subtitles/subtitles.srt` 为空时勾选烧字幕会返回 400，避免产出无字幕成片。
9. **字幕检查是提醒不是拦截**：有 error 时仍允许导出（方便先看效果），但建议先修 SRT。
10. **Qwen 扩写需要引擎常驻**：`bash qwen3vl-server.sh start`（约 24.5GB 内存），不用时 `stop` 释放；离线时按钮会报 503。

## 文件结构

```
workbench/
├── server.py          # 只读 API + 静态服务 + 媒体 Range + 路由
├── p1.py              # P1：分镜保存/守卫/首帧/出片/运行管理
├── p2.py              # P2：审片回写/装配计划/ffmpeg 导出
├── assets.py          # 资产库：扫描/索引/上传/绑定/Comfy 哈希上传
├── bin/ffmpeg         # 随包 ffmpeg（47MB，装配用）
├── runs.json          # 出片运行记录（重启后保留最近 20 条）
├── assemblies.json    # 装配任务记录（重启后保留）
├── start.command      # 双击启动
├── ui/index.html      # 全部界面
├── 设计-H3片场.md
├── prototype.html     # 早期深色原型（以 :8199 为准）
└── previews/          # 截图
```

## 排查

| 现象 | 处理 |
|---|---|
| 端口被占 | `lsof -ti tcp:8199 \| xargs kill` |
| ComfyUI 离线 | 先修 Desktop，或直启 `main.py`（见上） |
| 保存报“已被其他程序修改” | 正常保护：刷新页面再改 |
| 出片报“已有任务在跑” | 等当前任务结束，或到出片页取消 |
| 页面空白 | `curl -s localhost:8199/api/projects` 自检；看 server 终端 |
