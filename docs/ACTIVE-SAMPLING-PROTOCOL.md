# 固定预算主动选样契约

本功能比较标签获取策略，使用已有的三特征推理模型，不改变前五轮协议。此契约与 `config/active-sampling.json` 在首次运行前确定；运行后不依据成绩修改规则、预算、并列容差或评测。新命令为 `active-sampling CONFIG DIRECTORY`，由 `scripts/run.ps1 -Experiment -ActiveSampling` 编排。

## 功能与分层

- `Training/ActiveSamplingTrainer` 只接收网格大小、预算、策略、seed 和实际获取的 Sample。它负责选样、三候选拟合与选择，不接收规则、评测器或未来标签。
- `Training/ActiveSamplingDecision` 保存已获取的索引、三候选选择 MSE、选中特征及 fit-only 系数；证据数组与模型独立。
- `Application/ActiveSamplingPlan` 验证预算，`ActiveSamplingExperiment` 调用训练标签接口、只读评测和存储接口；`ActiveSamplingRunResult`、`ActiveSamplingResult` 承载结果。
- `Infrastructure/ConfigFile` 解析可选 activeSampling 对象；`ActiveSamplingJson` 序列化结果。最终模型复用 `BasisTransition` 与原 checkpoint 格式、evaluate/predict 命令。
- `Verification/ActiveSamplingChecks` 检查状态机、边界及失败原子性；`tests/test_active_sampling.py` 独立复算选样、拟合、指标及跨进程恢复。

## 预算与状态机

支持 G=16..1024；每操作 V=4..floor(G/4) 个选择标签，F=4..G-V 个拟合标签。配置须为 protocol 5 且包含 activeSampling；它不改变旧 experiment 命令。正式比较固定 G=64、F=16、V=8。

每操作固定选择索引 `floor((2*j+1)*G/(2*V))`，j=0..V-1。拟合池为其余网格点。先获取 F 个不同拟合标签，再获取全部 V 个选择标签；选择标签不进入拟合统计。每次运行四操作恰好 4*(F+V)=96 个标签，三种策略分别计费，无免费试查。

状态机为 Begin(operation) → NextFitIndex/ObserveFit 共 F 次 → NextSelectionIndex/ObserveSelection 共 V 次 → Finish。重复读取 pending 索引不消耗随机数；无效观察不消费 pending 或部分更新拟合。活动中不能再次 Begin，已完成操作不能重学；未完成预算不能 Finish。

## 三种策略

三种策略共享四点初始化：第 k 次目标为 `floor(k*(G-1)/3)`，k=0..3；从尚未获取的拟合池中选最近索引，距离相同取较小索引。

之后每次查询前：

1. uniform：`Random.Seeded(seed+1000)`，在剩余拟合池中按升序索引的随机秩无放回选取。每个策略/seed/order 独立 RNG，跨操作保留。
2. coverage：选择到已有拟合索引的最近距离最大者，平局取较小索引。
3. disagreement：用当前已获取标签分别拟合 square、sine、absolute 三候选，在每个剩余点计算三预测的 max-min。按索引升序扫描，只有 `score > best+1e-12` 才替换。

每次拟合观察后分别更新三个 BasisFit；第四点起求解三个候选，前三点不求解。沿用原三参数模型 `b+s*x+a*phi(x)`、正常方程及边界检查。拟合只使用已获取标签，样本权重均为 1。

F 点完成后，在 V 个选择点计算三个等权 MSE。由候选 0 开始，只有 `MSE[k] < MSE[selected]-1e-12` 才替换。最终模型保存选中候选的拟合系数，不将选择标签重拟合。无拒绝或六候选扩展；库外规则保留近似误差。

## 比较与验收

固定 seeds 101/202/303/404/505、forward/reverse 两顺序、三策略，共 30 runs；每个 run 四阶段及最终都在独立评测网格只读测量。规则、训练/评测网格和组合用例沿用第五轮 A，以隔离标签获取策略；本比较不能证明未知环境迁移。评测不改变模型、拟合、选择、RNG 或预算。应用逐位检查评测参数不变，以及完成当前操作时其它参数块不变。

评测起点为 `-0.97+1.94*(i+0.5)/60`，长度 2..8、每长度最多 320 条组合，组合成功阈值 0.05。保留全部 seed/order 和失败结果，不以成功率为优化目标反向调参；主动策略可以不优于 uniform。

产物只保存 results.json、30 个最终 basis checkpoint，以及构建入口规定的配置、清单、自测和合并日志，不保存阶段 checkpoint 或全量预测。独立验算从原配置、已获取索引重建三个候选、选择、四阶段及最终指标，并对所有最终模型进行跨进程恢复。临时预测与损坏输入夹具在验收结束后清理。

交付前统一运行 SDK 格式化/检查、开发与发布构建、两版 Zan 自测、独立 Python oracle/指标验算和 checkpoint 恢复。保留既有数值梯度与固定容量回放自测；不将新增主动策略的结果解释为通用智能、自然语言能力或能耗优势。
