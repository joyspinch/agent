# 有界知识修订实测

已实现已知操作的数值规律修订：旧知识仍符合新证据则保留，候选通过选择及确认才替换；两者均失败时保留旧参数、停止服务，后续证据支持旧规律时恢复。训练器每操作只留最新一条证据，最多四条，不累积失败和版本历史。

契约见 [KNOWLEDGE-REVISION-PROTOCOL.md](KNOWLEDGE-REVISION-PROTOCOL.md)，场景见 [knowledge-revision.json](../config/knowledge-revision.json)。协议和配置在首次运行前冻结，验收后 SHA256 与冻结值一致，未按结果调整候选、门槛或预算。

## 实际结果

G64、5 seeds（101/202/303/404/505）× 正反操作顺序，共 10 runs。每操作每轮获取 64 个不同训练标签，每轮 256、每 run 1024。选择和确认分别使用固定训练内分区；评测使用互斥的 60 个起点、长度 2..8 的 1616 条组合，不更新模型。

下表决策按操作 0..3 排列。十次运行的决策、版本和覆盖率一致。

| 轮次 | 决策 | 版本 | 单步操作覆盖 | 组合覆盖 / 整体成功率 |
|---|---|---|---:|---:|
| initial | learned / learned / learned / learned | 1,1,1,1 | 100% | 100% |
| stable | kept / kept / kept / kept | 1,1,1,1 | 100% | 100% |
| drift | revised / kept / rejected / revised | 2,1,1,2 | 75% | 21.472772% |
| recovery | kept / kept / kept / kept | 2,1,1,2 | 100% | 100% |

变化时操作 0 的 input-sine 和操作 3 的 input-absolute 通过验证并替换；操作 1 保留原 cubic。操作 2 变为候选语法不能表达的 square+sine 混合，旧知识与候选都未通过，因此 serving 停用，stored 保留原 sine。恢复原 sine 后复用该参数，版本仍为 1。

所有轮次已完成组合的条件成功率均为 100%，成功阈值是终点绝对误差不超过 0.05。drift 中其余 78.527228% 组合因包含被停用操作而拒绝，不能算作成功。恢复后的组合 MAE 均值约 3.68e-17，最大误差约 1.94e-16；这些数值只描述本次固定任务。

不同 seed 改变全网格查询顺序，但每轮获取的标签集合相同，不能把相同结果解释为十个独立任务上的泛化结论。

## 验收

- 89 个 Zan 源完成 SDK 格式化及检查，经共享构建闸编译开发版和发布版，两版原生自测通过。
- 原生检查覆盖生命周期、双门槛、异常不发布、非当前操作位型隔离、版本与尝试计数、拒绝后保留及恢复、证据深拷贝和最多四条容量。深拷贝基线不依赖待测 Copy。
- 独立 Python 从每轮原始规则重建全部 160 次候选与旧知识评分，核对发布决策、版本、40 轮指标和最终 serving/stored 参数。开发版与发布版各 `Ran 8 tests`、`OK`，无跳过；全部 20 个最终 checkpoint 均跨进程 evaluate 与两种 DSL predict，损坏输入受控拒绝。更换规则配置后纯预测保持一致。
- 原有数值梯度与固定容量 replay 检查保留。共享、局部、平方模型最大归一化梯度误差分别约 1.78e-11、1.93e-11、1.62e-11；replay 夹具容量及最终数量均为 8，矛盾标签被拒绝。
- 架构检查 7 项通过；10 个 Python 文件语法检查通过。环境没有 Ruff 和 PSScriptAnalyzer，未声称 Python/PowerShell lint 通过。PowerShell 入口通过 Parser AST。未重跑前五轮及主动选样的完整研究。

完整结果与两版验算日志保留在 [results.json](../build/evidence/runs/knowledge-revision/results.json)、[runner.json](../build/evidence/runs/knowledge-revision/runner.json)、[发布版验算](../build/evidence/runs/knowledge-revision/logs/verify-release.log)和[开发版验算](../build/evidence/runs/knowledge-revision/logs/verify-development.log)。

## 运行与恢复

日常构建及模型运行不依赖 Python；独立研究验算才需要 Python。

```powershell
pwsh -NoProfile -File scripts/run.ps1
pwsh -NoProfile -File scripts/run.ps1 -Experiment -KnowledgeRevision -SkipBuild -IndependentVerify -DebugVerify -Config config/knowledge-revision.json -Output build/runs/knowledge-revision
```

输出目录必须不存在。已完成实验经 `scripts/artifacts.ps1` 逐文件校验后收拢到 [knowledge-revision.zip](../build/archive/knowledge-revision.zip)，保留全部 seed、顺序、最终权重和日志。需要恢复时：

```powershell
pwsh -NoProfile -File scripts/artifacts.ps1 -Action Restore -Name knowledge-revision -Output build/runs/knowledge-revision-restored -Apply
```

## 边界与风险

操作身份仍由 token 提供，候选语法仍由人指定；未实现开放知识获取、任意特征发明或未知任务路由。有限网格门槛不提供分布外正确性保证。预测不读取规则、标签、证据或训练器。

只有每操作最新已验证参数得以保留，成功替换后更早版本被淘汰；stored 可恢复被停用的当前版本，不支持任意历史回滚。最终两个 checkpoint 仅用于推理，不保存版本、尝试、RNG 或训练缓存以精确续训。文件写入仍无断电事务保证。

固定槽位与网格界限限制训练状态容量，不代表零分配、实测进程内存、低能耗或高速文本生成。历史实验归档的长期磁盘配额尚未实现。该功能仍是一维数值环境中的研究原型，不是语言模型。
