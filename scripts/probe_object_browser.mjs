import assert from "node:assert/strict";
import fs from "node:fs/promises";
import { chromium } from "../node_modules/playwright/index.mjs";

const root = process.argv[2];
const url = "http://127.0.0.1:" + Number(process.argv[3] || 13504) + "/dios/";
const browser = await chromium.launch({ headless: true, channel: process.env.BROWSER_CHANNEL || undefined });
const checks = [], errors = [], writes = [];
const button = (scope, name) => scope.getByRole("button", { name, exact: true });
const token = role => fs.readFile(root + "/" + role + ".token", "utf8");

async function login(role) {
  const page = await browser.newPage({ locale: "zh-CN", viewport: { width: 1520, height: 1980 } });
  page.setDefaultTimeout(8000);
  page.on("pageerror", error => errors.push(error.name));
  page.on("response", response => {
    const method = response.request().method();
    if (method !== "GET") writes.push([method, new URL(response.url()).pathname.split("/").slice(5).join("/"), response.status()]);
  });
  await page.goto(url);
  await page.getByPlaceholder("Access Token", { exact: true }).fill(await token(role));
  await button(page, "进入").click();
  await button(page, "任务与成果").waitFor();
  return page;
}

const runtime = url + "api/os/runtime/";
const field = (scope, name) => scope.getByLabel(name, {exact:true});
const shot = (scope, name) => scope.screenshot({path: root + "/" + name + ".png"});
const nav = (page, name) => button(page.locator(".header-nav"), name).click();
const denials = [];

async function send(scope, name, path, status = 200, method = "POST") {
  const pending = scope.page().waitForResponse(r => r.url() === runtime + path && r.request().method() === method);
  await button(scope, name).click();
  const result = await pending;
  if (result.status() !== status) throw Error(name + " " + result.status() + " " + (await result.text()).slice(0,98));
  return result.json();
}

async function deny(page, role, path, status) {
  const result = await page.request.get(runtime + path, {headers:{"X-DiOS-Access-Token":await token(role)}});
  assert.equal(result.status(), status, path);
  denials.push([role, path, status]);
}

const click = (scope,name) => button(scope,name).click();
const entry = async (role) => {
  const page = await login(role);
  page.on("dialog", d => d.accept());
  await nav(page,"任务与成果");
  const panel=page.locator(".object-panel");
  await click(panel,"运行对象");
  return panel;
};
const select = async (area,id,version=1) => {
  await field(area,"对象 ID").first().fill(id);
  await field(area,"版本").first().fill(String(version));
};
const upload = (area,text) => field(area,"选择文件").setInputFiles({name:"demo.txt",mimeType:"text/plain",buffer:Buffer.from(text)});
const content = async (area,name,expected) => {
  const done=area.page().waitForEvent("download");
  await click(area,name);
  const data=await fs.readFile(await (await done).path(),"utf8");
  assert.equal(data,expected);
};
async function search(area,expected) {
  await field(area,"关键词").fill("sample");
  const hits=await send(area,"按当前权限检索","knowledge/search");
  assert.equal(hits.items.length,expected?1:0);
  if (expected) {
    assert.equal(hits.items[0].text,expected);
    await area.getByText(expected,{exact:true}).waitFor();
  } else {
    await area.getByText("无匹配的可见内容").waitFor();
    assert.equal(await area.locator("article,a[download]").count(),0);
  }
  return hits.items[0];
}

try {
  const a=await entry("a"), b=await entry("b"), op=await entry("operator");
  const first="sample: edition one", second="sample: edition two";
  await upload(a,first);
  const obj=await send(a,"发布新文件","objects/files");
  const id=obj.ref.id;
  const base="objects/file/"+id+"/versions";
  const v1=base+"/1",v2=base+"/2";
  await upload(a,second);
  assert.deepEqual((await send(a,"发布下一版本","objects/files")).ref,{...obj.ref,version:2});
  assert.equal((await send(a,"查询版本列表",base+"?after=0",200,"GET")).items.length,2);
  await click(a,"file · "+id+" · v1");
  await click(a,"文本预览（限 1 MiB）");
  await a.getByText(first,{exact:true}).waitFor();
  await content(a,"下载此版本",first);
  await shot(a,"version");
  await upload(b,"hidden");
  await send(b,"发布新文件","objects/files",403);
  await select(b,id);
  assert.equal((await send(b,"查询版本列表",base+"?after=0",200,"GET")).items.length,0);
  await send(b,"打开版本",v1,404,"GET");
  assert.equal(await button(b,"下载此版本").count(),0);
  assert.equal(await button(b,"查询授权与留存").count(),0);
  for(const path of ["/download","/relations","/policy","/lifecycle"]) await deny(b.page(),"b",v1+path,path==="/policy"||path==="/lifecycle"?403:404);
  await shot(b,"hidden");
  checks.push("publisher a created two revisions, preview and bytes match, b cannot publish or read, no download or admin controls");
  await select(op,id);
  const manage = async () => {
    await click(op,"查询授权与留存");
    await op.locator("details.object-policy").waitFor();
  };
  await manage();
  const links=op.locator(".object-links");
  await links.locator("summary").click();
  await select(links,id,2);
  await send(links,"关联对象","objects/relations");
  await op.getByRole("status").waitFor();
  assert.equal((await send(a,"查看关系",v1+"/relations?after=",200,"GET")).items.length,1);
  await shot(a,"relations");
  await links.locator("summary").click();
  const policy=op.locator(".object-policy");
  await policy.locator("summary").click();
  await click(policy,"添加主体");
  await field(policy,"主体 ID").last().fill("b");
  await field(policy,"授权到期").last().fill(String(Math.floor(Date.now()/1000)+1800));
  async function save() {
    await field(policy,"确认替换全部授权").check();
    await send(policy,"保存授权",v1+"/policy",200,"PUT");
    await field(policy,"确认替换全部授权").waitFor({state:"visible"});
    await op.getByRole("status").waitFor();
  }
  await save();
  await shot(op,"policy");
  await send(b,"打开版本",v1,200,"GET");
  assert.equal((await send(b,"查看关系",v1+"/relations?after=",200,"GET")).items.length,0);
  await send(b,"文本预览（限 1 MiB）",v1+"/download",404,"GET");
  await b.getByRole("alert").waitFor();
  assert(!(await b.innerText()).includes(first));
  checks.push("linked exact versions, metadata-only grant hides inaccessible target and refuses preview");
  await click(op,"知识检索");
  await click(op,"查看检索能力");
  await op.locator("pre").first().waitFor();
  await shot(op,"capabilities");
  const source="knowledge/sources/sample-source";
  await field(op,"来源 ID").fill("sample-source");
  const editor=op.locator(".knowledge-editor");
  await editor.locator("summary").click();
  await select(editor,id);
  for(const [name,value] of Object.entries({namespace:"demo",key:"sample",version:"one",locator:"record/1"})) await field(editor,name).fill(value);
  await send(op,"保存来源",source,200,"PUT");
  await op.locator(".knowledge-source").waitFor();
  await shot(op,"source");
  await click(b,"知识检索");
  await search(b);
  await field(b,"来源 ID").fill("sample-source");
  await send(b,"查询来源",source,404,"GET");
  assert.equal(await b.locator(".knowledge-editor").count(),0);
  await click(a,"知识检索");
  const hit=await search(a,first);
  assert.deepEqual(hit.object_ref,obj.ref);
  assert.equal(hit.source_revision,1);
  await content(a,"下载引用版本",first);
  await shot(a,"citation");
  await send(a,"核对当前来源",source,200,"GET");
  await a.locator(".knowledge-source").waitFor();
  await deny(b.page(),"c",v1+"/download",401);
  await deny(b.page(),"c",source,401);
  const forbidden=await b.page().request.put(runtime+source,{headers:{"X-DiOS-Access-Token":await token("b")},
    data:{expected_revision:1,idempotency_key:"not-operator",state:"deleted"}});
  assert.equal(forbidden.status(),403);
  denials.push(["b","PUT "+source,403]);
  checks.push("capabilities and source configured, citation matches issuer bytes, read without download permission yields no content or source, cross-scope credential denied");

  await click(op,"运行对象");
  await select(op,id);
  await manage();
  await policy.locator("summary").click();
  const bRow=policy.locator(".ops-row").filter({has:op.page().locator('input[value="b"]')});
  await field(bRow,"object.download").check();
  await save();
  await search(b,first);
  await content(b,"下载引用版本",first);
  await button(bRow,"移除此项").click();
  await save();
  await send(b,"下载引用版本",v1+"/download",404,"GET");
  await b.getByRole("alert").waitFor();
  assert(!(await b.innerText()).includes(first));
  assert.equal(await button(b,"下载引用版本").count(),0);
  await shot(b,"revoked");
  await search(b);
  await shot(b,"no-results");
  checks.push("authorized citation download succeeds, revocation blocks old click and removes stale content and download controls");

  await click(op,"知识检索");
  await field(op,"来源 ID").fill("sample-source");
  await send(op,"查询来源",source,200,"GET");
  await op.locator(".knowledge-source").waitFor();
  await editor.locator("summary").click();
  await select(editor,id,2);
  await field(editor,"version").fill("two");
  await send(op,"保存来源",source,200,"PUT");
  const updated=await search(a,second);
  assert.equal(updated.source_revision,2);
  assert.equal(updated.object_ref.version,2);
  await shot(a,"updated");
  await send(op,"移除来源",source,200,"PUT");
  await search(a);
  checks.push("source replacement returns only the new object revision, removing the source removes the hit");
  await click(op,"运行对象");
  await select(op,id);
  await manage();
  await field(op,"留存截止").fill(String(Math.floor(Date.now()/1000)+3600));
  await send(op,"保存留存",v1+"/retention",200,"PUT");
  await op.getByRole("status").waitFor();
  await field(op,"删除原因").fill("cleanup");
  assert.equal((await send(op,"删除版本",v1+"/delete",409)).detail,"OBJECT_RETENTION_ACTIVE");
  await op.getByRole("alert").waitFor();
  await shot(op,"blocked");
  await select(op,id,2);
  await manage();
  await field(op,"删除原因").fill("cleanup");
  await send(op,"删除版本",v2+"/delete");
  await op.getByText(/· deleted ·/).waitFor();
  await op.locator("summary",{hasText:"留存详情"}).click();
  await shot(op,"deleted");
  await click(a,"运行对象");
  await select(a,id,2);
  await send(a,"打开版本",v2,404,"GET");
  await deny(a.page(),"a",v2+"/download",404);
  checks.push("retained revision cannot be deleted, second revision tombstoned and unavailable to publisher");
  assert.deepEqual(errors,[]);
  await fs.writeFile(root+"/browser.json",JSON.stringify({browser:browser.version(),checks,writes,denials,errors},null,2)+"\n");
  console.log(checks);
} finally {await browser.close();}
