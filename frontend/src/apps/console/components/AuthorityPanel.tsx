import { useRef, useState } from "react";
import { authorityApi, RuntimeApiError } from "../../../api/runtime";
import type { DelegationLink, ManagedPrincipal } from "../../../api/runtime";
import { languageTag, t } from "../../../lib/i18n";

const fields = ["action", "resource_kind", "resource_id", "resource_version", "constraint_revision"] as const;

function message(error: unknown) {
  if (!(error instanceof RuntimeApiError)) return t("请求中断。请查询当前状态后再重试。");
  if (error.status === 403 || error.status === 404) return t("无权访问或目标不存在。");
  if (error.code === "VERSION_CONFLICT") return t("版本已变化，请重新查询。");
  return t("操作未完成：{0}", [error.code]);
}

export default function AuthorityPanel({ grants }: { grants: Record<string, string[]> }) {
  const profiles = Object.keys(grants).filter(id => grants[id].includes("delegation.issue"));
  const can = (action: string) => Object.values(grants).some(actions => actions.includes(action));
  const [target, setTarget] = useState("");
  const [principal, setPrincipal] = useState<ManagedPrincipal>();
  const [reference, setReference] = useState("");
  const [link, setLink] = useState<DelegationLink>();
  const [effective, setEffective] = useState<boolean>();
  const [count, setCount] = useState(1);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const pending = useRef<{ body: string; key: string } | null>(null);

  async function perform(action: () => Promise<void>) {
    if (busy) return;
    setBusy(true);
    setError("");
    try { await action(); }
    catch (reason) { setError(message(reason)); }
    finally { setBusy(false); }
  }

  async function read() {
    setPrincipal(undefined);
    setPrincipal(await authorityApi.read(target.trim()));
  }

  async function change() {
    if (!principal?.writable || !window.confirm(t("切换主体 {0} 的状态？旧授权失效，恢复启用不会恢复旧授权。", [principal.principal_id]))) return;
    setPrincipal(undefined);
    await authorityApi.setEnabled(principal, crypto.randomUUID());
    await read();
  }

  async function issue(data: FormData) {
    const value = (name: string) => String(data.get(name) ?? "").trim();
    const permissions = Array.from({ length: count }, (_, index) => ({
      action: value("action" + index), resource_kind: value("resource_kind" + index),
      resource_id: value("resource_id" + index), resource_version: value("resource_version" + index),
      constraint_revision: value("constraint_revision" + index),
    }));
    const body = { profile_id: value("profile"), parent_ref: value("parent"), actor: value("actor"),
      expires_at: Date.parse(value("deadline")) / 1000, permissions };
    if (!Number.isFinite(body.expires_at) || body.expires_at <= Date.now() / 1000) {
      setError(t("请选择将来的到期时间。"));
      return;
    }
    if (!window.confirm(t("向 {0} 签发限定委派？请确认上级引用、期限和权限。", [body.actor]))) return;
    const serialized = JSON.stringify(body);
    if (pending.current?.body !== serialized) pending.current = { body: serialized, key: crypto.randomUUID() };
    setLink(undefined);
    setEffective(undefined);
    const issued = await authorityApi.issue({ ...body, idempotency_key: pending.current.key });
    pending.current = null;
    setReference(issued.id);
    setLink(issued);
  }

  async function show() {
    setLink(undefined);
    const result = await authorityApi.show(reference.trim());
    setLink(result.chain.at(-1));
    setEffective(result.effective);
  }

  async function revoke() {
    if (!link || !window.confirm(t("撤销委派 {0}？依赖此委派的工作将失去授权。", [link.id]))) return;
    setLink(undefined);
    setLink(await authorityApi.revoke(link));
    setEffective(false);
  }

  return <details className="tr-card tr-authority">
    <summary>{t("执行主体与受控委派")}</summary>
    <p className="tr-muted">{t("仅查询指定主体。启停需要该主体的管理权限。")}</p>
    <form onSubmit={event => {event.preventDefault(); void perform(read);}}>
      <label>{t("主体 ID")}<input required maxLength={160} value={target} disabled={busy}
        onChange={event => { setTarget(event.target.value); setPrincipal(undefined); setError(""); }} /></label>
      <div className="tr-actions"><button disabled={busy || !target.trim()}>{t("查询主体")}</button></div>
    </form>
    {principal && <div className="tr-notice" role="status">
      <strong>{principal.principal_id} · {t(principal.enabled ? "已启用" : "已停用")} · v{principal.revision}</strong>
      <p>{principal.issuer} · {principal.scope}</p>
      {Object.entries(principal.profiles).map(([id, value]) => <p key={id}>{id} · {value.actions.join(", ")}</p>)}
      {principal.writable && <button disabled={busy} onClick={() => void perform(change)}>
        {t(principal.enabled ? "停用主体" : "启用主体")}</button>}
    </div>}
    {!!profiles.length && <details>
      <summary>{t("从上级授权签发委派")}</summary>
      <p className="tr-muted">{t("仅可收窄上级授权。按已批准的权限逐项填写，不能新建根授权。")}</p>
      <form onSubmit={event => {
        event.preventDefault();
        const data = new FormData(event.currentTarget);
        void perform(() => issue(data));
      }}>
        <fieldset disabled={busy}>
          <label>{t("签发配置")}<select name="profile">{profiles.map(id => <option key={id}>{id}</option>)}</select></label>
          <label>{t("上级授权引用")}<input required name="parent" maxLength={80} /></label>
          <label>{t("接收执行者")}<input required name="actor" maxLength={160} /></label>
          <label>{t("到期时间（本地）")}<input required type="datetime-local" name="deadline" /></label>
          {Array.from({length: count}, (_, i) => <fieldset key={i}>
            <legend>{t("权限项 {0}", [i + 1])}</legend>
            {fields.map(field => <label key={field}>{field}<input required name={field + i} maxLength={160} pattern=".*\S.*" /></label>)}
          </fieldset>)}
          <div className="tr-actions">
            <button type="button" disabled={count >= 64} onClick={() => setCount(count + 1)}>{t("添加权限项")}</button>
            {count > 1 && <button type="button" onClick={() => setCount(count - 1)}>{t("移除末项")}</button>}
            <button>{t("签发委派")}</button>
          </div>
        </fieldset>
      </form>
    </details>}
    {can("delegation.read") && <form onSubmit={event => {event.preventDefault(); void perform(show);}}>
      <label>{t("已签发的委派引用")}<input value={reference} maxLength={80} required disabled={busy}
        onChange={event => {setReference(event.target.value); setLink(undefined); setError("");}} /></label>
      <div className="tr-actions"><button disabled={busy || !reference.trim()}>{t("查询委派")}</button></div>
    </form>}
    {link && <div className="tr-notice" role="status">
      <code>{link.id}</code>
      <p>{link.subject_ref} → {link.actor_ref} · v{link.version} · {link.state}</p>
      <p>{new Date(link.expires_at * 1000).toLocaleString(languageTag())}</p>
      {effective !== undefined && <p>{t(effective ? "委派链有效" : "委派链无效")}</p>}
      <details><summary>{t("权限范围")}</summary><pre className="tr-source">{JSON.stringify(link.permissions, null, 2)}</pre></details>
      {link.state === "active" && can("delegation.revoke") &&
        <button disabled={busy} onClick={() => void perform(revoke)}>{t("撤销委派")}</button>}
    </div>}
    {error && <p className="tr-error" role="alert">{error}</p>}
  </details>;
}
