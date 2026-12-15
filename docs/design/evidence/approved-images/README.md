# 镜像查询验证

2026-12-15，macOS arm64，Python 3.12.14，MCP 1.30.0，HTTPX 0.28.1，SQLite 临时库。基线 b311d2a 加同批镜像准入候选。见[约束与解释](../../approved-images.md)、[测试回执](test.txt)、[公开阶段记录](observations.jsonl)和[全量发现](tools.json)。

在独立环境从仓库根运行

```sh
python -m pip install -r backend/requirements.txt ./sdk/python ./adapters/platform-mcp
PYTHONPATH=backend:backend/tests:adapters/platform-mcp/tests python -m unittest -v test_platform runtime_integration control_integration approval_integration test_images image_integration
python adapters/platform-mcp/tests/test_images.py > /tmp/approved-images-tools.json
```

14 项通过。日志去除本机依赖目录，保留 Authlib 提示。标准客户端加载所有可选工具得到 13 项，未配置时仍为 6 项。测试用全量发现绑定未持有审批证明，发现工具不授予执行权限。

- 真实回环 Streamable HTTP 经适配器访问原 Runtime、Principal 权限和准入账本。使用签名探测夹具模拟通过记录。未启动、运行中、移除 run.read 或撤销准入均返回空列表。通过项只读时不可见部署，增加 run.submit 后无绑定时明确提示。回执经通用和业务 Schema 校验。
- 合成 HTTP 目录覆盖匹配、指向其他修订、摘要不符、分页和返回页变化。伪造地址、管理动作、越界条数、越权目标和错误状态均拒绝。遇到页变化应重新查询，不使用旧值证明切换。
- 未运行实际候选镜像、生产审批、真实模型或浏览器。探测夹具中的合成结果不能作为任何镜像的准入依据。
