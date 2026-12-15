# ADR 0014 · 共享 Service 的单轮身份与停止

提议，2026-12-15。责任域为执行模块，独立安全与架构评审人待认领。关联 #33、#34、#56，范围归属待确认。依赖 [ADR 0007](0007-workload-authorization-and-e2ag-enforcement.md) 与 [Service 设计](../design/service-runs.md)。不取代既有 ADR。

## 背景与驱动

同一应用代表多人调用常驻 Agent。应用凭据只能确定应用，客户端给出的线程号不能证明归属。工具调用时权限可能已变。共享实例停机还会中断无关请求。完整历史由应用保管，DiOS 须能核实调用、权限与停止事实。

## 备选方案

- 为每人复制实例，运行成本随使用者增长，仍需逐次撤权。
- 使用静态工具凭据或让消息声明操作人，无法验证实际主体，拒绝采用。
- 使用既有受管实例与原生锁，扩展调用记录；调用期间由本机网关回查授权。增加数据库读写，但保留现有排空和故障语义。

## 决策

采用第三种方案。参考 [OIDC 主体](https://openid.net/specs/openid-connect-core-1_0.html#ClaimStability)、[JWT 受众与算法限制](https://www.rfc-editor.org/rfc/rfc8725)、[主体与执行方区分](https://www.rfc-editor.org/rfc/rfc8693) 和 [MCP 授权](https://modelcontextprotocol.io/specification/2025-06-18/basic/authorization)。当前协议使用应用签名断言和随机能力令牌，不声明完整 OIDC 登录或 OAuth 令牌交换兼容性。受信应用负责登录真实性。每轮用签名约束 Agent、应用、用户、线程、轮次和动作。服务端策略控制授予的引用，网关逐次校验。镜像不得直接使用平台配置外的业务凭据。

[AG-UI](https://docs.ag-ui.com/concepts/events) 的终态给出镜像声明的结果。DiOS 只请求关闭一条连接，未经确认的执行按 [已有恢复语义](../design/managed-service-recovery-10-30.md) 保留未知。上游真实终态可与停止请求同时出现。

## 后果与迁移

新增三个应用库表，旧 API 不迁移。保留既有准入与实例控制。仅支持同一控制主机共享数据库和锁目录。升级前排空、备份，回退保留新表。策略、密钥和网络隔离运维成本由部署方承担。代理链、凭据引用和未知业务结果都需要审计。

## 验证与复审

见[评审与证据](../design/review-service-runs.md)。多主机、镜像新增远端取消或引入 IdP 时须复审。人工安全接受、产品验收和发布决定仍待签核。

## 决议

未接受。评审人、日期和接受提交 SHA 待记录。
