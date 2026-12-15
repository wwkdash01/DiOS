# 运行查询 MCP 验证

2026-12-15，基线 bd9a4ed，macOS arm64，Python 3.12.14，MCP 1.30.0，HTTPX 0.28.1，仓内 SDK 项目版本 0.1.23。[设计](../../platform-mcp.md) · [安装](../../../../adapters/platform-mcp/README.md)。独立测试环境在仓库根目录执行

```sh
python -m pip install ./sdk/python ./adapters/platform-mcp
python -m unittest discover -s adapters/platform-mcp/tests -v
python -m pip install -r backend/requirements.txt
PYTHONPATH=backend:backend/tests python adapters/platform-mcp/tests/runtime_integration.py
(cd docs/design/evidence/platform-mcp && shasum -a 256 -c sha256.txt)
```

[四组测试](test.txt)使用官方 ClientSession、MCP ASGI 服务、真实 TaskClient 和回环 HTTP 模拟 Runtime。核对[六项工具](tools.json)和[十九次调用](calls.jsonl)，包括非空部署与回执、分页、错误游标、敏感字段剔除、身份变更、撤权、管理员拒绝和非法输入。另验证缺凭据、未知凭据及下游文件摘要变化返回 401。已去除非法扩展字段的值。

[本地集成十次调用](integration.jsonl)使用原 McpHttpTransport 经回环 HTTP 访问适配器，TaskClient 连真实 Runtime 路由。原 PrincipalTests 创建临时 SQLite、测试身份和模拟执行器。主体 a 生成一条运行。主体 b 查询目录，起初列表为空、详情 404。给该运行授予 run.read 后可读详情，工具和成果返回 restricted。增加 tool.read 与 artifact.read 后分别得到 granted 和成果描述符，撤销后再次 404。每次校验注册回执 Schema。运行 ID、时间和摘要随测试变化。

集成运行未绑定部署且没有工具调用，非空条目只在 HTTP 模拟测试覆盖。未接生产、真实镜像、前台或外部身份签发方。此记录用于模块评审，Linux 发布与安全验收待补。
