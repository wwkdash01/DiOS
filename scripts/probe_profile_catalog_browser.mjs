import assert from "node:assert/strict";
import fs from "node:fs/promises";
import { chromium } from "../node_modules/playwright/index.mjs";

const root = process.argv[2];
const url = "http://127.0.0.1:" + Number(process.argv[3] || 13349) + "/dios/";
const browser = await chromium.launch({ headless: true, channel: process.env.BROWSER_CHANNEL || undefined });
const checks = [], errors = [], writes = [];
const button = (scope, name) => scope.getByRole("button", { name, exact: true });
const nav = (page, label) => button(page.locator(".header-nav"), label).click();
const token = role => fs.readFile(root + "/" + role + ".token", "utf8");

async function login(role) {
  const page = await browser.newPage({ locale: "zh-CN", viewport: { width: 1520, height: 1060 } });
  page.setDefaultTimeout(8000);
  page.on("pageerror", error => errors.push(error.name));
  page.on("response", response => {
    const method = response.request().method();
    if (method !== "GET") writes.push([method, new URL(response.url()).pathname.split("/")[4], response.status()]);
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

async function catalog(page) {
  await page.getByText("执行配置与指纹", { exact: true }).click();
  const field = page.getByLabel("执行配置指纹（SHA-256）");
  const digest = await field.inputValue();
  assert.match(digest, /^[a-f0-9]{64}$/);
  await field.focus();
  assert.equal(await field.evaluate(el => el.selectionEnd - el.selectionStart), 64);
  assert.equal(await page.locator(".tr-profile code").textContent(), "review");
  return digest;
}

async function roles() {
  for (const role of ["permitted", "restricted"]) {
    const page = await login(role);
    const profiles = (await (await request(page, role, "runtime/profiles")).json()).items;
    assert.equal(await button(page, "模型").count(), 0);
    for (const resource of ["models", "mcp-servers", "skills", "runtime/applications"]) {
      assert.equal((await request(page, role, resource)).status(), 401);
    }
    for (const resource of ["models", "mcp-servers", "skills"]) {
      const denied = await page.request.post(url + "api/os/" + resource, {
        headers: { "X-DiOS-Access-Token": await token(role) }, data: { name: "forbidden" },
      });
      assert.equal(denied.status(), 401);
    }
    if (role === "permitted") {
      assert.equal(await catalog(page), profiles[0].profile_digest);
      assert.match(await page.locator(".tr-profile").innerText(), /subject:a/);
      await page.setViewportSize({ width: 390, height: 844 });
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > innerWidth), false);
      await page.locator(".tr-profile").screenshot({ path: root + "/authorized.png" });
      await page.getByLabel("语言", { exact: true }).selectOption("en");
      assert.equal(await page.getByLabel("Profile digest (SHA-256)").inputValue(), profiles[0].profile_digest);
      await page.route("**/api/os/runtime/profiles", route => route.fulfill({ status: 503, json: {} }));
      await button(page.locator(".tr-heading"), "Refresh").click();
      await page.locator(".tr-notice[role=status]").waitFor();
      assert.equal(await page.locator(".tr-profile").count(), 0);
      checks.push("permitted-profile-matches-api", "mobile-english", "simulated-catalog-failure-clears-digest");
    } else {
      assert.deepEqual(profiles, []);
      await page.getByText(/subject:b/).waitFor();
      assert.equal(await page.locator(".tr-profile").count(), 0);
      assert.equal(await page.getByRole("combobox", { name: "执行 Agent" }).isDisabled(), true);
      await page.locator(".tr-sidebar form").screenshot({ path: root + "/restricted.png" });
      checks.push("restricted-empty-catalog");
    }
    checks.push(role + "-management-denied");
    await page.close();
  }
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
  for (const checked of [true, false]) {
    if (!checked) {
      await agent.click();
      await drawer.locator("select").last().selectOption("");
      await save();
    }
    for (const label of ["Skills", "MCP"]) {
      await button(agent, label).click();
      await drawer.getByRole("checkbox").setChecked(checked);
      await save();
    }
    await page.reload();
    await agent.waitFor();
    const [row] = await (await request(page, "operator", "agents")).json();
    assert.equal(row.model, checked ? "demo-model" : "");
    assert.deepEqual(row.skills, checked ? ["demo-skill"] : []);
    assert.equal(row.mcp_server_ids.length, Number(checked));
    assert.equal((await agent.innerText()).includes("MCP: 1"), checked);
    const state = checked ? "bound" : "unbound";
    await agent.screenshot({ path: root + "/" + state + ".png" });
    checks.push(state + "-verified-after-reload");
  }
}

async function remove(page) {
  for (const [resource, name] of [["models", "demo-model"], ["mcp-servers", "demo-mcp"], ["skills", "demo-skill"]]) {
    await nav(page, resource === "models" ? "模型" : "能力注册表");
    if (resource === "skills") await page.locator(".registry-tabs").getByText("Skills", { exact: true }).click();
    const card = page.locator(".entity-card, .registry-resource-card").filter({ hasText: name });
    const del = button(card, "删除");
    page.once("dialog", dialog => dialog.dismiss());
    await del.click();
    assert.equal((await (await request(page, "operator", resource)).json()).length, 1);
    page.once("dialog", dialog => dialog.accept());
    const deleted = page.waitForResponse(r => r.request().method() === "DELETE");
    await del.click();
    assert.equal((await deleted).status(), 204);
    await page.reload();
    assert.deepEqual(await (await request(page, "operator", resource)).json(), []);
    checks.push(resource + "-cancel-then-delete");
  }
}

try {
  const page = await login("operator");
  await nav(page, "应用接入");
  await page.getByText("e2ag-work", { exact: true }).first().waitFor();
  await nav(page, "任务与成果");
  const digest = await catalog(page);
  assert.equal(digest, (await (await request(page, "operator", "runtime/profiles")).json()).items[0].profile_digest);
  await page.locator(".tr-sidebar form").screenshot({ path: root + "/operator.png" });
  checks.push("operator-contract-and-profile");
  await resources(page);
  await bindings(page);
  await roles();
  await remove(page);
  assert.deepEqual(errors, []);
  await fs.writeFile(root + "/browser.json", JSON.stringify({ passed: true, checks, writes, errors }, null, 2) + "\n");
  console.log(JSON.stringify({ passed: true, checks: checks.length }));
} finally {
  await browser.close();
}
