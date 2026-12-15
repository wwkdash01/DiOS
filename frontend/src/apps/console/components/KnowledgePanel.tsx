import {Reference} from "./ObjectControls";
import {useState} from "react";
import {objects,type Hit,type Source} from "../../../api/objects";
import {describe,emptyRef,useObjectUI,valid} from "./useObjectUI";

const emptyProvenance={namespace:"",key:"",version:"",locator:""};

export default function KnowledgePanel({operator}:{operator:boolean}) {
  const {l,busy,error,run,download}=useObjectUI();
  const [capabilities,setCapabilities]=useState<Record<string,unknown>>();
  const [query,setQuery]=useState(""), [limit,setLimit]=useState(3);
  const [hits,setHits]=useState<Hit[]>(), [id,setId]=useState("");
  const [source,setSource]=useState<Source>();
  const [target,setTarget]=useState(emptyRef), [origin,setOrigin]=useState(emptyProvenance);
  const [expiry,setExpiry]=useState<number | null>(null);
  function clear() {
    setHits(undefined);setSource(undefined);setTarget(emptyRef);setOrigin(emptyProvenance);setExpiry(null);
  }
  async function inspect(key:string) {
    const row=await objects.source(key);
    setSource(row);setTarget(row.object_ref || emptyRef);setOrigin(row.provenance || emptyProvenance);setExpiry(row.expires_at);
  }
  function lookup(key:string) {
    clear();setId(key);
    void run(()=>inspect(key));
  }
  function configure(remove:boolean) {
    if (remove && !window.confirm(l("移除此知识来源？","Remove knowledge source?")+" "+id)) return;
    setHits(undefined);
    void run(async()=>{
      await objects.configure(id,source?.revision || 0,remove
        ? {state:"deleted",object_ref:null,provenance:null,expires_at:null}
        : {state:"active",object_ref:target,provenance:origin,expires_at:expiry});
      await inspect(id);
    },clear);
  }
  return <fieldset className="object-controls knowledge-panel" disabled={busy}>
    <button onClick={()=>{setCapabilities(undefined);void run(async()=>setCapabilities(await objects.capabilities()),clear);}}>{l("查看检索能力","Check capabilities")}</button>
    {capabilities && <pre>{JSON.stringify(capabilities,null,2)}</pre>}
    <div className="ops-row">
      <label>{l("关键词","Query")}<input value={query} maxLength={500} onChange={e=>{setQuery(e.target.value);setHits(undefined);}}/></label>
      <label>{l("最多条数","Limit")}<input type="number" min={1} max={20} value={limit||""} onChange={e=>{setLimit(Number(e.target.value));setHits(undefined);}}/></label>
      <button disabled={!query.trim() || !Number.isInteger(limit) || limit<1 || limit>20} onClick={()=>{
        clear();void run(async()=>setHits((await objects.search(query.trim(),limit)).items));
      }}>{l("按当前权限检索","Search authorized content")}</button>
    </div>
    {error && <p role="alert">{error}</p>}
    {hits && !hits.length && <p>{l("无匹配的可见内容","No visible matches")}</p>}
    {hits?.map(hit=><article key={hit.source_id}>
      <h4>{hit.source_id} · v{hit.source_revision}</h4>
      <p>{describe(hit.object_ref)}</p>
      <pre>{JSON.stringify(hit.provenance,null,2)}</pre>
      <pre>{hit.text}</pre>
      <div className="ops-row">
        <button onClick={()=>lookup(hit.source_id)}>{l("核对当前来源","Check current source")}</button>
        <button onClick={()=>void run(()=>download(hit.object_ref),clear)}>{l("下载引用版本","Download cited version")}</button>
      </div>
    </article>)}
    <div className="ops-row">
      <label>{l("来源 ID","Source ID")}<input maxLength={160} value={id} onChange={e=>{clear();setId(e.target.value.trim());}}/></label>
      <button disabled={!id} onClick={()=>lookup(id)}>{l("查询来源","Look up source")}</button>
    </div>
    {source && <pre className="knowledge-source">{JSON.stringify(source,null,2)}</pre>}
    {operator && <details className="knowledge-editor">
      <summary>{l("来源配置","Source settings")}</summary>
      <p>{l("请先查询已有来源。新建以修订 0 提交。到期时间为 Unix 秒，留空表示不自动过期。","Look up existing sources first. New sources use revision 0. Expiry uses Unix seconds. Leave blank for no expiry.")}</p>
      <Reference value={target} change={setTarget}/>
      <div className="ops-row">
        {(["namespace","key","version","locator"] as const).map(name=><label key={name}>{name}
          <input value={origin[name]} maxLength={160} onChange={e=>setOrigin({...origin,[name]:e.target.value})}/></label>)}
        <label>{l("来源到期","Source expiry")}<input type="number" min="1" value={expiry ?? ""} onChange={e=>setExpiry(e.target.value?Number(e.target.value):null)}/></label>
        <button disabled={!id || !valid(target) || Object.values(origin).some(v=>!v.trim())} onClick={()=>configure(false)}>{l("保存来源","Save source")}</button>
        {source?.state==="active" && <button onClick={()=>configure(true)}>{l("移除来源","Remove source")}</button>}
      </div>
    </details>}
  </fieldset>;
}
