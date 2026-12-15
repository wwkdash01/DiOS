import assert from "node:assert/strict";
import fs from "node:fs/promises";
import { chromium } from "../node_modules/playwright/index.mjs";

const root = process.argv[2];
const url = "http://127.0.0.1:" + Number(process.argv[3] || 13498) + "/dios/";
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
    if (method !== "GET") writes.push([method, new URL(response.url()).pathname.split("/").slice(4).join("/"), response.status()]);
  });
  await page.goto(url);
  await page.getByPlaceholder("Access Token", { exact: true }).fill(await token(role));
  await button(page, "进入").click();
  await button(page, "任务与成果").waitFor();
  return page;
}

const fixture = JSON.parse(await fs.readFile(root + "/ready"));
const os = url + "api/os/";
const field = (scope, name) => scope.getByLabel(name, {exact:true});
const shot = (scope, name) => scope.screenshot({path: root + "/" + name + ".png"});
const panel = page => page.locator(".upgrade-panel");
const denials = [];

async function open(role) {
  const page = await login(role);
  page.on("dialog", dialog => dialog.accept());
  await button(page.locator(".header-nav"), "任务与成果").click();
  await field(page, "工作目标").waitFor();
  if (role === "operator") await panel(page).locator("summary").first().click();
  return page;
}

async function check(page, label, path, status = 200) {
  const pending = page.waitForResponse(r => r.url() === os + path);
  await button(panel(page), label).click();
  const result = await pending;
  if (result.status() !== status) throw Error(label + " " + result.status() + " " + await result.text());
  return result.json();
}
async function blocked(page, role, path, data, status) {
  const headers = {"X-DiOS-Access-Token":await token(role)};
  const response = await page.request.fetch(os + path, {headers, data, method:data ? "POST" : "GET"});
  assert.equal(response.status(), status);
  denials.push([role,path,status,(await response.json()).detail]);
}
async function status(page) {return check(page, "查询升级状态", "upgrade/status");}
async function reconcile(page) {
  const result = page.waitForResponse(r => r.url() === os + "upgrade/status");
  await check(page, "核对任务与服务回执", "a2a/runtime/reconcile?limit=32");
  return (await result).json();
}

try {
  const reader = await open("reader");
  assert.equal(await panel(reader).count(), 0);
  await blocked(reader, "reader", "upgrade/status", undefined, 401);
  await blocked(reader, "reader", "runtime/adoptions/preview", {task_id:fixture.task, native_id:fixture.native}, 401);
  await reader.close();
  checks.push("principal cannot open upgrade controls or preview adoptions");

  const page = await open("operator");
  const area = panel(page);
  const current = await status(page);
  assert.equal(current.mode, "running");
  assert.equal(current.unknown_service_calls, 2);
  assert(current.service_calls.some(c => c.id === fixture.calls.complete && c.result_complete));
  assert(current.service_calls.some(c => c.id === fixture.calls.late && !c.result_retained));
  const drain = await check(page, "发起排空", "upgrade/drain");
  assert.equal(drain.kernel.mode, "draining");
  assert.equal(drain.ready_for_cutover, false);
  assert(await button(area, "停止已排空服务").isDisabled());
  await blocked(page, "operator", "upgrade/settle-services", {}, 409);
  await shot(area, "blocked");
  const after = await reconcile(page);
  assert.equal(after.unknown_service_calls, 1);
  assert.equal(after.service_calls[0].id, fixture.calls.late);
  assert.equal(after.ready_for_cutover, false);
  checks.push("drained both ledgers, incomplete call blocks settlement, one full receipt projected");

  const adoption = area.locator(".adoption");
  await adoption.locator("summary").click();
  await field(adoption, "原任务 ID").fill("missing");
  await field(adoption, "原容器完整 ID").fill(fixture.native);
  assert.equal((await check(page,"预览接管","runtime/adoptions/preview",409)).detail,"ADOPTION_TASK_NOT_ACTIVE");
  await shot(adoption, "unavailable");
  await field(adoption, "原任务 ID").fill(fixture.task);
  const preview = await check(page,"预览接管","runtime/adoptions/preview");
  assert.equal(preview.record.identity.native_id, fixture.native);
  assert.equal(preview.new_grants, false);
  await field(adoption, "接管理由").fill("Original process inspected");
  assert(await button(adoption, "执行接管").isDisabled());
  await field(adoption, "已确认原控制端停止写入").check();
  await shot(adoption, "preview");
  const receipt = await check(page, "执行接管", "runtime/adoptions");
  assert.equal(receipt.digest, preview.digest);
  assert(receipt.adopted && !receipt.repeated && !receipt.new_grants);
  await adoption.getByText(/已接管原执行/).waitFor();
  await shot(adoption, "adopted");
  await adoption.locator("summary").click();
  checks.push("missing task rejected, original Docker identity inspected, explicit quiescence, digest matched, no new grants");

  await fs.writeFile(root + "/release", "");
  for (let i = 0; i < 200; i++) {
    if (await fs.access(root + "/released").then(() => true, () => false)) break;
    await new Promise(resolve => setTimeout(resolve, 100));
  }
  await fs.access(root + "/released");
  const settled = await reconcile(page);
  assert.equal(settled.unknown_service_calls, 0);
  assert(settled.ready_to_stop_services && !settled.ready_for_cutover);
  const cutover = await check(page,"停止已排空服务","upgrade/settle-services");
  assert(cutover.ready_for_cutover && cutover.service_objects === 0);
  await area.getByText("已具备切换条件，尚未切换版本。").waitFor();
  await shot(area, "ready");
  const stale = await open("operator");
  await status(stale);
  const resumed = await check(page,"恢复接单","upgrade/resume");
  assert(resumed.revision > cutover.revision && resumed.kernel.revision > cutover.kernel.revision);
  assert.equal((await check(stale,"恢复接单","upgrade/resume",409)).detail,"VERSION_CONFLICT");
  await stale.close();
  const final = await status(page);
  assert.equal(final.mode, "running");
  assert.equal(final.kernel.mode, "running");
  assert.equal(final.ready_for_cutover, false);
  await shot(area, "running");
  checks.push("original process unchanged through adoption, late complete receipt settles unknown, service stopped, cutover ready, both ledgers resumed, stale revision blocked");
  assert.deepEqual(errors, []);
  const summary = [current,drain,after,settled,cutover,final].map(row => ({
    mode:row.mode, revision:row.revision, kernel:row.kernel.mode, kernelRevision:row.kernel.revision,
    services:row.service_objects, unknown:row.unknown_service_calls, ready:row.ready_for_cutover,
    active:row.active_protocol_tasks, canStop:row.ready_to_stop_services,
  }));
  await fs.writeFile(root + "/browser.json", JSON.stringify({browser:browser.version(), checks, writes, denials, summary, errors}, null, 2) + "\n");
  console.log(checks);
} finally {await browser.close();}
