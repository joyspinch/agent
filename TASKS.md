# 未完成研究与工程项

台账只记待交付和待验证事项。任务结单后移出待办，结果和原始记录见[验收证据](build/evidence/runs/)及[归档](build/archive/)。本次清账移出 P01、P03、P04、P10，编号保留。

## 程序构造主线

沿用 `task-solve` 入口，以实际请求、可运行产物和独立验收结单。研究项先冻结训练材料、留出任务、对照、预算和停止条件。[构造与发布契约](docs/REQUIREMENT-METHOD-LEARNING.md)

| 编号 | 待交付或验证 | 结单条件 |
|---|---|---|
| P02 | 记录方法的真实教练验收 | 验证真实 HTTPS 教练的批量记录课程经学生独立验收后可原子发布，并在留出任务中复用。上次验收缺少 `AGENT_COACH_API_KEY`。[回环基线](build/evidence/runs/record-course/RESULT.md) |
| P05 | 扩展方法提炼范围 | 独立验证原语库之外的前置条件、更长程序片段及任意片段提炼，并用不同任务区分行为相同的候选，例如平方差的结构歧义。[有界提炼基线](build/evidence/runs/p05-bounded-method/RESULT.md) |
| P06 | 运行时资源证据校准 | 用冻结负载验证仅改变内存约束即可稳定改变选型，并校准跨运行时证据。[工作集基线](build/evidence/runs/p06-record-working-set/RESULT.md) |
| P07 | 知识生命周期 | 验证自动配额、在线回收、跨类型知识合并与淘汰，以及签名快照的自动撤销、防重放、Windows 目录刷盘和断电恢复。[退役基线](build/evidence/runs/p07-snapshot-retention/RESULT.md) |
| P08 | 扩展跨领域及跨语言迁移 | 让 Zan 后端支持列表图导出并独立执行，验证方法在更多领域的留出任务上复用。[双后端基线](build/evidence/runs/p08-interval-backends/RESULT.md) |
| P09 | 开放表达与自主学习 | 已在冻结求解器规则下支持省略预设 `pattern`/`type`/`slots` 的单次索引读取 `OperandSpan` 自主分解与 4-bit 签名掩码收敛（`[1]->0/1`、`[0]->0`、`[0,0]->0` 及前缀/中缀/后缀任意槽位与跨子句省略位），并已将 `semantic`/`semantic-prose` 检索、跨句主语话语作用域隔离与主语内/句内/跨句隐含域限定识别扩展至 `[1]`、`[0]` 与 `[0,0]`。待继续验证未标注改写转载与真实来源归属、库外原语发现及长序列中的能力保持和淘汰。公网资料与真实 HTTPS 教练仍需端到端验收。[学习与检索契约](docs/REQUIREMENT-METHOD-LEARNING.md#根据能力缺口检索公开资料) |

## 研究与工程债务

- **R002 数值任务识别**。当前由 token 指定操作，待验证对未知数值任务的识别与训练环境外主动探索。[主动选样基线](docs/ACTIVE-SAMPLING.md)
- **R004 数值结构发现**。现有扩展限预设特征及一层 `x*phi(x)`，稀疏选择点漏检后只能拒绝。待用独立冻结协议验证语法外结构、重新扩展策略和未知任务迁移。[第五轮协议](docs/EXPERIMENT-005-PROTOCOL.md)
- **R005 文本条款消歧**。待支持任意位置及更长的隐式数据流补全，并验证超出已声明类型和结构证据的语义消歧。[文本任务图契约](docs/REQUIREMENT-METHOD-LEARNING.md#从文本推断任务图)
- **R006 方法等价与索引**。待验证任意等价结构识别、字段语义角色推断及热门锚点细粒度检索。[方法构造与发布](docs/REQUIREMENT-METHOD-LEARNING.md#统一求解与离线发布)
- **E001 前缀计数资源复验**。待验证按重复分布选型、跨机器结果、完整进程峰值和整机能耗。[相邻计数复用](docs/LIST-LEARNING.md#前缀扫描复用相邻计数)
- **E002 数值训练续期**。待保存并恢复 AdaGrad 状态、选择与确认统计、RNG 和经验池，验证断电后的 checkpoint 一致性。[实验协议](docs/EXPERIMENT-003-PROTOCOL.md)
- **E003 独立格式及 lint 检查**。Python 和 PowerShell 缺 Ruff 与 PSScriptAnalyzer。Zan 目前有 SDK 格式检查和双版编译诊断，尚无独立 lint 结果。
- **E004 实验归档磁盘配额**。待定义跨实验淘汰和证据保留策略。[构建与归档说明](build/README.md)
