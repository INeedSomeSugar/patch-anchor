# RepoFix：AI 代码修复工作台

**选择一个有问题的 Python 程序，让 AI 尝试查找原因、修改代码，再检查修复结果。**

你可以在网页上看到完整过程：**哪里出了错 → 改了什么 → 检查是否通过**，以及每次运行花了多少时间。

## 技术要点

- **受限工具循环**：Agent 通过 7 类受限工具检索代码、精确替换、补充测试、执行检查或回滚检查点，支持 Native、LangChain 与 LangGraph 三种编排。
- **三层测试隔离**：锁定原始测试并校验哈希，模型自增测试独立运行，结束时以模型不可见的隐藏测试评分，防止改测试过关或错误断言污染。
- **持久化与幂等恢复**：工具调用先落盘再执行，文件替换记录前后 SHA-256 事务，支持暂停续跑与中断恢复。
- **成本对照与早停**：冻结协议下 18 次 DeepSeek Docker 对照中三组均 6/6 通过，分层反馈 token 消耗为单次补丁的 **5.65 倍**且无额外通过收益，据此引入原始测试通过即停止策略（见[对照结果](docs/PROSPECTIVE_COMPARISON.md)与[停止策略](docs/STOPPING_V04.md)）。

## 一个具体例子

读取表格文件的程序，遇到空行或带引号、包含逗号的内容时，可能会读错数据。RepoFix 内置了这样一个修复任务：读取相关代码，尝试修改，再用预先准备的检查确认这些情况能否正确处理。

目前提供内置的 Python 示例任务，包括表格读取、平均值计算、区间合并、缓存过期和词频统计。适合体验 AI 如何修复程序，也适合学习和展示背后的实现。

![RepoFix 操作演示：选择任务、运行固定回放、查看检查结果和代码修改](docs/assets/demo.gif)

*上图使用固定回放，按预先保存的修复步骤演示流程，无需 AI 服务密钥。*

## 在网页上使用

启动本地网页后，只需三步：

1. **选择任务**：挑选一个内置的出错程序。
2. **选择模式**：先用默认的固定回放体验流程，或配置 DeepSeek 后让 AI 实际尝试修复。
3. **点击“开始修复”**：查看执行记录、修改前后的代码差异和最终检查结果。

| 页面内容 | 能看懂什么 |
| --- | --- |
| 修复前 → 修复后 | 原来没通过的检查，修改后是否通过 |
| 执行轨迹 | 每一步读取了哪些文件、做了哪些修改、运行了哪些检查 |
| 代码补丁 | 哪些代码被删掉、增加或替换 |
| 验证与结果 | 修复是否通过检查，是否还有需要人工复核的地方 |
| 用量与耗时 | 真实 AI 调用消耗的文本用量（token）和运行时间；固定回放不产生模型用量 |

除了修复过程中能看到的检查，结束后还会运行一组 **AI 看不到的独立检查**，进一步核对结果。

| 最终状态 | 含义 |
| --- | --- |
| 验证通过（`verified`） | 代码已有修改，原有检查、AI 新增检查和独立检查均通过 |
| 待复核（`needs_review`） | 原有检查和独立检查已通过，AI 新增的检查仍有冲突，需要人工判断 |
| 失败、停滞或达到上限 | 本次尝试尚未得到已验证的修复，可以查看记录了解原因 |

## 两种运行模式

| 模式 | 如何运行 | 使用条件 |
| --- | --- | --- |
| **固定回放**（默认） | 按预先保存的步骤修改代码，并实际执行检查 | 无需 AI 服务密钥，适合先体验完整流程 |
| **DeepSeek** | AI 根据任务、代码和检查反馈决定下一步操作 | 需要自己的 DeepSeek API 密钥（访问凭证），模型调用按服务商规则计费 |

固定回放用于演示程序流程；真实 AI 运行的结果、耗时和用量会单独记录。

## 在本机体验（Windows）

安装 Python 3.11 或更新版本及 Git 后，在 PowerShell 中执行：

```powershell
git clone https://github.com/INeedSomeSugar/repofix.git
cd repofix
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
.\.venv\Scripts\python.exe -m repofix.cli serve --port 8011
```

最后一条命令会持续运行。在浏览器打开 [本地工作台](http://127.0.0.1:8011)，并保留 PowerShell 窗口。默认即可使用固定回放。

若已安装过项目，在项目目录运行 `./start.ps1` 即可启动。

使用真实 AI 时，将 `DEEPSEEK_API_KEY` 配置为本机环境变量，或写入项目内不提交到 GitHub 的 `.env` 文件，然后重新启动服务。密钥是访问 AI 服务的凭证，请保留在本机。模型会从服务商实际返回的可用列表中选择；也可用 `DEEPSEEK_MODEL` 显式指定。

## 三种 Agent 编排

Native 使用显式 Python 循环。LangChain 用 `create_agent` 和中间件编排模型与工具。LangGraph 用 `StateGraph` 展开调用、测试反馈和评分路径。两种框架入口都支持 SQLite 检查点、暂停恢复和节点级流式输出。

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.lock -e '.[dev,frameworks]'
.\.venv\Scripts\python.exe -m repofix.cli run --case csv_records --agent native
.\.venv\Scripts\python.exe -m repofix.cli run --case csv_records --agent langchain
.\.venv\Scripts\python.exe -m repofix.cli run --case csv_records --agent langgraph --stream
.\.venv\Scripts\python.exe -m repofix.cli evaluate --agents native langchain langgraph --out work/agent-comparison.json
```

以上命令默认使用固定回放。CLI 的 `resume` 从运行 ID 读取对应实现。框架组件、故障恢复边界与同条件对照见 [LangChain 与 LangGraph 源码学习指南](docs/LangChain与LangGraph源码学习指南.md)。

由 uv 创建的环境可用 `uv pip install --python .venv/Scripts/python.exe -r requirements-dev.lock -e '.[dev,frameworks]'` 安装。

## 已完成的验证

项目分别保存工程测试、固定回放和真实模型试验的记录。2026-12-05 本机工程检查为 **144 项测试通过**，Ruff 检查和 wheel 构建通过。

三路编排在五个内置任务上的 15 次回放全部通过，6 次已落盘工具结果后的恢复探针全部通过。详见[编排对照记录](reports/agent-framework-comparison-20261205.json)。

框架改造前的真实 `deepseek-flash` 试验按三批记录，任务来源和运行条件各有不同。

| 任务来源 | 运行次数 | 记录中的结果 | 详细记录 |
| --- | ---: | --- | --- |
| 5 个自编 Python 示例，本地运行 | 20 次 | 单次修改后验证 10/10 通过；根据反馈继续修改 9/10 通过，1 次达到轮数上限 | [结果与分析](docs/EVALUATION_V02.md) |
| 3 个开源项目历史缺陷的函数裁剪任务，Docker 运行 | 6 次 | 两种策略各 3/3 通过 | [任务来源与结果](docs/UPSTREAM_TASKS.md) |
| 3 个首次调用模型前已固定的自编任务，Docker 运行 | 18 次 | 三种策略各 6/6 通过 | [对照方法与结果](docs/PROSPECTIVE_COMPARISON.md) |

这些结果对应上表中的固定开发任务；重复运行用于观察同一任务的表现。当前修复范围是内置可信任务，尚未开放上传任意项目。

## 实现细节

| 能力 | 实现方式 |
| --- | --- |
| 根据反馈继续修复 | AI 通过 7 类受限工具读取和搜索代码、修改源码、补充测试、执行检查或恢复检查点 |
| 保护检查标准 | 锁定原始测试文件并核对内容摘要；原始测试与 AI 新增测试分开执行，最后运行模型不可见的独立测试 |
| 保留过程与恢复运行 | 保存工具调用、代码修改和前后内容摘要；支持暂停、恢复及中断后续跑 |
| 隔离执行 | 命令行可选 Docker，限制网络、文件写入与资源使用；网页默认运行内置可信 Python 样例 |
| 对比编排方式 | CLI 支持 Native、LangChain 和 LangGraph，运行记录包含编排方式、预算及工具恢复指标 |

针对多轮修复的调用成本，已实现可选的“原始测试通过后停止调用”策略。它已通过工程与固定回放验证，真实模型成本收益仍需单独对照试验，见 [停止策略说明](docs/STOPPING_V04.md)。

<details>
<summary>开发者操作：命令行、Docker、暂停与恢复</summary>

列出任务，或直接运行一次固定回放：

```powershell
.\.venv\Scripts\python.exe -m repofix.cli list
.\.venv\Scripts\python.exe -m repofix.cli run --case csv_records --provider replay
```

配置好本机密钥后，可用 `doctor` 检查连接，并用 `deepseek` 模式修复任务：

```powershell
.\.venv\Scripts\python.exe -m repofix.cli doctor
.\.venv\Scripts\python.exe -m repofix.cli run --case csv_records --provider deepseek
```

使用 Docker 前，需安装并启动 Docker，准备好 `python:3.12-slim` 镜像。以下检查不会自动下载镜像：

```powershell
.\.venv\Scripts\python.exe -m repofix.cli runner-check
.\.venv\Scripts\python.exe -m repofix.cli run --case csv_records --provider replay --runner docker
```

暂停后，根据命令返回的运行 ID 恢复：

```powershell
.\.venv\Scripts\python.exe -m repofix.cli run --case csv_records --pause-after-turns 4
.\.venv\Scripts\python.exe -m repofix.cli resume <run_id>
```

每次运行的代码副本、检查输出、修改差异和摘要保存在 `work/runs/<run_id>/`。工程检查命令为 `./scripts/check.ps1`，依赖快照见 `requirements-dev.lock`。

</details>

## 文档导航

- **完整文档索引**：[docs/README.md](docs/README.md)（按阅读顺序排列的架构、协议与验证说明）
- **了解设计与演示**：[系统架构](docs/ARCHITECTURE.md) · [演示与常见问题](docs/DEMO.md)
- **查看试验方法与结果**：[自编任务试验](docs/EVALUATION_V02.md) · [开源缺陷任务](docs/UPSTREAM_TASKS.md) · [三组 Docker 对照](docs/PROSPECTIVE_COMPARISON.md) · [评测方法](docs/EVALUATION.md)
- **深入实现**：[框架源码学习指南](docs/LangChain与LangGraph源码学习指南.md) · [分层测试反馈](docs/FEEDBACK_V03.md) · [停止策略](docs/STOPPING_V04.md) · [Docker 验证](docs/DOCKER_VALIDATION.md)
- **发布说明**：[公开仓库范围](docs/PUBLICATION.md)
