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
{"connected":false,"authorization_url":"https://id.example.org/realms/team/protocol/openid-connect/auth?..."}
```

应用后端校验返回站点是否在预设名单内，浏览器顶层打开 authorization_url。禁止在模型消息或工具结果中生成登录地址。Keycloak 回调到网关的 `GET /v1/service-tools/callback`。网关核对一次性 state、授权源、PKCE、原授权绑定及 UserInfo 的 sub，成功后 303 到服务端预登记的 return_url。原事务最长 180 秒，同一绑定后发起的连接替换旧的待完成事务。多标签同时连接时只完成最后一个。

status 返回 `{"connected":true}` 表示本地仍有可用凭据或续期材料。目标服务每次调用再查有效性和业务权限。disconnect 先在本地删除该绑定和待完成事务，再请求上游撤销。上游不可用时必须核查撤销结果。应用退出、IdP 会话终止和解除某个资源连接是独立动作。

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
    "issuer":"https://id.example.org/realms/team",
    "resource":"https://work.example.org/workforce/mcp",
    "client_id":"gateway","secret_file":"/run/secrets/gateway",
    "callback":"https://agent.example.org/v1/service-tools/callback",
    "return_url":"https://orders.example.org/workbench",
    "subject":"verified-resource-subject",
    "scope":"openid non1.read non1.write"
  }
}
```

- DIOS_CONNECTION_STORE 设为专用持久目录，进程所有者可读写，权限 0700。DIOS_CONNECTION_KEY_FILE 指向独立 Fernet 密钥文件。密钥和 OAuth 客户端密钥归进程用户所有、0600，勿随数据库一起分发。加密记录按整项绑定摘要隔离。变更映射、角色摘要或资源地址后需重新连接。单机 SQLite 与文件锁用于连接材料，业务事实仍在原数据库。
- 参考部署使用 Keycloak 26.8.2、PostgreSQL 和固定 HTTPS issuer。启用实验性 resource-indicators。保留 basic、profile、email 等默认 client scope 与 subject 映射。配置独立站点客户端、保密网关客户端及每个资源客户端。各资源客户端 ID 与 resource_url 使用相同的外部资源 URL，网关按资源增加 audience mapper。授权与换令牌都传 resource，访问令牌仅用于该目标。客户端使用精确回调、授权码、PKCE S256。业务 scope 作为网关可请求范围，个人授予仍受目标业务服务限制。
- 参考资源的 scope 为 openid 加 non1.read、non1.write、non1.dispatch 或 dios.read、dios.configure，按最小需要授权。HTTP MCP 端点公开受保护资源元数据，独立客户端使用自己的注册与授权。网关绑定固定的 Keycloak 端点；没有实现任意发行方动态注册。
- DiOS 浏览器沿用 OAuth2 Proxy + Valkey，开启 access token 转发和 X-Auth-Request，专用 auth 子请求关闭请求体并清空 Content-Length。仅在浏览器 API 覆写 Authorization。MCP 路径保留调用方的资源令牌并交给独立校验。反代日志不记录回调查询参数。应用签名、连接和模型凭据不得混用。

## 5. 联验与排障

| 现象 | 核对 |
|---|---|
| invalid_scope 或令牌缺少 sub | 检查 Realm 导入是否保留默认映射及客户端的可选权限 |
| 401 或 403 | 区分错资源、令牌状态、用户未绑定、scope、目标对象和工具许可 |
| CONNECTION_STATE_INVALID | 回调已消费、过期或已被其他窗口的新连接替代 |
| CONNECTION_SUBJECT_MISMATCH | 授权账号与预登记用户不同，切回本人后重新连接 |
| 连接存在但看不到工具 | 检查当前服务镜像、工具清单、四层权限摘要、授权有效期及资源端点 |
| 页面超时或结果未知 | 按操作键、工作编号或运行编号查询权威回执，禁止盲目重发 |
| 嵌入空白或循环登录 | 检查顶层会话、回调前缀、Cookie Path、CSP 和反代响应头 |

撤回时先关闭跟随和新写入，再解除连接、还原配置并停发非空引用。保留已产生的授权审计与业务结果。现有 Task 工作身份和审批规则不变。参见[验证记录](evidence/service-connections/README.md)、[Keycloak MCP](https://www.keycloak.org/securing-apps/mcp-authz-server)及 [MCP 授权规范](https://modelcontextprotocol.io/specification/latest/basic/authorization)。
