import { t as translateUI, languageTag } from "../../../lib/i18n";
import { useEffect, useRef, useState } from "react";
import { runtimeApi, toolApi, RuntimeApiError } from "../../../api/runtime";
import type { Attempt, ToolDetail, ToolInvocation } from "../../../api/runtime";

const states: Record<string, string> = {
  awaiting_approval: "待审批", prepared: "等待派发", dispatched: "已派发，等待结果",
  succeeded: "调用完成", failed: "工具返回失败", denied: "已拒绝", result_unknown: "结果待对账",
};
const errors: Record<string, string> = {
  INVALID_IDENTIFIER: "调用 ID 无效。",
  INVALID_TOOL_ARGUMENTS: "参数与工具登记的格式不匹配。",
  TOOL_NOT_AVAILABLE: "工具未登记或不可用。",
  AUTH_APPROVER_MISMATCH: "审批凭据与当前登录主体不匹配。",
  SESSION_CHANGED: "执行会话已变化，请核实当前轮次。",
  AUTH_PROVIDER_UNAVAILABLE: "身份服务暂不可用，请稍后重试。",
  AUTH_PRINCIPAL_REVOKED: "来源授权已失效，请重新获取授权。",
  AUTH_PRINCIPAL_EXPIRED: "来源授权已失效，请重新获取授权。",
  APPROVER_UNAUTHENTICATED: "审批凭据无效。", APPROVER_FORBIDDEN: "此审批人没有该工具的审批权限。",
  APPROVER_MUST_BE_INDEPENDENT: "需要由独立于任务发起者的审批人处理。",
  APPROVER_SEPARATE_CREDENTIAL_REQUIRED: "请输入独立审批凭据。",
  APPROVER_PROVIDER_REQUIRED: "尚未配置审批人。", VERSION_CONFLICT: "状态已更新，请刷新后确认。",
  AUTH_REVOKED: "工作授权已撤销。", STALE_OWNER: "原执行实例已失去所有权。",
  TOOL_AUTHORIZATION_EXPIRED: "本次调用授权已过期。", WORK_POLICY_CHANGED: "策略已变化，需要重新申请授权。",
  TOOL_RECEIPT_NOT_FOUND: "尚未收到本地回执，请保留原调用等待结果。",
  TOOL_RECEIPT_BINDING_MISMATCH: "回执与原调用身份不匹配，需人工核对。",
  TOOL_RECEIPT_CONFLICT: "回执与已记录结果冲突，需人工核对。",
  TOOL_DISPATCH_EVIDENCE_REQUIRED: "原调用派发证据不完整，暂不能恢复结果。",
  TOOL_REGISTRATION_CHANGED: "工具配置已变化，需要重新申请授权。",
  TOOL_APPROVAL_INVALIDATED: "审批资格已撤销，请重新申请并审批本次调用。",
  TOOL_NOT_DISPATCHED_RUN_TERMINAL: "任务已结束，本次工具调用未派发。原审批记录已保留。",
  DELEGATION_REVOKED: "委派授权已撤销，请重新获取授权。",
  DELEGATION_EXPIRED: "委派授权已过期，请重新获取授权。",
  DELEGATION_DENIED: "当前委派范围不包含这项操作。",
};

function ToolRequest({runId, attempt, tools, disabled, submitted, stale}: {
  runId: string; attempt: Attempt; tools: string[]; disabled: boolean; submitted: () => void; stale: (code: string) => void;
}) {
  const [tool, setTool] = useState("");
  const [args, setArgs] = useState("{}");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const last = useRef<{body: string; key: string} | null>(null);
  async function create() {
    if (busy || disabled || !attempt.session_id || !tool.trim()) return;
    let input;
    try {
      input = JSON.parse(args);
      if (!input || typeof input !== "object" || Array.isArray(input)) throw new Error();
    } catch {
      setError("调用参数必须是 JSON 对象。");
      return;
    }
    const data = {attempt_id: attempt.id, session_id: attempt.session_id, tool_id: tool.trim(), arguments: input};
    const body = JSON.stringify(data);
    if (last.current?.body !== body) last.current = {body, key: crypto.randomUUID()};
    setBusy(true); setError("");
    try {
      await toolApi.create(runId, {...data, idempotency_key: last.current.key});
      last.current = null; setArgs("{}"); submitted();
    } catch (e) {
      if (e instanceof RuntimeApiError) stale(e.code);
      setError(e instanceof RuntimeApiError ? errors[e.code] || e.code : "请求中断。请查询当前状态后再重试。");
    } finally { setBusy(false); }
  }
  return <details className="tr-approval-credentials">
    <summary>{translateUI("申请工具调用")}</summary>
    <p className="tr-muted">{translateUI("填写已登记的工具 ID。建议来自本任务最近的调用记录，实际可用范围由当前授权决定。")}</p>
    <p>{translateUI("执行轮次")} <code>{attempt.id}</code></p>
    <label>{translateUI("工具 ID")}<input list="recent-tools" value={tool} maxLength={160} onChange={e => setTool(e.target.value)} disabled={busy}/></label>
    <datalist id="recent-tools">{tools.map(name => <option key={name} value={name}/>)}</datalist>
    <label>{translateUI("调用参数（JSON）")}<textarea aria-label={translateUI("调用参数（JSON）")} rows={3} value={args} onChange={e => setArgs(e.target.value)} disabled={busy}/></label>
    <button disabled={disabled || busy || !tool.trim()} onClick={() => void create()}>{translateUI("提交调用申请")}</button>
    {error && <p className="tr-error" role="alert">{translateUI(error)}</p>}
  </details>;
}

function ToolLookup({runId, items}: {runId: string; items: ToolInvocation[]}) {
  const [id, setId] = useState("");
  const [value, setValue] = useState<ToolDetail>();
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  async function load() {
    if (busy || !id.trim()) return;
    setBusy(true); setError(""); setValue(undefined);
    try { setValue(await toolApi.detail(runId, id.trim())); }
    catch (e) { setError(e instanceof RuntimeApiError ? e.code : "请求中断。请查询当前状态后再重试。"); }
    finally { setBusy(false); }
  }
  async function download(artifact: string) {
    setBusy(true); setError("");
    try { await runtimeApi.download(runId, artifact); }
    catch (e) { setError(e instanceof RuntimeApiError ? e.code : "请求中断。请查询当前状态后再重试。"); }
    finally { setBusy(false); }
  }
  const result = value?.result_object_ref;
  return <div className="tr-approval-credentials">
    <label>{translateUI("调用 ID")}<input list="recent-calls" value={id} disabled={busy} onChange={e => {setId(e.target.value); setValue(undefined);}}/></label>
    <datalist id="recent-calls">{items.map(item => <option key={item.id} value={item.id}>{item.tool_id}</option>)}</datalist>
    <button onClick={() => void load()} disabled={busy || !id.trim()}>{translateUI("查询调用凭证")}</button>
    {error && <p className="tr-error" role="alert">{translateUI(error)}</p>}
    {value && <article className="tr-tool-item" aria-label={translateUI("调用凭证")}>
      <strong>{value.tool_id} · {translateUI(states[value.state] || value.state)} · v{value.version}</strong>
      <p>{translateUI("执行轮次")} <code>{value.attempt_id}</code></p>
      <p>{translateUI(value.receipt_available ? "已记录本地回执" : "暂无本地回执")}</p>
      {result && <p>{translateUI("结果产物 ID")} <code>{result.id}</code>{" "}
        <button disabled={busy} onClick={() => void download(result.id)}>{translateUI("下载工具结果")}</button></p>}
      {value.evidence.map((e, i) => <p key={i}>{new Date(e.created_at * 1000).toLocaleString(languageTag())} · {e.stage} · {e.decision.decision} · {e.decision.reason_codes.join(", ")}</p>)}
    </article>}
  </div>;
}

function Approval({disabled, decide}: {disabled: boolean; decide: (action: "approved" | "denied", token: string, reason: string) => void}) {
  const [token, setToken] = useState(""); const [reason, setReason] = useState("");
  function send(action: "approved" | "denied") {
    if (!disabled && token) { decide(action, token, reason); setToken(""); }
  }
  return <div className="tr-approval-credentials">
    <label>{translateUI("独立审批凭据")}<input type="password" autoComplete="off" value={token} onChange={e => setToken(e.target.value)} disabled={disabled} /></label>
    <label>{translateUI("审批说明")}<textarea value={reason} onChange={e => setReason(e.target.value)} maxLength={2000} rows={2} disabled={disabled} /></label>
    <div className="tr-actions">
      <button disabled={disabled || !token} onClick={() => send("approved")}>{translateUI("批准本次调用")}</button>
      <button disabled={disabled || !token} onClick={() => send("denied")}>{translateUI("拒绝")}</button>
    </div>
  </div>;
}

export default function ToolActions({ runId, active, attempt, canApprove, operator }: { runId: string; active: boolean; attempt?: Attempt; canApprove: boolean; operator: boolean }) {
  const [items, setItems] = useState<ToolInvocation[]>([]);
  const [message, setMessage] = useState(""); const [failure, setFailure] = useState("");
  const [busy, setBusy] = useState(""); const [refresh, setRefresh] = useState(0);
  const [lost, setLost] = useState<string>();
  function stale(code: string) {
    if (code === "STALE_OWNER") {setLost(attempt?.id); setFailure(errors[code]);}
  }
  const available = active && !!attempt && lost !== attempt.id;
  const [limited, setLimited] = useState(false); const [fresh, setFresh] = useState(false);
  useEffect(() => {
    const controller = new AbortController(); let timer: ReturnType<typeof setTimeout>;
    setItems([]); setFresh(false); setFailure("");
    async function poll() {
      try {
        const result = await toolApi.list(runId, controller.signal);
        if (controller.signal.aborted) return;
        setItems(previous => result.items.map(item => {
          const saved = previous.find(x => x.id === item.id);
          return saved && saved.version > item.version ? saved : item;
        }));
        setLimited(result.at_limit); setFresh(true);
        setMessage(result.migration_required ? "工具调用账本待初始化。" : "");
      } catch (error) {
        if (controller.signal.aborted) return;
        setFresh(false);
        setMessage(error instanceof RuntimeApiError && error.code === "TOOL_GATE_NOT_CONFIGURED"
          ? "工具授权入口尚未启用。" : "工具调用状态更新中断，请刷新后操作。");
      }
      if (!controller.signal.aborted) timer = setTimeout(poll, 3000);
    }
    void poll(); return () => { controller.abort(); clearTimeout(timer); };
  }, [runId, refresh]);

  async function act(item: ToolInvocation, action: "approved" | "denied" | "dispatch" | "reconcile" | "recover", credential = "", reason = "") {
    if (busy) return;
    setBusy(item.id); setFailure("");
    try {
      const result = action === "dispatch" ? await toolApi.dispatch(runId, item)
        : action === "reconcile" ? await toolApi.reconcile(runId, item)
        : action === "recover" ? await toolApi.recover(runId, item)
        : await toolApi.approve(runId, item, action, credential, reason);
      setItems(previous => previous.map(x => x.id === result.id && result.version >= x.version ? result : x));
    } catch (error) {
      if (error instanceof RuntimeApiError) stale(error.code);
      setFailure(error instanceof RuntimeApiError ? errors[error.code] || translateUI("操作未完成：{0}", [error.code])
        : "连接中断。派发结果请刷新查询。");
    } finally { setBusy(""); }
  }
  const current = (item: ToolInvocation) => available && !!attempt?.session_id && item.attempt_id === attempt.id && item.session_id === attempt.session_id;
  const pending = items.some(x => x.state === "awaiting_approval" && !x.expired);
  return <section className="tr-card tr-tools">
    <div className="tr-section-title"><h3>{translateUI("工具调用与审批")}</h3><button onClick={() => setRefresh(x => x + 1)} disabled={!!busy}>{translateUI("刷新")}</button></div>
    {message && <p className="tr-notice" role="status">{translateUI(message)}</p>}
    {failure && <p className="tr-error" role="alert">{translateUI(failure)}</p>}
    {!available && pending && <p className="tr-notice" data-testid="inactive-approval">{translateUI("工作已结束或授权不可用，未完成的审批申请已保留。")}</p>}
    {!items.length && !message && <p className="tr-muted">{translateUI("本任务暂无工具调用申请。")}</p>}
    {operator && available && attempt?.session_id && !message && <ToolRequest key={JSON.stringify([attempt.id, attempt.session_id])}
      runId={runId} attempt={attempt} tools={[...new Set(items.map(item => item.tool_id))]}
      disabled={!fresh || !!busy} stale={stale} submitted={() => setRefresh(x => x + 1)} />}
    {fresh && !message && <ToolLookup runId={runId} items={items} />}
    {items.map(item => <article key={item.id} className="tr-tool-item">
      <div className="tr-section-title"><strong>{item.tool_id}</strong><span className="tr-badge">{translateUI(item.reason === "TOOL_NOT_DISPATCHED_RUN_TERMINAL" ? "任务已结束，未派发" : item.approval_state === "invalidated" ? "审批已失效" : !current(item) && item.state === "awaiting_approval" ? "未完成审批（历史）" : states[item.state] || item.state)}</span></div>
      <code>{item.id}</code>
      <p>{item.permission.action} · {item.permission.resource_id} · {item.permission.resource_version}</p>
      <details><summary>{translateUI("查看调用参数")}</summary><pre className="tr-output">{JSON.stringify(item.arguments, null, 2)}</pre></details>
      <p className="tr-muted">{translateUI("有效至")}{translateUI(new Date(item.expires_at * 1000).toLocaleString(languageTag()))}{translateUI(item.expired ? " · 已过期" : "")}
        {translateUI(item.approver ? translateUI(" · 审批人 {0}", [item.approver]) : "")}</p>
      {item.approval_reason && <p>{item.approval_reason}</p>}
      {item.reason && <p className="tr-muted">{translateUI(errors[item.reason] || item.reason)}</p>}
      {item.receipt_available && ["dispatched", "result_unknown"].includes(item.state) && <p className="tr-muted">{translateUI("已保留本地回执，可校验并恢复原调用结果。")}</p>}
      {(item.state === "result_unknown" || item.dispatch_overdue) && <p className="tr-notice">{translateUI("原调用结果待确认，请保留原调用记录并核对上游结果。")}</p>}
      {canApprove && current(item) && !item.expired && item.state === "awaiting_approval" &&
        <Approval key={item.version} disabled={!!busy || !fresh} decide={(action, token, reason) => void act(item, action, token, reason)} />}
      <div className="tr-actions">
        {operator && current(item) && !item.expired && item.state === "prepared" && <button disabled={!!busy || !fresh} onClick={() => void act(item, "dispatch")}>{translateUI("派发本次调用")}</button>}
        {operator && item.receipt_available && ["dispatched", "result_unknown"].includes(item.state) && <button disabled={!!busy || !fresh} onClick={() => void act(item, "recover")}>{translateUI("校验并恢复回执")}</button>}
        {operator && item.dispatch_overdue && <button disabled={!!busy || !fresh} onClick={() => void act(item, "reconcile")}>{translateUI("登记为待对账")}</button>}
      </div>
    </article>)}
    {limited && <p className="tr-muted">{translateUI("显示最近 50 次调用。可按调用 ID 查询历史详情。")}</p>}
  </section>;
}
