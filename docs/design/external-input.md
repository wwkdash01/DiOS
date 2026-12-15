# 受控 Task 的外部输入和接续

2026-12-15，基线 56b316b，设计与[本地验证](evidence/external-input/README.md)。需求为受控执行器退出后在原 Run 接受独立输入，保留原工具事实。外部 Issue、运行平台和安全评审待登记。

## 部署与兼容

排空并备份 Runtime 数据库、产物和策略，显式运行 `cli/dios runtime --database-url "$DIOS_RUNTIME_DATABASE_URL" migrate`。独立的 runtime_external_input_schema v1 和 runtime_external_inputs 随运行库一起备份。冻结的基础表、旧 JSONL 事件与原始任务输入均未扩展。先升级控制面和 Worker，再按需启用。回滚前停发带扩展的 Profile，完成或取消等待中的任务，恢复兼容备份。旧端无此能力时不发起请求。

Runtime v1 的 contracts 接口公布 external-input 1.0。仅本地 local-docker-v1、JSONL v1、E2AG、数字非 root 用户和既有工具网关可启用。远程 Worker 和 children 组合不支持。示例片段如下。

```json
{"governance":{"mode":"e2ag"},"tool_channel":{"tools":{"lookup":"approved-search"},"external_input":{"timeout_seconds":3600}}}
```

省略 external_input 即关闭。仅求助可用空 tools。重新核定 Profile 指纹及工作策略，工具授权仍需逐项配置。只给持有原 Run 的受信业务服务 Principal 授予相应 Profile 的 run.read 与 run.reply。共享只读授权、operator、工具通道和模型都不能回复。业务服务应先独立认证真人并检查当前工作归属，operator 只能由服务端取自已验证身份。平台信任显式获权的业务服务对真人来源的证明，无法核实其站内身份系统。不得把该服务凭据交给执行器或通用代理。

## 执行器

若 describe 同时返回 `input_observe: true`，可在另一个连接发出 `{"method":"input.observe","params":{"invocation_id":"<id>"}}` 只读检查本 Run 的调用状态。返回 id、state、version、approval_state、expired 和 reason。查到 dispatched 才能确认已派发，不代表有结果。观察操作不发起调用，原 advance 的客户端断开不会覆盖已落盘的工具事实。求助接续仍需等完整工具回执。见[在途工具联验](../../integrations/dual-mode/handoff/README.md)。

[SDK 0.1.24](../../sdk/python/README.md) 保留旧方法。channel 为 ToolChannelClient，发出原 JSONL session 后调用 ready(session_id)。仅当 `await channel.request("describe",{})` 返回 external_input 为 1.0 时启用。先取 `await channel.resume_context()`。首次为空，接续时必须成功取得历史才能使用新工具或完成。历史如下。

```json
[{"role":"user","content":"Compare"},{"role":"assistant","content":"","tool_calls":[{"id":"a","name":"lookup","arguments":{"q":"sample"},"key":"lookup-1"},{"id":"b","name":"ask_user","arguments":{"question":"How many?"}}]}]
```

调用 `await channel.ask("How many?", call_id="b", history=history)`。本地输入调用名由执行器确定，不能冒用登记工具。返回 id、call_id、state=registered、expires_at 后正常退出 0，保留换行完整的 session、可选 output 和 usage，不输出 result 或 error。未证实退出时不开放答复。正常结束的 Attempt 记 completed，关闭其执行授权，保留原日志与退出回执。Run 进入 waiting_input，释放执行槽。若写入等待前 Worker 丢失，由原退出核实机制比对进程、租约、会话、输出、授权和原问题。缺少可信退出证据时保留核实状态。

历史为受信执行器提供的有界消息记录，平台可以核对工具事实，无法证明每段自然语言来自模型。每次最多一个待答，后续必须原样保留上次数组前缀。最多 128 条 user 或 assistant 消息、129 个唯一调用 ID，提问 1 到 4000 字符。历史不带结果。每个外部调用必须带实际通道 key，且已派发或返回。逐一校验本 Attempt、会话、登记摘要、参数摘要和调用账本，未审批或 prepared 报 INPUT_TOOL_NOT_DISPATCHED。只可在原授权路径继续推进并重试登记。不得另发副作用请求。

答复到达且原调用都已核实才将同 Run 排回 queued，随后重新领新 Attempt 和租约。派发在途可在进程退出后按原时限写完回执。失联或结果未知仅允许原回执核对，绝不补发。跨 Attempt 拦截相同 key 或相同工具和参数的重复请求，有意重复相同查询也将被拒绝。不同参数产生相同业务效果的情况仍需业务系统幂等。接续时对当前工具登记、授权、委托和产物重新核验。返回值形如

```json
{"version":1,"run_id":"r","question_id":"q","call_id":"b","history":[{"role":"user","content":"Compare"},{"role":"assistant","content":"","tool_calls":[{"id":"a","name":"lookup","arguments":{"q":"sample"},"key":"lookup-1"},{"id":"b","name":"ask_user","arguments":{"question":"How many?"}}]}],"results":[{"id":"a","invocation_id":"i","result":{"content":[{"type":"text","text":"12"}],"isError":false}},{"id":"b","answer":"200"}]}
```

通过 id 配回原调用。不要把结果拼入环境变量。受信运行库含快照、回复、操作人及关联信息，应按任务敏感数据限制访问、备份与保留期限。公开事件仅记录标识和摘要。旧工作完成后，历史不会自动交给其他 Run。

## 业务端与时钟

`TaskClient.pending_question(run_id)` 使用 GET /api/os/runtime/runs/{run_id}/question。返回 run_id、state、version 和 question，待答对象包含 id、call_id、text、expires_at 及独立 version。无待答时 question 为 null，包括已答仍在对账的 waiting_input。

`TaskClient.reply(run_id, question_id, answer, expected_version=1, idempotency_key=key, operator=member)` 使用 POST /api/os/runtime/runs/{run_id}/questions/{question_id}/reply。使用问题版本。回答 1 到 4000 字符，键和操作人 1 到 160 字符。成功返回实时查询字段及 receipt 的 question_id、operator 和 idempotency_key。原样重放只查回原回执，可能同时看到下一题。错题、错版本、键冲突或过期返回 409，越权 403 或 404，格式错误 422。回复不改变审批事实。接受答复仅保证持久记录，客户端应继续查 Run 和工具。

- 等待以注册时的数据库时间为起点，1 到 86400 秒，取工作授权和已绑定执行总预算的最早截止时刻。同刻到期优先，等待到期转 failed。Worker 领取扫描或查询问题可推动核实。取消进入 cancelled，撤权后禁止继续。已提交回复的原键可用于确认接收。即使撤权，旧派发的迟到回执仍可入账。
- 每次执行的单调时钟默认 300 秒，租约默认 60 秒，心跳只续租。每次领取按既有消费规则预留，原执行总预算和工作期限不重置。人工等待不占用同步请求。通道建连 15 秒、读写 95 秒，服务端处理上限 100 秒。实际工具调用 60 秒，HTTP 初始化与传输各自遵守原配置。持续片段不能续期。
- 请求含封装上限 64 KiB。单工具回执上限 1 MiB，恢复回包上限 2 MiB。按历史、历史答复、每份产物大小和额外封装余量保守检查，超量记 input.context_too_large 并结束，已收到回复也不会自动重试。授权、回执或上下文异常时停止，禁止编造缺失结果。
