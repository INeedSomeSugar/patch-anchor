# RepoFix：基于执行反馈的代码修复 Agent

> **一句话定位：** 基于 Function Calling 与测试执行反馈的自主代码修复 Agent——通过 7 类受限工具自主完成“定位 → 补丁 → 验证”，以原始测试哈希锁定与模型不可见的独立隐藏测试防范 Reward Hacking，支持 Docker 沙箱隔离与事务级断点续跑。

![RepoFix 演示（零密钥回放模式：复现失败 → 工具读取与修改源码 → 分层测试通过 → 独立隐藏测试评分与补丁 Diff）](docs/assets/demo.gif)

## 核心亮点

- **7 类受限工具与自主修复闭环：** 模型通过 `list_files`、`read_file`、`search_code`、`replace_text`、`write_test`、`run_tests`、`restore_checkpoint` 自主完成“读取定位 → 精确替换 → 补充测试 → 回滚检查点”；Pydantic 生成工具 Schema，执行层二次校验路径与写权限。
- **防“改测试刷通过”（Reward Hacking）分层评测：** 锁定原始公开测试路径并逐次核验 SHA-256，将原始公开测试与模型自写回归测试分进程分层执行（`layered_v1`），最终由模型不可见的独立隐藏测试经独立文件通道作终局判定（拒绝伪造 stdout 通过标记）。
- **真实模型实验与 Token 成本优化（11 任务 / 44 次运行 / 43 次通过）：** 在 **11 个 Python 缺陷任务**（5 个合成开发任务、3 个 `more-itertools` 真实历史 Bug 函数裁剪任务、3 个首次模型运行前冻结的合成任务）上完成 **44 次真实 `deepseek-flash` 对照运行（20 + 6 + 18 次），43 次通过隐藏测试**；在 18 次三组 Docker 对照中发现多轮分层反馈消耗 **205,800 tokens，达单次补丁（36,410 tokens）的 5.65 倍（约 5.6×）** 却无额外通过率提升，并定位到模型自写错误断言导致的无效轮次，据此设计“原始测试通过即提前停止”（`layered_stop_v1`）策略。
- **Docker 沙箱隔离与幂等事务恢复：** 支持 Docker 隔离执行（禁网、非 root、只读挂载、内存/CPU/PID 限额，通过 10 项本机权限/OOM/超时/清理专项探针）；基于 `tool_call_id` 与文件修改前后 SHA-256 记录修改事务，进程中断后 `resume` 幂等恢复、不会重复写入。
- **手写循环与 LangGraph StateGraph 对照验证：** 提供 `LangGraph StateGraph` 编排重构版，在两任务 × 两协议的成对回放中与显式循环的终态、补丁 SHA-256、轮数和工具调用次数完全一致；通过 **107 项工程自动化测试**。

## 系统架构

```mermaid
flowchart LR
    T["缺陷仓库 + 公开测试"] --> B["创建隔离工作副本\n复现基线测试失败"]
    B --> L["Agent 决策循环\n(显式循环 / LangGraph StateGraph)"]
    L -->|7类受限工具| E["读取 / 搜索 / 精确补丁\n写回归测试 / 恢复检查点"]
    E --> X["修改事务持久化\n(tool_call_id + 前后SHA256)"]
    X --> R["分层测试反馈 (本地 / Docker沙箱)\n原始测试锁定 + 自增测试分离"]
    R -->|未通过且未达上限| L
    R -->|原始测试通过 / 停止触发| G["模型不可见的独立隐藏测试评分"]
    G --> O["verified / needs_review / failed\n完整轨迹 · 补丁 Diff · 证据包"]
```

## 快速开始（零密钥 ≤ 4 条命令）

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
.\.venv\Scripts\python.exe -m repofix.cli serve --port 8011
# 打开 http://127.0.0.1:8011 默认使用固定脚本回放（无模型调用），也可运行 CLI：python -m repofix.cli run --case csv_records --provider replay
```

## 文档导航

- **架构、演示与开发约定：** [项目上下文](PROJECT_CONTEXT.md) · [系统架构](docs/ARCHITECTURE.md) · [三分钟演示与面试问答](docs/DEMO_AND_INTERVIEW.md) · [开发约定](AGENTS.md)
- **对照实验与停止协议：** [三组前瞻 Docker 对照实验（5.65× Token 分析）](docs/PROSPECTIVE_COMPARISON.md) · [v0.4 提前停止协议](docs/STOPPING_V04.md) · [v0.3 分层反馈协议](docs/FEEDBACK_V03.md) · [more-itertools 上游缺陷实验](docs/UPSTREAM_TASKS.md) · [v0.2 重复实验与失败诊断](docs/EVALUATION_V02.md)
- **沙箱验证与编排迁移：** [Docker 隔离边界验证](docs/DOCKER_VALIDATION.md) · [LangGraph 编排对照](docs/LANGGRAPH_DEMO.md) · [评测协议](docs/EVALUATION.md) · [公开范围说明](docs/PUBLICATION.md)

---

独立的 Python / 大模型应用项目。模型读取一个小型 Python 仓库，选择工具、修改源码、运行测试，依据执行反馈继续修复；最后由模型无法读取的独立测试评分。

2026-10-28新增可选[LangGraph demo](docs/LANGGRAPH_DEMO.md)：StateGraph按轮调度原执行器，保留事务、预算、测试和独立评分。两任务×两协议的四组成对回放中，状态、补丁哈希、轮数和工具次数一致；默认服务仍用原循环。这是框架和控制流程验证，没有新增真实模型修复效果。

v0.4 新增可选 `layered_stop_v1`：有源码改动且原始测试通过后停止模型调用，取消同批剩余工具，再独立评分；自增断言冲突原样保留待复核。107项工程测试通过，实际Docker八条固定轨迹符合预期，38个测试容器清理确认。默认仍为 `layered_v1`；本轮没有新增真实模型调用，实际token收益待验证。使用与证据见[停止协议](docs/STOPPING_V04.md)。

v0.3 增加原始测试／模型新增测试分层、重复状态停止及源码检查点回滚。78项工程测试通过，三个固定场景已在真实Docker中回放验证。操作与状态规则见 [反馈协议](docs/FEEDBACK_V03.md)，历史模型试验保持原样。

最新增量完成91项工程测试，并在首次模型运行前冻结三个新合成任务，实际Docker比较单次补丁／旧反馈／分层反馈共18次。三组各6/6通过，分别使用36,410／137,080／205,800 tokens；本批次未观察到额外通过收益。106次实际模型响应均记录为`deepseek-flash`，265个证据文件哈希通过。协议、轨迹分析及复现见[三组对照](docs/PROSPECTIVE_COMPARISON.md)。这些任务已暴露，后续仅作开发或回归用途。

- 七个受限工具：列文件、读取、搜索、精确替换、补充回归测试、分层执行测试、恢复源码检查点。
- 原始测试保护、独立评分、实际 diff、逐步轨迹、token 与耗时。
- 检查点暂停与恢复、文件修改事务、轮数和用量停止阈值。
- 固定回放和真实 DeepSeek 两种模式；提供反馈迭代与单次补丁对照。
- 五个原始合成开发任务、三个固定上游函数缺陷任务与三个冻结后首次模型评估的合成任务；91项工程测试通过。后两类通过CLI显式选择，强制Docker。
- 冻结代码、任务、模型和预算；两策略历史对照及三组新对照分别记录，每任务重复运行；中断恢复保留全部尝试，失败进入分母。
- Docker CLI 后端含只读挂载、禁网、非 root 与资源上限；本机真实容器10项边界检查、超时、输出超限和清理专项验证通过。

2026-10-27新增三个MIT许可more-itertools真实缺陷的函数裁剪任务，保存父／修复提交、原文行号、哈希与许可证。`deepseek-flash`实际Docker对照6次，两策略均3/3通过；单次补丁19,779 tokens，反馈64,815 tokens（约3.28倍），未观察到额外通过收益。查看[任务与复现](docs/UPSTREAM_TASKS.md)和[原始结果](reports/deepseek-upstream-20261027.md)。这些是回顾性开发任务，不是完整仓库或未见基准评测。

此前在五个合成开发任务上，每种策略各重复两次，共20次：单次补丁10/10通过，反馈迭代9/10通过；实际 token 分别57,676与196,127。反馈失败的一次保留为达到轮数上限。查看 [原始结果](reports/deepseek-repeated-v02.md)、[失败诊断](docs/EVALUATION_V02.md) 和 [评测协议](docs/EVALUATION.md)。这批记录使用本地可信runner，与新增Docker任务分开报告。

## 当前机器直接运行

```powershell
cd D:\User\AI\repofix
.\.venv\Scripts\python.exe -m repofix.cli serve --port 8011
```

也可在本目录执行 `./start.ps1`。若本轮演示服务仍在运行，直接打开 <http://127.0.0.1:8011>。

## 新机器安装

```powershell
git clone https://github.com/INeedSomeSugar/repofix.git
cd repofix
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
.\.venv\Scripts\python.exe -m repofix.cli serve
```

打开 <http://127.0.0.1:8011>。默认固定脚本回放，无模型调用。选择 DeepSeek 后使用进程环境的 `DEEPSEEK_API_KEY`，不会复制其他项目的密钥。也支持本目录未提交的 `.env`，环境变量优先。

```powershell
.\.venv\Scripts\python.exe -m repofix.cli doctor
.\.venv\Scripts\python.exe -m repofix.cli list
.\.venv\Scripts\python.exe -m repofix.cli run --case csv_records --provider replay
.\.venv\Scripts\python.exe -m repofix.cli run --case csv_records --provider deepseek
```

`DEEPSEEK_MODEL` 未指定时，从实际模型目录选择 `deepseek-flash` 或兼容的 `deepseek-chat`；指定的模型不在目录中则报错。当前官方接口采用 `thinking: disabled` 的工具调用流程，说明见 [DeepSeek 文档](https://api-docs.deepseek.com/guides/tool_calls/)。

## 暂停、恢复和评测

```powershell
.\.venv\Scripts\python.exe -m repofix.cli run --case csv_records --pause-after-turns 4
.\.venv\Scripts\python.exe -m repofix.cli resume <run_id>
.\.venv\Scripts\python.exe -m repofix.cli evaluate --provider replay --out reports/replay-new.json
.\.venv\Scripts\python.exe -m repofix.cli evaluate --provider deepseek --cases csv_records merge_intervals --strategies feedback single_patch --out reports/deepseek-new.json
```

每次运行位于 `work/runs/<run_id>/`，包含完整消息、事件、源码副本、diff、测试输出和摘要。该运行目录不提交。

本轮20次真实模型运行已导出261个证据文件，包含原始消息与工具结果、补丁和前后源码。校验：

```powershell
.\.venv\Scripts\python.exe scripts/verify_evidence.py --manifest reports/evidence/deepseek-v02/MANIFEST.json --report reports/deepseek-development-v02-runs.json
```

在正常 PowerShell 中运行 `./scripts/check.ps1` 检查代码和测试；脚本为每轮测试创建独立的项目内临时目录。依赖版本快照保存于 `requirements-dev.lock`，它不含包哈希，也不构成跨平台保证。

面试演示步骤、可用的简历表述和关键问答见 [演示说明](docs/DEMO_AND_INTERVIEW.md)。

## 实际界面

下图展示已经保存的 DeepSeek 跨文件修复记录，包含实际工具调用、token、独立评分和补丁。

![RepoFix 实际运行界面](docs/images/repofix-preview.png)

目前只开放内置可信样例，尚未提供任意仓库上传或 shell。默认本地 runner 与20次真实模型试验都使用可信 Python 子进程。可选Docker后端已通过真实CSV回放及本机专项验证，见 [容器回放](reports/docker-replay-20261027.json)、[边界验证](docs/DOCKER_VALIDATION.md) 和 [公开范围](docs/PUBLICATION.md)。

固定回放仅验证工程流程。真实模型运行、独立评分和工程测试分别记录，不能混作模型效果。内置任务是自行编写的合成开发样例，不是 SWE-bench。
