# 共享 Service 的多提供方访问验证

2026-12-15，基线 8a3d479。沿用已有 [Service 工具网关](../../backend/app/services/service_tool_gateway/gateway.py)、授权指纹、持久审计和 Streamable HTTP 客户端。新增[独立授权用例](../../backend/tests/test_service_provider_boundaries.py)验证一个前台同时访问业务和派工两类工具。两处下游都由测试传输记录请求，授权、工具发现、参数校验、逐轮凭证和网关审计走原代码。测试在发给下游时结束，业务是否落库须由相应提供方核实。

| 调用人 | 业务草稿 | 平台派工 | 可读查询 |
|---|---|---|---|
| A | 允许，业务 A 凭据 | 允许，平台 A 凭据 | 可发现 |
| B | 允许，业务 B 凭据 | 拒绝 | 可发现 |
| C | 未挂业务提供方，拒绝 | 允许，平台 C 凭据 | 可发现 |

- 三人共享一个 Agent 名称，每人拥有独立的有效轮次。先检查各自发现的工具，再分别请求草稿和派工。六次请求共四次抵达下游，按顺序核对调用人与接收方。拒绝路径不产生替代派发。
- 将 A 的业务凭据绑定到另一个主体后，业务写入被拒绝，平台查询仍用 A 的平台凭据。核验审计哈希链，凭据和测试正文不得出现在审计记录。
- 在已安装后端、SDK、AG-UI 和 MCP 测试依赖的环境从仓库根执行。测试使用独立 SQLite、临时策略和两套合成目录，不接企业身份源。

```sh
PYTHONPATH=backend:backend/tests:sdk/python/src python -m unittest -v test_service_provider_boundaries test_service_tool_gateway
```

[本次执行记录](evidence/service-providers/tests.txt)含两个新增用例和八个原网关回归，全部通过。更换用户权限、切换提供方或停用某个工具时，受影响的主体重新按现有策略判定。实际外部对象的访问范围依赖提供方自己的权限验证。
