# 独立审批验证

2026-12-15，基线 cc08e8c，macOS arm64，Python 3.12.14、cryptography 51.0.1、MCP 1.30.0、HTTPX 0.28.1。参见[设计与真人确认接入](../../independent-tool-decisions.md)、[输入 Schema](tools.json)、[脱敏调用](calls.jsonl)、[原测试结果](test.txt)。

在独立环境从仓库根运行

```sh
python -m pip install -r backend/requirements.txt ./sdk/python ./adapters/platform-mcp
PYTHONPATH=backend:backend/tests:adapters/platform-mcp/tests python -m unittest -v test_platform runtime_integration control_integration approval_integration test_agent_targets
```

16 项通过，含 3 项新增审批集成测试。日志移除本机依赖路径，保留弃用提示。回环 Streamable HTTP 到真实 Runtime 路由、Principal、对象授权、FileApprovers、ToolInvocations 和 SQLite 账本。使用测试身份和工具夹具，测试进程模拟业务应用签名，工具上游为计次替身。没有实际外部派发，未验证生产应用的真人登录、密钥托管、共享挂载或真实模型。

- 未签名、改签、错误调用、错误主体、过期均拒绝。增加 decision 请求字段被闭合输入 Schema 拒绝。撤去 tool.approve 返回 404。独立凭据对应另一主体返回 403，发起者自批拒绝。拒绝后回查仍为 pending。
- 真人决定模拟为允许和拒绝各一组。每组从版本 1 同时提交两次，只有一次有效，另一请求版本冲突。再次提交仍冲突，原平台回查为版本 2 的 approved 或 denied，实际工具调用计数为零。重复发布同一版本不覆盖原证明。
- 应用遇到上游响应不确定时先调用只读工具核对，不据传输失败补批。重新授权需要当前本人、当前版本和新鲜证明。现有未配置审批的客户端保持原行为。
