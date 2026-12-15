# 评审记录 · 单次执行诊断

提议，2026-12-15。基础代码 7c95eaa 加本批诊断改动。关联[设计与权限矩阵](run-traces.md)、[单轮复跑](../../integrations/run-traces/README.md)。架构、安全、执行、工具、产品及交付评审人待认领。

## 证据

- [Linux/amd64 模板复验](evidence/run-traces/template-linux-amd64.json)使用 DiAgent 0a24a81 的同一组源文件，复用本机受信依赖层，安装 SDK 0.1.24。沿用[隔离验收流程](review-image-admission.md)，真实 Docker Worker 与固定模型、MCP 替身跑完 dual-mode-v2。对同一镜像的 16 项检查通过，签名报告经控制面重算得到 passed v3。单次超时在 61,335 ms 记录结果未知，110,051 ms 后仍未误记交付，派发数为 1。该批保留默认追踪配置。模板两种架构的证据分别绑定各自摘要。

- [本机 Service 回执](evidence/run-traces/service.json) 采用 macOS arm64、Python 3.12、独立 Docker Desktop 桥、临时 SQLite 和真实模板。镜像与受信夹具摘要见回执。冷启动获准 8.719 ms，就绪检查与启动 1497.449 ms，客户端首段 1616.014 ms、整轮 1696.662 ms。跨用户返回 404。该镜像只作隔离测试，准入需按精确摘要另验。
- [分段 OTEL 校准](evidence/run-traces/template-calibration.jsonl) 在同一候选镜像的独立禁网容器挂载只读 SDK 测试依赖及模板测试，使用上一轮脱敏 trace_id 和 upstream_span_id 代替固定测试父标识，检查模板两种模型格式和正常、异常、拒绝、取消路径的 10 行摘要。仅校准父标识与阶段关系。未安装生产链路收集器，不能把这批记录当成同一真实请求的子跨度。
- [Task MCP 回执](evidence/run-traces/task-mcp.json) 使用真实回环 Runtime 和 MCP、临时主体目录、SQLite、Worker 与合成执行适配器。跨用户授权前 404，单独授予 run.read 后可见有据阶段，不返回工具详情或原始结果，撤销后再查 404。
- Service 权限反例及 MCP 审计投影另用本地模拟流与独立审计夹具验证，不能据此宣称真实生产工具或模型已联通。

## 回归

从仓库根目录使用 Python 3.12 与相应后端和平台 MCP 测试依赖。DIOS_TEST_POSTGRES_URL 指向独立临时库。下列后端 94 项、平台 MCP 13 项通过，包含 PostgreSQL 16.16 原有诊断回归。新读模型使用 SQLite 验证。独立 PostgreSQL 已回收。

```sh
export PYTHONPATH="$PWD/backend:$PWD/backend/tests:$PWD/sdk/python/src:$PWD/adapters/platform-mcp/src:$PWD/adapters/platform-mcp/tests"
python -m unittest test_run_traces test_runtime_diagnostics test_service_runs test_runtime_task_console test_runtime_principals test_service_tool_gateway test_runtime_tool_invocations test_service_profiles test_image_admission
python -m unittest test_platform test_images test_traces trace_integration runtime_integration image_integration
python adapters/platform-mcp/tests/trace_integration.py
```

覆盖原授权范围、对象撤权、重放、跨用户及跨 scope、伪造上游追踪头、未插桩、取消后诊断、工具审批与回执分层、旧数据、时钟异常、截断及默认发现。HTTP 响应不含提示词、会话内容、参数、结果、凭据或原始审计链。单次授权标识不得用于持续指标。

## 待验

真实 IdP 和跨主机 Collector、完整生产工具链、留存合规、独立安全签核及正式业务验收单列。生产发布与容量承诺均不在本次工程证据内。
