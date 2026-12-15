import { runtimeResponse, type ObjectReference as Ref } from "./runtime";

export interface Metadata {
  ref: Ref;
  descriptor: {digest:string; size:number; media_type:string} | null;
  created_at: number;
}
interface Page<T, K> {items:T[]; next_after: K | null}
export interface Link {id:string; relation:string; target: Ref | {namespace:string; key:string; version:string}}
export interface Policy {
  revision:number;
  grants: Array<{principal:{id:string}; actions:string[]; expires_at:number}>;
}
export interface Lifecycle {revision:number; state:string; retain_until:number; expires_at:number | null}
export interface Provenance {namespace:string; key:string; version:string; locator:string}
export interface Source {
  revision:number; state:string; object_ref:Ref | null; provenance:Provenance | null; expires_at:number | null;
}
export interface Hit {source_id:string; source_revision:number; object_ref:Ref; provenance:Provenance; text:string}

async function read<T>(path:string, method = "GET", data?:unknown):Promise<T> {
  const response = await runtimeResponse(path,{method, body: JSON.stringify(data)});
  return response.json();
}
function segment(id:string) {
  if (!id.trim() || id === "." || id === ".." || /[\\/]/.test(id)) throw Error("INVALID_ID");
  return encodeURIComponent(id);
}
const versions = (ref:Ref) => "/objects/" + ref.kind + "/" + segment(ref.id) + "/versions";
const path = (ref:Ref) => versions(ref) + "/" + ref.version;
const write = (expected_revision:number) => ({expected_revision,idempotency_key:crypto.randomUUID()});
const source = (id:string) => "/knowledge/sources/" + segment(id);

export const objects = {
  versions:(ref:Ref,after:number) => read<Page<Metadata,number>>(versions(ref) + "?after=" + after),
  metadata:(ref:Ref) => read<Metadata>(path(ref)),
  relations:(ref:Ref,after:string) => read<Page<Link,string>>(path(ref) + "/relations?" + new URLSearchParams({after})),
  link:(source:Ref,relation:string,target:Link["target"]) => read("/objects/relations","POST",{source,relation,target}),
  content:async (ref:Ref) => (await runtimeResponse(path(ref) + "/download")).blob(),
  publish:async (file:File, idempotency_key:string, current?:Ref) => {
    const bytes = new Uint8Array(await file.arrayBuffer());
    let data = "";
    for (let i=0;i<bytes.length;i+=8192) data += String.fromCharCode(...bytes.subarray(i,i+8192));
    return read<Metadata>("/objects/files","POST",{content_base64:btoa(data),idempotency_key,
      media_type:file.type || "application/octet-stream", object_id:current?.id, expected_version:current?.version || 0});
  },
  policy:(ref:Ref) => read<Policy>(path(ref)+"/policy"),
  grant:(ref:Ref,revision:number,grants:unknown[]) => read(path(ref)+"/policy","PUT",{...write(revision),grants}),
  lifecycle:(ref:Ref) => read<Lifecycle>(path(ref)+"/lifecycle"),
  retain:(ref:Ref,revision:number,retain_until:number,expires_at:number|null) =>
    read(path(ref)+"/retention","PUT",{...write(revision),retain_until,expires_at}),
  remove:(ref:Ref,revision:number,reason:string) => read(path(ref)+"/delete","POST",{...write(revision),reason}),
  capabilities:() => read<Record<string,unknown>>("/knowledge/capabilities"),
  search:(query:string,limit:number) => read<{items:Hit[];provider:string}>("/knowledge/search","POST",{query,limit}),
  source:(id:string) => read<Source>(source(id)),
  configure:(id:string,revision:number,body:Omit<Source,"revision">) =>
    read(source(id),"PUT",{...write(revision),...body}),
};
