# 可选 LangGraph demo

`src/repofix/graph_demo.py`用真实`StateGraph`调度现有执行器：

```mermaid
flowchart LR
    START --> A[advance: 一轮模型决策及上一批待执行工具]
    A -->|paused| A
    A -->|已停止或错误| F[finish: 读取执行器持久化结果]
    F --> END
```

每个`advance`调用`AgentEngine.run(pause_after_turns=1)`。图状态只存run_id、status、turns和节点次数；消息、待执行工具、事务、预算、测试、停止决定及独立评分仍由原`RunStore`负责。图在同一进程内调度，不新增第二套检查点；中断后用同一run_id再次调用`run_graph`，继续读取持久化状态。

这是对现有Agent的一轮级框架映射，没有把整个核心改写为LangGraph，也没有声称实现LangGraph原生数据库checkpointer、跨服务恢复或并行工具执行。

```powershell
uv pip install --python .venv/Scripts/python.exe -e '.[dev,langgraph]'
.\.venv\Scripts\python.exe scripts/run_graph_demo.py `
  --case csv_records --run-dir work/graph-new --output work/graph-new.json
```

demo固定使用内置回放，不读取API Key。测试仍实际执行，独立评分仍不可见于模型。结果和原始运行材料保存在work目录，输出拒绝覆盖。

2026-10-28在工作区独立demo环境中，`csv_records`、`merge_intervals`分别使用`layered_v1`、`layered_stop_v1`，共四组成对执行、八次实际回放。图与原循环的最终状态、补丁SHA256、模型轮数、工具次数及独立评分一致，全部verified。原始报告在工作区`llm-engineering-demos/reports/langgraph-20261028.json`；这是固定脚本和控制流程证据，没有真实模型修复率或质量提升。

面试中可以说明：小型受限Agent采用显式循环，便于逐条审查事务和测试反馈；LangGraph适合把状态转换和复杂分支显式画出来。此次映射复用安全执行器，避免复制路径保护与评分逻辑。没有观察到这个线性回放流程的质量收益，因此保留可选demo，默认CLI/API仍用原循环。

参考：[StateGraph官方接口](https://reference.langchain.com/python/langgraph/graph/state/StateGraph)。
