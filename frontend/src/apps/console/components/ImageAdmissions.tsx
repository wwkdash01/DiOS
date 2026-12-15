import {useRef, useState} from "react";
import {imageApi, RuntimeApiError, type ApprovedImage, type ImageAdmission} from "../../../api/runtime";
import {usePreferences} from "../../../lib/preferences";
import "./operations.css";

const reason = (error: unknown) => error instanceof RuntimeApiError ? error.code : "IMAGE_STATUS_UNKNOWN";

export function ApprovedImages() {
  const {locale} = usePreferences();
  const l = (zh: string, en: string) => locale === "zh" ? zh : en;
  const [rows, setRows] = useState<ApprovedImage[]>();
  const [next, setNext] = useState<string | null>(null);
  const [busy, setBusy] = useState(false), [error, setError] = useState("");
  async function read(after = "") {
    setRows(undefined); setNext(null); setBusy(true); setError("");
    try {
      const result = await imageApi.approved(after);
      setRows(result.items); setNext(result.next_after);
    } catch (err) {setError(reason(err));}
    finally {setBusy(false);}
  }
  return <details className="os-operations approved-images">
    <summary>{l("获准镜像与版本", "Approved images and versions")}</summary>
    <p>{l("仅显示当前可见的有效准入记录。实际启用版本请核对部署。", "Current authorized admissions only. Check deployment for the active revision.")}</p>
    <div className="ops-row">
      <button disabled={busy} onClick={() => void read()}>{l("查询获准镜像", "List approved images")}</button>
      {next && <button disabled={busy} onClick={() => void read(next)}>{l("下一页", "Next")}</button>}
    </div>
    {error && <p role="alert">{error}</p>}
    {rows?.length === 0 && <p>{l("暂无可见的获准镜像", "No approved images visible")}</p>}
    {rows?.map(item => <article key={item.id}>
      <strong>{item.id} · {item.profile_id} · v{item.version} · {item.platform}</strong>
      <p><code>{item.image}</code></p><p>Revision · <code>{item.revision_ref}</code></p>
      <p>{l("准入已通过，激活需另行审批。", "Admission passed. Activation requires separate approval.")}</p>
    </article>)}
  </details>;
}

export default function ImageAdmissions() {
  const {locale} = usePreferences();
  const l = (zh: string, en: string) => locale === "zh" ? zh : en;
  const [list, setList] = useState<Awaited<ReturnType<typeof imageApi.list>>>();
  const [item, setItem] = useState<ImageAdmission>();
  const [busy, setBusy] = useState(false), [error, setError] = useState("");
  const [history, setHistory] = useState(false), [version, setVersion] = useState("");
  const last = useRef<{body: string; key: string} | null>(null);
  async function load(action: () => Promise<ImageAdmission | undefined>, historical = false) {
    if (busy) return;
    setBusy(true); setError(""); setHistory(historical);
    try {setItem(await action());}
    catch (err) {setError(reason(err));}
    finally {setBusy(false);}
  }
  function page(after = "") {
    void load(async () => {
      setList(undefined); setVersion("");
      setList(await imageApi.list(after));
      return undefined;
    });
  }
  function submit(row: ImageAdmission, action: "start" | "retry" | "revoke") {
    if (history || busy || error) return;
    if (action === "revoke" && !window.confirm(l("撤销此镜像的准入？请另行核对在用版本。", "Revoke this admission? Review deployed versions separately."))) return;
    const body = JSON.stringify([row.id, row.version, action]);
    if (last.current?.body !== body) last.current = {body, key: crypto.randomUUID()};
    const key = last.current.key;
    void load(async () => {
      const updated = await imageApi.command(row, action, key);
      last.current = null;
      return updated;
    });
  }
  const labels: Record<string, string> = {
    available:l("可申请","Available"), queued:l("已排队","Queued"), running:l("验收中","Running"),
    passed:l("通过","Passed"), failed:l("失败","Failed"), inconclusive:l("证据不足","Inconclusive"), revoked:l("已撤销","Revoked"),
  };
  return <details className="os-operations image-admissions">
    <summary>{l("镜像准入", "Image admission")}</summary>
    <p>{l("从预登记候选中选择不可变镜像。验收由独立执行端完成，整组复验产生新版本。准入不会激活部署。", "Select a registered immutable image. An independent runner verifies it. Retrying creates a new full report. Admission does not activate a deployment.")}</p>
    <div className="ops-row">
      <button disabled={busy} onClick={() => page()}>{l("查询候选镜像", "List candidates")}</button>
      {list?.next_after && <button disabled={busy} onClick={() => page(list.next_after!)}>{l("下一页", "Next")}</button>}
    </div>
    {list?.items.length === 0 && <p>{l("暂无已登记候选", "No registered candidates")}</p>}
    {list?.items.map(row => <div className="ops-row" key={row.id}>
      <button disabled={busy} onClick={() => {setVersion(""); void load(() => imageApi.detail(row.id));}}>{row.id}</button>
      <code>{row.profile_id} · {row.image}</code>
    </div>)}
    {error && <p role="alert">{error} · {l("请刷新当前记录。", "Refresh the current record.")}</p>}
    {item && <article>
      <div className="ops-row">
        <button disabled={busy} onClick={() => void load(() => imageApi.detail(item.id))}>{l("刷新当前准入", "Refresh current admission")}</button>
        <label>{l("历史版本号", "History version")}<input type="number" min={1} value={version} onChange={e => setVersion(e.target.value)}/></label>
        <button disabled={busy || !Number.isSafeInteger(+version) || +version < 1} onClick={() => void load(() => imageApi.detail(item.id, +version), true)}>{l("查看历史记录", "View history")}</button>
      </div>
      {!error && <>
        <strong>{history && l("历史快照 · ", "Historical snapshot · ")}{item.id} · v{item.version} · {labels[item.state]} · {item.platform}</strong>
        <p>{item.image}</p><p>Revision · {item.revision_ref}</p><p>Profile · {item.profile_id} · {item.profile_digest}</p>
        {item.reason && <p>{item.reason}</p>}
        {item.report_digest && <p>{l("报告摘要","Report digest")} · <code>{item.report_digest}</code></p>}
        {item.finished_at && <p>{l("完成时间","Finished")} · {new Date(item.finished_at * 1000).toISOString()}</p>}
        {!history && <div className="ops-row">
          {item.state === "available" && <button disabled={busy} onClick={() => submit(item, "start")}>{l("发起验收","Start verification")}</button>}
          {item.retryable && <button disabled={busy} onClick={() => submit(item, "retry")}>{l("整组复验","Retry full suite")}</button>}
          {item.state === "passed" && <button disabled={busy} onClick={() => submit(item, "revoke")}>{l("撤销镜像准入","Revoke admission")}</button>}
        </div>}
        {item.cases.map(row => <details key={row.id}>
          <summary>{row.id} · {labels[row.state]} · {row.expected}</summary>
          {row.reason && <p>{row.reason}</p>}
          <pre className="tr-output">{JSON.stringify(row.evidence, null, 2)}</pre>
        </details>)}
      </>}
    </article>}
  </details>;
}
