# 单次执行诊断与授权边界

提议，2026-12-15。补充 [#46 执行诊断](runtime-diagnostics-46.md)、[运行证据](run-evidence-46.md) 和[托管单轮身份](service-runs.md)。验收见[评审记录](review-run-traces.md)。读模型不改变租约、预算、执行时限、重试或工具决策。

## 取舍

[Dapper](https://research.google/pubs/dapper-a-large-scale-distributed-systems-tracing-infrastructure/) 用跨服务关联定位请求的分段开销。此处复用现有持久观测和调用标识，无需独立跟踪服务即可查看有限阶段。[W3C Trace Context](https://www.w3.org/TR/trace-context/) 和 [OpenTelemetry 传播](https://opentelemetry.io/docs/concepts/context-propagation/) 提供镜像侧的标准关联方式。DiOS 为 Service 使用自己创建的 CallOwner UUID 作为 trace ID，并随机生成 8 字节非零上游 span ID。仅向受控镜像注入一个 v00 traceparent。外部来路的 traceparent、tracestate、baggage 不进入内部请求。这个关联不授权访问，采样标志不证明已安装采集器。

只读 Task 视图复用原账本。Service 原有 Call 和 Turn 无法区分等待就绪、发出请求与首段，因此增加一张窄表。与回读日志、代理转发私有诊断帧或部署强制采集器相比，代价是看不到模板内部时间。未增加 AG-UI 字段、JSONL 输出或镜像探测端点。遵循 [Prometheus 指标实践](https://prometheus.io/docs/practices/instrumentation/)，单次授权查询可含运行标识，持续指标不得把用户、请求、线程、实例或会话 ID 作为标签。

## 入口

| 请求 | 权限与输出 |
| --- | --- |
| GET /api/os/runtime/runs/{run_id}/trace | 原有 run.read 和对象策略，受限 session_id 保持空值。工具区间须另有 tool.read，返回前重检身份和权限 |
| GET /api/os/runtime/service-traces?limit=20 | 已启用 Runtime Console 的运维角色，最多 50 个本 scope 的近期调用。展示 call_id、agent_id、run_id、state、started_at |
| GET /api/os/runtime/service-traces/{call_id} | 同一运维角色按 X-Call-Id 查调用、实例指纹、批准模型别名与有审计证据的工具区间 |
| POST /v1/agents/{agentId}/runs/{runId}/trace | 业务应用 Bearer 与新签 ES256 断言，action 为 trace，独立 jti，请求体仅含 threadId。校验当前应用、issuer、用户、Agent、线程、轮次、配置指纹和授权，隐藏模型别名、工具名与工具事件 ID |
| MCP dios_get_run_trace | 仅显式配置 controls 后接受 run_id。固定 Runtime 源，校验调用前后主体及当前对象权限，严格返回有限阶段，省略会话、输入、输出及全部原始证据 |

原轮令牌到期或停止后，已授权用户可以新断言检查历史；旧授权已撤、配置不一致或原范围不符时不放行。授权范围外返回 404 或原身份错误，成功读取后同一 jti 再用返回 409。普通主体不能遍历 Service 运维列表。未增加按用户、提示词或任意工作引用反查的能力。外部应用用其已授权的工作记录查 Run，再按 Run 读取；不从自由输入推导 WorkItem 归属。

## 时间和火焰图

根节点 id 为字符串 0，parent_id 为空。spans 含 id、parent_id、phase、state、source、start_ms、duration_ms 及获权标识。started_at 为 Unix 秒。偏移和持续时间使用毫秒。阶段互相重叠，不能把各项 P95 或跨度相加。未结束、没有同源时钟或时钟回拨时保留 null。unknown 和 missing 给出未测阶段与原因。列表上限 256 个节点，truncated 提示证据不完整。

- Task 按 Attempt 关联 Session 及原阶段，最多 20 次尝试。首轮 queue 为提交到首次领取。执行阶段沿用数据库接收时间，waiting_model 可能包含其他工作。治理计时来自同一进程单调时钟，没有同源起点时只返回持续时间。最多查 50 条工具调用及 250 条对应事件。MCP 时间从允许派发到本地结果观测，状态未知时仍须对账。授权与工具审批独立显示。
- Service 的 gateway 为接口进入到准入，含读入与验签。instance_wait 是获取本实例就绪锁的等待，instance_ready 包含检查、必要的启动及实例确认。upstream 从内部派发到流结束。first_event 和 first_text 从内部派发计，user_first_text 从 DiOS 接收请求计，均止于 DiOS 收到并验证事件。客户端可见时间由实际请求端另测。根持续时间包含清理。Service MCP 由同一调用、同一 scope 的网关审计链重建，最多 100 行，缺回执时不补造结束时间。
- model_ms、model_queue_ms、model_first_token_ms 没有内部采集时为空。模板自有 OTEL span、控制面阶段和模型端样本的时钟不可直接互减。单次查询不接入外部收集器，也不推断模型慢或网络慢。

## 运维

沿现有应用库 Base.metadata.create_all 创建 service_run_timings，内容为 scope、call_id、入口时间、固定数值节点、模型别名和上游 span ID。旧调用缺行显示 NOT_RECORDED。流和所有权清理后限时写入，写入异常不覆盖业务结果。恢复期间遵循原恢复门禁。Task 库无结构变更。升级前按原流程排空及备份，回退保留新表。对缺测、覆盖截断及异常时钟单独监测，不能依据缺测重发工具。归档清理须和调用审计及数据保留策略一同评审。
