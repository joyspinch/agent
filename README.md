# Zan 持续学习实验原型

用 Zan 在 CPU 上研究固定容量学习、遗忘和组合泛化。保留数值学习及词袋程序学生实验，新增从完整受控英文需求构造程序的组合规则学生：输入只给文本，学生根据教练显式提供的规则保留词序、作用对象和操作数绑定，生成带类型的程序结构。当前不是通用编程模型，也没有验证通用智能、开放自然语言理解、低能耗或高速文本生成。

## 结构与契约

| 目录 | 职责 |
|---|---|
| `src/Core` | 操作空间、数值检查、只读预测接口、类型化程序与组合规则契约 |
| `src/Models` | 数值模型、程序操作策略、组合规则学生与有界跨度解析 |
| `src/Training` | 数值更新、固定容量经验池、候选拟合/选择/确认、程序课程训练与显式规则接纳 |
| `src/Tasks`、`src/Evaluation` | 训练标签、互斥网格、只读评测与类型化轨迹 |
| `src/Application` | 配置实体、实验阶段与学习器编排、存储接口 |
| `src/Infrastructure` | 配置、checkpoint、结果 JSON 与文件适配、限定 DSL 解析 |
| `src/Cli`、`src/Verification` | 依赖组装、命令与错误边界、自测 |

内层不依赖 JSON/IO。模型不接收任务规则、经验池或正确答案；训练只消费已选标签，评测经 `ITransitionPredictor` 或 `SelectiveTransitionPredictor` 只读调用模型，应用经 `IArtifactStore` 保存结果。目录和命名空间的单向依赖由 `tests/test_architecture.py` 检查。接口、文件职责与改造验收见 [架构文档](docs/ARCHITECTURE.md)。

- 单步输入为有限实数状态和操作 0..3；输出为预测的下一状态，多步递归使用自身预测。
- 第一轮共享 H=16、113 参数；第二轮共享 H=21 与每操作 L=12 的局部模型均为 148 参数。第三轮平方输入局部模型每操作宽 9，也为 148 参数；不声称函数族或有效容量相同。参数容量不随观察增长。
- 经验池最多 128 条，只对驻留样本去重；矛盾标签拒绝，满后替换，被淘汰样本可再次进入。研究归档不会被学习器回读。
- 同架构初始权重、标签流、更新次数与 batch 大小严格配对；共享/局部模型还使用完全相同的回放 batch。所有获取标签计入预算。
- 训练与评测起点互斥；不声称组合所有中间状态均未见。评测不更新参数或回放，不用于挑选本轮超参。
- 神经 checkpoint 继续使用 schema 1，兼容旧权重并支持两种局部架构；第四轮特征 checkpoint 保存特征库版本、四个特征标识与 12 个系数。第五轮独立架构另存特征上限与接受状态；全部只恢复推理，不保存优化器、选择统计、经验池或 RNG 状态以精确续训。

## 运行

日常开发只依赖 Zan SDK（默认 `D:/project/zan-lang`）和 PowerShell 7，不需要 Python。模型、训练、预测和自测全部由 Zan 编译成原生程序。在项目根目录运行：

```powershell
# 固定 build/current：格式检查、开发/发布构建及两版 Zan 自测
pwsh -NoProfile -File scripts/run.ps1

# 同目录复用经源码/入口脚本/工具/exe/构建日志哈希核对的构建，再做两版自测
pwsh -NoProfile -File scripts/run.ps1 -SkipBuild

# 只有显式要求时才运行完整实验，输出必须是新的命名目录
pwsh -NoProfile -File scripts/run.ps1 -Experiment -Config config/feature-expansion-a.json -Output build/runs/trial-a

# 研究验收显式启用 Python 独立 oracle；它不属于日常构建或模型运行
pwsh -NoProfile -File scripts/run.ps1 -Experiment -IndependentVerify -DebugVerify -Config config/feature-expansion-b.json -Output build/runs/trial-b
```

脚本枚举所有 Zan 源文件，逐文件格式化/检查，在同一次 SDK 共享构建锁内核对编译器摘要并编译两版。释放共享锁后，用子进程运行两版自测。默认配置为第五轮 A，可覆盖全部既有 Zan 自测。日常构建固定写入 `build/current`，不训练、不生成完整预测集，也不自动建立时间戳目录。格式检查只保留合并日志，记录配置、源码、工具和 exe 哈希；`-BuildOnly` 明确只构建，不能当作测试通过。`-Reference` 接受已恢复的同协议基线目录，并显式启用独立验算。`scripts/run.py` 只兼容旧参数转发到同一 PowerShell 实现，默认也不自动训练。

一至五轮完整原始输出已逐文件校验并压缩，常用报告链接指向 `build/evidence` 浏览副本。完整预测、checkpoint、重复 exe 和拒绝夹具均在历史 zip 内，需要研究复验时恢复到命名目录，见[构建产物说明](build/README.md)。例如：

```powershell
pwsh -NoProfile -File scripts/artifacts.ps1 -Action Restore -Name research-001-005 -Legacy -Run feature-expansion-a-checked -Output build/runs/baseline-a -Apply
```

两种限定命令语法直接运行 Zan exe，无需 Python；以下使用恢复的基线：

```powershell
build/current/agent.exe predict build/runs/baseline-a/config.json build/runs/baseline-a/s101-forward-basis-expanded.json build/current/prediction.json "start 0.375 | 0 | 2 | 1"
build/current/agent.exe predict build/runs/baseline-a/config.json build/runs/baseline-a/s101-forward-basis-expanded.json build/current/prediction-alternative.json "ops 0,2,1 @ 0.375"
```

语法等价只证明协议解析一致，不代表自然语言理解。两种语法的初始状态均须在 [-1,1]。第五轮扩展 checkpoint 的 `predict` 返回已预测前缀、`acceptedSteps` 和 `refusalReason`，拒绝后缀为 null，且不输出 expected；合法拒绝退出 0。`evaluate` 将带 expected 的轨迹写入指定文件，并在 stdout 输出覆盖率和条件误差。非法命令或损坏 checkpoint 退出 1，不生成输出文件。

## 固定预算主动选样

`active-sampling` 比较 uniform、coverage、disagreement 三种标签获取策略。每操作先获取 16 个不同拟合标签，再获取 8 个独立选择标签；每种策略每次运行均为 96 个标签。模型分歧只根据已获取标签拟合的三个候选计算，选择标签不参与选样或重拟合。模型、评测和最终 checkpoint 复用既有接口。

```powershell
# 日常构建及自测仍使用固定 current
pwsh -NoProfile -File scripts/run.ps1

# 显式执行主动选样比较；目录必须不存在
pwsh -NoProfile -File scripts/run.ps1 -Experiment -ActiveSampling -SkipBuild -Config config/active-sampling.json -Output build/runs/active-sampling

# 加上 -IndependentVerify -DebugVerify 可对两版程序做独立 Python 研究验算
```

一次比较保留 5 个 seed、正反操作顺序和全部三种策略，共 30 个最终模型、四阶段指标及查询索引；不生成全量预测文件。它实现有限网格上的主动获取标签，不包含自动任务路由、开放知识修订或开放式特征发现。规则、预算和选择方法见[主动选样契约](docs/ACTIVE-SAMPLING-PROTOCOL.md)。

## 有界知识修订

`knowledge-revision` 处理已知操作的规律变化。每操作保留最新已验证知识和当前服务状态；旧知识在新证据上仍合格则保留，候选通过选择与确认才替换。两者都失败时保留旧参数并停止该操作预测，后续证据重新支持旧规律时恢复服务。训练器只保存每操作最近一次证据，最多四条；成功替换后淘汰更早参数。

```powershell
# 构建后运行固定的 initial / stable / drift / recovery 四轮
pwsh -NoProfile -File scripts/run.ps1 -Experiment -KnowledgeRevision -SkipBuild -Config config/knowledge-revision.json -Output build/runs/knowledge-revision

# 加上 -IndependentVerify -DebugVerify 对两版程序做独立研究验算
```

每操作每轮获取 64 个不同训练标签，每 run 共 1024 个；保存四轮决策与指标，以及最终 serving/stored 两个推理 checkpoint。它不保存修订训练的恢复状态，也不自动识别任务身份。状态机、门槛、固定场景和失败行为见[知识修订契约](docs/KNOWLEDGE-REVISION-PROTOCOL.md)，真实结果和验收见[知识修订报告](docs/KNOWLEDGE-REVISION.md)：两项规律成功修订、一项混合规律拒绝，原规律恢复后重新启用保留参数；变化轮整体组合成功率 21.47%，恢复轮 100%。

## 程序结构学生与局域网教练

新增独立的程序学习入口。教练输出经过语义检查的课程，学生训练四个按类型路由的局部策略，从短描述选择结构操作，再沿输入给定的依赖图组合并导出 Python。学生生成时不调用教练，不逐源码 token 预测。首版输入是带类型、已分解的功能契约；需求分解、开放语言理解和算法发明尚未实现，不能把局部操作学习称为强推理。

```powershell
# 统一构建与离线原生自测
pwsh -NoProfile -File scripts/run.ps1

# 新教练教学；先在当前进程设置 AGENT_COACH_API_KEY，输出目录必须不存在
pwsh -NoProfile -File scripts/run.ps1 -Experiment -ProgramLearning -SkipBuild -IndependentVerify -DebugVerify -Config config/program-learning.json -Output build/runs/program-learning-next

# 仅在上述教学、训练成功并生成 checkpoint 后可执行；生成不调用教练
build/current/agent.exe program-generate build/runs/program-learning-next/s101.json config/program-request.json build/current/generated-program.json
```

教练地址、模型及超时放在 `config/program-learning.json`；当前为 `http://127.0.0.1:7450/v1` 的 `gpt-6.1-sol`，密钥读取 `AGENT_COACH_API_KEY` 进程环境变量，项目不保存密钥。`curriculumPath` 非空时读取已保存课程，可离线复现。新教练课程与离线配置保存在 `build/evidence/program-learning-coach2`；复现实验可将 `-Config` 指向其中的 `offline-config.json`，无需密钥或教练服务，输出仍须使用新的命名目录。训练采用固定课程、三种种子及预算，评测先固定程序再独立执行，失败不现场修补。范围、验收和停止条件见[程序学生契约](docs/PROGRAM-LEARNING-PROTOCOL.md)。

新教练一次请求取得 45 条有效课程，三个学生均完成固定训练，两版独立参数重算、生成行为验收、跨进程恢复和损坏 checkpoint 拒绝检查通过。原子操作正确率为 76.67%–80.00%，完整组合结构均为 5/12，行为用例通过率为 80.95%–83.63%；零初始化基线分别为 26.67%、1/12 和 44.35%。本轮经保存课程离线训练，未实测 Zan 客户端对新端点的在线鉴权路径。全部基线、失败项、离线使用方法及限制见[程序学生实测报告](docs/PROGRAM-LEARNING.md)。

## 完整受控需求到程序

`requirement-learning` 接纳教练提供的 40 条组合语义规则和 80 个经执行核对的示例。生成时只接收完整需求文本，通过有界跨度解析构造类型、引用和绑定合法的表达式，再复用既有执行器及 Python 输出。例如 `sum of square of positive items of values` 可组合为 `13(10(11(values)))`；调用方不再提供依赖图。

```powershell
# 先完成日常构建，再设置当前进程的 AGENT_COACH_API_KEY
pwsh -NoProfile -File scripts/run.ps1 -Experiment -RequirementLearning -SkipBuild -IndependentVerify -DebugVerify -Config config/requirement-learning.json -Output build/runs/requirement-learning-next

# 课程成功且生成 student.json 后，生成阶段完全脱离教练
build/current/agent.exe requirement-generate build/runs/requirement-learning-next/student.json config/requirement-request.json build/current/generated-requirement.json
```

模型保存显式规则，不保存整题答案、示例、数值权重或精确训练续跑状态。课程中的规则本身就是监督标签，这一轮研究给定语法内的组合能力；它没有自动从示例归纳语法，也没有开放语言理解、算法发现或后台知识净化。最多 96 条规则、96 词、64 程序节点及 200000 核心工作步；未知、歧义和预算耗尽分别拒绝，不猜一个解释。固定三对照、47 题及独立验收要求见[完整需求契约](docs/REQUIREMENT-LEARNING-PROTOCOL.md)。

一次 Zan 在线请求取得有效课程，最终两版独立验收各 12 项通过：组合学生原子 15/15、完整组合 24/24、行为 312/312；整句记忆基线分别为 14/15、0/24、112/312。40 个教学示范与验收完整句重叠 14，24 个组合均未作为整句示范出现。checkpoint 为 3508 字节，不代表运行内存。已保存[课程及离线配置](build/evidence/requirement-learning/offline-config.json)，可将上述 `-Config` 指向它复现，无需密钥；首次失败、完整结果、资源限制与归档恢复见[实测报告](docs/REQUIREMENT-LEARNING.md)。

## 从示例归纳规则

`requirement-induction` 去掉课程中的操作编号和左右绑定标签。课程只给短语模板、输出/槽位类型和输入输出示例；学生在固定原语库中枚举候选并精确筛选，唯一候选才发布，信息不足或无解则保留诊断。模板和类型仍由教练提供，尚不支持从任意句子发现语法或算法。

一次课程包含 40 课、160 个示例。学生核对 182 个候选，40 课均得到唯一规则；固定验收为原子 15/15、组合 24/24、行为 312/312，两版各 28 项独立测试通过。基于已推断规则的完整句查表为 14/15、0/24、112/312；该基线继承已推断语义，是乐观的整句限制对照。checkpoint 为 3563 字节，不代表运行内存或推理性能。

```powershell
# 构建后用保存课程离线归纳和验收，无需密钥
pwsh -NoProfile -File scripts/run.ps1 -Experiment -RequirementInduction -SkipBuild -IndependentVerify -DebugVerify -Config build/evidence/requirement-induction/offline-config.json -Output build/runs/requirement-induction-next

# 已验证规则直接生成，完全脱离教练
build/current/agent.exe requirement-generate build/evidence/requirement-induction/student.json config/requirement-request.json build/current/induced-program.json
```

在线教学改用 `-Config config/requirement-induction.json`，并在当前进程设置 `AGENT_COACH_API_KEY`。固定候选、拒绝边界与单请求预算见[归纳协议](docs/REQUIREMENT-INDUCTION-PROTOCOL.md)，真实结果、全部限制和恢复方法见[归纳报告](docs/REQUIREMENT-INDUCTION.md)。旧显式规则入口保留。

## 从示例归纳复合方法

`requirement-method-learning` 在已有短语规则库上，用输入输出示例搜索由两个原语组成的带类型方法。归纳时将同一整数槽相乘归入平方，唯一的两步解释才发布。方法接受同类型的子表达式，可以与旧原语及其他方法组合。原课程复验发布 6 条方法，首次预测通过直接调用 6/6、迁移 8/8、拒绝 5/5 和执行 112/112。平方差仍有两种候选，未发布。旧题执行仍为 312/312。

```powershell
pwsh -NoProfile -File scripts/run.ps1 -Experiment -RequirementMethodLearning -SkipBuild -IndependentVerify -DebugVerify -Output build/runs/requirement-method-learning-v2-reproduce
build/current/agent.exe requirement-generate build/evidence/requirement-method-learning-v2/student.json build/evidence/requirement-method-learning-v2/generated-request.json build/current/method-program-v2.json
```

先按上文完成日常构建，再运行以上命令。`requirement-generate` 可恢复 v1 和 v2 的推理规则。课程仍需给定短语模板和槽位类型，搜索限现有原语。见 [复合方法实测与恢复说明](docs/REQUIREMENT-METHOD-LEARNING.md)。

## 组合规则索引

`requirement-index-build` 将已有 v1/v2 推理快照转换为 `.rgi`。生成时按请求里的字面词读取候选，再由同一个带类型的解析器生成 Python。索引可容纳 25 万条规则。共享锚点过多时，生成会在读取预算内返回 status 3。

```powershell
build/current/agent.exe requirement-index-build build/evidence/requirement-method-learning-v2/student.json build/current/requirements.rgi
build/current/agent.exe requirement-generate build/current/requirements.rgi config/requirement-request.json build/current/indexed-program.json
```

索引和生成目标都要求新路径，索引目录所在卷须支持硬链接。恢复旧推理行为时，可在同一 `requirement-generate` 命令中传入原 JSON 快照。46 条扩至 250,000 条时，66 个冻结题的结果一致。代表请求的稳态 p50 由 73 增至 94 µs，候选始终为 2 条。共享锚点对照触发预算拒绝。复现命令、SDK 兼容开关和资源口径见 [扩容实测](docs/REQUIREMENT-SCALE.md)。

## 有界列表策略学习

`list-solve` 从受控英语子句提取筛选、保留位置、输出、长度、空间和目标语言等约束。筛选可用 `not`、`and`、`or` 和括号组合。可保留首次、末次或第 N 次出现，也可按全表总次数筛选。第 N 次（N ≥ 2）按前缀计数，包含当前位置，按各值第 N 次出现的位置依次输出。例如 `[8, 4, 4, 8, 8]` 的第二次出现预期得到 `[4, 8]`，全表恰好两次则预期得到 `[4]`。两类计数子句同传会返回状态 2，前缀计划的响应字段为 `plan.frequency.scope = "prefix"`，全表计划省略 `scope`。

将以下 JSON 保存为 `request.json`，在项目根目录用包含该功能的 `agent.exe` 和已有列表 checkpoint 求解。示例的 `solution.json` 须使用新路径。

```json
{
  "text": "Input is an integer list. For each value retain its 2nd occurrence. Return the list. At most 16 input items. Allow 0 workspace bytes. Use Python.",
  "values": [8, 4, 4, 8, 8]
}
```

```powershell
& build/current/agent.exe list-solve build/evidence/runs/list-learning-verified/student.json request.json solution.json
```

支持 `first`、`second`、`third`、`last` 和后缀正确的 `1st` 至 `2048th`。整数值域为 `[-1024, 1023]`，声明上限为 1 至 2048 项，工作空间预算为 0 至 4096 字节。计数使用附加载荷为 0 字节的扫描或 2048 字节的字节表，输入、输出与运行时开销另计。计数计划由手写的带类型原语构造，可直接执行或生成 Python、Zan 源码。上述示例已通过发布版实测。结构化请求可以指定连续的前缀序次区间，例如同时保留每个值的第二次和第三次出现。[完整契约与资源边界](docs/LIST-LEARNING.md#按第-n-次出现保留) · [结构化请求示例](docs/LIST-LEARNING.md#结构化前缀计数区间)

历史列表策略实验在后台的固定输入池上比较扫描、位图和延迟位图，候选通过确认后才发布。各版 checkpoint 可单独加载，便于恢复基础去重策略。前缀计数可发布经独立验收的扫描和自适应方法快照。`list-method-induce` 从结构化前缀规格推导计数位宽，附加 `--actual-length` 可发布按实际输入长度选型的 v4 快照，附加 `--reuse-adjacent` 可发布支持相邻计数复用的 v5 快照。`list-solve` 末尾传入快照路径即可启用或回滚。[方法发布与回滚](docs/LIST-LEARNING.md#发布和回滚前缀计数方法) · [v5 启用与实测](docs/LIST-LEARNING.md#前缀扫描复用相邻计数)

```powershell
pwsh -NoProfile -File scripts/run.ps1 -DisableArcGuard -Experiment -ListLearning -SkipBuild -IndependentVerify -DebugVerify -Output build/runs/list-learning
```

请先完成日常构建。传入 `-Config config/list-learning-active.json` 可运行三版主动选样对照，使用独立确认集决定是否发布延迟位图。请求示例、同义改写对照、成本口径和恢复操作见 [有界列表策略学习](docs/LIST-LEARNING.md)。

## 统一求解与离线发布

`task-solve MODULES REQUEST OUTPUT` 在 schema 1 中将受控英文需求路由到已有的列表或表达式模块。只有完整的整数列表输入声明才选中列表模块，请求须携带整数数组 `values`。其余文本交给表达式模块，请求只传文本。响应的 `module` 标识所选模块，单模块 `result` 沿用对应旧入口的结果。列表需求可在末尾加 `Then compute …`，把筛后的有序整数列表绑定给表达式的 `values`，返回原生执行值和可重复调用的 Python 程序。[组合契约](docs/REQUIREMENT-METHOD-LEARNING.md#列表与表达式组合)

schema 2 请求可显式编排 1 至 8 个列表和表达式阶段。列表与标量结果可分别绑定到后续阶段的同类型端口，末阶段返回样例结果及 `solve(values)`。结构化列表阶段支持与符号筛选叠加的整数闭区间 `valueRange`。[任务图契约和四阶段示例](docs/REQUIREMENT-METHOD-LEARNING.md#多阶段任务图)

schema 3 请求只需提供整段受控英文 `text` 和原始 `values`。求解器从文本划分列表、表达式与条件阶段。`If … is zero, then …, otherwise …` 按整数条件选择一臂，支持嵌套条件及分支内的命名阶段。`Repeat N times from (EXPR), do (EXPR)` 支持最多 16 次迭代，种子与循环体须具有同一输出类型。`the result` 从先前阶段选择来源，`Then` 表达式可由语法和端口类型补全最多两个操作数，支持尾部及写有 `and` 或 `from` 的句中位置。例如 `Then compute subtract sum of` 可以分别绑定早先输出的列表和整数。后续阶段的类型与端口约束可排除早先的候选。整张图唯一时，响应给出推断出的图、样例值和 Python 程序。[纯文本求解契约与示例](docs/REQUIREMENT-METHOD-LEARNING.md#从文本推断任务图)

`task-solve MODULES_OR_ACTIVE REQUEST OUTPUT` 的 schema 4 增加 `input` 与独立 `acceptance`。整数数组进入文本任务图，记录字段声明及行数据进入记录模块并使用 `policy` 与 `--library DIRECTORY`。可选 `"goalLanguage": "intent-v1"` 从受控英文识别任务领域、结果类型和记录资源上限，再核对输入契约。需求末尾可写验收条款，代替 `acceptance` 字段。列表任务用 `For input [2, -3], expect -1`，记录任务用 `For records [{"region": 2}], expect [[2, 1]]`。完整程序先通过验收，再发布样例结果和生成源码。[统一验收请求](docs/REQUIREMENT-METHOD-LEARNING.md#用验收条件求解)

`intent-v2` 保留目标、输入、输出、约束和验收的条款出处。调用方可从结构化响应定位缺项、冲突、多解和未通过的验收例。[条款契约](docs/REQUIREMENT-METHOD-LEARNING.md#条款出处与结构化澄清)

schema 5 依据具名函数与依赖声明构造程序。学生绑定类型化参数、多阶段返回、分支局部变量和循环携带值，再使用同一任务图执行验收及导出 Python。[函数构造契约](docs/REQUIREMENT-METHOD-LEARNING.md#构造带函数的任务程序)

`requirement-method-extend` 从已签名索引追加经独立累积验收的方法，发布新索引和验收表证明。默认发布完整 v2 索引。配置 `"incremental": true` 时，v3 文件只写新增规则，通过摘要复用父索引。严格加载会验证整条链，快照存储按摘要共享祖先文件。[方法追加契约](docs/REQUIREMENT-METHOD-LEARNING.md#从已签名索引追加方法)

`task-snapshot-publish ROOT VERSION MODULES` 将列表知识、可选前缀方法和已验证的表达式索引提交为一个版本。`task-snapshot-activate ROOT VERSION` 校验整套版本并原子切换 `active.json`，也用于回滚。向 `task-solve` 传入该指针即可使用完整版本。[发布、启用与中断恢复](docs/TASK-SNAPSHOTS.md)

`requirement-method-publish CONFIG OUTPUT.rgi --verify-export PYTHON VERIFIER` 从 v1 基线 JSON 和离线课程归纳两步方法。发布门槛使用课程之外的固定原生任务，逐方法检查覆盖，并从暂存索引重跑任务。独立 Python 验证器校验生成源码的 AST 与行为，返回与索引摘要绑定的回执后才以硬链接发布。两个命令均要求新输出路径，相对路径按进程当前工作目录解析。发布成功输出 SHA-256。正式发布时可追加 `--sign PRIVATE_KEY TRUSTED_KEYS`，用授权私钥签署索引摘要。模块配置可用 `expressionSha256` 固定正式索引内容，或用 `expressionSignature` 和本地公钥列表验签。严格回滚需同时切换路径及相应摘要或签名，切回旧 `.rgi` 或 JSON 时移除严格验证配置。[配置、示例与两版独立验收](docs/REQUIREMENT-METHOD-LEARNING.md#统一求解与离线发布)

## 记录筛选与分组汇总

`record-solve REQUEST OUTPUT` 从受控英文需求和字段声明构造 `solve(rows)`，支持由有界整数加减乘、向下取整除法和取模组成的跨字段条件、布尔组合、计算整数分组键、计数和对计算值求和。构造时可用短路分支和筛选条件证明后续除数非零。响应返回样例分组结果、生成的 Python 和有类型方法。加 `--library DIRECTORY` 后，首次求解自动验收和计时选择分组实现，后续请求按方法结构命中条目并绑定当前字段。schema 2 支持调用方提供独立验收、加权负载与资源上限，并生成纯哈希、纯扫描及有界混合候选。[请求契约与迁移示例](docs/RECORD-PROGRAM.md)

开启 `policy.enforceRuntimeLimits` 后，导出的 Python 会在运行时检查哈希条目和扫描比较上限。`record-course-fetch` 一次取得短语及字段角色提案，`record-course-publish` 用本地独立见证验证后整批写入目录。[硬预算契约](docs/RECORD-PROGRAM.md#在导出程序中执行硬预算) · [课程用法](docs/RECORD-PROGRAM.md#批量教练课程)

## 结果与验证

每组 5 个 seed × 正反顺序，共 10 次运行。以下为组合成功率均值，成功条件为终点绝对误差不超过 0.05。

| 方案 | 第一轮线性 H=16 | 第二轮线性等存储参数量 | 第二轮二次非线性 |
|---|---:|---:|---:|
| 冻结 / 精确答案表 | 5.06% | 5.06% | 5.36% |
| 共享 SGD | 9.94% | 10.74% | 16.19% |
| 共享回放 | 19.73% | 20.21% | 20.00% |
| 局部 SGD | — | 90.65% | 12.23% |
| 局部回放 | — | 79.23% | 13.81% |
| affine 回归 | 100% | 100% | 10.36% |
| quadratic 回归 | — | 100% | 100% |

局部 SGD 的旧操作指标在后续阶段完全不变，但二次任务仍学得不准；参数隔离解决了本实验的干扰，未解决非线性学习。强基线优于网络的结果全部保留。协议、全轨迹误差和局限见 [实验 001](docs/EXPERIMENT-001.md)、[实验 002 预登记](docs/EXPERIMENT-002-PROTOCOL.md) 和 [实验 002 报告](docs/EXPERIMENT-002.md)。

分层重构的 [最终历史回归](build/evidence/layers-final/runner.json) 通过，原预测、权重、阶段指标和预算一致。第二轮 [最终线性](build/evidence/local-affine-final/runner.json) 与 [最终非线性](build/evidence/local-quadratic-final/runner.json) 的开发/发布自测及独立验收通过，含两架构非退化梯度、固定容量、局部隔离、独立 oracle/网络/指标和全部神经权重跨进程恢复；每组另有 200 份阶段权重供独立重算和参数隔离检查。源码、脚本、配置和二进制对应关系及首次/最终结果一致性见 [跨运行核对](build/evidence/layers-final/cross-run-verification.json)，测试数量与跳过项见实验 002 报告。环境没有 Ruff，Python 仅做语法编译与测试，未声称格式化或 lint 通过；Zan 独立 lint 入口未找到。

第三轮在 40 个新起点、长度 2–6 的 656 条组合上，保持原标签和更新预算。由于评测集合不同，以下成功率不能与前两轮直接作前后差值比较。

| 第三轮核心对照 | 学完时训练网格 MSE | 单步 MAE | 全轨迹 MAE | 组合成功率 |
|---|---:|---:|---:|---:|
| 局部 SGD | 0.00770467 | 0.068637 | 0.082460 | 18.98% |
| 局部 AdaGrad | 0.00712014 | 0.065508 | 0.077677 | 18.99% |
| 平方输入 SGD | 0.00213200 | 0.031665 | 0.039257 | 64.53% |
| 平方输入 AdaGrad | 0.00025469 | 0.010593 | 0.008213 | 100% |
| quadratic 回归 | — | 约 1.7e-15 | 约 1.5e-15 | 100% |

平方输入与 AdaGrad 在本任务上共同降低了拟合误差，仍不代表自动发现特征或精确学习。平方输入是人指定的先验，宽度和初始化也随模型变化；100% 仅表示组合终点误差通过 0.05 阈值。完整 11 模式、波动和边界见 [第三轮协议](docs/EXPERIMENT-003-PROTOCOL.md)与[实测报告](docs/EXPERIMENT-003.md)。

[第三轮最终运行](build/evidence/nonlinear-diagnostics-checked/runner.json)通过 44 源格式检查、两种构建、自测和两版各 13 项产物测试，含 320 份阶段权重重算、三个架构的跨进程恢复、独立 AdaGrad 数值对拍、无效数值更新的拒绝及失败原子性、平方权重搭配旧协议配置的拒绝。补测试前后另通过 3 项精确归档比较，研究结果保持一致。最终二进制的第一轮及第二轮两环境精确历史回归均通过，源码/脚本/二进制对应关系见 [本轮跨运行核对](build/evidence/nonlinear-diagnostics-checked/cross-run-verification.json)。数值误差诊断见 [diagnostics.json](build/evidence/nonlinear-diagnostics-checked/diagnostics.json)。测试跳过项与工具限制在报告中说明。

第四轮从人给定的平方、正弦、绝对值候选中，依据训练内证据按操作选择。两组新任务轮换操作与规律的对应关系，每组保留库外三次规则；沿用每运行 16,384 个标签，使用 48 个新起点、长度 2–7 的 1104 条组合。

| 第四轮方案 | A 单步 MAE | A 组合成功率 | B 单步 MAE | B 组合成功率 |
|---|---:|---:|---:|---:|
| 平方输入 AdaGrad | 0.029669 | 93.76% | 0.027974 | 99.90% |
| 固定 square | 0.028642 | 96.94% | 0.025057 | 99.60% |
| 固定 sine | 0.031751 | 46.56% | 0.025506 | 47.92% |
| 固定 absolute | 0.028770 | 98.37% | 0.025157 | 99.60% |
| 训练证据选择 | 0.001167 | 100% | 0.001029 | 100% |

库内三条规则共 60 个操作运行均选中匹配特征，独立网格 MAE 约为 4e-16–3e-15。库外三次规则全部选 sine 近似，MAE 分别为 0.004669/0.004116；组合终点虽全部通过 0.05 阈值，仍有非零误差，也没有“候选库不适用”的判定。这证明给定有限库内的选择有效，尚未实现新特征发明或未知任务识别。完整 15 模式、选择分数与边界见 [第四轮协议](docs/EXPERIMENT-004-PROTOCOL.md)和[实测报告](docs/EXPERIMENT-004.md)。

[第四轮 A](build/evidence/feature-selection-a-final/runner.json)完成 55 源格式检查、两种构建；[第四轮 B](build/evidence/feature-selection-b-final/runner.json)复用同批二进制。两组开发/发布验收各 20 项产物测试通过，另各 3 项精确归档比较通过；每组核验 480 份阶段、120 份最终 checkpoint 和 150 份预测文档，包含全部最终模型跨进程恢复。同一批二进制对第一轮、第二轮两环境及第三轮的精确历史回归均通过，第三轮离线诊断保持一致。六组源码、脚本、配置、二进制和日志证据见 [第四轮跨运行核对](build/evidence/feature-selection-a-final/cross-run-verification.json)。首次测试代码失败、修复、跳过项和 SDK 当前状态变化均记录在报告。

第五轮在固定标签预算下增加失配检测与受控扩展：64 点训练网格固定分为拟合、选择、确认三部分；仅基础候选选择失败时生成一层 `x*phi(x)`，候选最多六个。选择和确认均须通过 MSE 1e-6、最大绝对误差 0.003 的门槛，确认失败直接拒绝，不重新选优。拒绝后缀输出 null，独立报告覆盖率、条件误差和全部组合分母的成功率。

| 第五轮模式 | A 单步覆盖 | A 组合覆盖 / 整体成功率 | B 单步覆盖 | B 组合覆盖 / 整体成功率 |
|---|---:|---:|---:|---:|
| 基础库 guarded | 50% | 3.0941% | 25% | 0.1856% |
| 允许一层扩展 | 75% | 22.4010% | 75% | 22.4010% |

扩展模式在两组均接受三个操作、拒绝语法外混合操作，cubic、input-sine、input-absolute 三种派生项均在对应任务中选中。接受部分的单步 MAE 约 6e-17–7e-17，完成组合的条件成功率均为 100%；但拒绝占全部组合的 77.60%，整体成功率仍只有 22.40%，不代表已解决全部任务或优于全部数值基线。8 点自测另证实选择通过而确认失败时仍会拒绝，不重新扩展。

[第五轮 A](build/evidence/feature-expansion-a-checked/runner.json)完成 72 源格式检查、两种构建；[第五轮 B](build/evidence/feature-expansion-b-checked/runner.json)复用同批二进制。两组开发/发布各 `Ran 28 tests`、`OK (skipped=1)`，跳过的 ReferenceTests 类随后各单独执行 3 项并通过。每组核验 560 份阶段 checkpoint、140 份最终 checkpoint 和 170 份预测文档，全部最终模型跨进程恢复通过。两组修补前后的研究产物精确一致，六组历史配置精确回归通过。完整结果、首次验收失败及修复、跳过原因和限制见[第五轮协议](docs/EXPERIMENT-005-PROTOCOL.md)及[实测报告](docs/EXPERIMENT-005.md)。全部模式的全精度数值见[结果汇总](build/evidence/feature-expansion-delivery/results-summary.json)，八组源码/脚本/配置/二进制与日志身份见[第五轮跨运行核对](build/evidence/feature-expansion-delivery/cross-run-verification.json)。

## 边界与未完成项

数值任务操作身份由 token 给出，统一入口按固定声明分派受控英文。环境外主动探索、开放任务识别与模块选择、开放式特征/结构发现、开放知识验收、开放自然语言、分块文本输出、GPU/低比特后端均未实现；固定训练网格内的主动选样与已知操作的有界知识修订已接入，边界分别见[主动选样报告](docs/ACTIVE-SAMPLING.md)和[知识修订报告](docs/KNOWLEDGE-REVISION.md)。第五轮只在人工指定的一层语法内扩展，训练内接受不提供分布无关保证。原特征推理模型的数值载荷为 112 字节，共享选择训练器持久载荷 6208 字节、完成阶段临时上界 1084 字节；新增选择性推理模型各 132 字节，共享扩展训练器持久载荷 5912 字节、完成阶段临时上界 1608 字节，两个训练器同时存在，不能只算新增训练器代表整个实验。上述数字排除对象及容器开销，均不代表实测进程内存、能耗或端到端性能。checkpoint 不含精确续训状态，文件写入无断电事务保证。日常构建只更新 `build/current`；完整研究需显式命名，经校验归档后可恢复先前的权重和配置。研究压缩包不会自动清理，长期磁盘配额仍未实现。未完成项见 [TASKS.md](TASKS.md)。
