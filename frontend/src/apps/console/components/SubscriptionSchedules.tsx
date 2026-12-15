import { useEffect, useRef, useState } from "react";
import { cronApi, RuntimeApiError } from "../../../api/runtime";
import type { CronOccurrence, SubscriptionSchedule } from "../../../api/runtime";
import { t } from "../../../lib/i18n";

function message(error: unknown) {
  if (!(error instanceof RuntimeApiError)) return t("请求中断。请查询当前状态后再重试。");
  if (error.code === "SCHEDULE_ORIGINAL_DELIVERY_REQUIRES_RECONCILIATION") return t("已有派发记录，请先核对原任务。");
  return t("操作未完成：{0}", [error.code]);
}

const states: Record<string, string> = {
  pending: "待派发", buffered: "合并等待", dead_letter: "待处理", discarded: "已跳过", expired: "超出补发窗口",
  succeeded: "执行完成", denied: "已拒绝", cancelled: "已取消", running: "执行已接收", approval_required: "待审批",
};

function Occurrence({item}: {item: CronOccurrence}) {
  return <div className="tr-schedule-occurrence">
    <strong>{t(states[item.state] || item.state)}</strong> · {item.first_due}
    {item.last_due !== item.first_due && <> — {item.last_due}</>}
    {item.trigger_count !== null && <> · {t("合并 {0} 次触发", [item.trigger_count])}</>}
    <p>{item.id} · {t("派发尝试 {0} 次", [item.attempts])}</p>
    {item.error && <p className="tr-notice">{item.error}</p>}
    {item.next_retry_at && <p>{t("· 下次重试")}{item.next_retry_at}</p>}
    {item.resolution?.entries?.map((entry, i) => <p key={i}>{entry.at} · {t(entry.action === "retry" ? "重试派发" : "跳过本轮")} · {entry.reason}</p>)}
  </div>;
}

function Resolve({item, changed, stale}: {item: CronOccurrence; changed: () => void; stale: boolean}) {
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const last = useRef<{content: string; key: string} | null>(null);
  const disabled = busy || stale || !reason.trim();
  async function resolve(action: "retry" | "discard") {
    if (disabled) return;
    setBusy(true); setError("");
    const content = JSON.stringify([item.id, action, reason.trim()]);
    if (last.current?.content !== content) last.current = {content, key: crypto.randomUUID()};
    try {
      await cronApi.resolve(item.id, action, reason.trim(), last.current.key);
      setReason(""); changed();
    } catch (e) { setError(message(e)); changed(); }
    finally { setBusy(false); }
  }
  return <>
    <label>{t("操作原因")}<input value={reason} maxLength={2000} onChange={e => setReason(e.target.value)} disabled={busy}/></label>
    <div className="tr-actions">
      <button disabled={disabled} onClick={() => void resolve("retry")}>{t("重试派发")}</button>
      <button disabled={disabled} onClick={() => void resolve("discard")}>{t("跳过本轮")}</button>
    </div>
    {error && <p role="alert" className="tr-error">{error}</p>}
  </>;
}

function Row({row, changed, stale}: {row: SubscriptionSchedule; changed: () => void; stale: boolean}) {
  const [before, setBefore] = useState<string | null>(null);
  const [history, setHistory] = useState<{items: CronOccurrence[]; next_cursor: string | null}>();
  const [error, setError] = useState("");
  useEffect(() => {
    if (before === null) return;
    const controller = new AbortController();
    cronApi.history(row.subscription_id, before, controller.signal).then(result => {
      if (!controller.signal.aborted) {setHistory(result); setError("");}
    }).catch(e => {if (!controller.signal.aborted) setError(message(e));});
    return () => controller.abort();
  }, [row, before]);
  return <article className="tr-schedule">
    <div className="tr-section-title"><h4>{row.subscription_id}</h4><span className="tr-badge">{t(row.enabled ? "已启用" : "已暂停")}</span></div>
    {row.next_due && <p>{t("下次触发：")}{row.next_due}</p>}
    {row.error && <p className="tr-notice">{row.error}</p>}
    {row.active && <Occurrence item={row.active}/>}
    {row.active?.state === "dead_letter" && <Resolve key={row.active.id} item={row.active} changed={changed} stale={stale}/>}
    {row.buffered && <Occurrence item={row.buffered}/>}
    <button onClick={() => setBefore(before === null ? "" : null)}>{t(before === null ? "触发历史" : "收起触发历史")}</button>
    {before !== null && <>
      {error && <p role="alert" className="tr-error">{error}</p>}
      {history?.items.length === 0 && <p>{t("暂无触发记录")}</p>}
      {history?.items.map(item => <Occurrence key={item.id} item={item}/>)}
      {before && <button onClick={() => setBefore("")}>{t("返回最新")}</button>}
      {history?.next_cursor && <button onClick={() => setBefore(history.next_cursor)}>{t("更早的触发")}</button>}
    </>}
  </article>;
}

export default function SubscriptionSchedules() {
  const [rows, setRows] = useState<SubscriptionSchedule[]>();
  const [error, setError] = useState("");
  const [revision, setRevision] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    async function poll() {
      try {
        const result = await cronApi.list(controller.signal);
        if (!controller.signal.aborted) {setRows(result); setError("");}
      } catch (e) {if (!controller.signal.aborted) setError(message(e));}
      if (!controller.signal.aborted) timer = setTimeout(poll, 5000);
    }
    void poll();
    return () => {controller.abort(); clearTimeout(timer);};
  }, [revision]);
  const changed = () => setRevision(x => x + 1);
  return <section className="tr-card" aria-label={t("订阅定时调度")}>
    <div className="tr-section-title"><h3>{t("订阅定时调度")}</h3><button onClick={changed}>{t("刷新")}</button></div>
    <p className="tr-muted">{t("核对订阅 ID 与触发时间（UTC）。仅派发前失败可重试，跳过本轮将终止本次触发。")}</p>
    {error && <p role="alert" className="tr-error">{error}</p>}
    {rows?.length === 0 && <p>{t("暂无定时订阅")}</p>}
    {rows?.map(row => <Row key={row.subscription_id} row={row} changed={changed} stale={!!error}/>)}
  </section>;
}
