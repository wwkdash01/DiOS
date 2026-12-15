import {runtimeResponse,type CapacitySelector,type ObjectReference} from "./runtime";

export interface Phase {
  id:string; parent_id:string|null; phase:string; source:string; state:string;
  start_ms:number|null; duration_ms:number|null; attempt_id:string|null; session_id:string|null;
  tool_id:string|null; invocation_id:string|null;
}
export interface Trace {
  reason?:string; mode:"task"|"service"; run_id:string; call_id:string|null; thread_id:string|null;
  agent_id:string|null; app_id:string|null; instance:string|null; model_id:string|null;
  trace_id:string|null; state:string; duration_ms:number|null; started_at:number|null;
  spans:Phase[]; unknown:string[]; missing:Record<string,string>; truncated:boolean;
}
export interface ServiceCall {call_id:string;agent_id:string;run_id:string;state:string;started_at:number}
export interface Budget {
  id:string; maximum:number; per_attempt:number; selector:CapacitySelector;
  enabled:boolean; unit:string; enforcement:string; revision:number;
}
export interface Balance extends Budget {
  settled:number; reserved:number; remaining:number; admission_error:string|null; provider_hard_cap:string;
}
export interface Bill {
  account_id:string; attempt_id:string; actual:number; evidence:{ref:ObjectReference;digest:string;basis:string};
}
function segment(value:string) {
  if (!value.trim() || value==="." || value===".." || /[\\/]/.test(value)) throw Error("INVALID_REFERENCE");
  return encodeURIComponent(value);
}
async function get<T>(path:string,signal?:AbortSignal):Promise<T> {
  return (await runtimeResponse(path,{signal})).json();
}
async function save(path:string,method:string,data:object) {
  const response=await runtimeResponse("/consumption/"+path,{method,body:JSON.stringify({...data,actor:"console-operator",key:crypto.randomUUID()})});
  await response.json();
}
export const observations={
  task:(id:string,signal?:AbortSignal)=>get<Trace>("/runs/"+segment(id)+"/trace",signal),
  service:(id:string,signal?:AbortSignal)=>get<Trace>("/service-traces/"+segment(id),signal),
  calls:(signal?:AbortSignal)=>get<{items:ServiceCall[]}>("/service-traces?limit=20",signal),
  status:()=>get<{items:Balance[];observed_at:number}>("/consumption"),
  update:(row:Budget)=>save("accounts","PUT",{account_id:row.id,unit:row.unit,maximum:row.maximum,
    per_attempt:row.per_attempt,selector:row.selector,enforcement:row.enforcement,enabled:row.enabled,expected_revision:row.revision}),
  settle:(row:Bill)=>save("settlements","POST",row),
};
