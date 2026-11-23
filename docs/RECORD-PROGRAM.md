# 有类型的记录筛选与分组汇总

`record-solve REQUEST OUTPUT` 读取 JSON 请求，构造并执行记录程序，同时导出 Python `solve(rows)` 和可重新绑定的有类型方法。程序构造使用文本和字段声明，字段和字面量在构造时校验。输出文件须为新路径。

## 从需求构造

```json
{
  "schemaVersion": 1,
  "schema": [
    {"name": "desk", "type": "integer"},
    {"name": "actual", "type": "integer"},
    {"name": "target", "type": "integer"},
    {"name": "active", "type": "boolean"}
  ],
  "rows": [{"desk": 2, "actual": 11, "target": 4, "active": true}],
  "text": "Keep records where actual >= target and (active is true or actual is above 15). Group by desk. Return count and sum actual per group."
}
```

- `Group by EXPR` 指定分组键。`Return count`、`Return sum EXPR` 或用 `and` 连接这两项，指定每组输出，可带 `per group`。分组和求和表达式须返回整数，可以由整数字段、常量和受支持的整数运算组成。例如 `Group by desk * 10 + shift. Return count and sum (actual - target) per group.`。通过筛选的每条记录分别计算键和求和值，相同计算键进入同一组。构造时还会检查单行求和值的绝对值上界乘以 2048 是否能放入有符号 64 位整数。输出的键和总和以精确 JSON 整数写出，读取端需要支持有符号 64 位整数。
- `Keep records where` 或 `Select records where` 可指定一个谓词。操作数可由字段、整数或 `true`、`false` 构成。整数表达式支持 `+`、`-`、`*`、`/`、`%`，例如 `actual - target >= 5` 和 `actual % 5 == 0`。减号也可用于负整数字面量。`/` 表示向下取整的整数除法，`%` 与它满足 `a = (a / b) * b + a % b`，非零余数和除数同号。例如 `-7 / 3` 得到 `-3`，`-7 % 3` 得到 `2`。导出使用 Python `//` 和 `%`。
- 支持 `=`, `==`, `!=`, `<`, `<=`, `>`, `>=`，以及 `equals`、`is`、`is not`、`is below`、`is above`、`is at most` 和 `is at least`。比较两侧类型须一致，布尔值只支持相等和不等。优先级从高到低为括号、乘除与取模、加减、比较、`not`、`and`、`or`。同级算术运算从左到右结合，多个比较用逻辑运算连接。谓词的结果须为布尔值。
- 带除法或取模的方法在读取记录前证明每条可达路径的除数非零。完整声明域足以证明 `actual / (target + 1000000 + 1)` 的除数落在 `[1, 2000001]`。`target != 0 and actual / target > 0` 则使用左侧为真的约束，`target == 0 or actual / target > 0` 使用左侧为假的约束。筛选结果为真所保证的约束也用于分组和求和，例如 `Group by actual / target; Return sum actual % target; Keep records where target != 0`。可达中间值必须落在 `[-9223372036854775807, 9223372036854775807]`，求和还要满足 2048 行的累加界限。
- 条款可换序，使用句点或分号分隔。文本忽略大小写，限 4096 字节、256 词元和 16 层括号或 `not` 嵌套。谓词、分组和求和各限 96 个编码项。
- 字段名由小写 ASCII 字母开始，后续可含小写字母、数字或下划线，长度 1–32，不能用 `true`、`false`、`not`、`and`、`or`。最多 16 个互异字段和 2048 条记录。记录字段必须与声明对应，整数范围为 `[-1000000, 1000000]`。输出按首条合格记录中的键顺序，组内依次为键、可选计数、可选总和。空输入或全部未通过筛选时返回空数组。拒绝非法请求时 CLI 退出 1，无新输出文件。

## 保存和迁移

响应恰包含 `schemaVersion: 1`、`architecture: "typed-record-group-v1"`、`method`、`binding`、`groups` 和 `source`。迁移时从原响应提取 `method`，把它与目标 `binding`、`schema`、`rows` 及 `schemaVersion: 1` 放入新请求。`binding` 按方法槽位顺序列出互不相同的目标字段名。每个目标字段类型须与对应槽位一致。字段声明顺序或记录键的顺序可以改变。

方法文档含 `schemaVersion`、槽位 `types`、分组 `group`、求和 `sum`、是否计数 `count` 和 `predicate`。类型 `0` 表示整数，`1` 表示布尔。空谓词接受全部记录。各版本的操作数编码相同，`1000001` 和 `1000002` 分别表示假和真，`1000003–1000018` 表示槽位，`[-1000000, 1000000]` 表示整数字面量。槽位按分组、求和和谓词首次使用字段的顺序分配。

- 版本 1 的比较码 `0–5` 依次为 `==`、`!=`、`<`、`<=`、`>`、`>=`，后接两项操作数。逻辑码 `6–8` 依次为 `and`、`or`、`not`，在对应子表达式后出现。
- 版本 2 的谓词整体使用后缀顺序。`1000019–1000024` 为相同顺序的六种比较，`1000025–1000027` 为相同顺序的三种逻辑运算，`1000028–1000030` 为加、减、乘。版本 1 和版本 2 的 `group` 和 `sum` 均为零基槽位，`sum: -1` 表示省略求和，旧方法保持原文档和库键。
- 版本 3 的 `group` 和 `sum` 是使用相同编码的后缀表达式数组。`group` 必须非空，`sum: []` 表示省略求和。`predicate` 使用版本 2 的编码。分组或求和用到常量或计算时使用版本 3，单字段聚合继续使用能表示该谓词的最低版本。读取时重新检查槽位、表达式栈、结果类型和整数范围。
- 版本 4 沿用版本 3 的数组结构，新增 `1000031` 和 `1000032`，分别表示整数除法和取模。它用精确常量和完整声明域验证整数区间。带除法或取模的文本请求只要通过这项验证，就继续生成 v4。
- 版本 5 沿用 v4 的数组和操作码，允许证明依赖执行路径。构造器从字段与字面量的比较推导字段上下界与排除零的约束，支持比较两侧换位以及 `and`、`or`、`not`。`and` 的右侧接收左侧为真的约束，`or` 的右侧接收左侧为假的约束。路径合并时只保留各条可达路径都保证成立的范围界限与非零事实。类型、槽位和表达式形状在所有分支都要合法，算术界限只检查可达分支。筛选通过后的字段域用于汇总。文本构造在含除法或取模且需要条件才能通过验证时生成 v5。v1–v4 的文档和库键保持原样。

下面的命令从项目根目录运行，输出路径须尚未存在。首份响应中分组为 `[[2, 2, 8], [3, 1, 16]]`。迁移到 `region`、`units`、`quota`、`ready` 后，复用相同方法，在新样例上得到 `[[5, 2, 20], [4, 1, 15]]`。

```powershell
New-Item -ItemType Directory -Force _scratch | Out-Null
build/current/agent.exe record-solve build/evidence/runs/record-program-transfer/request.json _scratch/record-example.json
build/current/agent.exe record-solve build/evidence/runs/record-program-transfer/transfer-request.json _scratch/record-transfer.json
python -I -B tests/test_record_program.py --exe build/current/agent-debug.exe
python -I -B tests/test_record_program.py --exe build/current/agent.exe
```

独立验收用另一种聚合实现计算参考值，并在检查生成的 AST 后用隔离子进程执行 Python。检查覆盖换字段、换表述、留出记录、结果顺序、满容量求和、非法类型和破损方法。[首个响应](../build/evidence/runs/record-program-transfer/result.json) · [迁移响应](../build/evidence/runs/record-program-transfer/transfer-result.json) · [验收代码](../tests/test_record_program.py)

172 个 Zan 源通过格式检查，开发版、发布版和原生自测均通过。两版各通过 4 项记录验收及 35 项旧路由与任务图回归，各有一项可选 Zan 区间导出重编未运行。7 项分层检查、32 个 Python 源的语法检查及 184 项构建摘要核对通过。[构建日志](../build/evidence/runs/record-program-transfer/build.log) · [开发版记录验收](../build/evidence/runs/record-program-transfer/record-development.log) · [发布版记录验收](../build/evidence/runs/record-program-transfer/record-release.log)

## 自动验收、选优和复用

`record-solve REQUEST OUTPUT --library DIRECTORY` 启用本地方法库。目录须已存在，且请求和输出放在库目录之外。文本请求仍只提交 `schema`、`rows`、`text` 和版本。运行时先从当前需求构造有类型的方法和字段绑定，再用规范化方法文档的 SHA-256 定位条目。字段改名、声明换序和解析成同一方法结构的表述可复用同一个条目。改变谓词阈值等结构内容会得到不同键。

未命中时，运行时对哈希分组和顺序扫描分别做验收。独立参考实现从表达式根递归，按左到右的顺序短路计算谓词，收集通过筛选的记录后逐组汇总。验收输入包含当前样例和六组合成数据，覆盖空记录、单记录、字段阈值附近、少量组、分散键及最大行数。对两种实现交错计时五批，每批重复八轮五组非空合成数据，按总耗时中位数选择，平局取哈希。计时包括原生记录执行和输出构造，不包含 JSON、启动、文件 IO 或导出的 Python。工作负载固定，单次结果反映当次运行环境。

通过验收后，所选实现、计时和有类型方法组成不可变条目。方案不保存字段名或样例数据。写入使用同目录暂存、文件刷盘和原子硬链接提交。并发首次求解可能分别验收，在提交锁内收敛为一个条目；中断留下的暂存文件可由下次提交清理。库目录由可信调用方管理。校验摘要用于发现损坏，Windows 断电持久性未验证。

启用库的响应包含 `knowledge.reused` 与 `knowledge.entry`。命中后校验条目并使用当前字段绑定，生成与所选原生策略对应的 Python。库文件损坏时明确失败。省略 `--library` 可恢复原始哈希执行路径，也可用保留的方法配显式绑定跨进程执行。

首次演示选择了哈希分组，哈希和扫描的批次中位数分别为 11128 和 11675 微秒。随后更换字段名、声明顺序、表述和样例，在另一个进程提交文本请求，命中同一条目并得到 `[[5, 2, 20], [4, 1, 15]]`。[首次响应](../build/evidence/runs/record-method-library/result.json) · [迁移请求](../build/evidence/runs/record-method-library/transfer-request.json) · [迁移响应](../build/evidence/runs/record-method-library/transfer-result.json)

最终构建通过 175 个 Zan 源的格式检查，开发版和发布版均通过编译、原生自测及各 6 项记录验收。两版均验证了并发首次提交、暂存恢复、损坏拒绝，以及库路径带末尾斜杠时禁止把输出写到暂存位置。验收日志的可执行文件 SHA-256 与最终构建清单一致。[构建日志](../build/evidence/runs/record-method-library/build.log) · [开发版验收](../build/evidence/runs/record-method-library/record-development.log) · [发布版验收](../build/evidence/runs/record-method-library/record-release.log) · [产物摘要核对](../build/evidence/runs/record-method-library/build-identity.log)

首轮构建的两版各通过 35 项旧路由与任务图回归，各跳过一项可选 Zan 区间导出重编。7 项分层检查及 32 个 Python 源的语法检查通过。一次重建在构建期间检测到共享编译器变更并明确失败，随后用当时的 SDK 重建通过。[旧入口回归与构建证据](../build/evidence/runs/record-method-library/) · [编译器变更记录](../build/evidence/runs/record-method-library/build-compiler-drift.json)

这一闭环限已支持的记录语义与两种分组实现。库键当前按方法结构匹配，谓词代数等价、开放需求理解、自动发现新原语、代表性负载选优和知识淘汰仍待实现。[未完成项](../TASKS.md)

## 按验收用例和代表性负载选择实现

`record-solve REQUEST OUTPUT --library DIRECTORY` 接受 `schemaVersion: 2`。在原有请求字段之外，增加 `acceptance` 和 `policy`。文本可使用 `For each KEY, report count and total VALUE`、`Include only records where PREDICATE`，也可沿用版本 1 的表述。`KEY`、`VALUE` 和 `PREDICATE` 复用现有的类型、字段域、短路和整数边界校验。显式 `method` 加 `binding` 同样可用。

- `acceptance` 含 1 至 8 项 `{"rows": [...], "groups": [...]}`。`groups` 使用首次通过筛选的键顺序，每组依次为键、所请求的计数和总值。整数用 JSON 整数表示，支持大于双精度精确整数范围的结果。任何一项不一致都拒绝请求。
- `policy.runtimeId` 是调用方提供的运行环境标识，去除首尾空白后须非空，原值至多 128 字节。运行环境或比较协议变化时使用新标识。
- `policy.maxHashEntries` 为 0 至 2048，`policy.maxScanComparisons` 为 0 至 2096128。前者计量哈希索引占用的条目数，后者计量顺序扫描的键比较次数。
- `policy.workloads` 含 1 至 4 项 `{"rows": [...], "weight": N}`。每项有 1 至 2048 行，权重为 1 至 100。独立参考验收覆盖样例、用户验收用例、代表性负载和边界数据。选型只用代表性负载计时，先按峰值工作量筛选，再比较五批交错测量的每负载中位耗时并按权重汇总。耗时相同按哈希、扫描、混合的顺序取第一项。

当哈希预算大于零且小于 2048 时，还构造一个混合候选。前 `maxHashEntries` 个不同键进入哈希索引，其余键只在溢出区间扫描。该候选保留首次出现顺序，同时核对哈希条目和扫描比较两个预算。两类纯策略继续参与比较。

方法提炼会折叠范围内的整数加减乘常量表达式，并移除右侧的 `+ 0`、`- 0`、`* 1`。原程序与提炼后的程序分别通过验收。返回的 `method` 仍使用前述方法文档，可绑定不同的字段名。响应使用 `schemaVersion: 2`，`knowledge.entry` 包含选定策略、峰值和两种加权耗时，`knowledge.reused` 表示是否复用已提交条目。资源结果是操作数量与同机耗时。

目录以方法、模式宽度、运行环境、预算和有序负载摘要为选择身份，复用时重新检查当前验收用例。`.record-policy.json` 最多保留 16 项，同键并发提交归为一项，超限淘汰最早进入的条目。目录只保存规范化方法和证据，独立于版本 1 的库。新条目还保存逐负载、逐候选的工作计数和基准批次中位时间。新请求即使改变负载顺序、权重、组合或扫描预算，也可以复用相同负载的时间。匹配要求规范化方法、运行标识、基准协议、字段数、布尔字段数、混合前缀及投影行摘要相同。复用的负载仍核对当前行的行为与工作计数，再按当前权重和预算重算选型。`knowledge.reused` 表示完整策略命中，部分或全部借用负载证据的新条目会给出 `knowledge.reusedProfiles`。旧目录条目仍可完整命中，逐负载时间从新增条目开始累计，随其所在条目淘汰。候选还须满足当前样例的资源上限。响应的 `strategy` 是当前样例和导出实际采用的策略，可能与条目中仅基于代表性负载的排序首选不同。预算用于度量后筛选，导出的 Python 保留记录输入边界并接受域内的其他数据。响应使用同目录暂存和硬链接发布，两个请求不能覆盖彼此的响应。已提交的目录条目在响应发布失败后仍有效。回退时可改用版本 1 请求和兼容版本的方法文档。若切回不认识 `profiles` 的旧可执行文件，应为它指定升级前的目录副本或新的空目录。

两版各通过 21 项独立记录验收。四个不同键的代表负载上，纯哈希占用 4 个条目，纯扫描做 6 次比较，混合候选用 2 个条目和 1 次比较。预算为 2 个条目及 1 次比较时，两版均选中混合候选，并通过独立 Python 导出验收。测试还覆盖了字段换序、显式 v5 证明保留、缓存复验、同键并发写入、容量淘汰和错误验收拒绝。[开发版日志](../build/evidence/runs/verified-task-methods/record_program-development.log) · [发布版日志](../build/evidence/runs/verified-task-methods/record_program-release.log)

### 在导出程序中执行硬预算

记录请求的 `policy` 可设置 `"enforceRuntimeLimits": true`。该选项支持 `record-solve` schema 2 和 `task-solve` schema 4，后者也可从 `intent-v1` 提取两个预算值。`false` 或省略时使用原有的选型行为。

开启时，候选需同时满足样例行、调用方验收用例和代表性负载的预算。计时仍采用原来的代表性负载协议。目录保存可复用的基准证据，每次请求用当前样例与验收用例重新筛选候选，再生成带预算的源码。`knowledge.entry.evidence` 仍描述代表性负载，实际选中的候选见响应的 `strategy`。没有合格策略时，拒绝请求和本次目录写入。

导出的 `solve(rows)` 在纯哈希新增条目前检查上限，混合策略通过固定前缀限制哈希条目数。纯扫描和混合策略在每次顺序扫描比较前检查剩余额度，命中键的比较也计入。超限抛出 `ValueError`，无部分分组结果。哈希查找与输入行校验仍按原定义运行。这里限制两种工作计数，内存字节及实时耗时需要独立度量。

### 使用实测进程工作集选型

Windows 上可在 `policy` 中设置 `maxObservedWorkingSetBytes`，取 1 至 2,147,483,647 的整数。`record-solve` schema 2 与 `task-solve` schema 4 共用该选项。学生先构造并独立验收程序，再为每个负载和分组候选运行一个新的本地 Zan 进程。每个进程测量 5 批，每批执行 8 次，并在最后一批后读取 Windows 的 `PeakWorkingSetSize`。这个数包含子进程启动和输入解析，参考实现比对在采样后执行。总计最多启动 12 个子进程，每个子进程的超时为 30 秒。

工作计数超限的候选先被淘汰。对其余候选，以各负载所测工作集峰值的最大值比较门槛，再按加权的每次调用耗时选取最低者。同分时按哈希、扫描、混合的顺序优先。全不满足时拒绝请求。响应的 `performance` 保留各批耗时、实测字节、样例和负载工作计数，以及测量阶段总耗时。测量依据当前 Zan 可执行文件及当前宿主机。导出的 Python 使用选中的分组实现，可独立启用既有工作计数保护。

实测工作集是选型条件，硬上限由 `enforceRuntimeLimits` 的操作计数检查提供。每次测量按当前负载重新执行。方法目录仍可供构造时读取，实测请求不写入目录，也不接受同时发布短语或筛选方法。

### 从已验收的任务复用筛选方法

`task-solve` schema 4 的记录请求可指定根字段 `"publishFilter": "eligible"`。它将已经独立验收并完成选型的程序中的筛选条件发布为 `eligible`。参数按规范化筛选条件中字段首次出现的顺序排列，类型沿用原字段。目录记录名称和类型化程序，使用程序中的谓词作为定义。

后续任务可在 `Keep records where` 或 `Select records where` 的谓词中写 `matches eligible(units, quota, ready)`，并继续用 `and`、`or`、`not` 组合。每个实参必须为当前模式中的字段，数量和类型须匹配。比如源任务筛选 `actual >= target and (active is true or actual is above 15)`，调用任务可新增 `and units > 10`，按 `region + 1` 分组，求 `units - quota` 的和。构造器绑定参数并将谓词展开为同一类型化中间表示，随后重新验证完整程序和当前资源约束。`knowledge.reusedFilters` 报告复用的名称。已有的程序选型和逐负载计时仍按完整方法和负载契约匹配。

名称使用 1 至 32 个小写字段名字符。同名定义冲突时拒绝整个发布，同名同定义允许跨有效条目保留。发布沿用现有目录的 16 项容量和原子提交，最后一个携带该名称的条目淘汰后，该名称随之失效。重新打开旧条目时沿用原有身份。回退到旧版时，用升级前的目录或新建空目录，并将调用展开为原文谓词。

两版端到端验收均从空目录开始。第一项选扫描，第二项从新进程加载筛选方法并按新负载改选混合策略。第二项的结构、绑定、分组和源码与完整展开的需求一致，导出程序通过留出数据对照。[双版验收记录](../build/evidence/runs/record-filter-transfer/acceptance-summary.log)

### 自动提炼已验收的子谓词

验证版记录入口会从直接按需求构造的程序中提取布尔子表达式。片段必须含字段引用，且出现在两个不同的规范化外层谓词内。外层签名按谓词字段首次出现的顺序编号，因此字段改名、模式换序、重复出现和重新测量不会增加独立见证。显式导入的方法和调用过目录片段的程序可以正常验收和缓存策略，但不提供新的见证。见证只在验收和资源选型成功后记入。已缓存的完整方法可在独立文本构造通过验收后补记见证。

`knowledge.learnedFilters` 列出当前程序中已有双源支持的片段，提供 `name`、参数 `types`（`0` 为整数，`1` 为布尔）和 `postfix`。学生生成 `learned_` 加 64 个十六进制字符的 SHA-256 摘要作为标识。可把标识写入 `matches NAME(FIELD, ...)`，按参数顺序传入当前字段。提炼仍以规范化结构为依据。

普通文本也能触发复用。例如，目录从已验收程序中提炼出 `actual >= target and active` 后，`quota <= units and ready is true` 可复用该片段。学生先解析完整条件，再从类型化子树确定字段对应关系并替换。等价签名统一原子比较的 `>` 与 `<`、`>=` 与 `<=` 的反向写法，也把布尔字段等于 `true` 统一为字段本身。字段类型、重复引用、常量和短路顺序都参与匹配。重叠时从左到右选择同起点的最外层替换，等价候选按指令数及标识确定，替换不会增加指令数。若无需改写、找不到候选或完整方法的类型及范围证明不通过，则保留原文构造。命名发布和显式 `matches` 沿用各自的调用契约。

`knowledge.reusedFilters` 记录实际展开或自动替换的名称。这些程序可以验收并缓存策略，且不会增加片段见证。预期结果、样例数据和负载仅在构造之后用于独立验证与选型。自动匹配覆盖上述比较等价规则。任意等价改写、字段语义推断和从模糊任务文字推断片段仍有待实现。

目录每条记录最多 96 条谓词指令、全库最多 16 条记录。自动提炼使用目录里的 `filterWitness` 标记，从仍保留的源记录构建片段。证据少于两个不同外层谓词时，片段随之失效。旧目录可继续读取。回退程序时使用升级前的目录或新建空目录，并把片段调用展开为原始条件。

双版验收从不同外层谓词提取同一片段，经统一入口绑定新字段并改变分组、聚合和负载，按新预算选中混合策略。删去独立来源后，即使目录保留消费程序，调用也会被拒绝。导出的 Python 与独立参考在留出记录上结果一致。[提炼与显式调用验收](../build/evidence/runs/record-subfilter-discovery/acceptance-summary.log) · [无标识自动复用验收](../build/evidence/runs/record-subfilter-reuse/acceptance-summary.log)

### 批量教练课程

`record-course-fetch CONFIG BRIEF DIRECTORY` 使用现有 `RequirementPlan` 配置，要求 `curriculumPath` 为空。输出目录预先创建。一次请求交换整份课程提案，保存请求、回复、状态以及校验通过的 `proposal.json`。只把单独编写的合成领域简介、见证 ID 和字段名发送给教练。简报格式如下。

```json
{
  "schemaVersion": 1,
  "topic": "Fictional dispatch eligibility",
  "witnesses": [
    {"id": "dispatch", "description": "Common block: actual meets target and active is true. This block or an urgent desk qualifies.", "fields": ["desk", "actual", "target", "active"]},
    {"id": "review", "description": "Common block: units meet quota and ready is true. The region must also be in range.", "fields": ["region", "units", "quota", "ready"]}
  ]
}
```

`record-course-publish PROPOSAL WITNESSES LIBRARY OUTPUT` 离线运行，也可接收人工编写的同格式提案。提案只有 `schemaVersion: 1`、`pattern` 和 `witnesses`。例如 `pattern` 为 `eligible under $ for $ with $` 时，两份提案见证为 `{"id":"dispatch","fields":["target","actual","active"]}` 和 `{"id":"review","fields":["quota","units","ready"]}`。每批包含同一个短语和 2–4 份见证。提案和本地见证文档按相同顺序列出唯一 ID。本地文档形如 `{"schemaVersion":1,"witnesses":[{"id":"dispatch","request":请求对象},…]}`，其中 `request` 是含 `text`、`schema`、`rows`、`acceptance` 和 `policy` 的 schema 2 `record-solve` 请求。两份输入及新的回执路径均须在目录之外。

本地见证通过基础文法独立构造，随后按正常记录验收路径校验绑定、预期分组、代表性负载及策略限额。学生从每份类型化程序中提取与角色对应的布尔子树，要求各见证的定义一致且规范化外层谓词两两不同。验收期望、行数据和策略只留在本地。见证失败、定义冲突或目录超出字节限制时，已发布目录保留原字节。

学生在同一把目录写锁内复核当前目录并写入整批见证，维持原有 16 项上限。部分命中时优先保留本批次的全部见证，必要时淘汰最早的非课程条目。完整重放不会改写目录。回执含 `pattern`、`witnessIds`、`entryKeys`、`addedEntries`。回执在目录提交之后单独写入。如果回执写入失败，可用新的回执路径重放同一课程，验证并取得现有条目的回执。Windows 目录刷盘仍受 SDK 支持范围限制。

### 教学短语参与程序构造

schema 4 的记录请求可以用 `filterLesson` 给一条领域短语标注字段角色。例如，对包含子条件 `actual >= target and active` 的筛选程序添加以下字段。

```json
{"filterLesson":{"pattern":"eligible under $ for $ with $","fields":["target","actual","active"]}}
```

`$` 按出现次序绑定角色。模式为 3 至 16 个小写词或角色，最多 128 字节，用单个空格分隔。前两词须为合法字段名形式，末词为 `$`。中间固定词可以是合法字段名形式或 `and`、`or`、`not`。字段角色须互异。一个来源必须提供一个恰好使用这些角色的布尔子树，完整谓词用于区分见证。相同定义的重复位点允许，出现多个不同的候选定义时拒绝教学。教学请求须直接从文本构造谓词，且不能同时发布 `publishFilter`。

两个来源的角色顺序、类型化定义和模式须相容，规范化完整谓词须不同。外层比较消除字段改名、原子比较反向、布尔字段等于 `true` 以及右侧 `and true`、`or false` 的差异。一个两词开头只对应一个模式和定义，冲突的教学请求拒绝写入。策略、验收和目录提交沿用正常记录求解流程。

生效后，筛选表达式中可以写 `eligible under quota for units with ready`，再组合新的布尔条件。解析按前两词找模式，按角色顺序检查字段类型并展开已验证的后缀定义。短语开头与字段及其运算符重合时优先解析普通字段表达式。已发布的显式 `matches NAME(...)` 调用保持原有优先级。完整方法仍由原有类型、范围与短路检查约束，随后独立验收并按本次负载重新选型。`knowledge.reusedFilters` 用模式字符串报告这次复用。消费程序不会为短语提供见证。

每条教学记录只新增模式和规范化槽位。定义从已保留的见证程序恢复，沿用目录的 16 项及 512 KiB 上限。淘汰到不足两个不同上下文时，短语失效。旧目录可继续读取。回退到旧程序时，使用升级前的目录或空目录，并将短语展开成对应条件。

独立验收固定同一条新需求，在空库、单见证及移除见证后均拒绝构造。两个见证同时存在时，生成的方法、字段绑定、结果、策略和导出源码与显式条件一致。混合策略使用 2 个哈希条目和 1 次扫描比较，符合本次负载预算。[验收记录](../build/evidence/runs/record-phrase-learning/acceptance-summary.log)

### 在需求文字中写验收样例

`task-solve - REQUEST OUTPUT --library DIRECTORY` 的 schema 4 可使用 `"goalLanguage": "intent-v1"`。程序条款和资源约束之后，写 1 至 8 条 `For records ROWS, expect GROUPS`，两份数组沿用 `acceptance` 的 `rows` 和 `groups` 结构。此写法省略根对象的 `acceptance`。整份 `text` 最多 8192 字节。

```json
{
  "schemaVersion": 4,
  "goalLanguage": "intent-v1",
  "text": "Group by region. Return count. Use at most 0 hash entries. Use at most 1 key comparison. For records [{\"region\": -2}, {\"region\": -2}], expect [[-2, 2]]. For records [], expect [].",
  "input": {"schema": [{"name": "region", "type": "integer"}], "rows": [{"region": 7}]},
  "policy": {"runtimeId": "example-cpu", "workloads": [{"rows": [{"region": 7}], "weight": 1}]}
}
```

验收检查行的字段名和值类型，以及分组的首次出现顺序、列数和精确整数值。样例交给原有记录验收器，不参与方法构造、工作负载计时或方法库键计算。验收失败时退出 1，不写入响应或方法库。

## 算术谓词验收

最终开发版和发布版均通过编译、原生自测及各 9 项记录验收，175 个 Zan 源通过格式检查。独立 Python 参考覆盖跨字段加减乘、括号、宽整数、构造时拒绝可能溢出的表达式和损坏方法、负数字面量的 256 词元边界，以及换字段和表述后的跨进程复用。两版还直接命中了上一轮保存的 v1 库条目，文件内容保持一致，得到 `[[5, 2, 20], [4, 1, 15]]`。[构建日志](../build/evidence/runs/record-arithmetic/build.log) · [开发版验收](../build/evidence/runs/record-arithmetic/record-development.log) · [发布版验收](../build/evidence/runs/record-arithmetic/record-release.log) · [历史条目复验](../build/evidence/runs/record-arithmetic/legacy-library-final.log)

7 项分层检查和 32 个 Python 源的语法检查通过。一次重建检测到共享编译器变化，另一次在格式化阶段中断，之后经项目入口重建通过。[分层检查](../build/evidence/runs/record-arithmetic/architecture.log) · [语法检查](../build/evidence/runs/record-arithmetic/python-syntax.log) · [编译器变更记录](../build/evidence/runs/record-arithmetic/build-compiler-drift.json) · [中断日志](../build/evidence/runs/record-arithmetic/build-interrupted.log)

回退到只支持版本 1 的构建时，版本 1 方法及其库条目可继续使用。版本 2 的方法和算术谓词需要支持该版本的求解器。

## 计算分组和求和验收

开发版和发布版各通过 11 项记录验收，覆盖不同原始字段计算出相同键、首次合格键顺序、改名换序后的自动复用、显式 v3 方法读取、Python 导出和非法方法拒绝。2048 行用例精确返回键 `10000000000000001` 和总和 `2047000000000002047`。类型错误、中间值越界或按满容量可能溢出的求和会在执行前被拒绝。[开发版验收](../build/evidence/runs/record-computed-aggregates/record-development.log) · [发布版验收](../build/evidence/runs/record-computed-aggregates/record-release.log) · [验收代码](../tests/test_record_program.py)

175 个 Zan 源通过格式检查，两版编译和原生自测通过，验收二进制 SHA-256 与构建清单一致。两版均可原样复用历史 v1 条目，并通过 v2 算术方法的跨字段执行测试。7 项分层和 32 个 Python 源的语法检查通过。[构建日志](../build/evidence/runs/record-computed-aggregates/build.log) · [历史库复验](../build/evidence/runs/record-computed-aggregates/legacy-library.log) · [分层检查](../build/evidence/runs/record-computed-aggregates/architecture.log) · [语法检查](../build/evidence/runs/record-computed-aggregates/python-syntax.log)

回退到支持 v2 的构建时，可以继续使用 v1 和 v2 方法。计算分组和求和的 v3 文档需由支持 v3 的构建读取。64 位上界检查会保守拒绝部分实际数据上可执行的表达式。

## 整数除法和取模验收

开发版和发布版各通过 13 项记录验收。测试覆盖正负除数、整除与非整除、运算结合顺序、计算键与求和、Python 导出和 v4 跨进程复用。边界用例验证嵌套除数的非零证明、区间内部可能取零的拒绝、精确输出 `9223372036854775807`，以及负数向下取整后超过满容量累加上界的拒绝。[开发版验收](../build/evidence/runs/record-division/record-development.log) · [发布版验收](../build/evidence/runs/record-division/record-release.log) · [验收代码](../tests/test_record_program.py)

175 个 Zan 源通过格式检查，两版编译与原生自测通过。7 项分层检查和 32 个 Python 源的语法检查通过。最终验收日志的二进制 SHA-256 与构建清单一致，两版均原样复用历史 v1 库条目。此前一次构建中断，另一次因运行期间共享编译器变化被 runner 拒绝，随后重建通过。[最终构建](../build/evidence/runs/record-division/build.log) · [产物摘要与历史条目复验](../build/evidence/runs/record-division/build-identity.log) · [编译器变更记录](../build/evidence/runs/record-division/build-compiler-drift.json) · [中断日志](../build/evidence/runs/record-division/build-interrupted.log)

回退到支持 v3 的构建时，可以继续读取 v1–v3 方法。使用除法或取模的 v4 方法需要支持 v4 的构建。

## 条件约束与短路

`actual / target > 0 and target != 0` 中除法先执行，因此即使 `rows` 为空或所有样例的 `target` 均非零，构造仍会拒绝。`target != 0 or active` 允许 `target` 为零的记录通过筛选，无法为分组或求和中的 `actual / target` 提供证明。当前证明会保守地合并分支，可能拒绝需要跨字段关系、任意代数等价或更细分区才能证明的程序。

开发版和发布版均通过编译、原生自测和各 16 项独立记录验收。新增验收覆盖正负除数和零输入行、条件反序拒绝、分支合并、全部记录被筛掉、满容量求和、隔离执行的 Python 导出，以及 v5 的显式读取和跨进程库命中。两版均原样复用历史 v1 库条目。177 个 Zan 源通过格式检查，7 项分层检查与 32 个 Python 源的语法检查通过。一次构建因共享编译器在运行期间变更被拒绝，重建通过。[最终构建](../build/evidence/runs/record-guarded-division/build.log) · [开发版验收](../build/evidence/runs/record-guarded-division/record-development.log) · [发布版验收](../build/evidence/runs/record-guarded-division/record-release.log) · [产物摘要与历史复验](../build/evidence/runs/record-guarded-division/build-identity.log) · [编译器变更记录](../build/evidence/runs/record-guarded-division/build-compiler-drift.log)

回退到支持 v4 的构建时，可以继续读取 v1–v4 方法及其库条目。依赖条件证明的 v5 方法需要支持 v5 的构建。
