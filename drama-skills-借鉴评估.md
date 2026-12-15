# drama-skills 借鉴评估

> 仓库：<https://github.com/zenstory-ai/drama-skills>
> 定位：12 个 Agent 技能，覆盖「原著分析 → 分集剧本 → 视觉设定 → 分镜 → 图片/视频提示词 → 确认后生产 → 剪辑 → 审查」
> 特点：五份 Markdown 管项目、连戏锁、先预览后扣费、批量生产确认码、脚本校验、H3 专属提示词规范

## 一、它比 manju-laoli 更贴 H3 的地方

| 项 | drama-skills | 对我们的价值 |
|---|---|---|
| H3 提示词规范 | 有独立的 `minimax-h3.md`，三段/六段结构 | **直接可用** |
| 参考图角色 | `起始帧 / 结束帧 / 构图 / 主体 / 造型`，每镜最多 1 起始帧 + 1 结束帧 | 比“图N”更精确 |
| 首尾帧模式 | 明确 Base / first_frame / first_last_frame / full-reference 四种 | 本地 H3 节点支持 first+last，可直接加 |
| 台词语法 | `<d>[Chinese] 逐字台词</d>`、`(S1)` 说话人、`<scenetrans>` / `<cutoff>` | 我们的 prompt 还没有 |
| 台词时长 | 中文常速约 4.1 字/秒，first_frame 有 1.3–2.4s 起音延迟 | 字幕检查目前按 9 字/秒，偏乐观 |
| 连戏锁 | `LOCK-...` / `CON-...` 固定短语，跨镜原样复述 | 可挂到资产条目 |
| 生产确认 | prepare → 预览 → confirm 码 → run，改稿自动失效 | 我们只有弹窗，没有确认码 |
| 工程化 | Python 3.9 脚本、CI、测试、适配器协议 | 可借用校验思路 |

## 二、H3 规范里最值得抄的几条

### 1. 模式矩阵

| 素材组合 | H3 模式 | 结构 |
|---|---|---|
| 无参考 | Base 文生 | 三段 |
| 1 张起始帧 | `first_frame` | 三段，严格锁开场构图 |
| 起始帧 + 结束帧 | `first_last_frame` | 三段，锁首尾构图 |
| 多张角色/场景参考图、参考视频/音频 | `full-reference` | 六段 |

**本地 H3 节点 `MiniMaxH3ImageToVideo` 已经支持 `first_frame` + `last_frame`**，但工作台目前只绑首帧，没用 last_frame。

### 2. 六段结构

```text
subject_definitions: ...
summary: ...
retention_analysis: ...
detailed_description: [Shot 1] ...
overall_soundscape: ...
non_diegetic_music: ...
```

我们的长模板已经是这个骨架，缺的是：

- `<Picture N>` 绑定到 `<Subject N>` 后，全程复用 Subject，不重新提图
- `retention_analysis` 用 `fully_preserved / partially_preserved / attribute_transfer / weak_reference`
- `non_diegetic_music: N/A` 明确禁止 BGM
- 正文上限 7000 字符（云端 H3）

### 3. 台词语法

```text
<Subject 1> (Cocardo, S1), the man on-screen with a clear voice,
opens his mouth and says: <d>[Chinese] 这台冰箱归我了。</d>
```

- 说话人编号 `(S1)`、提示词名称、口型/闭口证据
- 同框不说话的角色补 `lips remain closed`
- 跨切续念 `<scenetrans>`，半句被打断 `<cutoff>`

本地 H3 能不能识别 `<d>` 标签不一定，但“说话人 + 台词 + 口型”这套写法值得保留。

### 4. 参考图用途

- 每张图只选一个主用途
- 每镜最多 1 张起始帧、1 张结束帧
- 挂结束帧必须同时挂起始帧
- 参考图已锁外观时，正文只写动作，不再堆静态外观

这正好补我们 A/B 测试的坑：freezer 图没有“只锁场景、不控制构图”的声明。

### 5. 台词时长

- 中文常速约 **4.1 实读字/秒**
- first_frame 模式常有 **1.3–2.4 秒起音延迟**
- 排镜时留发声窗口，装不下就精简次要动作

我们的字幕检查是 9 字/秒（阅读速度），不是 H3 生成的口播速度；两者应该分开。

## 三、能直接融入工作台的点

### P6.1 H3 提示词方言适配（✅ 已完成基础版）

- 六段结构 + `<d>` 台词 + `(S1)` 说话人 + `non_diegetic_music: N/A`
- 7000 字符上限校验
- 保留现有 `<Picture n>`，补 `<Subject n>` 复用规则
- 更新长模板和豆包文档

### P6.2 参考图用途 + 首尾帧模式（✅ 已完成）

给 `reference_asset_ids` 加：

```json
{"id": "COCARDO.front", "role": "subject", "locks": "face/hair/apron", "not_control": "pose/camera"}
```

并新增 `h3_last_frame`：

- 首帧 + 尾帧 → `first_last_frame` 模式
- 锁构图时不用 Ref2VA
- 与 Ref2VA 互斥（官方模式互斥）

### P6.3 连戏锁

资产条目增加 `lock_phrase`：

```text
Cocardo: brown fibrous coconut-shell head, small green leaf tuft, green apron over white tee
```

- 有参考图时不重复
- 无参考图/文生时原样贴入
- 跨镜复用，避免“同一角色两种写法”

### P6.4 台词计时

- 中文 4.1 字/秒 + 1.3–2.4s 起音延迟
- 超过发声窗口 → 出片前警告/拒绝
- 字幕检查仍按阅读速度，但单独标“口播超时”

### P6.5 生产确认

- 现有出片弹窗已有预览，但缺“确认码”
- 可加：预览批次 → 生成确认码 → 只有带码才启动
- 改分镜/参数后确认码失效，防止“预览的是 A、跑的是 B”

### P6.6 五份文档

我们已有项目目录/CSV/JSON，不必照搬五份 Markdown；但可以借鉴“阶段文档”边界：

- 剧本 → 分镜 → 资产 → 提示词 → 剪辑单
- 我们的对应物：`03_Storyboard`、`05_References`、`07_H3_Jobs`、`09_Shot_Assembly`

## 四、不建议照搬

| 项 | 原因 |
|---|---|
| 12 个技能全量安装 | 工作台已有自己的 UI/数据模型 |
| 云端 H3 4–15s / 768P/2K | 本地 H3 是 2.33s/5.88s，分辨率/帧数不同 |
| Seedance/Wan 适配器 | 本地没有 |
| Remotion 剪辑 | 我们已有 ffmpeg 装配 |
| 五份 Markdown + 确认码全套 | 太重，先借字段和检查 |
| 7000 字符上限直接套本地 | 本地 Qwen 上下文不同，但可作软上限 |

## 五、和 manju-laoli 的分工

| 维度 | manju-laoli | drama-skills |
|---|---|---|
| 定位 | Seedance 向、规则极多、C1~C41 | H3 向、工程化、确认生产 |
| 七段式 | 有 | 三段/六段 H3 原生 |
| 素材接线 | 图N + 接线单 | REF/用途/起始帧/结束帧 |
| 连戏 | 锚点 + 尾帧 | LOCK/CON 锁定词 |
| 生产 | 无 | 预览 + 确认码 + 适配器 |
| 适合我们 | 借“接线单/站位/闸门” | **借“H3 六段/首尾帧/台词/连戏锁”** |

## 六、结论

**drama-skills 比 manju 更贴 H3，最值得吸收的是：**

1. **H3 六段提示词规范**（`<d>` 台词、Subject 复用、retention）
2. **参考图用途 + 首尾帧模式**（本地节点已支持 last_frame）
3. **连戏锁 `LOCK-`**
4. **台词 4.1 字/秒 + 起音延迟**
5. **预览→确认码→执行** 的生产纪律

其中 **P6.1 + P6.2** 最值得先做：一个解决提示词质量，一个解决构图/一致性和模式互斥。
