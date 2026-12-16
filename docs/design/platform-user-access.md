# 浏览器与 Platform MCP 的人员授权

状态为待评审。适用单进程受控部署，依赖 [Runtime 授权](platform-mcp.md)、[浏览器登录](browser-sso-33.md) 和已有 agent-targets 配置。登记人员由部署管理员按发行方与 subject 明确映射，外部账号无自动注册。

## 职责与取舍

- [资源适配器](../../adapters/platform-mcp/src/dios_platform_mcp/oauth.py) 与 API 在同一进程，使用官方 SDK 的无状态 Streamable HTTP，限定四个工具和封闭参数。共享已有工具 Schema，不加载静态令牌绑定。相较跨进程委托，省去第二套服务签名和重放缓存，代价是后端镜像需要挂载适配器。独立受信 stdio 和内部绑定入口保留。
- [授权服务](../../backend/app/services/platform_access.py) 调用现有 OAuthSource 内省。按入口核验受众、发行方、有效期、客户端和人员。仅内省 Basic 认证边界对 URL 客户端标识执行一次表单编码。Web 与 MCP 各自使用独立客户端和受众，MCP 访问令牌不转发给其他 API。禁止管理员令牌回退。
- [业务入口](../../backend/app/api/os/platform_access.py) 把当前人员绑定到已有 TaskConsole 和 agent-targets。运行详情只投影状态、版本、时间、尝试和配置标识。配置复用已批准摘要、停机状态、版本比较和管理锁，不执行启动。应用额外遵循逐轮工具网关授权。
- [页面关联](../../backend/app/services/platform_follow.py) 使用单进程内存等待和业务数据库回执。多副本部署需要共享等待通道和连接失效通知。没有这些保证时保持单进程。SSE 每三秒重新读取对象，有变化时推送新快照，额外增加内省与读取负载。

## 配置

将 adapters/platform-mcp/src 加入后端 PYTHONPATH，设置 DIOS_PLATFORM_ACCESS_FILE 为受保护的绝对路径。未设置时不注册这些入口。使用现有 Runtime Console 和 identity_catalog，给人员单独登记 FilePrincipals 条目，禁用本地令牌，禁用上游凭据绑定，保持 runtime_scope 一致。每个 run.read 在原对象或所有者策略授权，每个目标另在 DIOS_AGENT_TARGETS_FILE 登记完整主体、调用 Agent、批准摘要和 configure 权限。以下为结构示例。

```json
{
  "login_client_id": "dios-console",
  "web": {
    "issuer": "https://id.example",
    "endpoint": "https://id.example/introspect",
    "client_id": "dios-web-resource", "audience": "dios-console-api",
    "client_secret_file": "/run/secrets/browser"
  },
  "mcp": {
    "issuer": "https://id.example",
    "endpoint": "https://id.example/oauth/introspect",
    "client_id": "dios-resource",
    "audience": "https://platform.example/dios/api/os/runtime/mcp",
    "client_secret_file": "/run/secrets/resource"
  },
  "gateway_secret_file": "/run/secrets/dios-gateway",
  "clients": ["gateway", "direct"],
  "people": {
    "manager": {"subject": "directory-id-1", "manage": true},
    "operator-a": {"subject": "directory-id-2", "runs": ["example-run"], "targets": {"example": true}},
    "reader-b": {"subject": "directory-id-3", "targets": {"example": false}}
  }
}
```

密钥文件归后端用户所有，权限 0600。两个客户端沿用同一发行方和稳定 subject。不同 pairwise subject 需要先完成身份目录映射。people 键是本地主体 ID，人员授权初值取登记上限，targets 的 false 仅允许读。授权管理页可启停已登记绑定，在上限内撤销或恢复对象动作。版本冲突须重新加载。管理权限本身不授予执行权，不能修改自己或其他管理员。授权与原业务策略取交集。人员修订历史在 platform_access_revisions 中。原内部调用不使用这些附加权限。

按[控制台身份设计](hqit-console.md)登记登录客户端和独立的内省凭据。浏览器通过 OAuth2 Proxy 顶层登录。仅将 /dios/access/ 子路径映射到前端 index.html，资产从 /dios/assets/ 加载。反代为 /dios/api/os/runtime/access/ 注入经认证会话的 Bearer Access Token，覆盖外部传入头，保留 Origin，在 auth_request 子请求关闭请求体转发并清空 Content-Length，关闭响应缓冲，剥离 /dios 前缀。写入核验与 MCP 资源同源。仅对受信宿主在入口配置 CSP frame-ancestors。不要注册任意来源，不在地址传令牌。

MCP 保留外部 Host，反代剥离 /dios 前缀。GET /.well-known/oauth-protected-resource/dios/api/os/runtime/mcp 原路径转发。这两个入口绕过浏览器会话层。预注册客户端配置授权码、精确回调、PKCE S256、RFC 8707 资源 URL、dios.read 和可选 dios.configure。身份服务须返回包含 sub、client_id、aud、iss、exp、scope 的有效内省结果。MCP 仅以受信内省返回的实际范围授权，不解析令牌。aud 必须为唯一精确资源地址，client_id 必须在 clients 内。动态注册后须显式登记。为避免 SDK 1.30.0 使用固定 challenge scope 覆盖资源元数据，401 仅提供受保护资源发现地址。只读客户端在身份源侧限制获授范围。令牌无效返回 401，范围不足和未映射返回 403，内省服务不可用返回 503。工具调用拒绝检查 isError。

## 操作与恢复

- 浏览器 /dios/access/runs 和 /dios/access/targets 列出可访问记录，追加 /{id} 打开详情。/dios/access/grants 管理登记范围。
- dios_get_run 接收 run_id。dios_list_agent_targets 无参。dios_get_agent_target 接收 agent_id。dios_configure_agent 仅接收 agent_id、expected_version 和 profile_digest，后两者来自当前目标的 version 与 profile_digest。
- 直办无需页面。跟随时由可信调用方为一次意图生成唯一随机串，16 至 96 个 ASCII 字母、数字、下划线或连字符。用 X-Workbench-Page-Call 传给 MCP，并打开 /dios/access/targets/{id}?follow={同一串}。浏览器与工具可任一先到。首个匹配订阅独占一次性 nonce。用户核对并点击应用后，页面只回报 nonce、当前版本和批准摘要。目标服务再次核对作用域、主体和版本。
- 等待和执行共用 20 秒上限，受调用方更短时限约束。取消、断线、超时和不匹配不得回退直办。platform_configure_operations 的请求摘要绑定人员、客户端和预期配置，结果随业务写入同事务保存。相同调用标识和参数可读取成功回执。已有记录但结果不明时返回 FOLLOW_ALREADY_REQUESTED，先核对目标权威状态，禁止自行改号重试。回退先停发跟随，再撤写入范围，最后关闭新增入口并保留两张记录表。

## 原版本验收记录（历史）

2026-12-15，隔离部署，TLS、Keycloak 26.8.2、OAuth2 Proxy、Chrome 独立会话，后端 MCP 1.30.0、Authlib 1.9.10、HTTPX 0.29.0。未保留登录凭据、请求正文、授权码或任务内容。

| 操作 | 观察结果 |
| --- | --- |
| 独立 SDK 的 OAuthClientProvider 和 Streamable HTTP | 无凭据 401，资源发现 200。客户端按发行方路径回退到 OIDC 发现，授权码加 PKCE 成功。两个资源各自验收后交叉提交 Bearer 均为 401 |
| 同一笔跨平台派工的运行，引用尾号 33e9 | 有权人员在浏览器列表、详情、同源 iframe 和 dios_get_run 中读到运行，详情状态 succeeded。另一人员列表为空，直接详情和工具均返回 AUTH_ACTION_DENIED。未映射人员登录后读取目标返回 403 AUTH_UNMAPPED |
| 人员授权管理 | 仅显式管理权限可编辑。浏览器禁用只读账号绑定，已打开的目标页收到 AUTH_PRINCIPAL_REVOKED 并清空。恢复绑定后重新打开成功，修订版本依次为 1 和 2 |
| 已批准且处于 absent 状态的测试服务 | 同一测试目标在各轮前复原到初始配置。页面手动、独立 MCP 直办、独立 MCP 跟随均匹配批准模型，不启动服务。只读账号持有 dios.configure 时领域写入仍返回 AUTH_ACTION_DENIED |
| 跟随回执 | 官方 SDK 发起配置，真实页面收到定向意图并点击确认，回执 200，工具返回 configured=true，页面 SSE 更新。反代修正前两次回执阻塞导致超时，目标保持初始值。最终三条操作记录中一条有提交结果 |

浏览器由 Playwright 驱动，隔离入口经 SSH 本地端口转发，保留正式 TLS 主机名。iframe 使用同源测试宿主页。独立客户端使用预登记回环回调，明确指定跟随关联头。此项未覆盖业务应用自动选择视图、跨站 Cookie、多副本关联或全量审计。真实运行授权在产生后由管理员追加对象登记，未自动推导派工关系。

### 本地复验

在装有 backend/requirements.txt 与 Python SDK 的 Python 3.12 环境执行。第一组使用临时数据库、真实 Runtime 授权、模拟内省与生命周期观察，包含多受众原始 JWT、错误客户端、未映射、权限撤销、两个页面抢占、错值、取消、断线、超时、重复提交和回执查询。第二组复测隔离适配器。

```sh
cd backend
export PYTHONPATH=.:tests:../sdk/python/src:../adapters/platform-mcp/src
python -m unittest test_platform_access test_agent_targets test_runtime_principals
python -m unittest discover -s ../adapters/platform-mcp/tests
cd ../frontend
npm run build
npx eslint src/main.tsx src/PlatformAccess.tsx
```

隔离 Linux 容器中两组分别通过 22 和 10 项。前端构建与上述 ESLint 检查通过，Vite 对现有主应用大文件给出体积提示。

## DS-35-MCP 资源迁移与本轮验收

2026-12-16 · 关联 #35，适用 7997aa4 后资源端改动，依赖 [ADR 0016](../adr/0016-platform-resource-introspection.md)。维护、安全评审待认领。

跟随时，网关另传 X-Workbench-Gateway-Secret。每个资源独立生成至少 32 字节随机值，编码为十六进制，使用进程属主的 0600 文件。仅经受信 TLS 通道传递，公网代理剥离此头，禁止记录。未配置时关闭跟随。仅有公共 client_id 和页面标识将被拒绝，直连操作仍按工具权限校验。轮换前排空等待中的请求，两端同步换密。回退须恢复原资源授权服务、配置和对应应用版本，隔离会话并重新授权。

按上文环境运行第一组并追加 test_runtime_oauth_source、test_runtime_source_intake、test_runtime_oauth_sessions，67 项通过。第二组 10 项通过。模拟内省配合真实 SDK 服务验证不透明令牌、错误和多重受众、范围不足、过期、服务中断、双主体隔离、普通直办、伪造跟随拒绝、确认和断线。PlatformAccess.tsx ESLint 与前端构建通过，仍有大分块提示。真实身份源与浏览器联验另验。
