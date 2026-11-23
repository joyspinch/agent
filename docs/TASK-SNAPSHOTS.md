# 多模块知识快照发布

同一快照包含列表知识、可选的前缀计数方法和已验证的表达式索引。`task-snapshot-publish` 导入并提交一个新版本。`task-snapshot-activate` 通过更换一个指针启用完整版本，也用于回滚。请求继续通过 `task-solve` 执行，响应格式沿用现有统一入口。

## 发布与切换

从项目根目录运行。`build/runs/task-deploy` 是示例用的本地部署目录，须先创建。`modules.json` 沿用模块配置 schema 1。表达式输入须为版本 2 或 3 的 `.rgi`，并使用 `expressionSha256` 或 `expressionSignature` 明确验证方式。v3 的祖先须与源头文件同目录，命名为 `requirement-<sha256>.rgi`。模块配置里的相对输入路径按命令的当前目录解析。

```powershell
$agent = './build/current/agent.exe'
$store = './build/runs/task-deploy'
New-Item -ItemType Directory -Path $store -Force | Out-Null
& $agent task-snapshot-publish $store baseline build/evidence/runs/requirement-export-gate/modules.json
& $agent task-snapshot-activate $store baseline
& $agent task-solve "$store/active.json" build/evidence/runs/requirement-export-gate/request.json "$store/baseline-result.json"
```

发布命令复制源组件，解析并校验列表知识，复跑前缀方法和表达式的原生验收，并校验所提供的表达式摘要或签名。版本名为 1 至 64 个小写 ASCII 字母、数字或连字符，首尾为字母或数字。每个版本存放在 `release-<version>/`，含 `list.json`、可选 `method.json`、`expression.rgi` 及最后提交的 `release.json`。版本一旦提交便拒绝覆盖。v3 的祖先按摘要保存到 `ROOT`，多个发行版本复用同一个已验证的文件。启动、求解、切换或回滚所需的索引内容都来自快照存储。祖先在提交前已发布，中断时可能留下可复用的文件。回收按已提交版本的可达依赖进行。签名方式导入时，清单保留签名及本地授权公钥文件的绝对路径，表达式消费时仍会验签。移动存储目录后，公钥文件须继续在配置的路径可用。

启用会重新校验整套组件，然后原子替换同一存储目录的 `active.json`。指针使用 schema 2，记录版本和清单 SHA-256。求解从指针的父目录定位版本，每次请求只采用一次成功读取的指针。Windows 上，`active.json` 打开失败时最多重试 39 次，每次间隔 10 毫秒，以处理替换期间的临时访问冲突。清单与被请求实际用到的组件均在同一份读入字节上校验和解析。表达式请求只读表达式索引，列表请求只读列表相关组件，组合、显式任务图和从文本推断的任务图按需读取同一版本的组件。旧的 schema 1 模块配置仍可直接传给 `task-solve`。[显式任务图](REQUIREMENT-METHOD-LEARNING.md#多阶段任务图) · [文本任务图](REQUIREMENT-METHOD-LEARNING.md#从文本推断任务图)

回滚时用 `task-snapshot-activate ROOT PREVIOUS_VERSION` 选择已提交的历史版本。它会在切换前重新校验历史版本，签名发布件仍须通过当前公钥授权。多个发布或启用进程竞争同一存储时，持有写锁的进程执行变更，其余进程退出 1，可在锁释放后重试。

## 退役与依赖回收

```powershell
& $agent task-snapshot-retire $store obsolete baseline
# 停止该存储的求解和直接文件消费者，等待已发出的任务结束后执行
& $agent task-snapshot-retire $store obsolete baseline --apply-quiescent
```

每次显式指定一个已提交的待退役版本和一个仍可启用的回滚版本。默认预览返回 JSON，包含当前版、回滚版及可回收的祖先摘要。命令拒绝退役当前版或指定回滚版，验证其余所有已提交版本，并保留这些版本可达的每个祖先。待退役版本的祖先中，只有其余已提交版本均不依赖的文件进入计划。其他文件和未提交版本留在原位。快照根目录应专供快照使用，独立索引或外部部署应保有自己的依赖副本。

`--apply-quiescent` 表示维护者已停止新的读取并确认旧读者退出。发布、启用和退役共用写锁。普通求解依然可在启用时读取独立版本，因此写锁无法确认读者已退出。完成退役后，维护者可重新开放读操作。退役版无法启用，旧指针也无法求解。若需要恢复退役版，可以从独立保留的来源重新发布和校验。仍保留的回滚版可直接启用。

删除前原子提交 `.retire.json`，随后删除退役版的清单和组件，最后删除无引用祖先。删除受阻或进程中断时，日志会保留，发布和启用暂停。停止读者后，用日志中相同的版本和回滚版重跑命令即可续做。续做会再次验证保留版及待回收文件。已删除的文件在续做时允许缺席。Windows 验收覆盖进程级失败，目录断电持久性仍有待验证。

## 中断处理和边界

- 发布进程在提交清单前中断时，版本目录可能留有部分组件、`.release.pending` 或 `.ancestor.pending`。缺少正式清单的版本无法启用。用同一版本名重跑发布，会先确认目录内只有约定的暂存文件，再清理并重新构建。若清单已提交，可直接用启用命令验证该版本。清单提交后的 `.release.pending` 即使因进程退出而残留，也不会参与读取。
- 启用在替换指针前中断时，旧指针继续生效。下次启用会丢弃上次的 `.active.pending`。替换成功后，新增请求可读到新版本，已取到旧指针的请求继续使用历史目录。
- 存储目录须由可信发布方维护，保留仍可能被读者使用的历史版本。其清单摘要用于检出损坏，存储目录本身属于信任边界。组件文件与暂存文件会请求文件刷盘。Windows SDK 缺少目录刷盘，当前 Windows 验收覆盖进程中断留下的状态和并发切换，断电持久性尚未验证。

## 验收记录

增量版本验收中，开发版和发布版都将连续两个 v3 版本导入同一快照根目录，逐项核对共享祖先的摘要。移开整个源目录后，切换到第二版可在表达式和文本任务图两个入口完成跨段组合，回滚后指针和响应与首版逐字节一致。删除仅第二版依赖的父文件后，尝试重新启用第二版会失败，首版仍可求解。[开发版验收](../build/evidence/runs/incremental-requirement-index/signatures-final-development.log) · [发布版验收](../build/evidence/runs/incremental-requirement-index/signatures-final-release.log)

162 个 Zan 源通过格式检查，两版构建与原生自测均通过。开发版和发布版各通过 8 项快照集成测试、10 项旧路由测试和 2 项独立签名测试。快照测试覆盖提交与启用分离、签名导入、移除源文件后读取、清单和组件损坏拒绝、未提交版本重试、并发读取和精确回滚。[构建记录](../build/evidence/runs/task-snapshot-publication/build.log) · [开发版快照测试](../build/evidence/runs/task-snapshot-publication/snapshots-development.log) · [发布版快照测试](../build/evidence/runs/task-snapshot-publication/snapshots-release.log)

真实中断演练在 Windows 上阻止指针替换，待启用进程写出 `.active.pending` 后终止该进程。旧版仍可求解，重试启用成功，回滚后的指针和响应与基线逐字节一致。该演练使用签名索引，两个版本的组合均返回 `65`，前缀实现随版本切换。[中断和回滚记录](../build/evidence/runs/task-snapshot-publication/example.log) · [完整示例归档](../build/archive/task-snapshot-publication.json)

归档中的 9 个文件已逐项核对摘要。恢复到另一目录后，求解响应与基线逐字节一致。可从项目根目录复现，恢复时指定尚未存在的目录，并保留原部署的授权公钥路径。[归档重放记录](../build/evidence/runs/task-snapshot-publication/restore.log)

```powershell
pwsh -NoProfile -File scripts/artifacts.ps1 -Action Restore -Name task-snapshot-publication -Run task-snapshot-publication -Output build/runs/task-snapshot-replay -Apply
& ./build/current/agent.exe task-solve build/runs/task-snapshot-replay/store/active.json build/evidence/runs/requirement-export-gate/request.json build/runs/task-snapshot-replay/replayed.json
```
