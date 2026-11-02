# v0.4：原始测试通过后停止调用

2026-10-28。针对此前分层反馈成本较高、自增断言冲突后继续修改的轨迹，新增可选协议 `layered_stop_v1`。它在原始测试通过后冻结当前补丁，省去后续模型总结或继续修改的调用；原始测试、自增测试和独立评分仍共同决定最终状态。

默认协议继续为 `layered_v1`，历史实验及冻结文件保持原字节。新协议通过 CLI 或 API 显式选择；网页创建任务仍使用默认协议，可以查看 CLI 新建运行的停止事件和评分。

## 规则

只有 feedback 策略下的实际 `run_tests` 返回原始测试通过、至少执行一项原始测试、没有基础设施错误，并且已有源码变更，才触发新停止条件。

| 情况 | 停止原因 | 后续处理 |
| --- | --- | --- |
| 原始测试通过，自增测试全部通过或不存在 | `trusted_tests_passed` | 取消本批剩余工具，重新测试并独立评分 |
| 原始测试通过，自增断言失败 | `generated_test_conflict` | 保留断言和源码，取消剩余工具，重新测试并独立评分 |
| 原始测试失败 | 不触发新停止条件 | 继续接收执行反馈，受原有预算和重复停止约束 |
| 超时、容器清理未确认等基础设施错误 | 不触发新停止条件 | 保留错误，不作为原始测试通过处理 |

停止原因不是修复结论。最终所有测试通过且有源码改动才为 `verified`；仅自增测试未解决、原始及独立测试通过时为 `needs_review`；独立测试失败为 `failed`。独立断言与失败信息不发回模型，也不据此继续同一次修复。

停止决定先持久化，再取消剩余调用并评分。评分中断后恢复直接重做评分，在创建 provider 前处理已保存的停止决定；已取消的工具不再执行。原有 `single_patch` 仍在首批源码修改后评分，不启用新的反馈停止条件。

取舍：首次原始测试通过后，模型不再补充边界测试或做额外修正，可能更早结束于 `failed` 或 `needs_review`。新协议是否能降低真实 token 成本、是否改变通过情况，需要新冻结的真实模型对照判断，当前没有这样的效果证据。

## 使用

```powershell
cd D:\User\AI\repofix
.\.venv\Scripts\python.exe -m repofix.cli run --case csv_records --provider replay --feedback-policy layered_stop_v1
```

API 创建请求可增加 `"feedback_policy": "layered_stop_v1"`；省略该字段时仍用 `layered_v1`。CLI `run`、`evaluate` 和 `experiment create` 均接受新协议，协议随运行保存，报告按反馈协议分组。新建重复实验示例：

```powershell
.\.venv\Scripts\python.exe -m repofix.cli experiment create --provider replay --cases csv_records --strategies feedback --repeats 2 --feedback-policy layered_stop_v1
```

上述命令不调用模型。真实模型使用现有 `--provider deepseek`，应另外建立冻结协议；当前源码变更后不能恢复旧实验的生成过程。

## 实际验证

完整 **107 项工程测试通过**，包含新增协议、原有任务、HTTP API、工具权限、冻结协议绑定、暂停恢复、同批取消及评分中断恢复。记录：[JUnit](../reports/engineering-stopping-20261028.xml)。Ruff 检查、格式、JavaScript 语法及 25 个已安装包兼容性检查通过。

实际 Docker 对照使用同一个已暴露的滑动平均开发任务和固定脚本，共四种轨迹 × 两种协议。运行前冻结源码、脚本、任务、实际镜像和预算，八项预期行为全部符合；**38 个不同测试容器均确认清理**，122 个导出证据文件与报告哈希核对通过。以下是脚本 provider 的调用次数，不是真实模型调用或 token 数：

| 固定轨迹 | 旧 `layered_v1` | 新 `layered_stop_v1` | 核验要点 |
| --- | --- | --- | --- |
| 正常回放 | 6 次，verified | 5 次，verified | 跳过最终总结调用 |
| 错误自增断言 | 5 次，needs_review | 3 次，needs_review | 断言原样保留，及时交接 |
| 公开通过、独立失败 | 3 次，failed | 2 次，failed | 可见通过不替代独立评分 |
| 同批测试后再次改坏源码 | 3 次，failed | 2 次，verified | 测试后的源码修改被取消 |

最后一行是专门构造的取消控制场景，不能用作修复率提升的证据。四条轨迹也不是四个独立缺陷。所有真实模型用量、修复率提升和 token 节约结论均未新增；报告中 `real_model_token_savings` 保持 null。

- [实际 Docker 验证](../reports/stopping-validation-20261028.json)
- [运行前冻结协议](../reports/stopping-validation-20261028-protocol.json)
- [八次运行明细](../reports/stopping-validation-20261028-runs.json)
- [证据清单](../reports/evidence/stopping-validation-20261028/MANIFEST.json)
- [最终本地核验及源码归档](../reports/local-validation-stopping-20261028.json)

复现需本机 Docker 就绪；脚本不拉取镜像、不回退本地，不调用模型。使用新报告名，已有协议、报告与证据目录不覆盖：

```powershell
.\.venv\Scripts\python.exe -X utf8 -m scripts.verify_stopping --out reports/stopping-validation-new.json
.\.venv\Scripts\python.exe -X utf8 -m scripts.verify_evidence --manifest reports/evidence/stopping-validation-new/MANIFEST.json --report reports/stopping-validation-new-runs.json
```

此前 18 次真实模型三组对照及其 265 份证据重新校验通过，旧结果保持原样。下一轮应在新协议下单独比较实际调用成本、`verified` / `needs_review` / `failed` 分布，任务来源和人工审核边界另行记录。
