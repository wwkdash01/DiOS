import assert from "node:assert/strict";
import fs from "node:fs/promises";
import { chromium } from "../node_modules/playwright/index.mjs";

const root = process.argv[2];
const url = "http://127.0.0.1:" + Number(process.argv[3] || 13505) + "/dios/";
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
const {call,run,legacy}=JSON.parse(await fs.readFile(root+"/ready","utf8"));
const open=async (role) => {
  const p=await login(role);
  p.on("dialog",d=>d.accept());
  await nav(p,"任务与成果");
  return p;
};
const traceResults=[];
async function chart(page,name,path,action="查询火焰图") {
  const scope=page.locator(".run-trace");
  const trace=await send(scope,action,path,200,"GET");
  assert(trace.unknown.includes("model"));
  await scope.locator(".trace-chart").waitFor();
  const phases=trace.spans.map(v=>v.phase);
  traceResults.push({name,mode:trace.mode,state:trace.state,duration_ms:trace.duration_ms,missing:trace.missing,
    spans:trace.spans.map(({phase,start_ms,duration_ms,state,source})=>({phase,start_ms,duration_ms,state,source}))});
  await shot(scope,name);
  return {trace,phases,scope};
}
async function toolTrace() {
  const p=await open("operator");
  await p.goto(url+"#console/tasks/"+run);
  await p.locator(".run-trace summary").click();
  const {scope,phases}=await chart(p,"invocation","runs/"+run+"/trace");
  for(const phase of ["waiting_model","tool_approval","mcp"]) assert(phases.includes(phase),phase);
  await button(scope.locator(".trace-list"),"mcp").first().click();
  await scope.locator(".trace-focus").getByText(/tool-a/).first().waitFor();
  await shot(scope,"tool");
  const member=await open("b");
  await member.goto(url+"#console/tasks/"+run);
  await member.locator(".run-trace summary").click();
  const allowed=await chart(member,"reader","runs/"+run+"/trace");
  assert(allowed.phases.includes("mcp"));
  assert.equal(allowed.trace.mode,"task");
  checks.push("subject with explicit run.read and tool.read can inspect this shared task");
  checks.push("MCP and approval spans with exact tool drill-down under the invocation fixture");
}
async function review() {
  const page=await open("operator");
  const calls=page.locator(".run-trace");
  await calls.locator("summary").click();
  const recent=await send(calls,"最近服务调用","service-traces?limit=20",200,"GET");
  assert(recent.items.some(row=>row.call_id===call));
  const {trace,phases}=await chart(page,"service","service-traces/"+call,call);
  assert.equal(trace.call_id,call);
  for(const k of ["run","first_event","user_first_text","first_text","upstream"]) assert(phases.includes(k),k);
  await field(calls,"X-Call-Id").fill(legacy);
  const old=await chart(page,"legacy","service-traces/"+legacy);
  assert.equal(old.trace.duration_ms,null);
  assert.equal(old.trace.missing.run,"NOT_RECORDED");
  assert.equal(await old.scope.locator(".trace-bar").count(),0);
  checks.push("missing optional timing record returns unknown duration with no fabricated bars");
  await field(calls,"X-Call-Id").fill("absent");
  await send(calls,"查询火焰图","service-traces/absent",404,"GET");
  await calls.getByRole("alert").waitFor();
  assert.equal(await calls.locator(".trace-chart").count(),0);
  await field(calls,"X-Call-Id").fill(call);
  await chart(page,"lookup","service-traces/"+call);
  checks.push("real Service call identified via recent list and X-Call-Id, first text and gateway stages present, absent call clears prior timing");
  const reader=await open("b");
  await reader.locator(".object-panel").waitFor();
  assert.equal(await reader.locator(".tr-workers,.tr-capacity,.consumption-panel,.run-trace").count(),0);
  for(const path of ["workers","capacity","consumption","service-traces","service-traces/"+call]) await deny(reader,"b",path,403);
  const cap=page.locator(".tr-capacity");
  await cap.locator("summary").click();
  await click(cap,"新增额度");
  await field(cap,"额度标识").fill("local-limit");
  await field(cap,"并发上限").fill("2");
  await field(cap,"单任务工具派发上限").fill("3");
  await send(cap,"保存额度","capacity",200,"PUT");
  await click(cap,"修改额度");
  await field(cap,"并发上限").fill("1");
  await send(cap,"保存额度","capacity",200,"PUT");
  await cap.getByText(/并发上限.*1/).first().waitFor();
  await shot(cap,"capacity");
  const health=page.locator(".tr-scheduler-health");
  await health.locator("details").first().waitFor();
  await shot(health,"scheduler");
  checks.push("operator capacity created and edited, scheduler observation opened, regular subject denied administrative reads");
  const accounts=page.locator(".consumption-panel");
  await accounts.locator("summary").click();
  await click(accounts,"新增账户");
  await field(accounts,"账户 ID").fill("test");
  await field(accounts,"账户上限").fill("30");
  await field(accounts,"每轮预留").fill("10");
  await accounts.getByLabel("执行要求").selectOption("reservation_only");
  await send(accounts,"保存账户","consumption/accounts",200,"PUT");
  await click(accounts,"修改账户");
  await field(accounts,"账户上限").fill("40");
  await send(accounts,"保存账户","consumption/accounts",200,"PUT");
  await accounts.getByText(/上限 40/).waitFor();
  await shot(accounts,"account");
  const panel=page.locator(".object-panel");
  await click(panel,"运行对象");
  await field(panel,"选择文件").setInputFiles({name:"sample.txt",mimeType:"text/plain",buffer:Buffer.from("test usage: 7")});
  const evidence=await send(panel,"发布新文件","objects/files");
  await field(page,"工作目标").fill("Trace sample");
  const pending=page.waitForResponse(r=>r.url()===runtime+"runs"&&r.request().method()==="POST");
  await click(page,"发起任务");
  const result=await pending;
  if (result.status()!==202) throw Error("task submit: "+result.status()+" "+(await result.text()).slice(0,90));
  const task=await result.json();
  const path="runs/"+task.id+"/trace";
  await page.locator(".run-trace summary").click();
  assert.equal((await chart(page,"queued",path)).trace.duration_ms,null);
  await deny(reader,"b",path,404);
  await fs.writeFile(root+"/work","review");
  for(let i=0;i<250;i++) {
    if(await fs.access(root+"/finished").then(()=>true,()=>false)) break;
    await new Promise(resolve=>setTimeout(resolve,100));
  }
  assert.equal(JSON.parse(await fs.readFile(root+"/finished")).state,"succeeded");
  const done=await chart(page,"task",path);
  for(const k of ["queue","attempt","authorization"]) assert(done.phases.includes(k),k);
  const attempt=done.trace.spans.find(v=>v.phase==="attempt").attempt_id;
  await page.locator(".tr-worker-row").first().waitFor();
  await page.getByText(/已预留|待对账/).first().waitFor();
  await page.getByText(attempt,{exact:false}).first().waitFor();
  await deny(reader,"b","runs/"+task.id+"/diagnostic-export",404);
  const file=page.waitForEvent("download");
  await click(page,"导出脱敏诊断包");
  const bytes=await fs.readFile(await (await file).path());
  assert.equal(bytes.subarray(0,2).toString(),"PK");
  await fs.writeFile(root+"/local.zip",bytes);
  checks.push("queued task duration unknown, real Docker Worker stages and budget observed after completion, unrelated subject denied, diagnostic ZIP downloaded");
  await page.goto(url+"#console/tasks");
  await accounts.locator("summary").click();
  await click(accounts,"刷新账户");
  await accounts.getByText(/已预留 10/).waitFor();
  await click(accounts,"登记结算");
  for(const [key,value] of Object.entries({"Attempt ID":attempt,"实际用量":"7","凭据 ID":evidence.ref.id,"SHA-256":"sha256:"+"0".repeat(64)})) await field(accounts,key).fill(value);
  assert.equal((await send(accounts,"提交结算","consumption/settlements",409)).detail,"CONSUMPTION_EVIDENCE_DIGEST_MISMATCH");
  await accounts.getByRole("alert").waitFor();
  await shot(accounts,"mismatch");
  await field(accounts,"SHA-256").fill(evidence.descriptor.digest);
  await send(accounts,"提交结算","consumption/settlements");
  await accounts.getByText(/已预留 0.*已结算 7.*剩余 33/).waitFor();
  await shot(accounts,"settled");
  checks.push("web-published evidence digest mismatch blocked, verified operator settlement consumed 7 of 40 and cleared reservation");
}
try {
  if(run) await toolTrace(); else await review();
  assert.deepEqual(errors,[]);
  await fs.writeFile(root+"/observations.json",JSON.stringify({browser:browser.version(),checks,writes,denials,traceResults,errors},null,2)+"\n");
  console.log(checks);
} finally {await browser.close();}
