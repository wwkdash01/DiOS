# 评审记录 · 独立镜像验收

提议，2026-12-15。基线 cc08e8c 加本批执行模块改动。[设计](image-admission.md)、[ADR](../adr/0015-dual-mode-image-admission.md)、[复跑步骤](../../integrations/image-admission/README.md)。产品、架构、安全、测试、运维及发布评审人待认领。

## 当前验收依据

采用 [#34 工具授权设计](tool-authorization-34.md#L47-L51) 在 ec93881b 的语义。完成一次受控超时测试，须能证明未再次派发、未错误交付，迟到后仍需对账。110 秒仅为延迟负载。正常工具调用的成功由 T01 单独核验，人工补充输入后换实例接续由 T02 核验。

dual-mode-v2 的 contract_digest 为 `cb9e8c2dde05a02c0a6583f02ff265300911c1e2829e5bbd658cdfc52af80c84`。控制面与验收机须一同更新。[已废弃批次](evidence/image-admission/historical/README.md) 仅保留来源，不能参与审批。旧签名在新验证器下失效，原先已回交的记录变为可重测。使用原版本的在途任务需等待租期结束后整组重测。

## 本次运行

[Linux 签名回执](evidence/image-admission/linux.json) 使用 Python 3.12、本机 Docker、linux/amd64 镜像、真实 Worker 和固定场景替身。为访问被测 Service，将隔离运行器额外接入本轮内部桥，业务逻辑保持原样。rehearse.py 从排队、机器领取、执行至 ES256 回交与控制面重算全部完成。16/16 通过，账本版本 3，演练环境的有效获准列表仅含本次登记项，没有执行激活。

T01 有效会话一次、正确工具请求一次、结果产物与退出 0 一致。T02 同轮换实例接续，回复与查询各一次。T03 在 61,514 ms 观察到原生 Worker 退出 143、结果未知和部分回执绑定。工具在 110,050 ms 完成。复查同一调用仍为 result_unknown，派发一次，工具端前后均只收到一次调用，未产出成功结果，仍需对账。T03 通过表示平台正确处理超时，不能据此认定业务工具已完成或可安全重发。

[Desktop 回执](evidence/image-admission/desktop.json) 使用 Python 3.12、macOS arm64 宿主和 Docker Desktop 的 linux/arm64 镜像。rehearse.py 加 --desktop-relay，真实 HTTP 领取与 ES256 签名上报。12 项通过，C04、T01、T02、T03 缺少 Linux 原生 Worker 证据。T03 调度层诊断在 60,048 ms 观察到 result_unknown，工具在 110,009 ms 完成。前后各见同一条调用，审计派发一次，迟到后仍要求对账。控制面版本 3 记录 inconclusive，获准项 0。

各批独立执行，不跨镜像、宿主或运行批次合并。使用独立 SQLite、临时凭据、受控模型和场景工具替身。公开报告只含签名摘要及脱敏事实，无法用作签名输入。

### 时限核对

- [Worker](../../backend/app/runtime/worker.py) 默认执行上限 300 秒，本场景为 160 秒。租约、撤权和执行预算独立生效。
- [工具配置和通道](../../backend/app/runtime/worker_tool_channel.py) 的 external_input.timeout_seconds 只约束输入等待。单次通道处理上限为 100 秒。 [Python SDK](../../sdk/python/src/dios_sdk/tools.py) 建连 15 秒、单次请求 95 秒、完整 call 默认 600 秒。SDK 默认值不代表第三方客户端实值。
- [MCP 传输](../../backend/app/runtime/mcp_tool_transport.py) 初始化和 HTTP 超时参数各 30 秒。[实际派发](../../backend/app/runtime/tool_invocations.py) 在事务内写入 60 秒派发期限，单次调用外层另有 60 秒超时。受控工具每 10 秒发 SSE 注释隔离读空闲，110 秒时完成。注释不提供业务结果，不刷新派发总限。保留全部默认时限。

## 自动化测试

按接入手册安装依赖，在后端 tests 及 backend 加入 PYTHONPATH 的环境执行。

```sh
PYTHONPATH="$PWD/backend:$PWD/backend/tests" python -m unittest -v test_image_admission test_runtime_deployments test_deployment_console test_package_admission test_technical_releases test_runtime_task_console
```

本地 45 项全通过。设置 DIOS_TEST_POSTGRES_URL 指向独立的 PostgreSQL 16.16 临时库后，包含四项 PostgreSQL 部署回归。测试容器仅绑定回环临时端口，结束后已回收。新准入场景在 SQLite 上验证。覆盖旧未纳管部署、受控版本校验、运维和机器权限、错误签名、缺项、错批、重复回交、并发重测、证据和领取超时、错误答案、假装调用、虚假耗时、超时后补报成功、部分回执错绑、晚到重发、旧套件重放、通用账本脱敏、密钥轮换、配置消失、审批和切换前吊销。通过路径用合成签名及模拟时钟验证控制逻辑，未据此宣称候选通过。

## 待决与发布阻断

原始构建与供应链证明、专用签发机隔离和密钥管理、生产部署权限、回滚演练、真实人工审批及业务验收分别核验。技术账本只有当前运维角色和机器角色标识，人员归属需结合部署侧审计核实。生产交付前独立复核信任边界、受控 profile 纳管范围与恢复策略。此记录不授权发布或变更子模块指针。
