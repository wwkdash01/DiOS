import {useState} from "react";
import {operations} from "../../../api/os";
import {adoptionApi, RuntimeApiError, upgrade, type AdoptionPlan, type UpgradeStatus} from "../../../api/runtime";
import {usePreferences} from "../../../lib/preferences";
import "./operations.css";

function Adoption({draining}: {draining: boolean}) {
  const {locale} = usePreferences();
  const l = (zh: string, en: string) => locale === "zh" ? zh : en;
  const [task, setTask] = useState(""), [native, setNative] = useState(""), [workspace, setWorkspace] = useState("");
  const [plan, setPlan] = useState<AdoptionPlan>(), [confirmed, setConfirmed] = useState(false);
  const [reason, setReason] = useState(""), [receipt, setReceipt] = useState("");
  const [busy, setBusy] = useState(false), [error, setError] = useState("");
  const source = {task_id:task.trim(), native_id:native.trim(), workspace: workspace.trim() || undefined};
  function reset() {setPlan(undefined); setConfirmed(false); setReason(""); setReceipt(""); setError("");}
  async function submit(apply: boolean) {
    if (busy) return;
    setBusy(true); setError("");
    try {
      if (!apply) {reset(); setPlan(await adoptionApi.preview(source));}
      else if (draining && plan && !plan.new_grants && confirmed && reason.trim()) {
        const result = await adoptionApi.apply(source, plan.digest, reason.trim(), confirmed);
        reset();
        if (result.adopted) setReceipt(result.task_id);
      }
    } catch (err) {
      reset();
      setError(err instanceof RuntimeApiError ? err.code : "ADOPTION_STATUS_UNKNOWN");
    } finally {setBusy(false);}
  }
  return <details className="os-operations adoption">
    <summary>{l("接管存量执行", "Adopt existing execution")}</summary>
    <p>{l("接管须处于排空状态。只接管核实过的原任务进程，不授予新权限。", "Adoption requires draining and a verified original task process. No new grants are issued.")}</p>
    <div className="tr-approval-credentials">
      <label>{l("原任务 ID","Original task ID")}<input disabled={busy} value={task} maxLength={32} onChange={e => {reset(); setTask(e.target.value);}}/></label>
      <label>{l("原容器完整 ID","Full original container ID")}<input disabled={busy} value={native} maxLength={64} onChange={e => {reset(); setNative(e.target.value);}}/></label>
      <label>{l("原工作区（可选）","Original workspace (optional)")}<input disabled={busy} value={workspace} maxLength={4096} onChange={e => {reset(); setWorkspace(e.target.value);}}/></label>
    </div>
    <button disabled={busy || !task.trim() || !/^[a-f0-9]{64}$/.test(native.trim())} onClick={() => void submit(false)}>{l("预览接管", "Preview adoption")}</button>
    {plan && <>
      <p>{plan.record.scope} · {plan.record.source} · {plan.record.task_id} · {plan.observation.state}</p>
      <p>{l("核对摘要", "Review digest")} · <code>{plan.digest}</code></p>
      {plan.record.cancel_requested && <p>{l("已有取消请求", "Cancellation requested")}</p>}
      {!draining && <p>{l("请先核对排空状态。","Check drain status first.")}</p>}
      <div className="ops-row">
        <label>{l("接管理由","Reason for adoption")}<input disabled={busy} value={reason} maxLength={2000} onChange={e => setReason(e.target.value)}/></label>
        <label><input type="checkbox" disabled={busy || !draining} checked={confirmed} onChange={e => setConfirmed(e.target.checked)}/>{l("已确认原控制端停止写入", "Original controller is quiesced")}</label>
        <button disabled={busy || !draining || plan.new_grants || !confirmed || !reason.trim()} onClick={() => void submit(true)}>{l("执行接管","Adopt execution")}</button>
      </div>
    </>}
    {receipt && <p role="status">{l("已接管原执行","Existing execution adopted")} · {receipt}</p>}
    {error && <p role="alert">{error}</p>}
  </details>;
}

export default function UpgradePanel() {
  const {locale} = usePreferences();
  const l = (zh: string, en: string) => locale === "zh" ? zh : en;
  const [status, setStatus] = useState<UpgradeStatus>();
  const [error, setError] = useState(""), [busy, setBusy] = useState(false);
  async function act(action: Parameters<typeof upgrade>[0] | "reconcile", prompt?: string) {
    if (busy || (prompt && !window.confirm(prompt))) return;
    setBusy(true); setError("");
    try {
      if (action === "reconcile") await operations.reconcile();
      setStatus(await upgrade(action === "reconcile" ? "status" : action, status));
    } catch (err) {
      setStatus(undefined);
      setError(err instanceof RuntimeApiError ? err.code : "UPGRADE_STATUS_UNKNOWN");
    } finally {setBusy(false);}
  }
  return <details className="os-operations upgrade-panel">
    <summary>{l("升级排空与接管","Upgrade drain and adoption")}</summary>
    <p>{l("核对当前运行域。排空阻止新接单。恢复接单将结束排空，未决请求仍须对账。","Check the scope. Draining blocks new work. Resuming ends the drain. Outstanding requests still need reconciliation.")}</p>
    <button disabled={busy} onClick={() => void act("status")}>{l("查询升级状态","Check upgrade status")}</button>
    {error && <p role="alert">{error} · {l("状态未确认，请重新查询。","State unconfirmed. Check again.")}</p>}
    {status && <>
      <p><strong>{status.scope} · {status.mode} · v{status.revision}</strong> · {status.observed_at}</p>
      <p>{l("核验范围","Coverage")} · {status.coverage.join(", ")} · {l("活动任务","Active tasks")} {status.active_protocol_tasks} · {l("未决执行","Unresolved executions")} {status.recovery.unresolved_executions} · {l("未跟踪任务","Untracked tasks")} {status.recovery.untracked_active_tasks}</p>
      <p>{l("活动请求","Active calls")} {status.active_service_calls} · {l("未知请求","Unknown calls")} {status.unknown_service_calls} · {l("服务","Services")} {status.services.length}</p>
      {status.service_calls.map(call => <p key={call.id}><code>{call.id} · {call.agent_id} · {call.state} · {call.error}</code> · {call.result_applied ? l("已应用回执","Receipt applied") : call.result_complete ? l("有完整回执","Complete receipt") : l("缺少完整回执","Complete receipt missing")}</p>)}
      {status.service_calls.length < status.active_service_calls + status.unknown_service_calls && <p>{l("仅展示前 32 条","Only the first 32 calls are shown")}</p>}
      {status.kernel && <p>Kernel · {status.kernel.mode} · {status.kernel.error || "v" + status.kernel.revision}
        {" · "}{l("活动执行","Active attempts")} {status.kernel.active_attempts ?? "?"} · {l("待对账","Unresolved")} {status.kernel.reconciliation_required ?? "?"}
        {" · "}{l("工具调用中","Tools in flight")} {status.kernel.tool_calls_inflight ?? "?"} · {l("结果未知","Unknown results")} {status.kernel.tool_results_unknown ?? "?"}</p>}
      {status.mode === "draining" && <p className="tr-notice">{status.ready_for_cutover ? l("已具备切换条件，尚未切换版本。","Ready for cutover. No version change yet.") : l("切换受阻，请核对未决请求与服务。","Cutover blocked. Review outstanding requests and services.")}</p>}
      <div className="ops-row">
        {["running","draining"].includes(status.mode) && <button disabled={busy} onClick={() => void act("drain", l("开始或重试排空，停止接收新任务？","Begin or retry draining and stop new admissions?"))}>{l("发起排空","Begin drain")}</button>}
        <button disabled={busy} onClick={() => void act("reconcile", l("对当前运行域的任务和服务回执执行一轮对账？","Reconcile tasks and service receipts for this scope?"))}>{l("核对任务与服务回执","Reconcile tasks and service receipts")}</button>
        {status.mode === "draining" && <>
          <button disabled={busy || !status.ready_to_stop_services} onClick={() => void act("settle-services", l("停止当前运行域中已排空的服务？","Stop drained services in this scope?"))}>{l("停止已排空服务","Stop drained services")}</button>
          <button disabled={busy || (!!status.kernel && status.kernel.revision == null)} onClick={() => void act("resume", l("结束本次排空并恢复接单？","End this drain and resume admissions?"))}>{l("恢复接单","Resume admissions")}</button>
        </>}
      </div>
    </>}
    <Adoption key={status?.revision} draining={!busy && status?.mode === "draining"}/>
  </details>;
}
