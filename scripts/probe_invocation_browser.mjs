import assert from "node:assert/strict";
import fs from "node:fs/promises";
import { chromium } from "../node_modules/playwright/index.mjs";

const root = process.argv[2];
const url = "http://127.0.0.1:" + Number(process.argv[3] || 13497) + "/dios/";
const browser = await chromium.launch({ headless: true, channel: process.env.BROWSER_CHANNEL || undefined });
const checks = [], errors = [], writes = [];
const button = (scope, name) => scope.getByRole("button", { name, exact: true });
const token = role => fs.readFile(root + "/" + role + ".token", "utf8");

async function login(role) {
  const page = await browser.newPage({ locale: "zh-CN", viewport: { width: 1520, height: 1060 } });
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

const {run, other} = JSON.parse(await fs.readFile(root + "/ready"));
const runtime = url + "api/os/runtime/";
const tools = "runs/" + run + "/tools";
const denials = [];
const field = (scope, name) => scope.getByLabel(name, {exact:true});
const shot = (scope, name) => scope.screenshot({path: root + "/" + name + ".png"});
const panel = page => page.locator(".tr-tools");
const item = (page, id) => panel(page).locator(".tr-tool-item").filter({hasText:id});
const region = (page, name) => page.getByRole("region", {name, exact:true});

async function tick(name) {
  await fs.writeFile(root + "/" + name, "");
  for (let i = 0; i < 100; i++) {
    await new Promise(resolve => setTimeout(resolve, 100));
    if (await fs.access(root + "/" + name + ".done").then(() => true, () => false)) return;
  }
  throw Error("Fixture did not complete " + name);
}

async function write(page, scope, label, path, expected = 200) {
  const pending = page.waitForResponse(r => r.url() === runtime + path && r.request().method() === "POST");
  await button(scope, label).click();
  const r = await pending;
  if (r.status() !== expected) throw Error(label + " " + r.status() + " " + await r.text());
  return r.json();
}

// Negative probes only for actions that the UI cannot offer.
async function blocked(page, role, path, status, data, credential) {
  const headers = {"X-DiOS-Access-Token": await token(role)};
  if (credential) headers["X-DiOS-Approver-Token"] = await token(credential);
  const result = await page.request.fetch(runtime + path, {headers, data, method:data ? "POST" : "GET"});
  const code = (await result.json()).detail;
  assert.equal(result.status(), status, path + " " + code);
  denials.push([role, path, status, code]);
  return code;
}

async function open(role) {
  const page = await login(role);
  await button(page.locator(".header-nav"), "任务与成果").click();
  if (role === "operator") await page.locator(".tr-run-title").filter({hasText:"Review sample"}).first().click();
  else {
    await field(page, "工作目标").waitFor();
    assert.equal(await field(page, "定时执行").count(), 0);
    await page.goto(url + "#console/tasks/" + run);
  }
  await panel(page).waitFor();
  return page;
}

async function calls(page) {
  const area = panel(page);
  await area.getByText("申请工具调用", {exact:true}).click();
  await field(area, "工具 ID").fill("tool-a");
  const args = field(area, "调用参数（JSON）");
  await args.fill("[]");
  await button(area, "提交调用申请").click();
  await area.getByText("调用参数必须是 JSON 对象。").waitFor();
  await args.fill("{}");
  assert.equal((await write(page, area, "提交调用申请", tools, 422)).detail, "INVALID_TOOL_ARGUMENTS");
  async function create(query) {
    await args.fill(JSON.stringify({query}));
    const call = await write(page, area, "提交调用申请", tools, 202);
    assert.equal(call.state, "awaiting_approval");
    await item(page, call.id).waitFor();
    return call;
  }
  const first = await create("sample-1");
  const second = await create("sample-2");
  const path = tools + "/" + first.id;
  const decision = {decision:"approved", expected_version:1};
  const body = {tool_id:first.tool_id, arguments:first.arguments, attempt_id:first.attempt_id,
    session_id:"session-other", idempotency_key:"wrong-session"};
  assert.equal(await blocked(page, "operator", tools, 409, body), "SESSION_CHANGED");
  await blocked(page, "operator", "runs/" + other + "/tools/" + first.id + "/approval", 404, decision, "independent");
  await blocked(page, "operator", path + "/approval", 403, decision, "operator");
  const owner = item(page, first.id);
  await field(owner, "独立审批凭据").fill(await token("owner"));
  assert(await button(item(page, second.id), "批准本次调用").isDisabled());
  assert.equal((await write(page, owner, "批准本次调用", path + "/approval", 409)).detail, "APPROVER_MUST_BE_INDEPENDENT");
  assert.equal(await field(owner, "独立审批凭据").inputValue(), "");
  checks.push("operator request bound to current session, JSON and schema checks, separate credentials, owner denied, wrong run/session denied");

  const reader = await open("b");
  await item(reader, first.id).waitFor();
  assert.equal(await field(reader, "独立审批凭据").count(), 0);
  assert.equal(await panel(reader).getByText("申请工具调用").count(), 0);
  await blocked(reader, "b", path + "/approval", 404, decision, "independent");
  await blocked(reader, "b", "run-schedules", 401);
  await blocked(reader, "b", "schedules", 401);
  await shot(panel(reader), "reader");
  await reader.close();

  const approver = await open("c");
  const firstRow = item(approver, first.id);
  const secondRow = item(approver, second.id);
  await firstRow.getByText("查看调用参数").click();
  await firstRow.getByText(/sample-1/).waitFor();
  await field(firstRow, "独立审批凭据").fill(await token("other"));
  assert.equal((await write(approver, firstRow, "批准本次调用", path + "/approval", 403)).detail, "AUTH_APPROVER_MISMATCH");
  await field(secondRow, "独立审批凭据").fill(await token("independent"));
  await field(secondRow, "审批说明").fill("Out of scope");
  const denied = await write(approver, secondRow, "拒绝", tools + "/" + second.id + "/approval");
  assert.equal(denied.state, "denied");
  await field(firstRow, "独立审批凭据").fill(await token("independent"));
  await field(firstRow, "审批说明").fill("Checked sample-1");
  const approved = await write(approver, firstRow, "批准本次调用", path + "/approval");
  assert.equal(approved.approver, "subject:c");
  assert.equal(approved.state, "prepared");
  await firstRow.getByText("等待派发").waitFor();
  assert.equal(await button(approver, "派发本次调用").count(), 0);
  await shot(panel(approver), "decisions");
  assert.equal(await blocked(approver, "c", path + "/approval", 409, decision, "independent"), "VERSION_CONFLICT");
  await blocked(approver, "c", path + "/dispatch", 403, {expected_version:2});
  await approver.close();
  checks.push("reader cannot decide or access timers, approver subject mismatch rejected, independent refusal and approval, stale decision and principal dispatch rejected");

  await button(area, "刷新").click();
  assert.equal((await write(page, owner, "派发本次调用", path + "/dispatch", 503)).detail, "RUNTIME_UNAVAILABLE");
  await button(area, "刷新").click();
  await button(owner, "校验并恢复回执").waitFor();
  const normal = await create("sample-3");
  const row = item(page, normal.id);
  await field(row, "独立审批凭据").fill(await token("independent"));
  await write(page, row, "批准本次调用", tools + "/" + normal.id + "/approval");
  const completed = await write(page, row, "派发本次调用", tools + "/" + normal.id + "/dispatch");
  assert.equal(completed.state, "succeeded");
  await write(page, page, "撤销工作授权", "runs/" + run + "/revoke");
  await area.getByText("申请工具调用", {exact:true}).waitFor({state:"detached"});
  const revoked = await blocked(page, "operator", tools, 403, {...body, session_id:first.session_id, idempotency_key:"revoked"});
  assert.equal(revoked, "AUTH_REVOKED");
  // Leave an independent second attempt pending until its worker lease lapses.
  const old = await login("operator");
  await button(old.locator(".header-nav"), "任务与成果").click();
  await old.locator(".tr-run-title").filter({hasText:"Separate work"}).click();
  const oldTools = "runs/" + other + "/tools";
  await panel(old).getByText("申请工具调用", {exact:true}).click();
  await field(panel(old), "工具 ID").fill("tool-a");
  await field(panel(old), "调用参数（JSON）").fill('{"query":"expired"}');
  const pending = await write(old, panel(old), "提交调用申请", oldTools, 202);
  const stale = item(old, pending.id);
  await field(stale, "独立审批凭据").fill(await token("independent"));
  await tick("overdue");
  const refused = await write(old, stale, "批准本次调用", oldTools + "/" + pending.id + "/approval", 409);
  assert.equal(refused.detail, "STALE_OWNER");
  await panel(old).getByText("原执行实例已失去所有权。").waitFor();
  assert.equal(await field(stale, "独立审批凭据").count(), 0);
  await shot(panel(old), "stale");
  await old.close();
  checks.push("independent approval of an outstanding call after worker lease expiry rejected with STALE_OWNER");
  await button(area, "刷新").click();
  await button(owner, "登记为待对账").waitFor();
  await shot(owner, "overdue");
  assert.equal((await write(page, owner, "登记为待对账", path + "/reconcile")).state, "result_unknown");
  assert.equal((await write(page, owner, "校验并恢复回执", path + "/receipt-recover")).state, "succeeded");
  await field(area, "调用 ID").fill(first.id);
  const receipt = page.waitForResponse(r => r.url() === runtime + path);
  await button(area, "查询调用凭证").click();
  const detail = await (await receipt).json();
  const record = area.getByRole("article", {name:"调用凭证"});
  await record.getByText(detail.result_object_ref.id).waitFor();
  for (const stage of ["request","approval","dispatch","reconcile","receipt"]) assert(detail.evidence.some(e => e.stage === stage));
  await shot(record, "receipt");
  const download = page.waitForEvent("download");
  await button(record, "下载工具结果").click();
  const result = JSON.parse(await fs.readFile(await (await download).path()));
  assert.equal(result.content[0].text, "sample-1: OK");
  const viewer = await open("b");
  const view = panel(viewer);
  await field(view, "调用 ID").fill(first.id);
  await button(view, "查询调用凭证").click();
  await view.getByText("已记录本地回执").waitFor();
  assert.equal(await button(view, "下载工具结果").count(), 0);
  await blocked(viewer, "b", "runs/" + run + "/artifacts/" + detail.result_object_ref.id + "/download", 404);
  await viewer.close();
  assert.equal(await fs.readFile(root + "/calls","utf8"), '"sample-1"\n"sample-3"\n');
  checks.push("one local MCP call per approved invocation, successful dispatch, authorized download only, injected post-receipt 503, revocation denies subsequent request, overdue reconcile and recovery, result artifact and audit stages");
}

async function timers(page) {
  await button(page.locator(".header-nav"), "任务与成果").click();
  const plan = region(page, "定时任务");
  const health = region(page, "调度器健康");
  const cron = region(page, "订阅定时调度");
  await health.getByText("任务定时调度", {exact:true}).click();
  await health.getByText("订阅定时调度", {exact:true}).click();
  await shot(health, "scheduler");
  await field(page, "工作目标").fill("Scheduled sample");
  await field(page, "定时执行").check();
  const expression = field(page, "执行时间（Cron · UTC）");
  await expression.fill("invalid");
  assert.equal((await write(page, page, "创建定时任务", "run-schedules", 422)).detail, "INVALID_CRON_EXPRESSION");
  await expression.fill("* * * * *");
  const created = await write(page, page, "创建定时任务", "run-schedules", 201);
  const path = "run-schedules/" + created.id;
  const row = plan.locator("article");
  const reason = field(row, "操作原因");
  await button(row, "暂停定时").waitFor();
  assert(await button(row, "暂停定时").isDisabled());
  await reason.fill("Check configuration");
  const stale = await login("operator");
  await button(stale.locator(".header-nav"), "任务与成果").click();
  const outdated = region(stale, "定时任务").locator("article");
  await field(outdated, "操作原因").fill("Concurrent change");
  assert.equal((await write(page, row, "暂停定时", path + "/control")).enabled, false);
  assert.equal((await write(stale, outdated, "暂停定时", path + "/control", 409)).detail, "VERSION_CONFLICT");
  await outdated.getByText("配置已更新，请刷新后重新操作。").waitFor();
  await shot(outdated, "conflict");
  await stale.close();
  await reason.fill("Enable scheduled work");
  assert.equal((await write(page, row, "恢复定时", path + "/control")).enabled, true);
  await tick("change");
  const refresh = page.waitForResponse(r => r.url().startsWith(runtime + "run-schedules?"));
  await button(plan, "刷新定时任务").click();
  await row.getByText("SCHEDULE_BINDING_CHANGED").waitFor();
  await reason.fill("Retry before changing binding");
  const resolved = await write(page, row, "重试派发", path + "/occurrences/" +
    (await (await refresh).json()).items[0].active.id + "/resolve");
  assert.equal(resolved.active.state, "pending");
  await tick("retry");
  await button(plan, "刷新定时任务").click();
  await button(row, "重试派发").waitFor();
  await reason.fill("Drop outdated occurrence");
  assert.equal((await write(page, row, "跳过本轮", path + "/occurrences/" + resolved.active.id + "/resolve")).active.state, "discarded");
  await reason.fill("Approve new service identity");
  assert.equal((await write(page, row, "按当前服务策略重新授权", path + "/reauthorize")).binding.actor, "service:renewed");
  await tick("next");
  await button(plan, "刷新定时任务").click();
  await row.getByText("执行已接收").waitFor();
  await button(row, "触发历史").click();
  await row.getByText("已跳过").waitFor();
  await shot(plan, "schedule");
  checks.push("invalid cron rejected, created UTC schedule, paused, concurrent stale control rejected, resumed, binding drift blocked, retry, discard, reauthorize, next tick accepted and history displayed");

  for (const action of ["retry","discard"]) {
    const sub = cron.locator("article").filter({hasText:"timer-" + action});
    await sub.getByText("待处理", {exact:true}).waitFor();
    const label = action === "retry" ? "重试派发" : "跳过本轮";
    assert(await button(sub, label).isDisabled());
    await field(sub, "操作原因").fill("Reviewed " + action);
    const pending = page.waitForResponse(r => r.url().startsWith(runtime + "schedules/occurrences/") && r.request().method() === "POST");
    await button(sub, label).click();
    const response = await pending;
    assert.equal(response.status(), 200);
    const result = await response.json();
    assert.equal(result.state, action === "retry" ? "pending" : "discarded");
    assert.equal(result.resolution.entries[0].action, action);
    await button(sub, "触发历史").click();
    await sub.getByText("Reviewed " + action, {exact:false}).first().waitFor();
  }
  await page.setViewportSize({width:1520, height:2000});
  await shot(cron, "subscriptions");
  checks.push("both scheduler observations, durable subscription dead letters, retry and discard with history");
}

try {
  const page = await open("operator");
  await calls(page);
  await timers(page);
  assert.deepEqual(errors, []);
  await fs.writeFile(root + "/browser.json", JSON.stringify({browser: browser.version(), checks, errors, writes, denials}, null, 2) + "\n");
  console.log(checks);
} finally { await browser.close(); }
