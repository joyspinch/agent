# 固定预算主动选样

已实现固定训练网格上的主动标签获取：先用已获取标签拟合 square、sine、absolute 三个候选，再根据候选预测分歧选择下一点。提供随机无放回 uniform 和最大空间覆盖 coverage 两个对照。训练、编排、序列化分别位于 Training、Application、Infrastructure；推理复用原 BasisTransition，模型不访问标签或选样状态。

## 使用

日常构建和两版 Zan 自测无需 Python：

```powershell
pwsh -NoProfile -File scripts/run.ps1
```

执行具名比较，输出目录须不存在：

```powershell
pwsh -NoProfile -File scripts/run.ps1 -Experiment -ActiveSampling -SkipBuild -Config config/active-sampling.json -Output build/runs/trial-active
```

研究独立验算时增加 `-IndependentVerify -DebugVerify`。原生命令为 `agent.exe active-sampling CONFIG DIRECTORY`；最终 checkpoint 可直接交给原 evaluate/predict 命令。完整预算、索引规则和并列处理见[冻结契约](ACTIVE-SAMPLING-PROTOCOL.md)。

## 实测结果

固定 G=64，每操作 16 个拟合标签加 8 个独立选择标签，每次运行总计 96 个标签。5 个 seed、正反操作顺序、三策略共 30 runs。选择标签不进入拟合，评测起点与训练网格互斥；规则、评测用例沿用第五轮 A，此处没有验证其它环境。

下表为每策略 10 runs 均值；单步 MAE 先按四操作平均。组合成功条件为终点绝对误差不超过 0.05，分母为每次运行全部 1616 个组合。

| 策略 | 单步 MAE | 组合终点 MAE | 组合成功率 | 成功率范围 |
|---|---:|---:|---:|---:|
| uniform | 0.01456096 | 0.02270518 | 80.7859% | 79.9505%–81.9307% |
| coverage | 0.01386280 | 0.02128787 | 81.2500% | 81.2500%–81.2500% |
| disagreement | 0.01499282 | 0.02081390 | 81.1881% | 81.1881%–81.1881% |

分歧策略平均组合误差较低，但单步误差高于两个对照，组合成功率也未超过 coverage。两个确定性策略在不同 seed 下没有随机选样变化；10 runs 不能视为 10 个独立随机重复。三候选库不包含三次及混合规则，仍存在近似误差；这些结果不证明主动策略普遍更优、自动发现特征或具备开放探索能力。

## 验收与产物

实际完成 80 个 Zan 源文件的 SDK 格式化/检查、共享构建闸内开发/发布编译及两版原生自测。原有数值梯度、固定容量回放和 checkpoint 自测保留；新增状态机、pending 重试、失败原子性、拟合/选择隔离、预算及参数隔离检查通过。

同一批二进制完成具名比较，runner 状态 passed；独立架构测试 7 项通过。开发/发布各执行 `Ran 8 tests`、`OK`，无跳过，分别独立复算全部选样顺序、OLS 系数、选择 MSE、四阶段及最终指标，并对各 30 个最终 checkpoint 做跨进程 evaluate。两种 DSL 预测等价和损坏 checkpoint 的明确拒绝通过。临时恢复与损坏夹具用完清理，预期拒绝只留在合并日志。

首次自测曾因溢出夹具使用 8e307、第二次累积已超过项目 abs<1e308 上限而失败；修正为 4e307 后验证预期的第三次失败与重试，生产逻辑未变。原始诊断保留为[首次失败日志](../build/evidence/active-sampling/initial-selftest-failure.log)。协议及配置 SHA256 与首次运行前记录一致。

全精度结果与验证清单保留在[结果](../build/evidence/runs/active-sampling/results.json)、[runner](../build/evidence/runs/active-sampling/runner.json)，完整 checkpoint 和日志可从[归档](../build/archive/active-sampling.zip)恢复。原 runner 路径不重写；恢复命令：

```powershell
pwsh -NoProfile -File scripts/artifacts.ps1 -Action Restore -Name active-sampling -Run active-sampling -Output build/runs/baseline-active -Apply
```

Ruff、PSScriptAnalyzer 不可用，Python 仅通过语法检查与 unittest，PowerShell 通过 Parser AST；没有独立 lint 结果。未重跑旧五轮的全量实验，旧模型训练和浮点运算代码未修改，旧自测保留。checkpoint 仅支持推理恢复，不能精确续训。尚无进程内存、能耗或同质量端到端性能实测。

## 边界与回退

需要退回原实验时使用原配置和 experiment 命令，不启用 activeSampling；旧 checkpoint 和加载入口继续可用。未实现自动操作身份识别、任务路由、开放知识合并/修订/淘汰及开放式特征发现。主动策略扫描固定候选网格，分歧不是校准后的不确定性；完成固定预算后停止，不按评测结果继续获取标签或调参。
