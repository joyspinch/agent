# 实验 003：固定预算下的非线性特征与优化对照

本协议在第三轮训练前固定。实验 001/002 的配置、权重和结果保持只读；不按第三轮评测结果调参、挑选种子或提前停止。上一轮已经揭示二次任务学习不足，本轮仍属针对该已知任务族的诊断，不是新的开放领域泛化证据。

## 问题与对照

局部参数隔离使旧操作不再受后续训练干扰，却没有保证首次学习准确。小幅初始化下 tanh 接近线性，加上输出头从零开始，曲率学习可能缓慢；现有结果不能据此断言函数族无法表达任务。本轮区分同一网络的优化差异，以及显式平方特征与宽度共同改变的效果。

核心四格：

| 模型 | 隐藏宽度/操作 | 参数总数 | SGD | AdaGrad |
|---|---:|---:|---|---|
| 原局部残差 tanh | 12 | 148 | local-sgd | local-adagrad |
| 带平方输入的局部残差 tanh | 9 | 148 | square-sgd | square-adagrad |

带平方输入的公式为 `next=x+c[op]+sum(v[op,j]*tanh(a[op,j]*x+b[op,j]+d[op,j]*x*x))`。每操作 `4L+1=37` 参数，共 148。a/b/d 按 operation、j 的顺序各从 seeded RNG 在 [-0.35,0.35) 初始化，v/c 为零；原局部和共享模型的初始化不变。每种架构的优化器对照使用逐位相同的初始参数、相同当前 batch。所有模型初始预测为 identity。

平方特征由输入计算，不访问 oracle、标签或回放。它明确偏向多项式任务，宽度也由 12 变为 9；该对照不能把改善纯粹归因于平方特征，不能说明通用表征学习更强。同一网络的 SGD/AdaGrad 对照可检验所选优化规则的影响，但不代表充分搜索所有优化方式或表达能力上限。

保留上一轮全部八种模式 frozen、sgd、replay、memory、affine、local-sgd、local-replay、quadratic，追加 local-adagrad、square-sgd、square-adagrad。共 11 模式、8 种神经方案。新增三种训练方案均不使用回放；不新增平方特征回放或更大模型对照。

## 预算与优化契约

- seeds=101/202/303/404/505，正反顺序，共 10 次运行。每阶段 256 次更新，batch=16，学习率 0.025，训练网格 64 点；每运行 16,384 标签查询，每个训练方案 1,024 次更新、16,384 个梯度样本。训练 RNG=seed+1000，回放 RNG=seed+2000；经验池容量 128。
- 所有学习器消费同一当前 batch，原两种回放模型消费统一选好的半当前/半历史 batch。全部模型更新后才插入当前标签。新增模式不消耗额外标签，也不改变原随机流。
- SGD 沿用原更新运算顺序。AdaGrad 对 batch MSE 梯度先平均：`g[i]=sumGradient[i]/count`，`s[i]=s[i]+g[i]*g[i]`，`w[i]=w[i]-learningRate*g[i]/(sqrt(s[i])+epsilon)`，epsilon 固定 1e-8，在根号外。不使用动量、衰减、裁剪、正则、调度、额外更新或试探标签。
- AdaGrad 每学习器独立持有 P 个 double 累积量，初值零，不按阶段重置；零梯度参数及其状态不变。参数数量错误、空 batch、非正/非有限学习率、非有限状态或更新必须显式失败。
- 优化器接口与状态属于 Training；模型只暴露既有参数/梯度契约。预测不依赖优化器，checkpoint 仍只保存推理权重，不能恢复 AdaGrad 状态或精确续训。

## 新评测集合

规则沿用第二轮二次环境，q/s/b 分别为 (0.30,0.35,0.15)、(-0.25,-0.30,-0.20)、(0.35,0.20,-0.10)、(-0.20,0.45,0.05)。保持 quadratic 强基线；不以网络必须胜过基线作为实现验收条件。

评测起点改为 `-0.97+1.94*(i+0.5)/40`，共 40 点，与 64 点训练网格及第二轮 32 点评测起点均不重合。组合长度 2..6，每长最多 192 个唯一序列，共 656 个组合；沿用确定性 `sequence=(index*73+length*19)%4^length`、低位 base4 解码、`gridIndex=(index*7+length*3)%40`。阈值仍为终点绝对误差 <=0.05，另报单步、终点最大与平均误差、全轨迹误差及越界。仅隔离起点，操作序列可与旧评测重合，中间状态未作互斥保证。

各阶段评测后保存全部八种神经方案权重，每组 320 份；独立复算全部阶段指标。原局部 SGD、局部 AdaGrad、平方 SGD、平方 AdaGrad 的非当前模块必须逐位不变。主要诊断为从阶段权重离线计算的学完时训练网格 MSE 与新评测网格单步误差，再看保留误差增量及组合指标。训练网格诊断不用于更新、选参或提前停止；该离线后处理复用独立 Python 前向/oracle，在统一 runner 验证后生成 diagnostics.json。报告全部种子/顺序，不因失败调配置。

## 文件与验收清单

- Models/LocalTransitionCell.zan：保留旧构造和架构，增加显式平方输入构造与架构标识；不复制一套模型。Models/NeuralModel.zan 的 SGD 契约保持。
- Training/IGradientOptimizer.zan、SgdOptimizer.zan、AdaGradOptimizer.zan、BatchTrainer.zan：分离更新策略与状态，旧调用兼容。
- Application/ExperimentConfig.zan、NeuralLearner.zan、ModelResource.zan、Experiment.zan：protocol 3、追加学习器与资源元数据；旧协议模式/顺序保持。
- Infrastructure/ConfigFile.zan、CheckpointFile.zan、ReportJson.zan：新增宽度/epsilon 配置、显式新架构与 optimizer/逐模型激活数组载荷，畸形数据拒绝。旧 activationBytesPerNeuralModel 字段为兼容保留首个共享模型值，第三轮逐模型 activationNumericPayload 给出准确宽度载荷。
- Verification/SelfTests.zan、OptimizationChecks.zan：平方网络全参数非退化有限差分、两优化器模块隔离、AdaGrad 平均梯度/状态/零梯度检查，并输出小型更新证据供独立 Python 重算。
- config/nonlinear-diagnostics.json、tests/test_results.py、scripts/run.py、scripts/analyze.py：新协议固定配置、三个架构的预测/恢复/坏输入检查、离线误差诊断，保留历史协议回归；全部源由统一入口枚举。
- README.md、docs/ARCHITECTURE.md、docs/EXPERIMENT-003.md、TASKS.md：按实际运行写结果、边界和技术债。

验收使用 `python -I scripts/run.py --debug-verify --config config/nonlinear-diagnostics.json --output build/nonlinear-diagnostics`，开发/发布均须通过。训练前先做最窄构建、自测；收口使用同一二进制对 protocol 1、protocol 2 做只读精确历史比较。数值梯度、固定容量回放、独立 oracle/网络/指标、跨进程恢复、三架构损坏 checkpoint 拒绝与分层检查均为必需。不据参数数、激活量或耗时推断真实峰值 RAM、能耗、文本速度或通用智能。
