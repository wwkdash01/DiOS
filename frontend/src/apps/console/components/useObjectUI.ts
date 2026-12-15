import {useRef,useState,useEffect} from "react";
import {objects} from "../../../api/objects";
import {RuntimeApiError, type ObjectReference as Ref} from "../../../api/runtime";
import {usePreferences} from "../../../lib/preferences";
import "./operations.css";

export const describe = (ref:Ref) => [ref.kind,ref.id,"v"+ref.version].join(" · ");
export const valid = (ref:Ref) => ref.id.trim() && Number.isSafeInteger(ref.version) && ref.version >= 1;
export const emptyRef:Ref = {kind:"file",id:"",version:1};

export function useObjectUI() {
  const {locale} = usePreferences();
  const l = (zh:string,en:string) => locale === "zh" ? zh : en;
  const [busy,setBusy] = useState(false), [error,setError] = useState("");
  const alive = useRef(true);
  useEffect(()=>{alive.current=true;return ()=>{alive.current=false;};},[]);
  async function run(action:()=>Promise<void>,clear?:()=>void) {
    setBusy(true);setError("");
    try {await action();}
    catch (e) {
      clear?.();
      setError(e instanceof RuntimeApiError ? e.code : l("请求未确认，请重新查询。","Unconfirmed request. Check the current record."));
    } finally {setBusy(false);}
  }
  async function download(ref:Ref) {
    const body = await objects.content(ref);
    if (!alive.current) return;
    const a=document.createElement("a");
    a.href=URL.createObjectURL(body);a.download="object-v"+ref.version+".bin";a.click();
    setTimeout(()=>URL.revokeObjectURL(a.href),1000);
  }
  return {busy,error,run,l,download};
}
