# DS-33-HQIT 独立控制台身份

待评审 · 2026-12-16 · Runtime 维护与独立安全评审人待认领。关联 #33、#34，适用 b6c65f8 起的控制台改动。依赖 [OAuthSource](runtime-oauth-source-33.md) 与 [人员授权](platform-user-access.md)。

## 入口与权限

浏览器 → Nginx auth_request → OAuth2 Proxy + Valkey → Nginx 注入 Access Token → OAuthSource 每次内省 → 当前主体、对象和动作。代理 202 不能证明授权仍有效。禁止缓存内省成功结果。每个请求至少一次内省，长连接定期复核，按并发量为 IdP 预留容量。

使用 [代理示例](../../examples/runtime/browser-gateway/oauth2-proxy.cfg.example) 和同目录 Nginx 模板。hqit-IdP-OIDC 须支持指定机密客户端 API 授权。将登录回调精确登记，登录请求 openid profile dios.console，按实际访问令牌寿命设置更短的刷新间隔。sub 填入代理的 email 字段仅满足接口要求。API 只认发行方和 sub，拒绝未登记人员。登录客户端填 login_client_id。web.client_id 和独立 Secret 用于 /introspect 的 Basic 认证。单一 aud 必须等于 web.audience，实际 scope 必须包含 dios.console。拒绝 ID Token。代理 sign_out 仅清理本应用会话，统一注销需另走 IdP 确认流程。

原生 Runtime 任务入口另按来源登记配置 oauth2 内省资源端和 oauth_identity 的登录 client_id、issuer、subject、required_scopes（含 dios.console），保持来源存储、工作审批和工具外发复核。人员目录仅负责工作台，不能替代任务来源登记。刷新后的令牌不替换已绑定的工作来源。

## 恢复和验收

明确失效、过期和身份不符沿用撤权路径。内省超时、故障或缺少必要字段返回 AUTH_PROVIDER_UNAVAILABLE，保留原审批，恢复后复核。已发送但未确认的操作先核对回执和幂等键，禁止自动重发。检查到外发仍有时间差。

切换前备份目录、来源及代理配置，隔离新旧 Valkey 和 Cookie，按发行方重新核验 subject，停止旧入口后启用新配置。旧多受众凭据须重新授权。回退时恢复匹配的代码、目录、代理和身份源快照，重新登录，不混用旧令牌。无业务表迁移。

2026-12-16 隔离复测，Python 3.12、Authlib 1.9.10、MCP 1.30.0，从 backend 执行 `PYTHONPATH=.:tests python -m unittest test_platform_access test_runtime_oauth_source test_runtime_source_intake test_runtime_oauth_sessions test_agent_targets`，55 项通过。模拟内省，覆盖同票据失效、错误客户端、范围不足、字段缺失、多受众、审批后撤权、外发前撤权与故障恢复。Authlib 提示 httpx 适配器弃用。真实代理刷新、自然到期、换人和统一登出仍需部署联验。

补测绑定会话的来源。active 为真但缺少已绑定的 sid 或 auth_time 时保留来源并暂停，字段补齐后恢复，明确不匹配时撤销。test_runtime_oauth_source 和 test_runtime_oauth_sessions 共 33 项通过。

[独立身份服务与双资源联合复验](evidence/hqit-identity-20261216/README.md)记录浏览器、五分钟自然续签、错误恢复与发布检查。
