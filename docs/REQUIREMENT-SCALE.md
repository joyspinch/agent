# 组合规则索引扩容实测

`requirement-generate` 可直接使用 `.rgi` 预测并生成 Python。离线转换器复用 v1/v2 的规则校验，为每条规则选择全库出现次数最少的字面词作为锚点。同频时选规则内最先出现的字面词。请求只读取与输入词对应的目录项和数据桶，核对完整锚点后恢复候选的原始顺序，再交给原来的带类型解析器。

## 容量与查询代价

在 Windows、Intel Core i9-14900HX 上，以 46 条已学习规则为基座，追加互不重复的合成字面规则。每档固定检查原语与方法的 66 个冻结题，结果均为 53 个有效请求状态及结构正确、13 个不支持的请求正确拒绝。扩容档的最后一条合成规则也全部命中。代表请求为 `energy of values`。表中首次预测在新的发布版进程中测量，稳态 p50/p95 来自同一 reader 的 25 次串行查询。计时包括分词、读取、候选解码和带类型匹配，输出源码与写文件在计时之外。

| 规则数 | 索引大小（字节） | 打开 / 首次预测（µs） | 稳态 p50 / p95（µs） | 代表请求读取（字节） | 66 题单请求读取最大值（字节） |
|---:|---:|---:|---:|---:|---:|
| 46 | 1,577,591 | 167 / 342 | 73 / 77 | 247 | 1,106 |
| 1,024 | 1,672,457 | 195 / 318 | 73 / 74 | 247 | 1,106 |
| 16,384 | 3,162,377 | 277 / 443 | 75 / 81 | 344 | 1,785 |
| 250,000 | 25,823,129 | 125 / 387 | 94 / 96 | 1,508 | 6,344 |
| 32,815（共享锚点对照） | 8,032,984 | 216 / 328 | 73 / 75 | 247 | 1,106 |

代表请求在五档中都只选择 2 条候选，执行 17 个匹配步骤。读量随散列碰撞有所增加。读取计数按应用实际取得的字节计算，另有打开时的 32 字节头。`pageReads` 每读一个目录项或桶加一。系统实际 I/O 和文件缓存状态未单独测量。进程内同题复测的 p50 分别为 73、74、69、87、74 µs。25 万条的尾部查询只选中 1 条规则，读取 509 字节，p50 为 40 µs。[逐题结果](../build/evidence/runs/requirement-scale-final/results.json) · [25 万条独立进程报告](../build/evidence/runs/requirement-scale-final/index-cold-250000.json)

预分词全库平扫对照处理同一代表请求时，46、1,024、16,384 条分别为 44 µs、601 µs 和 9.103 ms，均生成同一结构。25 万条时，预分词准备耗时 122.478 ms，代表请求及尾部请求均耗尽 200,000 步匹配预算。对应的平扫延迟含失败结果，不能用于计算同质量加速比。小库的预分词平扫在本轮代表请求上更快。

共享锚点对照额外加入两组各 16,384 条的规则。两个热点请求均只读 24 字节目录项就拒绝，返回 status 3，未进行部分匹配。它们确有可匹配规则，因此属于预算导致的能力退化。同库的 66 个冻结题和尾部规则仍通过。当前上限为每桶 2 MiB、每请求 4 MiB 且最多检查 8,192 条记录。语义密集的真实规则库还需独立验收。

## 资源与验证

五个独立查询进程的外部墙钟时间为 45.2–63.5 ms，每个进程包含打开、首个查询、源码生成、25 个重复查询和写报告。25 万条一档为 53.8 ms。Windows 进程 CPU 计数对如此短的任务分辨率较低。外部 `PeakWorkingSet64` 在短查询进程中仅于等待期间读到 2,105,344–2,109,440 字节，采样窗口可能早于实际查询高点。约 2.01 MiB 是观测下界，完整查询峰值仍需更高覆盖率的测量。

建库、全量平扫对照和进程内查询共用一个研究进程。该进程耗时 6.02 秒，CPU 5.94 秒，等待期间观测的峰值工作集为 163,553,280 字节，约 156 MiB。报告中的进程内 RSS 包含先前建库留下的驻留页。磁盘文件大小、应用读取量和进程工作集分别记录。[运行与资源清单](../build/evidence/runs/requirement-scale-final/runner.json)

148 个 Zan 源通过格式检查，两版构建和原生自测通过，覆盖数值梯度和容量 8 的固定回放。分层检查 7 项，Python 语法检查 17 个文件及 PowerShell AST 检查通过。两版各 5 项新独立验收通过，包含实际生成的 Python AST 与执行结果、旧 v1/v2 快照转换的语义一致性、散列碰撞与原序、损坏与截断拒绝、输出保护和末条跨进程命中。两版在旧方法归档上各通过 21 项回归。Ruff 未安装，本轮 Python 检查范围为语法和独立测试。[发布版验收](../build/evidence/runs/requirement-scale-final/logs/verify-release.log) · [开发版验收](../build/evidence/runs/requirement-scale-final/logs/verify-development.log) · [发布版回归](../build/evidence/runs/requirement-scale-final/logs/legacy-release.log) · [开发版回归](../build/evidence/runs/requirement-scale-final/logs/legacy-development.log)

首轮编译因跨命名空间访问 `internal` 失败，修正可见性后两版编译通过。随后开发自测暴露当前 SDK 的 ARC Guard 在释放零长度数组时访问异常。复验使用显式 `-DisableArcGuard`，开发版仍启用泄漏检测和严格运行检查，发布版仍用 `--publish` 模式。默认开发构建继续启用 ARC Guard。首轮及故障结果保留在校验归档中。[首轮编译归档](../build/archive/requirement-scale.zip) · [首次自测故障归档](../build/archive/requirement-scale-verified.zip) · [当前 SDK 自测故障归档](../build/archive/requirement-scale-arcguard.zip)

## 复现和回滚

```powershell
pwsh -NoProfile -File scripts/run.ps1 -DisableArcGuard
pwsh -NoProfile -File scripts/run.ps1 -DisableArcGuard -Experiment -RequirementScale -SkipBuild -IndependentVerify -DebugVerify -Output build/runs/requirement-scale-reproduce
pwsh -NoProfile -File scripts/artifacts.ps1 -Action Verify -Name requirement-scale-final
pwsh -NoProfile -File scripts/artifacts.ps1 -Action Restore -Name requirement-scale-final -Run requirement-scale-final -Output build/runs/requirement-scale-restored -Apply
```

`requirement-index-build` 要求新 `.rgi` 路径及支持硬链接的卷。索引可用同一 JSON 快照重建。回滚时，将 `requirement-generate` 的索引参数换回原 JSON 快照或上一份索引。查询校验头和实际访问的数据，未访问的桶在读取时检查。索引按完整文件离线生成，本轮未实现增量更新、后台版本热切换、开放知识获取或能耗测量。25 万条是索引容量实验，其中 46 条来自已学习规则，其余为验证容量而构造的规则。[基座快照](../build/evidence/requirement-method-learning-v2/student.json) · [完整校验归档](../build/archive/requirement-scale-final.zip)
