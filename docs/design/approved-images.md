# 已准入镜像和可见的部署状态

2026-12-15，基线 b311d2a 与同批镜像准入接口。[本地验证](evidence/approved-images/README.md) · [运行适配器](../../adapters/platform-mcp/README.md) · [返回数据约束](../../adapters/platform-mcp/approved-images.schema.json)。

业务应用需要知道当前可用的版本以及部署是否已指向它。采用受限 Runtime 查询，保留独立的准入、发布和切换权限。运维负责候选、探测器与生产发布。适配器只读公开结果，不读取后台目录、签名、日志、探测事实或运维端点。接口与集成负责人、外部 Issue 和生产评审待登记。

## 调用和授权

1. 在既有 Principal 绑定的 controls 列表中加入 `dios_list_approved_images`。应用和工具网关分别为该主体启用只读调用。保持上下游独立凭据，禁止管理员身份。未显式启用时不发现，直接调用返回 CONTROL_NOT_GRANTED。
2. 先由原 /api/os/runtime/identity 核对绑定身份。用 GET /api/os/runtime/approved-images 查询获准项，逐条复核 Profile 的 run.read。工具仅允许 after 和 limit，默认 30 条，范围 1 到 50。首次使用空对象，后续传入原页 next_after，直到 null。结果按候选 id 排序。无结果只表示当前查询没有可见的有效通过记录，不能推断候选不存在、失败、过期或已撤销。
3. 仅对另有 run.submit 的 Profile 比较 TaskClient.profiles() 的可见部署绑定。比较后复查获准页、身份与权限。若同页已变化则 ADMISSIONS_CHANGED，重新查首页。缺少新接口、网络中断或上游拒绝时不降级到管理接口。观察来自分开的查询，不能保证下一次切换前仍然有效。

`state=passed` 表示此版本在查询时具有有效通过记录。version 是准入记录版本，revision_ref 标识执行修订，image 和 profile_digest 固定镜像与 Profile。activation 为 separate_approval_required，表示切换另有审批要求。该字段不能证明某人尚未审批。deployment_observation.state 如有值，是当前可见部署的状态。pending 或 draining 表示仍需观察，不能把它归因于某个候选。

| deployment_observation.reason | 业务端可解释的事实 |
|---|---|
| DEPLOYMENT_NOT_VISIBLE | 当前身份无权用 Profile 目录核对绑定 |
| PROFILE_LOOKUP_UNAVAILABLE | 本次未能取得目录，切换状态未知 |
| NO_VISIBLE_DEPLOYMENT_BINDING | 当前目录未见唯一部署绑定，不能据此断言未部署 |
| DEPLOYMENT_STATE_UNCONFIRMED | 部署状态无法识别 |
| DEPLOYMENT_BINDING_UNCONFIRMED | 缺少修订或摘要，无法核对 |
| DIFFERENT_ACTIVE_REVISION | 当前部署仍指向另一修订 |
| PROFILE_DIGEST_MISMATCH | 修订相同，绑定摘要不符 |
| ACTIVE_BINDING_MATCHES | 当前部署指向相同修订和摘要，运行实例健康和实际加载情况另查 |

例如可回答“该版本已通过准入，当前部署仍指向另一修订。切换需要独立审批，当前权限看不到具体审批进度。”只有观察确实返回 DIFFERENT_ACTIVE_REVISION 时才采用这段描述。审批人、失败报告、生产排空原因与激活操作保留在授权的运维页面。

## 联调用工具清单

[完整 tools/list](evidence/approved-images/tools.json) 来自全开测试绑定。按当前主体发现工具后，再逐次执行授权检查。公开的 [result.schema.json](../../adapters/platform-mcp/result.schema.json) 校验整个工具回执，成功读取 structuredContent 或解码 content[0].text。失败则检查 isError、error 与可选 status。

- 默认六项只读工具负责资源、部署、Run、回执和证据。显式启用的镜像、目标 Agent 和工具决定查询也为只读。
- dios_configure_agent 与 dios_cancel_task 属于限定目标和版本的授权写操作，见[目标控制](agent-targets.md)。
- 只有 dios_apply_tool_decision 还要求业务应用后端代已认证的独立真人签发短期决定证明，并使用独立审批人凭据。dios_get_tool_decision 需要相应绑定及读取权限，读取不要求先批准。见[审批配置与签名例子](independent-tool-decisions.md)。
