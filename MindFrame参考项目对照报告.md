# MindFrame 双工作台 · GitHub 参考项目深度对照报告

> 评估日期：2026-11-30
> 方法：只读 GitHub API（仓库元数据 + 完整文件树）+ README / ARCHITECTURE / DESIGN / 数据模型源码；**未安装、未克隆到生产环境、未改动 ComfyUI 与模型**
> 对象：Narrascape、AI Video Production Editor、Continuity Studio、OpenMontage；附 WorkflowUI、ComfyUI-Spool
> 我们的基线：H3 fl2va/ref2va + ComfyUI 8188 + runner + 8199 + PrefixStream；720p 单段 56 帧 / 6 万 tokens

---

## 0. 一句话结论

**四套都值得读设计，没有一套值得换系统。** 真正该抄的是四类"模型"而不是代码：

1. **Narrascape** 的阶段产物 + 审批门 + 返工计划 + 成本台账；
2. **Continuity Studio** 的资产版本/锁 + 连续性状态传递；
3. **WorkflowUI** 的 run / generation 血缘表；
4. **OpenMontage** 的 pipeline manifest 与 asset_manifest schema。

它们全部不以 MiniMax H3 + ComfyUI 为核心（只有 AVE 把 H3 当众多 provider 之一），所以 **H3 出片链路继续用我们自己的 runner，不迁移**。

---

## 1. 四个项目速览

| 项目 | 星 | 许可 | 技术栈 | 规模 | 最值得借 | 适配度 |
|---|---:|---|---|---|---|---|
| Narrascape | 2 | AGPL-3.0 | Python 3.10–3.12，CLI + Web 面板 | 130 个 py 文件、36 阶段、622 测试 | 阶段契约、审批、返工、成本 | 很高（设计） |
| AI Video Production Editor | 199 | GPL-3.0 | React + Electron + Vite + Supabase | 1483 个文件、68 MB | 统筹界面、Project Hub、Re-film | 很高（界面） |
| Continuity Studio | 2 | Apache-2.0 | React + Express + Electron，JSON 文档库 | 73 个 server ts、schema v18 | 资产版本/锁、连续性、平台 profile | 很高（数据） |
| OpenMontage | 0 | AGPL-3.0 | Agent-first，Python 工具 + YAML/Markdown | 13 pipeline、30 schema、90 skill | pipeline manifest、资产清单、看板 | 很高（编排） |
| WorkflowUI（附） | 11 | AGPL-3.0 | FastAPI + SvelteKit + SQLite | 中等 | run/generation 血缘 | 很高（表结构） |
| ComfyUI-Spool（附） | 14 | GPL-3.0 | ComfyUI 插件 + SQLite | 中等 | take 语义、项目文件夹 | 高（镜头管理） |

> 星数低不等于质量差，但意味着**没有社区踩坑背书**；这四套都应按"参考实现"而非"生产依赖"对待。

---

## 2. Narrascape：最完整的生产闭环

**定位**：旁白驱动的 AI 制片厂，强调"每个镜头可检查、可审核、可复现"。

**架构与状态**
- 36 个 stage：`pre_production → design → screenplay_structure → director_contract → generate_images → storyboard_sheet → … → generate_video → take_select → qa → director_review → rework_plan → rework_execute`
- 状态文件：`state.json`、`approvals/`、`budget_state.json`、`video_tasks.json`、`cost_report.yaml`、`prompt_safety.yaml`
- 付费阶段用**请求指纹**去重：输出存在且指纹匹配才复用，否则重生成——返工不会重复扣费
- `auto_rework=true`：supervisor 报 `needs_rework` 时自动跑 `rework_execute`，再重跑 `next_stages`，最多 N 轮

**最值得抄的 schema：`director_contract.yaml`**
每个镜头写清：`story_reason`（编辑意图）、`subject_action`（可观察动作）、`temporal_plan`（分拍）、`film_language`（景别/机位/景深/走位/轴线）、`generation.video_prompt` + `compiled_prompts`（provider 变体）、`storyboard_binding`（帧绑定/服装锁/构图要求）、`qa.assertions`。

**QA 六维**：`identity_continuity`、`dialogue_attribution`、`camera_language`、`motion_plausibility`、`scene_consistency`、`technical_quality`——正好可以当我们"审片清单"的固定维度。

**对我们**
- 可借：契约字段、审批门、返工计划/执行分离、成本台账、六维 QA、指纹缓存
- 不借：36 阶段全链路（过重）、Seedream/Seedance 云 provider、AGPL 代码
- 风险：CI 只覆盖 Ubuntu/Windows，macOS 未验证；README 自述仍是 beta 原型

---

## 3. AI Video Production Editor：统筹界面的最佳参考

**定位**：面向电影人的桌面工作站，把"剧本→导演→选角→分镜→拍摄→连续性→重拍→剪辑调色混音→交付"装进一个 App。

**栈**：React + Electron + Vite；Supabase（团队/用量）、hocuspocus（协作）、ffmpeg-static、Playwright；40+ 模型 provider，含 **MiniMax H3 / H3 Turbo**、本地 ComfyUI、Ollama、LM Studio。

**流程**：Project Hub 七个生产步骤 + 活动中心 + 镜头级模型选择 + **Re-film queue**（重拍队列）。

**数据模型**：`docs/supabase-schema.sql` 只有 `teams / team_members / projects / usage_events`——**服务端只做门户与计费，项目数据在本地工程文件夹**。这意味着它的"任务台账"不在数据库里，参考价值集中在界面与流程，而不是后端。

**对我们**
- 可借：Project Hub 的信息架构、阶段条、活动中心、镜头级模型选择、Re-film 队列的交互、`DESIGN.md` 的视觉体系（配色/字号/间距）
- 不借：Electron 重写、Supabase/Stripe、多云 provider 路由（与"单平台 H3"冲突）
- 风险：GPL-3.0；代码量大，局部抄 UI 也要注意许可

---

## 4. Continuity Studio：资产与连续性的最佳参考

**定位**：本地优先的"电影圣经 + 连续性"工作区，解决角色/服装/道具/场景跨镜头一致。

**栈**：React + Express + Electron；**无 SQL**，用 schema v18 的 JSON 文档库（ProjectStore 原子写 + 迁移备份 + ZIP 导出）；16 个 specialist agent、8 个阶段（story / film_bible / assets / sequences / frame_plans / prompts / continuity / export）。

**数据模型（ProjectMemory）**
`approvedAssets`、`lockedCharacters / lockedWardrobe / lockedCreatures / lockedLocations / lockedProps`、`sequenceContinuity`、`generationHistory`、`regenerationHistory`、`approvalHistory`、`database`、`productionMemory`。

**资产规则（最值得抄）**
- 资产文件扁平编号：`assets/NNN_Name.ext`，**编号单调递增、永不复用/重排**
- 分类、角色、审批、锁、版本、序列使用记录在 `asset_manifest.json`
- 场景依赖未就绪会**阻断**下游；重复场景按依赖组成判定，变更则版本 +1 并使分镜帧失效
- 已批准镜头的 **End State 自动传给下一镜头 Start State**
- Platform Profiles（Seedance/MiniMax/Veo/Kling/…）各自管理时长、参考图、音频与语法；**关键参考图不会被静默丢弃**
- 提示词编译器输出 Normal + JSON 双形态，永久 ID（`CHAR_MAIN_001`）与请求内标签（`@Image 1`）分离

**对我们**
- 可借：资产版本+锁、编号规则、依赖阻断、Start/End State 传递、provider profile、双形态提示词
- 不借：Electron 桌面壳、JSON 文档库（我们继续用项目文件 + 轻索引）
- 风险：视频生成/视觉检查/最终合成仍在其 roadmap；桌面安装偏 Windows；Apache-2.0 相对友好

---

## 5. OpenMontage：编排 manifest 与资产 schema 的最佳参考

**定位**：agent-first 的全自动视频生产系统，"没有代码编排器，AI 编码助手就是编排器"。

**结构**：13 条 pipeline YAML、30 个 artifact JSON schema、90 个 skill、100+ Python 工具；渲染走 Remotion/FFmpeg；Backlot 做"活分镜"看板。

**pipeline manifest 里值得抄的字段**
```yaml
orchestration:
  mode: executive-producer
  budget_default_usd: 2.00
  max_revisions_per_stage: 3
  max_send_backs: 3
  max_wall_time_minutes: 12
stages: [...]
required_skills: [...]
```
把"预算、返工次数、退回次数、墙钟上限"写进流程声明，而不是散落在代码里。

**asset_manifest schema**：`id / type / path / source_tool / scene_id / prompt / seed / model / cost_usd / duration / resolution / quality_score / license / lineage`——比我们现在的 `asset_index.json`（只有 sha/尺寸）完整得多。

**对我们**
- 可借：pipeline manifest 参数化、asset manifest 字段、Backlot 的"过程可回放"、审批门
- 不借：agent runtime（与 DSH 会话编排重复）、Remotion 渲染、20+ 云 provider
- 风险：AGPL；0 star，文档虽多但缺少真实生产验证

---

## 6. 附录：两个 ComfyUI 侧项目

### WorkflowUI（FastAPI + SvelteKit + SQLite）
表结构是**任务血缘的现成答案**：
`workflow_definition → workflow_version(graph_hash, detected_inputs/outputs) → workflow_app → project → run(input_snapshot, run_group_id) → generation(prompt_id, seed, images_json, execution_time, queue_position, parent_run_id, parent_media_id, root_run_id)`。

我们的 `manifest.jsonl` 只要补 `project_id / shot_id / mode / model / lora / asset_ids / qc_status / parent_run_id`，就等价于它的 `generation` 表。

### ComfyUI-Spool（GPL-3.0，14★）
- 项目 = 文件夹（`project.spool` SQLite v5）+ 每 clip 的 takes 目录；
- **新渲染不会替换 take，只有 "Use take" 才换**；
- 支持 OTIO 导出、Comfy Cloud；Apple Silicon 实测（ComfyUI 0.43.0）；
- 依赖 ffmpeg/ffprobe；我们用随包 ffmpeg + PyAV，可兼容但不必装。

对我们的意义：素材箱的"批次/take"语义可以对齐它的 **Use take**——装配默认取"当前 take"，而不是最新文件。

---

## 7. 横向对比（按我们的维度）

| 维度 | Narrascape | AVE | Continuity | OpenMontage | 我们现状 |
|---|---|---|---|---|---|
| 项目阶段机 | ✅ 36 阶段 | ✅ 7 步 | ✅ 8 阶段 | ✅ pipeline | ❌ 只有 `planning` 字段 |
| 阶段审批门 | ✅ approvals | ✅ | ✅ 锁定/批准 | ✅ gates | ⚠️ 人工 + review_status |
| 资产版本/锁 | ⚠️ 参考图 | ✅ 资产库 | ✅ 编号+锁 | ✅ manifest | ⚠️ 有 ID，无版本锁 |
| take 管理 | ✅ 多 take + MCTS | ✅ Re-film | ✅ 尝试历史 | ✅ | ⚠️ 批次 + 评分 |
| 任务血缘 | ✅ 指纹/台账 | ⚠️ 本地 | ✅ 历史 | ✅ 决策日志 | ⚠️ manifest 缺字段 |
| 队列/恢复 | ✅ 断点 | ✅ | ✅ | ✅ checkpoint | ✅ runner 续跑 |
| 成本统计 | ✅ cost_report | ✅ usage | ⚠️ | ✅ cost_usd | ❌ 只有耗时 |
| QA 维度 | ✅ 六维 | ✅ continuity | ✅ rules | ✅ gates | ⚠️ PSNR + 人工 |
| 返工闭环 | ✅ plan/execute | ✅ Re-film | ⚠️ 手动 | ✅ send_backs | ⚠️ 刚做评分入队 |
| macOS 适配 | ⚠️ CI 无 | ✅ 签名 dmg | ⚠️ 偏 Win | ⚠️ 未验证 | ✅ 本机 |
| 许可 | AGPL | GPL-3.0 | Apache-2.0 | AGPL | 自有 |

---

## 8. 功能移植清单

### P0（本周，纯增量、不动出片链路）

| # | 模块 | 来源 | 落点 | 工作量 | 验证 |
|---|---|---|---|---|---|
| 1 | manifest v2 血缘 | WorkflowUI `generation` | `h3_runner.py` / `h3_project.py` | 半天 | 一条 r2v 任务落 `model/lora/asset_ids/parent_run_id` |
| 2 | 项目状态机（由事实推导） | Narrascape stages + OM gates | `workbench` `/api/projects`、`project.json` | 1 天 | CCZQ 从 planning 自动变 generating/review |
| 3 | 资产版本 + 锁 | Continuity `asset_manifest` | `workbench/assets.py`、`project.json.asset_lock` | 1 天 | 换参考图触发硬错误或显式升版 |

### P1（下周）

| # | 模块 | 来源 | 落点 | 验证 |
|---|---|---|---|---|
| 4 | 阶段审批门 | Narrascape `approvals/` | `13_QA` + `/api/.../approve` | 未审批不能 run |
| 5 | 返工计划三类 | Narrascape `rework_plan` | 现有返工队列扩展：重生成 / 重剪 / 换素材 | 低分片段生成三类计划 |
| 6 | 成本/耗时台账 | Narrascape `cost_report` + OM `cost_usd` | `h3_stats.py` | 按镜头/模式汇总 |

### P2（按需）

| # | 模块 | 来源 | 落点 |
|---|---|---|---|
| 7 | 生产过程回放 | OpenMontage Backlot | 总览页按 runs.json 画时间线 |
| 8 | "Use take" 语义 | Spool | 素材箱标记当前 take，装配默认取它 |

---

## 9. 许可证红线

| 许可 | 项目 | 处理 |
|---|---|---|
| AGPL-3.0 | Narrascape、OpenMontage、WorkflowUI | **只读设计，不复制代码**；自己重写实现 |
| GPL-3.0 | AVE、Spool | 同上；UI 借鉴也要避开源码复制 |
| Apache-2.0 | Continuity Studio | 可参考/局部移植，保留 NOTICE |

如果未来 MindFrame 要分发或商用，**任何 AGPL 代码进入仓库都会带来传染风险**。本报告的所有建议都按"重写实现"给出。

---

## 10. 明确不引入的东西

- Narrascape 的 36 阶段全链路（我们只需 8–10 个真实阶段）；
- AVE 的 Electron + Supabase + Stripe + 多 provider 路由；
- Continuity 的 Electron 壳与 JSON 文档库（继续用项目文件）；
- OpenMontage 的 agent runtime 与 Remotion（与 DSH 会话编排、现有 ffmpeg 装配重复）；
- 任何项目的"一键安装脚本"与依赖（尤其不要装进 ComfyUI venv）。

---

## 11. 证据索引（本次实际读取）

| 项目 | 读取内容 |
|---|---|
| Narrascape | `README.zh-CN.md`、`docs/architecture.md`、`docs/agent-stages/director_contract.md`、`pyproject.toml`、完整文件树（367 项） |
| AVE | `README.md`、`DESIGN.md`、`package.json`、`docs/supabase-schema.sql`、文件树（1483 项） |
| Continuity Studio | `README.zh-CN.md`、`ARCHITECTURE.md`、`server/project-schema.ts`、`server/agents/definitions.ts`、`package.json`、文件树（360 项） |
| OpenMontage | `README.md`、`pipeline_defs/cinematic.yaml`、`schemas/artifacts/asset_manifest.schema.json`、文件树（2636 项） |
| WorkflowUI | `README.md`、`backend/db/schema.sql`、文件树 |
| ComfyUI-Spool | `README.md`、`tests/fixtures/project-schema5.spool`（SQLite v5）、文件树 |

*（本报告为源码级评估，未执行任何安装或运行；结论会随上游版本变化，建议每季度复核一次。）*
