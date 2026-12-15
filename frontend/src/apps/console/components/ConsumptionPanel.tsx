import {useState} from "react";
import {observations,type Budget,type Balance} from "../../../api/observations";
import {RuntimeApiError,type CapacitySelector} from "../../../api/runtime";
import {usePreferences} from "../../../lib/preferences";
import "./operations.css";

const blank:Budget={id:"",revision:0,selector:{kind:"scope"},unit:"tokens",maximum:0,per_attempt:1,enforcement:"required",enabled:true};

export default function ConsumptionPanel() {
  const {locale}=usePreferences();
  const l=(zh:string,en:string)=>locale==="zh"?zh:en;
  const [accounts,setAccounts]=useState<Balance[]>(),[edit,setEdit]=useState<Budget>();
  const [kind,setKind]=useState<CapacitySelector["kind"]>("scope"),[target,setTarget]=useState("");
  const [bill,setBill]=useState<Balance>(),[amount,setAmount]=useState(""),[attempt,setAttempt]=useState("");
  const [type,setType]=useState<"file"|"artifact">("file"),[id,setId]=useState(""),[version,setVersion]=useState(1);
  const [basis,setBasis]=useState("operator_reconciliation"),[digest,setDigest]=useState("");
  const [busy,setBusy]=useState(false),[notice,setNotice]=useState(""),[error,setError]=useState("");
  function select(row?:Budget,balance?:Balance) {
    setEdit(row);setBill(balance);setKind(row?.selector.kind || "scope");
    setTarget(row?.selector.kind==="subject"?row.selector.subject:row?.selector.kind==="profiles"?row.selector.profiles.join(","):"");
    setAmount("");setAttempt("");setId("");setDigest("");setType("file");setVersion(1);setBasis("operator_reconciliation");
    setNotice("");setError("");
  }
  async function refresh(change?:()=>Promise<void>) {
    setBusy(true);setError("");setNotice("");
    try {
      if(change) {
        await change();
        select();setNotice(l("已登记，请核对余额。","Recorded. Verify the balance."));
      } else select();
      setAccounts((await observations.status()).items);
    } catch(e) {
      setAccounts(undefined);
      setError(e instanceof RuntimeApiError?e.code:l("结果未确认，请刷新账户。","Unconfirmed result. Refresh accounts."));
    } finally {setBusy(false);}
  }
  function save(row:Budget) {
    const selector:CapacitySelector=kind==="scope"?{kind}:kind==="subject"?{kind,subject:target.trim()}:
      {kind,profiles:target.split(",").map(s=>s.trim()).filter(Boolean)};
    void refresh(()=>observations.update({...row,selector}));
  }
  function settle(row:Balance) {
    if (!window.confirm(l("确认按所填凭据结算？该轮只能结算一次。","Confirm settlement with this evidence? Only one settlement per attempt.")+" "+row.id+" · "+attempt+" · "+amount+" "+row.unit)) return;
    void refresh(()=>observations.settle({account_id:row.id,attempt_id:attempt.trim(),actual:Number(amount),
      evidence:{basis,ref:{kind:type,id:id.trim(),version},digest:digest.trim()}}));
  }
  return <details className="os-operations consumption-panel">
    <summary>{l("消费账户与结算","Consumption accounts and settlement")}</summary>
    <fieldset className="object-controls" disabled={busy}>
      <p>{l("预留仅约束平台派发。当前不支持供应商费用硬上限，选择 required 会阻止匹配任务派发。","Reservations control dispatch. Provider hard caps are unsupported. Required enforcement blocks matching dispatches.")}</p>
      <div className="ops-row">
        <button onClick={()=>void refresh()}>{l("刷新账户","Refresh accounts")}</button>
        <button onClick={()=>select(blank)}>{l("新增账户","Add account")}</button>
      </div>
      {accounts?.length===0 && l("暂无账户","No accounts")}
      {accounts?.map(row=><article key={row.id}>
        <strong>{row.id} · {row.unit} · v{row.revision} · {row.enabled?l("启用","Enabled"):l("停用","Disabled")}</strong>
        <p>{row.enforcement} · {JSON.stringify(row.selector)} · {l("上限","Maximum")} {row.maximum} · {l("每轮预留","Per attempt")} {row.per_attempt}</p>
        <p>{l("已预留","Reserved")} {row.reserved} · {l("已结算","Settled")} {row.settled} · {l("剩余","Remaining")} {row.remaining} {row.admission_error}</p>
        <div className="ops-row">
          <button onClick={()=>select(row)}>{l("修改账户","Edit account")}</button>
          <button onClick={()=>select(undefined,row)}>{l("登记结算","Record settlement")}</button>
        </div>
      </article>)}
      {notice && <p role="status">{notice}</p>}
      {error && <p role="alert">{error}</p>}
      {edit && <form className="ops-row" onSubmit={e=>{e.preventDefault();save(edit);}}>
        <label>{l("账户 ID","Account ID")}<input required maxLength={160} value={edit.id} disabled={!!edit.revision} onChange={e=>setEdit({...edit,id:e.target.value.trim()})}/></label>
        <label>{l("计量单位","Unit")}<input required pattern="tokens|micro:[A-Z]{3}" value={edit.unit} disabled={!!edit.revision} placeholder="tokens / micro:USD" onChange={e=>setEdit({...edit,unit:e.target.value})}/></label>
        <label>{l("匹配规则","Selector")}<select value={kind} disabled={!!edit.revision} onChange={e=>{setKind(e.target.value as typeof kind);setTarget("");}}>
          {["scope","subject","profiles"].map(v=><option key={v}>{v}</option>)}</select></label>
        {kind!=="scope" && <label>{kind==="profiles"?l("配置 ID，逗号分隔","Profile IDs, comma-separated"):l("主体","Subject")}<input required disabled={!!edit.revision} value={target} onChange={e=>setTarget(e.target.value)}/></label>}
        <label>{l("账户上限","Limit")}<input type="number" required min={0} max={Number.MAX_SAFE_INTEGER} value={edit.maximum} onChange={e=>setEdit({...edit,maximum:Number(e.target.value)})}/></label>
        <label>{l("每轮预留","Per attempt")}<input type="number" required min={1} max={Number.MAX_SAFE_INTEGER} value={edit.per_attempt} onChange={e=>setEdit({...edit,per_attempt:Number(e.target.value)})}/></label>
        <label>{l("执行要求","Enforcement")}<select value={edit.enforcement} onChange={e=>setEdit({...edit,enforcement:e.target.value})}>
          <option>required</option><option>reservation_only</option></select></label>
        <label><input type="checkbox" checked={edit.enabled} onChange={e=>setEdit({...edit,enabled:e.target.checked})}/>{l("启用账户","Enable account")}</label>
        <button type="submit">{l("保存账户","Save account")}</button>
      </form>}
      {bill && <>
        <p>{bill.id} · {bill.unit} · {l("核对任务详情中的完整 Attempt ID，并使用已发布文件或产物的精确引用和摘要。","Use the full attempt ID from task details, an exact published file or artifact reference and its digest.")}</p>
        <form className="ops-row" onSubmit={e=>{e.preventDefault();settle(bill);}}>
          <label>Attempt ID<input required value={attempt} onChange={e=>setAttempt(e.target.value)}/></label>
          <label>{l("实际用量","Actual usage")}<input type="number" required min={0} max={Number.MAX_SAFE_INTEGER} value={amount} onChange={e=>setAmount(e.target.value)}/></label>
          <label>{l("结算依据","Basis")}<select value={basis} onChange={e=>setBasis(e.target.value)}>
            <option>operator_reconciliation</option><option>provider_statement</option></select></label>
          <label>{l("凭据类型","Evidence type")}<select value={type} onChange={e=>setType(e.target.value as typeof type)}><option>file</option><option>artifact</option></select></label>
          <label>{l("凭据 ID","Evidence ID")}<input required value={id} onChange={e=>setId(e.target.value)}/></label>
          <label>{l("凭据版本","Evidence version")}<input type="number" min={1} required value={version} onChange={e=>setVersion(Number(e.target.value))}/></label>
          <label>SHA-256<input required pattern="sha256:[a-f0-9]{64}" value={digest} onChange={e=>setDigest(e.target.value.trim())}/></label>
          <button type="submit">{l("提交结算","Submit settlement")}</button>
        </form>
      </>}
    </fieldset>
  </details>;
}
