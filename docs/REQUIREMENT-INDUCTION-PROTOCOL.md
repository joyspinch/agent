# 输入输出示例归纳：固定验收协议

目标：在上一轮组合解析器不变的前提下，将教练直接给 action/left/right 改为只给短语模板、输出/槽位类型和输入输出示例，由学生推断固定原语及操作数绑定。该任务是有限假设空间的程序语义归纳，不是自动发现语法、发明原语、算法规划或开放自然语言理解。

## 课程与训练契约

新增命令 `requirement-induction CONFIG DIRECTORY`，配置复用 RequirementPlan 八字段；课程 schemaVersion=2。每课精确字段为 pattern、type、slots、examples，每个示例为 inputs、expected。严格禁止 action、left、right、rule 或额外字段。pattern 必须已规范化，沿用 ASCII 单词、有序且各出现一次的 {0}/{1}、至少一个字面词、最多 24 词和两个槽位。类型为整数/整数列表，值及中间结果沿用绝对值不超过 1000000、列表长度不超过 64 的约束。

课程恰 40 课，每课 4 例，共 160 个示例。slots 为空时输入为 [x,y,values] 环境；否则输入按文本槽位顺序提供。重复 pattern/type/slots 课项拒绝；同 pattern 不同类型可存在。个别 Infer 调用允许 1–4 例以验证信息不足行为。课程形状及所有值先全量校验，损坏数据退出 1；无一致候选或多个一致候选属于合法学习结果，不当作损坏数据。

学生不按短语关键词、课程序号或预定操作覆盖率选择语义。各类型的候选集合固定如下：

| 输入/输出 | 候选与规范绑定 | 数量 |
|---|---|---:|
| 无槽位 → int | x、y | 2 |
| 无槽位 → list | values | 1 |
| int → int | identity、negate、absolute、square | 4 |
| list → list | identity、negate-each、absolute-each、square-each、positive-only、nonnegative-only | 6 |
| list → int | sum、count | 2 |
| int,int → int | add、subtract(0,1)、subtract(1,0)、multiply、minimum、maximum | 6 |

候选顺序固定：叶按 x/y/values；identity 在前；其他按既有操作编号递增，减法正向后反向。交换律操作只保留 left=0/right=1，不能将等价左右绑定当作歧义。每候选必须与所有示例精确一致；合法输入导致候选计算越界时排除该候选。零个幸存者 status=1，多个 status=2，唯一 status=0；仅唯一者加入学生。没有先选第一个、补规则、自动追问、用验收结果筛选或放宽示例的回退。

保存所有课项的候选总数、全部幸存候选和状态；推理 checkpoint 只保存已接纳规则，沿用 typed-compositional-grammar-v1 和 inference-only 标记，不保存课程及精确训练续跑状态。推理继续调用既有文本解析器和 requirement-generate，不读取示例、expected、评测任务或教练。

## 教练预算与研究停止条件

使用已授权的 http://127.0.0.1:7450/v1、gpt-6.1-sol，Bearer key 只从 AGENT_COACH_API_KEY 进程环境读取。一次请求，temperature=0、stream=false、max_tokens=16000、timeoutMs=600000；没有自动重试或修课。只发送教学范围、课程形状及示例质量要求，不发送源码或验收题。

教学范围沿用 15 原语各两种说法、三个符号各两种说法和四种 identity，共 40 课。规范短语公开给教练，第二说法由教练提供；学生训练器不接收这一语义类别清单，不以类别覆盖筛选候选。教师意图与示例推断不一致，或示例不足时如实保留错误/歧义。课程原文解析前保存为 course-raw.json，验证后的规范化版本为 course.json；request/response/HTTP 证据也保留。网络或格式失败不自动重试，研究弱结果不改题、不补例、不增加候选或预算。

停止条件为一次课程取得与归纳、最终两版独立验收和证据归档。更广假设空间或主动询问另立研究，不在本轮追分。

## 固定对照和验收

复用上一轮已冻结的 47 个需求：15 原子、24 组合及 8 拒绝，39 个合法任务各 8 组输入，共 312 行为用例。Tasks 不参与归纳；先固定首次预测再计算期望，不更新模型。结构与行为、接受/unknown/ambiguous/budget 分开报告；拒绝题仅 unknown 算正确。

三对照为空模型、基于已推断规则的完整句查表、组合学生。查表基线由接纳规则用 x/y/values 实例化，报告为 exact-sentence-lookup-from-inferred-rules。它使用与学生相同的已推断语义，是乐观的整句限制对照，不是独立标签模型；若规则错，它也会继承错误。单独报告完整句重叠。不能把未见整句组合等同于词汇未见或开放语言迁移。

独立 Python 用自身固定原语语义和候选枚举重算每课全部幸存候选、状态、checkpoint 及三对照全部结果；复用独立递归解析和 Python AST 核对后执行。两版分别跨进程恢复 47 个任务，检查非法课程/动作标签泄露、损坏 checkpoint/request 的显式退出 1，以及合法未知/歧义/预算拒绝退出 0。

原生自测需验证匿名短语、15 原语/符号/identity 分离、候选顺序、减法反向、交换律规范化、信息不足拒绝、无解拒绝、计算越界排除、数据形状、课程上下界/重复、拷贝隔离、不按类别覆盖筛选、示范生成及评测只读性。独立夹具在真实课程前固定。继续运行既有梯度与固定容量回放检查；归纳本身没有数值梯度。

## 工程入口与证据

使用 `scripts/run.ps1 -Experiment -RequirementInduction -IndependentVerify -DebugVerify`，输出为显式命名 `build/runs/requirement-induction`。全源格式检查、开发/发布构建通过 SDK 共享闸，两版原生自测在子进程运行。独立 Python 仅用于显式研究验证，不是学生运行依赖。

既有显式规则学习和历史结果保留。任何集成修复须说明原因，原始冻结身份与失败不重写；评分/任务或假设空间变化需另立协议。原始/最终课程与结果做一致性核对。归档通过 scripts/artifacts.ps1 逐文件验证后清理展开目录；仅保留必要浏览副本，不堆积探针、重复二进制或时间戳目录。

报告区分规则/文件载荷、搜索事件数、进程内存、单次推理性能与整个实验耗时。没有独立测量时，不宣称低能耗、高速推理或通用理解。文件写入仍无断电事务保证，checkpoint 不是精确续训状态。
