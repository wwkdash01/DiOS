# 外部应用接入与 Service 工具授权

状态为待评审的单站部署方案。关联 [#33](https://github.com/HQIT/DiOS/issues/33)、[#34](https://github.com/HQIT/DiOS/issues/34)、[#35](https://github.com/HQIT/DiOS/issues/35)、[#56](https://github.com/HQIT/DiOS/issues/56) 的部分能力。受控连接和页面跟随属于本次增量。能力未覆盖跨域账号自动合并、多节点授权缓存或企业目录同步。

## 1. 开发者快速开始

向平台申请应用 ID、服务端凭据、已登记的签名公钥、目标 Agent、站点回调和允许使用的工具。私钥由应用保管。管理员预先关联应用的用户标识和各资源使用的 OIDC 用户标识。两处签发方可以不同。没有可靠映射就拒绝，禁止从模型或浏览器输入推断绑定。

应用先用 OIDC 授权码与 PKCE 登录。后端验证签发方、受众、有效期、nonce 与登录事务，建立本地会话。将当前用户与应用的 subject 绑定。只有应用后端可以发起连接和对话。浏览器通过应用现有登录会话调用后端，不能持有 DiOS 应用令牌或当轮签名私钥。

推荐接线顺序为登录、查询连接、按需连接、发起一轮对话、检查回执。若工具尚未连接，先完成跳转，再由用户决定是否重新发起原业务。重定向本身不重发工具请求。

## 2. 连接请求

内部入口为 `POST /v1/service-tools/connections/{agent_id}/{audience}/{op}`。复用 [Service 身份](service-runs.md) 的应用 Bearer 和 ES256 用户断言。action 精确取 `connection.{audience}.{op}`。每次请求使用新的 jti。连接操作也要提供与签名一致的 thread_id 和 run_id，可以用独立事务标识。

| 参数 | 取值 |
|---|---|
| audience | non1 对应 non1-workforce，dios 对应 dios-platform |
| op | start、status、disconnect |

```http
POST /v1/service-tools/connections/front/non1/start HTTP/1.1
Authorization: Bearer <application_token>
X-User-Assertion: <signed_user_assertion>
Content-Type: application/json

{"thread_id":"setup-7","run_id":"connect-01"}
```

```json
{"connected":false,"authorization_url":"https://id.example.org/oauth/authorize?..."}
```

应用后端校验返回站点是否在预设名单内，浏览器顶层打开 authorization_url。禁止在模型消息或工具结果中生成登录地址。授权服务器回调到网关的 `GET /v1/service-tools/callback`。网关核对一次性 state、授权源、PKCE、原授权绑定及 资源内省的 issuer、sub、client_id、唯一受众、实授范围和有效期，成功后 303 到服务端预登记的 return_url。原事务最长 180 秒，同一绑定后发起的连接替换旧的待完成事务。多标签同时连接时只完成最后一个。

status 返回 `{"connected":true}` 表示本次内省或轮换校验通过。目标服务每次调用再查有效性和业务权限。disconnect 先在本地隔离凭据并删除待完成事务，再请求上游撤销。上游不可用时必须核查撤销结果。应用退出、IdP 会话终止和解除某个资源连接是独立动作。

## 3. AG-UI 当轮上下文与页面联动

```json
{
  "protocolVersion":"1.0",
  "threadId":"thread-7",
  "runId":"turn-02",
  "messages":[{"id":"user-02","role":"user","content":"核对当前订单"}],
  "context":[{"description":"当前订单","value":"{\"id\":\"sample-7\",\"revision\":3}"}]
}
```

应用每轮校验对象和版本，只传本次需要的字段。不要把引用拼进长期历史。完整限制和事件见[请求契约](service-runs.md)。工具由容器经受控网关发起，应用仅展示事件。并发工具按 toolCallId 核对 START、END、RESULT，跨调用的先后顺序可不同。

默认直接办理。显式跟随时，宿主为一次操作生成 16–96 位唯一 URL 安全随机值，仅含字母、数字、短横线和下划线。在 run 的签名断言增加以下字段，同时打开预先登记的目标页面。AG-UI 请求体保持不变。

```json
{"follow":{"audience":"non1","page_call":"de3b379f-01c5-48fc-8a5a-d7e50d94e396"}}
```

| 操作 | 已登记页面 |
|---|---|
| 工作新建或分派 | /workforce/work?follow={page_call} |
| 工作详情 | /workforce/work?work_id={id}&round={number} |
| 批准配置 | /dios/access/targets/{id}?follow={page_call} |
| 运行详情 | /dios/access/runs/{id} |

跟随一轮限同一目标的一次写操作。首次写出前原子占用意图，将 X-Workbench-Page-Call 传给目标。读取不占用，其他目标及再次写入拒绝。目标平台核验页面身份、版本及控件最终值，收到匹配的回执后提交。配置变更需人在真实页面确认。新建、分派、显式执行分轮进行。执行后的人工验收仍由工作平台完成。

宿主按实际授权深链展示，原页面关闭时不发起跟随。只允许已登记站点和路径。首个部署采用同站路径代理；登录须先在顶层完成，避免 IdP 在 iframe 中拒绝显示。只给目标页面设置受信 frame-ancestors，保留 Cookie、Set-Cookie、Host、WWW-Authenticate、Origin 和 SSE，不向模型提供 Cookie 或令牌。

## 4. 平台管理员部署

沿用 [Service 工具登记](service-tool-gateway.md) 与 [人员授权](platform-user-access.md)。启用 DIOS_SERVICE_TOOLS_FILE。受信内部工具可继续使用原静态文件。用户授权型绑定以 oauth 代替 token_file 和 token_sha256，两种方式不能并存。下例是 bindings 中的一项，allow 为空会拒绝全部工具，按登记记录填入逐项许可摘要。

```json
{
  "app_id":"orders","agent_id":"front","iss":"orders-app","sub":"member-1",
  "audience":"non1-workforce","allow":[],
  "oauth":{
    "issuer":"https://id.example.org",
    "resource":"https://work.example.org/workforce/mcp",
    "client_id":"registered-public-id",
    "introspection_client_id":"non1-verifier",
    "secret_file":"/run/secrets/non1-verifier",
    "gateway_secret_file":"/run/secrets/non1-channel",
    "endpoints":{
      "authorization":"https://id.example.org/oauth/authorize",
      "token":"https://id.example.org/oauth/token",
      "introspection":"https://id.example.org/oauth/introspect",
      "revocation":"https://id.example.org/oauth/revoke",
      "registration":"https://id.example.org/oauth/register"
    },
    "callback":"https://agent.example.org/v1/service-tools/callback",
    "return_url":"https://orders.example.org/workbench",
    "subject":"verified-resource-subject",
    "scope":"non1.read non1.write"
  }
}
```

- DIOS_CONNECTION_STORE 设为专用持久目录，进程所有者可读写，权限 0700。DIOS_CONNECTION_KEY_FILE 指向独立 Fernet 密钥文件。密钥和 OAuth 客户端密钥归进程用户所有、0600，勿随数据库一起分发。加密记录按整项绑定摘要隔离。变更映射、角色摘要或资源地址后需重新连接。单机 SQLite 与文件锁用于连接材料，业务事实仍在原数据库。
- DiOS 浏览器沿用 OAuth2 Proxy + Valkey，开启 access token 转发和 X-Auth-Request，专用 auth 子请求关闭请求体并清空 Content-Length。仅在浏览器 API 覆写 Authorization。MCP 路径保留调用方的资源令牌并交给独立校验。反代日志不记录回调查询参数。应用签名、连接和模型凭据不得混用。

## 5. 联验与排障

| 现象 | 核对 |
|---|---|
| invalid_scope 或令牌缺少 sub | 核对资源允许范围、用户同意及主体登记 |
| 401 或 403 | 区分错资源、令牌状态、用户未绑定、scope、目标对象和工具许可 |
| CONNECTION_STATE_INVALID | 回调已消费、过期或已被其他窗口的新连接替代 |
| CONNECTION_SUBJECT_MISMATCH | 授权账号与预登记用户不同，切回本人后重新连接 |
| 连接存在但看不到工具 | 检查当前服务镜像、工具清单、四层权限摘要、授权有效期及资源端点 |
| 页面超时或结果未知 | 按操作键、工作编号或运行编号查询权威回执，禁止盲目重发 |
| 嵌入空白或循环登录 | 检查顶层会话、回调前缀、Cookie Path、CSP 和反代响应头 |

撤回时先关闭跟随和新写入，再解除连接、还原配置并停发非空引用。保留已产生的授权审计与业务结果。现有 Task 工作身份和审批规则不变。参见[验证记录](evidence/service-connections/README.md)及 [MCP 授权规范](https://modelcontextprotocol.io/specification/latest/basic/authorization)。

## 6. DS-35 资源公共客户端部署与复验

2026-12-16 待评审，适用 608e113 后的连接改动，责任人和独立安全评审待认领。沿用 [资源边界](../adr/0016-platform-resource-introspection.md)。安装 hqit-IdP-OIDC 后，在 backend 目录以运行用户初始化。每个发行方与逻辑客户端固定使用一份持久文件，父目录 0700。

```sh
python -m app.services.service_tool_gateway.registration \
  https://id.example.org https://agent.example.org/v1/service-tools/callback \
  /var/lib/dios/registration.json
```

工具按指定发行方发现同源端点，要求 S256 和公共客户端认证方式 none。将输出中的 issuer、callback、client_id 与 endpoints 原样填入对应绑定，并在各资源端显式登记该客户端。示例地址以发现结果为准。重启读取已有文件。注册请求发送后如仅留下 .pending 文件，先向发行方核对是否已创建，恢复已确认的登记文件或撤销孤立客户端后再清理标记。不得在每次用户连接时重新注册。

- 每个资源单独给网关分配仅限该资源的内省身份和密钥，不能复用资源服务器自身的机密。授权、换票、刷新和撤销均使用公共客户端，精确传入 resource 申请授权和换票，scope 只填所需工具范围。跟随写入单独携带 X-Workbench-Gateway-Secret，每个目标独立配置强随机值，受信 TLS 通道传送，禁止记入请求日志。工具列表只检查本地凭据和权限，临期才触发轮换。资源仍逐次验证访问令牌。
- 按绑定加锁，距离到期十秒内先移除旧刷新材料再换票，验证轮换后以事务持久化。连接最长期限八小时。刷新异常、响应丢失或进程中断导致凭据缺失时须重新连接。未轮换的 status 遇内省缺字段或服务异常返回不可用，保留凭据。账号、受众或范围不符拒绝绑定。
- 重连成功换票后，在同一事务中隔离旧凭据并写入新凭据，再请求撤销旧授权。撤销未确认时回调可能报错，新连接可能已建立。断开或重连遗留的待撤销记录只供撤销使用，保留至原本地期限。使用新签名和 jti 重试 disconnect，或在下一次 start 前重试清理。若已过期限须在发行方核查。还原版本时同时还原匹配的策略和密钥，重新授权，禁止恢复可能已消费的刷新令牌。

### 隔离验收

Python 3.12、MCP 1.30.0、Authlib 1.9.10。在 backend 执行 `PYTHONPATH=.:tests:../sdk/python/src python -m unittest test_service_connections test_service_tool_gateway test_runtime_mcp_tool_transport`，34 项通过。真实 SQLite、文件锁和 SDK 入站，模拟授权服务与工具上游，覆盖 DCR 重启及不确定结果、跨账号回调、并发刷新、旧票重用拒绝、撤销重试、跟随凭据隔离和返回值拦截、工具写入结果未知。既有 MCP HTTP transport 透传请求头，未增加自动重发。真实网关与双资源联验另行记录。

### 拒绝授权回调

用户拒绝时，网关对仅含 error=access_denied 的授权结果复核一次性 state、当前绑定和可选 iss。通过后只消费待处理事务，保留已有连接，303 返回配置的 return_url。调用方返回后按 status 显示实际连接状态。重复参数、同时携带 code 和 error、无效事务或来源不符均拒绝跳转。其他授权错误返回 CONNECTION_AUTHORIZATION_FAILED，不转述上游描述。加入 FastAPI 回调回归后，上述三组共 36 项通过。

刷新沿用原授权，不重复发送 scope。Authlib 1.9.10 在未指定参数时会注入配置顺序，因此显式传入 None。用非字典序配置和有序实授范围，检查真实 Authlib 生成的表单仅包含 grant_type、refresh_token、client_id 和 resource，轮换后仍内省核验主体和完整范围。三组回归共 37 项通过。
