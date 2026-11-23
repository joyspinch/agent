# 程序结构学生首版实测

已切换到用户指定的 `http://127.0.0.1:7450/v1`，选择 `gpt-6.1-sol` 作为教练。一次请求取得有效课程，学生完成三种种子的固定训练，开发版与发布版独立验收均通过。首次原子操作选择正确率为 76.67%–80.00%，完整组合结构正确率为 41.67%；仍是受限操作选择与给定图组合原型，尚未实现自主需求分解或通用程序推理。

## 首次学习结果

课程共 45 条，每个操作三条描述。三个学生均从零参数开始，使用同一份课程，seeds 为 101、202、303，各训练 80 epochs、3600 次更新，学习率 0.2。固定评测包含 30 个原子任务、12 个组合，每任务 8 组输入。先固定全部结构动作再执行验收，评测不更新参数，不根据错误现场修补。

| 模型 | 原子操作选择正确 | 完整组合结构正确 | 行为用例通过 |
|---|---:|---:|---:|
| 零初始化基线 | 8/30（26.67%） | 1/12（8.33%） | 149/336（44.35%） |
| s101 | 23/30（76.67%） | 5/12（41.67%） | 272/336（80.95%） |
| s202 | 24/30（80.00%） | 5/12（41.67%） | 281/336（83.63%） |
| s303 | 23/30（76.67%） | 5/12（41.67%） | 274/336（81.55%） |

首 epoch 与末 epoch 的更新前平均交叉熵分别为：s101 `1.458059789012783 → 0.7783746211399056`，s202 `1.458795056182829 → 0.7783959638698401`，s303 `1.4571379175922639 → 0.778500268758753`。它们不是独立验证集损失。

30 条固定原子描述与课程的精确字符串重叠为 0。该数值不表示词汇或语义独立，也不能证明开放语言理解。三个 seed 只改变同一课程的训练顺序，不是三个独立教学环境。

三个学生均正确构造 compose-1、3、5、8、11；其余结构错误全部保留。例如将“去掉数字符号”选成取负数，把部分求长度描述选成求和，不能稳健区分部分列表变换。词袋表示不保留词序，不能承担一般语义推理。compose-0 和 compose-2 虽然结构错误，仍可通过全部 8 组固定输入，说明有限行为用例可能掩盖错误；因此完整结构与行为成绩分别报告，不能只引用较高的行为通过率。

原始基线、三个 seed、全部动作选择及失败见 [完整结果浏览副本](../build/evidence/runs/program-learning-coach2/results.json)。

## 教练接入与运行经过

新端点模型列表包含 `deepseek-v4.1-flash`、`gpt-6.1-sol`、`minimaxai/minimax-m3.1-flash`，本轮选择 `gpt-6.1-sol`。鉴权密钥仅在请求进程中使用，项目配置保存环境变量名 `AGENT_COACH_API_KEY`。本机代理地址不能证明模型在本机计算。

本轮只有一次正式教学请求，约 32.38 秒返回 HTTP 200、finish_reason=stop，服务报告 completion_tokens=2083。课程 45 条描述互不相同，每操作恰好三条，全部示例计算经独立 Python 与 Zan 课程读取器核对。示例校验不能完整证明描述语义。教练只收到原语定义和课程格式，没有收到项目源码或评测图，也没有参与学生验收。

首次尝试复用构建时，预检发现共享 SDK 编译器已更新，尚未发出教学请求。随后日常两版编译和自测均通过，但运行期间编译器再次更新，入口最终以 `Tool changed during execution: compiler` 拒绝接受该次运行。真实失败 runner 与自测已保留；没有改写失败为成功。

为避免等待共享构建闸期间重复请求，正式课程通过 PowerShell 获取，复用原请求内容，仅替换模型名。请求、响应与课程均保留。随后通过 `scripts/run.ps1` 使用当前 SDK 重新构建正式命名实验，经已有离线课程入口训练，整个学生验收不再访问教练。该路径验证了新教练教学和学生离线训练，没有实测 Zan 客户端对新端点的在线鉴权路径。

课程及离线配置位于 `build/evidence/program-learning-coach2/`；课程 SHA256 为 `0b373738fa9ad10edb4135f65e11044cbe4943742df654577b3c8d369123244a`。复现不需要密钥或在线服务：

```powershell
pwsh -NoProfile -File scripts/run.ps1 -Experiment -ProgramLearning -IndependentVerify -DebugVerify -Config build/evidence/program-learning-coach2/offline-config.json -Output build/runs/program-learning-reproduce
```

输出目录必须不存在；命令经共享闸重新构建。课程路径是本项目的绝对路径，移动项目时需同步离线配置。

## 验证与可用产物

正式 [runner](../build/evidence/runs/program-learning-coach2/runner.json) 为 passed。107 份 Zan 源码格式化与格式检查、开发/发布两版编译及原生自测通过，最后核对源码、脚本、工具和 exe 身份一致。未修改或复制 SDK。

[发布版独立验收](../build/evidence/runs/program-learning-coach2/logs/verify-release.log)与[开发版独立验收](../build/evidence/runs/program-learning-coach2/logs/verify-development.log)各执行 6 项，无跳过，均通过，包括：

- 课程与固定训练预算、字符串重叠的独立核对；独立 SGD 重算三份全部 3855 参数及损失。
- 零初始化与三个学生的全部报告指标重算，核对受限 IR 输出的 Python 后独立执行。
- 每版 3 份 checkpoint × 12 组合，共 36 次跨进程生成；验证恢复后的动作、源码和执行结果一致。
- 损坏 checkpoint 明确报错、退出 1 且无输出文件；原生梯度、固定容量回放与旧检查继续通过。

程序学生数值梯度误差 `7.345048796039234e-12`；局部性、类型/绑定、拷贝隔离、越界拒绝、失败更新原子性、生成不依赖答案等检查通过。既有共享、局部、平方模型梯度误差分别为 `1.7819510605377606e-11`、`1.9293087827768864e-11`、`1.6207007148128834e-11`；固定容量回放 capacity=8、count=8、duplicates=400、evictions=392、conflictsRejected=1。

Python 11 份脚本语法检查与 107 源的 7 项分层检查通过；无 Ruff，未声称 Python lint 或格式检查通过。环境没有 PSScriptAnalyzer，既有两份 PowerShell AST 解析通过。没有重复运行前五轮、主动选样和知识修订的完整历史实验。

三份推理权重与[示例生成结果](../build/evidence/program-learning-coach2/generated-program.json)保留在 `build/evidence/program-learning-coach2/`，完整运行的 exe、日志及权重位于 [命名归档](../build/archive/program-learning-coach2.zip)。恢复后可以直接独立生成：

```powershell
pwsh -NoProfile -File scripts/artifacts.ps1 -Action Restore -Name program-learning-coach2 -Run program-learning-coach2 -Output build/runs/program-learning-restored -Apply
build/runs/program-learning-restored/agent.exe program-generate build/evidence/program-learning-coach2/s101.json config/program-request.json build/current/generated-program.json
```

示例从给定图选择“保留正数 → 逐项平方 → 求和”，动作 `[-1,11,10,13]`；生成不调用教练。输出文件须不存在。恢复归档只恢复文件，不自动执行或续训。此前 `build/current/runner.json` 的编译器变化失败记录仍保留；本轮最终通过的构建身份与二进制在命名实验归档中，不能把旧 current 的失败身份当作本轮通过身份。

## 原教练失败与固定协议

原服务 `http://192.168.3.108:1234` 的 `qwen/qwen3.8-27b` 有三次教学失败：HTTP 400 响应格式不兼容；120000 ms 客户端超时；约 542.42 秒后 HTTP 200、finish_reason=length。最后一次 completion_tokens=8191，其中 reasoning_tokens=6991，课程截断。关闭思考参数未达到预期，不能仅凭这些记录断定模型本身不稳定。三次请求是原一次请求计划的执行例外，全部保留，未开始学生训练，未用手写课程替代。

失败索引见 [HTTP 400](../build/archive/program-learning-http400.json)、[120 秒超时](../build/archive/program-learning-timeout.json)、[课程截断](../build/archive/program-learning-checked.json)。更换教练是用户之后的明确授权，新的课程请求只进行一次，训练与评测预算不变。

原协议 SHA256 为 `95c6c8f350d90087fde3b18b90327535c51be631ec4e026d65059faec12f5220`。本轮在请求前补记教练变更，协议为 `9039042b82a46ba5b35873ce78047648f2f0383fcb14a8080cc55cbe3910ca5a`，在线配置为 `dbe98c33428d57dc6a3ac6cf626a02278e0791ad55ae3c21a960a184268b4731`；评测源码始终为 `438e4214bcc076e5423d056a9a639372b9b4804bbc1358021419aa38f558b581`。本轮请求前冻结记录与结束后核对均保留，没有按成绩改题、换课程或追加训练。

## 范围、资源与回滚

学生采用四个按类型和元数路由的局部线性策略，257 维英文哈希词袋，共 3855 个 double 参数。输入是调用方提供的带类型、已分解需求 DAG，只学习描述到已知 15 个原语的映射；操作执行语义与 Python 输出器由工程实现。类型与绑定由内部结构校验保证。单次只读取和更新对应 bank，不保证同 bank 内无关知识隔离。

本轮证明固定范围内的教学、参数学习与独立生成链路可以运行；完整组合结构只有 5/12，仍不足以支持广泛程序生成。自主需求分解、依赖规划、算法发现、模块提炼、多语言、长期经验抽象与修订均未实现。

3855 个 double 的权重数值载荷为 30840 字节，排除对象、特征、训练数组和运行时开销。没有可靠的进程峰值内存、能耗或同质量端到端性能对照，不能宣称更快或低能耗。三份 checkpoint 只恢复推理，不含精确训练续跑状态；文件写入没有断电事务保证。

原数值实验入口保留。若停用本轮学生，停止调用 program-learning/program-generate，或恢复经归档验证的配置与推理权重。归档工具逐项校验长度和 SHA256 后移除展开目录；原始失败、所有 seed 和基线均保留。没有 git 提交或推送。未完成能力与技术债见 [TASKS.md](../TASKS.md)。
