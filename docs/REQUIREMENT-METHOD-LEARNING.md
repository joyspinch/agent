# 有界复合方法归纳实测

## 统一求解与离线发布

`requirement-method-publish CONFIG OUTPUT.rgi --verify-export PYTHON VERIFIER` 读取本地课程（`schemaVersion: 1`、`baseCheckpoint`、`lessons`）。基线须为 v1 JSON，课程给出短语模板、槽位类型和输入输出示例。只有唯一的两步解释进入候选规则库，基线与新增方法合计最多 96 条。

发布须有至少一个新增方法，并通过课程之外的项目内固定原生任务，覆盖直接调用、组合、应拒绝的输入和旧题回归。逐个临时移除新增方法，至少一道原本通过的方法题须因此无法得到预期结构。随后写入并刷盘暂存索引，从同一份字节重跑原生任务。项目验证脚本以 `python -I -B` 运行，用同一 Zan 可执行文件从固定摘要的暂存索引逐题生成源码。它对 66 道固定题核对状态与结构，对通过题校验 AST 后执行 424 组独立行为用例。发布进程要求零退出码、绑定摘要的完整回执和提交前摘要复核均成功，再以硬链接创建新的 `.rgi`。验收失败时退出 1，不写最终索引。目标所在卷须支持硬链接，已有文件拒绝覆盖。

### 严格加载发布件

`requirement-method-publish` 写入索引格式版本 2，并在成功创建目标后输出 `SHA-256: <digest>`。摘要来自原生和独立导出验收共同核对的暂存字节。`requirement-index-build` 继续写格式版本 1，包括从 v2 JSON 方法快照转换的索引。JSON 快照版本与索引格式版本各自独立。

将发布命令的摘要通过可信配置传给消费方。`task-solve` 在模块配置中使用 `expressionCheckpoint` 与可选 `expressionSha256`，`requirement-generate` 可在输出路径之后添加 `--published-sha256 DIGEST`。摘要须为 64 个小写十六进制字符。严格加载只接受版本 2 `.rgi`，完整校验 SHA-256 后从同一份内存快照读取候选。表达式和组合请求会用到该配置，纯列表请求仅校验配置字段格式。摘要或版本不匹配时退出 1，不写新结果。

严格模式依赖独立可信的预期摘要。版本字段用于标识格式，摘要用于核对所部署的精确字节。发布目录须由可信发布进程控制，避免暂存文件在验收到建链期间被其他写入者更改。发布上限为 96 条规则，严格读取的索引文件上限为 2,065,568 字节。普通加载仍支持两版索引的按需读取，以及旧 JSON。严格回滚到另一份正式发布件时同时切换路径和摘要。回滚到旧 JSON 或版本 1 索引时显式移除严格摘要配置。

### 发布者签名与密钥轮换

正式发布命令可在 `--verify-export PYTHON VERIFIER` 后追加 `--sign PRIVATE_KEY TRUSTED_KEYS`。`PRIVATE_KEY` 为发布方控制的未加密 RSA PKCS#8 或 PKCS#1 PEM 文件。`TRUSTED_KEYS` 是本地授权公钥列表，接受 1 至 5 个互异的 2048–4096 位 RSA 公钥 PEM 块。发布进程在原生与独立导出验收后确认签名密钥已授权，生成签名并验签，再复核暂存摘要并创建目标。成功回执增加 `Signature: <lowercase hex>`。证书、私钥或无法解析的条目均使整个公钥列表无效。

签名为 RSASSA-PKCS1-v1_5 与 SHA-256，消息为以下 ASCII 文本。行分隔符是 LF，最后一行也以 LF 结束。`<digest>` 替换为索引字节的 64 位小写十六进制 SHA-256。

```text
ZAN-REQUIREMENT-INDEX-V2
export=REQUIREMENT-EXPORT-V1
sha256=<digest>
```

消费方从部署配置取得可信公钥文件路径，从发布回执取得签名。`requirement-generate` 使用 `--published-signature TRUSTED_KEYS SIGNATURE`，`task-solve` 在模块配置中使用以下字段。纯列表请求校验字段结构，但无需打开表达式索引或公钥文件。

```json
{
  "schemaVersion": 1,
  "listCheckpoint": "build/evidence/runs/list-learning-active/student.json",
  "expressionCheckpoint": "build/current/task-methods.rgi",
  "expressionSignature": {
    "trustedKeys": "config/requirement-publishers.pem",
    "signature": "<发布回执中的小写十六进制签名>"
  }
}
```

`expressionSignature` 和 `expressionSha256` 二选一。签名模式要求版本 2 索引，使用验签时取到的同一份索引字节预测。索引、签名、公钥列表无效或签名不在授权集合内时，表达式与组合求解均退出 1 且不落出结果。仅部署方配置的公钥集合能授权发布者。私钥留在发布方受控目录，公钥文件可以与发布件独立更新。

轮换时先在发布侧和消费侧信任列表加入新公钥，再用新私钥发布和切换索引与签名，最后移除旧公钥。签名模式下回滚须一起恢复历史索引和对应签名，且其公钥仍须获授权。历史签名可重放，流程没有强制的单调版本或撤销服务。切回摘要固定或普通加载需要显式修改部署配置。

签名验收在开发版和发布版各通过 2 项。OpenSSL 验证了 Zan 发布的签名，Zan 接受了由 OpenSSL 签署且获授权的轮换公钥。未授权密钥、移除旧公钥、索引未访问桶损坏、非法公钥文件、混用摘要与签名以及旧格式严格加载均按预期拒绝。开发版旧路由首跑有一条缺少列表输入的请求超时，串行复跑后两版各 10 项通过。[开发版签名测试](../build/evidence/runs/requirement-signed-publication/signatures-development.log) · [发布版签名测试](../build/evidence/runs/requirement-signed-publication/signatures-release.log) · [开发版路由回归](../build/evidence/runs/requirement-signed-publication/routing-development.log) · [发布版路由回归](../build/evidence/runs/requirement-signed-publication/routing-release.log) · [开发版首跑日志](../build/evidence/runs/requirement-signed-publication/routing-development-initial.log)

保留的签名发布实例使用一次性 RSA-2048 密钥。OpenSSL 验签成功，`task-solve` 在签名模式下返回 `65`。示例仅保留公钥。两版课程验证各 21 项通过，运行产物与本轮成功构建的两版二进制 SHA-256 一致。课程 runner 的最终工具身份复核发现共享编译器在期间被替换，整次运行标为失败，日志与超时现场保留在归档。[签名发布日志](../build/evidence/runs/requirement-signed-publication/example.log) · [签名配置](../build/evidence/runs/requirement-signed-publication/modules.json) · [求解结果](../build/evidence/runs/requirement-signed-publication/result.json) · [构建清单](../build/evidence/runs/requirement-signed-publication/runner.json) · [课程回归归档](../build/archive/requirement-signed-method-regression.json)

### 从已签名索引追加方法

`requirement-method-extend CONFIG OUTPUT.rgi --verify-export PYTHON VERIFIER --sign PRIVATE_KEY TRUSTED_KEYS` 读取 schema 1 追加配置。配置含已签名版本 2 `parentIndex`、`parentSha256`、`parentSignature`、课程 `lessons`、先前验收表 `priorAcceptance` 和 `priorAcceptanceSha256`，以及累积验收表 `acceptance` 和 `acceptanceSha256`。后续追加还须传入父发布回执的 `priorAcceptanceSignature`。工作路径相对于命令的工作目录解析。

两份验收表都使用 `{"schemaVersion": 1, "cases": [...]}`。每个验收项含 `text`、`status` 和 `body`。成功项的 `body` 为使用程序原语编号和 `-1`、`-2`、`-3` 输入叶编码的后缀表达式，状态 1 或 2 的项使用空数组。完整验收表最多 128 项，保留先前验收项及其顺序并在末尾追加。首次从旧发布格式追加时，传入空的先前验收表。原有方法均须经固定验收逐条撤除验证，才可使用这一入口。

追加流程完整读取已验签父索引，保留父规则顺序，归纳并追加新的有类型方法。新增方法至少需要一个独立验收用例，在仅移除该方法时应失去预期结构。固定 66 题及累积验收均在暂存索引上复验。独立 Python 验证器检查导出结构和行为。成功回执除父流程的索引摘要和签名，还含 `Acceptance Signature`，绑定这次索引与累积验收表的 SHA-256。总规则上限仍为 96。完成后得到新的不可变索引，可通过快照的发布、启用和回退流程部署。默认输出完整 v2 索引，以全库词频重选锚点，也可用于将已有增量链压成单文件。追加配置可设 `"incremental": true` 输出 v3。每段只写本次新增的 1 至 16 条规则及其非空桶，以父文件的 SHA-256 引用已有规则，保留祖先段的序号和锚点。至多 8 个增量段，整条链最多 96 条规则。达到深度上限后，可通过下一次通过验收的完整 v2 发布开始新链。

v3 头文件与同目录的 `requirement-<sha256>.rgi` 祖先文件一起分发。发布校验通过后先安装缺少的祖先，再提交头文件。已有同摘要祖先经复核后复用。读取 v3 必须提供头文件的可信摘要或签名，再逐层核对父摘要。v3 使用 `ZAN-REQUIREMENT-INDEX-V3` 签名域，累积验收签名消息保持相同。查询按父链从旧到新合并候选，沿用统一查询预算。完整读取、哈希和累积验收仍需访问祖先。首次导入会保存缺失的祖先，独立文件大小不含这些依赖。

开发版和发布版均实测从 46 条规则的 v2 基座（1,577,591 字节）连续追加两次，分别得到仅含 1 条规则的 v3（219 字节）及仅含 2 条规则的 v3（347 字节）。核验覆盖跨段类型绑定、未指定类型时的歧义、OpenSSL 签名互验及父文件缺失或摘要不符时拒绝加载。独立构造的边界链验证可读取 8 个增量段，第 9 段会被拒绝。再追加 1 条规则并完整发布，得到可脱离祖先目录独立加载的 50 条规则 v2（1,577,971 字节）。这些数值是文件体积，严格加载依然读取和哈希全部依赖。[开发版验收](../build/evidence/runs/incremental-requirement-index/signatures-final-development.log) · [发布版验收](../build/evidence/runs/incremental-requirement-index/signatures-final-release.log)

追加配置可选 `fragmentWitnesses`，提供 2 至 16 条能由签名父索引唯一解析的文本。每节课程提供 1 至 4 个输入输出示例，声明一个有类型的参数或两个整数参数。单参数课程仍提炼连续两个一元操作。双整数课程返回整数，搜索零到三步的有类型程序，要求整个方法使用两个参数。减法保留两种参数方向。可交换操作只枚举一个结构顺序，同一槽的自乘沿用平方代表。

学习器先用课程区分候选，再将唯一候选与已解析程序中的有类型子树匹配。槽可绑定任意同类型子树，重复槽须绑定同一结构，双槽须绑定不同结构。至少两个不同见证程序须在不同的直接上层操作下使用该片段。新验收题不得复用见证的文本或展开结构。移除新方法后，至少有一项不同于该方法直接展开式的新增验收必须失效。

三步方法体最多七个后缀记号，沿用现有签名索引和 schema 2 JSON 的 `body` 结构。消费含新方法体的索引需要支持该上限的构建。未启用见证的课程搜索仍限两步，原两步快照可继续读取。方法展开保留逐原语值域约束，在 schema 2–5 图执行及带检查的导出中，每个中间值都须合法。例如 `square(a) - abs(b)` 的输入 `a` 必须满足 `-1000 <= a <= 1000`，即使后续减法可能把越界的平方结果拉回范围。方法接受的数值域由有类型原语及其检查组合得到。新前置条件发现和任意控制流片段提炼仍属于研究范围。

### 从未解析任务选择离线课程

`task-course-select CONFIG REQUEST OUTPUT` 接收原始列表任务及一个固定课程池。`REQUEST` 使用 `task-solve` schema 4 的 `intent-v2` 列表请求，含 `text`、仅有 `values` 的 `input`，以及 1 至 8 条结构化 `acceptance`。本入口检查验收数组的长度，文字内验收示例不在范围内。它重新运行同一个类型规划器。任务侧的选课依据是文字结构和声明的结果类型。入参样本仅检查格式和值域，逐条验收由 `task-solve` 在完成构造后执行。

`CONFIG` 使用 `schemaVersion: 1`，含 `parentIndex`、`parentSha256`、`expressionSignature`（`trustedKeys` 和 `signature`）和 `lessons`。父索引及增量祖先按签名加载契约验证。`lessons` 接收 1 至 16 条现有的示例课程。每门课归纳出唯一方法后，以单规则增量的锚点加入临时查询，再对原任务重新做完整类型绑定。只有基线澄清为 `unresolved` 才进入选课。父链已达 96 条规则或 8 段增量时返回 `capacity`，否则开始试课。

`OUTPUT` 是新建的 schema 1 JSON，包含父摘要、`baselineStatus` 和决定 `status`。失败基线附带任务澄清和出处。已有解、基线歧义、输出冲突和基线预算耗尽等情况返回 `not-applicable`。已试课时，`trials` 按池中顺序给出 `lessonIndex`、`inductionStatus` 及适用的 `planStatus`。两门及以上课程分别让原任务获得唯一绑定时为 `ambiguous`。否则，只要有候选试绑耗尽预算，就返回 `budget`。唯一成功且试绑未耗尽预算时为 `selected`，附从零开始的 `lessonIndex` 和对应 `lesson`。没有成功候选且预算充足时为 `no-match`。

选中课程是发布提案。调用方仍需提供新增及累计验收，使用 `requirement-method-extend` 完成消融、独立导出验证和签名发布。两版均验证了结果类型可以确定唯一选课、改变验收期望值后决定一致，以及两轮签名追加后的留出复用。下一轮目标及离线课程池由调用方指定。[双版验收](../build/evidence/runs/p09-native-selection/RESULT.md)

### 从任务批次发现缺口并取课

```text
agent task-learn CONFIG BATCH DIRECTORY --verify-export PYTHON VERIFIER --sign PRIVATE_KEY TRUSTED_KEYS
```

`BATCH` 是 schema 1 对象，`requests` 含 1 至 16 个与 `task-course-select` 同格式的任务。程序从签名父索引重新规划整批任务，只统计未解析表达式里能唯一识别的目录主题。相同规范化目标只计一票。主题至少取得两个不同目标的支持，最高票相同则结束本轮。选题不读取预期结果。每轮最多请求并发布一门课。

`CONFIG` 是操作者提供的 schema 1 对象，字段如下。

| 字段 | 内容 |
| --- | --- |
| `modules`, `parentSha256` | 正常任务模块配置，表达式索引必须有 `expressionSignature`。摘要固定本轮父索引。签名信任路径与命令参数相同。 |
| `coach`, `transport` | 现有 schema 1 教练计划，`curriculumPath` 为空，`timeoutMs` 为 1 至 30000。`transport` 可为 `https`，或仅用于无凭证 `127.0.0.1` 的 `loopback-http`。 |
| `priorAcceptance` | 父验收账本的 `path` 与 `sha256`。非空父账本还需 `signature`。 |
| `topics` | 1 至 16 个主题。显式主题含 `pattern`、`type`、可选 `slots`（默认 `[1]`，支持 `[1]` 列表槽、`[0]` 标量槽与 `[0,0]` 双标量槽及任意槽位位置，须匹配受支持签名 `[1]->0/1`、`[0]->0` 或 `[0,0]->0`）、`acceptance` 和 `holdout`。自主主题可省略 `pattern`、`type` 与 `slots`，由批次与留出任务共同收敛唯一模板和 4-bit 签名掩码。`acceptance` 是新增的累积账本引用，含 `path` 和 `sha256`。`holdout` 是 1 至 16 个与批次目标分离、在父索引上未解析的任务。 |

需要用批次内至少一个基线可解任务验证保持。教练请求包含选中的本地教学模板、类型、示例协议和原语范围。原任务、输入、验收值和本地文件路径留在本地。单次 POST 的请求和响应正文分别限 4 KiB 和 16 KiB，禁重定向和重试。HTTPS 凭证按现有协议从环境变量取得。响应只接受一门符合选中类型和模板的四示例课程。示例用于归纳一个可执行方法，独立的账本、真实任务验收及留出任务在本地复验。暂存索引还须通过已有消融和独立导出发布门，才能得到签名 v3 增量。

#### 根据能力缺口检索公开资料

单轮 `topics`、固定队列 `jobs[].topics` 和动态队列 `topics` 均可为任一主题添加 `retrieval`。以下是主题中的该字段示例。

```json
{
  "retrieval": {
    "host": "en.wikipedia.org",
    "port": 443,
    "transport": "https",
    "timeoutMs": 10000
  }
}
```

省略来源的 `query` 时，学生去除选中主题模板中的 `{0}`/`{1}` 占位符取得固定短语，按槽位签名追加输入描述（`[1]` 追加 `integer list`、`[0]` 追加 `integer`、`[0,0]` 追加 `two integers`）和结果类型。类型 `0` 追加 `integer result`，类型 `1` 追加 `list result`。例如 `absolute total of {0}` 的类型 `0` 查询为 `absolute total of integer list integer result`。自动查询使用的主题模板须可公开发送。原始任务、输入值、验收题和本地路径均不参与查询生成。每个来源也可单独填写 `query`，填写时使用去除首尾空白后的字面值。查询须为 1 至 192 字节且不含控制字符。

学生沿用原有缺口计票。唯一主题得到至少两个独立目标支持，且通过容量、保持和留出基线检查后，才生成查询并联系配置的 MediaWiki 来源。只要有来源使用自动查询，就在本次所有检索请求之前校验生成结果。生成超长时在 `retrieval` 阶段拒绝，检索和教练均无请求。每个来源最多发一次无凭证 GET，从主命名空间请求一个匹配条目的纯文本导言，查询参数要求最多 350 个字符。响应正文上限 8 KiB，每个来源的超时允许 1 至 30,000 毫秒，禁止重试和重定向。HTTPS 使用 SDK 公网地址策略，测试可以用 `loopback-http` 和 `127.0.0.1`。

可将 `retrieval` 改为 `{"sources":[来源配置, …]}`。数组含 2 至 4 个完整来源配置，超时之和最多 30,000 毫秒。主机名按大小写和结尾单点归一后，同主机同端口只可配置一次。按数组顺序查询，遇到连接失败、非 200 响应或无有效摘录时转到下一来源，取得第一份有效摘录后停止。全部来源失败时在 `retrieval` 阶段拒绝本次尝试，队列按既有规则处理后续批次。

可用来源的条目 URL、标题、摘录和响应正文 SHA-256 保存到尝试目录的 `retrieval.json`。手填查询的单来源沿用 schema 1，来源错误直接拒绝。多来源和启用自动查询的单来源使用 schema 2。`attempts` 按调用顺序记录实际尝试的来源，失败时记录 `error`。配置中有自动来源时，每行 `query` 保存该次使用的查询，包括手填来源。`excerpt` 保存采用的 schema 1 摘录，全失败时省略该字段。教练提示只追加选中的摘录，按不可信 JSON 数据处理。教练仍须返回原有四示例课程，发布继续依赖本地独立验收和签名。

多来源策略可加 `"comparison":"exact"`。此模式依次查询全部 2 至 4 个来源，同一归一化 HTTPS 主机即使端口不同也只能出现一次。至少两份有效摘录的标题和正文须在去除首尾空白后逐字节一致。任一有效摘录与首份不同即拒绝，即使其他来源已达成一致。无分歧但有效摘录少于两份也拒绝。连接失败、非 200 或无有效摘录的来源仍会留在回执中。主机名去重只限制配置端点。转载、镜像和不同措辞表达同一含义仍要人工判断。

逐字比较使用 schema 3。`attempts` 的每行包含 `source` 和实际 `query`，失败行附 `error`，有效行附 `url`、`responseSha256` 和 `excerptSha256`。后者是按 `title`、`extract` 顺序组成的紧凑 JSON 的 UTF-8 SHA-256。`outcome` 为 `agreed`、`conflict` 或 `insufficient`。只有 `agreed` 保存首份有效的 schema 1 `excerpt` 并继续一次教练请求。分歧或资料不足在 `retrieval` 阶段拒绝，仍提交回执。

#### 受限语义比较与来源归组

用 `"comparison":"semantic"` 启用该模式，仍按顺序查询全部来源，并沿用逐字比较的 HTTPS 主机去重和总超时预算。每个来源配置必须有操作者核实的 `publisher`，长度 1 至 64 字节，首字符为小写 ASCII 字母或数字，后续可加连字符。同一运营方的站点使用同一标识，归属未知的站点应先核实再配置。

每份有效摘录须在单独一行提供唯一的 `Claim:` 声明。声明由两个下表中的前缀和末尾的 `values` 组成。允许 ASCII 大小写、空白以及一个末尾句点的差异。内层操作须返回列表，外层结果须匹配主题类型。例如 `Claim: sum of absolute value of values.` 与 `Claim: total of absolute values of values` 解析为同一表达式。顺序、类型与操作均使用本项目既有的检查语义。

| 操作 | 可用前缀 |
| --- | --- |
| 逐项取负 | `negate`、`negated items of` |
| 逐项绝对值 | `absolute value of`、`absolute values of` |
| 逐项平方 | `square of`、`squared items of` |
| 保留正数 | `positive items of`、`strictly positive items of` |
| 保留非负数 | `nonnegative items of`、`nonnegative values of` |
| 求和 | `sum of`、`total of` |
| 计数 | `count of`、`number of items in` |

有效声明按发布方标识或正文指纹相同的关系归组，关系可传递。正文指纹忽略标题，正文转小写，将空格、制表符和 CR/LF 折叠为单个空格，再计算 UTF-8 SHA-256。任何两个可解析声明的表达式不同即记录 `conflict`，同组内的分歧也生效。无此类分歧时，有有效摘录却找不到、无法解析或无法通过类型检查的声明记为 `undetermined`。余下有效声明少于两组记为 `insufficient`，两组以上一致记为 `agreed`。传输失败或无有效摘录的来源记录错误，不提供声明或支持。

语义回执使用 schema 4。`attempts` 记录 `source`、实际 `query` 和 `publisher`，失败行附 `error`，有效摘录附 `url`、`responseSha256`、`extractSha256`，以及规范化的 `claim` 与表达式 `claimKey` 或 `claimStatus: "unrecognized"`。顶层记录 `independentGroups` 和 `outcome`。仅 `agreed` 保存顶层 `claimKey` 与第一份完整 `excerpt`，并调用一次教练。暂存索引须把主题解析为唯一的一致表达式，随后走冻结留出、独立导出和签名发布。回退可通过新队列选择逐字比较或顺序回退，部署头按既有签名快照命令回退。

归组依赖操作者核实发布方。正文指纹检测规范化后相同的摘录，语义一致指受限表达式相同。此模式适用于提供声明行的资料源。

#### 从普通摘录提取定义

可选的 `"comparison":"semantic-prose"` 沿用语义比较的发布方、端点及请求预算。摘录可提供一条 `Claim:` 声明，或提供一条以句点结束且主语匹配主题的英文定义。主题名按模板剥离槽位 `{0}`/`{1}`（双槽同步移除 `{0} <介词> {1}` 中的介词如 `and`/`with`/`by`/`from`/`to`）后移除末尾 ` of`（若存在）。例如主题 `magnitude total of {0}` 可使用 `The magnitude total of a list is the sum of the absolute value of its entries.`，标量主题 `fourth power of {0}` 可使用 `The fourth power of an integer is the square of the square of the integer.`，二元主题 `squared difference of {0} and {1}` 可使用 `The squared difference of two integers x and y is subtract y from the square of x.`。支持三类槽位签名的主语形式，谓语使用 `is` 或 `equals`：

- 列表（`[1]`）：`The <主题名> of a[n] [<修饰词>] [integer] list`、`For a[n] [<修饰词>] [integer] list, its <主题名>`
- 标量（`[0]`）：`The <主题名> of a[n] [<修饰词>] integer|number`、`For a[n] [<修饰词>] integer|number, its <主题名>`
- 二元标量（`[0,0]`）：`The <主题名> of [two] [<修饰词>] integers|numbers [x and y]`、`For two [<修饰词>] integers|numbers [x and y], their <主题名>`

列表定义谓语使用两步列表操作（支持 `the` 与 `values`/`its values`/`its entries`/`its elements`）；标量与二元标量定义谓语支持两步标量原语（`negate`/`negative of`/`change the sign of`、`absolute value of`/`magnitude of`、`square of`、`add ... and ...`/`sum of ... and ...`/`total of ... and ...`、`subtract ... from ...`/`difference of ... and ...`/`difference between ... and ...`、`multiply ... and ...`/`multiply ... by ...`/`product of ... and ...`、`minimum of ... and ...`/`smaller of ... and ...`、`maximum of ... and ...`/`larger of ... and ...`），单槽叶节点支持 `x`/`it`/`the integer`/`the input`/`the value`（散文定义亦允许省冠词与 `that integer`/`its value`/`its input`/`its integer`），双槽叶节点支持 `x`/`the first integer|input|value` 与 `y`/`the second integer|input|value` 并强制校验全部槽位均被引用、无多槽互漏或未绑定槽位。摘录内重复的匹配定义、声明和定义同时出现、含引号或撇号、同句的条件或否定、未结束的定义及类型不符均进入无法判定路径。

在 `semantic-prose` 中，即使类型化定义或显式声明本身可解析，其他句子和摘录尾部仍须检查适用范围、例外、否定和更正。按小写 ASCII 词切分，整词线索包括 `only`、`solely`、`if`、`unless`、`when`、`except`、`excluding`、`otherwise`、`assuming`、`provided`、`however`、`but`、`instead`、`correction`、`incorrect`、`wrong`、`never`、`not`、`restricted`、`limited`，以及隐含域约束词 `must`、`requires`、`require`、`required`、`assumes`、`assume`、`assumed`、`nonempty`、`nonzero`、`undefined`、`omitted`、`ignored`、`excluded`。也匹配相邻词组 `applies to`、`valid for`、`subject to`、`defined as`、`referred to`。定义主语中的隐含域修饰词（如 `of a nonempty list`、`for a positive integer list`、`of a positive integer`、`of two positive integers x and y`）与定义句内逗号或分号后的限定从句同样计入限定。跨句筛查按主语与预期槽位元数追踪话语作用域：显式引入其他概念主语或不同槽位元数主语且未提及目标主题的句子及其紧随指代句不误伤目标主题的无条件定义；一旦进入目标定义、`Claim:` 或提及目标主题的句子，则切回目标作用域并继续拦截后续指代或修正限定。命中第一项线索时，有效摘录回执使用 `claimStatus: "qualified"` 和 `qualification`，该声明不参与计票。若其他无条件有效声明分歧，结果为 `conflict`，其余情况为 `undetermined`。两种结果均在检索阶段拒绝。

两份可解析摘录若未直接命中同发布方或相同正文指纹，再比较连续同文。先用小写 ASCII 字母和数字切词，其他字符作分隔符，再查找最长连续同词串。共有至少 12 个连续词时合并其支持票数，较短的重合保留原票数。归组关系可传递。分歧检查仍覆盖所有可解析声明，包括同组内部。

摘录可以在正文末尾独占一行写 `Adapted from: <URL>` 或 `Reprinted from: <URL>`。两种前缀忽略大小写，识别 LF、CRLF 和 CR 换行。仅接受一条尾注，URL 至多 512 字节，必须是 SDK 可严格解析的绝对 HTTPS 地址。回环验收也接受 `http://127.0.0.1`。同一规范 URL 或指向本轮另一份可解析摘录的 URL 均触发归组。规范化保留路径和查询的原样比较。归组与发布方、正文指纹及连续同文关系共同传递，组内的声明分歧仍阻止发布。格式错误、重复或位于正文中间的转载行记录为无法判定。引用仅在本地作比较，网络请求仍限于配置的资料源和获准的教练请求。

当前普通摘录回执使用 schema 6，沿用 schema 5 的 `sharedPassages`，并新增 `sharedAttributions`。两个数组均用从零开始的 `first`、`second` 标识 `attempts` 中的两行。`sharedPassages` 另记最长同词串的 `words`。已由同发布方或正文摘要匹配的两行省略同文比较。可解析行的 `claimOrigin` 为 `explicit` 或 `definition`。有效转载行另存规范化 `attributedUrl` 与移除转载尾注后的 `contentSha256`，用于正文归组。`extractSha256` 仍覆盖完整规范化摘录。声明解析、限定筛查和连续同文检查使用移除尾注后的正文。`sharedAttributions` 记录命中转载关系的两行。无效转载记录 `attributionStatus: "invalid"` 与 `claimStatus: "unrecognized"`。

通过时，顶层 `claim` 保存第一份认可的规范化声明，教练只收到该声明作为参考。原始 URL、标题和采用的摘录留在本地回执。共同声明仍须通过暂存索引和签名发布门。

同文归组可以发现局部转载。常用长模板、共同引用及错误归属可能触发归组。显式转载声明只能减少独立票数，来源未标注的改写、URL 别名和实际归属仍可能漏检。跨句线索采用正文的保守匹配，背景句有相同词语时也可能拒绝，隐含限定或分散在摘录之外的上下文可能漏检。开放句式、限定语义的作用域以及数学等价判定仍待研究。

`decision.json` 和已提交的队列回执用 `retrievalSha256` 绑定检索回执，包括 schema 2 的全失败回执和 schema 3 至 6 的拒绝回执。重开校验该文件和回执，无需再次联系来源或教练。中断后的新尝试允许重新检索。省略主题的 `retrieval` 时使用原教练流程。已认领的队列固定策略摘要，修改检索配置需使用新队列目录。[双版检索验收](../build/evidence/runs/task-learning-retrieval/RESULT.md) · [开发版明细](../build/evidence/runs/task-learning-retrieval/development/results.json) · [发布版明细](../build/evidence/runs/task-learning-retrieval/release/results.json) · [公开 HTTPS 探测](../build/evidence/runs/task-learning-retrieval/public-https.log) · [首次交接回归](../build/evidence/runs/task-learning-retrieval/task-learning-handoff-development.log) · [交接复验](../build/evidence/runs/task-learning-retrieval/handoff-dev-recheck.log)

[多来源双版验收](../build/evidence/runs/task-learning-multi-source/RESULT.md) · [多来源开发版明细](../build/evidence/runs/task-learning-multi-source/development/results.json) · [多来源发布版明细](../build/evidence/runs/task-learning-multi-source/release/results.json) · [独立方法验证清单](../build/evidence/runs/task-learning-multi-source-methods/runner.json)

[自动查询双版验收](../build/evidence/runs/task-learning-auto-query/RESULT.md) · [自动查询开发版明细](../build/evidence/runs/task-learning-auto-query/development/results.json) · [自动查询发布版明细](../build/evidence/runs/task-learning-auto-query/release/results.json) · [自动查询独立方法验证清单](../build/evidence/runs/task-learning-auto-query-methods/runner.json)

[来源比较双版验收](../build/evidence/runs/task-learning-source-comparison/RESULT.md) · [开发版明细](../build/evidence/runs/task-learning-source-comparison/development/results.json) · [发布版明细](../build/evidence/runs/task-learning-source-comparison/release/results.json) · [首轮回归失败记录](../build/evidence/runs/task-learning-source-comparison/development-first.log) · [独立方法验证清单](../build/evidence/runs/task-learning-source-comparison-methods/runner.json)

[语义比较双版验收](../build/evidence/runs/src-sem/RESULT.md) · [开发版明细](../build/evidence/runs/src-sem/development/results.json) · [发布版明细](../build/evidence/runs/src-sem/release/results.json) · [独立方法验证清单](../build/evidence/runs/src-sem-methods/runner.json)

[摘录定义双版验收](../build/evidence/runs/src-prose/RESULT.md) · [开发版明细](../build/evidence/runs/src-prose/development/results.json) · [发布版明细](../build/evidence/runs/src-prose/release/results.json) · [独立方法验证清单](../build/evidence/runs/src-prose-methods/runner.json)

[跨句作用域与隐含限定双版验收](../build/evidence/runs/p09-cross-clause-scope/RESULT.md) · [学习开发版明细](../build/evidence/runs/p09-cross-clause-scope/development/results.json) · [学习发布版明细](../build/evidence/runs/p09-cross-clause-scope/release/results.json) · [检索开发版明细](../build/evidence/runs/p09-cross-clause-scope/retrieval-development/results.json) · [检索发布版明细](../build/evidence/runs/p09-cross-clause-scope/retrieval-release/results.json)

[多槽位与分型槽位自主学习双版验收](../build/evidence/runs/p09-multi-slot/RESULT.md) · [学习开发版明细](../build/evidence/runs/p09-multi-slot/development/results.json) · [学习发布版明细](../build/evidence/runs/p09-multi-slot/release/results.json) · [检索开发版明细](../build/evidence/runs/p09-multi-slot/retrieval-development/results.json) · [检索发布版明细](../build/evidence/runs/p09-multi-slot/retrieval-release/results.json)

[多槽位与标量槽位语义检索双版验收](../build/evidence/runs/p09-retrieval-slots/RESULT.md) · [学习开发版明细](../build/evidence/runs/p09-retrieval-slots/development/results.json) · [学习发布版明细](../build/evidence/runs/p09-retrieval-slots/release/results.json) · [检索开发版明细](../build/evidence/runs/p09-retrieval-slots/retrieval-development/results.json) · [检索发布版明细](../build/evidence/runs/p09-retrieval-slots/retrieval-release/results.json)

[跨句限定双版验收](../build/evidence/runs/src-scope/RESULT.md) · [开发版明细](../build/evidence/runs/src-scope/development/results.json) · [发布版明细](../build/evidence/runs/src-scope/release/results.json) · [独立方法验证清单](../build/evidence/runs/src-scope-methods/runner.json)

[显式转载归组双版验收](../build/evidence/runs/src-at/RESULT.md) · [开发版明细](../build/evidence/runs/src-at/development/results.json) · [发布版明细](../build/evidence/runs/src-at/release/results.json) · [独立方法验证清单](../build/evidence/runs/src-at-methods/runner.json)

`DIRECTORY` 是调用方准备的空目录。`attempt.json` 记录本轮输入摘要并独占该目录。`decision.json` 记录基线状态、题目计数和本轮结果。`no-gap`、`ambiguous-topic`、`capacity` 不调用教练，`rejected` 记录失败阶段，`published` 提供 `index.rgi` 的 `indexSha256`、`indexSignature` 和 `acceptanceSignature`。请求及网络状态可从 `request.json` 和 `response-meta.json` 复核。通过课程格式校验后保存结构化 `course.json`。下一轮使用新目录，并继承已发布的索引、累积账本及两份签名。部署时用快照发布、启用和回退命令。结果目录缺少完整 `published` 回执时视为中断，继续使用已启用版本。

双版回环验收选中并归纳列表绝对值求和，在未参与发现的组合任务上通过原生及独立导出执行。旧任务响应摘要一致，回退恢复基线响应。错误模板、错误方法和错误留出值均未发布。[验收记录](../build/evidence/runs/p09-task-learning/RESULT.md)

### 后台队列与中断恢复

```text
agent task-learn-queue MANIFEST DIRECTORY --verify-export PYTHON VERIFIER --sign PRIVATE_KEY TRUSTED_KEYS
```

`MANIFEST` 是操作者准备的 schema 1 对象。`modules`、`parentSha256`、`coach`、`transport`、`priorAcceptance` 与 `task-learn` 一致，固定种子索引、教练及种子账本。`jobs` 按数组顺序执行，含 1 至 32 项，每项提供 `batch` 的 `{path,sha256}` 和本轮 `topics`。主题中的账本仍须为累积账本，完整保留本轮实际父版本的账本前缀。可将以前的留出组合纳入后续批次的保持任务。`intervalMs` 为 0 至 60000，控制同一工人进程内两次新尝试之间的等待。路径按启动目录解析，使用同一工作目录、原清单和状态目录恢复。状态目录及签名配置由操作者控制。

执行前准备空 `DIRECTORY`。`.queue.lock` 在执行期间持有进程锁，`queue.json` 固定清单摘要与工作目录。每项使用 `job-<序号>-attempt-<序号>/`。有 `attempt.json` 且缺少 `decision.json` 表示中断，下一次启动在新尝试目录里重试一次，保留原证据。中断发生在教练接收请求之后时，该批次可能再发一次 POST。连续两次中断会报告当前批次并停止。已有完整决定的批次在恢复时不再次联网。已有拒绝会记录下来并继续处理后续项，容量耗尽会结束本队列。

每次成功发布的尝试保存 `index.rgi`、`acceptance.json` 和签名回执。下一轮自动继承这组文件。恢复按原顺序复核尝试摘要、索引父链与验收签名。`result.json` 给出 `drained` 或 `capacity`、各项状态和尝试次数、最终 `head` 及其账本引用，正常重开会核对同一结果。发布和线上激活仍是单独操作。该命令可作为后台进程运行，处理固定清单后退出。开发版和发布版均在第二轮 HTTP 请求期间终止进程并成功恢复，首轮未重复请求，完成后重开零联网。Windows 断电持久性仍待验证。[验收记录](../build/evidence/runs/task-learning-queue/RESULT.md)

### 运行期间投递学习批次

```text
agent task-learn-watch POLICY DIRECTORY --verify-export PYTHON VERIFIER --sign PRIVATE_KEY TRUSTED_KEYS
agent task-learn-submit DIRECTORY BATCH
```

首次启动工人使用空目录，等待 `inbox.json` 出现后即可提交。`POLICY` 固定 schema 1 的 `modules`、`parentSha256`、`coach`、`transport`、`priorAcceptance`、`intervalMs` 和 `topics`，并提供 `pollMs`（20 至 5000 毫秒）与 `idleTimeoutMs`（0 表示持续等待，正值最多 3600000 毫秒）。`topics` 沿用单轮学习的模板、类型、验收文件引用和冻结留出，也可省略 `pattern` 与 `type`，由父索引在失败阶段上通过最小残差跨度剥离已掌握的外层与内层规则，并结合批次与留出任务的类型约束位掩码自举推断唯一短语模板 `<prefix> {0}` 和返回类型 `0 | 1`。每个主题的验收文件只提供该主题的新增 `cases`。工人根据实际学习头追加新例，通过既有发布门验证完整前缀、独立导出、签名及留出执行。重开使用同一策略文件内容、启动工作目录和状态目录。策略及状态目录由可信本地操作者管理。

提交方给出与单轮命令同格式的批次文件，最多 256 KiB。CLI 检查批次格式，并在短期投递锁内原子提交 `job-<序号>.json`。批次原始字节随入件保存，提交后可移走原文件。成功时 stdout 返回 `schemaVersion`、`job` 和 `batchSha256`，相同字节重投返回同一回执。多个提交方按取得投递锁并提交的顺序分配编号。`.watch.lock` 保证只有一个工人，工人执行或等待时仍可提交。

`job-<序号>-result.json` 记录批次摘要、状态、尝试次数和该批次处理后的 `head`。工人按编号顺序复核已提交结果，已完成批次重开零联网。中断后的未完成批次最多补一次尝试，第二次中断后记为 `interrupted` 并继续。拒绝、容量和中断终态仍保留其回执。省略 `rotation` 时沿用原有单目录布局，最多接收 32 个不同批次，处理完第 32 批后退出。[单目录双版验收](../build/evidence/runs/task-learning-inbox/RESULT.md)

#### 自动分段轮换

可以在新队列的 `POLICY` 加入 `"rotation":{"jobsPerSegment":32,"maxSegments":8}`。`jobsPerSegment` 允许 1 至 32，`maxSegments` 允许 2 至 16。两个命令仍指向同一个队列根目录。该模式使用 schema 2 的 `inbox.json` 固定分段配额，首个新批次提交时创建 `segment-1/`。各段内部文件按局部序号命名，CLI 回执 `job` 使用从 1 开始的全局序号。

每段的所有批次拿到终态回执后，工人提交 `seal.json`，记录段号、按顺序排列的批次 SHA-256、紧凑 JSON 回执数组的 SHA-256 和末尾的已验证 `head`。此前若该段已收满，唯有重复投递能返回原编号，新批次需在封存后重投。后一段由首个新批次创建，工人在同一进程内继承上一段的头并继续等待。重开会依序校验尝试、回执、父链、签名及封存记录，然后接续未完成段。

末段封存后工人退出。达到总配额后仍可查询同字节批次的原编号。封存保留批次、尝试和发布物。线上激活与回退使用快照命令。Windows 断电恢复仍待验证。[分段轮换双版验收](../build/evidence/runs/task-learning-rotation/RESULT.md)

#### 跨根目录交接

```text
agent task-learn-handoff POLICY SOURCE BUNDLE --sign PRIVATE_KEY TRUSTED_KEYS
```

用源队列原有的 `POLICY`、启动工作目录和状态目录运行。源队列须启用轮换，且配置中的所有段都已封存。`BUNDLE` 是操作者在队列外预先创建的普通目录。导出离线复核批次、尝试、回执、封存、索引父链和账本签名，复用源队列的工人锁。包目录的父目录用 `.task-learning-handoff.lock` 串行化导出。

包内有 `index.rgi`、全部 `requirement-<sha256>.rgi` 祖先、`acceptance.json` 和最后提交的 `handoff.json`。清单以独立 RSA 签名域绑定学习头的两份发布证明和按原编号排列的批次 SHA-256。空账本沿用种子的无签名约定。导出重试会复核并复用已经写入的正确文件，补齐尚未提交清单的包。清单已提交时，缺失或损坏的文件会使导出失败。源队列留存原始任务、教练请求、尝试及失败证据，按项目归档流程另行保留。

新队列仍用 `task-learn-watch` 启动。新策略添加 `"handoff":{"path":"BUNDLE/handoff.json","sha256":"<清单文件的 SHA-256>"}`，删去 `parentSha256` 和 `priorAcceptance`，`modules` 仅提供 `schemaVersion`、`listCheckpoint` 和可选 `listMethod`。使用信任交接签名和既有索引、账本签名的 `TRUSTED_KEYS`。工人先检查清单摘要、签名和包内引用，再在空目标目录创建 schema 3 的 `inbox.json`。目标仍需自己的列表模块、课程配置与主题验收文件。保留交接包及其路径供目标重开和重放。源目录可移走，线上快照引用源目录时应先解除其依赖。

旧批次按字节摘要返回原编号，新批次从历史之后连续编号。本地尝试文件仍使用段内编号。继承历史与新根配置配额合计最多 2,048 批。计划再次交接时，为新根启用轮换并封存其全部段。目标队列尚未启用线上版本时，可继续使用原有线上快照或原队列证据。恢复已启用的旧版本走快照回退流程。[交接双版验收](../build/evidence/runs/task-learning-handoff/RESULT.md) · [开发版明细](../build/evidence/runs/task-learning-handoff/development/results.json) · [发布版明细](../build/evidence/runs/task-learning-handoff/release/results.json)

### 独立导出发布实测

158 个 Zan 源通过格式检查，开发版与发布版构建及原生自测通过。两版各通过 10 项统一入口验收，其中发布门测试覆盖缺少验证参数、脚本不存在、验证器非零退出、回执错误和正确回执后暂存字节被篡改。每种失败均退出 1，未创建目标文件，暂存目录已清理。两版课程回归各通过 21 项，覆盖梯度、固定容量回放、独立 oracle、跨进程恢复及损坏快照拒绝。[构建清单](../build/evidence/runs/requirement-export-gate/runner.json) · [开发版日志](../build/evidence/runs/requirement-export-gate/routing-development.log) · [发布版日志](../build/evidence/runs/requirement-export-gate/routing-release.log) · [课程回归归档](../build/archive/requirement-export-method-regression.json)

正式发布的索引为 1,577,591 字节。对已发布字节重跑独立验证器，得到同一 SHA-256 的 `tasks=66 cases=424` 回执。固定摘要的组合请求筛出 `[7, 4]`，返回整数 `65`。首轮示例在安装多个 Python 的机器上把多个解释器路径传给了 CLI，改为取命令搜索顺序中的首个路径后重放通过。[发布回执与重放命令](../build/evidence/runs/requirement-export-gate/example.log) · [索引](../build/evidence/runs/requirement-export-gate/methods.rgi) · [严格配置](../build/evidence/runs/requirement-export-gate/modules.json) · [组合请求](../build/evidence/runs/requirement-export-gate/request.json) · [求解结果](../build/evidence/runs/requirement-export-gate/result.json) · [首次示例日志](../build/evidence/runs/requirement-export-gate/example-initial.log)

此前严格加载改造中，两版各通过 9 项统一入口验收。测试独立计算发布摘要，并覆盖同路径换件、未访问桶损坏、旧索引和 JSON 拒绝、纯列表按需加载以及严格组合求解。普通加载的规模回归两版各通过 5 项，覆盖 250,000 条版本 1 规则、损坏拒绝和历史快照转换。严格模式的延迟和峰值内存尚未实测。[历史构建清单](../build/evidence/runs/requirement-published-index/runner.json) · [发布版验收](../build/evidence/runs/requirement-published-index/routing-release.log) · [开发版验收](../build/evidence/runs/requirement-published-index/routing-development.log) · [规模归档](../build/archive/published-index-scale-regression.json) · [二十五万规则报告](../build/evidence/runs/published-index-scale-regression/index-cold-250000.json)

### 使用与回滚

正式发布须传入可信 Python 3.11+ 与项目验证脚本的绝对路径。验证器是有权出具回执的本地程序，应从可信项目副本选取。旧的三参数发布调用需补齐验证参数。构建、自测、推理与回滚继续沿用现有入口。

以下从项目根目录运行，使用已有的 `build/current/agent.exe`。命令参数与 JSON 路径字段中的相对路径均按进程当前工作目录解析。输出须为新文件，父目录须已存在。

```powershell
$python = (Get-Command python -CommandType Application | Select-Object -First 1).Source
$verifier = (Resolve-Path scripts/verify_requirement_export.py).Path
& ./build/current/agent.exe requirement-method-publish config/requirement-method-learning.json build/current/task-methods.rgi --verify-export $python $verifier
```

把以下模块配置保存为 `build/current/task-modules.json`。`listCheckpoint` 和 `expressionCheckpoint` 是必填路径，后者接受 v1/v2 JSON 或 `.rgi`。`listMethod` 可省略，只有列表分支的合法前缀计数请求才加载该快照。

```json
{
  "schemaVersion": 1,
  "listCheckpoint": "build/evidence/runs/list-learning-active/student.json",
  "listMethod": "build/evidence/runs/list-prefix-induction/induced.json",
  "expressionCheckpoint": "build/current/task-methods.rgi"
}
```

将以下表达式请求保存为 `build/current/task-expression.json`。

```json
{"schemaVersion": 1, "text": "energy of square every item in values"}
```

将以下列表请求保存为 `build/current/task-list.json`。列表路由识别三个完整声明子句 `input integer list`、`input is an integer list` 和 `given a list of integers`，允许大小写及空白变化，子句可由句点、分号或换行分隔。列表请求须传整数数组 `values`，表达式请求只传 `schemaVersion` 与 `text`。

```json
{
  "schemaVersion": 1,
  "text": "Input integer list. Retain each value at its third occurrence. Return the ordered list. At most 66 input items. Allow 768 workspace bytes. Use Python.",
  "values": [7, -3, 4, 7, 0, -3, 4, 9, 7, 0, 4, 9]
}
```

```powershell
& ./build/current/agent.exe task-solve build/current/task-modules.json build/current/task-expression.json build/current/task-expression-result.json
& ./build/current/agent.exe task-solve build/current/task-modules.json build/current/task-list.json build/current/task-list-result.json
```

响应由 `schemaVersion: 1`、`module`（`list` 或 `expression`）和 `result` 组成。`result` 沿用 `list-solve` 或 `requirement-generate` 的结果，包括领域拒绝状态。上述列表请求的 `result.execution.items` 为 `[7, 4]`，表达式请求在 `result.source` 返回 Python 源码。写出响应时进程退出 0，非法文档或所需快照缺失、损坏等错误退出 1。本节两个示例分别使用列表计划与表达式图；两者也可通过下节的有类型数据流组合。

要恢复旧表达式规则，将 `expressionCheckpoint` 改回基线 `build/evidence/requirement-induction/student.json` 或已有旧 `.rgi`，用新的结果路径再次求解。该基线下上述 `energy` 请求的 `result.status` 为 `1`，旧规则仍可处理 `sum of the supplied list`。

### 首次统一入口验收

首次接入时，156 个 Zan 源通过格式检查，开发版和发布版构建及原生自测通过。独立 Python 通过子进程核对统一响应与旧入口一致、生成源码行为、新文本组合、发布拒绝以及基线 JSON 和旧索引回滚。两版各 4 项均通过。当时发布命令只运行 Zan 原生验收，Python 在发布命令之外用于跨进程验收。[构建清单](../build/evidence/runs/task-routing-verification/runner.json) · [开发版日志](../build/evidence/runs/task-routing-verification/routing-development.log) · [发布版日志](../build/evidence/runs/task-routing-verification/routing-release.log)

发布索引实测为 1,577,591 字节，含 40 条基础规则和 6 条新增方法。两个课程与固定方法题之外的组合在发布索引上均生成预期结构，切回基线后均返回状态 1。以下示例配置可在项目根目录直接使用，重放时指定新的结果路径。[索引](../build/evidence/runs/task-routing-verification/methods.rgi) · [启用配置](../build/evidence/runs/task-routing-verification/modules.json) · [回滚配置](../build/evidence/runs/task-routing-verification/modules-rollback.json) · [请求、输出与命令日志](../build/evidence/runs/task-routing-verification/examples.log)

用本轮两版二进制重跑冻结课程，固定方法题执行通过 112/112，旧题执行通过 312/312，两版各 21 项独立课程验收通过。列表位宽、回滚和导出回归两版各 7 项通过，其中 Zan 导出核对生成结构，未再次编译。[课程结果](../build/evidence/runs/task-routing-method-regression/results.json) · [课程归档清单](../build/archive/task-routing-method-regression.json) · [列表开发版日志](../build/evidence/runs/task-routing-verification/list-development.log) · [列表发布版日志](../build/evidence/runs/task-routing-verification/list-release.log)

```powershell
python -I -B tests/test_task_routing.py --exe build/current/agent-debug.exe
python -I -B tests/test_task_routing.py --exe build/current/agent.exe
```

## 列表与表达式组合

在上述列表请求的 `text` 末尾加一个非空子句 `Then compute energy of values.`。仍用 `task-solve MODULES REQUEST OUTPUT` 和请求 schema 1。组合子句可用英文句点、分号或换行与列表段分隔。计算必须是最后一个非空子句，关键字忽略大小写及子句内多余的空格和制表符。列表段须声明 `Return the ordered list` 与 Python 目标。

`values` 在计算表达式中绑定到筛选后的有序列表，表达式须引用该输入且不能引用 `x` 或 `y`。输入长度及 `[-1024, 1023]` 值域沿用列表阶段的约束。阶段之间最多传 64 项，计算每个节点的整数结果或列表元素须在 `[-1000000, 1000000]` 内。原始输入可以超过 64 项，长度上限在筛选之后再检查。

成功响应的 `module` 是 `pipeline`。`result` 的 `architecture` 为 `list-expression-pipeline-v1`，`schemaVersion` 为 1，`status` 为 0，`stage` 和 `detail` 为空。`key` 是表达式结构键。`value` 用 `{"type":0,"scalar":65}` 或 `{"type":1,"items":[...]}` 表示样例执行结果。上述组合在筛出 `[7, 4]` 后返回 65。`source` 中的 `solve(values)` 可对其他合法输入重复调用，无需读取快照。Zan 和组合导出的 Python 都检查输入与各阶段边界。旧版独立表达式导出仍沿用原有范围协议。

列表解析拒绝以 `stage: "list"` 返回原状态。表达式未知、歧义或预算耗尽以 `stage: "expression"` 返回 1、2 或 3。类型或目标绑定失败以 `stage: "binding"` 返回 1。拒绝响应带 `detail`，`key` 和 `source` 为空且省略 `value`。空或非末尾计算子句、所需快照错误和样例执行越界走 CLI 错误路径，退出 1 且不写结果。切回不含对应方法的表达式快照后，使用该方法的组合按表达式未知处理。

两版各通过 8 项统一入口独立验收，覆盖索引回滚、同一导出换输入、筛后 64/65 项边界、中间节点溢出和旧入口响应对照。旧方法课程两版各通过 21 项验收，列表方法两版各通过 7 项验收。首轮课程回归发现新增字段破坏原生自测报告的固定结构，移除该字段后复验通过。[构建清单](../build/evidence/runs/list-expression-pipeline/runner.json) · [开发版统一入口验收](../build/evidence/runs/list-expression-pipeline/routing-development.log) · [发布版统一入口验收](../build/evidence/runs/list-expression-pipeline/routing-release.log) · [课程回归](../build/archive/list-expression-method-verified.json) · [首轮失败归档](../build/archive/list-expression-method-regression.json)

[组合请求](../build/evidence/runs/list-expression-pipeline/request.json) · [执行结果与源码](../build/evidence/runs/list-expression-pipeline/result.json) · [回滚结果](../build/evidence/runs/list-expression-pipeline/rollback-result.json)

## 多阶段任务图

`task-solve MODULES REQUEST OUTPUT` 接受 schema 2 的显式任务图。根对象包含 `schemaVersion`、`values` 和 `stages`。原始 `values` 可为空，最多 2048 项，元素须为 `[-1024, 1023]` 内的整数。阶段按数组顺序执行，最多 8 个且至少有 1 个，末阶段决定结果。引用从 0 编号，只能指向较早的阶段。列表端口还可用 `-1` 绑定原始输入。

| 阶段 | 字段和绑定 | 结果 |
|---|---|---|
| `kind: "list"` | 必填 `input`，以及 `requirement` 或单段列表 `text` 二选一。结构化字段沿用 `list-solve`，支持 `valueRange`。输出目标须为 Python。 | 有序整数列表或命中数量 |
| `kind: "expression"` | 必填 `text`。按需用 `values` 绑定列表，用 `x`、`y` 绑定标量。填写的端口须与表达式实际使用的端口一致。 | 有界整数或整数列表 |

列表可以被多个阶段引用，每个列表阶段按收到的列表重新计数。列表阶段间可以传递至多 2048 项，且须满足接收阶段的 `maxItems` 和整数值域。进入表达式阶段时，列表上限为 64 项。表达式内各节点的整数或列表元素须在 `[-1000000, 1000000]` 内。导出的 `solve(values)` 按同一顺序及边界执行，无需读取模块文件。

```powershell
& ./build/current/agent.exe task-solve build/evidence/runs/requirement-export-gate/modules.json build/evidence/runs/typed-task-graph/request.json build/current/graph-example.json
```

四阶段示例先筛出区间 `[4, 7]` 内各值第三次出现的位置，得到 `[7, 4]`。两个表达式阶段分别计算数量 `2` 和平方和 `65`，末阶段用 `x` 和 `y` 绑定这两个结果，返回 `63`。部署时也可用同一快照的 `active.json` 替换 `MODULES`。[示例请求](../build/evidence/runs/typed-task-graph/request.json) · [原生结果和源码](../build/evidence/runs/typed-task-graph/result.json) · [快照发布和回滚](TASK-SNAPSHOTS.md)

响应外层仍用 schema 1，`module` 为 `graph`。`result` 包含 `schemaVersion: 1`、`architecture: "typed-task-graph-v1"`、`status`、`stage`、`detail` 和 `source`。成功时 `status` 为 `0`，`stage` 为 `-1`，`detail` 为空，`value` 用 `{"type":0,"scalar":63}` 或 `{"type":1,"items":[...]}` 表示。某阶段无法解析时，状态 `1`、`2`、`3` 分别表示未知、歧义和预算耗尽，`stage` 是第一个解析失败阶段的编号，`source` 为空且省略 `value`。全部阶段解析成功后才校验连线的结果类型并执行。格式、引用、类型或执行边界错误使 CLI 退出 1，结果文件仅在构造完整响应后创建。

调用方提供阶段分解及连线。模块各自沿用受控文本契约。需要两阶段简写时仍可提交 schema 1 的 `Then compute` 请求。知识版本可按快照契约回滚。旧可执行文件接收 schema 1 请求。[区间接口](LIST-LEARNING.md#结构化前缀计数区间) · [独立验收入口](../tests/test_task_graph.py)

165 个 Zan 源通过格式检查，两版构建和原生自测通过。两版各通过 10 项图及区间验收、10 项旧路由、8 项快照、2 项签名和 10 项列表回归。图验收覆盖分叉汇合、2048 项列表链、接收端值域、拒绝及生成的 Python。发布版另编译运行扫描和位压缩表两份区间 Zan 导出。分层 7 项和 30 个 Python 源的语法检查通过。[构建日志](../build/evidence/runs/typed-task-graph/build.log) · [开发版图验收](../build/evidence/runs/typed-task-graph/task_graph-development.log) · [发布版图验收](../build/evidence/runs/typed-task-graph/task_graph-release.log) · [Zan 区间导出验收](../build/evidence/runs/typed-task-graph/zan-range-release.log)

```powershell
python -I -B tests/test_task_graph.py --exe build/current/agent-debug.exe
python -I -B tests/test_task_graph.py --exe build/current/agent.exe --compile-zan
```

## 从文本推断任务图

向 `task-solve MODULES REQUEST OUTPUT` 提供 schema 3 请求。根对象恰含 `schemaVersion: 3`、`text` 和 `values`。`text` 是 1 至 8192 字节的受控英文，条款用句点、分号或换行分隔，忽略大小写。表达式条款开头的 `Then` 允许省略最多两个操作数，支持尾部及部分句中位置。`values` 仍是最多 2048 项、元素位于 `[-1024, 1023]` 的整数数组。

```json
{
  "schemaVersion": 3,
  "values": [7, -3, 4, 7, 0, -3, 4, 9, 7, 0, 4, 9],
  "text": "Retain each value at its third occurrence. Keep values between 4 and 7. Return the ordered list as picked. Compute count of result picked as tally. Compute energy of result picked as score. Return subtract result tally from result score."
}
```

求解器将相邻的列表条款合为一个阶段，其余条款交给表达式模块。列表阶段默认从原始数组读取，返回保序列表，保留重复值，允许 2048 项和 0 字节额外工作空间，目标为 Python。显式出现顺序或频次条款时使用相应的列表语义。`Keep values between A and B` 指定整数闭区间，可与符号筛选叠加。要从另一个结果开始列表阶段，在首条列表条款前加 `From result NAME,` 或 `From the previous result,`。列表输出条款和表达式可用 `as NAME` 为结果命名。名称为 1 至 32 个 ASCII 字母，在同一请求内唯一。

表达式使用当前模块中的已发布方法和基础规则。`result NAME` 和 `the previous result` 分别引用已命名结果与紧邻的上一结果。`values` 和 `the supplied list` 始终指原始输入。同一表达式支持一个列表和两个不同的标量输入，同一引用可重复使用。列表传给表达式时最多 64 项。末阶段决定结果，最多 8 个阶段。

表达式中的 `the result` 和列表前缀 `From the result,` 从先前阶段输出中选择来源。原始输入需要显式引用。同一阶段内多次出现 `the result` 时共用一个来源。列表阶段要求列表输入，表达式同时检查显式引用、端口数和语法所需类型。规划器按阶段保留可能的输出类型序列，后续阶段的输入约束可以排除较早的候选。只有整张图的程序结构和连线都唯一才运行样例。同一类型内不同的程序结构或连线仍算不同的图，多个语法推导生成同一结构键和连线时只计一次。需要明确来源时，可写 `result NAME`。

例如 `Keep only positive values. Compute count of values. Then compute sum` 最后一步对筛出的正数求和。计数结果的类型不符，原始数组仍需显式引用。`Then` 表达式优先保留已有的完整解析。当所有可达前缀均无法解析且搜索未耗尽时，规划器尝试在尾部补一个操作数，也允许同时补连接词 `of`。`Then compute energy` 可使用同一规则处理已发布方法。补一个操作数时，它与写明的 `the result` 共用来源。

单操作数补全也无法延伸任何前缀且搜索仍有预算时，规划器尝试补两个尾部操作数。尝试的后缀为 `A and B`、`of A and B` 和 `A from B`。原文本已以 `of` 结尾时跳过重复的 `of`。每个变体仍须匹配当前模块的语法，`A`、`B` 分别从早期阶段选择，允许引用同一阶段，也可以各自与写明的 `the result` 指向不同阶段。在上例中改用 `Then compute subtract sum of`，第一个操作数绑定正数列表并求和，第二个操作数绑定原数组的计数，生成计数减去正数和的程序。各变体的完整图一起判断唯一性。

已有尾部补全均不成立时，在写出的 `and` 或 `from` 前尝试补一个操作数，可同时补 `of`。单个句中空位仍无法延伸时，尝试两个句中空位，或一个句中空位加一个尾部空位。例如 `Then subtract from result total` 由已写出的 `from` 固定缺失操作数的位置，`Then add count of and count of result picked` 可由表达式的单列表端口确定两个计数共用 `picked`。补全只引用先前阶段，每个候选仍由当前语法及端口类型审查。多个同类型来源均满足约束时返回歧义。

中间阶段通过补全得到的结果如果无法接通后续阶段或满足声明的返回类型，规划器可退回最近一次补全，尝试下一优先级并重新推导后续连线。只要优先补全可以完成整张图，就保留该优先级并在其中判断唯一性。原文能解析的阶段保留原文解析。回退复用原文的解析缓存，并与正向搜索共用请求预算。样例执行和验收均在图构造完成后进行。

跨阶段补全的独立回归核对了省略与显式写法的图结构及生成源码、多个后续阶段的重新绑定、同类型来源歧义和共享预算耗尽。开发版和发布版各通过 76 项回归，均执行了 Zan 导出重编和独立对照。[回归用例](../tests/test_task_text.py) · [双版验收记录](../build/evidence/runs/cross-stage-typed-recovery/acceptance-summary.log)

条件阶段使用 `If EXPR is positive, then EXPR, otherwise EXPR`，测试也可写 `negative` 或 `zero`。两个逗号分隔三个表达式，`as NAME` 为整个阶段命名，可加前导 `Then`。三个表达式均使用当前模块的语法和先前阶段的引用。各部分独立选择 `the result` 的来源，同一部分内重复出现时共用来源。条件表达式必须产出整数，两臂必须同为整数或同为整数列表。规划器在样例执行前核对两臂的结构与连线，后续阶段仍可按输出类型排除候选。构造完成后先求条件，只执行选中的表达式。条件及选中臂沿用表达式运行时边界。

例如 `Compute count of values as tally. If result tally is zero, then return result tally, otherwise negate result tally as chosen. Return result chosen.` 对空数组返回 `0`，对三项输入返回 `-3`。该条件占一个图阶段。两臂可用括号包裹嵌套条件，外层为第 1 层，最多 3 层。

分支可用括号包住 2 至 8 个局部阶段，如 `(compute sum of values as total; then negate result total)`。最后一个阶段产生分支结果，前面的阶段各有 `as NAME`，仅能从同一分支块的后续阶段或其子分支访问。局部名称不能与可见名称重复。块内每个阶段可为表达式或带括号的条件。

若原文条件无法延伸任何可达前缀，分支内无法解析的表达式可补一个尾部操作数，必要时一并补 `of`。规划器按语法和类型检查先前的顶层结果与作用域中已定义的局部结果。写出的 `the result` 仍从先前顶层阶段选源，可与补出的操作数引用不同的结果。条件测试的操作数须写明。分支表达式已有解析时保留原文，即使两臂类型冲突也不补写。若两臂可形成不同的完整图，未执行的分支也会造成歧义。后续阶段可按类型排除图候选。

例如 `If count of values is positive, then (negate values as flipped; then sum), otherwise count of values.` 在非空输入上返回 `flipped` 的和。这里的 `sum` 等价于 `sum of result flipped`，因为该分支内只有 `flipped` 是可补入的列表。原始列表用 `values` 显式引用。[双版验收记录](../build/evidence/runs/conditional-operand-completion/acceptance-summary.log)

`Repeat N times from (EXPR), do (EXPR) [as NAME]` 是一个顶层阶段，`N` 为 0 至 16 的十进制整数。循环体中的 `the loop result` 引用上一次结果，首次引用种子。种子和循环体必须同为整数或同为整数列表。循环体原文无法解析时，可在尾部补一个 `the loop result`，也可一并补 `of`。例如 `Repeat 3 times from (values), do (negate)` 等价于 `do (negate the loop result)`。写出的 `the result` 仍引用先前的顶层阶段。能解析的原文保留优先级，结果类型冲突时报告失败。两个补法共享请求预算，若产生不同的完整图则报告歧义。种子的操作数须写明。零次循环仍验证循环体结构及绑定，执行时返回种子。导出程序使用有界 `range` 循环。schema 3 和 schema 4 的文本任务图均支持这些控制结构。[循环补全回归](../tests/test_task_text.py) · [双版验收记录](../build/evidence/runs/typed-repeat-carry/acceptance-summary.log)

每个表达式限 1024 字节和 96 个语法词元。条件阶段三个部分分别应用此上限，补出的项计入所在表达式的词元限制。顶层隐含引用最多尝试七个先前阶段。分支补入的操作数还可尝试最多 21 个可见局部结果。每个语法解析沿用索引检索、64 节点及 200000 步图表预算。每个表达式变体按端口布局复用解析结果。单个请求共用 32 个图表预算单位。每次图表解析消耗一个单位，句中补全的变体即使因端口类型不符而无需调用解析，也至少消耗一个单位。省略补全和条件阶段的各部分共用这个预算。没有完整图且回退尝试均失败时，报告可达最远路径中首次无法延伸或类型不匹配的阶段。证明存在多张完整图时报告这些已确认图最早的分歧阶段。搜索未完成且尚未证实多解时报告首次超预算的阶段，已确认的单图也须等待唯一性证明。

响应外层 `module` 为 `text-graph`。`result` 沿用图结果字段，`architecture` 为 `inferred-task-graph-v1`。成功时附加 `stages`，其中列表阶段包含 `input` 和实际 `requirement`，表达式阶段包含已绑定的 `x`、`y`、`values` 以及结构键 `key`。`type` 为 0 或 1，分别表示整数和列表，命名阶段另有 `name`。条件阶段的 `kind` 为 `conditional`，`test` 为 `positive`、`negative` 或 `zero`，`condition`、`whenTrue` 和 `whenFalse` 分别给出子阶段。分支块使用 `kind: "block"` 与有序 `stages`。循环使用 `kind: "repeat"`、`count`、`seed`、`body`。顶层阶段下标从 0 开始，`-1` 引用原始数组，`-16` 引用循环携带值，`-17` 开始按局部槽下标递减。遇到未知、歧义或超预算，返回 `status` 1、2 或 3 及失败阶段编号，`source` 为空，省略 `value` 和 `stages`。无效请求结构、非法文本字符和运行时输入或中间值越界使 CLI 退出 1。

```powershell
& ./build/current/agent.exe task-solve build/evidence/runs/requirement-export-gate/modules.json build/evidence/runs/task-text-planning/request.json build/current/text-graph-example.json
```

上述需求推断为四个阶段，筛出 `[7, 4]`，分别求数量与平方和，再按减法操作数顺序计算 `65 - 2 = 63`。同一接口支持快照指针。[示例请求](../build/evidence/runs/task-text-planning/request.json) · [实际响应与生成源码](../build/evidence/runs/task-text-planning/result.json) · [验收入口](../tests/test_task_text.py)

隐含引用示例从 `[4, 0, -5, 6, 8, 4, 3]` 筛出正数。`sum of the result` 得到 25。随后 `From the result,` 仍绑定正数列表，截取闭区间 `[4, 7]`。最后 `subtract the result from count of result window` 绑定先前的标量 25，计算 `3 - 25 = -22`。这一示例中的引用可逐阶段确定。[示例请求](../build/evidence/runs/task-text-result-binding/request.json) · [实际响应与生成源码](../build/evidence/runs/task-text-result-binding/result.json)

两版各通过 8 项文本推断验收及 40 项旧协议回归。独立 Python 按参考语义核对推断图和行为，覆盖条款换序、分支汇合、同一引用复用、全长列表、歧义和越界。快照回归包含文本请求与损坏组件拒绝。168 个 Zan 源通过格式检查，两版构建和原生自测通过，分层 7 项及 31 个 Python 源的语法检查通过。本轮未重跑上一轮的可选 Zan 区间导出编译。首轮发现保留重复值的内部编码与缺失条款编码冲突，以及测试发现误加载辅助类，修正后复验通过。[构建记录](../build/evidence/runs/task-text-planning/build.log) · [开发版文本验收](../build/evidence/runs/task-text-planning/task_text-development.log) · [发布版文本验收](../build/evidence/runs/task-text-planning/task_text-release.log) · [首轮证据归档](../build/archive/task-text-planning-initial.json)

加入 `the result` 后，开发版和发布版各通过 11 项文本验收和 40 项回归。两版各跳过一项可选的 Zan 区间导出重编。168 个 Zan 源通过格式检查，两版构建和原生自测通过。另通过 7 项分层检查、31 个 Python 源的语法检查及 180 项构建摘要核对。首轮摘要核对的日志路径有误，修正后全部通过。[验收目录](../build/evidence/runs/task-text-result-binding/) · [摘要复核](../build/evidence/runs/task-text-result-binding/build-identity.log)

跨阶段示例中，`negate the result` 可以对先前的列表或标量取负，紧接的 `absolute value` 仍接受两种类型。最后的 `From result magnitude, Keep every value` 要求列表，约束经两条引用排除标量路径。发布版在 `[-3, 0, 2, 2, 7]` 上生成五阶段程序并返回 `[2, 2, 7]`。[示例请求](../build/evidence/runs/task-text-joint-planning/request.json) · [实际响应与生成源码](../build/evidence/runs/task-text-joint-planning/result.json)

跨阶段规划的两版构建和原生自测通过，168 个 Zan 源通过格式检查。两版各通过 15 项文本验收和 40 项回归，各有一项可选 Zan 区间导出重编未运行。分层 7 项、31 个 Python 源语法和 180 项构建摘要核对通过。首轮开发版快照并发测试有一次 `active.json` 打开失败。加入 Windows 指针打开重试后，两版的快照、文本、路由和显式图复验均通过。[构建日志](../build/evidence/runs/task-text-joint-planning/build.log) · [首轮快照失败](../build/evidence/runs/task-text-joint-planning/task_snapshots-development-initial.log) · [复验记录](../build/evidence/runs/task-text-joint-planning/)

加入 `Then` 尾部操作数补全后，开发版和发布版各通过 17 项文本验收、10 项显式图回归、10 项旧路由回归及 8 项快照回归。两版各跳过一项可选的 Zan 区间导出重编。文本验收覆盖跨过类型不匹配的近邻结果、已发布的 `energy` 方法、减法操作数顺序、下游类型约束及同值来源的歧义。177 个 Zan 源通过格式检查，两版编译及原生自测通过，另通过 7 项分层检查、32 个 Python 源语法检查及 214 项构建输入和日志摘要核对。首轮构建末尾检测到共享编译器摘要变更，最终验收使用重新构建并校验过的两版产物。[最终构建](../build/evidence/runs/task-text-omitted-operand/build.log) · [双版验收及摘要](../build/evidence/runs/task-text-omitted-operand/build-identity.log) · [首轮构建记录](../build/evidence/runs/task-text-omitted-operand/build-compiler-drift.log)

扩展到两个尾部操作数后，开发版和发布版各通过 20 项文本验收、10 项显式图回归、10 项旧路由回归和 8 项快照回归，各跳过一项可选的 Zan 区间导出重编。新增验收核对了两个位置独立选源、同一来源复用、减法顺序、完整与单操作数解析优先级、同值来源歧义及 96 词元上限。177 个 Zan 源通过格式检查，两版编译与原生自测通过。7 项分层检查、32 个 Python 源语法检查及 214 项构建输入和日志摘要核对通过。[构建记录](../build/evidence/runs/task-text-paired-operands/build.log) · [双版验收摘要](../build/evidence/runs/task-text-paired-operands/build-identity.log)

条件阶段加入后，开发版和发布版各通过 25 项文本验收、10 项显式图回归、10 项旧路由回归和 8 项快照回归。两版各跳过一项可选的 Zan 区间导出重编。独立验收校验了三种符号条件、两臂的类型与实际连线、后续约束消歧、未选分支的歧义和惰性执行。选中平方分支时 1000 的平方成功、1001 的平方越界，跳过该分支时 1001 可直接返回。原生结果与经过 AST 校验的 Python 导出均通过。177 个 Zan 源的格式检查、双版编译与原生自测、7 项分层检查、32 个 Python 源语法检查和 214 项构建摘要核对通过。[构建记录](../build/evidence/runs/task-text-conditional/build.log) · [双版验收摘要](../build/evidence/runs/task-text-conditional/build-identity.log)

```powershell
python -I -B tests/test_task_text.py --exe build/current/agent-debug.exe
python -I -B tests/test_task_text.py --exe build/current/agent.exe
```

## 用验收条件求解

`task-solve MODULES_OR_ACTIVE REQUEST OUTPUT` 也接受 schema 4 的目标请求。根对象包含 `schemaVersion: 4`、`text` 和 `input`。默认按输入契约选择模块，`text` 使用对应领域的受控语法，验收由 `acceptance` 字段提供。可加 `"goalLanguage": "intent-v1"` 启用下述文字目标模式，整数列表和记录需求均可直接在 `text` 内提供验收样例。

```json
{
  "schemaVersion": 4,
  "text": "sum of values",
  "input": {"values": [2, -3, 9]},
  "acceptance": [
    {"values": [], "value": {"type": 0, "scalar": 0}},
    {"values": [-9, 1, 1], "value": {"type": 0, "scalar": -7}}
  ]
}
```

整数列表输入选用文本任务图。先构造一次有类型的图，再在 1 至 8 项独立验收输入上执行该图并核对给定输出。列表输出期望使用 `{"type": 1, "items": [...]}`。通过后返回样例结果、阶段和源码。构造失败仍返回文本任务图的状态。验收不通过时退出 1 并且不发布响应。

记录输入使用 `input: {"schema": [...], "rows": [...]}`，并在根对象提交 `policy`。`acceptance` 采用记录协议，命令须加 `--library DIRECTORY`。记录路线从字段声明构造程序，位置参数 `MODULES_OR_ACTIVE` 可用 `-`，运行时无需加载任务图快照。返回的 `module` 为 `record`，结果与 `record-solve` 的 schema 2 一致。[记录验收及资源策略](RECORD-PROGRAM.md#按验收用例和代表性负载选择实现)

本轮开发版与发布版各通过 88 项独立验收，无跳过项。其中 34 项文本任务图、21 项记录、11 项显式任务图、11 项路由、8 项快照、3 项签名发布。显式图验收重新编译并执行 Zan 导出。签名验收在两版分别验证规则库从 46 条追加到 47 条和 48 条、继承验收表、验签拒绝和回退。183 个 Zan 源通过格式检查，两版均通过原生自测，另有 7 项分层检查、13 项独立方法参考测试和 32 个 Python 源语法检查通过。本轮保留了可见性编译错误、分支块引用计数异常、并发测试工作目录错误及共享编译器变更记录。 [最终构建](../build/evidence/runs/verified-task-methods/runner.json) · [双版验收摘要](../build/evidence/runs/verified-task-methods/acceptance-summary.log) · [构建摘要复核](../build/evidence/runs/verified-task-methods/build-identity.log) · [首轮失败现场归档](../build/archive/verified-task-methods-initial-failures.json)

### 从文字提取目标和约束

`intent-v1` 先根据文字确定列表任务图或记录汇总，再检查调用方声明的输入结构。可用 `Given a list of integers,` 或 `Given the records,` 声明领域，也可用含领域线索的表达直接开始，例如 `What is the sum of values?`、`How many integers are in values?` 或 `Summarize the records by region, report count and total units.`。表述中的命名和运算沿用相应模块的语法。领域缺失、文字领域冲突或声明输入结构不相容时拒绝请求。

程序条款后可写 `Return an integer`、`Return a list of integers` 或 `Return grouped records`。前两项约束最终有类型图的候选集。最后一个 `Then` 表达式需要补操作数时，只有产生所需类型的补全才能结束当前层次的搜索。例如单操作数补全只产生列表，而需求要求整数时，规划器可继续尝试双操作数补全。已能按原文解析的表达式保持原有优先级，类型冲突时报告不匹配。同类型的多张图仍报告歧义。例如 `Given a list of integers, compute negate values as flipped; compute count of values as tally; return the result; return a list of integers` 的最后一阶段绑定 `flipped`。样例和验收期望均在规划完成后使用。返回类型引导补全的回归覆盖省略和完整写法、未声明返回类型及同类型歧义。[回归用例](../tests/test_task_routing.py)

整数列表目标可在程序和约束之后写 1 至 8 个 `For input [整数, ...], expect 整数` 或 `For input [整数, ...], expect [整数, ...]` 条款。`[]` 表示空列表。样例使用十进制整数，支持负号。每个列表最多 2048 项，输入值域为 `[-1024, 1023]`，期望的整数和列表元素限 `[-1000000, 1000000]`。整份文字仍受 8192 字节上限约束。文字样例与根对象的 `acceptance` 字段二选一。

```json
{
  "schemaVersion": 4,
  "goalLanguage": "intent-v1",
  "text": "What is the sum of values? Return an integer. For input [], expect 0. For input [-9, 1, 1], expect -7.",
  "input": {"values": [2, -3, 9]}
}
```

文字样例规范化为与 `acceptance` 相同的用例，规划器仅接收程序条款和声明的返回类型。验收器在唯一任务图构造完成后核对结果；如果图存在歧义，即使某个候选满足全部样例也仍返回歧义。期望的类型、标量或列表顺序不符时，命令退出 1，响应文件不发布。开发版与发布版各通过 104 项独立回归，覆盖文字与结构化验收等价、类型歧义隔离、输入边界和已有记录路线。[双版验收记录](../build/evidence/runs/intent-text-acceptance/acceptance-summary.log)

记录目标可写 `Use at most 2 hash entries; use at most 1 key comparison`。这两项可分别替代 `policy.maxHashEntries` 和 `policy.maxScanComparisons`，若同一限制也在 `policy` 中声明，数值须一致。`policy.runtimeId` 和 `policy.workloads` 使用结构化字段。记录目标可在程序和约束之后写 1 至 8 个 `For records ROWS, expect GROUPS` 条款，代替根对象的 `acceptance` 字段。两份数组使用现有的 JSON 行和分组结构，可在数组内换行。字段名及布尔值按 JSON 和声明的模式校验，期望整数按原值比较。验收失败时不发布响应，也不写入方法库。当前模式识别文档中列出的受控英文句式，未知目标或约束走拒绝流程。[记录文字验收示例](RECORD-PROGRAM.md#在需求文字中写验收样例) · [双版验收记录](../build/evidence/runs/intent-record-acceptance/acceptance-summary.log)

文字目标、句中操作数补全、签名片段迁移及逐负载计时复用已在两版各通过 97 项独立验收，包含重新编译并执行导出的 Zan 代码。片段验收从两段父索引程序抽取 `square(sum(input))`，用一个带类型示例绑定新词汇，再从新进程加载签名索引，对独立组合及四份未见列表执行核验。发布版签名套件曾有一次导出子进程超时，完整套件重跑通过。[双版验收记录](../build/evidence/runs/intent-method-reuse/acceptance-summary.log) · [超时记录](../build/evidence/runs/intent-method-reuse/signatures-release-timeout.log)

### 条款出处与结构化澄清

使用 `"goalLanguage": "intent-v2"` 可在 schema 4 取得类型化契约和结构化诊断。返回类型和记录预算可写在程序条款之前或之间。程序条款的相对顺序决定列表阶段的顺序，文字验收仍放在最后。

整数列表目标可以在一句内用 `, then` 串联已有程序条款。例如 `Given a list of integers, count of values as tally, then compute sum of values as total, then subtract result tally from result total.` 每个分句进入同一类型化规划器，结构上等价于以 `; then` 分隔。首句可用 `Given a list of integers,` 声明领域，也可从已支持的条款推断列表领域，例如 `Sum of values, then count of values`。已识别为整数列表的后续句也可使用。`then` 忽略大小写，前后可有空格或制表符。条件或重复阶段开始后，该句剩余部分交给既有控制语法，继续写下一顶层阶段时使用分号或句号。括号、验收样例和记录目标沿用原有分隔规则。

分解后的阶段各自保留原文位置。尾随的 `, then` 报告 `invalid`。完整计划仍受八阶段上限约束，歧义、绑定和冻结验收沿用既有检查。`intent-v2` 的自主学习入口使用相同的规范化目标，逗号与分号写法规范化一致时合计一票。

顺序分句由手写语法处理。冻结解析器后，单轮学习验收用一条父索引无法求解的三阶段留出任务，验证从课程归纳的方法能否与已有阶段组合并独立执行。[双版验收](../build/evidence/runs/intent-seq/RESULT.md) · [开发版学习回执](../build/evidence/runs/intent-seq/development/results.json) · [发布版学习回执](../build/evidence/runs/intent-seq/release/results.json) · [独立方法实验清单](../build/evidence/runs/intent-seq-final-methods/runner.json)

```json
{
  "schemaVersion": 4,
  "goalLanguage": "intent-v2",
  "text": "Return an integer. What is the sum of values? For input [7, 4], expect 11.",
  "input": {"values": [2, -3, 9]}
}
```

成功响应的 `result.contract` 包含 `domain`、`domainSource`、`domainSources`、规范化的 `goal.text` 及 `goal.sources`、`input`、`output` 和逐例 `acceptance`。`domainSources` 按原文顺序列出用于判断领域的出处，`domainSource` 保留第一处。列表阶段另有 `sources`，合并的列表阶段会列出参与的多段原文。重复声明同一返回类型或同值资源上限时，`output.sources` 或记录契约中对应的 `limits` 条目保留全部原文出处。资源上限同时在 `policy` 中声明同值时，也保留该字段路径。来源对象的 `path` 为 JSON Pointer。文字来源另有 `startByte` 和 `endByte`，相对 JSON 解码后的 `text` 按 UTF-8 字节计数，从零开始，末尾不含分隔符和空白。

若缺少目标必需项、存在条款冲突、列表图多解、超过构造预算或验收结果未达到期望，响应包含 `result.clarification`。字段 `kind` 可为 `missing`、`conflict`、`ambiguous`、`budget`、`unresolved`、`invalid` 或 `unmet`。`clause` 指出待处理的目标部分，`sources` 给出相关文字区间或字段路径。没有文字验收条款时，省略 `acceptance` 或传入 `acceptance: []` 均返回 `kind: "missing"`、`clause: "acceptance"`，来源路径为 `/acceptance`。合同检查和验收的诊断采用 `module: "goal"`、`status: 1`。列表图诊断使用 `module: "text-graph"` 及原来的图状态码。调用方以 `result.status` 或 `result.clarification` 判断业务结果。所有这些响应均无生成程序，记录验收失败不会写入目录。非法 JSON、部分语法错误、超出值域和基础设施故障继续按命令错误处理。

验收期望在构造完成后使用。将 `Return the result` 改为 `Return result total` 可显式选择名为 `total` 的阶段。改变验收期望不会消除同类型结果的绑定歧义。使用 `intent-v1` 可采用原有条款顺序及响应契约。

## 构造带函数的任务程序

`task-solve MODULES_OR_ACTIVE REQUEST OUTPUT` 的 schema 5 接收最多 2 MiB 的 JSON 请求，支持具名子程序及依赖。每个函数声明 `name`、`parameters`、`steps`、`output` 和 `resultType`。`entry` 使用同一结构，省略 `name`。参数按数组顺序绑定。步骤写出 `name` 和计算它的 `value`，可引用参数或已定义的步骤。`output` 指定实际返回的绑定，可以选择在末步之前定义的值。

```json
{
  "schemaVersion": 5,
  "functions": [{
    "name": "adjust",
    "parameters": [{"name": "amount", "type": "integer"}, {"name": "fee", "type": "integer"}],
    "steps": [{"name": "net", "value": {"kind": "expression", "text": "subtract $fee from $amount"}}],
    "output": "net",
    "resultType": "integer"
  }],
  "entry": {
    "parameters": [{"name": "total", "type": "integer"}, {"name": "discount", "type": "integer"}],
    "steps": [{"name": "net", "value": {"kind": "call", "function": "adjust", "arguments": ["total", "discount"]}}],
    "output": "net",
    "resultType": "integer"
  },
  "input": [12, 5],
  "acceptance": [{"input": [3, 8], "value": -5}]
}
```

| `value.kind` | 字段与语义 |
|---|---|
| `reference` | `value` 是作用域内的绑定名。 |
| `expression` | `text` 使用已加载的表达式语法。`$name` 按作用域和类型绑定，单个表达式最多绑定两个不同整数及一个列表。可用 `type` 约束表达式的返回类型。 |
| `call` | `function` 选择子程序，`arguments` 列出按顺序传入的绑定。可调用在数组中稍后声明的函数。 |
| `conditional` | `condition` 是返回整数的引用、调用或表达式，`test` 为 `positive`、`negative` 或 `zero`。`whenTrue` 和 `whenFalse` 必须同类型，只运行选中的分支。 |
| `repeat` | `count` 为 0–16，`seed` 给出初值，`body` 每次通过 `carry` 读取上次值并返回同类型值。零次循环也检查循环体。同一携带值作用域只允许一层循环，可调用带独立循环的函数。 |
| `block` | `steps` 含 2–8 个局部步骤，末步产生块的值。局部绑定可访问外层和前序步骤，离开块后失效。 |

类型为 `integer` 或 `integer-list`。整数入口范围为 ±1,000,000。列表入口最多 2048 项，元素范围为 `[-1024, 1023]`，进入表达式时还须符合表达式的 64 项和值域限制。函数、参数、步骤名由 1–32 个小写英文字母组成，`carry` 供循环使用。单次请求最多八个子程序，每个函数最多八个参数和八个顶层步骤。控制嵌套最多三层，节点总数最多 96。绑定拒绝递归，并以 4096 个阶段访问的静态上限计算每个函数最坏执行量。

学生先完成所有函数的作用域、类型、调用和返回检查，再执行 1–8 个验收样例，最后执行 `input` 并从绑定图生成目标语言的源码。验收 `value` 为整数或整数数组，参数顺序由 `entry.parameters` 决定。只有完整成功才写入响应，外层 `module` 为 `functions`，`result.architecture` 为 `typed-task-functions-v1`。纯引用和控制流请求可传 `-` 跳过模块加载。

结构化 JSON 的入口参数还可以声明 `interval`。每个参数接收 `[start, end]`，表示半开区间 `[start, end)`，两端均为 `[-500000, 500000]` 内的整数，允许相等并要求起点不晚于终点。表达式用 `$window.start` 和 `$window.end`，引用或调用参数用 `window.start` 和 `window.end`。每个区间绑定两个整数槽，入口总计最多八槽。区间整体仅用于入口传参，子程序通过整数参数接收所需端点。

结构化请求可选 `target`，默认为 `python`。Python 源提供 `solve(...)`，区间实参为列表。`"target": "zan"` 输出 `TaskFunctionSolution.Solve(...)`，区间实参为 `int[]`。Zan 目标支持整数和区间入口、整数子程序及标量引用、表达式、调用、分支、循环和局部块。两种导出都保留入口约束，并检查每一步的标量结果。标量之外的绑定图可选 Python。编译 Zan 源的独立验收走 SDK 共享闸，求解器响应仍只返回源码和样例执行值。[区间双后端验收](../build/evidence/runs/p08-interval-backends/RESULT.md)

也可用一个 `text` 字段替换 `functions` 和 `entry`，保留 `schemaVersion`、`input` 和 `acceptance`。每行写一个条款，关键字忽略大小写，空行可省略。等价示例如下。

```text
Define adjust(amount: integer, fee: integer) -> integer
Let net be subtract $fee from $amount
Return net

Entry (total: integer, discount: integer) -> integer
Let net be call adjust(total, discount)
Return net
```

在 `Let NAME be VALUE` 中，`use NAME` 引用已有绑定，`EXPRESSION yielding TYPE` 提供表达式类型约束。分支用 `if (CONDITION) is positive then (YES) otherwise (NO)`，循环用 `repeat N from (SEED) do (BODY)`，局部块用 `block (let A be VALUE; let B be VALUE)`。声明顺序可跨子程序前向引用，步骤内的数据依赖仍须引用先前绑定。活动作用域不允许重名。文字和 JSON 共用一个绑定与验收流程。该受控语言要求用户写出子程序职责及依赖，表达式叶由学生从所加载的语法构造。

## v2 复验达到原定目标

复用首轮 9 课、36 例、基线规则库及全部验收题。归纳时用 `square(s)` 代表同一整数槽的 `multiply(s,s)`。两者使用相同的 64 位乘积和有界结果检查，原语步数和槽覆盖相同。异槽乘法与两种减法绑定继续分别参与搜索。规则恢复和执行按已保存的方法体运行。

| 对照 | 直接调用 | 迁移结构 | 拒绝 | 执行 |
|---|---:|---:|---:|---:|
| 原 40 条规则 | 0/6 | 0/8 | 5/5 | 0/112 |
| v2 发布方法的整句查表 | 6/6 | 0/8 | 5/5 | 48/112 |
| v1 组合学生 | 5/6 | 6/8 | 5/5 | 88/112 |
| v2 组合学生 | **6/6** | **8/8** | **5/5** | **112/112** |

候选从 760 减至 714。9 课中发布 6 条，余下 1 条多解、1 条只有单步解释、1 条无解。`square adjusted` 的唯一代表为 `[-1, 2, -2, 4]`。平方差仍保留两种减法方向，因此暂缓发布。原先失败的 `method-04`、`transfer-04`、`transfer-06` 均从实际 checkpoint 独立进程生成，分别通过 8/8 个执行用例。旧 47 题仍全部通过，执行 312/312。课程、基线和任务与首轮的冻结指纹一致，本轮冻结的 141 个文件在复验后也一致。首轮失败及其源码保留在原归档中。 [v2 逐题报告](../build/evidence/runs/requirement-method-learning-v2/results.json) · [v2 对照摘要](../build/evidence/runs/requirement-method-learning-v2/results-summary.json) · [v1 归档清单](../build/archive/requirement-method-learning.json)

132 个 Zan 源通过格式检查，开发与发布构建及原生自测通过。原生新增检查覆盖 ±1000 的合法结果以及 ±1001 和整数输入极值的共同拒绝。独立 Python 自检 13 项，两版各 21 项独立验收通过，涵盖候选重算、旧 checkpoint 按原结构恢复、跨进程生成及执行、损坏数据拒绝、梯度和固定容量回放。目录依赖 7 项、Python 14 文件语法检查通过。环境缺少 Ruff 和 PSScriptAnalyzer。 [发布版独立验收](../build/evidence/runs/requirement-method-learning-v2/logs/verify-release.log) · [开发版独立验收](../build/evidence/runs/requirement-method-learning-v2/logs/verify-development.log)

新 checkpoint 为 4026 字节，包含 40 条旧规则和 6 条复合方法，仅支持推理恢复。可切回首轮 checkpoint 恢复首轮行为。方法搜索仍限给定模板、类型和两步原语，其他结构等价须分别证明。尚无单次推理延迟、峰值内存或能耗测量。 [v2 checkpoint](../build/evidence/requirement-method-learning-v2/student.json) · [原失败组合的生成示例](../build/evidence/requirement-method-learning-v2/generated-program.json) · [v2 归档清单](../build/archive/requirement-method-learning-v2.json)

以下命令在项目根目录离线运行，研究目录和生成文件使用新名称。

```powershell
pwsh -NoProfile -File scripts/run.ps1
pwsh -NoProfile -File scripts/run.ps1 -Experiment -RequirementMethodLearning -SkipBuild -IndependentVerify -DebugVerify -Output build/runs/requirement-method-learning-v2-reproduce
build/current/agent.exe requirement-generate build/evidence/requirement-method-learning-v2/student.json build/evidence/requirement-method-learning-v2/generated-request.json build/current/method-program-v2.json
```

## v1 首轮记录

上一轮只能从示例确定单个原语及其绑定。本轮从给定短语、槽位类型和四个输入输出示例推断由两个原语组成的方法。方法保存带类型的槽位程序，可代入同一受控语法内已解析且类型匹配的表达式。运行时只读已发布规则，再展开到同一带类型的程序表示并生成 Python 源码。

## 正式结果

固定离线课程含 9 课、36 个输入输出示例，以已归档的 40 条规则为基线。学生检查 760 个类型匹配且覆盖全部槽位的候选，发布了 5 条方法。其余为 2 条多解、1 条只有单步解释、1 条无解。没有教练请求、反馈修复或重排课程。运行前冻结的 141 个文件指纹在验收后均一致。候选空间、预设目标和停止条件见 [归纳协议](REQUIREMENT-METHOD-LEARNING-PROTOCOL.md)。

| 对照 | 直接调用结构 | 迁移结构 | 拒绝 | 执行 |
|---|---:|---:|---:|---:|
| 原 40 条规则 | 0/6 | 0/8 | 5/5 | 0/112 |
| 发布方法的完整句查表 | 5/6 | 0/8 | 5/5 | 40/112 |
| 组合 40 条原规则及 5 条方法 | **5/6** | **6/8** | **5/5** | **88/112** |

查表由五条已发布方法具体化，各与一条直接题重叠。六条通过的迁移题包含方法嵌套、旧表达式作为实参、方法作为旧原语的实参，以及旧输入别名绑定。预设目标是直接 6/6、迁移 8/8、行为 112/112，本轮未达到。旧 47 题在两种规则库下均为原子 15/15、组合 24/24、拒绝 8/8、执行 312/312。

| 短语模板 | 归纳结果 |
|---|---|
| `energy of {0}` | 逐项平方后求和 |
| `positive tally of {0}` | 筛选正数后计数 |
| `negative magnitudes of {0}` | 逐项取负后筛选正数 |
| `squared total of {0} with {1}` | 两槽相加后平方 |
| `net magnitude of {0}` | 求和后取绝对值 |
| `square adjusted {0} by {1}` | `square(x) − y` 和 `x × x − y` 都成立，保留歧义 |
| `squared gap between {0} and {1}` | 两种减法方向的平方均成立，保留歧义 |
| `plain total of {0}` | 唯一解释是单步求和，仅记录短解 |
| `offset result of {0}` | 加常量超出候选库，无解 |

`method-04`、`transfer-04`、`transfer-06` 需要 `square adjusted`，首次生成均返回 unknown，带来 24 个未通过的执行用例。两种平方写法在当前有界整数语义下行为相同，追加同类输入输出无法判定指定结构。搜索只规范直接交换律，其他结构等价问题留作待办。全部对照、逐题输出和候选记录见 [实验报告](../build/evidence/runs/requirement-method-learning/results.json) 与 [结果摘要](../build/evidence/runs/requirement-method-learning/results-summary.json)。

## 使用与恢复

在项目根目录运行。`baseCheckpoint` 接受绝对路径，相对路径按进程当前工作目录解析。生成输出必须是新文件。

```powershell
pwsh -NoProfile -File scripts/run.ps1
pwsh -NoProfile -File scripts/run.ps1 -Experiment -RequirementMethodLearning -SkipBuild -IndependentVerify -DebugVerify -Output build/runs/requirement-method-learning-reproduce

build/current/agent.exe requirement-generate build/evidence/requirement-method-learning/student.json build/evidence/requirement-method-learning/generated-request.json build/current/method-program.json
```

生成示例将两个已学方法组合为“逐项取负、保留正项、逐项平方、求和”。checkpoint 格式为 `typed-compositional-grammar-v2`，同时保存原规则及 5 个后序方法体。切回 v1 checkpoint 即可恢复旧规则库的行为。方法在展开后沿用 64 节点和匹配搜索预算。自定义规则如果和既有语法冲突，解析可返回歧义。checkpoint 仅保存推理规则，文件写入沿用现有约束，生成 Python 要求输入和中间值满足原生范围。 [生成示例](../build/evidence/requirement-method-learning/generated-program.json) · [v2 推理 checkpoint](../build/evidence/requirement-method-learning/student.json)

恢复整个已验证研究目录到新位置：

```powershell
pwsh -NoProfile -File scripts/artifacts.ps1 -Action Restore -Name requirement-method-learning -Run requirement-method-learning -Output build/runs/requirement-method-learning-restored -Apply
```

## 验证和资源边界

132 个 Zan 源通过格式检查、开发与发布构建及两版原生自测。新增 7 个原生标记，覆盖重复槽、类型拒绝、唯一发布、多解、短解、无解和样例隔离。独立 Python 自检 11 项，开发与发布各 19 项验收全部通过且无跳过。验收逐项重算候选及五组评测，验证 v1/v2 跨进程生成、受限 AST 后执行、损坏配置及 checkpoint 显式失败、既有梯度及固定回放容量。目录依赖 7 项、Python 14 文件语法检查通过。环境缺少 Ruff 和 PSScriptAnalyzer，未进行相应 lint。 [发布版验收](../build/evidence/runs/requirement-method-learning/logs/verify-release.log) · [开发版验收](../build/evidence/runs/requirement-method-learning/logs/verify-development.log)

推理 checkpoint 从 3563 增至 3943 字节，差额 380 字节。正式 release 实验进程耗时约 0.069 秒，内含读取、归纳、所有评估及写出。11 个成功解析的新请求匹配搜索计数最小 275、中位 693、最大 1671。文件大小和匹配计数不代表进程内存，尚无单次推理延迟、吞吐或能耗基准。

搜索仍限现有原语、已声明类型和两步程序。模板、槽位和目标由课程提供，方法体展开时允许重复子表达式。开放需求解析、新原语或通用算法发现、共同子表达式消除、热门锚点的细粒度检索及异步知识净化尚待研究。
