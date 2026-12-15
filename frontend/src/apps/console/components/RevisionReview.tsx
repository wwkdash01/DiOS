import {useState} from "react";
import {revisionApi, type RevisionCompatibility, RuntimeApiError} from "../../../api/runtime";
import {usePreferences} from "../../../lib/preferences";

export default function RevisionReview() {
  const {locale} = usePreferences();
  const l = (zh: string, en: string) => locale === "zh" ? zh : en;
  const [ref, setRef] = useState(""), [evidence, setEvidence] = useState("");
  const [current, setCurrent] = useState<RevisionCompatibility>();
  const [error, setError] = useState(""), [busy, setBusy] = useState(false);
  const observed = current?.qualification;
  async function review(action: "compatibility" | "observe" | "accept") {
    if (busy || !ref.trim()) return;
    setBusy(true); setError("");
    try {
      if (action === "accept") {
        if (!observed || observed.observed_stale || !evidence.trim()) return;
        setCurrent(await revisionApi.accept(ref.trim(), observed, evidence.trim()));
      } else setCurrent(await revisionApi[action](ref.trim()));
      setEvidence("");
    } catch (err) {
      setCurrent(undefined); setError(err instanceof RuntimeApiError ? err.code : "COMPATIBILITY_STATUS_UNKNOWN");
    } finally {setBusy(false);}
  }
  return <section className="studio-assistant revision-review">
    <h3>{l("执行版本与外部声明", "Revision and external declaration")}</h3>
    <p>{l("外部端点的声明观测不保证远端实现或模型可回滚。", "Declaration checks cannot guarantee rollback of a remote implementation or model.")}</p>
    <div className="studio-toolbar">
      <label>{l("执行版本引用","Revision reference")}<input value={ref} maxLength={160} disabled={busy} onChange={e => {setRef(e.target.value); setCurrent(undefined); setEvidence(""); setError("");}}/></label>
      <button disabled={busy || !ref.trim()} onClick={() => void review("compatibility")}>{l("查询版本兼容性","Check revision")}</button>
    </div>
    {current && <>
      <p>{current.state} · {current.implementation_visibility} · {l("实现回滚","Implementation rollback")} · {current.implementation_rollback}</p>
      <p><code>{current.implementation_digest || current.profile_digest}</code></p>
      {!current.implementation_digest && <button disabled={busy} onClick={() => void review("observe")}>{l("观测外部声明","Observe declaration")}</button>}
    </>}
    {observed && <>
      <p>v{observed.version} · <code>{observed.snapshot_digest}</code></p>
      <pre>{JSON.stringify(observed.snapshot, null, 2)}</pre>
      {observed.observed_stale ? <p role="alert">{observed.error || "COMPATIBILITY_OBSERVATION_STALE"}</p> :
        current?.state === "review_required" && <div className="studio-toolbar">
          <label>{l("核实依据","Review evidence")}<input value={evidence} disabled={busy} maxLength={1000} onChange={e => setEvidence(e.target.value)}/></label>
          <button disabled={busy || !evidence.trim()} onClick={() => void review("accept")}>{l("确认此声明摘要","Accept declaration digest")}</button>
        </div>}
    </>}
    {error && <p role="alert" className="studio-error">{error}</p>}
  </section>;
}
