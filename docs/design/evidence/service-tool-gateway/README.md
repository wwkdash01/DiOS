# Service 工具网关验证

2026-12-15，DiOS d47b7df 和同批 Service 授权实现。macOS arm64，Python 3.12.14、MCP 1.30.0、HTTPX 0.28.1，独立临时 SQLite。[设计与部署](../../service-tool-gateway.md) · [七项结果](test.txt) · [逐次审计](events.jsonl)。

在已安装 backend/requirements.txt 及仓内 SDK 的后端测试环境，从仓库根运行

```sh
PYTHONPATH=backend:backend/tests python -m unittest test_service_tool_gateway -v
PYTHONPATH=backend:backend/tests python -m unittest test_service_runs test_service_tool_gateway -v
(cd docs/design/evidence/service-tool-gateway && shasum -a 256 -c sha256.txt)
```

官方 ClientSession 经 Streamable HTTP 进入 ASGI，访问真实服务授权表、活动调用与进程锁。测试替身提供运行实例观测和下游通道，允许精确控制回执损坏、延迟和取消。每个用例重新初始化。审计样例按事件 id 保留该次运行的最终链，合计 28 笔，11 笔成功、14 笔拒绝、3 笔结果未知。事件标识和时间会变化。

- 身份 A 可查可写，B 只可查，C 的列表为空。调用实际使用各自专用下游凭据。跨身份、改地址、轮换后摘要失配和初始化中撤权均未发送业务调用。即使四层明确授权，要求审批的工具也不派发。
- 并发相同写意图只发送一次。无效回执保留结果未知，重放不再发送。暂停 A 的活动调用时取消本地等待，B 可独立查询成功。直接取消后原动作仍待查证。过期和未知令牌拒绝，未配置网关时路由不变。
- 与 Service 测试组合运行共 19 例通过。该记录不证明外部系统的幂等性、真实镜像停止、生产负载或 Linux 发布准入。结果未知时应回查目标系统后再决定恢复措施。
