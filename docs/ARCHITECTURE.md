# 代码分层与接口

依赖方向由外向内。`scripts/run.ps1` 为构建/实验入口，`scripts/run.py` 仅作旧参数兼容转发；日常构建枚举全部项目源、格式检查、共享闸编译及 Zan 自测，不依赖 Python。`tests/test_architecture.py` 和独立 Python oracle 作为显式研究验算保留，不进入模型运行。产物只分为 `build/current`、`build/runs`、`build/evidence`、`build/archive`，归档与恢复由 `scripts/artifacts.ps1` 校验。

| 层 | 目录 / 命名空间 | 职责与允许依赖 |
|---|---|---|
| 核心契约 | `src/Core` / `Growth.Core` | 操作空间、样本、有限数值校验、只读预测接口；不依赖上层或 JSON/IO |
| 数值模型 | `src/Models` / `Growth.Models` | 参数、前向、解析梯度与固定统计量基线；只依赖 Core、System 数值能力、Ai.Tensor |
| 训练 | `src/Training` / `Growth.Training` | batch 更新、预算计数、有限回放池；依赖 Core、Models，不依赖任务 oracle、评测或 IO |
| 任务与评测 | `src/Tasks`、`src/Evaluation` | 任务负责标签与网格；评测只接收 `ITransitionPredictor`，返回类型化轨迹和指标；均不访问模型内部、训练器或文件 |
| 应用编排 | `src/Application` / `Growth.Application` | 配置实体、阶段顺序、组装基线、调用训练与评测、输出契约；通过 `IArtifactStore` 保存结果，不引用 Infrastructure |
| 基础设施 | `src/Infrastructure` / `Growth.Infrastructure` | 配置/权重/结果 JSON 编解码与文件 IO；实现应用层存储接口 |
| 入口与验证 | `src/Main.zan`、`src/Cli`、`src/Verification` | 入口组装具体依赖、异常转退出码；验证可调用各层，不得被内层引用 |

## 核心接口

- `ITransitionPredictor.Predict(double input, int operation) -> double`：输入必须有限，操作 0..3；无训练副作用，失败抛明确异常。神经模型预测不依赖 oracle、标签或回放。精确答案表是独立诊断基线。
- `NeuralModel`：只暴露维度/架构标识、参数快照与严格恢复、解析梯度累积和一次平均梯度更新。参数/梯度数组受保护；不管理 batch 来源、回放策略、训练计数或文件。`LocalTransitionCell` 的原双参构造保留，三参构造显式选择平方输入路径，两种布局使用不同架构标识；预测特征只从输入计算。
- `BatchTrainer.Update(model, batch, learningRate, progress, optimizer)`：仅消费已经选好的样本，每 batch 一次更新；原四参调用保留为 SGD 入口。`IGradientOptimizer` 的 SGD 实现委托既有模型更新，AdaGrad 的平均梯度累积状态由训练层持有，每学习器独立且阶段间保留；模型预测不引用优化器。`WithReplay` 在训练层组装半当前/半历史 batch。各模型使用同一选样结果，避免随机流或预算差异。经验池的槽位/索引私有，对外仅提供观察、采样、统计与样本快照。
- `Evaluation.Run(predictor, collectRecords) -> EvaluationResult`：只读模型；返回每操作 MAE、组合终点/轨迹误差、成功率、越界次数和可选轨迹。训练计数与模式名由应用层关联，评测器不分派模式。
- `IArtifactStore`：保存类型化实验/预测和模型 checkpoint。JSON 仅在基础设施/CLI/验证边缘出现；旧 schema 1 权重继续可读。checkpoint 仍仅保证推理恢复。
- `OptimizerGradientFixture`：仅位于 Verification，继承局部模型以注入非有限梯度及溢出候选；用于验证 AdaGrad 后坐标失败时整次更新的原子性，不向生产模型开放梯度写接口。失败前后的权重与状态使用 IEEE 位型比较。
- `BasisTransition`：仅保存每操作的特征标识与三个系数，实现既有只读预测接口；`FeatureBasis` 只由输入计算平方、正弦或绝对值。预测器不保留训练统计或证据。
- `FeatureSelectionTrainer.Observe/Finish`：构造网格 G=8..1024 且可被 4 整除；`Observe` 只接收输入与索引精确匹配的已获取训练样本，拒绝冲突标签和已完成操作的新观察。三个 `BasisFit` 只累积非选择点；`Finish` 要求 G/4 个选择点均已出现，先评分、固定选择，再按实际获取次数重拟合；全部候选和四个模型验证后才发布。校验异常不提交部分更新。`Evidence()` 深复制已完成操作的证据，预测器不引用标签或统计量。
- `FeatureSelectionRun`：应用层负责选择训练器的编排、只读测量、类型化 `FeatureSelectionReport` 与存储调用。每个 `BasisTransition` 的推理数值载荷为 112 字节；共享训练器完整持久数值载荷为 `64*G+2112`，完成阶段的临时数值载荷上界为 `4*G+828`。不包括对象头、引用、局部算术标量和调用方报告副本，不是进程内存测量。
- `BasisCheckpointFile`：独立 schema 1，架构 `selected-basis-transition-v1`、特征库版本 1，保存四个整数特征标识、12 个有限系数与 `trainingResumeSupported=false`。加载先完整验证再恢复；`CheckpointFile.LoadPredictor` 在协议 4/5 允许此架构，保留旧神经加载/兼容接口。配置、checkpoint 与输入验证均在 CLI 写输出文件前完成。

- `SelectiveTransitionPredictor`：保留既有数值预测接口，显式增加 `Status` 与 `CanPredict` 契约；`GuardedTransition` 只保存特征上限、四个操作状态/特征标识和 12 个系数。未学习或拒绝项不能产生数值回退，域外输入停止预测。
- `FeatureExpansionTrainer`：按网格索引分为拟合、选择、确认三个互斥部分；仅基础选择失败才生成一层 `x*phi(x)` 候选。确认不参与拟合、生成、选择或重拟合，确认失败不重试。`FeatureExpansionRun` 仅负责编排、测量和存储，独立 `FeatureExpansionReport` 保存证据与工作计数，`expanded` 为整数 0/1。每个推理模型数值载荷 132 字节，共享训练器持久载荷为 `64*G+1816`，完成阶段临时上界为 `4*G+1352`；G64 分别为 5912/1608 字节，均不代表进程内存。
- `SelectiveEvaluation`：只依赖 Core 选择性预测契约，与原 evaluator 并列；模型与 oracle 分别递推，首次拒绝后保留预测前缀。`SelectiveEvaluationResult` 分开保存完整组合分母和实际前缀步数；边缘 `SelectiveJson` 将无数据指标及拒绝后缀写为 null。
- `ExpansionCheckpointFile`：独立架构 `guarded-expansion-transition-v1`、特征库版本 2，严格限定九字段，记录特征上限 3/6、状态、特征标识与系数；仅协议 5 可加载，加载完整校验后才恢复。CLI 两种限定语法的初始输入均须在 [-1,1]；合法输入递推到域外时返回成功响应、已有前缀与域外停止状态，非法命令或损坏文件仍为 ERROR/退出 1。
- `ActiveSamplingTrainer`：在固定网格和标签预算内选择下一拟合索引；状态机分开拟合与选择查询，三个候选仅用已获取拟合标签更新。策略为随机无放回、最大空间覆盖、候选预测分歧。`Finish` 根据独立选择标签发布 fit-only 系数，未完成操作保持原模型；训练器不引用 Tasks、Evaluation 或 IO。
- `ActiveSamplingExperiment`：应用层按 seed、操作顺序和三策略编排获取标签，经既有 `IArtifactStore` 保存结果及最终 `BasisTransition` checkpoint；复用只读 Evaluation，逐位检查评测无参数变化及非当前操作隔离。配置使用可选 `ActiveSamplingPlan`，JSON 仅由 `ActiveSamplingJson` 生成。详细契约见 [ACTIVE-SAMPLING-PROTOCOL.md](ACTIVE-SAMPLING-PROTOCOL.md)。
- `KnowledgeRevisionTrainer.Begin/Observe/Finish`：串行处理一个操作的一轮完整网格证据，候选复用 `FeatureExpansionTrainer`。每操作各保留最新已验证的 stored 参数与 serving 状态；旧知识通过本轮选择/确认则保留或恢复，候选通过才替换，两者均失败则只停止 serving。版本、尝试数和最近证据均为四槽固定数组；异常不部分发布，证据深拷贝，预测器不读取训练状态。
- `KnowledgeRevisionExperiment`：应用层按 `KnowledgeRevisionPlan` 的有限变化轮次获取标签，只读评测 serving，并逐位检查两个模型的非当前操作隔离和评测无更新。结果经 `IArtifactStore.SaveKnowledgeRevision` 保存，`KnowledgeRevisionJson` 复用候选证据及选择性指标序列化；最终每 run 保存 serving/stored 两个既有格式的推理 checkpoint，不保存修订续训状态。配置与主动选样互斥，详细契约见 [KNOWLEDGE-REVISION-PROTOCOL.md](KNOWLEDGE-REVISION-PROTOCOL.md)。

## 程序学习路径

`ProgramGraph` 是最多 64 节点的带类型需求 DAG，引用只指向前项，`StructuredProgram` 将选定动作与图一起复制并固定。`ProgramOperations` 提供 15 个原语的确定语义，`Execute` 与 Python 输出器只执行已选结构，不读取节点描述来选择算法。

`ProgramStudent` 实现 Core 的只读 `IProgramBuilder`，根据节点类型路由四个局部策略块，以哈希词袋评分选择动作。`ProgramStudentTrainer` 使用当前块快照执行 softmax/SGD，全量验证候选后局部发布；其他块不参与评分和更新。完整权重快照只用于保存和验收。它是受限结构操作学习器，依赖图及类型由输入提供，未学习自然语言需求分解。

`ProgramLearningExperiment` 使用课程训练并调用只读 `ProgramEvaluation`；固定任务与期望动作仅在 Tasks/Evaluation，模型不接触答案或执行反馈。课程、图、checkpoint 和报告的 JSON 在 `ProgramLearningFile`；`ProgramCoach` 为局域网 OpenAI 兼容接口适配，单次请求并校验课程示例，支持保存课程离线复现。CLI 在旧配置解析前分流独立命令，原数值实验配置保持原契约。独立验收见 `tests/test_program_learning.py`，协议见 [PROGRAM-LEARNING-PROTOCOL.md](PROGRAM-LEARNING-PROTOCOL.md)。

## typed-compositional-grammar-v1

`requirement-learning` 的数据流是：文本需求输入 → `Core` 的 `RequirementTokens`、`GrammarRule`、`RequirementExpression` → `Models` 的有界 `RequirementChart` → `BuildProgram()` 构造 `StructuredProgram`/`ProgramGraph` typed IR → 既有 `Execute` 与 `PythonSource`。`CompositionalStudent` 实现 Core 的只读 `RequirementPredictor`，Evaluation 仅经该契约预测，不依赖具体 Models 类。输入限制为 1024B、96 tokens；学生最多接纳 96 条不重复规则，pattern 最多 24 tokens，表达式最多 64 nodes，匹配搜索预算最多 200000 步（不含分词、分配、输出等全部成本）。status 0/1/2/3 分别表示 unique、unknown、ambiguous、budget；拒绝结果的 key/source 为空字符串。

`RequirementTrainer` 只校验并接纳教练提供的 40 条显式规则及 80 个示例（15 个原语各两条、3 个输入符号各两条、4 个 identity 规则）；它不自动归纳语法，也不执行神经推理。类型、槽位和绑定由 `GrammarRule`/`RequirementExpression` 验证，执行和 Python 生成复用既有 typed IR。

`Infrastructure` 以严格字段/数量/schema 校验处理 plan、course、request、checkpoint、generated 和 report；`RequirementCoach` 支持一次在线课程请求和 `curriculumPath` 离线课程读取，课程验证后才进入训练。`typed-compositional-grammar-v1` checkpoint 只保存规则并标记 `trainingResumeSupported=false`，仅支持 inference-only 恢复。

该实验的边界包括开放语言理解、算法发现、自主抽象和后台知识修订。一次 Zan 在线请求取得有效课程，最终两版构建、17 项原生检查及两版各 12 项独立验收通过；新端点在线鉴权已实测。原子 15/15、组合 24/24、行为 312/312 只证明给定显式语法内的组合，真实对照和限制见 [REQUIREMENT-LEARNING.md](REQUIREMENT-LEARNING.md)。

## 输入输出示例归纳路径

`Core.RequirementExampleLesson` 只接收给定的 `pattern`、输出类型 `type`、`slots` 及 IO，不含 `action/left/right`。课程 schema 2 固定 40 课、每课 4 例；无槽位时输入为 `[x,y,values]`，否则按槽位顺序提供。单课 `Infer` 允许 1–4 例，完整课程先全量校验形状。

`Training.RequirementInducer.Infer/Learn` 按类型枚举至多 6 个固定候选，以全部示例精确筛选；交换律操作规范为绑定 `(0,1)`，subtract 保留双向绑定，计算越界的候选被排除。`RequirementRuleInference` 保存候选总数、全部幸存候选及 unique/unknown/ambiguous 状态；只有 unique 发布为规则，其余保留诊断，不补规则或猜测。预测继续复用原 `RequirementChart` 和 typed IR，不读取示例、expected 或评测任务；checkpoint 仍只存规则，支持 inference-only 恢复。

新增 CLI `requirement-induction CONFIG DIRECTORY`，runner 为 `scripts/run.ps1 -Experiment -RequirementInduction`。`Infrastructure.RequirementCoach.FetchExamples` 支持一次在线请求或离线课程，先保存原文，再由 `RequirementFile.ParseExampleCourse/SaveExampleCourse` 严格校验与保存；应用层 `RequirementInductionExperiment` 编排归纳及只读评测。`SaveInductionReport` 使用 `learningProtocol=finite-primitive-induction-from-input-output` 与 `memorizationProtocol=exact-sentence-lookup-from-inferred-rules`，保存逐课候选诊断及三对照结果。完整句 lookup 从已接纳的 inferred rules 实例化，是继承其语义的乐观对照，不是独立 labels 基线。

本轮一次在线请求 HTTP 200、`finish_reason=stop`；40 课、160 IO 共枚举 182 个候选，40 课全部 unique。固定原子 15/15、组合 24/24、拒绝 8/8、行为 312/312；lookup 原子 14/15、组合 0/24、行为 112/312，完整句重叠 14。127 源格式检查、两版构建及各 15 项原生归纳检查、Python `--self-test` 19 项、两版各 28 项独立验收均通过且无跳过；目录依赖 7 项、13 个 Python 文件语法检查通过。结果见 [REQUIREMENT-INDUCTION.md](REQUIREMENT-INDUCTION.md)，冻结契约见 [REQUIREMENT-INDUCTION-PROTOCOL.md](REQUIREMENT-INDUCTION-PROTOCOL.md)；这些成绩仅覆盖固定候选及给定类型语法。

## 有界复合方法归纳

`Training.RequirementMethodInducer` 用课程给定的槽和类型枚举零至两步原语树，并以输入输出证据排除候选。`Core.RequirementMethodTerm` 表示带类型的槽位程序，提供后序编码、合法性检查和绑定。每个槽都必须被引用，允许重复引用。唯一两步体进入扩展规则库，短解、多解和无解留在实验报告。

签名追加的双整数见证课程把有类型候选范围扩到三步，先用课堂示例排除候选，再用 `RequirementExpression` 的结构遍历校验唯一候选在独立父程序中的槽位和消费关系。不同见证可用不同实际操作数和参数排列。发布前用独立留出结构核对语义和逐规则消融。执行及导出通过相同的类型化原语保留中间值约束。

`RequirementMethodExperiment` 用已归档 v1 规则库生成基线和扩展学生，复用只读评测。`RequirementFile` 在 v2 checkpoint 中并存旧六字段规则和新 `body` 规则。`requirement-generate` 恢复两种版本，通过 `GrammarRule.Bind` 将匹配到的类型化子表达式代入方法，再用原 IR 执行或生成。运行时没有课程示例或答案数据。

首轮离线课程发布五条方法，迁移结构为 6/8。复验在候选枚举中用平方代表同一整数槽的乘法，按原课程发布六条方法，达到直接调用 6/6、迁移 8/8、拒绝 5/5、执行 112/112。两版各 21 项独立验收通过，旧 47 题及 312 个执行用例继续全部通过。平方差仍保留两个绑定候选。首轮与复验的证据见 [复合方法实测](REQUIREMENT-METHOD-LEARNING.md)。

## 组合规则按需读取

`requirement-index-build` 将 v1/v2 JSON 推理快照转换为索引格式版本 1 的 `.rgi` 文件。`Infrastructure.RequirementIndexFile` 为每条规则选择全库出现次数最少的字面词作锚，频率相同取规则内首次出现的词。每条规则至少有一个字面词，完整匹配必然包含其锚点。磁盘目录按锚点散列分桶，桶内保存原始规则序号、完整锚点和规则 JSON。

`requirement-generate` 以 `.rgi` 后缀进入 `RequirementIndexPredictor`。它分词一次，按请求词读取目录项和数据桶，核对完整锚点并按规则原序恢复候选，再调用同一个 typed chart。读取上限为每桶 2 MiB、每请求 4 MiB 且最多检查 8,192 条记录。超限返回 status 3 并丢弃所有候选。头和访问到的目录项、读入桶均检查边界及校验和。索引生成后通过同卷硬链接发布，已有路径会拒绝覆盖。

旧 JSON 路径仍全量恢复最多 96 条规则。索引上限为 250,000 条。索引和旧路径共享匹配与生成语义，但计数取决于实际参与匹配的规则，预算拒绝的时机也可能不同。

## 有界列表策略学习

`Models.ListRequirementParser` 将输入类型、筛选、输出、长度、空间、保留位置和生成目标合成 `Core.ListRequirement`。`ListSignPredicate` 将筛选表达式归约为正、零、负的集合，逻辑取反和 `drop` 取补集，`and` 取交集，`or` 取并集。没有频次约束时，`Application.ListSolver` 读取 `Core.ListKnowledge` 的一个长度桶，并按空间约束构造按首次或末次位置保序的去重计划。

计数约束进入同一个带类型的 `Core.ListFrequency`。全表频次子句生成 `Whole` 区间，可配首次或末次代表位置。第 N 次（N ≥ 2）子句生成 `Prefix` 单点区间 `[N, N]`，用既有 `FirstOccurrence` 标识正向遍历。`ListRequirement` 要求 `Prefix` 正向遍历。`ListRequirementParser` 拒绝在同一请求中同时指定 `Whole` 和 `Prefix`，状态为 2，原因为 `Conflicting clauses for count scope`。`Prefix` 的计数包含当前位置，`ListProgram` 按命中位置依次输出。`list-solve` 的结构化 `requirement` 由 `ListLearningFile` 校验并转换为同一 `ListRequirement`，允许 `Prefix` 使用连续闭区间。文本解析和结构化入口都调用 `ListSolver` 的带类型求解方法。

两种计数作用域均由 `ListSolver` 构造 `algorithm: 3` 的 `ListPlan`。`ListFrequencyPlan` 根据作用域、区间、声明长度和空间上限确定饱和点与扫描或字节表。现有 checkpoint 仍提供 `version`，其长度桶选择只用于基础去重。`ListProgram` 和 `ListProgramSource` 共用计划，分别执行原生行为和生成独立的 Python 或 Zan 源码。计数与选型均为手写的带类型原语。`Infrastructure.ListLearningFile` 在响应的 `plan.frequency` 中写入 `minimum`、`maximum`、`saturation` 和 `counter`，`Prefix` 另写 `"scope": "prefix"`，`Whole` 沿用省略 `scope` 的格式。

`Training.ListPolicyTrainer` 对照固定构建集与确认集，验证扫描和位图的结果及工作计数。Schema 2 的 `Training.ListActiveTrainer` 加入延迟位图，根据初始实测对探测池评分，在固定预算内测量分歧最大的一条，再由独立确认集比较候选与旧策略。`Infrastructure.ListPolicyWorker` 启动真实后台线程，通过锁与信号量返回候选。`ListLearningRun` 在收到并核对候选前用旧快照处理请求，随后按验证结果决定使用哪个版本，再执行只读对照。`ListLearningFile` 负责严格的 JSON 契约。CLI 提供 `list-learning`、`list-solve` 和 `list-benchmark`。契约与验收见 [列表策略学习](LIST-LEARNING.md)。

前缀方法快照发布时，`Infrastructure.ListPrefixMethodFile` 调用 `Evaluation.ListPrefixMethodEvaluation` 验证指定方法，再以硬链接发布新文件。求解时，CLI 从显式路径加载快照，将带类型的方法版本传给 `ListSolver`。`ListFrequencyPlan` 根据快照和请求约束选择扫描、字节表或压缩表。`list-method-induce` 从带类型的前缀规格推导最小计数位宽，由同一发布流程验收。求解和基准将实际输入长度传入计划构造，v4 和 v5 用它估算扫描工作上界。v5 选中扫描时启用长度短路和相邻计数复用。计数饱和点依据声明规格，原生执行和两种源码导出读取同一计数计划。回滚使用旧快照路径。[方法快照契约与验收](LIST-LEARNING.md#发布和回滚前缀计数方法)

## 统一入口与表达式方法发布

`AgentCli` 将 `task-solve` 交给 `Infrastructure.TaskRoutingRun`。`ListRequirementParser` 识别完整的整数列表声明和末尾的 `Then compute` 子句。单模块请求仍调用 `ListSolver.SolveParsed` 或 `RequirementFile.Predict`，响应包裹对应旧入口的结果。表达式快照按后缀读取 JSON 或 `.rgi`，可选 `listMethod` 仅用于有效的前缀计数计划。模块拒绝保留在 `result.status`，文档和所需文件错误由 CLI 转为退出 1。

`TaskSnapshotStore` 在持有跨进程写锁时从模块配置导入已发布的表达式索引与列表组件，验证后提交版本清单。启用或回滚时校验全部组件，再通过同目录原子替换更新 `active.json`。`TaskModules` 从一次读取的版本指针解析路径和预期摘要，只将通过验证的组件字节送入现有解析器。同一请求的全部阶段共享一个版本，历史版本供运行中的读取与回滚使用。v3 头保存在版本目录，其祖先按摘要保存在快照根目录。导入先校验源头，再保存缺少的祖先。启用和求解从存储根目录解析父链。Windows 的验收边界为并发可见性和进程中断恢复。[快照发布契约](TASK-SNAPSHOTS.md)

组合请求在执行前构造 `Core.ListExpressionProgram`。`ListSolver.Plan` 复用列表策略选型，表达式预测构造经原图契约校验的 `StructuredProgram`。组合程序只接受输出有序整数列表的 Python 列表计划，以及引用 `values` 且没有 `x/y` 的表达式图。Zan 执行把 `ListExecution.items` 传给表达式，Python 发射器从同一计划和图生成一个 `solve(values)` 入口，检查中间列表长度和各运算节点的值域。规则匹配和源码发射均不以样例答案作为输入。组合 v1 支持一条列表到表达式的有类型数据流。[组合接口与边界](REQUIREMENT-METHOD-LEARNING.md#列表与表达式组合)

schema 2 由 `Infrastructure.TaskGraphRun` 解析阶段、解析文本并取得实际端口。`Application.TaskGraphProgram` 在执行前校验全部阶段的引用方向和结果类型，按顺序复用 `ListSolver`、`ListProgram` 和 `StructuredProgram`，从同一计划和表达式生成 Python。列表与表达式各自保留输入域，跨阶段列表长度由接收方检查。图内多个表达式阶段共用一个预测器，正式索引从同一份已校验字节读取。列表及前缀方法按需加载。区间进入 `Core.ListRequirement`，`ListPlan` 将同一闭区间交给原生执行和两种源码导出。[任务图契约](REQUIREMENT-METHOD-LEARNING.md#多阶段任务图)

记录任务由 `Infrastructure.RecordTaskRun` 校验请求和方法文档。`Models.RecordRequirementParser` 用运算优先级构造分组、求和与筛选表达式，按固定用途顺序绑定字段槽位。`Core.RecordMethod` 将旧版方法解码到同一后缀表示，构造时检查类型、中间值范围与满容量求和界限。版本 4 在完整声明域内证明除数非零。版本 5 由 `Core.RecordMethodFlow` 传播字段区间与非零约束，按布尔短路顺序验证谓词并将通过筛选的字段域传给聚合校验。原生执行从验证后的后缀表达式生成短路跳转，方法文档只保存表达式。`Core.RecordProgram` 校验绑定，计算 64 位键和总和并生成 Python。`Application.RecordMethodSelection` 调用 `Evaluation.RecordMethodEvaluation` 的独立参考计算校验分组候选，使用固定合成负载计时选优。`Infrastructure.RecordMethodLibrary` 根据方法结构哈希读取或原子提交经过验收的策略及其计时记录。条目只存槽位、谓词、聚合结构和验收资料。解析与绑定不使用样例记录。版本 2 由 `Application.RecordMethodExtraction` 进行常量折叠、恒等式化简和槽位规范化，保留依赖筛选的证明版本。`Infrastructure.RecordVerifiedRun` 先核对调用方验收用例，再由 `Application.RecordWorkloadSelection` 验证候选、度量代表性负载并选择满足资源预算的策略。有界 `Infrastructure.RecordPolicyLibrary` 按方法和测量协议保存条目，同键提交收敛，超过容量时淘汰最早条目。读取目录时按兼容测量上下文及投影行摘要索引逐负载证据。`RecordWorkloadSelection` 复核命中负载的结果和工作，再把旧计时和新测量按当前策略加权。已验收的记录条目可携带筛选方法名。`RecordMethodExtraction` 按谓词中的字段顺序提取参数类型和后缀定义。`RecordRequirementParser` 通过 `IRecordFilterSource` 加载已发布定义，将当前字段绑定到参数并展开到新程序。类型、范围和资源检查按展开后的完整程序执行。同名定义在目录读取和加锁提交时检查一致性。硬预算模式合并样例和验收的候选工作峰值，再结合代表性负载选型。`RecordProgram` 将两个操作上限写入导出源码，目录继续复用同一测量协议。[记录程序契约](RECORD-PROGRAM.md)

记录程序完成验收及选型后，`RecordPolicyLibrary` 标记直接文本构造且未引用目录筛选方法的条目。`RecordMethodExtraction` 在已验证的后缀代码上找出包含字段的布尔子树，按首次出现的位置为字段重新编号。`Infrastructure.RecordFilterDiscovery` 从当前目录快照去重外层谓词，为两个独立外层都支持的片段生成结构标识。加载片段使用与命名谓词相同的 `IRecordFilterSource`。调用方的条件、字段、结果和负载仍由完整程序的验证和选型流程处理。见证标记与策略条目一同提交，片段索引随源条目淘汰而重建。`RecordFilterShape` 为已验证的布尔子树生成有限等价签名，记录规范化前后的参数顺序。记录入口按签名找到仍有见证的定义，将它绑定到当前方法槽位，再验证完整后缀程序。自动替换使用包含原谓词的独立参考计算验收，并将替换后的程序交给当前策略选型。[自动提炼契约](RECORD-PROGRAM.md#自动提炼已验收的子谓词)

schema 4 的记录教学由 `TaskGoalRun` 接收短语和字段角色。`RecordVerifiedRun` 通过独立样例验收后，交由 `Infrastructure.RecordFilterLesson` 在原生类型化程序中定位唯一布尔子树，并按角色次序重排槽位。`RecordPolicyLibrary` 将短语和槽位纳入条目标识，在策略通过且取得写锁后随见证写入。`Infrastructure.RecordFilterPhrases` 从目录重建两词开头索引，要求相同定义得到两个规范化外层谓词的支持。`RecordRequirementParser` 在筛选表达式构造时通过 `IRecordFilterSource` 匹配短语，检查角色类型并展开子树。完整程序交给验收器核对期望和代表性负载。消费程序无见证标记，源条目淘汰后索引重新计算支持数。`RecordCourseRun` 将单次教练提案的字段角色与本地见证按 ID 配对。`RecordVerifiedRun` 复用记录求解验收流程，把通过的条目暂存于内存。`RecordPolicyLibrary` 核对各见证的独立性与定义一致性，在目录锁内复读和合并，然后一次替换目录。[课程与短语契约](RECORD-PROGRAM.md#批量教练课程)

schema 3 由 `Models.TaskTextParser` 识别列表、表达式和条件阶段，`Application.TaskTextPlanner` 按已解析阶段类型将结果引用绑定到图端口。规划器在先前阶段中枚举隐含来源，列表按输入类型筛选，表达式按端口和语法筛选。`Then` 表达式按完整文本、一个尾部空位、两个尾部空位、一个句中空位、两个含句中位置的空位尝试解析。补出的词元与引用交给同一个图表解析器，两个操作数分别枚举来源并共享阶段的解析缓存和请求预算。表达式预测把引用作为带类型的叶输入加入同一语法解析表，按结果类型保留最多两个不同结构，索引只查询余下的文字锚点。规划器按已处理阶段的输出类型序列合并前缀，保存一个代表和最早结构或连线分歧点。条件阶段在同一前缀下分别解析测试表达式和两臂，共用请求的解析预算。它只组合整数测试和类型相同的两臂，每部分按结果类型保留至多两个不同结构或连线。完整的原文条件优先。原文无法延伸任何前缀时，分支内尚无解析的表达式可用先前的顶层结果或当前作用域的局部结果补一个尾部操作数。补全沿用图表解析，写出的 `the result` 仍在顶层结果中选源。后续约束按类型淘汰候选。如果一组顶层 `Then` 补全无法延伸到完整图，规划器恢复最近一次补全前的候选，继续尝试下一优先级，并复用已有的原文解析缓存与剩余预算。完整图确认唯一后才构造程序。`Application.TaskGraphProgram` 在执行前验证两臂的引用，按整数符号测试只执行选中臂。分支块把中间结果限制在局部作用域，循环把同类型结果经独立端口送回循环体。规划器先在所有可达的种子上下文中解析原文循环体。原文无解析且种子有类型时，将缺失的尾部操作数绑定到循环累积值，由同一图表解析器检查语法和结果类型。Python 导出使用相应的分支与迭代语句。`Infrastructure.TaskTextRun` 按需打开该请求的组件，将完整任务图交给现有执行器，响应提供类型、约束、连线及结构键。schema 4 经 `Infrastructure.TaskGoalRun` 按输入契约选择文本任务图或记录模块。可选的 `Models.TaskGoalIntent` 从受控文字提取领域、最终结果类型、记录计数预算和验收样例。入口核对输入形状及重复声明的预算，将文字样例转换为与 `acceptance` 字段等价的用例，交给任务图或记录验收器。记录样例中的 JSON 行和分组数组保留原文字面量，由输入边界解析并按声明的字段类型和分组结果校验。所需结果类型参与最后一段 `Then` 的补全搜索，只有兼容候选才能结束当前补全层次，最终仍按该类型检查完整图。验收期望由执行边界读取，规划器只消费文本、类型和知识规则。[文本输入契约](REQUIREMENT-METHOD-LEARNING.md#从文本推断任务图)

schema 5 由 `Infrastructure.TaskFunctionText` 将受控文字转换为具名函数声明。`Infrastructure.TaskFunctionRun` 统一处理文字及结构化请求，按作用域将名称绑定到参数、阶段、局部值或循环携带值，调用图按依赖顺序完成绑定并拒绝递归。`Application.TaskGraphFunction` 保存已验证的函数和静态执行预算。`TaskGraphProgram` 让每次调用持有独立帧，从同一绑定图执行样例及生成 Python。构造完成后由入口读取和校验验收期望。[函数构造契约](REQUIREMENT-METHOD-LEARNING.md#构造带函数的任务程序)

`RequirementMethodPublication` 读取离线课程和 v1 基线，复用 `RequirementMethodExperiment` 归纳候选，规则总数上限为 96。应用层要求新方法非空，并通过课程之外的 `RequirementMethodTasks` 和旧 `RequirementTasks` 的原生结构、行为及拒绝检查。逐个移除新增方法，要求至少一个原先接受的方法题无法再得到预期结构，以确认该方法确实被覆盖。`RequirementIndexFile` 在目标目录下写入并刷盘版本 2 暂存索引。读取器计算完整文件的 SHA-256，并从同一份内存快照重跑两组原生任务。`RequirementExportGate` 启动显式配置的可信 Python 验证器。验证器通过同一 Zan 可执行文件逐题从固定摘要的暂存索引生成 Python，校验 AST 后与独立 oracle 比对行为。发布进程检查回执，可由 `RequirementPublicationSigner` 使用部署方授权的私钥签署绑定索引格式、验收协议和摘要的消息，再复核暂存摘要并以同卷硬链接创建 `.rgi`。消费方可在可信配置中固定摘要，或使用 `RequirementPublicationSignature` 和本地公钥列表验签。两种模式均对内存中的同一索引快照校验和预测。普通加载仍逐页读取版本 1 或 2。回滚可切换到上一份发布件及其对应摘要或签名，也可显式关闭严格加载后切回旧索引或基线 JSON。

`requirement-method-extend` 可发布完整 v2，或发布只含新增规则的 v3 稀疏段。每段保存父摘要和排序的非空目录项，祖先文件与锚点保持原样。`RequirementIndexReader` 用经过摘要或签名验证的头文件定位父链，逐层校验并使用同一份内存字节完成查询。候选按祖先到子段的顺序映射为全局序号后交给同一个类型解析器。查询预算由所有段共享。增量发布前仍完整恢复父规则并运行累积验收。

`TaskLearningRun`、`TaskLearningJob`、`TaskLearningQueue` 与 `TaskLearningInbox` 编排基于任务缺口的有界学习。`TaskLearningConfig` 校验已签名父索引、累积验收账本及 1–16 个候选主题；每个 `TaskLearningTopic` 可显式声明 `pattern` 与 `type`，也可省略二者进入自主分解模式。`TaskLearningBatch` 对父索引上 `status == 1 && clarification == "unresolved"` 的失败阶段提取普通、条件和循环表达式，标记已知引用并按词长由短到长枚举非引用前缀 `<prefix> {0}`，用临时单槽规则试规划完整目标以剥离已掌握的外层与内层规则。在最小残差跨度上唯一修复目标的模板，再将批次各请求与留出任务的类型位掩码做交集统一；跨度或输出类型无法唯一确定时不计入胜选。达到至少两个不同规范化任务支持且无平票的主题绑定推断出的 `pattern` 与 `type`，经可选的 `TaskLearningRetrieval` 多源公开资料检索、受限教练示例生成、`RequirementMethodInducer` 归纳、保持与留出校验后，通过 `RequirementMethodPublication.Extend` 签发 v3 增量索引。发现与规划全程不读取样例期望值。

独立 Python 从子进程调用发布和求解命令，核对旧入口兼容性、生成行为、发布拒绝及快照回滚。运行时只依赖 Zan；原生发布门槛在命令内部执行。[使用与验收](REQUIREMENT-METHOD-LEARNING.md#统一求解与离线发布)

## 改造顺序与验收

1. 原位迁移、收拢契约、分离职责；使用原始 `config/experiment.json` 完整构建运行，对照 `build/final-experiment` 的全部预测、最终指标与参数，要求行为不变。
2. 通过后才加入第二轮局部模型、二次非线性任务和强基线；协议见 `docs/EXPERIMENT-002-PROTOCOL.md`。
3. 两种构建均运行梯度、回放与跨进程恢复；Python 独立复算 oracle/模型/指标。拒绝损坏输入，保留各 seed/顺序的失败与原始产物。
4. 第三轮在训练层加入显式优化器契约，保留旧 SGD 运算与随机流；协议见 `docs/EXPERIMENT-003-PROTOCOL.md`。独立检查平方模型和 AdaGrad 后，用同一二进制对第一轮及第二轮两环境做精确历史回归，包含第二轮阶段权重。`scripts/analyze.py` 仅在验收后离线读取权重生成误差诊断，不参与训练或选参。
5. 第四轮按 `docs/EXPERIMENT-004-PROTOCOL.md` 在固定候选库内使用训练证据选择；预测模型与选择器分离。先通过 `--selftest-only` 预检，再运行两组新任务；独立 Python 从获取计数重建拟合、选择与重拟合，检查全部阶段及恢复产物，最终对协议 1/2/3 做精确归档比较。

6. 第五轮按 `docs/EXPERIMENT-005-PROTOCOL.md` 增加有界生成、训练内确认和明确拒绝，原 15 模式及输出契约保留。新评测独立报告覆盖率、条件误差与全部组合分母的成功率；Python 重建三分证据及拒绝轨迹，最终对六个旧配置进行精确历史回归。

已有混合职责通过局部拆分隔离，复用 SDK。列表策略实验在单个 CPU 进程内使用后台验证线程，其余路径沿用各自的实验协议。
