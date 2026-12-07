# PatchAnchor

**具备持久化恢复与隔离验证的代码修复 Agent。**

PatchAnchor 为内置 Python 修复任务创建独立工作副本。模型通过 Tool Calling 读代码、改源码并获取测试反馈。执行器管理权限与预算，结束时用模型不可见的独立测试验证补丁，并保存代码 diff 和执行轨迹。

![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-334155?style=flat-square)
![LangChain 与 LangGraph](https://img.shields.io/badge/Agent-LangChain%20%2B%20LangGraph-334155?style=flat-square)
![Docker](https://img.shields.io/badge/Runner-Docker-334155?style=flat-square)

## 核心成果

- **三种 Agent 编排。** Native 显式循环、LangChain `create_agent` 与 LangGraph `StateGraph` 共用工具和评分逻辑。五个内置任务完成 **15/15 次固定回放**，已落盘工具结果后的恢复探针通过 **6/6 次**。
- **受限工具与隔离评分。** 七类工具将读、搜、改、测和回滚限制在任务工作区。原始测试与模型新增测试分开执行，最终评分另跑独立测试。
- **可恢复的工具执行。** 待执行调用先落盘，文件事务通过前后 SHA-256 核对写入结果。LangChain 和 LangGraph 另用 SQLite 保存图状态和中断位置。
- **反馈成本对照。** 18 次冻结协议下的真实 DeepSeek Docker 运行中，三种反馈策略各通过 6/6 次。分层反馈的 token 用量是单次补丁的 **5.65 倍**，该批任务的通过数持平。

[实验结果](#实验结果) · [快速开始](#快速开始) · [文档与许可](#文档与许可)

## 演示

![用固定回放修复 CSV 解析并查看测试结果、补丁与轨迹](docs/assets/demo.gif)

*CSV 解析任务的固定回放。补丁按预置工具调用生成，测试实际执行，无需模型 API。*

## 系统架构

```mermaid
flowchart TD
    T["修复任务 · 原始测试基线"] --> A["Native / LangChain / LangGraph"]
    A --> M["LLM 决策或固定回放"]
    M -->|Tool Calling| P["待执行调用落盘"]
    P --> E["受限工具执行器"]
    E -->|工具与可见测试结果| A
    E -.-> S["运行状态与 SHA-256 事务<br/>框架另存 SQLite 节点进度"]
    A -.-> S
    R["按运行 ID 恢复"] -->|核对状态| S
    S -->|可确认时续跑| A
    A -->|结束并可评分| F["冻结补丁 · 重跑可见测试"]
    F --> G["独立验证与评分"]
    H["模型不可见的独立测试"] --> G
    G --> O["补丁 · 轨迹 · 终态"]
```

## 核心实现

| 编排 | 模型与工具循环 | 暂停与恢复 |
| --- | --- | --- |
| Native（默认） | Python 显式循环驱动模型、待执行工具队列与评分。[实现](src/repofix/engine.py) | 从 `run.json` 继续待执行调用，写入操作由文件事务核对 |
| LangChain | `create_agent` 调度模型和工具，中间件接入预算、停止条件与工具记录。[实现](src/repofix/chain_agent.py) | SQLite 保存图状态，按运行 ID 恢复，支持节点级流式更新 |
| LangGraph | `StateGraph` 显式定义模型、工具和评分节点及路由。[实现](src/repofix/graph_agent.py) | 使用同样的 SQLite 检查点与工具结果恢复机制，支持节点级流式更新 |

- **执行权限与事务。** 写入权限限于精确替换 `project/` 下的现有 Python 源码和新增 `tests/test_agent_*.py`，原始测试与任务文件通过哈希校验保护。写入前保存事务意图和前后哈希，恢复时按调用 ID 核对工作区。框架入口可复用已落盘的结果，遇到测试结果或进程清理状态无法确认时停在 `recovery_uncertain`。[工具](src/repofix/tools.py) · [文件事务](src/repofix/workspace.py) · [框架恢复](src/repofix/framework.py)
- **分层验证。** 默认 `layered_v1` 将原始测试和模型新增测试分进程运行。原始测试通过时保存源码检查点，回滚后保留模型新增测试。最终验证要求源码有改动、可见测试与独立测试均通过。原始与独立测试通过、自增断言有冲突时，返回 `needs_review`。[反馈协议](docs/FEEDBACK_V03.md)
- **隔离与预算。** CLI 的 Docker runner 禁用容器网络、以非 root 用户运行，将源码与测试只读挂载，并限制资源占用。运行层记录轮数、工具调用、用量与时间，并限制重复测试。每次运行保存补丁和事件轨迹。[Docker 实测](docs/DOCKER_VALIDATION.md) · [架构说明](docs/ARCHITECTURE.md)

## 实验结果

### 工程测试与回放

| 验证 | 结果 | 范围 |
| --- | ---: | --- |
| 工程回归 | 144 项通过 | 单元与集成测试，覆盖工具权限、预算、评分及中断恢复 |
| 三路编排固定回放 | 15/15 通过 | 五个内置任务，同任务的补丁摘要、轮数与工具次数一致 |
| 工具结果恢复探针 | 6/6 通过 | 在首个工具结果落盘后中断，恢复后无重复派发 |

固定回放和恢复探针使用预置工具调用。最新的三路真实 DeepSeek 检查只运行了同一个滑动平均任务，三次运行均触发 6,000 token 停止阈值，未进入最终评分。[三路对照记录](reports/agent-framework-comparison-20261205.json) · [源码与复现](docs/LangChain与LangGraph源码学习指南.md)

### 历史真实 DeepSeek 运行

| 任务范围 | 执行环境 | 运行数 | 独立评分结果 |
| --- | --- | ---: | --- |
| 五个自编 Python 任务 | 本地可信 runner | 20 | 单次补丁 10/10，反馈迭代 9/10，1 次达到轮数上限。[开发试验](docs/EVALUATION_V02.md) |
| 三个 more-itertools 历史修复的函数裁剪 | Docker | 6 | 单次补丁与反馈迭代各 3/3。[任务来源与结果](docs/UPSTREAM_TASKS.md) |

### 冻结协议下的 Docker 对照

三个自编任务在首次调用模型前冻结。三种策略各运行每题两次，共 18 次，固定 `deepseek-flash`、代码、镜像与预算阈值。[对照报告](docs/PROSPECTIVE_COMPARISON.md)

| 策略 | 通过 / 尝试 | 实际总 token |
| --- | ---: | ---: |
| 单次补丁 | 6/6 | 36,410 |
| 旧反馈 | 6/6 | 137,080 |
| 分层反馈 | 6/6 | 205,800 |

随后实现可选的 `layered_stop_v1`。当源码已有改动且原始测试实际通过时，停止调用模型、取消剩余工具请求，并进入最终评分。早停已经过工程测试与实际 Docker 固定回放，真实模型的成本和通过率收益仍待对照。[早停策略与验证](docs/STOPPING_V04.md)

## 快速开始

在仓库根目录使用 Python 3.11+。下面在 Windows PowerShell 中运行一次 Native 固定回放。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
.\.venv\Scripts\python.exe -m repofix.cli run --case csv_records --provider replay
```

运行 `.\.venv\Scripts\python.exe -m repofix.cli serve --port 8011` 后可打开本地网页，默认使用回放。三路 CLI 对照、框架依赖及恢复命令见源码指南。[本地演示](http://127.0.0.1:8011) · [源码指南](docs/LangChain与LangGraph源码学习指南.md)

## 项目结构

| 路径 | 内容 |
| --- | --- |
| [`src/repofix/`](src/repofix/) | 三路编排、工具执行、持久化、评分与 API |
| [`tests/`](tests/) | 工程回归、框架调度与恢复探针 |
| [`scripts/`](scripts/) · [`reports/`](reports/) | 对照、复现脚本和原始运行证据 |

## 局限性

- 当前范围为固定的可信 Python 任务。上游裁剪与冻结合成任务强制使用 Docker，完成过首次对照的任务用于开发与回归。
- token 阈值按收到的模型用量检查，单次请求可以跨过阈值。Docker 隔离验证覆盖了内置任务与本机边界探针，适用范围限于该运行环境。

## 文档与许可

- **设计与演示。** [文档索引](docs/README.md) · [架构与取舍](docs/ARCHITECTURE.md) · [框架源码学习指南](docs/LangChain与LangGraph源码学习指南.md) · [演示](docs/DEMO.md) · [评测协议](docs/EVALUATION.md)
- **许可。** 仓库级许可尚待声明，more-itertools 裁剪代码沿用上游 MIT 许可。[公开仓库范围](docs/PUBLICATION.md) · [上游许可](third_party/more-itertools/LICENSE)
