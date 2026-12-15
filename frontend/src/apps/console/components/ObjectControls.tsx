import type {ObjectReference as Ref} from "../../../api/runtime";
import {usePreferences} from "../../../lib/preferences";

export function Reference({value,change}:{value:Ref; change:(ref:Ref)=>void}) {
  const {locale} = usePreferences();
  const zh = locale === "zh";
  return <div className="ops-row">
    <label>{zh?"类型":"Kind"}<select value={value.kind} onChange={e=>change({...value,kind:e.target.value as Ref["kind"]})}>
      {["file","artifact","session"].map(kind=><option key={kind}>{kind}</option>)}</select></label>
    <label>{zh?"对象 ID":"Object ID"}<input maxLength={160} value={value.id} onChange={e=>change({...value,id:e.target.value.trim()})}/></label>
    <label>{zh?"版本":"Version"}<input type="number" min={1} value={value.version || ""} onChange={e=>change({...value,version:Number(e.target.value)})}/></label>
  </div>;
}
