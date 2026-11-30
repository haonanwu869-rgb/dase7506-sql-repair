# DASE7506 SQL Repair Agent · Joint v25 Fast

通过真实工具反馈迭代修复 SQL 的 CPU 代理。当前固定发布版本为 **v25-fast**：保留 Joint 多分支候选生成、失败记忆、后期规则搜索与难负例选择器，同时减少运行开销。

**官方公开测试：198/240（82.50%）；本机预测加评分：141.21 秒。** 运行时无需 GPU、语言模型、LoRA、API Key 或联网。本仓库不包含之前探索过的 LoRA 训练分支。

本项目基于已有 Joint 实现，并借鉴 Selectoup 的规则搜索代码；来源、修改范围及许可证状态见 [第三方来源声明](THIRD_PARTY_NOTICES.md)。此目录是独立整理的运行版本，完整开发工作区和历史实验未一并上传。

只保留 v25 当前使用的实现和依赖：旧 LoRA、v26 语义选择器、v27 早期路由、v28 剪枝等实验入口及其独立模块均未打包。保留下来的 `repair/`、基础 Joint 模块与训练资源是 v25 的实际依赖，不是另外附带的旧版本。

## 实测结果

| 240 道官方测试题 | 原 v25 | v25-fast |
|---|---:|---:|
| 正确数 | 198/240 | **198/240** |
| 准确率 | 82.50% | **82.50%** |
| 预测 | 97.82 秒 | 69.69 秒 |
| 官方评分 | 119.15 秒 | 71.52 秒 |
| 总耗时 | 216.96 秒 | **141.21 秒** |

每题需要通过全部三个评分数据库实例。加速前后 240 条最终 SQL、完整工具轨迹及逐题评分完全一致；训练集 480 条完整轨迹也一致。总耗时降低 34.92%。详细记录见 [结果说明](results/README.md) 和 [汇总 JSON](results/benchmark.json)。

测试是课程提供的**公开基准**。以上是固定版本的本机测量，不是隐藏测试泛化保证，也不保证其他机器耗时相同。运行环境为 Windows、Python 3.12.0、SQLite 3.42.0、SQLGlot 27.29.0，四个逻辑 CPU 分布于四个物理核心，官方四个 worker。Linux 下 2 GiB 虚拟地址空间限制尚未实测验证。

## 方法

1. 首先检查原始 SQL，通过官方工具取得 schema、固定提示和执行反馈。
2. Joint 的结构、语义及作用域修复分支生成候选，失败记忆帮助避免重复错误。
3. 在剩余预算内使用后期规则搜索补救失败或有具体歧义的候选。
4. 统一计算候选特征，使用训练得到的轻量难负例排序器，并保留原候选和保守改选门槛。
5. 提交已检查的最终 SQL；官方评分器独立重放工具轨迹并检查三个数据库实例。

```mermaid
flowchart LR
    A[问题与错误 SQL] --> B[检查原始 SQL]
    B --> C[获取 schema 和固定提示]
    C --> D[Joint 候选生成与失败记忆]
    D --> E[官方工具检查与反馈]
    E -->|预算内继续修复| D
    E --> F[后期规则搜索与候选仲裁]
    F --> G[提交最终 SQL]
```

本次速度改动只涉及纯计算缓存、固定策略下无效诊断的跳过、Windows Python 启动方式和 CPU 分配。官方工具、SQL 子进程隔离、调用预算、权重与阈值未修改。CPU 配置先通过训练题比较确定，没有根据测试错题调整 SQL 算法。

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

## 在自己的 GitHub 保存

本目录可独立作为仓库；不要直接上传上层完整开发工作区。详细命令见 [GitHub 上传步骤](PUBLISHING.md)。`.gitignore` 已排除环境、数据、预测输出、压缩包及密钥文件。

仓库包含第三方来源代码，目前未确认其公开再分发许可。建议先保存为私人仓库，在确认相应授权后再公开；没有擅自为整包添加新的开源许可证。请保留 [来源声明](THIRD_PARTY_NOTICES.md) 和 `provenance/`。
