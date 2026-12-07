# LangChain 与 LangGraph 源码学习指南

PatchAnchor 的三种编排使用同一套内置 Python 修复任务、提示词、工具权限和评分器。模型决定读什么、改什么、何时测试。执行层保护原始文件，记录预算和副作用，并在模型交互结束后执行独立评分。

## 运行和对照

在项目目录的 PowerShell 中执行以下命令。普通 Python 虚拟环境使用 `pip`。由 uv 创建的环境可以用 `uv pip install --python .venv/Scripts/python.exe -r requirements-dev.lock -e '.[dev,frameworks]'`。

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.lock -e '.[dev,frameworks]'
.\.venv\Scripts\python.exe -m repofix.cli run --case csv_records --agent native --provider replay
.\.venv\Scripts\python.exe -m repofix.cli run --case csv_records --agent langchain --provider replay
.\.venv\Scripts\python.exe -m repofix.cli run --case csv_records --agent langgraph --provider replay --stream
```

若 Windows 隔离环境的可编辑构建因 `setuptools` 解析路径中的花括号失败，可以构建和安装 wheel。验证用 wheel 的三个入口均完成了 CSV 回放。

```powershell
uv build --wheel --out-dir work/dist
uv pip install --python .venv/Scripts/python.exe -r requirements-dev.lock work/dist/repofix_agent-0.4.0-py3-none-any.whl
```

`native` 是默认值。框架入口的 `--stream` 将节点更新写到 stderr，最终运行 JSON 写到 stdout。普通运行调用 `invoke`。入口的流式粒度是节点，供应商适配器仍请求完整的一轮模型响应。

```powershell
$run = .\.venv\Scripts\python.exe -m repofix.cli run --case csv_records --agent langgraph --pause-after-turns 4 | ConvertFrom-Json
.\.venv\Scripts\python.exe -m repofix.cli resume $run.run_id --stream
```

将同样的参数换成 `--agent langchain` 可观察标准 Agent 的中间件节点。将 `--provider replay` 换成 `--provider deepseek` 可使用原有的 DeepSeek 通道。模型由 `DEEPSEEK_MODEL` 或服务商模型目录响应选定，密钥从 `DEEPSEEK_API_KEY` 环境配置读取。

## 三种实现的源码入口

| 环节 | Native | LangChain | LangGraph |
| --- | --- | --- | --- |
| 循环和终止 | [`engine.py`](../src/repofix/engine.py) 的 `AgentEngine.run` 显式检查待执行批次、预算及停止条件 | [`chain_agent.py`](../src/repofix/chain_agent.py) 的 `build_agent` 调用 `create_agent`，`RepairMiddleware.before_model` 可结束模型循环 | [`graph_agent.py`](../src/repofix/graph_agent.py) 的 `build_agent` 连接 `prepare_turn`、`model`、`tools`、`grade` |
| 会话消息 | 使用供应商格式的 dict 列表，手动追加模型响应和工具结果 | `create_agent` 管理消息状态，使用 `AIMessage.tool_calls` 驱动工具 | `RepairState.messages` 使用 `Annotated[list[AnyMessage], add_messages]` |
| 供应商接入 | [`providers.py`](../src/repofix/providers.py) 的 `Provider.complete` 直接接收消息及工具 schema | 通过 [`framework.py`](../src/repofix/framework.py) 的 `RepoFixChatModel` 调用同一个 `Provider` | 在模型节点对绑定工具后的同一 `RepoFixChatModel` 调用 `invoke` |
| 执行工具 | `AgentEngine._execute_pending_tool` 调用 [`tools.py`](../src/repofix/tools.py) 的 `execute_tool` | 内置工具节点执行 `StructuredTool`，中间件的 `wrap_tool_call` 核对请求和执行记录 | 显式 `ToolNode` 使用同一组 `StructuredTool` 及 `RepairSession.wrap_tool_call` |
| 中断和续跑 | [`storage.py`](../src/repofix/storage.py) 的 `RunStore` 持久化会话，继续前先处理 `pending_calls` | `SqliteSaver` 关联 `thread_id`，中间件调用 `interrupt` | `SqliteSaver` 关联 `thread_id`，`prepare_turn` 内调用 `interrupt` |

三路共用 [`engine.py`](../src/repofix/engine.py) 的 `_prepare`、`_execute_pending_tool`、`_accept_tool_result`、`_budget_reason` 和 `_grade`。原来的网页和冻结实验命令默认使用 Native。旧的[一轮级 LangGraph 调度实验](LANGGRAPH_DEMO.md)有自己的脚本和结果。

## CSV 修复从输入到输出

1. [`cli.py`](../src/repofix/cli.py) 的 `main` 解析 `--agent`、任务、runner 和预算。`create_run` 从 [`cases.py`](../src/repofix/cases.py) 加载固定样例，创建可见工作副本、原始副本和独立评分目录，并把任务 SHA-256、所选 Agent 及预算写入 `run.json`。
2. `AgentEngine.run` 持有单运行的操作系统锁，核对任务指纹和文件完整性。`_prepare` 实跑原始测试，用任务说明和失败输出构造 system 和 user 消息。`_run_checkpointed` 用 `convert_to_messages` 初始化框架运行的 `SystemMessage` 与 `HumanMessage`。
3. `RepoFixChatModel.bind_tools` 接收由 `RepairSession.tools` 注册的真实工具，绑定供应商可见的名称集合。`_generate` 进入 `RepairSession.complete`，把框架消息转换为供应商消息，再走原来的 `Provider.complete`。默认 `ReplayProvider` 依据历史中的 assistant 消息数量依次安排列文件、读文件、运行失败测试、应用补丁、再次运行测试和最后的总结。
4. `AgentEngine._accept_model_reply` 保存原始响应、token 用量和 `pending_calls`。`assistant_message` 使用框架的消息转换解析标准 `AIMessage.tool_calls`，并在用量字段齐全时填入 `usage_metadata`。工具名、参数与调用 ID 均来自真实响应或固定回放。
5. `RepairSession.wrap_tool_call` 对照已保存的请求，登记写前执行意图，再调用 `StructuredTool`。工具的 `args_schema` 来自 `tools.py`，底层仍由 `Workspace` 和 runner 执行。`_accept_tool_result` 将结果、计数和剩余待执行队列一起保存。随后返回带原调用 ID 的 `ToolMessage`，供下一轮模型读取。
6. `feedback.run_layered_tests` 分别运行冻结公开测试与 Agent 自增测试。模型可以根据失败内容决定是否读取、追加修复或再次测试。在默认 `layered_v1` 的 CSV 回放中，第六轮返回任务总结。选择 `layered_stop_v1` 时，源代码已变更且原始测试实测通过可触发提前评分。
7. `_grade` 核对保护文件，导出 `patch.diff`，复跑公开测试，并执行此前未进入模型上下文的独立测试。源码已改且两层验证都通过时为 `verified`。原始测试与独立测试通过而自增断言有冲突时为 `needs_review`。自然语言总结作为运行说明保存，由实际检查结果决定终态。

框架的工具 schema 与 Native 共用 Pydantic 参数定义。调用消息的解析委托给 LangChain，适配器保留既有供应商的 chat-completions 消息格式和原始 schema 描述。已注册工具的参数验证失败会作为 `tool_rejected` 返回，未知工具会得到 `unknown_tool`。无法形成标准工具调用的模型响应以供应商错误结束当前尝试。工具调用 ID 和待执行顺序额外由 PatchAnchor 校验。

## LangGraph 的节点和条件路由

```mermaid
flowchart LR
    Start([START]) --> Ready[prepare_turn]
    Ready -->|可以调用| Model[model]
    Ready -->|策略停止或预算耗尽| Grade[grade]
    Model -->|AIMessage 含工具调用| Tools[tools]
    Model -->|助手给出结束消息| Grade
    Tools --> Ready
    Grade --> End([END])
```

`prepare_turn` 调用 `RepairSession.may_call_model`，处理提前停止、暂停、单补丁策略和预算。`next_step` 决定第一处分支，`after_model` 按当前 `AIMessage.tool_calls` 决定第二处分支。`tools` 处理模型实际选择的一批工具，`max_concurrency=1` 让同批变更按顺序应用到同一工作副本。`grade` 汇总评分，预算耗尽时直接保留预算终态。模型产生的消息和工具输出按 ID 经 `add_messages` 合并，恢复时补回属于同一轮的消息。

LangChain 的 `create_agent` 提供相同用途的模型／工具循环。打开 `chain_agent.py` 可以看到中间件接入位置。它用 `before_model` 执行项目的停止与预算规则，用 `wrap_tool_call` 接入工具执行记录。LangChain 图结束后，共用运行层调用 `RepairSession.finish`。

## 三类持久化的职责

| 持久化位置 | 保存内容与恢复用途 |
| --- | --- |
| `work/runs/<run_id>/agent.sqlite` | 两种框架的 `SqliteSaver` 存储图消息、下一节点和中断状态。配置使用 `thread_id=run_id` 和 `durability="sync"`。显式暂停用 `Command(resume="continue")` 续跑，崩溃后未完成的图步骤用同一 thread 和 `None` 输入继续。 |
| `run.json`、`events.jsonl`、`transactions/` | `run.json` 原子保存调用前意图、待执行请求、预算和有效结果。`events.jsonl` 解释实际发生的轨迹。`transactions/` 保存可修改文件替换前后的 SHA-256，源码替换的临时文件也放在此处。 |
| `checkpoints/<checkpoint_id>/` | `feedback.save_checkpoint` 保存原始公开测试通过时的源码字节。`restore_checkpoint` 核对哈希后逐文件恢复，自增测试随后重新验证。 |

SQLite 提交图状态，文件替换由 `Workspace._commit` 提交。两个提交间可能发生进程退出。`RepairSession.wrap_tool_call` 用调用 ID 和请求 SHA-256 绑定请求，按以下证据恢复。

| 退出时的位置 | 续跑行为 |
| --- | --- |
| 模型响应已写入 `run.json`，图还没有收到消息 | `RepairSession.complete` 根据持久化消息游标返回同一条 `AIMessage`，省去再次请求。 |
| 工具结果已写入 `run.json`，图还没有收到消息 | 读取同一 ID 的结果，返回 `ToolMessage`。这次复用单独计数。 |
| 文件工具已有执行意图，结果尚未提交 | 比对写前清单、实际文件和事务前后哈希。目标仍在写前状态时可继续，目标已在可验证的写后状态时复用已发生的修改。多文件恢复逐文件检查。 |
| 只读工具有意图但缺少结果 | 考虑预算后，允许再次执行只读请求。 |
| 测试工具有意图但缺少结果，或 runner 未确认容器清理 | 终态为 `recovery_uncertain`，报告调用 ID 和错误码，停止后续模型与工具。 |
| 文件与事务对不上，或运行已有进度但 SQLite 检查点缺失 | 终态为 `recovery_uncertain`，保留现场和请求记录。 |

这套机制给同一运行内的已知文件操作提供可验证的恢复。通用外部副作用的 exactly-once 无法由 graph checkpoint 保证。Native 保留既有的文件事务恢复和可读／可测操作重跑语义。模型请求发出后若响应未能落盘，供应商可能已产生费用。派发计数在调用前写入，框架续跑仍受请求次数预算限制。

故障注入测试覆盖模型响应和模型发起的工具。初始化和最终独立评分使用共用 runner，评分中断时可能重新执行最终测试。运行锁和 SQLite 检查点的适用范围是单机、单工作副本。

## 预算、评估和验证

`Limits` 定义轮数、工具数、单次输出 token、累计可观测 token、上下文字符、执行时长和重复测试阈值。轮数与工具数在下一次调度前检查。已进入执行的工具批次按剩余工具数及时间逐项处理，提前停止时会取消同批剩余工具。累计 token 通过供应商回执观察，触发阈值的单次响应可能越线。基线、评分和 runner 清理也计入记录耗时，整体耗时可能超出模型循环的检查阈值。

```powershell
.\.venv\Scripts\python.exe -m repofix.cli evaluate --agents native langchain langgraph --out work/agent-comparison.json
.\.venv\Scripts\python.exe -m repofix.cli evaluate --agents native langchain langgraph --cases csv_records merge_intervals --recovery-probe --out work/agent-recovery.json
```

[`evaluation.py`](../src/repofix/evaluation.py) 按 Agent、模型、执行策略、反馈协议、runner 和预算分组。成功率分母包含所有尝试。报告记录最终公开和独立通过率、供应商用量、调用或派发次数、执行耗时与各预算项的观测结果。固定回放的真实模型修复率、token 用量为空，真实模型调用数为 0。`--recovery-probe` 在首个已落盘的工具结果之后注入异常，并用新执行器恢复。恢复成功率按实际触发故障后达到 `verified` 的比例计算。同一调用 ID 的额外派发与结果复用分别计数。

固定策略下的配对回放用于核对补丁、测试终态、模型轮数和工具结果数。提前停止、模型请求预算和不确定执行处理属于具体执行策略。比较真实模型质量时，需要固定任务、模型、策略、runner 和预算，并单独报告中途失败与用量缺失。

验证环境使用 Python 3.12.14、LangChain 1.5.2、LangChain Core 1.9.0、LangGraph 1.2.25、LangGraph Checkpoint SQLite 3.1.3。全部解析版本见 [`requirements-dev.lock`](../requirements-dev.lock)。

2026-12-05 对照中，五个内置任务的 15 次回放均达到 `verified`。同一任务三路的补丁 SHA-256、模型轮数及工具结果数一致。CSV 和区间合并的首个工具结果落盘后共注入 6 次中断，三路各恢复 2/2 次，重复派发为 0。两种框架各复用 2 个已提交的工具结果。

单任务真实调用使用 `deepseek-flash`、`rolling_average` 和 `layered_stop_v1`。三路都在第 3 次生成响应后触发 6,000 token 观测阈值，未进入最终评分，实际用量依次为 7,224、7,232、7,170 token。回放、故障探针、真实调用均附有逐运行预算和结果。见[对照原始结果](../reports/agent-framework-comparison-20261205.json)。

## 源码阅读顺序

1. [`cli.py`](../src/repofix/cli.py) 与 [`schema.py`](../src/repofix/schema.py) 的 `RunState`、`Limits`，先理清入口、持久化字段和预算单位。
2. [`engine.py`](../src/repofix/engine.py) 的 Native 循环与 `_accept_model_reply`、`_accept_tool_result`，掌握一轮模型响应如何转成一批工具结果。
3. [`framework.py`](../src/repofix/framework.py) 的 `RepoFixChatModel` 及 [`chain_agent.py`](../src/repofix/chain_agent.py)，对应阅读消息转换、参数 schema、`create_agent` 与两个中间件钩子。
4. [`graph_agent.py`](../src/repofix/graph_agent.py) 和 `framework._run_checkpointed`，顺着一个完整的 model → tools → prepare_turn 回边阅读，再观察暂停恢复时的 `thread_id`。
5. [`workspace.py`](../src/repofix/workspace.py) 的 `Workspace._commit`、[`feedback.py`](../src/repofix/feedback.py) 的 `restore_checkpoint`，结合 `RepairSession.wrap_tool_call` 区分消息恢复和文件恢复。
6. [`test_framework_agents.py`](../tests/test_framework_agents.py) 中的失败后重修、流式暂停、工具预算和强制退出测试，最后读 [`evaluation.py`](../src/repofix/evaluation.py) 中的统计口径。

官方接口参考见 [LangChain Agents](https://docs.langchain.com/oss/python/langchain/agents)、[消息](https://docs.langchain.com/oss/python/langchain/messages)、[中间件](https://docs.langchain.com/oss/python/langchain/middleware/custom)、[LangGraph Graph API](https://docs.langchain.com/oss/python/langgraph/graph-api)、[持久化](https://docs.langchain.com/oss/python/langgraph/persistence)和[中断](https://docs.langchain.com/oss/python/langgraph/interrupts)。
