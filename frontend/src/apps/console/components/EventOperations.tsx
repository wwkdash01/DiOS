import {useState} from "react";
import {api, operations, type PendingEvent} from "../../../api/os";
import {usePreferences} from "../../../lib/preferences";
import type {EventActivityOverview, EventLog} from "../../../types";
import "./operations.css";

export default function EventOperations({reload}: {reload: () => void}) {
  const {locale} = usePreferences();
  const l = (zh:string, en:string) => locale === "zh" ? zh : en;
  const [pending, setPending] = useState<PendingEvent[]>();
  const [metrics, setMetrics] = useState<Record<string, number>>();
  const [selected, setSelected] = useState<{approval: PendingEvent; event: EventLog}>();
  const [reason, setReason] = useState("");
  const [status, setStatus] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  async function run(fn: () => Promise<void>) {
    if (busy) return;
    setBusy(true); setError(""); setStatus("");
    try { await fn(); }
    catch {setError(l("请求未完成，请刷新并确认当前审批状态。","Request failed. Refresh and verify approval status."));}
    finally {setBusy(false);}
  }
  async function load() {
    setPending(undefined); setMetrics(undefined); setSelected(undefined); setReason("");
    setMetrics((await operations.metrics()).counters);
    setPending(await operations.pending());
  }
  function decide(choice: "approved" | "rejected") {
    if (!selected || !window.confirm(l("确认处理事件 ","Confirm event ") + selected.event.id + " · " + choice + "?")) return;
    void run(async () => {
      setSelected(undefined);
      const result = await operations.decide(selected.approval.id, choice, reason.trim());
      setStatus(result.event_log_id + " · " + result.status);
      reload();
      await load();
    });
  }
  return <details className="os-operations event-operations">
    <summary>{l("事件审批与指标","Event approvals and metrics")}</summary>
    <p>{l("以控制台操作员记录决定，标识为 console-operator。此处不验证独立审批人。通过后会继续投递。","Decisions are recorded as console-operator without independent approver verification. Approval resumes delivery.")}</p>
    <button disabled={busy} onClick={() => void run(load)}>{l("刷新审批与指标","Refresh approvals and metrics")}</button>
    {metrics && <p>{l("本进程接收","Received in this process")} {metrics.events_received} · {l("投递","Dispatched")} {metrics.events_dispatched}
      {" · "}{l("失败","Failed")} {metrics.events_failed} · {l("重试","Retried")} {metrics.events_retried}</p>}
    {pending && <div className="ops-row">
      <span>{l("待审批","Pending")} · {pending.length}</span>
      {pending.map(item => <button key={item.id} disabled={busy} onClick={() => void run(async () => {
        setSelected(undefined); setReason("");
        const event = await api.getEvent(item.event_log_id);
        if (event.id !== item.event_log_id || event.status !== "approval_required") throw new Error();
        setSelected({event,approval:item});
      })}>{item.event_log_id}</button>)}
    </div>}
    {selected && <div>
      <code>{selected.event.id} · {selected.event.source} · {selected.event.event_type}</code>
      <p>{selected.event.subject} · {l("目标","Targets")} {selected.event.matched_agent_ids.join(", ") || "—"}</p>
      <p>{l("到期时间","Expires")} · {selected.approval.expires_at}</p>
      <details><summary>{l("核对事件内容","Review event payload")}</summary>
        <pre className="tr-source">{JSON.stringify(selected.event.cloud_event,null,2)}</pre></details>
      <div className="ops-row">
        <input placeholder={l("决定理由","Decision reason")} value={reason} onChange={event => setReason(event.target.value)} />
        <button disabled={busy} onClick={() => decide("approved")}>{l("通过事件","Approve event")}</button>
        <button className="btn-danger" disabled={busy} onClick={() => decide("rejected")}>{l("拒绝事件","Reject event")}</button>
      </div>
    </div>}
    {status && <p role="status">{status}</p>}
    {error && <p role="alert">{error}</p>}
  </details>;
}

export function EventActivity({id}: {id:string}) {
  const {locale} = usePreferences();
  const [detail, setDetail] = useState<EventActivityOverview>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(false);
  async function load() {
    setBusy(true); setError(false); setDetail(undefined);
    try {setDetail(await api.getEventActivityOverview(id));}
    catch {setError(true);}
    finally {setBusy(false);}
  }
  return <div className="ops-row event-activity">
    <button className="btn-sm" disabled={busy} onClick={() => void load()}>{locale === "zh" ? "查询关联活动" : "Load activity"}</button>
    {error && <span role="alert">{locale === "zh" ? "活动读取失败" : "Activity unavailable"}</span>}
    {detail && <span>{detail.items.length} · {detail.status}</span>}
    {detail?.items.map(item => <code key={item.task_id}>{item.agent_name} · {item.task_id} · {item.status} · {item.duration_ms} ms</code>)}
  </div>;
}
