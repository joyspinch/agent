# 从输入输出示例归纳规则：实测报告

本轮让学生从短语模板、类型及输入输出示例推断固定原语与操作数绑定。教练课程不再提供 action、left、right 或程序图。推断得到的规则继续用于上一轮的类型化组合解析，生成阶段不调用教练。

已完成的能力是固定候选库中的语义归纳。模板及槽位类型仍由课程提供，原语含义仍由工程实现；没有从任意句子发现语法、发明原语或算法，也不能把本轮成绩视为通用理解或自我进化。

## 结果及其含义

一次正式请求取得 40 课、每课 4 个示例，共 160 例。学生枚举 182 个类型合法候选，40 课均得到唯一候选：accepted=40、unknown=0、ambiguous=0。独立 Python 重算全部候选及幸存集合，核对 checkpoint 只包含接纳规则。

| 对照 | 原子结构正确 | 完整组合结构正确 | 拒绝题正确 | 行为用例通过 |
|---|---:|---:|---:|---:|
| 空模型 | 0/15 | 0/24 | 8/8 | 0/312 |
| 已推断规则的完整句查表 | 14/15 | 0/24 | 8/8 | 112/312 |
| 示例归纳后组合学生 | 15/15 | 24/24 | 8/8 | 312/312 |

40 个接纳规则实例化的完整句与验收题重叠 14，全部属于原子题；24 个组合未作为完整句示范出现。学生接受 39 个合法任务，另 8 个为 unknown；固定任务中没有解析歧义或预算耗尽。空模型全部拒绝也能得到拒绝题 8/8，因此该项不能单独代表能力。

完整句查表的语义由同一批已推断规则生成，报告标记为 `exact-sentence-lookup-from-inferred-rules`。这是限制组合能力的乐观对照，不是独立标签模型；若归纳错误，它也会继承错误。规范短语公开给教练，分数只证明给定模板语法内的新组合，不能解释为词汇未见或开放语言迁移。

本轮和上一轮固定任务分数相同。实际变化是规则的语义来源：上一轮教练直接给出操作及绑定，本轮学生从 IO 筛选它们。结构和行为结果分别核验，不以有限输入下偶然相同的执行结果替代结构正确。

完整指标见 [results.json](../build/evidence/runs/requirement-induction/results.json)，课程与冻结身份核对见 [course-validation.json](../build/evidence/runs/requirement-induction/course-validation.json)，运行身份见 [runner.json](../build/evidence/runs/requirement-induction/runner.json)。

## 实现与拒绝边界

`RequirementExampleLesson` 只保存 pattern、type、slots、inputs、expected。正式 schema 2 课程严格 40 课、每课四例，禁止额外语义字段。所有课程形状及值先全量验证，重复 pattern/type/slots 课项拒绝；同表面短语不同类型可以重载。零槽位示例输入为 x/y/values 环境，其他按文本槽位顺序提供。

`RequirementInducer` 根据类型枚举至多六个候选，逐个核对全部示例。整数一元候选为 identity/negate/absolute/square；列表一元为 identity 及五种映射或过滤；列表聚合为 sum/count；整数二元为加、正反减法、乘、最小值、最大值。交换律操作只保留一种左右表示；减法方向必须由示例区分。合法值导致某候选计算越界时仅排除该候选。

零个一致候选报告 unknown，多个报告 ambiguous，唯一候选才加入学生。完整幸存集合及候选总数都进入报告。没有关键词到动作的映射、按课程序号选操作、语义覆盖率筛选、补规则或自动追问。原生及独立夹具专门验证匿名短语、全零证据不足、无解、错误值形状、减法方向及不按类别覆盖发布；实际课程没有触发这些拒绝，不能据此省略边界证据。

推理沿用 `RequirementPredictor` 和 `CompositionalStudent`：完整文本 → 带类型跨度解析 → 唯一表达式 → `BuildProgram()` → 既有执行/Python 输出。模型不接收示例、expected、评测任务或教练。规则 checkpoint 只保存已接纳规则，不保存示例、候选诊断或精确续训状态。

固定假设空间、状态及停止条件见[请求前协议](REQUIREMENT-INDUCTION-PROTOCOL.md)，架构位置见[ARCHITECTURE.md](ARCHITECTURE.md)。旧 `requirement-learning` 显式规则入口和全部历史证据保留。

## 真实验证

- 127 个 Zan 源逐文件格式化和检查，开发/发布经 SDK 共享闸构建，两版原生自测通过。
- 两版各 28 项独立测试全部通过，无跳过。覆盖每课候选集合和全部指标重算、Python AST 核对后执行、47 个任务跨进程恢复、损坏 checkpoint/request 显式拒绝、schema 2 标签泄露拒绝，以及唯一/歧义/无解三种固定课程的完整 CLI 验收。
- 原生新增 15 项检查通过；独立 oracle 自检 19 项通过。目录依赖检查 7 项通过，13 个 Python 文件语法通过。
- 三种旧数值模型梯度最大归一化误差分别为 `1.7819510605377606e-11`、`1.9293087827768864e-11`、`1.6207007148128834e-11`；旧程序学生梯度误差 `7.345048796039234e-12`。固定容量回放为 capacity/count=8、duplicates=400、evictions=392、conflictsRejected=1。规则归纳没有数值梯度，不制造新梯度指标。
- 请求前协议、任务、教练实现、运行脚本、独立验收及全源码共 132 个不同文件的冻结指纹在验收后均保持一致。正式实验没有修课、改题、追加示例或请求重试。

日志见[发布版独立验收](../build/evidence/runs/requirement-induction/logs/verify-release.log)、[开发版独立验收](../build/evidence/runs/requirement-induction/logs/verify-development.log)。环境缺少 Ruff/PSScriptAnalyzer，未声称 Python/PowerShell lint 通过；Zan 使用 SDK 格式检查和两版编译诊断。

开发中修正了一个独立 AST 夹具的手写节点顺序，原生课程只读断言也调整为在销毁课程示例之前比较原对象；均发生在正式请求前，未接触真实课程或改变评分。旧历史失败继续保留，本轮正式 runner 状态为 passed。

## 教练与资源证据

在线教练为 `http://127.0.0.1:7450/v1` 的 `gpt-6.1-sol`，一次请求 HTTP 200、finish_reason=stop，completion=5970、prompt=5670、total=11640 token。课程共 16253 字节，原文与规范化保存版本逐字节一致；SHA256 为 `0ccaba46fb90834473e99c521799f5b9042cb64345f28b3cdd4241b4ff3cd7d9`。网络、归纳、全部评测与写出合计 87.139 秒，不能当成推理延迟。

checkpoint 为 3563 字节，保存 40 条规则，pattern 共 744 个 UTF-8 字节、44 个槽位类型项。运行时还保留分词缓存、chart、表达式和 key 字符串，因此该文件大小不代表常驻或峰值内存。发布 exe 为 4013056 字节，开发 exe 为 12830208 字节；可执行文件包含整个研究原型及历史实验模块，不是单独学生内核的体积。

推理资源边界沿用上一轮：规则最多 96 条、请求最多 96 词/1024 字节、表达式最多 64 个展开节点、匹配搜索预算 200000。固定合法任务 work 最小 126、中位 887、最大 2769。每个跨度仍扫描全部规则，尚无按领域加载或规则索引。work 不包含分词、分配、程序构造、执行和输出的全部成本。没有独立延迟、吞吐、峰值进程内存、同质量性能或能耗测量，不能宣称更高速或更节能。

保存的[课程](../build/evidence/requirement-induction/course.json)、[原始教学响应](../build/evidence/requirement-induction/response.json)、[教学请求](../build/evidence/requirement-induction/request.json)、[HTTP 元数据](../build/evidence/requirement-induction/response-meta.json)和[冻结身份](../build/evidence/requirement-induction/protocol-freeze.json)可直接浏览。密钥仅通过进程环境读取，不写入项目配置、请求或日志。

## 离线使用、归档与回滚

日常构建无需 Python；Python 仅用于显式独立研究验收。已有[离线配置](../build/evidence/requirement-induction/offline-config.json)、[推理 checkpoint](../build/evidence/requirement-induction/student.json)和[独立生成示例](../build/evidence/requirement-induction/generated-program.json)，复现无需教练或密钥。

```powershell
pwsh -NoProfile -File scripts/run.ps1

# 输出目录必须不存在；读取保存课程重新归纳并独立验收
pwsh -NoProfile -File scripts/run.ps1 -Experiment -RequirementInduction -SkipBuild -IndependentVerify -DebugVerify -Config build/evidence/requirement-induction/offline-config.json -Output build/runs/requirement-induction-reproduce

# 只恢复规则进行生成，完全脱离教练
build/current/agent.exe requirement-generate build/evidence/requirement-induction/student.json config/requirement-request.json build/current/induced-program.json
```

文件入口拒绝覆盖已有输出。原始课程、候选诊断、全部对照、构建与验收日志及源码快照通过 `scripts/artifacts.ps1` 归档到 `build/archive/requirement-induction.zip`；逐文件验证后才清理研究展开目录及临时快照。恢复完整研究到新目录：

```powershell
pwsh -NoProfile -File scripts/artifacts.ps1 -Action Restore -Name requirement-induction -Run requirement-induction -Output build/runs/requirement-induction-baseline -Apply
```

旧入口及旧归档可以继续使用。切回已验证 checkpoint 可恢复先前推理；恢复训练需重新读取课程，不能精确续训。文件写入仍没有断电事务保证。生成 Python 继续省略原生范围检查，仅在约定输入及中间值范围内解释验收结论。

## 未完成能力

四个示例只能在固定候选间排除不一致者。两个候选可能在有限例子上相同，真实词义也可能不在候选库内；即使幸存者唯一，仍不是分布无关正确性证明。模板和槽位类型由教练提供，尚未学习任意句子的分段与结构；既有原语库不是学生发现的。

开放语法与原语发现、主动选择有区分度的问题、算法及数据结构选择、可复用方法抽象、多语言、按需知识工作集、后台知识净化和版本修订仍未完成。扩大假设空间必须另立预算和独立语义对照，不能持续补规则追求现有题目分数。研究待办见 [TASKS.md](../TASKS.md)。
