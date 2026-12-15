# shortdramaskills.com H3 精选 Skill 借鉴

> 索引：<https://shortdramaskills.com/model/minimax/>
> 收录 22 个写明适配 MiniMax H3 的短剧 skill（数据 2026-11-23）
> 结论：**不用整套装，挑 4 个模块吸收：H3 格式、单镜节拍、图槽一致性、预检记录。**

## 一、最相关的 6 个

| Skill | 星 | 为什么相关 | 借鉴点 |
|---|---:|---|---|
| [infinite-creation](https://github.com/SwotAtmk/infinite-creation) | 431 | 本地 ComfyUI + H3 无限时长、自动分镜、可中断恢复 | 生产流水线架构、canonical 参考图、费用/恢复 |
| [h3-storyboard-skill](https://github.com/phileiny/h3-storyboard-skill) | 201 | 专门研究 H3 分镜与面部表演 | **单镜 >2–3 拍会丢表情**；`<d>` 只重分配时间；沉默角色用身体 |
| [forest-laoli-h3](https://github.com/lixiaoxiao9888-create/forest-laoli-h3) | 113 | 只做 H3，三字段/六段式 + H1~H36 机检 | **I2V/FL2VA 指令行**；图槽全片固定；单镜 45–70 词；同框≤2 人 |
| [Comfy-H3-Director](https://github.com/mika6941/Comfy-H3-Director) | 22 | H3 本地导演，资产分级、尾帧接力 | 核心/龙套资产分级、尾帧承接 |
| [ComfyUI-Agent-Kit](https://github.com/slavasexton/comfyui-agent-kit) | 125 | 驱动本地 ComfyUI，硬件感知、日志/诊断 | 模型选择、队列/日志/故障诊断 |
| [minimaxH3-ai-video-agent](https://github.com/304939905/minimaxh3-ai-video-agent) | 15 | H3 全流程工作区，付费前校验、审片记录 | Preflight、记录/哈希/审片状态 |

另外 `minimax-h3-prompt-skill-T8`（350 星，284 skills）是提示词案例库，适合抽样看句式，不适合整包装。

## 二、最硬的 6 条实测结论

### 1. 单镜超过 2–3 拍，H3 会静默丢表情

h3-storyboard 的对照实验：

- 1 个 7 秒近景、9 个表情拍 → PSNR 37–42 dB，脸几乎不动
- 拆成 3 个 2–3 秒镜头、每镜 1 拍 → PSNR 22–23 dB，每一拍都落地

**不是提示词写得不够细，是单镜装不下。** 我们的长模板原来 5 秒切 4–6 拍，正好踩坑；现在已压到 **2–3 拍**，超过 3 拍 plan 会警告。

### 2. `<d>` 不会让脸动，它会把时间分给说话镜

同一实验里加 `<d>`：情绪镜从 55 帧涨到 84 帧，后面镜头从 56 帧被挤到 42 帧，背景角色消失。

**台词标签是时间分配器，不是表情开关。** 有台词可以写 `<d>`，但别指望它救面部表演；面部要靠拆镜 + 准确情绪词 + 两处外露破绽。

### 3. I2V / FL2VA 必须有指令行

forest-laoli-h3 照抄官方：

- **I2VA**：正文第一行
  `For the target video, at 0.00 seconds into the target video, <Picture 1> (from [Shot 1]) is fully referenced.`
- **FL2VA**：正文第一行
  `How the reference pictures align with the target video — Picture 1 (from Shot 1) aligns with the 0.00-second mark of the target video; Picture 2 aligns with the S.SS-second mark of the target video.`
- **Ref2VA 没有指令行**，别加。

我们已在 plan 里自动加：I2V/首尾帧/尾帧链会带指令行，Ref2VA 不加。

### 4. 图槽全片固定，不要省图

forest 的 H34：同一 `Picture N` 跨段必须是同一张图；**全片图槽顺序一次钉死，每段全挂，空槽留尾部**。省一张图会让后面槽位整体前移，直接换脸/人变房子。

我们已加项目级警告：全片 `ref_orders` 不一致时提示。

### 5. 单镜 45–70 词，同框 ≤2 人

- 单镜 <35 词：交代过薄
- 45–70 词：健康
- >100 词：H3 先丢机位再丢后半动作

- 一镜最多 2 个人物标签；第二人只写 `stands still`
- 穿门/穿窗动态过程容易半透明融化
- 升格 / Hit-Stop / 滑动变焦 / 摇臂，H3 做不出来

我们已加：单镜 >3 拍、>2 角色、穿门、升格/滑动变焦/摇臂、正文中文过多 的警告。

### 6. 尾帧要写“定格句”

末镜写 `movement stops / holds still` 一类正向维持句，否则抽尾帧会糊，跨段接缝跳。

## 三、已经接进工作台的

- ✅ 单镜模板压到 2–3 拍
- ✅ plan 检查 >3 拍
- ✅ I2V / FL2VA / 尾帧链自动加指令行，Ref2VA 不加
- ✅ 同框 >2 角色警告
- ✅ 穿门/穿窗警告
- ✅ 升格 / 滑动变焦 / 摇臂警告
- ✅ 正文中文过多警告
- ✅ 全片图槽顺序不一致警告（软）
- ✅ 首尾帧模式（fl2v）与参考图互斥
- ✅ 素材形态 M0/M1/M2

## 四、还不建议照搬

| 项 | 原因 |
|---|---|
| 4–15 秒单段 | 本地 H3 是 2.33s / 5.88s，token 上限不同 |
| 9 张图 + 3 视频 + 3 音频混合 ≤12 | 本地 Ref2VA 只做图，视频/音频另说 |
| H1~H36 全量机检 | 规则多且 Seedance/云端语境，先挑与 H3 本地相关的 |
| 无限时长自动流水线 | 架构可借，但本地 H3 单段 1.5–2 小时/107 帧，先解决性能 |
| 284 个 prompt 案例 | 抽样看，不整包 |
| 多代理/MCP 驱动 | 我们已有工作台，不需要再套一层 |

## 五、下一步优先级

1. ✅ **P7.1 图槽顺序强约束**：锁定后不一致直接硬错误
2. ✅ **P7.2 单镜词数预算**：45–70 健康，>100 硬错误
3. ✅ **P7.3 尾帧定格句检查**：缺定格句警告
4. ✅ **P7.4 PSNR 验证**：审片卡片按钮，三帧 PSNR
5. **P7.5 预检记录**：把镜头/参数/token/预计耗时写进 manifest，跑完可追溯

其中 **P7.1 + P7.2** 最值得先做；它们直接对应“跨段换脸”和“指令超载”两个高频崩点。
