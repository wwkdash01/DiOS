# DS-Agent-Targets v1 限定目标配置与 Task 取消

2026-12-15 草案，基线 664d77c 及同批 Service Profile。需求为限定本人可操作的目标 Agent 并区分服务停止和后台取消，外部 Issue 待登记。运行平台、适配器负责人及独立安全评审待认领。沿用 [ADR 0014](../adr/0014-managed-service-turn-identity.md)、[逐轮工具授权](service-tool-gateway.md)及[运行查询入口](platform-mcp.md)。

## 责任与选择

原 /api/os/agents 的更新接口使用全局管理权限，可更改凭据且无预期版本。受限客户端只通过 /api/os/runtime/agent-targets 访问已授权的目标。复用原 RuntimeRoute、service、Agent 表、部署 Profile、生命周期门禁与实例锁。明确拒绝 operator、跨主体与前台 Agent。目标只支持非前台、普通 agent 角色、已设置工作区的 Service。已有环境凭据、独立 MCP 配置或旧容器绑定时须由运维先处理。

应用签名、逐轮授权、目标权限和运行权限分别由原服务核验。应用经工具网关进入适配器，适配器使用服务端专用 principal 访问固定 Runtime 地址。工具不接收操作者、主机、令牌、环境变量、任意模型或工具定义。调用追踪沿用网关记录。禁止前台直接持有平台凭据。

## 最小配置

在已有受控服务部署上配置目标。示例中 front 是已有 DIOS_SERVICE_POLICY_FILE 登记的前台，target 是另一台已排空 Service。使用现有 [Service Profile 加载器](../../backend/app/services/service_profiles.py)在 DIOS_SERVICE_PROFILES_FILE 中为 target 固定唯一批准组合、模型 Secret 引用、Skill 摘要和工具清单。此示例不更改网关权限。

1. 在已设置后端环境变量的仓库根运行 `PYTHONPATH=backend python -c 'from app.services.service_profiles import read_profile; print(read_profile("target").digest)'` 获取目标摘要。为客户端配置单独 Runtime principal。用该主体访问 /api/os/runtime/identity，将 principal 对象与目标摘要写入受保护的服务端 DIOS_AGENT_TARGETS_FILE 绝对路径。下例中的身份必须替换为实际值。只允许读取时省略 configure。
2. 在适配器指定身份的 binding 中增加 `"controls":["dios_list_agent_targets","dios_get_agent_target","dios_configure_agent","dios_cancel_task"]`，按需删除未授权项。不设置 controls 保留原六个只读工具。按[发现结果](evidence/agent-targets/tools.json)和[原回执约束](../../adapters/platform-mcp/result.schema.json)登记工具，固定实现摘要。在前台 Profile 及网关四层策略中分别授权所需项。工具列表不赋予目标权限。
3. 配置 DIOS_AGENT_TARGETS_FILE 后启动后端。按[适配器说明](../../adapters/platform-mcp/README.md)启动 MCP 端。在本轮先查列表和目标，核对版本、目标、影响和批准组合后再提交。

```json
{
  "version": 1,
  "grants": [{
    "principal": {
      "issuer":"example","audience":"dios-runtime","scope":"example",
      "id":"reader","subject":"member","actor":"service","revision":1
    },
    "caller_agent":"front",
    "target":"target",
    "profile_digest":"<64 lowercase hex characters>",
    "configure":true
  }]
}
```

## 接口与失败语义

| MCP 工具 | Runtime 路由 | 行为与授权 |
| --- | --- | --- |
| dios_list_agent_targets | GET /agent-targets | 列出该主体明确获权的目标及配置权限 |
| dios_get_agent_target | GET /agent-targets/{agent_id} | 读取拟应用的模型、Skill、工具名和部署摘要，比较已保存配置，观测实例和健康状态 |
| dios_configure_agent | POST /agent-targets/{agent_id} | 传 agent_id、expected_version、profile_digest。只把已批准的模型和 Skill 名称保存到目标，工具由原部署清单固定 |
| dios_cancel_task | POST /runs/{run_id}/cancel | 调用 TaskClient.cancel，传 run_id 和 expected_version，需要运行可见及 run.cancel |

以上路由均以 /api/os/runtime 为前缀。目标版本由 Agent 身份、创建时间、工作区、模型、Skill 和批准摘要计算。写入前核对版本、当前授权、部署摘要与排空状态。在实例锁内按旧字段条件更新，提交前复查 Profile 与授权。活动或结果未知的调用、非终止实例、旧版本和变更中的资源都拒绝。无热切换、不启动也不停止实例，不写入密钥、网关地址或 MCP 服务 ID。configured 说明持久字段匹配，healthy 只表示已运行实例的单次探测，未探测为 null。applied_version_verified 固定为 false，未验证运行中实例实际加载版本。

取消排队 Task 可立即转 cancelled。执行中的 Task 可能仍为 executing 且 cancel_requested 为真，须通过 dios_get_run 回查，不得推断远端已停止。本人 Service 单轮停止沿用[原签名入口](service-runs.md)。权限变更后重新读取，版本冲突先核对最新目标。结果未知时查询目标或原执行，禁止自动重发写操作。关闭 controls 和网关登记、移除目标权限即可回退，无数据库迁移；已保存的目标配置须由授权人员按新版本恢复。

## 证据与限制

[测试记录](evidence/agent-targets/README.md)覆盖授权、禁止自改、动态撤权、并发冲突和取消。不支持任意组合或热切换。真实镜像生效版本、生产授权变更与多节点并发尚待核实。未接入独立工具审批。
