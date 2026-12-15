import assert from "node:assert/strict";
import fs from "node:fs/promises";
import { pathToFileURL } from "node:url";
import { chromium } from "../node_modules/playwright/index.mjs";

const root = await fs.realpath(process.argv[2]);
const origin = "http://127.0.0.1:" + Number(process.argv[3] || 13479);
const browser = await chromium.launch({ headless: true, channel: process.env.BROWSER_CHANNEL || undefined });
const checks = [], writes = [], errors = [];
const page = await browser.newPage({ locale: "zh-CN", viewport: { width: 1550, height: 980 } });
page.setDefaultTimeout(7000);
const button = (el, name) => el.getByRole("button", { name, exact: true });
const nav = name => button(page.locator(".header-nav"), name).click();
const text = value => page.getByText(value, { exact: true }).first();
const drawer = page.locator(".drawer");
const credential = page.getByPlaceholder("Access Token", { exact: true });
const shot = (el, name) => el.screenshot({ path: root + "/" + name + ".png" });
let ssoPosts = 0;
await page.route("**/*", route => {
  if (new URL(route.request().url()).origin !== origin) return route.abort();
  return route.continue();
});
page.on("pageerror", error => errors.push(error.name));
page.on("response", response => {
  const method = response.request().method();
  const path = new URL(response.url()).pathname;
  if (path === "/oauth2/sign_out") ssoPosts++;
  if (method !== "GET") writes.push([method, path.replace(/\/[a-f0-9]{10,}$/, "/{id}"), response.status()]);
});

async function login(role, success = true) {
  await credential.fill(await fs.readFile(root + "/" + role + ".token", "utf8"));
  await button(page, "进入").click();
  if (success) await button(page, "退出登录").waitFor();
  else {
    await page.locator("form p").last().filter({hasText:/无效|失效/}).waitFor();
    assert.equal(await page.evaluate(() => sessionStorage.getItem("dios_access_token") === null), true);
  }
}

async function logout() {
  const exit = button(page,"退出登录");
  await exit.scrollIntoViewIfNeeded();
  await exit.click();
  await credential.waitFor();
  assert.equal(await credential.inputValue(), "");
  assert.equal(await page.evaluate(() => sessionStorage.getItem("dios_access_token") === null), true);
  assert.equal(await page.locator(".app-header").count(), 0);
}

async function save(resource, method) {
  const response = page.waitForResponse(r => r.request().method() === method &&
    new URL(r.url()).pathname.startsWith("/dios/api/os/" + resource));
  await button(drawer, "保存").click();
  assert.equal((await response).status(), method === "POST" ? 201 : 200);
  await drawer.waitFor({ state: "hidden" });
  await page.reload();
}

async function resources() {
  await nav("模型");
  await text("添加模型").click();
  await drawer.locator("input").first().fill("demo-model");
  await drawer.getByPlaceholder("实际模型名，如 gpt-4o").fill("sample");
  await drawer.getByPlaceholder("https://api.openai.com/v1").fill(origin + "/unused");
  await save("models", "POST");
  await text("demo-model").click();
  await drawer.getByPlaceholder("实际模型名，如 gpt-4o").fill("sample-edited");
  await save("models","PUT");
  await text("sample-edited").waitFor();
  await shot(page.locator(".entity-card").filter({hasText:"sample-edited"}), "model");
  checks.push("model-create-edit-reload");

  await nav("能力注册表");
  const query = page.getByPlaceholder("按名称或能力搜索，例如 github、database");
  await query.fill("missing");
  await button(page,"搜索 Registry").click();
  await page.getByText(/没有匹配的 MCP/).waitFor();
  await query.fill("demo");
  await button(page,"搜索 Registry").click();
  await text("example/demo-mcp").waitFor();
  await shot(page.locator(".registry-results"), "registry");
  await button(page.locator(".registry-results"), "注册").click();
  await save("mcp-servers", "POST");
  const mcp = page.locator(".registry-resource-card").filter({hasText:"demo-mcp"});
  await button(mcp,"编辑").click();
  await drawer.getByPlaceholder("https://example.com/mcp").fill(origin+"/revised");
  await save("mcp-servers","PUT");
  await mcp.getByText(/revised/).waitFor();
  await shot(mcp, "mcp");
  checks.push("local-registry-empty-search-register-edit-reload");

  await page.locator(".registry-tabs").getByText("Skills", { exact: true }).click();
  const skillQuery = page.getByPlaceholder("按名称或用途搜索");
  await skillQuery.fill("missing");
  await button(page,"搜索目录").click();
  await text("没有匹配的 Skill").waitFor();
  await skillQuery.fill("mcp-builder");
  await button(page,"搜索目录").click();
  await text("mcp-builder").waitFor();
  checks.push("curated-skill-search-empty-then-match");
  const card = page.locator(".registry-resource-card").filter({hasText:"local-sample"});
  const git = page.getByPlaceholder("Git repository URL");
  async function submit(status) {
    await git.fill(pathToFileURL(root + "/sample.git").href);
    const result = page.waitForResponse(r => r.url().endsWith("/skills/import-git"));
    await button(page,"检查并注册").click();
    assert.equal((await result).status(),status);
  }
  await submit(201);
  await button(card,"编辑").click();
  await drawer.locator("textarea").first().fill("Updated local registration");
  await save("skills","PUT");
  await card.getByText(/Updated local registration/).waitFor();
  await shot(card,"skill");
  await submit(409);
  await page.locator(".registry-error").filter({hasText:/409.*already imported/}).waitFor();
  await page.reload();
  await card.getByText(/Updated local registration/).waitFor();
  assert.equal(await card.count(),1);
  assert.match(await fs.readFile(root+"/workspace/skills/local-sample/SKILL.md","utf8"), /Check the sample/);
  checks.push("local-git-import-edit-duplicate-409-one-registration");
}

try {
  await page.goto(origin + "/dios/");
  await login("a");
  await text("执行配置与指纹").click();
  await page.getByText(/subject:a/).first().waitFor();
  await page.reload();
  await button(page, "退出登录").waitFor();
  await page.setViewportSize({width:390,height:844});
  await button(page,"退出登录").scrollIntoViewIfNeeded();
  await shot(page.locator(".app-header"), "mobile");
  await logout();
  await page.setViewportSize({width:1550,height:980});
  checks.push("mobile-token-logout");
  await shot(page.locator("form"),"signed-out");
  await login("b");
  await page.getByText(/subject:b/).first().waitFor();
  assert.equal(await page.getByText(/subject:a/).count(), 0);
  assert.equal(await button(page,"模型").count(),0);
  const forbidden = await page.request.post(origin + "/dios/api/os/skills/import-git", {
    headers: {"X-DiOS-Access-Token":await fs.readFile(root+"/b.token","utf8")},
    data: {url:pathToFileURL(root + "/sample.git").href},
  });
  assert.equal(forbidden.status(),401);
  checks.push("restricted-import-denied-401");
  await logout();
  checks.push("same-page-a-reload-logout-clears-credential-login-b");
  await fs.writeFile(root+"/disable-a","");
  await login("a",false);
  await login("operator");
  await resources();
  await logout();
  assert.equal(ssoPosts,0);
  checks.push("revoked-a-rejected-operator-logout-no-sso-call");

  await page.route("**/api/auth/status", route => route.fulfill({json:{access_token_required:false}}));
  await page.reload();
  await page.locator(".app-header").waitFor();
  assert.equal(await button(page,"退出登录").count(),0);
  checks.push("simulated-anonymous-no-logout");
  await page.route("**/api/auth/status", route => route.fulfill({json:{mode:"browser_sso"}}));
  // Simulate proxy injection on this loopback origin only.
  const localIdentity = await fs.readFile(root + "/b.token", "utf8");
  await page.route(origin + "/dios/api/os/**", route => route.continue({
    headers: { ...route.request().headers(), "X-DiOS-Access-Token": localIdentity },
  }));
  await page.route("**/oauth2/sign_out",route => {
    assert.equal(route.request().method(),"POST");
    assert.equal(route.request().headers()["x-csrf-token"],"1");
    return route.fulfill({status:204});
  });
  await page.reload();
  await button(page,"退出登录").click();
  await text("企业登录").waitFor();
  assert.equal(ssoPosts,1);
  checks.push("simulated-browser-sso-existing-post-with-csrf");
  assert.deepEqual(errors,[]);
  await fs.writeFile(root+"/browser.json",JSON.stringify({browser:browser.version(),checks,writes,errors},null,2)+"\n");
} finally {
  await browser.close();
}
