import {Reference} from "./ObjectControls";
import {useState} from "react";
import {objects,type Metadata} from "../../../api/objects";
import type {ObjectReference as Ref} from "../../../api/runtime";
import {describe,emptyRef,useObjectUI,valid} from "./useObjectUI";
import ObjectGovernance from "./ObjectGovernance";
import KnowledgePanel from "./KnowledgePanel";
import "./objects.css";

type Result<T extends (...args:never[])=>Promise<unknown>> = Awaited<ReturnType<T>>;

function ObjectBrowser({operator}:{operator:boolean}) {
  const {l,busy,error,run,download}=useObjectUI();
  const [ref,setRef]=useState(emptyRef), [item,setItem]=useState<Metadata>();
  const [versions,setVersions]=useState<Result<typeof objects.versions>>();
  const [links,setLinks]=useState<Result<typeof objects.relations>>();
  const [text,setText]=useState<string>(), [file,setFile]=useState<File>();
  const [key,setKey]=useState(()=>crypto.randomUUID());
  function clear() {setItem(undefined);setText(undefined);setVersions(undefined);setLinks(undefined);}
  function change(next:Ref) {clear();setRef(next);setKey(crypto.randomUUID());}
  function load(which:Ref) {
    change(which);
    void run(async()=>setItem(await objects.metadata(which)));
  }
  function publish(current?:Ref) {
    if (!file) return;
    clear();
    void run(async()=>{
      const created=await objects.publish(file,key,current);
      change(created.ref);setItem(created);
    });
  }
  function list(after=0) {
    clear();void run(async()=>setVersions(await objects.versions(ref,after)));
  }
  function relations(after="") {
    setText(undefined);setLinks(undefined);
    void run(async()=>setLinks(await objects.relations(ref,after)),clear);
  }
  function preview() {
    setText(undefined);
    void run(async()=>{
      const blob=await objects.content(ref);
      const data=await blob.slice(0,65536).text();
      setText(data.includes("\0")?l("无法预览二进制内容。","Binary preview unavailable."):data+(blob.size>65536?"…":""));
    },clear);
  }
  return <fieldset disabled={busy} className="object-controls">
    <p>{l("发布文件需单独授权，最大 1 MiB。更新时以选中的文件版本为前置条件。","Publication requires permission. Maximum 1 MiB. Updates require the selected file version.")}</p>
    <div className="ops-row">
      <input aria-label={l("选择文件","Choose file")} type="file" onChange={e=>{setFile(e.target.files?.[0]);setKey(crypto.randomUUID());}}/>
      <button disabled={!file || file.size>1048576} onClick={()=>publish()}>{l("发布新文件","Publish new file")}</button>
      {item && ref.kind==="file" && <button disabled={!file || file.size>1048576} onClick={()=>publish(ref)}>{l("发布下一版本","Publish next version")}</button>}
    </div>
    {file && file.size>1048576 && <p role="alert">{l("文件超过限制","File too large")}</p>}
    <Reference value={ref} change={change}/>
    <div className="ops-row">
      <button disabled={!ref.id} onClick={()=>list()}>{l("查询版本列表","List versions")}</button>
      <button disabled={!valid(ref)} onClick={()=>load(ref)}>{l("打开版本","Open version")}</button>
    </div>
    {error && <p role="alert">{error}</p>}
    {versions && <div className="ops-row">
      {!versions.items.length && l("本页无可见版本","No visible versions on this page")}
      {versions.items.map(row=><button key={row.ref.version} onClick={()=>load(row.ref)}>{describe(row.ref)}</button>)}
      {versions.next_after!==null && <button onClick={()=>list(versions.next_after!)}>{l("更多版本","More versions")}</button>}
    </div>}
    {item && <>
      <p>{describe(item.ref)} · {new Date(item.created_at*1000).toLocaleString()}</p>
      {item.descriptor && <p>{item.descriptor.media_type} · {item.descriptor.size} B · {item.descriptor.digest}</p>}
      <div className="ops-row">
        <button onClick={()=>relations()}>{l("查看关系","Show relations")}</button>
        {item.descriptor && <>
          <button disabled={item.descriptor.size>1048576} onClick={preview}>{l("文本预览（限 1 MiB）","Text preview (up to 1 MiB)")}</button>
          <button onClick={()=>void run(()=>download(ref),clear)}>{l("下载此版本","Download version")}</button>
        </>}
      </div>
      {links && <div className="object-relations">
        {!links.items.length && l("本页无可见关系","No visible links on this page")}
        {links.items.map(({id,relation,target})=><p key={id}>{relation} {"kind" in target
          ? <button onClick={()=>load(target)}>{describe(target)}</button> : JSON.stringify(target)}</p>)}
        {links.next_after!==null && <button onClick={()=>relations(links.next_after!)}>{l("更多关系","More relations")}</button>}
      </div>}
      {text!==undefined && <pre className="object-preview">{text}</pre>}
    </>}
    {operator && <ObjectGovernance key={describe(ref)} target={ref} clear={clear}/>}
  </fieldset>;
}

export default function ObjectPanel({operator}:{operator:boolean}) {
  const {l}=useObjectUI();
  const [open,setOpen]=useState("");
  return <section className="os-operations object-panel">
    <div className="ops-row">
      <button aria-expanded={open==="objects"} onClick={()=>setOpen(open==="objects"?"":"objects")}>{l("运行对象","Runtime objects")}</button>
      <button aria-expanded={open==="knowledge"} onClick={()=>setOpen(open==="knowledge"?"":"knowledge")}>{l("知识检索","Knowledge search")}</button>
    </div>
    {open==="objects" && <ObjectBrowser operator={operator}/>}
    {open==="knowledge" && <KnowledgePanel operator={operator}/>}
  </section>;
}
