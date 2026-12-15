# DS · 托管 Service 的逐轮身份、流和定向停止

待评审，2026-12-15。基线 `bd9a4ed`，关联 #33、#34、#56，具体认领范围待确认。执行模块负责实现，应用与镜像维护者负责各自协议端，安全评审人待认领。依赖 [ADR 0014 提案](../adr/0014-managed-service-turn-identity.md)、[双模式契约](dual-mode-image-contract.md)、[升级排空](managed-upgrade-10-30.md)。最后人工评审待安排。

## 目标与范围

两个用户共用同一应用和 Service，各自开流、调用获准工具和停止本轮。应用负责登录、历史、浏览器订阅和重连。DiOS 在调用入口核对签名、归属和排空状态，保持一轮一次派发。镜像处理一次请求。现有 A2A、Chat、Worker、CLI 与 Console 接口保持原样。新路径由应用服务端消费。

```mermaid
sequenceDiagram
    participant A as 应用服务端
    participant D as DiOS
    participant S as 托管镜像
    participant G as 工具网关
    A->>D: 应用 Bearer、用户断言、单轮输入
    D->>D: 准入锁内绑定 owner、主体、线程、run、jti
    D->>S: 健康检查后 POST /v1/runs，独立轮次令牌
    S-->>D: SSE
    D-->>A: 保序事件
    opt 工具
        S->>G: 轮次令牌
        G->>D: 逐次检查调用、实例、策略和授权引用
    end
    opt 本人停止
        A->>D: 新断言，action=cancel
        D-->>A: 202 已请求或 200 已结算
        D->>S: 只关闭本轮连接
    end
    D->>D: 记录完整回执摘要或未知，释放 owner
```

## 接口与权限

- `POST /v1/agents/{agentId}/runs` 接收 JSON，固定 `protocolVersion="1.0"`，使用 [RunAgentInput](https://docs.ag-ui.com/concepts/agents) 的 threadId、runId、messages。允许 user、assistant、tool 历史，末条为 user。tools 仅允许空数组，context 接受当轮引用数组，state 和 forwardedProps 仅允许空对象，这四项均可省略。禁止从输入设置工具、模型、身份和端点。请求与单帧分别限 1 MiB。返回 `text/event-stream`，响应头 `X-Call-Id` 关联调用。完整事件由应用保存，无分页和服务端重放。
- `POST /v1/agents/{agentId}/runs/{runId}/cancel` 仅接收 JSON 对象 `{"threadId":"thread-one"}`，相同主体、Agent、应用和轮次，独立签名，action 必须为 cancel，新 jti。已请求时返回 202，示例 `{"requested":true,"state":"active","outcome":null}`。已结算时返回 200 与记录的事实。重复停止使用新签名，不会再次派发。跨人、错线程和不存在返回 404。
- 两者都只接受一个 Authorization Bearer 和一个 X-User-Assertion。应用令牌按 SHA-256 比对。使用部署端固定的 PEM P-256 公钥和 ES256 校验 JWT。必需 iss、aud、sub、app_id、agent_id、thread_id、run_id、iat、exp、jti，action 缺省 run。整数秒满足 iat ≤ 当前时刻 < exp，若给 nbf 也必须已生效。有效窗口不超过整轮配置。除 iss 外的标识遵循 [Claims 和 Policy](../../backend/app/services/service_runs/identity.py) 中的字符串约束。应用签发方必须根据已登录会话确定 sub，不接受模型声明的用户。签名不覆盖历史正文，应用负责防止串入他人内容。
- 未开流时非法输入 400、身份无效 401、无权 403、重复 409、过大 413、媒体类型错误 415、策略不可用或排空 503。错误体为 detail 代码。过期、错签、跨 Agent 和错动作均不得触发实例调度。

## 服务端部署和撤权

当前部署须同时配置[受控资源装配](service-profiles.md)和以下身份映射。初版接口记录使用预置实例。启动时由 [main](../../backend/main.py) 注册[路由](../../backend/app/api/service_runs.py)。`DIOS_SERVICE_POLICY_FILE` 指向部署受信的只读 JSON，更新使用原子替换。缺配置拒绝。以下只说明结构，需替换摘要与公钥占位。真实应用令牌和签名私钥仅由应用后端通过 Secret 管理。

```json
{
  "total_seconds": 300,
  "idle_seconds": 100,
  "applications": {
    "demo": {
      "issuer": "https://example.invalid",
      "audience": "service",
      "token_sha256": "<64 lowercase hex>",
      "public_key": "<public PEM>",
      "agents": {
        "demo-front": {
          "subject-a": {"catalog": "binding-a"},
          "subject-b": {}
        }
      }
    }
  }
}
```

缺少主体禁止访问。空映射只允许对话。已选静态 MCP 服务或配置路径的 Agent 拒绝准入。镜像必须受信、独立部署且不携带环境变量或工作区中的通用业务权限。控制面负责校验镜像来源和配置，不得向不受信镜像发送授权。应用和镜像之间须隔离网络并保护传输。

仅向受管实例发送新随机 256 位 Bearer。库中只留摘要，既不转发应用令牌，又不将断言写入消息。网关按受信工具目录选受众，通过 `resolve_grant(token, audience)` 核对本机 scope、持锁调用、派发状态、实例、主体策略指纹、过期和停止标记。缺受众 403，失效 401，策略故障拒绝。省略受众只验证活跃轮次，返回空授权引用。部署网关时还要设置 `DIOS_SERVICE_TOOLS_FILE`，由[网关](../../backend/app/services/service_tool_gateway/)匹配主体和独立凭据。关闭网关时工具不可用。动作审批和下游权限不随用户断言自动授予。撤销后下一次派发前必须拒绝。已在途操作须查工具回执，禁止自动重发写操作。

## 一致性、超时和恢复

1. 沿用原生调用锁、managed_admission、ensure_running 和 ManagedServiceCall。应用库 `init_db` 增量创建 service_run_threads、service_run_nonces、service_runs。线程按 scope、应用、Agent、threadId 首次绑定 iss 和 sub。按 iss+jti 全库防重放，按 scope+Agent+runId 拒绝重复。准入与主体及调用所有权一次提交。停止另记 jti 和关联调用。仅支持共用同一原生锁目录的单控制主机。
2. 镜像 `POST /v1/runs` 的 SSE 按 [帧规则](https://html.spec.whatwg.org/multipage/server-sent-events.html) 接收 UTF-8、LF 或 CRLF、空行分帧，支持多行 data。校验 AG-UI 事件和[次序](../../backend/app/services/service_runs/protocol.py)。RUN_STARTED 起始，TEXT_MESSAGE 按 START、CONTENT、END，TOOL_CALL 按 START、ARGS、END、RESULT。只接受单一 RUN_FINISHED 或 RUN_ERROR，终态保留到 EOF，以便识别重复和截断。工具事件只展示，应用不再派发。暂不接收中断恢复、子 Agent 和状态增量。
3. 单轮从收到请求起计，取整轮上限与 exp 较早者，默认 300 秒。等待下一有效事件默认 100 秒，包括首帧前的就绪阶段。两项可配 1–900 秒。心跳不延长整轮，SSE 注释不刷新事件等待。停止控制事务限 5 秒，流每 200 毫秒检查停止或撤权。代理、客户端和工具另有自身超时。工具调用原 60 秒限制保持，不能据此保证长等待成功。
4. 镜像已给出完整终态才可把调用标为 completed，业务结果另记 success、error、cancelled。转发帧字节 SHA-256 和业务结果与调用结算在同一事务提交。只有摘要，应用持有内容。写回失败保留未知，不重跑模型。只收到部分流、终态后多发事件、超时或断网时，尽可能返回单个 RUN_ERROR。首帧前失败先给本地 RUN_STARTED，不能据此认定镜像已经执行。停流返回 SERVICE_STOP_REQUESTED，不表示工具撤回。完整终态与停止竞态时保留已确认的终态和停止记录。
5. 未派发失败记 failed，派发后无确证记 unknown。沿用[恢复](managed-service-recovery-10-30.md)核实调用所有者，未知阻止升级和排空，不阻止其他正常轮次。未引入新 Worker Attempt 或自动补偿。中途崩溃且应用未收到结果时，摘要不足以恢复正文，须人工核实业务结果。
6. 维护前排空，备份应用库和策略版本。回退停用新入口，保留新表和历史，先处理活动与未知调用。审计包含主体、引用、轮次和摘要，访问限受信运维，日志禁止记录令牌和消息。当前无自动裁剪，jti 最早在过期且超过恢复窗口后才可按部署保留策略清理。恢复旧备份前须防止重放仍有效的签名。

## 依赖、验收和风险

后端维护者负责 [依赖版本](../../backend/requirements.txt)。使用 joserfc 1.8.0（BSD-3-Clause）、ag-ui-protocol 1.0.0（MIT）和 mcp 1.30.0（MIT），许可证来自安装包元数据。首次部署需重新构建后端并检查解析依赖。逐轮策略重读、原生锁和实例检查有并发成本。容量、真实代理背压、密钥轮换、旧备份恢复、受信镜像及人工签核见[评审记录](review-service-runs.md)。


## 当轮引用和镜像放行

客户端可省略 `context` 或传 `[]`。非空示例为 `[{"description":"当前对象","value":"OBJ-7Q4"}]`。每项只含上述两个字符串，重复描述、顺序、中文和转义内容均保留。显式 null、非数组、字段缺失或类型错误开流前返回 400 INVALID_SERVICE_REQUEST。资料仅作为用户级参考，不能代替签名和工具授权。应用每轮冻结经授权的引用并单独保存用户原话，下轮换选须重发，取消后发送空数组。历史回答可保留先前提过的编号。

部署者在独立 Docker 验证机从仓库根目录运行下列可选探针。使用后端依赖和两个不同的本机不可变镜像 ID。可信夹具镜像需有 Python、Starlette 和 Uvicorn。Docker Desktop 追加 `--desktop-relay`。此检查独立于原 Task 和签名准入套件。

```bash
python integrations/image-admission/turn_context.py --image "$candidate" --fixture-image "$trusted"
```

探针通过后，将 `DIOS_SERVICE_CONTEXT_IMAGE` 设为已验证的 `DIOS_DIAGENT_SERVICE_IMAGE` 完整 sha256 镜像 ID，再重启网关。未配置或换镜像后 ID 不匹配时，非空引用返回 409 SERVICE_CONTEXT_UNSUPPORTED。此开关是部署者的验证声明，不会自动消费签名报告。外层仍限 1 MiB，启用该模板后所有请求再按 HTTPX 实际转发的整包 UTF-8 JSON 限 262144 字节，超限开流前返回 413 REQUEST_TOO_LARGE。应用应保留输入并提示调整，禁止丢弃引用重试。回退先停止发送，再撤销配置并回退镜像。

### 本地验证记录

DiAgent 模板 `4cad4e4`、回归 `f6fae8c`，DiOS 网关 `bdee6f5`、探针 `4744016`。候选 linux/amd64 为 `sha256:aa33f0a9c65877beed1e6b8fcecb2cd2d28d6da182b1d21887003197ede0cd4d`。OpenAI 和 Anthropic 格式均使用合成端点，每种格式启动三个候选实例。ES256 网关走 ASGI 和临时 SQLite，容器地址由测试替换，镜像、适配器及 HTTP 传输实际运行。工具检查另用隔离 MCP，未对生产业务执行写入。

| 编号 | 通过的检查 |
|---|---|
| C01–C03 | 缺省、空、随机单项和多项、带历史换选及清空。模型从最后用户输入提取内容，核对 RUN_STARTED、文本开始、增量、结束和唯一 RUN_FINISHED，核对线程与轮次。 |
| C04 | 两个签名用户并发、换实例后再问，引用不串轮。 |
| C05 | 非法引用在镜像前 400，零外发。另测镜像不匹配和 262144、262145 字节边界。 |
| C06 | 自称管理员不能改变 guest 的实际授权，未选工具调用零下发。独立工具网关测试验证只读主体调用 submit 被拒。 |
| C07 | 合成只读工具一次调用，按 toolCallId 闭合，追问不重放。模板烟测核对工具前后资料各一次。 |
| C08 | 签名取消慢请求后无引用轮次正常。模板烟测与内存追踪另验不回显资料、日志与追踪脱敏。 |
