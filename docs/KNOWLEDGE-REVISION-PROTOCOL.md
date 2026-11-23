# 有界知识修订契约

本功能在操作身份已给定、固定训练网格的环境中处理规律变化。范围是更新、保留与停止使用已失效的数值规律，不是开放知识库或语言模型。协议与 `config/knowledge-revision.json` 在首次运行前固定；不按成绩调整阈值、候选、场景或预算。

## 功能与文件布局

- `Training/KnowledgeRevisionTrainer` 管理每操作的最新已验证知识、服务状态、版本、尝试次数和最近一次证据；`KnowledgeRevisionDecision` 是可深拷贝的单次结果。
- 候选训练复用 `FeatureExpansionTrainer` 的基础三候选及一层扩展流程、选择门槛、重拟合与确认，使用 expanded 模式。原训练器和 GuardedTransition 预测公式不改。
- `Application/KnowledgeRevisionPlan` 验证变化任务；`KnowledgeRevisionExperiment` 按轮次和操作顺序获取标签、评测并经 IArtifactStore 保存结果。结果实体分别为 KnowledgeRevisionResult、KnowledgeRevisionRunResult、KnowledgeRevisionRoundResult。
- `Infrastructure/ConfigFile` 复用同一规则解析；`KnowledgeRevisionJson` 复用已有候选证据与选择性指标序列化。CLI 为 `knowledge-revision CONFIG DIRECTORY`，构建入口为 `scripts/run.ps1 -Experiment -KnowledgeRevision`。
- `Verification/KnowledgeRevisionChecks` 验证状态机及固定容量，`tests/test_knowledge_revision.py` 独立重建候选、旧知识评分、发布决策和评测。

## 输入与状态机

训练网格 G=8..1024 且可被 4 整除，阈值须为有限非负数。固定四个操作，每次只能有一个活动修订：Begin(op) → Observe 全部 G 个不同网格点 → Finish。只接收当前操作、精准网格输入和有限标签；重复网格点明确拒绝。无活动、重复 Begin、缺失标签、非法数值均失败且不得部分发布。

拟合、选择、确认仍按 index%4 分区：>=2 拟合、==1 选择、==0 确认。所有实际查询均计费；确认不参与候选生成、选择或重拟合。候选验证失败是正常拒绝结果，不自动重选、查询或调阈值。

每操作保留一份 stored 最新已验证知识，以及 serving 当前允许预测的状态。服务模型和 stored 均复用 GuardedTransition6。预测只读取状态、特征和系数，不访问训练器、证据、规则或标签。

## 发布决策

候选固定后，在本次获取的同一组选择点与确认点上分别计算 stored 的 MSE 和最大绝对误差，不增加查询。双门槛固定为 MSE<=1e-6、max<=0.003。按以下优先级决策：

1. stored 存在且选择、确认均过门槛：outcome=0 kept，保留 stored 原参数及版本；serving 恢复该参数块，即使此前拒绝也可重新启用。
2. stored 不适用或不存在，候选通过：首次 outcome=1 learned，否则 outcome=2 revised；版本加一，只替换当前操作的 stored 和 serving。
3. 两者均不适用：outcome=3 rejected，stored 和版本不变，serving 当前块变为 status2、feature-1、零系数，停止输出已失效规律。

每次正常 Finish（包括拒绝）尝试数加一；异常不增加版本、尝试或最新证据。完整快照、数值边界和所有待分配数组在首次发布前验证。其它操作的状态、特征、系数位型保持不变；模型对象身份稳定。候选已完成而后续评分失败时重试复用该候选，不重新拟合或清空标签。

## 有界保留

versions[4]、attempts[4]、latest[4] 固定容量。latest 每操作只保存最近一次决策，最大四条，返回给调用方的证据为深拷贝；无失败列表和无限增长的版本历史。每次修订只持有一个候选训练器、G 个 seen/target；成功或正常拒绝后释放候选及缓存。调用方实验结果按显式有限轮次保存，不属于模型训练状态。容量不随修订次数增长，不代表零分配或实际进程内存测量。

本版本只保存 serving/stored 推理权重；versions、attempts 和训练缓存未存 checkpoint，不能精确续训。旧验证知识仅保留最新一版，已经成功替换的更早参数被淘汰，不支持任意历史回滚。

## 固定比较

配置使用 protocol5 的网格/评测定义、初始任务和 knowledgeRevision.rounds（1..7 个额外任务）；与 activeSampling 配置互斥。正式运行 G64，5 seeds（101/202/303/404/505）、forward/reverse，共10 runs。每操作每轮查询全部64点一次，查询顺序为 Random.Seeded(seed+3000) 的 Fisher-Yates 置换；随机流跨操作和轮次保留。

四轮为 initial、stable、drift、recovery；每轮256标签，每run1024标签。initial包含 square、cubic、sine、absolute 四条库内规则；stable重复原规则；drift将op0改为input-sine、op2改为square+sine混合、op3改为input-absolute；recovery只将op2恢复原sine，其余保持drift规则。具体系数以冻结JSON为准，不由模型或训练器读取规律类型来决策。

评测起点与训练网格互斥，60起点、长度2..8、每长度最多320组合、成功阈值0.05。每轮只读评测serving；拒绝后缀null，分开报告覆盖率、条件误差与全部组合分母的整体成功率。不得把条件100%当作全部任务成功。

产物只保留每轮结果/决策摘要和每run最终两个推理checkpoint，共20个；不保存全量预测或每步模型。独立验算从各轮配置与计费标签重建候选和incumbent评分，检查版本、拒绝、恢复与最终模型；所有最终权重必须跨进程恢复。真实失败证据保留，临时夹具清理。前五轮与主动选样协议不变，不为本功能重跑无关完整实验。
