import {useState} from "react";
import {RuntimeApiError, serviceTargets, type ServiceTarget} from "../../../api/runtime";
import {usePreferences} from "../../../lib/preferences";

export default function ServiceTargets() {
  const {locale} = usePreferences();
  const l = (zh: string, en: string) => locale === "zh" ? zh : en;
  const [ids, setIds] = useState<string[]>();
  const [target, setTarget] = useState<ServiceTarget>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  async function load(id?: string, change?: ServiceTarget) {
    if (busy) return;
    setBusy(true); setTarget(undefined); setError("");
    try {
      if (change) setTarget(await serviceTargets.align(change));
      else if (id) setTarget(await serviceTargets.read(id));
      else setIds((await serviceTargets.list()).items.map(item => item.agent_id));
    } catch (err) {
      setIds(undefined);
      setError(err instanceof RuntimeApiError ? err.code : "SERVICE_UNAVAILABLE");
    } finally {setBusy(false);}
  }
  return <details className="tr-card tr-authority service-targets">
    <summary>{l("获准服务与实例状态","Authorized services and instance status")}</summary>
    <p className="tr-muted">{l("仅可对齐已批准的模型和 Skill。运行中的服务须先排空。单轮停止由发起应用请求。","Align approved model and skills only. Drain active services first. The calling application handles turn cancellation.")}</p>
    <div className="tr-actions"><button disabled={busy} onClick={() => void load()}>{l("查询获准服务","List authorized services")}</button>
      {ids?.map(id => <button key={id} disabled={busy} onClick={() => void load(id)}>{id}</button>)}
      {ids?.length === 0 && <span>{l("没有获准服务","No authorized services")}</span>}</div>
    {error && <p role="alert" className="tr-error">{error}</p>}
    {target && <div className="tr-notice">
      <strong>{target.agent_id} · {target.runtime_state} · {target.healthy === null ? l("未确认就绪","Readiness unknown") :
        target.healthy ? l("健康检查通过","Health check passed") : l("健康检查失败","Health check failed")}</strong>
      <p>{l("模型","Model")} · {target.model}</p><p>Skills · {target.skills.join(", ") || "—"}</p>
      <p>{l("工具","Tools")} · {target.tools.join(", ") || "—"}</p>
      <code>SHA-256 · {target.profile_digest}</code>
      <p>{target.configured ? l("登记配置已对齐","Registration aligned") : l("登记配置未对齐","Registration differs")} · {l("尚未核验实例版本","Instance version unverified")}</p>
      {target.can_configure && !target.configured && ["absent","exited","dead"].includes(target.runtime_state) &&
        <button disabled={busy} onClick={() => {
          if (window.confirm(l("按显示的配置更新此服务的登记？","Align this service with the displayed configuration?"))) void load(target.agent_id, target);
        }}>{l("对齐登记配置","Align registration")}</button>}
    </div>}
  </details>;
}
