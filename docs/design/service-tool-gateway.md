# DS-Service-Tools v1 托管服务的单轮工具授权

2026-12-15 草案，基线 d47b7df 加同批 Service 单轮身份接口。需求为共享 Service 内的工具隔离、撤权与审计，外部 Issue 待登记。平台维护人、消费方和独立安全评审待认领。依赖 [ADR 0014](../adr/0014-managed-service-turn-identity.md)、[ADR 0007](../adr/0007-workload-authorization-and-e2ag-enforcement.md) 与 [ADR 0011](../adr/0011-capability-only-platform-boundary.md)。尚未接受为交付配置。

## 场景及责任

同一进程可同时处理多位用户的请求。模型只选择工具名和业务参数。受信宿主为每轮提供不透明短时凭据，受众、用户、Agent、目标地址和下游授权均由服务端确定。镜像配置统一入口，禁止把运行时用户凭据放进消息、环境共享状态或工具参数。

```text
应用 → 逐轮签名身份校验 → Service Run 与活动调用
                                  ↓ 本轮 Bearer
镜像内 MCP 客户端 → /v1/service-tools/mcp
                  → resolve_grant → 登记与权限交集
                  → 独立下游凭据 → 初始化 → 重查
                  → 写入派发记录 → 再核验 → MCP tools/call
                  → 校验回执及当前授权 → 更新审计 → 结果
```

采用官方 MCP Python SDK 1.30.0 的无状态 Streamable HTTP 和[既有工具授权决策](../../backend/app/services/e2ag.py)。[原 Task 网关](../../backend/app/services/e2ag_tool_gateway.py)中的方法检查及 [McpHttpTransport](../../backend/app/runtime/mcp_tool_transport.py) 可以复用。Worker 的 Attempt、会话租约与回执存储依赖持久任务身份。共享 Service 沿用 ManagedServiceCall 作为追踪锚点，在平台数据库中保存独立审计。无新控制服务。遵循 [MCP 安全建议](https://modelcontextprotocol.io/specification/2025-06-18/basic/security_best_practices)的独立凭据边界。

## 部署和权限映射

未设置 DIOS_SERVICE_TOOLS_FILE 时不挂载路由。启用时先按[身份定义](../../backend/app/services/service_runs/identity.py)设置 DIOS_SERVICE_POLICY_FILE，把应用下的 agents[agent_id][sub] 配置为受众到 grant_ref 的映射。另设 DIOS_SERVICE_TOOLS_FILE 为受保护的服务端 JSON 文件绝对路径。配置示意如下，占位符需替换，未填摘要不能启动。

```json
{
  "version": 1,
  "allowed_hosts": ["127.0.0.1:*"],
  "catalog_file": "/run/private/catalog.json",
  "resources": {
    "lookup": {"audience":"provider","description":"Read authorized items","permission":"<permission digest>"}
  },
  "applications": {"demo":["<permission digest>"]},
  "agents": {"front":["<permission digest>"]},
  "bindings": {
    "ref-a": {
      "app_id":"demo","iss":"https://example.invalid","sub":"a","agent_id":"front",
      "audience":"provider","token_file":"/run/private/provider-a",
      "token_sha256":"<sha256 of stripped ASCII bearer>","allow":["<permission digest>"]
    }
  }
}
```

1. 受信管理员审核工具描述和封闭 input_schema、完整 result_schema、地址及读写分类。使用 [FileToolCatalog](../../backend/app/runtime/tool_catalog.py) 原版 version 1 文件，tools 的键与 name 相同。transport 为 mcp-http，url 为固定 HTTPS 或开发回环 HTTP。禁止动态发现后直接启用。approval_required 必须为 false。需要独立审批、外部策略评估或 Worker 专用 credential_ref 的工具暂不接入。
2. 参照[可运行测试的配置构造](../../backend/tests/test_service_tool_gateway.py)，用 app.runtime.store.digest 计算实现摘要，输入为登记中除 enabled 与 permission 外的字段。permission 包括 action、resource_kind、resource_id、resource_version、constraint_revision。分别取 tool.read 或 tool.invoke、mcp_tool、provider/lookup、实现摘要、受控策略版本。严格限定 tool.read 只用于已核实无副作用的查询。再对整个 permission 计算摘要，固定在资源、应用、Agent 及用户绑定四处。任一层未授予该具体版本即不可用。
3. 根据实际身份为各受众签发独立 MCP 凭据，在下游服务映射到对应个人权限。凭据文件用绝对路径、只读挂载、0600 权限，禁止跨绑定复用。每次请求重读映射并检查摘要。原子替换配置撤权或轮换。Host 变更需重启。外部部署需认证服务网络和 TLS，禁止代理记录认证头、正文和响应。
4. 使用现有后端启动方式，镜像通过固定 URL 访问 /v1/service-tools/mcp，每个请求携带本轮 Authorization Bearer。上游初始化、通知和调用沿用协议 2025-06-18。tools/list 仅列当前交集，tools/call 按本轮重新验证，工具发现结果无法充当授权。未授权工具名、伪造字段不进入下游。HTTP 401 为无效授权，503 为身份服务不可用。工具级拒绝使用 isError 和 JSON 文本 error。

## 一致性、监测与恢复

客户端单次请求上限 64 KiB，下游原传输单次回执上限 1 MiB。授权检查覆盖初始化前后、派发、等待和响应返回前。等待回执期间约每 0.5 秒发起一次复核，实际撤权时间受数据库、运行实例观测和网络延迟影响。客户端取消或授权失效时取消本地等待，不能确认已发出的远端动作停止。主机停机后访问凭据随活动调用和实例锁失效。

启用路由后通过原 init_db 创建 service_tool_events 新表。按 scope、call_id 和 run_id 关联 service_runs，后者保存对应应用、Agent、操作者和线程。事件 id 同时作为下游请求 id。事件包含目标、工具、时间、登记摘要、请求与回执摘要及 E2AG 审计链。未识别工具只记录 unlisted。未知凭据无法绑定可信轮次，只记录拒绝状态。审计数据按平台业务审计权限控制和保留，不保存令牌、请求正文或回执原文。

每个写请求先将 scope、call_id、工具名与规范化参数的摘要写入唯一约束。并发重复请求只允许一次派发，其余返回 WRITE_ALREADY_CLAIMED。查询可以重复。跨轮依赖原业务接口的幂等键。工具成功、远端失败、授权拒绝分别记录 succeeded、failed、denied。派发前落库 result_unknown，只有校验回执与授权后才推进结果。进程中断、超时、无效回执及派发中撤权均保守保留未知。按下游业务键和原轮记录核实，禁止自动重发或仅删除占位。撤权与外部写入之间不存在分布式原子提交。排空服务，撤销绑定并移除配置重启即可回退，保留已产生数据。

## 兼容与验收

对原 Console、CLI、Worker 和 Task 网关接口无变更。启用模块要求服务端与受控镜像配合逐轮身份。采用独立受众与审批失败关闭，原工具如未满足输入和结果约束需要单独审核。官方 SDK 采用 MIT 许可，随后端依赖管理。更新时重跑[隔离测试与审计验证](evidence/service-tool-gateway/README.md)。高并发数据库容量、跨主机撤权、独立审批和生产部署评审待完成。

用户委托型资源、连接回调、页面跟随及验证见[外部应用接入与 Service 工具授权](service-connections.md)。
