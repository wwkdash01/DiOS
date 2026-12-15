import {useState} from "react";
import {api, operations, type Recovery} from "../../../api/os";
import {runtimeApi} from "../../../api/runtime";
import {usePreferences} from "../../../lib/preferences";
import type {Agent} from "../../../types";
import "./operations.css";

export default function CompatibilityPanel({agents}: {agents: Agent[]}) {
  const {locale} = usePreferences();
  const l = (zh: string, en: string) => locale === "zh" ? zh : en;
  const [recovery, setRecovery] = useState<Recovery>();
  const [page, setPage] = useState<Awaited<ReturnType<typeof operations.tasks>>>();
  const [offset, setOffset] = useState(0);
  const [profiles, setProfiles] = useState<string[]>([]);
  const [path, setPath] = useState("/a2a");
  const [card, setCard] = useState<Awaited<ReturnType<typeof operations.card>>>();
  const [binding, setBinding] = useState<Agent>();
  const [id, setId] = useState("");
  const [answer, setAnswer] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  async function run(action: () => Promise<void>) {
    if (busy) return;
    setBusy(true); setError(""); setAnswer("");
    try { await action(); }
    catch {setError(l("请求未完成，请核对权限与服务状态后刷新。","Request failed. Check access and service status before refreshing."));}
    finally {setBusy(false);}
  }
  async function load(start: number, reconcile = false) {
    setPage(undefined); setRecovery(undefined); setProfiles([]);
    const status = reconcile ? (await operations.reconcile()).status : await operations.recovery();
    setRecovery(status);
    setPage(await operations.tasks(start)); setOffset(start);
    setProfiles((await runtimeApi.profiles()).items.map(item => item.id));
  }
  function choose(value: string) {setBinding(undefined); setPath(value); setCard(undefined); setAnswer(""); setId("");}
  return <details className="os-operations compatibility">
    <summary>{l("兼容任务、恢复与 A2A 接入","Compatibility tasks, recovery and A2A")}</summary>
    <div className="ops-row">
      <button disabled={busy} onClick={() => void run(() => load(0))}>{l("读取恢复状态","Load recovery status")}</button>
      <button disabled={busy || !recovery} onClick={() => {
        if (window.confirm(l("对当前运行域执行一轮对账，最多处理 32 项？","Reconcile up to 32 items in this runtime scope?"))) void run(() => load(0, true));
      }}>{l("主动对账","Reconcile")}</button>
    </div>
    {recovery && <p role="status">{l("待对账","Pending")} {recovery.pending_executions} · {l("未决","Unresolved")} {recovery.unresolved_executions} · {l("未跟踪的活动任务","Untracked active tasks")} {recovery.untracked_active_tasks}</p>}
    {recovery?.items.map(item => <p key={item.task_id}><code>{item.task_id} · {item.state}</code>
      {item.error === "RUNTIME_OBSERVATION_ABSENT" && l(" · 未观测到实例，结果未确认。请先核对运行环境，避免重复投递。"," · Instance absent, outcome unknown. Check the runtime before resubmitting.")}</p>)}
    {page && <div>
      <p>{l("兼容任务","Compatibility tasks")} · {page.total}</p>
      {page.items.map(row => <div className="ops-row" key={row.id}>
        <code>{row.id} · {row.status}</code>
        <button disabled={busy} onClick={() => void run(async () => {
          const detail = await operations.task(row.id);
          const endpoint = "/a2a/agents/" + encodeURIComponent(detail.agent_id);
          choose(endpoint); setId(detail.id);
          setCard(await operations.card(endpoint));
          setAnswer(await operations.query(endpoint, detail.id));
        })}>{l("核对任务","Verify task")}</button>
      </div>)}
      {offset > 0 && <button disabled={busy} onClick={() => void run(() => load(offset - 10))}>{l("上一页","Previous")}</button>}
      {offset + 10 < page.total && <button disabled={busy} onClick={() => void run(() => load(offset + 10))}>{l("下一页","Next")}</button>}
    </div>}
    <div className="ops-row">
      <select aria-label="A2A" value={path} disabled={busy} onChange={event => choose(event.target.value)}>
        <option value="/a2a">{l("平台","Platform")}</option>
        {agents.map(a => <option key={a.id} value={"/a2a/agents/" + encodeURIComponent(a.id)}>Agent · {a.name}</option>)}
        {profiles.map(p => <option key={p} value={"/runtime/a2a/profiles/" + encodeURIComponent(p)}>Profile · {p}</option>)}
      </select>
      <button disabled={busy} onClick={() => void run(async () => {
        setCard(undefined); setBinding(undefined);
        const agent = agents.find(item => "/a2a/agents/" + encodeURIComponent(item.id) === path);
        if (agent) setBinding(await api.getAgent(agent.id));
        setCard(await operations.card(path));
      })}>{l("检查端点能力","Inspect capabilities")}</button>
    </div>
    {binding && <p>{binding.mode} · {binding.model || "—"} · MCP {binding.mcp_server_ids?.length || 0}</p>}
    {card && <p>{card.name} · v{card.version} · {l("流式","Streaming")} {String(!!card.capabilities.streaming)} · {l("推送","Push")} {String(!!card.capabilities.pushNotifications)} · Skills {card.skills?.map(s=>s.name).join(", ") || "—"}</p>}
    {path !== "/a2a" && <div className="ops-row">
      <input placeholder="Task ID" value={id} maxLength={160} disabled={busy} onChange={event => {setId(event.target.value); setAnswer("");}}/>
      <button disabled={busy || !id.trim()} onClick={() => void run(async () => setAnswer(await operations.query(path,id.trim())))}>tasks/get</button>
      {answer && <output>{answer}</output>}
    </div>}
    {error && <p role="alert">{error}</p>}
  </details>;
}
