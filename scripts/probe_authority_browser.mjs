import assert from "node:assert/strict";
import fs from "node:fs/promises";
import { chromium } from "../node_modules/playwright/index.mjs";

const root = process.argv[2];
const url = "http://127.0.0.1:" + Number(process.argv[3] || 13492) + "/dios/";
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

import { createHash, randomUUID } from "node:crypto";
const fixture = JSON.parse(await fs.readFile(root + "/ready"));
const report = {fixture, checks, writes, errors, runs: []};
const runtime = url + "api/os/runtime/";
const panel = page => page.locator(".tr-authority");
const shot = (scope, name) => scope.screenshot({path: root + "/" + name + ".png"});
const field = (scope, name) => scope.getByLabel(name, {exact:true});
async function api(page, role, path, status, method = "GET", data) {
  const response = await page.request.fetch(runtime + path, {method, data,
    headers:{Authorization:"Bearer " + await token(role)}});
  assert.equal(response.status(), status, path + " returned " + response.status());
  return response.json();
}
async function write(page, scope, label, path, expected) {
  const waiting = page.waitForResponse(r => r.url() === runtime + path && r.request().method() !== "GET");
  await button(scope, label).click();
  const response = await waiting;
  if (response.status() !== expected) throw Error(path + " " + response.status() + " " + await response.text());
  return response.json();
}
async function open(role) {
  const page = await login(role);
  page.on("dialog", dialog => dialog.accept());
  await page.getByText("执行主体与受控委派", {exact:true}).click();
  return page;
}
async function lookup(page, id) {
  const area = panel(page);
  await field(area, "主体 ID").fill(id);
  await button(area, "查询主体").click();
  await area.getByText(new RegExp("^" + id + " · ")).waitFor();
}
async function permissions(manager) {
  const area = panel(manager);
  const reader = await open("c");
  await lookup(reader, "a");
  assert.equal(await button(reader, "停用主体").count(), 0);
  assert.equal(await button(reader, "签发委派").count(), 0);
  await shot(panel(reader), "read-only");
  const old = await api(manager, "b", "principals/a", 200);
  const stop = {expected_revision:old.revision, expected_issuer:old.issuer, expected_scope:old.scope,
    idempotency_key:randomUUID(), enabled:false};
  await api(reader, "c", "principals/a/enabled", 403, "PUT", stop);
  assert.deepEqual(await api(manager, "b", "principals/a", 200), old);
  checks.push("c: visible principal, no write control, PUT 403, unchanged revision");
  await field(panel(reader), "主体 ID").fill("b");
  await button(reader, "查询主体").click();
  await panel(reader).getByRole("alert").waitFor();
  assert.equal(await panel(reader).getByRole("status").count(), 0);
  checks.push("c: other target denied, previous projection cleared");
  // Reproduce an older API which omits the optional response header.
  await manager.route("**/runtime/principals/a", async route => {
    const response = await route.fetch();
    const headers = response.headers();
    delete headers["dios-principal-actions"];
    await route.fulfill({status: response.status(), headers, body: await response.body()});
  }, {times:1});
  await lookup(manager, "a");
  assert.equal(await button(area, "停用主体").count(), 0);
  checks.push("b: old API response without action hint defaults to read-only");
  await lookup(manager, "a");
  await write(manager, area, "停用主体", "principals/a/enabled", 200);
  await button(area, "启用主体").waitFor();
  await api(manager, "a", "identity", 401);
  await shot(area, "disabled");
  await write(manager, area, "启用主体", "principals/a/enabled", 200);
  await button(area, "停用主体").waitFor();
  const now = await api(manager, "b", "principals/a", 200);
  assert.equal(now.revision, old.revision + 2);
  assert(now.enabled);
  await api(manager, "b", "principals/a/enabled", 409, "PUT", stop);
  assert.deepEqual(await api(manager, "b", "principals/a", 200), now);
  checks.push("b: disabled a, identity 401, re-enabled, stale PUT 409 unchanged");
  await reader.close();
}
async function issue(page) {
  const area = panel(page);
  const toggle = area.getByText("从上级授权签发委派", {exact:true});
  await toggle.click();
  await field(area, "上级授权引用").fill(fixture.parent);
  await field(area, "接收执行者").fill("service:a");
  const now = new Date();
  await field(area, "到期时间（本地）").fill(new Date(+now + (10 - now.getTimezoneOffset()) * 60000).toISOString().slice(0,16));
  await button(area, "添加权限项").click();
  for (const [index, permission] of fixture.permissions.entries()) {
    for (const [key, value] of Object.entries(permission)) await area.locator('[name=' + key + index + ']').fill(value);
  }
  const version = area.locator('[name=resource_version0]');
  await version.fill("ungranted");
  await write(page, area, "签发委派", "delegations", 403);
  await area.getByRole("alert").waitFor();
  assert.equal(await field(area, "已签发的委派引用").inputValue(), "");
  await version.fill(fixture.digest);
  const issued = await write(page, area, "签发委派", "delegations", 201);
  assert.deepEqual(issued.permissions, fixture.permissions);
  report.delegation = issued.id;
  await toggle.click();
  await page.reload();
  await page.getByText("执行主体与受控委派", {exact:true}).click();
  await field(area, "已签发的委派引用").fill(issued.id);
  await button(area, "查询委派").click();
  await area.getByText("委派链有效").waitFor();
  await shot(area, "delegated");
  await api(page, "a", "delegations/" + issued.id, 404);
  await api(page, "b", "delegations/" + issued.id + "/revoke", 409, "POST", {expected_version:0});
  assert((await api(page, "b", "delegations/" + issued.id, 200)).effective);
  checks.push("b: enlarged permission 403, allowed 201, reload lookup, non-issuer 404, stale revoke 409");
}
async function submit(page, goal, ref = "") {
  await field(page, "工作目标").fill(goal);
  await field(page, "委派授权引用（可选）").fill(ref);
  const request = page.waitForRequest(r => r.url() === runtime + "runs" && r.method() === "POST");
  const run = await write(page, page, "发起任务", "runs", 202);
  assert.equal((await request).postDataJSON().expected_profile_digest, fixture.digest);
  await page.waitForURL("**/tasks/" + run.id);
  return run.id;
}
async function complete(page) {
  const id = await submit(page, "Review sample-1", report.delegation);
  await button(page, "下载原文件").waitFor({timeout:30000});
  const run = await api(page, "a", "runs/" + id, 200);
  const attempt = run.attempts[0];
  assert(attempt.session_id && attempt.process_id > 0 && run.state === "succeeded");
  assert.equal(run.authorization.delegation.reference, report.delegation);
  const artifact = run.artifacts.find(x => x.kind === "result");
  await page.locator(".tr-detail").getByText("执行与来源证据", {exact:true}).click();
  await page.locator("article.tr-attempt").getByText(attempt.id, {exact:true}).waitFor();
  await button(page, "成果对象").click();
  await page.locator("article.tr-attempt").getByText(artifact.id, {exact:true}).waitFor();
  await shot(page.locator("details.tr-card").filter({hasText:"执行与来源证据"}), "evidence");
  const result = page.locator("section.tr-card").filter({has:button(page,"下载原文件")});
  await result.getByText(/sample-1: OK/).first().waitFor();
  await shot(result, "result");
  const waiting = page.waitForEvent("download");
  await button(page, "下载原文件").click();
  const digest = createHash("sha256").update(await fs.readFile(await (await waiting).path())).digest("hex");
  assert.equal(digest, artifact.digest);
  await api(page, "c", "runs/" + id, 404);
  await api(page, "c", "runs/" + id + "/artifacts/" + artifact.id + "/download", 404);
  report.runs.push({id, state:run.state, attempt:attempt.id, session:attempt.session_id, pid:attempt.process_id, artifact:artifact.id, digest});
  checks.push("a: submitted with profile digest and delegation, read evidence, preview and matching download; c: both 404");
}
async function stop(page, revoke) {
  const id = await submit(page, revoke ? "Hold: revoke" : "Hold: cancel");
  await page.getByText("确认运行中", {exact:true}).first().waitFor({timeout:30000});
  const path = "runs/" + id;
  const request = await write(page, page, revoke ? "撤销工作授权" : "取消任务", path + (revoke ? "/revoke" : "/cancel"), 200);
  assert(revoke ? request.authorization.state === "revoked" : request.cancel_requested);
  const current = page.locator("section.tr-card").filter({has: page.getByText(revoke ? "Hold: revoke" : "Hold: cancel", {exact:true})});
  await shot(current, revoke ? "revoke-request" : "cancel-request");
  await page.locator(".tr-metrics").getByText("已结束", {exact:true}).first().waitFor({timeout:30000});
  await shot(current, revoke ? "revoke-final" : "cancel-final");
  const final = await api(page, "a", path, 200);
  assert.equal(final.state, revoke ? "failed" : "cancelled");
  assert.equal(final.attempts[0].freshness, "final");
  if (revoke) assert.equal(final.attempts[0].error.code, "AUTH_REVOKED");
  assert(!final.artifacts.some(x => x.kind === "result"));
  report.runs.push({id, requested: request.state, cancel_requested:request.cancel_requested,
    authorization:request.authorization.state, state:final.state, error:final.attempts[0].error?.code, session:final.attempts[0].session_id});
  checks.push(revoke ? "a: grant revoked and process stopped" : "a: cancellation requested and process stopped");
}

try {
  const manager = await open("b");
  await manager.setViewportSize({width:390,height:844});
  await manager.getByLabel("语言", {exact:true}).selectOption("en");
  await manager.getByText("Execution principals and delegations", {exact:true}).waitFor();
  assert.equal(await panel(manager).evaluate(el => el.scrollWidth > el.clientWidth), false);
  await manager.getByLabel("Language", {exact:true}).selectOption("zh");
  await manager.setViewportSize({width:1520,height:1060});
  checks.push("b: English mobile principal panel fits viewport");
  await permissions(manager);
  await issue(manager);
  const page = await open("a");
  const stale = await api(page, "a", "runs", 409, "POST", {profile_id:"review", sample_id:"first-item",
    goal:"Stale digest", expected_profile_digest:"0".repeat(64), idempotency_key:randomUUID()});
  assert.equal(stale.detail, "PROFILE_VERSION_CONFLICT");
  assert.equal((await api(page, "a", "runs", 200)).items.length, 0);
  checks.push("a: stale profile digest 409, no run created");
  await complete(page);
  await write(manager, panel(manager), "撤销委派", "delegations/" + report.delegation + "/revoke", 200);
  await panel(manager).getByText("委派链无效").waitFor();
  await shot(panel(manager), "revoked");
  await field(page,"工作目标").fill("Try revoked");
  await write(page, page, "发起任务", "runs", 409);
  assert.equal((await api(page, "a", "runs", 200)).items.length,1);
  checks.push("revoked delegation rejected, no second run");
  await stop(page, false);
  await stop(page, true);
  assert.deepEqual(errors, []);
  await fs.writeFile(root + "/browser.json", JSON.stringify(report,null,2) + "\n");
  console.log(checks);
} finally {
  await browser.close();
}
