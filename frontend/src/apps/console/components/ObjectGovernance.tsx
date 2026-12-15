import {Reference} from "./ObjectControls";
import {useState} from "react";
import {objects,type Lifecycle,type Policy} from "../../../api/objects";
import type {ObjectReference as Ref} from "../../../api/runtime";
import {describe,emptyRef,useObjectUI,valid} from "./useObjectUI";

export default function ObjectGovernance({target,clear}:{target:Ref; clear:()=>void}) {
  const {busy,error,run,l}=useObjectUI();
  const [policy,setPolicy]=useState<Policy>(), [life,setLife]=useState<Lifecycle>();
  const [reason,setReason]=useState(""), [confirmed,setConfirmed]=useState(false);
  const [destination,setDestination]=useState(emptyRef), [relation,setRelation]=useState("associated_with");
  const [notice,setNotice]=useState("");
  const reset=()=>{setNotice("");setConfirmed(false);setReason("");};
  function refresh() {
    reset();setPolicy(undefined);setLife(undefined);
    void run(async()=>{
      const [current,status]=await Promise.all([objects.policy(target),objects.lifecycle(target)]);
      setPolicy(current);setLife(status);
    });
  }
  function update(action:()=>Promise<unknown>) {
    reset();clear();
    void run(async()=>{
      await action();
      const [current,status]=await Promise.all([objects.policy(target),objects.lifecycle(target)]);
      setPolicy(current);setLife(status);setNotice(l("已更新，关系需重新查询。","Updated. Query relations again."));
    },()=>{setPolicy(undefined);setLife(undefined);});
  }
  return <fieldset disabled={busy} className="object-controls">
    <legend>{l("运维操作","Operator controls")}</legend>
    <button disabled={!valid(target)} onClick={refresh}>{l("查询授权与留存","Check policy and retention")}</button>
    {error && <p role="alert">{error}</p>}
    {notice && <p role="status">{notice}</p>}
    {life && policy && <>
      <p>{describe(target)} · {life.state} · {l("留存修订","Lifecycle revision")} {life.revision}</p>
      <details><summary>{l("留存详情","Lifecycle details")}</summary><pre>{JSON.stringify(life,null,2)}</pre></details>
      {life.state === "active" && <>
        <details className="object-policy"><summary>{l("版本授权","Version grants")} · v{policy.revision}</summary>
          <p>{l("保存将替换此版本的全部授权。清空后保存会撤销全部授权。到期时间为 Unix 秒。","Saving replaces all grants for this version. Saving an empty list revokes all access. Use Unix seconds for expiry.")}</p>
          {policy.grants.map((grant,i)=>{
            function modify(value:typeof grant) {
              setConfirmed(false);setNotice("");
              setPolicy({...policy!,grants:policy!.grants.map((row,j)=>i===j?value:row)});
            }
            return <div className="ops-row" key={i}>
              <label>{l("主体 ID","Principal ID")}<input value={grant.principal.id} onChange={e=>modify({...grant,principal:{id:e.target.value.trim()}})}/></label>
              {["object.read","object.download"].map(name=><label key={name}><input type="checkbox" checked={grant.actions.includes(name)}
                onChange={e=>modify({...grant,actions:e.target.checked?[...grant.actions,name]:grant.actions.filter(v=>v!==name)})}/>{name}</label>)}
              <label>{l("授权到期","Grant expiry")}<input type="number" value={grant.expires_at || ""} onChange={e=>modify({...grant,expires_at:Number(e.target.value)})}/></label>
              <button onClick={()=>{reset();setPolicy({...policy,grants:policy.grants.filter((_,j)=>j!==i)});}}>{l("移除此项","Remove grant")}</button>
            </div>;
          })}
          <div className="ops-row">
            <button onClick={()=>{reset();setPolicy({...policy,grants:[...policy.grants,{principal:{id:""},actions:["object.read"],expires_at:0}]});}}>{l("添加主体","Add principal")}</button>
            <label><input type="checkbox" checked={confirmed} onChange={e=>setConfirmed(e.target.checked)}/>{l("确认替换全部授权","Confirm grant replacement")}</label>
            <button disabled={!confirmed || policy.grants.some(v=>!v.principal.id || !v.actions.length || !v.expires_at)}
              onClick={()=>update(()=>objects.grant(target,policy.revision,policy.grants.map(g=>({principal_id:g.principal.id,actions:g.actions,expires_at:g.expires_at}))))}>{l("保存授权","Save grants")}</button>
          </div>
        </details>
        <details className="object-links"><summary>{l("添加关系","Add relation")}</summary>
          <select aria-label={l("关系","Relation")} value={relation} onChange={e=>setRelation(e.target.value)}>
            {["associated_with","derived_from","part_of"].map(v=><option key={v}>{v}</option>)}</select>
          <Reference value={destination} change={setDestination}/>
          <button disabled={!valid(destination)} onClick={()=>update(()=>objects.link(target,relation,destination))}>{l("关联对象","Link object")}</button>
        </details>
        <p>{l("留存截止只能延后。时间使用 Unix 秒，过期时间留空表示不自动过期。","Retention can only be extended. Use Unix seconds. Blank expiry means no automatic expiration.")}</p>
        <div className="ops-row">
          <label>{l("留存截止","Retain until")}<input type="number" min="0" value={life.retain_until} onChange={e=>setLife({...life,retain_until:Number(e.target.value)})}/></label>
          <label>{l("过期时间","Expiry")}<input type="number" min="0" value={life.expires_at ?? ""} onChange={e=>setLife({...life,expires_at:e.target.value?Number(e.target.value):null})}/></label>
          <button onClick={()=>update(()=>objects.retain(target,life.revision,life.retain_until,life.expires_at))}>{l("保存留存","Save retention")}</button>
        </div>
        <div className="ops-row">
          <label>{l("删除原因","Deletion reason")}<input maxLength={160} value={reason} onChange={e=>setReason(e.target.value)}/></label>
          <button disabled={!reason.trim()} onClick={()=>{if(window.confirm(l("确认删除该版本？","Delete this version?")+" "+describe(target))) update(()=>objects.remove(target,life.revision,reason.trim()));}}>{l("删除版本","Delete version")}</button>
        </div>
      </>}
    </>}
  </fieldset>;
}
