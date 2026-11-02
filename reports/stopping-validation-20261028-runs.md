# RepoFix 开发任务评测

生成时间：2026-10-28T06:10:43+00:00
代码 SHA-256：46e22e568065696f11cd510d59860ef981b534d937ca30919783300fcc702e55

任务类型：original_synthetic_development_exercises。独立评分测试不提供给模型，但不代表外部专家或公开基准验证。小样本仅展示当前执行情况。

| 供应商 | 模型 | 策略 | 反馈协议 | 尝试 | 通过 | 错误 | 已知 token |
|---|---|---|---|---:|---:|---:|---:|
| replay | scripted-stopping-validation-not-a-model | feedback | layered_stop_v1 | 4 | 2 | 0 | N/A |
| replay | scripted-stopping-validation-not-a-model | feedback | layered_v1 | 4 | 1 | 0 | N/A |

| 任务 | 策略 | 状态 | 模型轮数 | 工具次数 | run_id |
|---|---|---|---:|---:|---|
| rolling_average | feedback | verified | 6 | 6 | f54c438b73f748049dc598f3b754d04a |
| rolling_average | feedback | verified | 5 | 6 | af5e852da8db407ea65ff7996011b218 |
| rolling_average | feedback | needs_review | 3 | 3 | 609c8279728c417f9df6e99600af84a2 |
| rolling_average | feedback | needs_review | 5 | 4 | 4ab68f08cfba4d56b8ab569618cbb9a0 |
| rolling_average | feedback | failed | 3 | 2 | b46366aca4c84f46b4607e938f6049a7 |
| rolling_average | feedback | failed | 2 | 2 | 23efb5a6868b4974b79428f7c8ab4106 |
| rolling_average | feedback | verified | 2 | 2 | 2539a709f00c4bb88a4768324f6508d2 |
| rolling_average | feedback | failed | 3 | 3 | ea490435d6f44ed9b8ceee80902146b8 |

评分要求：原始可见测试失败，源码确实改变，最终可见测试与独立测试全部通过。
token 为接口返回的实际用量，缺失时不估算。回放不产生真实模型修复率。
