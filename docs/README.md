# PatchAnchor 文档索引

本目录存放架构、协议与验证说明。**原始结果与证据不在这里**：报告在 [`reports/`](../reports/)，单次运行副本在 [`work/runs/`](../work/runs/)。

更新：2026-11-10。

## 建议阅读顺序

1. [项目 README](../README.md)：演示、运行方式与已完成验证。
2. [架构与设计取舍](ARCHITECTURE.md)：工具循环、参数校验与工作区隔离。
3. [任务与评测协议](EVALUATION.md)：五个合成任务的判定标准。
4. [反馈分层与恢复](FEEDBACK_V03.md) 与 [v0.4 停止策略](STOPPING_V04.md)：两轮关键迭代。
5. [首次模型运行前冻结的对照](PROSPECTIVE_COMPARISON.md)：三组各 6 次的真实模型结果。

## 全部文档

| 文档 | 内容 | 何时读 |
| --- | --- | --- |
| [ARCHITECTURE.md](ARCHITECTURE.md) | 执行器、工具、工作区与存储的设计取舍 | 理解代码结构 |
| [EVALUATION.md](EVALUATION.md) | 五个合成任务与检查项定义 | 核对任务口径 |
| [EVALUATION_V02.md](EVALUATION_V02.md) | v0.2 重复实验与 Docker 后端 | 了解可恢复协议 |
| [FEEDBACK_V03.md](FEEDBACK_V03.md) | v0.3 分层反馈与恢复 | 理解反馈来源拆分 |
| [STOPPING_V04.md](STOPPING_V04.md) | v0.4 原始测试通过后停止 | 理解成本控制 |
| [PROSPECTIVE_COMPARISON.md](PROSPECTIVE_COMPARISON.md) | 冻结任务上的三组模型对照 | 引用主实验结果 |
| [UPSTREAM_TASKS.md](UPSTREAM_TASKS.md) | 三个 MIT 许可上游缺陷任务 | 核对任务来源与裁剪方式 |
| [DOCKER_VALIDATION.md](DOCKER_VALIDATION.md) | Windows／WSL2 上的 Docker 专项验证 | 核对容器执行链路 |
| [LANGGRAPH_DEMO.md](LANGGRAPH_DEMO.md) | 用 StateGraph 调度既有执行器 | 了解框架 demo 边界 |
| [LangChain与LangGraph源码学习指南.md](LangChain与LangGraph源码学习指南.md) | Native、LangChain 与 LangGraph 三路编排与持久化恢复对照 | 对比编排实现与故障恢复 |
| [PUBLICATION.md](PUBLICATION.md) | 公开仓库范围与未上传内容 | 推送或审计前 |
| [DEMO.md](DEMO.md) | 三分钟演示与常见设计问题 | 本地演示与设计复盘 |

## 命名与边界

- 版本文档用 `*_Vnn.md`，实验记录用 `*_YYYYMMDD.*`；后者是写作时快照，数字以正式报告为准。
- `reports/evidence/` 中的同名文件绑定具体实验，不是可随意删除的重复文件。
- `work/runs/<id>/` 含 `repository`、`original`、`independent_tests` 与 `transactions`，用于完整性与 diff 核对。
