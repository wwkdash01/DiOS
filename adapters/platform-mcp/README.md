# DiOS Platform MCP

独立的运行时适配器，默认只读，使用官方 MCP SDK 和 DiOS TaskClient，支持 Streamable HTTP 和受信宿主启动的 stdio。安装与测试在仓库根目录执行，使用独立 Python 3.11+ 环境。

```sh
python -m pip install ./sdk/python ./adapters/platform-mcp
python -m unittest discover -s adapters/platform-mcp/tests -v
dios-platform-mcp --config /run/private/bindings.json --port 13189
```

默认只监听回环地址的 /mcp。每个客户端在 Authorization Bearer 中携带本服务专用随机凭据。stdio 模式改用 `--stdio-token-file /run/private/client`。使用受保护的绝对路径，凭据文件权限 0600。配置示例默认停用。

```json
{
  "version": 1,
  "audience": "dios-platform",
  "upstream_url": "https://runtime.example.invalid",
  "bindings": [{
    "enabled": false,
    "expires_at": 0,
    "token_sha256": "<sha256 of incoming bearer>",
    "upstream_token_file": "/run/private/principal",
    "upstream_token_sha256": "<sha256 of exact file bytes>",
    "principal": {
      "issuer": "example",
      "audience": "dios-runtime",
      "scope": "example",
      "id": "reader",
      "actor": "service",
      "subject": "member",
      "revision": 1
    }
  }]
}
```

每个身份用独立绑定，expires_at 为 Unix 秒。原子替换映射完成轮换、停用和撤销。下游固定使用专用 principal，禁止管理员凭据。不得复用入站凭据，日志禁止记录认证头、请求正文和工具结果。远端入口需受控 TLS 代理及固定上游 Host。禁止浏览器直连。

启用目标 Agent 配置、就绪检查或 Task 取消时，先按[受限控制说明](../../docs/design/agent-targets.md)设置主体与工具授权。已有绑定保持只读。

默认工具及输入见 [tools/list 实录](../../docs/design/evidence/platform-mcp/tools.json)，[result.schema.json](result.schema.json) 校验完整工具回执。成功读取 structuredContent 或解码 content[0].text，失败检查 isError 和 JSON 文本中的 error、可选 status。access 为 restricted 表示权限不足。授权页的 next_cursor 需按原运行、原区段传回 cursor。旧游标失效时重新从首页查。

[设计与限制](../../docs/design/platform-mcp.md) · [集成验证](../../docs/design/evidence/platform-mcp/README.md)

可选的[独立工具审批](../../docs/design/independent-tool-decisions.md)需要单独加入 controls 并配置审批人映射和验签公钥。未配置时仍隐藏并拒绝这两项工具。签名私钥只留在已认证真人操作的业务应用后端。

查询[已准入镜像及可见部署事实](../../docs/design/approved-images.md)时，在获权绑定的 controls 增加 dios_list_approved_images。[全量发现样例](../../docs/design/evidence/approved-images/tools.json)包含所有可选工具，实际权限按会话过滤。镜像成功结果的业务字段见 [approved-images.schema.json](approved-images.schema.json)。

需要查询[授权执行时序](../../docs/design/run-traces.md)时，在指定主体绑定的 controls 显式加入 dios_get_run_trace。输入仅含 run_id。复用 run.read 和 tool.read，默认发现不变。未知模型时间不作推断。见[授权与撤销回执](../../docs/design/evidence/run-traces/task-mcp.json)。
