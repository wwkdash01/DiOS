import {useRef, useState} from "react";
import {deploymentApi, type DeploymentView, RuntimeApiError} from "../../../api/runtime";
import {usePreferences} from "../../../lib/preferences";

export default function DeploymentRequest({row, changed}: {row?: DeploymentView; changed: () => void}) {
  const {locale} = usePreferences();
  const l = (zh: string, en: string) => locale === "zh" ? zh : en;
  const [name, setName] = useState(""), [revision, setRevision] = useState(""), [input, setInput] = useState('{"payload":{}}');
  const [busy, setBusy] = useState(false), [error, setError] = useState(""), [receipt, setReceipt] = useState("");
  const last = useRef<{body: string; key: string} | null>(null);
  const id = row?.deployment.id || name.trim();
  async function submit(rollback: boolean) {
    if (!id || busy || (!rollback && !revision.trim())) return;
    let probe;
    try {
      probe = JSON.parse(input);
      if (!probe || typeof probe !== "object" || Array.isArray(probe)) throw new Error();
    } catch {setError("INVALID_DEPLOYMENT_PROBE"); return;}
    const data = {id, revision_ref:rollback ? null : revision.trim(), rollback, probe_input:probe, expected_version:row?.deployment.version ?? 0};
    if (rollback && !window.confirm(l("申请回滚至上一可用版本并重新验证？","Request rollback to the previous version and revalidate?"))) return;
    const body = JSON.stringify(data);
    if (last.current?.body !== body) last.current = {body, key:crypto.randomUUID()};
    setBusy(true); setError(""); setReceipt("");
    try {
      const value = await deploymentApi.submit({...data, idempotency_key:last.current.key});
      setReceipt(value.deployment.id); changed();
    } catch (err) {
      setError(err instanceof RuntimeApiError ? err.code : "DEPLOYMENT_STATUS_UNKNOWN");
      changed();
    } finally {setBusy(false);}
  }
  return <details className="tr-approval-credentials deployment-request">
    <summary>{row ? l("申请变更或回滚","Change or roll back") : l("新建部署","New deployment")}</summary>
    <p>{l("已绑定环境的部署需通过评测与晋级审批。请求接收后请核验探测结果。","Bound environments require evaluation and promotion approval. Check probe results after submission.")}</p>
    {row ? <p>{row.deployment.id} · v{row.deployment.version}</p> :
      <label>{l("部署 ID","Deployment ID")}<input value={name} maxLength={160} disabled={busy} onChange={e => setName(e.target.value)}/></label>}
    <label>{l("部署版本引用","Deployment revision")}<input value={revision} maxLength={160} disabled={busy} onChange={e => setRevision(e.target.value)}/></label>
    <label>{l("探测输入 JSON","Probe input JSON")}<textarea aria-label={l("探测输入 JSON","Probe input JSON")} value={input} disabled={busy} rows={3} onChange={e => setInput(e.target.value)}/></label>
    <div className="tr-actions">
      <button disabled={busy || !id || !revision.trim()} onClick={() => void submit(false)}>{l("提交部署请求","Request deployment")}</button>
      {row?.status.previous_revision_id && <button disabled={busy} onClick={() => void submit(true)}>{l("申请回滚上一版本","Request previous version")}</button>}
    </div>
    {receipt && <p role="status">{l("已接收部署请求","Deployment request accepted")} · {receipt}</p>}
    {error && <p role="alert" className="tr-error">{error}</p>}
  </details>;
}
