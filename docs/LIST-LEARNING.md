# 有界列表策略学习

## 请求与执行契约

这条路径把七类受控约束转成带类型的需求。子句可换序，重复等义子句幂等。缺失、超限或不支持的子句返回状态 1，冲突返回状态 2，冲突优先。成功返回状态 0。语法层接受 1,536 字节以内的 ASCII 子句，以句点、分号或换行分隔，忽略大小写和多余空白。

```text
Input is an integer list. Preserve the first occurrence of each value.
Keep only nonnegative values. Return the list. At most 128 input items.
Allow 256 workspace bytes. Target a native build.
```

固定值域是 `[-1024, 1023]`。空输入合法，长度须处于请求声明的上限，声明范围为 1 至 2048。执行先验证整个输入，被过滤的值也须在值域内。输出可以是列表或计数，目标可以是 Python 或 Zan。

筛选形式包括 `keep|drop <predicate> values|items` 和 `keep|drop values|items that are <predicate>`。原子谓词有 `positive`、`negative`、`zero`、`nonnegative`、`nonpositive`、`nonzero`、`all`，以及 `greater than zero`、`less than zero`、`at least zero`、`at most zero`。括号可改变 `not`、`and`、`or` 的优先级，递归解析最多 32 层。`drop` 对整个谓词取补集。例如 `drop values that are negative or zero` 和 `keep values that are not nonpositive` 均得到正数筛选。八种符号子集均可表达，包括空集。旧筛选编号 0–3 保留，4 为非正，5 为零，6 为非零，7 为空集。

基础去重子句显式指定 `first` 或 `last`，例如 `retain the last occurrence of each value` 和 `for each value keep last occurrence`。末次模式从右向左扫描，列表按保留位置恢复为从左到右的顺序。计数只累计不同值。末次计划在生成结果中增加 `occurrence: 1`，首次计划沿用旧字段。第 2 至 2048 次出现使用[前缀计数](#按第-n-次出现保留)。

计划还包含返回类型、长度和空间上限、生成目标及算法。扫描比较已遍历的输入，重复可提前中止，额外去重载荷为 0。位图将值域映射为 2048 位，Zan 用 64 个整数，Python 用 256 字节的 `bytearray`。空间预算可声明为 0 至 4096 字节，只计去重结构的数值载荷。输入、输出缓冲及运行时对象另计。末次列表的工作量每对反转位置增加 1，计数没有反转工作。

## 冻结对照

1. 版本 0 的三个长度桶均采用扫描。桶边界由任务声明的最多输入项决定，依次为 ≤16、≤128、≤2048。构建和确认各用每桶两个固定输入，共 12 个。后台在语义上以独立核验顺序为依据。每个桶在两份数据上均有更低工作计数，且语义核验全部通过时，才可选位图。前台只读取该桶对应的一个选择，位图预算不足 256 字节时用扫描。
2. `config/list-learning.json` 固定了 10 个成功请求和 4 个拒绝请求。训练工人只取得稳定策略及训练层的固定探测。评测逐项比较两版的首次计划、执行及生成结果，预期保持全部语义与拒绝结果正确，同时降低这批成功请求的总去重工作计数。对高重复、全过滤、空输入等情况逐项保留成本变化。
3. 工作计数定义为扫描的相等比较次数，以及位图的 64 字初始化加每个通过过滤值的一次成员检查。发布所用成本为这个计数。原生基准另行测量，两版使用同一固定顺序和每题 16 次预热、128 次计时。进程内计时从需求解析到得到执行结果与生成源码，进程计数包含启动、读取配置与 checkpoint、预热、计时循环及报告写入。进程 CPU 时间和峰值工作集来自操作系统报告的子进程计数。此协议不测量整机能耗。
4. 后台线程接收不可变的版本 0 快照。启动后台后，前台用旧快照处理首个请求，验收检查该响应与版本 0 相同并验证两个线程标识不同。前台等待验证结果后再选择发布版本。评测报告保留探测、确认及两版结果，checkpoint 只保存推理策略与版本。要恢复之前行为，选择相应历史 checkpoint。版本切换是本次实验进程内的发布，生成文件是供后续进程加载的快照。

## 复验结果

复验沿用首轮配置，开发和发布构建及原生自测通过，覆盖梯度、固定容量回放及列表策略。独立验收每版 7 项，核对训练和确认数据、版本隔离、跨进程加载与回滚、边界与损坏输入，并实际执行每版 10 份 Python 及 10 份 Zan 生成程序。分层检查 7 项，Python 语法检查 15 个文件，相关 PowerShell 脚本通过 AST 解析。环境缺少独立 Ruff 和 PSScriptAnalyzer 结果。[复验清单](../build/evidence/runs/list-learning-verified/runner.json) · [开发版验收](../build/evidence/runs/list-learning-verified/logs/verify-development.log) · [发布版验收](../build/evidence/runs/list-learning-verified/logs/verify-release.log)

两个版本均正确处理 10 个有效和 4 个拒绝请求。每个版本的推理 checkpoint 为 121 字节。已发布版本的三个桶为扫描、位图、位图。10 题总去重工作量从 36,663 降到 9,087，降幅 75.2%。高重复、全过滤、空输入分别由 207、0、0 增至 272、64、64。前台首个处理结果使用版本 0，独立进程能从两个文件恢复所记录的算法选择。[逐题结果](../build/evidence/runs/list-learning-verified/results.json) · [对照摘要](../build/evidence/runs/list-learning-verified/results-summary.json) · [版本 0](../build/evidence/runs/list-learning-verified/base-student.json) · [版本 1](../build/evidence/runs/list-learning-verified/student.json)

| 复验指标 | 版本 0 | 版本 1 |
|---|---:|---:|
| 计时请求数 | 1,280 | 1,280 |
| 每请求平均耗时 | 36.75 µs | 34.30 µs |
| 进程内吞吐 | 27,210 次/秒 | 29,154 次/秒 |
| 子进程墙钟时间 | 115.68 ms | 101.24 ms |
| 子进程 CPU 时间 | 93.75 ms | 78.13 ms |
| 退出前读到的进程峰值工作集 | 9,515,008 字节 | 9,510,912 字节 |

基准以版本 0 在前、版本 1 在后的顺序各运行一次。进程内测量覆盖 Zan 求解路径和生成文本，生成的 Python 与 Zan 程序另外做语义验收。峰值计数只在进程退出前读到，给出观测时刻之前的峰值。耗时、CPU 与内存的重复性仍需交叉重复测量。[版本 0 基准](../build/evidence/runs/list-learning-verified/benchmark-baseline.json) · [版本 1 基准](../build/evidence/runs/list-learning-verified/benchmark-learned.json)

## 首轮记录

首轮的两版原生自测、独立语义校验和生成程序执行均已通过。结束时发现共享 SDK 编译器哈希发生变化，本次运行按完整性约束记为失败。冻结输入、原始结果、基准和日志已保留。[首轮清单](../build/evidence/runs/list-learning/runner.json) · [首轮摘要](../build/evidence/runs/list-learning/results-summary.json) · [校验归档](../build/archive/list-learning.zip)

## 主动选样与延迟位图

Schema 2 比较三个冻结版本。版本 0 全扫描，版本 1 使用首轮发布的 `[0, 1, 1]` 固定策略，版本 2 由后台确认后发布。每个长度桶先在全异输入上测三种候选，选出工作量最低的两个。随后给三个可选输入形态计算精确工作量差值，实际测量差值最大的一条。固定对照在同一预算内使用全异探测。两组各用每桶一个初始输入、一个追加输入及两条独立确认输入。评测输入只在前台求解和基准中使用。

延迟位图先记录第一个通过过滤的值，遇到第二个不同值才分配 256 字节位图。若没有分配，有 `m` 个通过过滤的值时工作量为 `max(0, m-1)`；分配后的总工作量为 `m+65`，含初始化、比较和位图检查。最坏空间预算仍须达到 256 字节。三个桶都选到单值重复探测，评分依次为 `[40, 65, 51]`、`[1, 65, 1]`、`[1, 65, 1]`。中、大桶的确认集成本各减少 64，最终发布 `[0, 2, 2]`。前台用版本 1 处理首个请求，后台通过后才使用版本 2。

| 冻结评测指标 | 全扫描 | 固定策略 | 主动选样 |
|---|---:|---:|---:|
| 有效请求 | 12/12 | 12/12 | 12/12 |
| 拒绝请求 | 3/3 | 3/3 | 3/3 |
| 总去重工作量 | 49,758 | 14,435 | 14,181 |
| 进程内平均请求耗时 | 29.51 µs | 29.55 µs | 28.85 µs |
| 进程内吞吐 | 33,892 次/秒 | 33,838 次/秒 | 34,663 次/秒 |

相对固定策略，工作量减 254（1.76%）。两条单值重复、一条全过滤和一条空输入各少 64 或 65 个工作单位，实际分配位图的四条请求各多 1 个。三版按固定顺序各计时 1,536 次。进程 CPU 时间分别为 78.125、62.5、62.5 ms。进程峰值工作集只在退出前观测，分别为 9,592,832、9,502,720、9,515,008 字节。这些单次数据用于记录观测值，完整峰值、稳定的耗时差异和能耗仍待测量。[三版对照](../build/evidence/runs/list-learning-active/results-summary.json) · [全扫描基准](../build/evidence/runs/list-learning-active/benchmark-baseline.json) · [固定策略基准](../build/evidence/runs/list-learning-active/benchmark-fixed.json) · [主动选样基准](../build/evidence/runs/list-learning-active/benchmark-learned.json)

开发版与发布版均通过原生自测及 5 项主动选样独立验收，每版实际执行 18 份 Python 和 18 份 Zan 导出程序。两个新版二进制运行旧列表归档的 7 项回归也全部通过。分层检查 7 项及 Python 语法检查 16 个文件通过。推理 checkpoint 均为 121 字节。需恢复版本 1 时，将 `list-solve` 的 checkpoint 参数换为 `fixed-student.json`，该路径已经跨进程验收。[运行清单](../build/evidence/runs/list-learning-active/runner.json) · [开发版旧版回归](../build/evidence/runs/list-learning-active/logs/legacy-development.log) · [发布版旧版回归](../build/evidence/runs/list-learning-active/logs/legacy-release.log) · [版本 0](../build/evidence/runs/list-learning-active/base-student.json) · [版本 1](../build/evidence/runs/list-learning-active/fixed-student.json) · [版本 2](../build/evidence/runs/list-learning-active/student.json)

```powershell
pwsh -NoProfile -File scripts/run.ps1 -Experiment -ListLearning -Config config/list-learning-active.json -SkipBuild -IndependentVerify -DebugVerify -Output build/runs/list-learning-active
```

## 组合语义验收

`config/list-semantics.json` 在实现前冻结 7 条旧需求和 44 条新需求。独立核验按每个值在输入中的出现位置计算期望顺序，再核对计划、工作计数、空间载荷及生成程序。以下冻结请求保留每个正数的末次出现，结果为 `[3, 2, 1]`。冻结集还验证了同一输入下首次出现的结果 `[3, 1, 2]`，以及等义筛选 `keep values that are (positive or zero) and not zero` 产生的相同末次计划。

```json
{
  "text": "Give list; drop values that are negative or zero. For each value keep the last occurrence; generate Zan; input is an integer list. At most 129 items; workspace at most 256 bytes.",
  "values": [3, -2, 1, 0, 2, -1, 3, -2, 0, 2, -3, 1, -1]
}
```

最终验收对版本 0、1、2 分别执行全部 51 条冻结需求。开发版和发布版均有 75 个新需求与快照组合正确求解、57 个按预期拒绝，21 个旧需求与快照组合的完整响应与改造前相同。每版执行 39 份 Python 导出。发布版另编译执行 36 份 Zan 导出，开发版核对 Zan 源码结构。两版各通过 10 项历史回归，覆盖跨进程恢复、回滚和损坏快照拒绝。[冻结配置](../config/list-semantics.json) · [发布逐题结果](../build/evidence/runs/list-semantics/verified-release.json) · [开发逐题结果](../build/evidence/runs/list-semantics/verified-development.json) · [回归清单](../build/evidence/runs/list-semantics/cross-run-verification.json)

仅用句号分隔的对照固定了其余子句。`keep only positive values`、`keep values that are not nonpositive` 和 `drop values that are negative or zero` 在新版归为同一计划，返回 `[3, 1, 2]`。把最后一条的 `negative` 改为 `positive` 得到 `[-2, -1, -3]`。将正数的去重改为保留末次得到 `[3, 2, 1]`。旧版仅接受其中的原始请求。畸形比较 `at least most zero` 由新版拒绝。[句号对照](../build/evidence/runs/list-semantics/verified-release.json)

项目两版均通过 SDK 格式检查、构建和原生自测，使用已知 SDK ARC Guard 问题的兼容开关 `-DisableArcGuard`。复验前一次构建的两版原生自测通过，但编译器在运行期间变化，完整性检查判为失败。最终复验工具哈希一致，归档保留了失败证据及旧版程序。恢复算法选择可直接换旧 checkpoint，恢复旧语法行为可从归档取出 `baseline.exe`，并为该程序使用旧请求格式。[最终构建清单](../build/evidence/runs/list-semantics/final-runner.json) · [构建失败记录](../build/evidence/runs/list-semantics/tool-drift/runner.json) · [校验归档](../build/archive/list-semantics.zip)

同义归约与行为差异的验证范围是显式的列表约束。开放需求分解、任意比较阈值和新算法构造仍列在研究台账。本轮侧重语义及生成行为，以上计时表属于历史策略实验。[研究台账](../TASKS.md)

## 按出现频次构造列表程序

`list-solve` 的全表频次（`Whole`）接受 `keep values that occur` 或 `keep items that appear`，后接 `exactly`、`at least` 或 `at most` 和次数。次数支持 `once`、`twice`、`1 time` 和 `2 times` 至 `2048 times`。频次按原输入中相等整数的总次数计算，输出每个合格的值一次。频次请求可省略符号筛选和保留位置，默认全值和首次，仍需声明输入、输出、长度、空间和目标。显式符号筛选与频次取交集。等义的频次子句可重复，不同区间报告冲突。

```json
{
  "text": "Input is an integer list. Keep values that occur exactly once. Return the list. At most 16 input items. Allow 0 workspace bytes. Use Python.",
  "values": [2, 2, 3]
}
```

计划将次数区间、保留位置和输出类型绑定到计数及条件输出。`algorithm: 3` 的 `frequency` 记录区间、计数饱和点及存储方式。上界低于声明长度时，饱和点取上界加一，否则取下界。逐项计数只为指定位置上的代表值累计后续位置，附加计数载荷为 0 字节。预算至少 2048 字节、饱和点不超过 255，且按声明长度估算字节表的最坏工作计数更低时，使用字节表先累计再按选择的顺序输出。计划只读取声明，不读取执行样例。扫描按相等比较计数，字节表按初始化字节数和两轮通过符号筛选的访问计数，末次列表另计反转交换。工作计数用于选型和对照，实际耗时需单独测量。

两版各对 121 个有效输入与独立频次 oracle 一致，另有 5 个冻结规格和 9 个边界请求按预期拒绝。旧程序对 21 个频次请求文本均返回拒绝。两版各运行 8 份 Python 导出，发布版还实际编译运行 7 份 Zan 导出，开发版核对 Zan 源码结构。旧语义用三个历史快照复验，每版的 163 条请求与上轮记录一致。首次兼容验收用了要求旧程序拒绝组合语义的历史对照脚本，判定失败后按上轮实际响应复验。两次记录均保留。[发布逐题结果](../build/evidence/runs/list-frequency/results.json) · [开发逐题结果](../build/evidence/runs/list-frequency/diagnostics.json) · [兼容清单](../build/evidence/runs/list-frequency/cross-run-verification.json) · [校验归档](../build/archive/list-frequency.zip)

该轮实现的是有界全表频次计划构造。计数实现及选型规则由代码定义，尚待验证从新行为规格构造新实现并保存可迁移方法。频次功能沿用旧 checkpoint。若需恢复旧程序行为，可从归档恢复 `baseline.exe` 并沿用旧请求格式。

## 按第 N 次出现保留

`Prefix` 从输入开头数到当前位置（含当前位置），只在某个值的次数等于 N 时选中该位置。每个通过符号筛选且达到 N 次的值最多输出一次，列表按各值第 N 次出现的原始位置从左到右排列。该值之后再次出现也会保留已经选中的位置。计数输出返回选中的值个数，响应的 `execution.items` 为 `[]`。`Whole` 则按完整输入中的总次数筛选，再按首次或末次位置保序。同一输入 `[8, 4, 4, 8, 8]` 按第二次出现预期得到 `[4, 8]`，按全表恰好两次预期得到 `[4]`。[冻结配置](../config/list-occurrence.json) · [独立位置 oracle 与对照](../tests/test_list_occurrence.py)

保留动词支持 `keep`、`retain`、`preserve`。句式包括 `keep the second occurrence of each value`、`for each value retain its 2nd occurrence`、`preserve each value at its third occurrence`。序数词支持 `first`、`second`、`third`、`last`。数字序数支持 `1st` 至 `2048th`，第四次起用 `4th` 等数字写法，末两位为 11、12、13 时用 `th`。`first` 与 `1st` 使用既有首次路径，`last` 使用既有末次路径，第 2 至 2048 次使用 `Prefix`。等义子句可重复，不同序数或首末次混用返回状态 2。第 N 次（N ≥ 2）和任一合法 `Whole` 频次子句同传也返回状态 2，`detail` 为 `Conflicting clauses for count scope`，即使次数相同。第 0 次、超过 2048 的序数、错误后缀（如 `11st`）及其他未支持词形返回状态 1。[子句解析器](../src/Models/ListRequirementParser.zan) · [冻结配置](../config/list-occurrence.json)

文本请求使用 `text` 和 `values` 两个字段。第 N 次（N ≥ 2）子句可省略符号筛选，默认保留所有符号。仍需声明输入、输出、长度、空间和目标。有效请求中 N 大于声明长度，或实际输入没有任何值达到 N 次时，列表为空，计数为 0。

```json
{
  "text": "Input is an integer list. Keep the second occurrence of each value. Return the list. At most 16 input items. Allow 0 workspace bytes. Use Python.",
  "values": [8, 4, 4, 8, 8]
}
```

该示例的预期响应中，`plan.algorithm` 为 `3`，`plan.frequency` 如下。

```json
{"minimum":2,"maximum":2,"saturation":3,"counter":"scan","scope":"prefix"}
```

`scope` 由响应序列化写入 `plan.frequency.scope`。`Prefix` 使用小写值 `"prefix"`，`Whole` 沿用省略该字段的格式。次数 N 编码为 `minimum` 和 `maximum`，`occurrence: 1` 仍表示末次路径。[次数契约](../src/Core/ListFrequency.zan) · [响应字段](../src/Infrastructure/ListLearningFile.zan)

计数沿用整数值域 `[-1024, 1023]`、声明长度 1 至 2048 项、计数工作空间预算 0 至 4096 字节。前缀扫描从 1 开始，向左回扫此前的位置以累计相等值，达到饱和点即可停止，附加计数载荷为 0 字节。字节表按值索引，遇到通过符号筛选的项就更新其计数，再检查是否达到 N。设 `M = maxItems`，`N < M` 时饱和点为 `N + 1`，其余为 N。只有 `N ≤ M`、预算至少 2048 字节、饱和点至多 255，且 `M × (M−1) / 2 > 2048 + M`，才选择字节表，其余使用扫描。预算足够时，`M = 65` 仍用扫描，满足其他条件的 `M = 66` 可用字节表。`N = 255` 且 `M > N` 时饱和点为 256，使用扫描。表载荷固定 2048 字节，工作计数为初始化的 2048 加每个通过筛选项的一次访问。扫描只计相等比较。预算只约束计数载荷。输入、输出缓冲和运行时对象另计，工作计数与实际耗时及进程内存分别衡量。[计数选型](../src/Core/ListFrequency.zan) · [原生执行](../src/Core/ListProgram.zan) · [边界夹具](../config/list-occurrence.json)

解析、计数及选型仍由手写的带类型原语实现。原生执行与 Python、Zan 导出共用同一计划。`list-solve` 沿用既有列表 checkpoint，默认根据请求声明构造计数计划。前缀计数可通过下文的方法快照指定版本。自动从行为规格归纳新计数实现及跨任务迁移仍待研究。[独立验证器](../tests/test_list_occurrence.py) · [研究台账](../TASKS.md)

独立验收中，最终开发版和发布版各通过 14 条有效冻结请求、29 条留出请求和 2 条同输入的计数语义对照。6 条冻结规格按预期拒绝，实际输入超过 2048 项时命令报错。上一版对 20 条冻结序次请求均返回状态 1。最终两版各执行 12 份 Python 导出。首轮发布候选的 5 份 Zan 导出已实际编译运行，最终发布版生成的 5 份源码与其逐字节一致。最终发布版的重复 Zan 编译在共享闸排队时终止，执行证据对应首轮候选。两版各重放 135 条旧频次请求和 163 条旧列表请求，返回码、计划、结果、工作计数和生成源码均与历史记录一致。[开发逐题结果](../build/evidence/runs/list-occurrence/diagnostics.json) · [发布逐题结果](../build/evidence/runs/list-occurrence/results.json) · [Zan 执行与源码对照](../build/evidence/runs/list-occurrence/results-summary.json) · [兼容验收](../build/evidence/runs/list-occurrence/cross-run-verification.json)

最终两版通过 SDK 格式检查、构建、原生自测和产物完整性检查。开发版沿用已知 ARC Guard 问题的 `-DisableArcGuard`。此前四轮均通过两版自测，因 SDK 编译器或格式化器的哈希发生变化，构建完整性检查失败。归档保留四轮记录、相关源码、固定输入和上一版 `baseline.exe`。[最终构建清单](../build/evidence/runs/list-occurrence/runner.json) · [校验归档](../build/archive/list-occurrence.zip)

恢复上一版请求行为时，用 `scripts/artifacts.ps1 -Action Restore -Name list-occurrence -Run list-occurrence -Output build/runs/list-occurrence-rollback -Apply` 解出 `baseline.exe` 和原 checkpoint，再使用该版本支持的请求。当前计数计划根据请求构造，切换 checkpoint 只会还原基础去重策略。

## 结构化前缀计数区间

`list-solve` 也接受包含 `requirement` 和 `values` 的 JSON。`requirement.frequency` 指定 `scope` 为 `prefix`，并给出包含两端的序次区间。计数包含当前位置，输出按选中位置从左到右排列，同一个值可以输出多次。

```json
{
  "requirement": {
    "filter": 0,
    "output": 0,
    "target": 0,
    "maxItems": 66,
    "workspaceBytes": 2048,
    "frequency": {"scope": "prefix", "minimum": 2, "maximum": 3}
  },
  "values": [8, 4, 4, 8, 8, 4, 8, 4]
}
```

示例返回 `[4, 8, 8, 4]`。`filter` 沿用响应中的 0 至 7 编码，0 表示保留所有符号。`output` 为 0 时返回列表，为 1 时累计命中位置数。`target` 为 0 时生成 Python，为 1 时生成 Zan。须满足 `1 ≤ minimum ≤ maximum ≤ 2048`。`maxItems` 为 1 至 2048，`workspaceBytes` 为 0 至 4096。格式错误、区间倒置、超长或越界输入及同时填写 `requirement` 与 `text` 都会使 CLI 报错。结构化规格沿用现有求解命令和 checkpoint。

可在 `requirement` 中加入 `"valueRange": {"minimum": 4, "maximum": 7}`。两个端点都包含在内，必须是 `[-1024, 1023]` 内的整数且下界不大于上界。区间与 `filter` 同时生效，原始输入仍须满足完整值域和长度限制。原生执行和生成源码应用同样的筛选条件。使用范围时，响应的 `plan.valueRange` 回显端点。[多阶段用法](REQUIREMENT-METHOD-LEARNING.md#多阶段任务图)

上界小于 `maxItems` 时，计数饱和于上界加一，确保第四次及之后的出现落在示例区间外。其余情况可在下界饱和，因为声明长度内的计数到不了上界之外。扫描和字节表使用同一计数区间及按位置输出的逻辑。两版各通过 28 条结构化请求、6 条新增拒绝用例及 52 条上一版响应对照。两版各执行 17 份 Python 导出，发布版还编译执行 8 份 Zan 导出。[发布版报告](../build/evidence/runs/list-prefix-interval/results.json) · [开发版报告](../build/evidence/runs/list-prefix-interval/diagnostics.json) · [兼容验收清单](../build/evidence/runs/list-prefix-interval/cross-run-verification.json)

恢复上一版单序次行为时，从 `list-occurrence` 归档恢复该轮的 `agent.exe` 和 `student.json`，使用文本请求。[上一版归档](../build/archive/list-occurrence.zip)

## 发布和回滚前缀计数方法

`list-method-publish` 用固定输入和独立的逐位置计数验证指定方法，覆盖交错顺序、符号筛选、计数输出、工作空间和字节计数上限。候选通过后才发布新文件。扫描和自适应快照的 `schemaVersion` 为 `1`，`architecture` 为 `bounded-list-prefix-method-v1`。`version` 为 `1` 时始终扫描，为 `2` 时按请求预算、长度和饱和点选择扫描或字节表。两种快照仅保存方法版本，输入、序次区间和目标语言由每次请求给出。

```powershell
& build/current/agent.exe list-method-publish scan scan.json
& build/current/agent.exe list-method-publish adaptive adaptive.json
& build/current/agent.exe list-solve build/evidence/runs/list-learning-verified/student.json request.json first.json scan.json
& build/current/agent.exe list-solve build/evidence/runs/list-learning-verified/student.json request.json second.json adaptive.json
& build/current/agent.exe list-solve build/evidence/runs/list-learning-verified/student.json request.json rollback.json scan.json
```

`request.json` 可以使用上节的结构化区间，也可以使用第 N 次出现（N ≥ 2）的文本请求。带方法快照的成功响应通过 `methodVersion` 报告选中的版本，`version` 继续报告列表策略 checkpoint 的版本。对同一输入切回 `scan.json` 会恢复扫描计划和完整响应。损坏或不支持的快照、把方法用于全表频次或基础去重，以及尝试覆盖已有版本都会显式报错。发布目录所在卷须支持硬链接，以便一次性公开完整文件。断电后的目录项持久性尚未验证。[扫描快照](../build/evidence/runs/list-prefix-method/scan.json) · [自适应快照](../build/evidence/runs/list-prefix-method/adaptive.json)

开发版和发布版均通过 SDK 格式检查、构建和原生自测。两版各通过 3 项独立跨进程测试，覆盖发布与重载、按路径回滚、低预算回退、损坏快照和非前缀请求拒绝，以及同路径竞争只有一个发布成功。本轮实际执行了生成的 Python，并核对了生成的 Zan 源码。Zan 导出的实际编译运行证据见上一轮区间验收。[构建清单](../build/evidence/runs/list-prefix-method/runner.json) · [开发版测试](../build/evidence/runs/list-prefix-method/verify-development.log) · [发布版测试](../build/evidence/runs/list-prefix-method/verify-release.log)

两版各在默认路径重放 86 条上一轮请求，包括 20 条冻结请求、29 条留出请求、2 条语义对照、28 条结构化请求和 7 条无效输入。返回码和完整响应均一致，含生成源码和工作计数。[兼容验收](../build/evidence/runs/list-prefix-method/cross-run-verification.json)

## 从前缀区间推导计数布局

`list-method-induce SPEC OUTPUT` 读取上文 `requirement` 对象本身。`SPEC` 文件只含规格字段，无需输入列表或期望结果。以可区分命中区间的饱和点 `C` 为界，求满足 `2^bits > C` 的最小位宽。2048 个整数槽连续存放在字节数组中，固定计数载荷为 `256 × bits` 字节。当前规格可推导 1 至 12 位。例如 `maxItems: 66`、区间 `[2, 3]` 得到饱和点 4 和 3 位布局，768 字节预算即可容纳。

发布要求区间下界在声明长度内、预算容纳计数表，且扫描比较上界 `maxItems × (maxItems − 1) / 2` 大于计数表字节数加声明长度。此工作估算用于选型，实际耗时需另行测量。发布器用独立逐位置计数核对顺序、命中数、相邻槽、饱和及预算回退，通过后按已有的硬链接流程写入新路径。

```powershell
& build/current/agent.exe list-method-induce spec.json induced.json
& build/current/agent.exe list-solve build/evidence/runs/list-learning-verified/student.json request.json induced-result.json induced.json
```

3 位方法的快照为 `{"schemaVersion":2,"architecture":"bounded-list-prefix-method-v1","version":3,"counterBits":3}`。`list-solve` 保持快照位宽，用新请求的区间和长度重新计算饱和点并检查预算及工作上界，条件不满足时回落扫描。选中压缩表时，`plan.frequency` 含 `counter: "packed-table"` 和 `counterBits`。8 位复用 `byte-table`，回落时输出 `scan`。成功响应带 `methodVersion: 3`。回滚时传入已有扫描版或自适应版快照路径。

归纳范围是固定整数域上的计数状态表示，位访问、源代码生成原语和验收规则由项目实现。快照只保存布局所需的类型与位宽。[独立验收入口](../tests/test_list_prefix_induction.py)

发布版从 768 字节预算和 `[2, 3]` 区间推导出 3 位快照。另一进程加载该快照，对 `[8, 4, 4, 8, 8, 4, 8, 4]` 输出 `[4, 8, 8, 4]`，计数表为 768 字节，工作计数为 776。[输入规格](../build/evidence/runs/list-prefix-induction/spec.json) · [已发布快照](../build/evidence/runs/list-prefix-induction/induced.json) · [求解请求](../build/evidence/runs/list-prefix-induction/example-request.json) · [求解响应](../build/evidence/runs/list-prefix-induction/example-response.json)

开发和发布构建、格式检查及原生自测通过。两版各通过 5 项归纳测试和 3 项旧快照测试，覆盖新规格重用、扫描回退、回滚、损坏快照及覆盖拒绝。两版各执行 7 份 Python 导出，发布版编译运行 2 份 Zan 导出，覆盖 3 位和跨三个字节的 11 位布局。开发版沿用 `-DisableArcGuard`。两版各重放 86 条默认路径的历史请求，扫描与自适应快照也分别与上次保存的完整响应一致。[构建清单](../build/evidence/runs/list-prefix-induction/runner.json) · [开发版归纳验收](../build/evidence/runs/list-prefix-induction/test_list_prefix_induction-development.log) · [发布版归纳验收](../build/evidence/runs/list-prefix-induction/test_list_prefix_induction-release.log) · [历史兼容](../build/evidence/runs/list-prefix-induction/cross-run-verification.json)

首次构建因 SDK 编译器缺失中止，恢复后一次编译以 `0xC0000005` 退出。SDK 更新后最小对照与完整验收均通过。[缺失记录](../build/evidence/runs/list-prefix-induction/build-development-compiler-missing.log) · [异常退出记录](../build/evidence/runs/list-prefix-induction/build-development-compiler-crash.log)

## 前缀计数重复基准

`list-prefix-benchmark REQUEST METHOD ROUNDS OUTPUT` 使用结构化求解请求和已发布的方法快照。每个子进程构造一次计划，预热 `min(16, ROUNDS)` 次，再计时 1 至 4096 次原生 `ListProgram.Run`。计时包含输入校验、计数表分配和结果构造。准备计划、读取文件及写报告在计时区间之外。报告包含实际选中的计数布局、计数载荷、工作计数、批次耗时和结果计数校验值。字节表或压缩快照因请求约束回退时，报告标识为 `scan`。

现有选型根据声明长度估算扫描的最坏比较数，因此预期长输入更有利于计数表，短输入和高重复输入可能更有利于扫描。对照实验固定同一份请求，逐个启动不同方法的子进程。每个用例用完三种方法的六种运行顺序，再按相反的顺序表重复一次。所有样本与同轮耗时比均保留，比较时按实际选中的算法识别回退。实验预算固定，结果用于核查旧规则。

在 Windows 10、Intel Core i9-14900HX 上，发布版完成了 10 个固定用例，合计 360 个计时批次。每批核对独立位置判定的输出、命中数、工作计数和实际计数布局。下表为批次耗时除以请求数后取中位数，单位为 µs/次。

| 输入 | 扫描 | 字节表 | 压缩表 |
| --- | ---: | ---: | ---: |
| 实际 10 项，声明上限 2048 | 2.42 | 2.65 | 2.58 |
| 66 项循环分布 | 10.02 | 9.05 | 9.02 |
| 66 项全相同 | 10.15 | 10.33 | 10.00 |
| 1024 项混合分布 | 398.21 | 118.14 | 122.82 |
| 1155 项，11 位计数 | 611.69 | 回退扫描 | 129.75 |

实际 10 项时，扫描在 12 次配对中均更快，说明声明上限会高估这类请求的扫描成本。66 项全相同时，扫描只做了 375 次比较，各方法的配对耗时比跨过 1。1024 项混合输入中，扫描耗时相对字节表和压缩表的配对中位比分别为 3.40 和 3.29。11 位用例中，自适应版因饱和点超出字节容量回退扫描，显式加载压缩快照可使用 2816 字节计数表。扫描相对压缩表的配对中位比为 4.65。[完整样本与配对比值](../build/evidence/runs/list-prefix-benchmark/results.json)

66 项循环输入的计数载荷分别为 0、2048、768 字节。另起子进程各观测 3 次，三种方法的进程峰值工作集中位数均约为 9.1 MiB，观测区间重叠。Windows 采样读到的是每个采样时刻的工作集高水位，可能遗漏退出前最后一段。本轮未测能耗，也未修改求解选型规则。

```powershell
pwsh -NoProfile -File scripts/run.ps1 -DisableArcGuard
python -I -B scripts/benchmark_list_prefix.py --exe build/current/agent.exe --run list-prefix-benchmark-repeat
```

复现时指定新实验名。成功后将带输入、快照、可执行文件哈希和全部样本的报告保存在 `build/evidence/runs/<run>/results.json`。子进程临时文件在成功后清理，失败时保留用于复查。[实验脚本](../scripts/benchmark_list_prefix.py)

两版均通过构建、原生自测、各 8 项前缀快照与归纳验收，并重放 86 条历史请求，返回码和完整响应均一致。分层检查也通过。[构建清单](../build/evidence/runs/list-prefix-benchmark/runner.json) · [历史兼容](../build/evidence/runs/list-prefix-benchmark/compatibility.json)

## 按实际长度选择前缀计数布局

`list-method-induce SPEC OUTPUT --actual-length` 发布 `schemaVersion: 3`、`version: 4` 的快照。架构字段与 `counterBits` 沿用 v3。种子规格仍须在声明长度下容纳计数表并满足工作上界。加载 v4 后，求解与基准使用实际输入长度 `n` 检查区间下界是否可达，以及 `n × (n − 1) / 2 > 计数表字节数 + n` 是否成立。饱和点继续按声明长度计算，计数表仍须满足位宽与预算约束。导出固定使用计划选中的布局，接受声明范围内任意合法长度。

```powershell
& build/current/agent.exe list-method-induce spec.json actual-method.json --actual-length
& build/current/agent.exe list-solve build/evidence/runs/list-learning-verified/student.json request.json actual-result.json actual-method.json
& build/current/agent.exe list-solve build/evidence/runs/list-learning-verified/student.json request.json rollback-result.json induced.json
```

`induced.json` 为此前保存的 v3 快照。v4 通过显式路径启用，成功响应含 `methodVersion: 4`。省略方法路径使用原有默认策略。

发布版在同一台 Windows 10、Intel Core i9-14900HX 机器上运行 16 个独立留出用例。每个用例用两种启动顺序交替完成 12 对 v3/v4 测量，共 384 个计时批次。每批均通过独立位置语义、工作计数和预先固定的布局校验。7 个用例由表回退扫描，另外 9 个用例选中相同布局。下表耗时比是每对 `v4 / v3` 的中位数，小于 1 表示 v4 更快。

| 留出输入 | 计数载荷变化（字节） | 配对中位耗时比 | v4 更快的配对 |
| --- | ---: | ---: | ---: |
| 5 项，2 位 | 512 → 0 | 0.957 | 9/12 |
| 17 项，4 位，负数计数 | 1024 → 0 | 0.946 | 11/12 |
| 23 项，8 位 | 2048 → 0 | 0.972 | 9/12 |
| 137、193、269 项 | 各自保持 | 1.005–1.015 | 3–6/12 |
| 64 项，8 位临界用例 | 2048 → 0 | 1.089 | 0/12 |
| 76 项全相同，未达到第 77 次 | 2048 → 0 | 1.173 | 2/12 |

三个最短用例的配对耗时比区间均跨过 1。临界用例说明减少计数载荷有时会增加运行耗时。实验覆盖同机 `ListProgram.Run` 批次，计数载荷为固定表字节数。耗时包含每次运行的输入校验和结果构造，计划、进程启动和文件读写在计时区间之外。[输入、快照与全量配对数据](../build/evidence/runs/list-prefix-actual-heldout/results.json)

```powershell
python -I -B scripts/benchmark_list_prefix_actual.py --exe build/current/agent.exe --run list-prefix-actual-repeat --checkpoint build/evidence/runs/list-learning-active/student.json
```

两版各通过 9 项前缀快照与归纳测试，各重放 86 条历史请求，并逐项核对扫描、自适应和 v3 快照的历史完整响应。新版扫描和压缩表导出均实际运行 Python，发布版另经共享构建闸编译运行两份 Zan 导出，输入覆盖空数组和声明上限。分层检查及两版原生自测通过。[构建清单](../build/evidence/runs/list-prefix-actual-verification/runner.json) · [兼容验收](../build/evidence/runs/list-prefix-actual-verification/compatibility.json) · [Zan 导出验收](../build/evidence/runs/list-prefix-actual-verification/induction-zan-release.log)

## 前缀扫描复用相邻计数

`list-method-induce SPEC OUTPUT --reuse-adjacent` 发布 `schemaVersion: 4`、`version: 5` 的快照。v5 沿用 v4 的位宽推导和布局选择。选中扫描时，输入校验完成后，若实际长度小于区间下界，直接返回空列表或 0，`work` 为 0。否则，相邻两个原始输入值相同时，当前累计次数等于上一位置的次数加一，再按声明规格的饱和点截断。相邻异值从更早的位置继续回扫。相等值一定同样通过或不通过筛选，因此筛选不会让复用读到其他值的计数。

扫描的 `work` 记录实际执行的相等比较，复用一次记一次。固定计数表载荷为 0，执行额外使用一个整数保存上一位置的计数。字节表和压缩表仍走原有执行路径。Python 和 Zan 导出在每次调用时检查实际长度，因此用不可达输入生成的程序也可以接受更长的合法输入。

```powershell
& build/current/agent.exe list-method-induce spec.json adjacent-method.json --reuse-adjacent
& build/current/agent.exe list-solve build/evidence/runs/list-learning-active/student.json request.json adjacent-result.json adjacent-method.json
& build/current/agent.exe list-solve build/evidence/runs/list-learning-active/student.json request.json rollback-result.json actual-method.json
```

第三条命令加载此前发布的 v4 快照。成功启用 v5 的响应含 `methodVersion: 5`，`plan.frequency.counter` 仍表示实际选择的扫描或表布局。

在 Windows 10、Intel Core i9-14900HX 上，发布版用同一可执行文件跑了 11 个独立用例。每个用例两种顺序交替测量 12 对，共 264 个计时批次。每批通过独立位置判定、实际工作计数和预定布局校验。耗时比为同一对 `v5 / v4` 的中位数。计时覆盖原生执行及其输入校验和结果构造。

| 留出输入 | v4 → v5 相等比较次数 | 配对中位耗时比 | v5 更快的配对 |
| --- | ---: | ---: | ---: |
| 289 项全相同，预算不足 | 30,140 → 288 | 0.483 | 12/12 |
| 301 项全相同，快照位宽不足 | 22,359 → 300 | 0.543 | 12/12 |
| 289 项分段重复 | 38,915 → 1,096 | 0.484 | 12/12 |
| 91 项，最低序次为 92 | 4,095 → 0 | 0.140 | 12/12 |
| 289 项交错 | 41,511 → 41,511 | 0.981 | 11/12 |
| 289 项全异 | 41,616 → 41,616 | 0.989 | 7/12 |

交错、全异和两种表的配对耗时比区间均跨过 1。v5 的选型仍按实际长度估算，临界输入的布局选择与 v4 相同。[完整样本](../build/evidence/runs/list-prefix-adjacent-v5/results.json) · [原始报告和日志归档](../build/archive/list-prefix-adjacent-v5.zip)

```powershell
python -I -B scripts/benchmark_list_prefix_adjacent.py --exe build/current/agent.exe --run list-prefix-adjacent-repeat
```

两版通过构建、原生自测、分层检查和各 10 项快照与归纳测试。每版重放 86 条历史请求、3 种旧快照的完整响应和 16 份 v4 的执行报告。新版两种输出形式均实际执行 Python，发布版经共享构建闸编译运行两份 Zan 导出。[构建清单](../build/evidence/runs/list-prefix-adjacent-verification/runner.json) · [兼容验收](../build/evidence/runs/list-prefix-adjacent-verification/compatibility.json) · [Zan 导出验收](../build/evidence/runs/list-prefix-adjacent-verification/induction-zan-release.log)

## 运行与恢复

```powershell
pwsh -NoProfile -File scripts/run.ps1 -DisableArcGuard
pwsh -NoProfile -File scripts/run.ps1 -DisableArcGuard -Experiment -ListLearning -SkipBuild -IndependentVerify -DebugVerify -Output build/runs/list-learning
```

两条命令使用相同的 ARC Guard 设置，以匹配构建清单。使用已修复的 SDK 时，两条命令均可省略兼容开关。

请求文件包含两个字段 `text` 和 `values`，分别为上述格式的需求及整数数组。对同一请求使用 `student.json` 读取已发布策略，或改用 `base-student.json` 恢复版本 0 的选择。输出文件须为新文件。非法 JSON、checkpoint、词法或输入边界会显式报错。语义拒绝返回带原因的结果，`plan` 和 `execution` 均为空，`source` 为空字符串。

```powershell
& build/current/agent.exe list-solve build/evidence/runs/list-learning-verified/student.json request.json solution.json
```
