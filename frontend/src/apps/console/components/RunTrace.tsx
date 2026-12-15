import {useState} from "react";
import {observations,type Trace,type ServiceCall,type Phase} from "../../../api/observations";
import {RuntimeApiError} from "../../../api/runtime";
import {usePreferences} from "../../../lib/preferences";
import "./operations.css";
import "./run-trace.css";

function arrange(trace:Trace) {
  const lanes:number[]=[];
  const byId=new Map<string,number>();
  const placed=[];
  let end=trace.duration_ms || 0;
  for(const span of trace.spans) {
    if(span.start_ms===null || span.duration_ms===null) continue;
    const left=span.start_ms,right=left+span.duration_ms;
    const parent=span.parent_id && byId.get(span.parent_id);
    let lane=typeof parent==="number"?parent+1:0;
    while(lane<lanes.length && left<lanes[lane]) lane++;
    lanes[lane]=right;byId.set(span.id,lane);
    placed.push({span,left,lane});end=Math.max(end,right);
  }
  return {placed,end,lanes:lanes.length};
}

function tone(span:Phase) {
  if(/error|failed|cancel|denied|unknown/.test(span.state)) return "failed";
  if(span.phase==="run") return "root";
  if(span.phase.includes("wait") || span.phase==="queue") return "wait";
  if(span.tool_id || span.phase==="mcp" || span.phase==="tool_approval") return "tool";
  if(span.phase.includes("first_")) return "first";
  return "stage";
}

function Flame({trace}:{trace:Trace}) {
  const {locale}=usePreferences();
  const l=(zh:string,en:string)=>locale==="zh"?zh:en;
  const [selected,setSelected]=useState<Phase>();
  const {placed,end,lanes}=arrange(trace);
  const unknown=l("未知","Unknown");
  const time=(value:number|null)=>value===null?unknown:value+" ms";
  const fields=[trace.app_id,trace.agent_id,trace.instance,trace.model_id,trace.thread_id,trace.call_id,trace.trace_id];
  const active=selected || trace.spans[0];
  return <div className="trace-chart">
    <h4>{trace.mode} · {trace.run_id} · {trace.state}</h4>
    {trace.reason && <p role="alert">{trace.reason}</p>}
    <p>{l("开始","Started")} {trace.started_at===null?unknown:new Date(trace.started_at*1000).toLocaleString()} · {l("整轮","Total")} {time(trace.duration_ms)}</p>
    {trace.mode==="service" && <div className="ops-row">{[
      ["instance_wait",l("等待实例","Instance wait")],["instance_ready",l("就绪检查","Readiness")],
      ["user_first_text",l("网关至首段","Gateway to first text")],["first_text",l("发出至首段","Send to first text")],
    ].map(([key,label])=><span key={key}>{label} <strong>{time(trace.spans.find(s=>s.phase===key)?.duration_ms ?? null)}</strong></span>)}</div>}
    {trace.mode==="service" && <details><summary>{l("调用与实例","Call and instance")}</summary>
      {["app","agent","instance","model alias","thread","call","trace"].map((label,i)=><p key={label}>{label} · {fields[i] || unknown}</p>)}
    </details>}
    <p>{l("横轴为相对开始时间。重叠阶段不可相加。点击色块或阶段行查看关联。","Time from start. Overlapping stages are not additive. Select a bar or row for details.")}</p>
    {end>0 && <>
      <div className="trace-scale"><span>0</span><span>{time(Math.round(end*500)/1000)}</span><span>{time(end)}</span></div>
      <div className="trace-flame" style={{height:lanes*32+4}} aria-label={l("执行火焰图","Execution flame chart")}>
        {placed.map(({span,left,lane})=><button type="button" key={span.id}
          aria-label={span.phase} title={span.phase+" · "+time(span.duration_ms)} aria-pressed={active?.id===span.id}
          className={"trace-bar "+tone(span)} style={{top:lane*32+2,left:100*left/end+"%",width:100*span.duration_ms!/end+"%"}}
          onClick={()=>setSelected(span)}><span>{span.phase}</span></button>)}
      </div>
    </>}
    {active && <p className="trace-focus"><strong>{active.phase}</strong> · {active.state} · {active.source} · {time(active.start_ms)} · {l("用时","Duration")} {time(active.duration_ms)}
      {[[ "attempt",active.attempt_id],["session",active.session_id],["tool",active.tool_id],["invocation",active.invocation_id]].map(([key,value])=>value && <span key={key}> · {key} {value}</span>)}</p>}
    {trace.truncated && <p role="alert">{l("返回的阶段记录已截断。","The stage list was truncated.")}</p>}
    <div className="trace-list"><table><thead><tr><th>{l("阶段","Stage")}</th><th>{l("起点","Start")}</th><th>{l("用时","Duration")}</th><th>{l("状态","State")}</th><th>{l("来源","Source")}</th></tr></thead>
      <tbody>{trace.spans.map(span=><tr key={span.id}>
        <td><button aria-pressed={active?.id===span.id} onClick={()=>setSelected(span)}>{span.phase}</button></td>
        <td>{time(span.start_ms)}</td><td>{time(span.duration_ms)}</td><td>{span.state}</td><td>{span.source}</td>
      </tr>)}</tbody></table></div>
    <p>{l("未知或未采集","Unknown or unobserved")} · {trace.unknown.map(k=>k+" ("+(trace.missing[k]||unknown)+")").join(" · ") || "—"}</p>
    <small>{trace.mode==="service"?l("first_text 从发往镜像算起，user_first_text 从网关收件算起。两者只计到首段文本，不含浏览器渲染。","first_text starts at upstream send and user_first_text at gateway receipt. Both stop at first text, excluding browser rendering.")
      :l("waiting_model 是任务上报的阶段，无法据此推算模型内部耗时。","waiting_model is reported by the task. Model latency cannot be inferred.")}</small>
  </div>;
}

export default function RunTrace({run}:{run?:string}) {
  const {locale}=usePreferences();
  const l=(zh:string,en:string)=>locale==="zh"?zh:en;
  const [call,setCall]=useState(""),[trace,setTrace]=useState<Trace>();
  const [recent,setRecent]=useState<ServiceCall[]>(),[error,setError]=useState("");
  const [busy,setBusy]=useState(false);
  async function query(id?:string) {
    setBusy(true);setError("");setTrace(undefined);
    try {
      if(run) setTrace(await observations.task(run));
      else if(id) {setCall(id);setTrace(await observations.service(id));}
      else setRecent((await observations.calls()).items);
    } catch(e) {
      setRecent(undefined);setError(e instanceof RuntimeApiError?e.code:l("查询失败","Query failed"));
    } finally {setBusy(false);}
  }
  return <details className="os-operations run-trace">
    <summary>{run?l("任务执行轨迹","Task execution trace"):l("服务调用轨迹","Service call traces")}</summary>
    <div className="ops-row">
      {!run && <>
        <button disabled={busy} onClick={()=>void query()}>{l("最近服务调用","Recent service calls")}</button>
        <label>X-Call-Id<input value={call} disabled={busy} onChange={e=>{setCall(e.target.value.trim());setTrace(undefined);}}/></label>
      </>}
      <button disabled={busy || (!run && !call)} onClick={()=>void query(call)}>{l("查询火焰图","Load flame chart")}</button>
    </div>
    {recent && !trace && <div className="trace-list">
      {!recent.length && l("暂无记录","No records")}
      {recent.map(row=><p key={row.call_id}><button disabled={busy} onClick={()=>void query(row.call_id)}>{row.call_id}</button> {row.agent_id} · {row.run_id} · {row.state} · {new Date(row.started_at*1000).toLocaleString()}</p>)}
    </div>}
    {error && <p role="alert">{error}</p>}
    {trace && <Flame trace={trace}/>}
  </details>;
}
