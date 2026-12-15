# 独立工具审批的 MCP 适配

2026-12-15，基线 cc08e8c。[运行入口](platform-mcp.md)与[测试证据](evidence/independent-tool-decisions/README.md)。范围为授权业务应用中的独立操作人确认工具调用。外部 Issue、正式密钥托管和安全评审待登记。

## 权限与边界

已有工具账本按 Run、调用、版本和主体处理审批。适配器沿用 [AuthorizedTools](../../backend/app/services/runtime_access.py) 与 [ToolInvocations.decide](../../backend/app/runtime/tool_invocations.py)，不增加后端接口。独立操作人先在业务应用亲自检查参数和风险并点击允许或拒绝。业务后端核验当前登录人、近期认证、防重放交互和授权后签发短时决定。MCP 只可提交这个决定。模型无权选择结果、生成证明、指定 URL、凭据或操作人。签名只证明配置的业务应用作了该声明，真人交互的真实性依赖业务应用的认证和审计。该适配器没有工具派发或对账写权限。

| 工具 | 输入 | 原接口与返回 |
|---|---|---|
| dios_get_tool_decision | run_id、invocation_id | TaskClient.tool，返回当前版本、参数摘要、审批状态、到期时间和回执可用性 |
| dios_apply_tool_decision | 上述两项和 expected_version | 单次调用 POST /api/os/runtime/runs/{run_id}/tools/{invocation_id}/approval，返回同样的受限摘要 |

发现和执行均按 binding 的 controls 限制。预置旧配置无两项权限。应用和网关仍须分别限制工具、主体与实现版本。审批人需要固定 Runtime Principal 的 tool.read 和 tool.approve，建议只对被授权 Run 给对象权限。FileApprovers 另行配置相同 subject、scope、具体工具和独立凭据摘要。Runtime 复核它与运行发起 subject、actor 的独立性、资格、当前授权、等待状态与版本。网关调用凭据、Runtime Principal 凭据、审批凭据和业务应用签名密钥四者隔离。禁止全局管理员凭据。业务应用后端可用独立只读会话检查参数。

## 一次性部署

在现有[适配器配置](../../adapters/platform-mcp/README.md)一个独立审批人 binding 内合并以下片段。配置公钥为 Ed25519 原始 32 字节的小写十六进制文本。令牌摘要按文件原始字节计算。审批记录目录按主体隔离，业务应用可写，MCP 进程只读。使用同一受限 UID 的独立进程及只读挂载，审批记录与凭据文件权限 0600。固定绝对路径，无符号链接，挂载须支持同一文件系统内原子硬链接。私钥留在业务应用的签名设施。轮换时更新受控配置与独立审批目录，原公钥或原主体版本的记录失效。

```json
{
  "controls":["dios_get_tool_decision","dios_apply_tool_decision"],
  "approval":{
    "directory":"/run/decisions/member",
    "public_key":"<64 hex>",
    "approver_token_file":"/run/private/member-approver",
    "approver_token_sha256":"<64 hex>"
  }
}
```

## 已认证业务应用的最小接入

以下函数运行在独立业务应用后端。用户先用只读会话打开原始工具详情。应用保存原始快照，对明确展示的单次选择签发防伪交互标识。按钮处理器完成身份、近期认证、CSRF 和交互标识校验后，从服务器会话恢复对应账号、固定 Runtime 地址、原快照和可信决定。不得把这个处理器注册成 Agent 工具。示例中 account 和 confirmation 均为服务端对象。签名器支持 Ed25519 的 sign(bytes)。应用按既有用户映射获取只读 TaskClient 和审批人 Principal，禁止将浏览器请求字段直接作为身份。

```python
from dios_platform_mcp.human_decision import publish_decision, target

def after_human_confirmation(account, confirmation):
    reviewed = confirmation.reviewed
    if confirmation.subject != account.principal["subject"]:
        raise PermissionError
    current = account.reader.tool(reviewed["run_id"], reviewed["id"])
    if target(current) != target(reviewed):
        raise PermissionError
    publish_decision(
        directory=account.directory, signer=account.signer, origin=account.runtime_url,
        principal=account.principal, reviewed=current, decision=confirmation.decision,
    )
    return dict(run_id=current["run_id"], invocation_id=current["id"],
                expected_version=current["version"])
```

将返回的三个字段传给 dios_apply_tool_decision。decision 只能是 approved 或 denied。受信代码[发布记录](../../adapters/platform-mcp/src/dios_platform_mcp/human_decision.py)时，签名覆盖固定用途、精确地址、完整 Principal、Run、Attempt、工具、调用、参数摘要、版本、决定及有效期。证明最长 120 秒且不超过原调用期限。同一版本的文件不可覆盖。业务应用留存审核事实并负责归档已用或到期记录。若过期且仍待审批，归档后须重新提示真人确认，不得替旧记录自动续期。

适配器在发出请求前复读绑定、原调用状态、证明、审批人凭据和截止时间。证明时效约束适配器发起 POST 的时间。原 Runtime 在自身事务内继续核查调用期限和审批人资格，未新增签名解析。运行库 reason 保存决定正文摘要，业务应用应保留原始签名记录供审计。配置错误、签名错配、过期、撤权、并发冲突均不自动重试。响应丢失或 Worker 已立即消费批准时可能返回未确认，请按同一 Run 和调用查询当前状态。重复写由原版本条件控制。审批只改变审批状态，允许时进入 prepared，拒绝时进入 denied。执行和结果必须另查原工具回执。
