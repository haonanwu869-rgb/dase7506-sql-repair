# 来源、修改与许可证状态

## 继承的 Joint 实现

`agent/submission.py`、`repair/` 及多数相邻模块和资源来自用户提供的 DASE7506-MP3-joint 项目。项目名称是来源标识，不代表这些文件全部由本仓库维护者原创。原始 Joint 训练资源的完整生成过程没有随包提供。

继承文件及其历史哈希见 `provenance/inherited-source.json` 的 `base_sha256`。原始包未提供可确认的统一开源许可证，本次整理不改变这些文件的权利归属。

## Selectoup 的规则搜索

`agent/peer_rules/` 改编自 [Selectoup/dase7506-mp3](https://github.com/Selectoup/dase7506-mp3)，开发时输入为用户提供的 `dase7506-mp3-main.zip`。这是明确署名的代码复用，并非独立重新实现。

历史归档 SHA-256：

```text
8d10eaa9981fe9d36359deebfb4d2c465554113d5925c8587961cf795507a304
```

逐文件来源与适配哈希记录在 `provenance/inherited-source.json`。主要适配是隔离模块、调整相对导入并将规则搜索接入工具反馈流程；没有复制对方的模型权重、预测答案或评分参考。当前配置关闭依赖对方权重的 prior 等分支。

检查用户提供的归档时未找到 LICENSE/COPYING 文件；2026-11-30 查询上游 GitHub 仓库元数据的 `license` 也是 `null`。这是许可证信息尚未确认的记录，不能视作已经获得公开再分发许可。本次整理保留署名，不擅自将整包声明为 MIT、Apache-2.0 或其他许可证；公开发布前应确认相关来源的授权。

## 本轮开发与整理

新增集成主要包括失败反馈记忆、后期规则搜索接入、统一仲裁与训练难负例残差排序，以及 v25 的运行速度优化。开发与整理使用了 AI 编程助手。更早的独立 LoRA 分支使用过 DeepSeek 辅助生成训练材料，但该分支的适配器、模型及训练材料没有进入本运行包。

`provenance/runtime-source.json` 记录本次从冻结 v25-fast 保留的 86 个代码/资源文件；这些文件逐字节保持不变。五个未被 v25 使用的旧实验模块已排除。新增 `agent/entrypoint.py` 与 `agent/v25.json` 用来显式选择固定配置。没有附加新的训练或测试题答案。

SQLGlot 和 psutil 通过 `requirements.txt` 安装，不随本仓库重新打包。课程官方框架、数据库、题库和评分参考须从课程页面另行取得；本仓库不修改或重新分发它们。
