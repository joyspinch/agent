# 完整受控需求到程序：组合规则学生

本轮将程序学生的输入从调用方提供的依赖图改为完整受控英文需求。学生保留词序、作用对象及操作数绑定，在内部构造类型合法的表达式，再导出可执行的 Python。规则由教练显式监督提供；本轮没有从数值示例自主归纳语法，也不代表开放语言理解或通用编程推理。

## 功能与学习边界

数据流为 `需求文本 → 分词 → 带类型的跨度组合 → 唯一表达式 → 程序内部表示 → 执行/Python 输出`。预测阶段不接触示例、expected、验收任务标识或教练，不通过编译失败修补绑定或类型。

每条知识保存 `pattern/action/type/slots/left/right`：短语模式、固定操作编号、输出类型、按文本顺序捕获的输入类型，以及语义操作数对应哪个捕获。课程共 40 条规则：15 原语各两种说法、三个输入符号各两种说法，以及 return/compute 分别覆盖整数和列表。每条规则两个数值示例，共 80 个。所有示例必须与绑定后的既有操作语义精确一致，全量验证后才接纳规则。

示例用于验证显式规则，不用于归纳短语含义。工程代码提供类型系统、组合搜索和固定原语语义；教练提供短语与组合语义的关系。规范短语在教学要求中已给出，另一种说法由教练选择。即使组合成绩很高，也只能证明这一规则语法内的组合能力。

## 固定验收

请求前冻结[协议](REQUIREMENT-LEARNING-PROTOCOL.md)、课程配置、任务源码、教练请求实现及独立验收脚本。冻结记录见 [protocol-freeze.json](../build/evidence/requirement-learning/protocol-freeze.json)。课程预算一次、输出 12000 token、超时 600000ms；课程错误不自动请求修复，不手工补规则。

三对照分别为空模型、只查完整教学示范句的精确记忆模型、组合规则学生。每条规则用 x/y/values 实例化一条符号示范，共 40 句；记忆模型不运行组合语法，相同句子存在不同表达式时同样拒绝歧义。

固定任务共 47 个：15 原子、24 组合及 8 拒绝。组合含 12 对顺序或作用域对照，例如平方之和与和的平方、过滤与取负的先后、减法左右绑定及嵌套。39 个合法任务各有 8 组输入，共 312 个行为用例。先固定首次解析，再计算 oracle；评测不更新规则，也不反馈修补。

结构正确与行为正确分开报告。有限输入下执行相同不能代替表达式结构正确；未知、歧义和预算耗尽分别统计。拒绝题只有 unknown 算正确，不能把算不出来包装为正确拒绝。完整句重叠单独报告，不将未见组合说成词汇或语义完全未见。

## 运行状态与结果

一次 Zan 在线请求取得有效课程：HTTP 200、finish_reason=stop，教练为 `gpt-6.1-sol`，输出 3960 token。40 条规则及 80 个示例全部通过校验；在线获取、接纳、评测及写出共 58.095 秒，包含网络耗时，不能当成推理延迟。课程 SHA256 为 `210366b930b261f2c5f58617daa635f63504b4a7bb52b463ad087c044347d93c`。

| 对照 | 原子结构 | 完整组合结构 | 拒绝题正确 | 行为用例 |
|---|---:|---:|---:|---:|
| 空模型 | 0/15 | 0/24 | 8/8 | 0/312 |
| 整句精确记忆 | 14/15 | 0/24 | 8/8 | 112/312 |
| 组合规则学生 | 15/15 | 24/24 | 8/8 | 312/312 |

40 条符号教学示范与验收题的完整句重叠为 14，全部属于原子题；24 个完整组合均未出现在整句示范中。组合学生接受 39 题，8 题 unknown，固定任务中没有 ambiguity 或 budget。空模型全部拒绝也能取得拒绝题 8/8，因此该项不能单独代表能力。歧义和预算拒绝通过专门的边界夹具验证，不以固定题中零出现推断它们不存在。

例如 `square of sum of values` 生成 `2(13(values))`，`sum of square of values` 生成 `13(10(values))`；`sum of square of positive items of values` 生成 `13(10(11(values)))`。结果支持给定规则内的词序、绑定和新组合处理，不能证明学生从示例发现规则或掌握开放语言。

首次与最终离线运行的 course、student、results 三份文件逐字节相同。完整结果见 [results.json](../build/evidence/runs/requirement-learning-checked/results.json)，最终入口与检查身份见 [runner.json](../build/evidence/runs/requirement-learning-checked/runner.json)。

## 存储与计算成本

checkpoint 架构为 `typed-compositional-grammar-v1`，只保存规则及推理恢复标记，不保存课程示例、整题答案表、数值权重、经验回放或精确训练续跑状态。运行时还保留预分词规则缓存；checkpoint 文件大小不等于模型常驻内存或进程峰值。

边界为 96 条规则、每个模式 24 词、每条规则最多两个槽位；请求最多 1024 字节、96 词，返回表达式最多 64 个展开节点。输入为空、词法非法、形状损坏等退出 1 且不写输出；合法未知、歧义和预算耗尽分别返回 status 1/2/3，退出 0，key/source 为空；唯一解释为 status 0。

令词数为 n，chart 分配 `2×(n+1)²` 个引用槽，最大 18818；cell 按需创建，每个跨度/类型最多保留两个不同表达式。上述数量不包含对象、表达式树、字符串、容器及内存管理开销。64 节点限制针对单个候选表达式，不是整个搜索的分配上限。

当前没有规则关键词或领域索引。每个跨度都尝试所有已加载规则；忽略提前停止，顶层尝试数为 `R×n(n+1)/2`。96 词、40 条规则需要 186240 次顶层尝试，96 条规则则需 446976 次。后者仅顶层尝试已超过匹配搜索预算，不能保证完成解析。

`work<=200000` 计数 Match 调用和槽位终点枚举，不能当成全部机器操作次数或时延上限。分词、chart 分配、key 构造与比较、内存管理、程序构造、执行及源码输出没有按同一单位逐项计费。实际规则 checkpoint 为 3508 字节，40 个 pattern 共 689 个 UTF-8 字节、44 个槽位类型项；这些是文件及数据长度，排除对象等运行开销。固定合法任务的 work 最小 126、中位 885、最大 2769。发布 exe 为 3821568 字节，开发 exe 为 12216832 字节；离线课程接纳、全部评测及写出合计 0.094 秒。该时间包含整次实验且没有独立重复测量，不能当作单次推理延迟。本轮没有独立推理延迟、吞吐、进程峰值内存或能耗实测，不能宣称比语言模型更快或更节能。

导出的 Python 使用固定 IR 模板，范围为固定输入签名和 15 个原语，省略运行范围检查。原生执行约束整数及中间值绝对值不超过 1000000、列表长度不超过 64；不能声称输出代码对任意范围输入均保留原执行器的拒绝行为。

## 验证与复现

规范入口为 `scripts/run.ps1`；日常构建不依赖 Python，独立研究验收显式启用 Python。最终 122 个 Zan 源逐文件格式化及检查，开发/发布构建和两版原生自测通过。17 项新检查覆盖词序、槽位绑定、嵌套、歧义、类型拒绝、原子恢复、拷贝隔离、节点/工作预算、程序引用、执行、Python 输出及评测只读性。

最终两版独立验收各 12 项全部通过，无跳过；目录依赖检查 7 项通过，12 个 Python 文件语法通过。独立实现采用自顶向下递归解析，重算课程与三对照全部指标，核对 Python AST 后才执行生成代码；两版分别对 47 个任务跨进程恢复，损坏 checkpoint/request 明确退出 1 且无输出，合法未知/歧义/预算拒绝退出 0。数值三架构梯度最大归一化误差分别为 `1.7819510605377606e-11`、`1.9293087827768864e-11`、`1.6207007148128834e-11`；容量 8 的回放检查为 count=8、duplicates=400、evictions=392、conflictsRejected=1。规则接纳没有数值梯度，不制造新的梯度指标。

环境缺少 Ruff 和 PSScriptAnalyzer，未声称 Python/PowerShell lint 通过；Zan 使用 SDK 格式检查及两版编译诊断。真实验收日志见 [发布版](../build/evidence/runs/requirement-learning-checked/logs/verify-release.log)和[开发版](../build/evidence/runs/requirement-learning-checked/logs/verify-development.log)。

首次运行保留三个问题及修复证据：SDK 编译器变化导致 `-SkipBuild` 预检拒绝，未发请求；评测器直接依赖 Models，后改为 Core 的只读 `RequirementPredictor`，并将与入口类型重名的方法改为 `BuildProgram()`；独立脚本把数值整数 `1.0` 误当非法，修为与原生契约一致，并隔离每个损坏用例的输出以防失败级联。47 题、期望、规则接纳/搜索语义与评分均未改。原始冻结记录不重写，源码和测试的必要修复另记最终身份，首次失败日志随原始运行归档，浏览入口为[首次依赖检查](../build/evidence/runs/requirement-learning/logs/architecture.log)和[首次独立验收失败](../build/evidence/runs/requirement-learning/logs/verify-first-failure.log)。修复前后哈希与结果比较见 [cross-run-verification.json](../build/evidence/runs/requirement-learning-checked/cross-run-verification.json)。

```powershell
# 日常构建与两版原生自测
pwsh -NoProfile -File scripts/run.ps1

# 设置当前进程 AGENT_COACH_API_KEY 后，一次在线课程及独立验收
pwsh -NoProfile -File scripts/run.ps1 -Experiment -RequirementLearning -SkipBuild -IndependentVerify -DebugVerify -Config config/requirement-learning.json -Output build/runs/requirement-learning-next

# 只有课程成功产生 student.json 后才能生成；此步骤不调用教练
build/current/agent.exe requirement-generate build/runs/requirement-learning-next/student.json config/requirement-request.json build/current/generated-requirement.json
```

已有生成输出文件会被拒绝覆盖。已保存[离线配置](../build/evidence/requirement-learning/offline-config.json)、[规则 checkpoint](../build/evidence/requirement-learning/student.json)、[生成示例](../build/evidence/requirement-learning/generated-program.json)、[课程](../build/evidence/requirement-learning/course.json)、[教学请求](../build/evidence/requirement-learning/request.json)、[原始响应](../build/evidence/requirement-learning/response.json)和[HTTP 证据](../build/evidence/requirement-learning/response-meta.json)。将研究命令的 `-Config` 指向离线配置可复现，无需教练或密钥。

归档使用 `scripts/artifacts.ps1`，逐文件校验后才删除展开的实验；保留课程请求响应、三对照、全部失败和构建身份。首次运行保存为 `requirement-learning-initial`，最终运行保存为 `requirement-learning-checked`，压缩包及目录索引位于 `build/archive`。恢复到新的命名目录：

```powershell
pwsh -NoProfile -File scripts/artifacts.ps1 -Action Restore -Name requirement-learning-checked -Run requirement-learning-checked -Output build/runs/requirement-baseline -Apply
```

恢复的 config 指向 evidence 中保存的课程，checkpoint 支持离线生成。完整归档用于研究复验，日常构建继续只保留 `build/current`。

## 风险、回滚与未完成项

新入口与旧数值、词袋学生路径独立；可通过先前归档恢复旧推理 checkpoint，或向新入口加载先前验证的规则 checkpoint。新规则恢复先验证全部内容再发布，失败不部分替换；文件写入没有断电事务保证，恢复推理不等于精确续训。

教练的两个示例只能检查规则在这些数值上的一致性，不能证明英文模式含义正确，也不能证明规则集合不存在未测冲突。解析器会拒绝实际遇到的不同解释，但没有实现课程全域一致性证明。

开放语言理解、从例子发现规则、算法及数据结构选择、自主方法抽象、多语言、按需知识工作集、后台知识净化与版本发布仍未实现，见 [TASKS.md](../TASKS.md)。本轮交付范围是给定类型语法下从完整受控需求组合程序，不把这些未完成能力算作已实现。
