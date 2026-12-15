import assert from "node:assert/strict";
import fs from "node:fs/promises";
import { chromium } from "../node_modules/playwright/index.mjs";

const root = process.argv[2];
const url = "http://127.0.0.1:" + Number(process.argv[3] || 13499) + "/dios/";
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

const data = JSON.parse(await fs.readFile(root + "/ready"));
const runtime = url + "api/os/runtime/";
const field = (scope, name) => scope.getByLabel(name, {exact:true});
const shot = (scope, name) => scope.screenshot({path: root + "/" + name + ".png"});
const nav = (page, name) => button(page.locator(".header-nav"), name).click();
const denials = [];

async function wait(name, timeout = 12) {
  for (let i = 0; i < timeout * 10; i++) {
    if (await fs.access(root + "/" + name).then(() => true, () => false)) return;
    await new Promise(resolve => setTimeout(resolve, 100));
  }
  throw Error("Fixture did not finish " + name);
}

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

async function approved(page, visible) {
  const area = page.locator(".approved-images");
  await area.locator("summary").click();
  const pending = page.waitForResponse(r => r.url().startsWith(runtime + "approved-images?"));
  await button(area,"查询获准镜像").click();
  const rows = (await (await pending).json()).items;
  assert.equal(rows.length, visible ? 1 : 0);
  if (visible) {
    assert.equal(rows[0].revision_ref, data.revision);
    assert.equal(rows[0].activation, "separate_approval_required");
    assert(!("cases" in rows[0]) && !("signed" in rows[0]));
    await area.getByText(data.image, {exact:true}).waitFor();
  } else await area.getByText("暂无可见的获准镜像").waitFor();
}

async function admissions(page) {
  await nav(page, "能力注册表");
  await page.locator(".registry-tabs").getByText("受控能力包", {exact:true}).click();
  const area = page.locator(".image-admissions"), path = "image-admissions/demo";
  await area.locator("summary").click();
  await button(area, "查询候选镜像").click();
  const initial = await send(area, "demo", path, 200, "GET");
  assert.equal(initial.image, data.image);
  assert.equal(initial.state, "available");
  assert.equal((await send(area, "发起验收", path + "/start")).state, "queued");
  await fs.writeFile(root + "/start", "");
  await wait("reported", 480);
  const failed = await send(area, "刷新当前准入", path, 200, "GET");
  if (data.policyTest) {
    assert.equal(failed.cases.find(item => item.id === "S03").state, "failed");
  } else {
    const report = JSON.parse(await fs.readFile(root + "/runner-1.json"));
    assert.equal(failed.state, report.state);
    assert.deepEqual(failed.cases, report.cases);
  }
  const focus = data.policyTest ? "S03" : "T03";
  await area.locator("article summary").filter({hasText:focus}).click();
  await shot(area, "initial");
  if (!failed.retryable) {
    assert.equal(failed.state, "passed");
    assert.equal(await button(area,"整组复验").count(),0);
    checks.push("runner passed on initial trial, no retry offered");
    return;
  }
  await approved(page, false);
  await page.locator(".approved-images summary").click();
  assert.equal((await send(area, "整组复验", path + "/retry")).state, "queued");
  await fs.writeFile(root + "/verify", "");
  checks.push("registered immutable image selected, failed or incomplete cases inspected, no approved entry, full retry queued");

  const catalog = page.locator(".package-catalog");
  await field(catalog, "包名称").fill("agent");
  await field(catalog, "包版本").fill("1");
  await button(catalog, "应用筛选").click();
  const card = catalog.locator(".package-card").filter({hasText:data.package.digest});
  await button(card, "查看包详情").click();
  const detail = page.locator(".package-detail");
  await detail.getByText(data.package.revision, {exact:true}).waitFor();
  await shot(detail, "package");
  await button(detail, "关闭详情").click();
  checks.push("filtered package digest, admission, files and exact release visible");

  await wait("verified", 480);
  const result = await send(area,"刷新当前准入",path,200,"GET");
  assert.equal(result.cases.length,16);
  if (!data.policyTest) {
    const report = JSON.parse(await fs.readFile(root + "/runner-2.json"));
    assert.equal(result.state, report.state);
    assert.deepEqual(result.cases, report.cases);
    checks.push("both reports match the independent local Docker runner, second verdict: " + result.state);
  } else assert.equal(result.state, "passed");
  await area.locator("article summary").filter({hasText:focus}).click();
  await shot(area, "retry");
  await field(area,"历史版本号").fill(String(failed.version));
  assert.equal((await send(area,"查看历史记录",path + "?version=" + failed.version,200,"GET")).state,failed.state);
  assert.equal(await button(area,"整组复验").count(),0);
  checks.push("prior version read only");
  const passed = result.state === "passed";
  for (const role of ["a","b"]) {
    const viewer = await login(role);
    await nav(viewer,"任务与成果");
    await approved(viewer,passed && role === "a");
    await shot(viewer.locator(".approved-images"),role === "a" ? "read-only" : "restricted");
    await deny(viewer,role,"image-admissions",403);
    await deny(viewer,role,path,403);
    await viewer.close();
  }
  await send(area,"刷新当前准入",path,200,"GET");
  if (!passed) {
    assert.equal(await button(area,"撤销镜像准入").count(),0);
    await approved(page,false);
    checks.push("unsuccessful retry excluded from both principal and operator approved views");
    return;
  }
  assert.equal((await send(area,"撤销镜像准入",path + "/revoke")).state,"revoked");
  await approved(page,false);
  checks.push("principal sees only authorized passed version, no private reports, revoke removes approval");
}

const executions = [], switches = [], evaluations = [];
async function work(ref) {
  await fs.writeFile(root + "/pending", ref);
  await fs.rename(root + "/pending", root + "/work");
  await wait("finished", 60);
  const result = JSON.parse(await fs.readFile(root + "/finished"));
  await fs.unlink(root + "/finished");
  assert.equal(result.state, "succeeded");
  if (data.pair) {
    assert.equal(result.revision,ref);
    assert.equal(result.image,data.pair.images[ref === data.first ? 0 : 1].id);
  }
  executions.push({ref, ...result});
  return result.id;
}

async function contracts(page) {
  await nav(page, "应用接入");
  const area = page.locator(".application-contracts");
  const path = "applications/compatibility";
  const known = await send(area,"检查登记兼容性",path);
  assert(known.compatible && known.registered_contract);
  await button(area,"载入候选契约").click();
  const source = area.locator("textarea");
  const changed = JSON.parse(await source.inputValue());
  changed.requires["worker-jsonl"] = ">=9";
  await source.fill(JSON.stringify(changed));
  const invalid = await send(area,"检查兼容性",path);
  assert(!invalid.compatible && invalid.issues.length);
  await area.getByText(/契约不兼容/).first().waitFor();
  await shot(area.locator(".studio-release-detail").last(),"incompatible");
  const review = area.locator(".revision-review");
  await field(review, "执行版本引用").fill(data.app);
  const get = key => "revisions/" + key + "/compatibility";
  assert.equal((await send(review,"查询版本兼容性",get(data.app),200,"GET")).state, "pinned");
  await field(review, "执行版本引用").fill(data.remote);
  const remote = get(data.remote);
  assert.equal((await send(review,"查询版本兼容性",remote,200,"GET")).state,"unobserved");
  const observed = await send(review,"观测外部声明",remote + "/observe");
  assert.equal(observed.state, "review_required");
  await field(review,"核实依据").fill("Loopback card reviewed");
  const accepted = await send(review,"确认此声明摘要",remote + "/accept");
  assert.equal(accepted.state, "accepted");
  assert.equal(accepted.qualification.snapshot_digest, observed.qualification.snapshot_digest);
  await review.getByText(/accepted/).first().waitFor();
  await shot(review,"remote");
  checks.push("application contract positive and invalid requirement, pinned revision, loopback A2A observation and acceptance at exact digest");
}

async function deployment(page, id, ref) {
  await nav(page, "任务与成果");
  const area = page.getByRole("region",{name:"版本部署"});
  const row = area.locator("details.tr-scheduler-row").filter({hasText:id});
  await row.locator("summary").first().click();
  const result = await send(row,"核验发布状态","deployments/" + id + "/reconcile");
  assert.equal(result.status.active_revision_id, ref);
  assert.equal(result.deployment.state,"ready");
  await row.locator("code[title='" + ref + "']").first().waitFor();
  return result;
}

async function studio(page) {
  await nav(page,"Studio");
  const area = page.locator(".config-studio");
  await area.getByLabel("现有配置").selectOption("review");
  const copy = await send(area,"载入副本","studio/profiles/review",200,"GET");
  const editor = field(area,"当前草案");
  await editor.fill("{");
  assert.equal((await send(area,"校验并比较","studio/compare")).valid,false);
  await editor.fill(copy.text);
  assert.equal((await send(area,"校验并比较","studio/compare")).valid,true);
  await field(area,"建议生成器").selectOption("studio-assistant");
  await field(area,"希望如何调整").fill("Update description");
  const request = await send(area,"生成建议","studio/suggestions",202);
  assert.equal(await work("assistant"),request.id);
  await send(area,"审阅建议","studio/suggestions/" + request.id + "/review");
  await button(area,"应用到草案").waitFor();
  await shot(area.locator(".studio-diff"),"suggestion");
  await button(area,"应用到草案").click();
  assert.equal(JSON.parse(await editor.inputValue()).console.description, "Reviewed example");
  const release = area.locator(".studio-release");
  await field(release,"部署名称").fill("studio-main");
  await field(release,"健康检查样例 ID").fill("first-item");
  const item = await send(release,"提交发布审批","studio/releases",202);
  const path = "studio/releases/" + item.id;
  assert.equal((await send(release,"打开申请",path,200,"GET")).state, "pending");
  await field(release,"审批凭据").fill(await token("operator"));
  assert.equal((await send(release,"批准发布",path + "/approval",409)).detail, "APPROVER_UNAUTHENTICATED");
  assert.equal(await field(release,"审批凭据").inputValue(), "");
  await field(release,"审批凭据").fill(await token("approver"));
  await field(release,"审批意见").fill("Reviewed candidate");
  assert.equal((await send(release,"批准发布",path + "/approval")).state,"approved");
  const published = await send(release,"发布已批准的配置",path + "/publish",202);
  const ref = published.detail.revision_ref;
  assert.equal(await work(ref),published.detail.probe_run_id);
  await deployment(page,"studio-main",ref);
  await nav(page,"Studio");
  await release.getByLabel("已保存的发布申请").selectOption(item.id);
  await send(release,"打开申请",path,200,"GET");
  await release.getByText(/健康任务与授权证据.*succeeded/).click();
  await shot(release.locator(".studio-release-detail"),"published");
  checks.push("Studio copy, invalid/valid compare, real Worker suggestion, apply diff, submit, open, independently approve and publish, active revision and probe checked");
}

async function exercise(ref, id, version) {
  const expected = data.pair.images[ref === data.first ? 0 : 1];
  const task = await login("operator");
  await nav(task, "任务与成果");
  await task.getByRole("combobox",{name:"执行 Agent",exact:true}).selectOption("review");
  await field(task,"工作目标").fill("Check currently deployed release");
  const submitted = await send(task.locator("form").filter({has:field(task,"工作目标")}),"发起任务","runs",202);
  assert.equal(submitted.deployment_id,id);
  assert.equal(submitted.revision_ref,ref);
  assert.equal(await work(ref),submitted.id);
  assert.equal(executions.at(-1).deployment,id);
  const download = button(task,"下载原文件");
  await download.waitFor({timeout:20000});
  const [file] = await Promise.all([task.waitForEvent("download"), download.click()]);
  const output = JSON.parse(await fs.readFile(await file.path(),"utf8"));
  assert.equal(output.edition, expected.edition);
  assert.equal(output.content_digest, expected.content_digest);
  const section = task.locator("section.tr-card").filter({has:download});
  await section.getByText(new RegExp(expected.edition)).first().waitFor();
  await shot(section,"task-" + version);
  await task.close();
  return {run:submitted.id, output};
}

async function technical(page) {
  await nav(page, "评测与晋级");
  const area = page.locator(".technical-releases");
  const edit = area.locator("details.studio-assistant");
  await edit.locator("summary").click();
  async function save(kind, id, body, expected = 200) {
    await edit.locator("select").selectOption(kind);
    await field(edit,"配置 ID").fill(id);
    await edit.locator("textarea").fill(JSON.stringify(body));
    return send(edit,"保存配置版本","technical/" + kind + "/" + id,expected,"PUT");
  }
  const suite = {name:"Result contract",cases:[{id:"first",input:data.sample,
    result_schema:{type:"object",required:["summary"],properties:{summary:{const:"healthy"}}},max_seconds:60}]};
  const saved = await save("suites","contract",suite);
  assert.equal((await save("suites","contract",{...suite,name:"Stale update"},409)).detail,"VERSION_CONFLICT");
  await save("environments","test",{stage:"test",suite_ref:saved.ref,max_age_seconds:3600,source_environment:null,external_approval_required:false});
  const id = "test-agent";
  await field(edit,"绑定部署").fill(id);
  await field(edit,"环境 ID").fill("test");
  await field(edit,"能力定义 ID").fill("review");
  await send(edit,"绑定环境","technical/bindings/" + id,200,"PUT");
  await shot(edit,"binding");
  await edit.locator("summary").click();
  const firstForm = area.locator("section.studio-assistant").first();
  async function evaluate(ref, missing) {
    await field(firstForm,"Revision").fill(ref);
    await firstForm.locator("select").selectOption("contract");
    const row = await send(firstForm,"启动评测","technical/evaluations",202);
    if (missing) {
      await field(area,"目标部署").fill(id);
      assert.equal((await send(area,"申请晋级或回滚","technical/promotions",409)).detail,"EVALUATION_GATE_FAILED");
      await shot(area.getByRole("alert"),"missing");
    }
    const run = await work(ref);
    const {document} = await send(area,"核验评测结果","technical/evaluations/" + row.id + "/reconcile");
    assert.equal(document.state,"passed");
    if (data.pair) {
      const measurement = document.measurements[0];
      assert.equal(measurement.run_id,run);
      assert.equal(measurement.attempt_id,executions.at(-1).attempt);
      assert.equal(measurement.session_id,data.pair.images[missing ? 0 : 1].edition);
      evaluations.push({evaluation:row.id, revision:ref, suite:document.request.suite_ref,
        state:document.state, measurement, profile_digest:document.profile_digest});
    }
    return row.id;
  }
  const first = await evaluate(data.first,true);
  await button(area,"设为比较基准").click();
  const second = await evaluate(data.second,false);
  const diff = await send(area,"比较评测","technical/comparison?baseline=" + first + "&candidate=" + second,200,"GET");
  assert.equal(diff.changes[0].before,"passed");
  assert.equal(diff.changes[0].after,"passed");
  await shot(area.locator("section.studio-assistant").last(),"comparison");
  checks.push("suite and environment created, stale suite edit denied, deployment bound, missing evaluation blocked, two Docker evaluations reconciled and compared");

  async function promote(ref, evaluation, version, rollback = false) {
    await field(area,"目标部署").fill(id);
    await field(area,"预期部署版本").fill(String(version));
    await field(area,"评测记录 ID").fill(evaluation);
    await field(area,"回滚到上一已知版本").setChecked(rollback);
    const record = await send(area,"申请晋级或回滚","technical/promotions",202);
    const path = "technical/promotions/" + record.id;
    if (version === 0) {
      await field(area,"审批凭据").fill(await token("operator"));
      assert.equal((await send(area,"批准晋级",path + "/approval",409)).detail,"APPROVER_UNAUTHENTICATED");
      assert.equal(await field(area,"审批凭据").inputValue(), "");
    }
    await field(area,"审批凭据").fill(await token("approver"));
    await field(area,"审批意见").fill(rollback ? "Review original evidence" : "Review technical evidence");
    assert.equal((await send(area,"批准晋级",path + "/approval")).document.state,"approved");
    const published = await send(area,"执行已批准的晋级",path + "/publish",202);
    assert.equal(published.document.state,"published");
    const probe = await work(ref);
    const value = await deployment(page,id,ref);
    if (data.pair) {
      const response = await page.request.get(runtime + "deployments/" + id,
        {headers:{"X-DiOS-Access-Token":await token("operator")}});
      assert.equal(response.status(),200);
      const current = await response.json();
      assert.equal(current.status.active_revision_id,ref);
      assert.equal(current.probe.id,probe);
      assert.equal(current.probe.state,"succeeded");
      assert.equal(published.document.deployment.probe_run_id,probe);
      assert.equal(published.document.revision_ref,ref);
      assert.notEqual(published.document.approved_by,published.document.actor);
      const task = await exercise(ref, id, value.deployment.version);
      switches.push({id, version:value.deployment.version, state:value.deployment.state,
        active:ref, previous:value.status.previous_revision_id, rollback, evaluation,
        actor:published.document.actor, approved_by:published.document.approved_by,
        environment:published.document.environment_ref, rollout:value.status.rollout_id,
        promotion:record.id, approval:"approved", publish:published.document.state, probe, task});
    }
    await nav(page,"评测与晋级");
    return value;
  }
  const deployed = await promote(data.first,first,0);
  const upgraded = await promote(data.second,second,deployed.deployment.version);
  assert.equal(upgraded.status.previous_revision_id,data.first);
  const restored = await promote(data.first,first,upgraded.deployment.version,true);
  assert.equal(restored.status.previous_revision_id,data.second);
  await area.getByLabel("记录类型").selectOption("promotion");
  await area.locator(".technical-records button").first().click();
  await area.getByText(/目标部署状态.*ready/).waitFor();
  await area.locator(".studio-release-detail summary").click();
  await shot(area.locator(".studio-release-detail"),"restored");
  checks.push("three independently approved promotions on test environment, first activation, change, rollback to original evaluation, deployment tracked");
}

async function direct(page) {
  await nav(page,"任务与成果");
  const area = page.getByRole("region",{name:"版本部署"});
  const form = area.locator(":scope > .deployment-request");
  await form.locator("summary").click();
  await field(form,"部署 ID").fill("test-agent");
  await field(form,"部署版本引用").fill(data.first);
  await field(form,"探测输入 JSON").fill('{"payload":{}}');
  const denied = await send(form,"提交部署请求","deployments",409);
  assert.equal(denied.detail,"VERSION_CONFLICT");
  const bound = area.locator(".tr-scheduler-row").filter({hasText:"test-agent"});
  await bound.locator("summary").first().click();
  const guarded = bound.locator(".deployment-request");
  await guarded.locator("summary").click();
  await field(guarded,"部署版本引用").fill(data.second);
  assert.equal((await send(guarded,"提交部署请求","deployments",409)).detail,"ENVIRONMENT_PROMOTION_REQUIRED");
  await bound.locator("summary").first().click();
  if (data.pair) {
    checks.push("stale deployment write rejected (VERSION_CONFLICT), direct update denied (ENVIRONMENT_PROMOTION_REQUIRED)");
    return;
  }
  const id = "unbound";
  await field(form,"部署 ID").fill(id);
  await send(form,"提交部署请求","deployments",202);
  await work(data.first);
  await nav(page,"评测与晋级");
  await deployment(page,id,data.first);
  const row = area.locator(".tr-scheduler-row").filter({hasText:id});
  const change = row.locator(".deployment-request");
  await change.locator("summary").click();
  await field(change,"部署版本引用").fill(data.second);
  await field(change,"探测输入 JSON").fill('{"payload":{}}');
  await send(change,"提交部署请求","deployments",202);
  await work(data.second);
  await nav(page,"评测与晋级");
  await deployment(page,id,data.second);
  await change.locator("summary").click();
  await field(change,"探测输入 JSON").fill('{"payload":{}}');
  const back = await send(change,"申请回滚上一版本","deployments",202);
  assert.equal(back.deployment.revision_id,data.first);
  await work(data.first);
  await nav(page,"评测与晋级");
  await deployment(page,id,data.first);
  await shot(row,"direct");
  checks.push("bound deployment rejected direct update, unbound deployment created and changed, verified rollback after fresh probe");
}

try {
  const page = await login("operator");
  page.on("dialog", dialog => dialog.accept());
  await page.setViewportSize({width:1520,height:1900});
  if (data.app) {
    if (!data.pair) {
      await contracts(page);
      await studio(page);
    }
    await technical(page);
    await direct(page);
    if (data.pair) {
      assert.deepEqual(switches.map(x => x.task.output.edition),["blue","green","blue"]);
      assert.equal(new Set(executions.map(x => x.container)).size,8);
      checks.push("distinct immutable images and eight Docker containers, deployment-bound UI tasks downloaded and verified blue, green, blue");
    }
    const reader = await login("a");
    await nav(reader, "任务与成果");
    await field(reader,"工作目标").waitFor();
    assert.equal(await button(reader,"Studio").count(),0);
    assert.equal(await reader.locator(".deployment-request").count(),0);
    for (const resource of ["studio/releases","technical/records/evaluation","applications"]) await deny(reader,"a",resource,401);
    for (const resource of ["packages","deployments","revisions/" + data.first + "/compatibility"]) await deny(reader,"a",resource,403);
    await reader.close();
    checks.push("operator credential rejected and cleared for promotion, run.read alone cannot use operator release controls");
  } else await admissions(page);
  assert.deepEqual(errors, []);
  await fs.writeFile(root + "/browser.json", JSON.stringify({executions, evaluations:data.pair ? evaluations : undefined, switches:data.pair ? switches : undefined, policyTest:data.policyTest, browser:browser.version(), checks, writes, denials, errors},null,2) + "\n");
  console.log(checks);
} finally {await browser.close();}
