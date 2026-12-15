import {createHmac, randomBytes} from "node:crypto";
import assert from "node:assert/strict";
import fs from "node:fs/promises";
import { chromium } from "../node_modules/playwright/index.mjs";

const root = process.argv[2];
const url = "http://127.0.0.1:" + Number(process.argv[3] || 13496) + "/dios/";
const browser = await chromium.launch({ headless: true, channel: process.env.BROWSER_CHANNEL || undefined });
const checks = [], errors = [], writes = [], reads = {};
const button = (scope, name) => scope.getByRole("button", { name, exact: true });
const nav = (page, label) => button(page.locator(".header-nav"), label).click();
const token = role => fs.readFile(root + "/" + role + ".token", "utf8");

async function login(role) {
  const page = await browser.newPage({ locale: "zh-CN", viewport: { width: 1520, height: 1060 } });
  page.setDefaultTimeout(8000);
  page.on("pageerror", error => errors.push(error.name));
  page.on("response", response => {
    const method = response.request().method();
    const path = new URL(response.url()).pathname;
    if (!path.startsWith("/dios/api/os/")) return;
    const resource = path.slice("/dios/api/os/".length);
    if (method === "GET") reads[role + " " + resource] = response.status();
    else writes.push([method, resource, response.status()]);
  });
  await page.goto(url);
  await page.getByPlaceholder("Access Token", { exact: true }).fill(await token(role));
  await button(page, "进入").click();
  await button(page, "任务与成果").waitFor();
  return page;
}

async function request(page, role, resource) {
  return page.request.get(url + "api/os/" + resource, { headers: { "X-DiOS-Access-Token": await token(role) } });
}

async function resources(page) {
  const drawer = page.locator(".drawer");
  const save = button(drawer, "保存");
  const create = async (resource, name) => {
    assert.equal(await save.isEnabled(), true);
    const saved = page.waitForResponse(r => r.request().method() === "POST" && r.url().endsWith("/" + resource));
    await save.click();
    assert.equal((await saved).status(), 201);
    await page.reload();
    await page.getByText(name, { exact: true }).first().waitFor();
    checks.push(resource + "-validated-created-reloaded");
  };
  await nav(page, "模型");
  await page.getByText("添加模型", { exact: true }).click();
  await drawer.locator("input").first().fill("demo-model");
  await drawer.getByPlaceholder("实际模型名，如 gpt-4o").fill("demo");
  const base = drawer.getByPlaceholder("https://api.openai.com/v1");
  await base.fill("invalid");
  assert.equal(await save.isDisabled(), true);
  await base.fill("http://127.0.0.1:18080/v1");
  await create("models", "demo-model");

  await nav(page, "能力注册表");
  await button(page, "手动注册").click();
  await drawer.getByPlaceholder("e.g. git-perf").fill("demo-mcp");
  const endpoint = drawer.getByPlaceholder("https://example.com/mcp");
  await endpoint.fill("invalid");
  assert.equal(await save.isDisabled(), true);
  await endpoint.fill("http://127.0.0.1:18080/mcp");
  await create("mcp-servers", "demo-mcp");

  await page.locator(".registry-tabs").getByText("Skills", { exact: true }).click();
  await button(page, "手动创建").click();
  const name = drawer.getByPlaceholder("e.g. code-review");
  await name.fill("Invalid name");
  assert.equal(await save.isDisabled(), true);
  await name.fill("demo-skill");
  await drawer.locator("textarea").first().fill("Check a synthetic sample.");
  await drawer.locator("textarea").last().fill("---\nname: demo-skill\ndescription: Check a synthetic sample.\n---\nRead the sample.");
  await create("skills", "demo-skill");
}

async function bindings(page) {
  const drawer = page.locator(".drawer");
  const agent = page.locator(".entity-card").filter({ hasText: "demo-agent" });
  const save = async () => {
    const saved = page.waitForResponse(r => /\/agents(\/[^/]+)?$/.test(r.url()) && r.request().method() !== "GET");
    await button(drawer, "保存").click();
    assert.ok((await saved).ok());
    if (await drawer.isVisible()) await drawer.locator(".drawer-header button").click();
  };
  await nav(page, "智能体");
  await page.locator(".add-card").first().click();
  await drawer.locator("input").first().fill("demo-agent");
  await drawer.locator("select").first().selectOption("task");
  await drawer.locator("select").last().selectOption("demo-model");
  await save();
  await agent.click();
  await drawer.locator("textarea").last().fill(JSON.stringify({governance:{
    allowed_event_sources:["github/demo/*"],allowed_event_types:["git.push"],
  }}));
  await save();
  for (const label of ["Skills", "MCP"]) {
    await button(agent,label).click();
    await drawer.getByRole("checkbox").check();
    await save();
  }
  await page.reload();
  await agent.getByText("MCP: 1").waitFor();
  assert.match(await agent.innerText(), /Skills: 1/);
  await shot(agent, "agent");
  checks.push("operator: create, edit, bind model, skill and MCP, reload");
}

const secret = randomBytes(32).toString("hex");
const {target,running,image,desktop_relay} = JSON.parse(await fs.readFile(root + "/ready","utf8"));
const report = {image, desktop_relay, checks, errors, reads, writes};
const shot = (area,name) => area.screenshot({path:root+"/"+name+".png"});
const row = (page,name) => page.locator(".entity-card").filter({hasText:name});
async function click(page,area,label,pattern,status=200) {
  const pending = page.waitForResponse(r => pattern.test(r.url()) && r.request().method() !== "GET");
  await button(area,label).click();
  const response = await pending;
  assert.equal(response.status(),status,label + " " + response.status());
  if (status !== 204) return response.json();
}
async function targets() {
  for (const role of ["c","b","a"]) {
    const page = await login(role);
    page.on("dialog", d => d.accept());
    assert.equal(await button(page,"智能体").count(),0);
    for (const path of ["events/approvals/pending", "a2a/runtime/recovery","connectors","agents"]) {
      assert.equal((await request(page,role,path)).status(),401);
    }
    const area = page.locator(".service-targets");
    await area.locator("summary").click();
    await button(area,"查询获准服务").click();
    if (role === "c") {
      await area.getByText("没有获准服务").waitFor();
      assert(!((await page.locator("body").innerText()).includes(target)));
    } else {
      await button(area,target).click();
      await area.getByText(/未确认就绪/).waitFor();
      assert.match(await area.innerText(), /tool-a/);
      if (role === "b") {
        assert.equal(await button(area,"对齐登记配置").count(),0);
        await shot(area, "read-only");
        const path = url + "api/os/runtime/agent-targets/" + target;
        const headers = {Authorization:"Bearer " + await token(role)};
        const current = await (await page.request.get(path,{headers})).json();
        const denied = await page.request.post(path,{headers,data:{
          profile_digest:current.profile_digest, expected_version:current.version,
        }});
        assert.equal(denied.status(),403);
        assert.deepEqual(await (await page.request.get(path,{headers})).json(),current);
        checks.push("b: direct configuration denied 403, target unchanged");
      } else {
        const saved = await click(page,area,"对齐登记配置",/agent-targets\/sandbox-/);
        assert(saved.configured && !saved.applied_version_verified);
        await button(area,target).click();
        await area.getByText(/登记配置已对齐/).waitFor();
        await shot(area,"aligned");
        await button(area,running).click();
        await area.getByText(/running · 健康检查通过/).waitFor();
        assert.equal(await button(area,"对齐登记配置").count(),0);
        await shot(area,"healthy");
        checks.push("a: separate running Service health confirmed through Docker endpoint");
      }
    }
    checks.push(role + ": operator pages denied, service grants checked");
    await page.close();
  }
}
async function connector(page) {
  await nav(page,"连接器");
  const drawer = page.locator(".drawer");
  await page.getByLabel("连接器类型").selectOption("git_webhook");
  const filter = page.getByPlaceholder("按来源筛选");
  await filter.fill("other");
  assert.equal(await page.locator(".entity-card").count(),0);
  await filter.fill("github");
  const card = row(page,"Git Webhook");
  await button(card,"配置").click();
  await drawer.locator("select").selectOption("gitlab");
  await drawer.locator('input[type=password]').fill(secret);
  await click(page, drawer, "保存", /\/connectors$/,201);
  await card.getByText("已启用").waitFor();
  await button(card,"配置").click();
  await drawer.locator("select").selectOption("github");
  await click(page,drawer,"保存",/\/connectors\//);
  await drawer.waitFor({state:"hidden"});
  await shot(card,"connector");
  checks.push("operator: type and source filters, create connector, change platform");
}
async function subscribe(page) {
  await nav(page,"智能体");
  const drawer = page.locator(".drawer");
  await button(row(page,"demo-agent"),"订阅").click();
  await button(drawer,"+ 添加订阅").click();
  const source = drawer.locator("select");
  await source.selectOption("github/*");
  await drawer.getByText("代码推送",{exact:true}).click();
  await click(page,drawer,"确认添加",/\/subscriptions$/,201);
  await button(drawer,"编辑订阅").click();
  await source.selectOption("__custom");
  await drawer.getByPlaceholder("如 github/my-org/my-repo").fill("github/demo/review");
  await click(page,drawer,"保存订阅",/\/subscriptions\//);
  await drawer.getByText("github/demo/review",{exact:true}).waitFor();
  assert.equal(await drawer.locator(".sub-schedule-status").count(),0);
  await shot(drawer.locator(".sub-editor"),"subscription");
  await drawer.locator(".drawer-header button").click();
  const subscriptions = page.waitForResponse(r => r.url().endsWith("/os/subscriptions"));
  await nav(page,"拓扑");
  assert.equal((await subscriptions).status(),200);
  await page.locator(".react-flow__node").filter({hasText:"demo-agent"}).first().waitFor();
  checks.push("operator: topology loaded all subscriptions");
  checks.push("operator: subscribe git.push, narrow to one repository");
}
async function manual(page, name, data, source) {
  await button(page,"事件目录").click();
  await button(page.locator(".catalog-type-row").filter({hasText:"git.push"}),"触发").click();
  const drawer=page.locator(".drawer");
  await drawer.getByPlaceholder("manual/test").fill(source);
  await drawer.getByPlaceholder("如 refs/heads/main").fill(name);
  if (name === "review-one") {
    await drawer.locator("textarea").fill("[");
    await button(drawer,"触发事件").click();
    await drawer.getByRole("alert").waitFor();
    assert(!writes.some(entry => entry[1] === "events/manual"));
    checks.push("invalid JSON blocked before dispatch");
  }
  await drawer.locator("textarea").fill(JSON.stringify(data));
  return click(page,drawer,"触发事件",/\/events\/manual$/);
}
async function events(page) {
  await nav(page,"事件");
  const area = page.locator(".event-operations");
  for (const [name,decision] of [["review-one","rejected"],["review-two","approved"]]) {
    const event = await manual(page,name,{requested_action:"secret.read",environment:"production",sample:name},"github/demo/review");
    assert.equal(event.status,"approval_required");
    assert.equal(event.matched_agents.length,1);
    await area.locator("summary").click();
    await button(area,"刷新审批与指标").click();
    await button(area,event.event_id).click();
    await area.getByText(new RegExp("^" + name)).waitFor();
    await area.getByPlaceholder("决定理由").fill("Synthetic decision");
    const result = await click(page,area,decision==="approved"?"通过事件":"拒绝事件",/\/decision$/);
    assert.equal(result.event_log_id,event.event_id);
    assert.equal(result.status,decision);
    await area.getByText(/待审批 · 0/).waitFor();
    await shot(area,decision);
    const refreshed = await request(page,"operator","events/" + event.event_id + "/activity-overview");
    const activity = await refreshed.json();
    assert.equal(activity.items.length,decision === "approved" ? 1 : 0);
    assert.equal(activity.status,decision === "approved" ? "dispatched" : "approval_rejected");
    checks.push("operator: " + decision + " matched synthetic event by ID, tasks " + activity.items.length);
  }
  const body = JSON.stringify({ref:"refs/heads/test",repository:{full_name:"demo/webhook"}});
  const receive = signature => fetch(url+"api/os/events/webhook/github",{method:"POST",body,
    headers:{"Content-Type":"application/json","X-GitHub-Event":"push","X-Hub-Signature-256":"sha256="+signature}});
  assert.equal((await receive("invalid")).status,403);
  const response=await receive(createHmac("sha256",secret).update(body).digest("hex"));
  assert.equal(response.status,200);
  const event=await response.json();
  assert.equal(event.status,"dispatched");
  await button(page,"刷新").first().click();
  await page.getByText("github/demo/webhook",{exact:true}).first().click();
  await page.locator(".event-detail").getByText(event.event_id,{exact:true}).waitFor();
  await shot(page.locator(".event-item").filter({hasText:"github/demo/webhook"}),"webhook");
  checks.push("loopback webhook: bad signature 403, signed delivery visible by event ID");
  const failed = await manual(page,"unready",{},"github/demo/unready");
  assert.equal(failed.status,"failed");
  assert.equal(failed.matched_agents.length,1);
  await page.getByText("github/demo/unready",{exact:true}).first().click();
  const detail = page.locator(".event-detail");
  await shot(page.locator(".event-item").filter({has:detail}),"failed");
  await click(page,detail,"手动重试",/\/retry$/);
  await detail.getByText(/1 \/ 3/).first().waitFor();
  await button(detail,"查询关联活动").click();
  await detail.locator(".event-activity").getByText("2 · failed").waitFor();
  await shot(page.locator(".event-item").filter({has:detail}),"retry");
  checks.push("operator: missing workspace, failed delivery, one retry failed");
  await button(page,"活动总览").click();
  await page.getByText("demo-agent",{exact:true}).first().waitFor();
  checks.push("operator: activity timeline");
}
async function protocol(page) {
  await nav(page,"智能体");
  const area = page.locator(".compatibility");
  await area.locator("summary").click();
  await button(area,"读取恢复状态").click();
  const reconciled = await click(page,area,"主动对账",/\/runtime\/reconcile/);
  assert.equal(reconciled.status.unresolved_executions,1);
  await area.getByText(/未观测到实例/).waitFor();
  await button(area,"检查端点能力").click();
  await area.getByText(/DiOS · v/).waitFor();
  await area.locator("select").selectOption({label:"Agent · demo-agent"});
  await button(area,"检查端点能力").click();
  await area.getByText(/demo-agent · v/).waitFor();
  await area.getByText(/demo-model · MCP 1/).waitFor();
  await shot(area,"agent-card");
  await button(area,"核对任务").first().click();
  await area.locator("output").getByText("failed",{exact:true}).waitFor();
  await shot(area,"compatibility");
  await area.locator("select").selectOption({label:"Profile · review"});
  await button(area,"检查端点能力").click();
  await area.getByText(/Test Agent · v/).waitFor();
  await area.getByPlaceholder("Task ID").fill("missing-task");
  const response = await click(page,area,"tasks/get",/\/runtime\/a2a\/profiles\/review$/);
  assert.equal(response.error.code,-32001);
  report.profile_rpc_error = response.error.code;
  await area.locator("output").getByText(/RPC -/).waitFor();
  await shot(area,"protocol");
  checks.push("operator: recovery status, reconcile, platform and Agent cards, task detail and tasks/get, profile card and RPC error");
}
async function remove(page) {
  const agent=row(page,"demo-agent");
  const drawer=page.locator(".drawer");
  await button(agent,"订阅").click();
  await click(page,drawer,"删除",/\/subscriptions\//,204);
  await drawer.getByText(/暂未配置事件订阅/).waitFor();
  await drawer.locator(".drawer-header button").click();
  await click(page,agent,"删除",/\/agents\//,204);
  await agent.waitFor({state:"hidden"});
  await nav(page,"连接器");
  await click(page,row(page,"Git Webhook"),"删除",/\/connectors\//,204);
  await page.reload();
  await row(page,"Git Webhook").waitFor();
  assert.equal(await button(row(page,"Git Webhook"),"删除").count(),0);
  checks.push("operator: delete subscription, Agent, connector");
}
try {
  const page=await login("operator");
  page.on("dialog", d=>d.accept());
  await resources(page);
  await bindings(page);
  await targets();
  await connector(page);
  await subscribe(page);
  await events(page);
  await protocol(page);
  await remove(page);
  assert.deepEqual(errors,[]);
  assert(!JSON.stringify(report).includes(secret));
  await fs.writeFile(root+"/browser.json",JSON.stringify(report,null,2)+"\n");
  console.log(checks);
} finally {await browser.close();}
