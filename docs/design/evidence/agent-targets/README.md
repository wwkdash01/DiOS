# 目标配置与 Task 取消验证

2026-12-15，基线 664d77c 及 Service Profile 候选，macOS arm64，Python 3.12.14、MCP 1.30.0、HTTPX 0.28.1。[接口设计与配置](../../agent-targets.md) · [测试日志](test.txt) · [工具发现](tools.json) · [回执实录](calls.jsonl)。

在独立环境从仓库根执行

```sh
python -m pip install -r backend/requirements.txt ./sdk/python ./adapters/platform-mcp
PYTHONPATH=backend:backend/tests:adapters/platform-mcp/tests python -m unittest test_agent_targets test_platform control_integration runtime_integration -v
(cd docs/design/evidence/agent-targets && shasum -a 256 -c sha256.txt)
```

六项目标测试、五项适配器测试、两项集成均通过。两组集成通过真实 McpHttpTransport、适配器、Runtime 路由、临时 SQLite 和测试主体。回执实录前 18 条验证控制入口，后 10 条复验原读取权限。时间与运行标识随执行变化。日志保留现有 Authlib 依赖弃用告警，去除了本机路径。

- controls 未显式启用时拒绝。主体 B 无目标，A 仅可配置 target。前台、凭据字段、错误摘要、管理员、其他主体、旧版本、并发覆盖、运行中实例及活动调用均被拒绝。提交前移除授权回滚原值。原有凭据、工作区变化和 Skill 文件变更不得继续写。成功后重新查看为 configured，未启动服务。
- B 无权限以及只有 run.read 时取消均为 404。A 旧版本 409。正确版本取消排队任务后回查为 cancelled。另一个任务在真实运行存储领取后发起取消，结果为 executing 且 cancel_requested 为真。

实例观测、健康检查及执行器使用替身，未访问生产、真实镜像或外部网络。未证明已领取任务的远端终止、真实部署切换或 Linux 发布条件。
