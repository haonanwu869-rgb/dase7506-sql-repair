# DASE7506 SQL Repair Agent · Joint v25

一个通过**候选生成 → 工具检查 → 反馈修复 → 候选选择**迭代纠正 SQL 的代理。输入包括自然语言问题、错误 SQL 和公开示例结果；代理在每题最多八次计费工具调用内，结合数据库 schema 和真实执行反馈提交最终 SQL。

**当前发布版官方公开测试：198/240（82.50%），预测加评分共 141.21 秒。** 当前运行实现使用 CPU、规则搜索、SQL 草图检索和轻量学习排序器，无需在线 API 或 GPU；固定运行配置名保留为 `v25-fast`。

开发阶段还完成过 **DeepSeek 教师蒸馏与 Qwen3-0.6B 的 rank-8 LoRA 微调**。这部分是另一条模型路线，方法与训练记录在下文说明；其适配器没有进入当前 v25，不能将本版的 82.50% 归因于蒸馏模型。本仓库只保留当前运行实现和必要资源。

## 当前代理的实现方法

```mermaid
flowchart TD
    A[问题、错误 SQL、公开示例] --> B[检查原始 SQL，获取 schema 与固定提示]
    B --> C[Joint 多分支候选生成]
    R[本地 SQL 草图检索] --> C
    C --> D[官方工具检查]
    D --> E[保留候选与真实反馈]
    E -->|剩余预算与失败记忆| C
    E -->|未通过或存在具体歧义| F[后期规则搜索]
    F --> D
    E --> G[统一特征与难负例排序]
    G --> H[保守改选，提交 SQL]
```

### 1. 多分支 SQL 修复与草图检索

Joint 使用 SQLGlot 将 SQL 解析为语法树，结合 schema 中的表、列和关系进行结构编辑。候选来自原始草稿、官方固定提示，以及局部、关系、语义和作用域修复模块，覆盖列所属表、JOIN 连接、过滤条件、聚合与分组、去重、排序和输出列等问题。官方 `repair_hint` 返回预先缓存的提示，运行时不会调用大模型。

检索模块先将问题中的具体 schema 名称和数字抽象化，再组合问题词语、公开输出列和输出宽度，检索本地 `templates.json` 中的 SQL 草图。它按词集合相似度取邻居，对草图累计支持分数，再结合当前 schema 构造候选或提供评分特征。该过程使用本地结构模板，无需向量数据库；继承模板资源的来源限制见文末。

代码入口：[Joint 控制器](agent/submission.py)、[修复模块](agent/repair/)、[草图检索](agent/repair/sketch.py)。

### 2. 真实反馈驱动的循环与失败记忆

代理首先检查原始 SQL，再根据后续 `check` / `execute` 返回的错误、输出列、行数和公开示例匹配情况调整候选。检查过的候选及其反馈保留在单题历史中，供下一步搜索和最终选择使用。

为了避免重复消耗预算，系统对 SQL 进行规范化去重，并降低反复失败的相似编辑模式的优先级。这里的“相似模式”是搜索启发式，不把大小写等表面变体直接当作语义等价证明。对于满足严格前提的简单查询，还利用已知结果与筛选条件的包含关系跳过明显不可能匹配的检查；这不会伪造工具结果或产生额外的已通过候选。

实现见 [feedback_memory.py](agent/feedback_memory.py) 和 [belief.py](agent/belief.py)。

### 3. 通过公开示例后仍可检查具体歧义

单个公开示例通过并不意味着 SQL 语义正确。v25 在原代理准备提交或只剩少量预算时，按条件启动后期规则搜索：

- 没有候选通过公开示例时，尝试新的补救候选。
- 已有通过候选时，只有检测到具体歧义、候选质量达到门槛且保留题目支持的字符串条件，才继续检查替代方案。
- 该分支最多增加两次 `check`，仍计入每题八次总预算，并排除已经检查过的 SQL。

后期搜索复用了已署名的 Selectoup 规则模块。当前 `review=true` 启用这一检查流程；`policy=off` 关闭的是末尾另一层可选质量改选，**不关闭难负例选择器，也不关闭后期检查**。

实现见 [joint_plus.py](agent/joint_plus.py) 和 [peer_rules/](agent/peer_rules/)。

### 4. 统一仲裁与难负例成对排序

重点处理“正确 SQL 已经生成，却没有被选中”的问题。最终仲裁重新计算候选的共同特征，避免直接比较不同生成分支各自的分数。只有真实 `check` 成功且匹配公开示例的候选能作为改选目标；没有合格候选时，保留原代理的提交行为。

排序器使用 **94 个数值特征**，包括表列合法性、连接风险、输出一致性、计数/分组意图、条件与排序一致性、固定提示支持度，以及真实工具反馈。评分形式为：

```text
最终分数 = 统一基础分数 / 4 + Σ(学习权重 × 特征 / 训练缩放值)
```

新增排序器只用官方 480 道训练题的真实候选训练。训练阶段以三个训练评分实例确定标签，将“公开示例通过、但三个实例未全部通过”的候选作为难负例；这能提供仅靠公开示例无法区分的监督。156 道题同时包含正负候选，共形成 **613 对正负样本**。

训练目标为带 L2 正则的成对逻辑损失，要求正确候选得分高于错误候选；每道题的配对权重归一，避免候选多的题主导训练。采用按数据库分组的嵌套交叉验证选择正则和改选门槛，最后在全部训练题上拟合。当前权重使用 **L2=1、改选分差门槛=2**。

提交时保留原候选，平分优先原答案；改选不得增加无效表列、恒真 JOIN、排序冲突或重复输出列等风险。权重文件只保存轻量数值参数，推理特征不使用题号、数据库名或评分标签。训练用的额外评分实例不提供给运行中的代理。

实现及权重：[joint_selection.py](agent/joint_selection.py)、[selector.json](agent/selector.json)。本发布包提供推理实现和固定权重，完整历史训练脚本没有随包发布。

## 开发阶段的教师蒸馏与 LoRA

这部分说明项目实际尝试过的模型训练方法。**当前 v25 不加载此适配器，也没有把它转换成当前规则或选择器权重。** 为保持仓库精简，只保留方法摘要，不上传旧模型和历史实验目录。

### 教师数据生成与执行筛选

对全部 **480 道官方训练题**使用 DeepSeek 的历史接口别名 `deepseek-flash` 生成修复 SQL。教师输入包含问题、schema、错误草稿和真实工具反馈；有记录时还提供已经检查过的候选，不向教师发送参考答案、验证题或测试题。这里使用的是该接口别名，并非 DeepSeek R1；服务端模型版本是可变别名，开发时记录返回模型名和调用时间。

教师除了 SQL，还给出计数实体、分组、行过滤、组过滤、连接和去重六类短语义标注。生成结果先在本地通过三个训练实例检查，再做保守的子句与歧义筛选；不直接把所有教师输出作为正确标签。最终 418 道题取得被接受的教师答案。

### 学生训练与防遗忘

学生使用 **Qwen3-0.6B**，冻结基座，只训练最后八层 `q_proj` / `v_proj` 的 LoRA A/B 矩阵：`rank=8`、`alpha=16`，共 327,680 个可训练参数。教师数据与旧的已验证修复样本混合，最终为 **650 条样本：441 条教师样本 + 209 条复习样本**，覆盖 454 道训练题、118 个数据库。

复习样本补充删多余 JOIN、纠正列所属表、保留筛选条件等操作，减少续训遗忘。同一批 SQL 数据比较了两种训练目标：

- **普通 SQL SFT**：监督学生生成已验证的修复 SQL。
- **SQL SFT + 短语义计划辅助损失**：在 SQL 监督之外，以权重 0.15 学习教师的短语义标注，帮助区分计数对象、分组和过滤条件。

学生不学习教师原始的长推理文本。两组保持相同 rank、SQL 样本、批次顺序和更新次数，通过官方验证集选型；验证集和测试集不作为训练标签。执行检查能验证 SQL 在给定实例上的结果，但不能证明教师短语义标注完全正确。

经过本地审计的计数、训练配置及历史文件哈希见 [蒸馏开发摘要](provenance/distillation-summary.json)。这些是历史训练记录，不是本版 198/240 的方法消融结果；本仓库也不提供该旧模型路线的完整训练复现包。

## 当前版本结果

| 指标 | 实测结果 |
|---|---:|
| 官方公开测试 | **198/240（82.50%）** |
| 评分数据库实例 | 720，每题三个实例全部通过才计正确 |
| 预测加评分 | **141.21 秒** |
| 最大计费工具调用 | 8 次/题 |
| 运行时外部 API / GPU | 不需要 |

结果对应本仓库固定 v25 实现，运行环境为 Windows、Python 3.12.0、SQLite 3.42.0、SQLGlot 27.29.0，四个逻辑 CPU 分布于四个物理核心，官方四个 worker。完整计时和一致性记录见 [结果说明](results/README.md) 与 [汇总 JSON](results/benchmark.json)。

这是课程公开基准上的固定版本测量，不是隐藏测试泛化保证。Linux 下 2 GiB 虚拟地址空间限制尚未实测验证。速度工程只用于控制运行开销；本次 README 整理没有改变代理、权重、SQL 输出或评测结果。

## 目录

```text
agent/
  entrypoint.py          # 推荐的官方 create_agent 入口
  v25.json               # 固定配置：memory=true, review=true, policy=off
  joint_plus.py          # v25 主控制器
  joint_selection.py     # 统一仲裁与轻量排序
  selector.json          # 训练得到的难负例选择器权重
  repair/                # Joint 修复模块与继承的训练资源
  peer_rules/            # 已注明来源的后期规则搜索模块
scripts/
  run.py                 # 一次完成官方预测与评分
  cpu_topology.py         # 最多四个逻辑 CPU，优先覆盖不同物理核心
  smoke.py               # 只运行前两道训练题的安装检查
  check_release.py        # 文件哈希、语法与常见密钥签名检查
results/                 # 汇总指标与打包检查，不包含逐题测试答案
provenance/              # 来源、继承文件与哈希
requirements.txt
SHA256SUMS.json
```

`agent/submission.py` 是内部继承的 Joint 模块。运行本版请使用 **`agent/entrypoint.py`**，不要将内部模块当作本版入口。打包未包含其他策略的 `plus-config.json`，避免加载错误配置。

## 安装

使用 Python **3.11 或 3.12**，支持 Windows/Linux。以下命令均在本仓库根目录执行。

从[课程项目页](https://xudongwu-0.github.io/courses/dase7506/mp3/)自行下载并解压完整官方学生包。记录其中包含 `mp3_sql/` 的目录；本仓库不重新分发课程框架、题库、数据库和评分参考。

Windows PowerShell：

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe scripts/check_release.py

# 改成你解压的官方包目录，目录内应有 mp3_sql/。
$package = 'C:/path/to/MP3_SQL_student_package'
.\.venv\Scripts\python.exe scripts/smoke.py --package-dir $package
```

Linux：

```bash
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python scripts/check_release.py
.venv/bin/python scripts/smoke.py --package-dir /path/to/MP3_SQL_student_package
```

依赖只有 SQLGlot（SQL 解析）和 psutil（CPU 分配）。不需要安装 PyTorch、Transformers 或 PEFT。

## 运行

Windows PowerShell，完整验证集预测和评分：

```powershell
.\.venv\Scripts\python.exe scripts/run.py `
  --package-dir $package --split validation --out outputs/validation-v25
```

Linux：

```bash
.venv/bin/python scripts/run.py \
  --package-dir /path/to/MP3_SQL_student_package \
  --split validation --out outputs/validation-v25
```

`--split` 可选 `train`、`validation`、`test`，必须显式指定。完整官方测试的命令为：

```powershell
.\.venv\Scripts\python.exe scripts/run.py `
  --package-dir $package --split test --out outputs/test-v25
```

输出目录必须不存在，以免覆盖历史结果。测试运行生成 `test.json`、`test-score.json` 和 `runtime.json`。前两个文件由未修改的官方预测器/评分器生成；课程提交时应使用完整原始文件。`results/benchmark.json` 只是本仓库的摘要，不能替代官方评分 JSON。

Windows 启动器直接调用虚拟环境对应的基础 Python，并将同一虚拟环境的依赖目录加入子进程搜索路径，从而减少每次 SQL 工具启动的开销。Linux 启动器设置继承的 2 GiB `RLIMIT_AS`；这只是实现了限制，不代表已经在 Linux 上通过完整资源评测。

180 秒记录对应 240 道测试题，不能套用于 480 道训练题。整理本仓库时只做了训练检查，没有重新跑测试或重新选择参数。

## 来源与复现边界

本项目基于用户提供的 Joint 实现，并借鉴 [Selectoup/dase7506-mp3](https://github.com/Selectoup/dase7506-mp3) 的规则搜索。继承的 Joint 模型与草图资源没有附带完整原始训练过程，借鉴规则也有其作者原来的公开基准开发历史；因此不能把新增选择器的训练隔离结论推广到整套继承系统。

本仓库保留当前 v25 的必要依赖、权重和来源记录，不包含旧 LoRA、其他版本实验入口、课程数据、密钥和历史逐题预测。第三方来源及许可证状态见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)，未擅自为整包添加新的开源许可证。
