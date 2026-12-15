# DS-Platform-MCP v1 授权运行查询

状态为待评审。草案日期 2026-12-15。基线 bd9a4ed，适用适配器 0.1.0。需求为受限客户端查询执行与证据，Issue 待登记。模块责任人、消费方和独立安全评审待认领，尚未正式评审。依赖 [ADR 0007](../adr/0007-workload-authorization-and-e2ag-enforcement.md)、[ADR 0011](../adr/0011-capability-only-platform-boundary.md)。

## 场景与责任

受信客户端需要在既有平台权限下查询授权 Profile、部署版本、执行、工具回执和证据。平台的执行、对象授权与数据库归原 Runtime 服务。独立适配器只做协议转换和返回字段筛选。不得借查询接口启动、取消或审批工作。

```text
受信宿主 → /mcp 认证 → 固定绑定 → TaskClient.identity
        → TaskClient.profiles / list / get / evidence
        → 二次身份与授权映射核对 → 投影后的工具回执
```

## 接口与权限

[工具定义](../../adapters/platform-mcp/src/dios_platform_mcp/api.py)与[回执 Schema](../../adapters/platform-mcp/result.schema.json)随应用发布。发现工具名只说明协议可用。每次调用重读当前绑定，禁止指定主体、任意地址或凭据。Secret 文件只在服务端读取，校验精确字节摘要，拒绝上下游复用。下游身份须为 dios-runtime 受众，核对 issuer、scope、id、subject、actor 与 revision。轮换时原子替换配置，过期或禁用立即拒绝新请求。受信宿主承担入站身份绑定，静态授权不适用于多人共用凭据。适配器不持久化工具请求或结果，审计沿用平台原记录。

| 工具 | 授权与返回 |
| --- | --- |
| dios_list_resources | 原 /profiles 按 run.submit 过滤，再与 /identity 许可交集核对。返回 Profile 标识、摘要、可用输入标识和治理信息 |
| dios_list_deployments | 使用同一 Profile 视图中已绑定的 deployment_id、deployment_state、revision_ref。全量部署路由仅供 operator，禁止提升权限 |
| dios_list_runs、dios_get_run | 按 run.read 和对象授权，仅保留执行标识、状态、版本和时间。省略原始输入、日志、诊断、调用参数和会话 |
| dios_list_receipts | 使用 tools 证据区段，需要原运行的 tool.read。仅保留状态、登记和参数摘要、回执记录标记等元数据 |
| dios_get_evidence | 原 RunEvidence 决定各区段权限。工具同上，成果与来源另需 artifact.read 和对象访问。只保留有限描述符、执行尝试和用量字段 |

证据不返回依赖列表、密钥引用、启动参数或原始回执正文。受限区段返回 restricted、空项及空游标。保留 granted 空页的后续游标。原接口按 limit 1 至 100 和 cursor 分页，目录使用原全量 Profile。上游拒绝返回状态码与错误代号。失效凭据返回 401，错误入参返回 INVALID_ARGUMENTS，身份漂移拒绝出数。超时、撤销或响应不确定时重新验证身份后查询。只读请求无业务写入键，无新增事务或补偿。

## 决策与兼容性

沿用[现有知识适配器](../../adapters/knowledge-mcp/)的一对一凭据绑定和官方 [MCP Python SDK](https://github.com/modelcontextprotocol/python-sdk) 1.30.0（MIT）。遵循[工具标准](https://modelcontextprotocol.io/specification/2025-06-18/server/tools)和[独立下游凭据原则](https://modelcontextprotocol.io/specification/2025-06-18/basic/security_best_practices)。与平台共用公开 TaskClient，规避重复实现对象授权。管理员全局查询会超出主体范围，直接接入内部 Worker 通道也缺乏客户端权限边界。官方 SDK 的部署成本是独立进程、依赖更新和密钥映射维护，版本升级由适配器维护人复测。

| 消费方 | 兼容范围 |
| --- | --- |
| Runtime v1、Console、CLI | 原接口和权限不变，无数据库迁移 |
| MCP 客户端 | 官方 ClientSession，stdio 或无状态 Streamable HTTP |
| E2AG | mcp-http 2025-06-18，结果校验覆盖整个 CallToolResult，注册端单独固定权限和版本 |

每次 SDK 调用超时 10 秒，读取上限 2 MiB。回执上限 900 KiB，禁止部分输出。接口超限需缩小分页。配置、授权、延迟和错误率需由受信宿主监测。停用映射、删除工具注册并停止适配器即可回退。

## 验收与待决项

[契约测试和 SQLite 集成](evidence/platform-mcp/README.md)核对回执、游标、越权隐藏与撤权。当前授权 Profile 没有全局可选模型、Skill 和工具目录。待受限主体 API 明确后再扩展。真实部署版本、非空平台工具回执、跨主机代理、逐轮身份映射、Linux 交付验证与独立安全评审仍需复核。
