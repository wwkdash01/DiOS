# No.N+1 联合验证 · 应用包对照与返工

2026-12-15 工程复测，关联 [联合测试边界](../../README.md) 和 [#65](https://github.com/HQIT/DiOS/pull/65)。测试范围为应用包、DiOS API、执行授权及审批。产品接受、独立安全评审和发布决定均待责任人确认。[浏览器记录](../../../../docs/design/console-browser-20261215.md)单独判定。

## 版本与结果

DiOS 固定 [ec93881](https://github.com/HQIT/DiOS/tree/ec93881b8f556b5124d97acbcb02df5dac65380e)，使用同提交的 Python SDK 0.1.23。macOS 上两个 Python 3.12.14 环境各运行 79 项，均无跳过。两个依赖清单中仅 Workforce Registry 版本不同，Directory Bridge 均为 0.3.0。报告中的 `test_source_revision` 指[用例迁移来源](../../coverage-map.json)，安装版本以表中提交和包清单为准。

| No.N1 源码与依赖 | Workforce Registry | Directory Bridge |
|---|---|---|
| [锁定 3e57db0](https://github.com/HQIT/No.N1/tree/3e57db020db29c95f56726fd32b1259ddf0346b0) · [0.7.9](locked-versions.json) | [58 通过](locked-workforce-registry/result.json) · [日志](locked-workforce-registry/tests.log) | [21 通过](locked-directory-bridge/result.json) · [日志](locked-directory-bridge/tests.log) |
| [候选 41a8499](https://github.com/HQIT/No.N1/tree/41a8499a3d5b939024da085317f1dfed9ba1f481) · [0.7.11](head-versions.json) | [58 通过](head-workforce-registry/result.json) · [日志](head-workforce-registry/tests.log) | [21 通过](head-directory-bridge/result.json) · [日志](head-directory-bridge/tests.log) |

以下补测仅用候选包。Linux arm64 使用 Python 3.12.16 和[容器依赖](linux-versions.json)，本地测试镜像 ID 为 `sha256:b1424c35b0e071aa46d4009372f7c5127a5371a1e3881998387e1a2d26bdbc07`。该镜像只提供测试环境。未运行原生 DiAgent 镜像、多进程用例、真实目录、物理故障、客户流程或 IdP 登录。

- [macOS 审批](approval-macos.json)在 Worker 通道初始化时[报错](approval-macos-error.txt)。[平台检查](../../../../backend/app/runtime/worker_tool_channel.py#L103)要求 `SO_PEERCRED`。报告中的 transport 是预设描述，实际未进入任何审批用例。
- [Linux 审批](approval-linux.json)和[断网容器复测](approval-linux-repeat.json)各通过 5 项。使用合成身份、真实回环 TCP、Linux Unix 套接字和本地 MCP 测试服务。会话或参数变化被拒，员工不能代替独立审批人，批准后执行一次，重复回复未重复执行，拒绝不执行，撤权后执行被阻断。两次工作均停在 `running`，业务确认空缺。相同 WorkItem ID 源自固定测试输入，两次 Run 分属独立状态库。
- [返工复测](rework/result.json)的[三项原用例](rework/tests.log)全部通过。覆盖两轮独立授权、第一轮读取权限不自动继承、重开后保留两次决定、撤销复核权限或停用员工阻断返工、新一轮派发时重新验证 E2AG。三项已在全套中，复测不重复计数。

## 合成员工与两轮工作

[详细记录](scenario.json)包含员工 ID、主体、Profile 指纹、工作项、每次 Run 和 Attempt、成果 ID 与 SHA-256 对，以及逐轮决定。通过 [ManagementTests](../../workforce-registry/tests/test_management.py) 的进程内 ASGI 客户端操作，使用原 DiOS Worker、授权校验及[确定性执行适配器](../../../../backend/tests/test_runtime_principals.py#L44-L46)。操作人由脚本使用测试账户模拟。P037 是员工测试名，沿用 `assistant` 模板、`review` 配置和 `first-item` 样例。

| 操作 | 实际观察 |
|---|---|
| admin 试运行并发布 P037 | 主体 `subject:a`，试运行成功，发布返回 `active` |
| admin 建立手工确认的模拟采购核价工作并指派，reader 尝试派发 | 返回 403，重新读取工作项与拒绝前相同 |
| admin 派发并刷新，第一次手工确认 | 进入 `awaiting_confirmation`，以“补充来源”退回，保留 `needs_revision` |
| admin 提出返工并再次派发、刷新及确认 | 新 Run、Attempt 和授权，第二轮 `confirmed`，首轮拒绝仍可读取 |

两轮成果 ID 不同，内容摘要相同。这里只验证了状态变化与权限，未实际核价、补充来源或执行模型。两轮均无工具调用回执。上文工具审批属于另一工作项，无法证明同一工作完整执行。未验证人工界面、员工主动领取和真实业务签收。

## 复现

在固定 DiOS 源码根目录启动独立 Python 环境。每个组合分别将 `NON1` 指向对应提交的干净源码目录，`OUT` 指向独立的空输出目录。先核对两仓 `git rev-parse HEAD`。依赖清单记录当时解析结果，重新安装时应比较版本。切勿在生产环境运行测试夹具。

```sh
python -m pip install -r backend/requirements.txt ./sdk/python
python -m pip install "$NON1/applications/directory-bridge" "$NON1/applications/workforce-registry[web]"
python -m pip list --format=json > "$OUT/versions.json"
for suite in workforce-registry directory-bridge
do
  python scripts/qualify_non1_joint.py --suite "$suite" --output "$OUT/$suite"
done
```

候选包在 Linux 下复测。可从 `python:3.12-slim` 构建隔离环境，按上方顺序安装依赖，再以只读方式挂载 DiOS 源码为当前目录，仅挂载输出目录供写入，使用容器临时空间，关闭外网并保留回环。基础镜像标签可变，未记录其上游仓库摘要。macOS 仅复跑下方第一条 Python 命令即可检查平台限制。

```sh
export PYTHONDONTWRITEBYTECODE=1
python integrations/non1/qualify_human_approval.py --output "$OUT/approval.json"
python scripts/qualify_non1_joint.py --suite workforce-registry \
  --test test_rework.ReworkIntegrationTests --output "$OUT/rework"
```

将下方代码保存到输出目录的 `scenario.py`，在同一 Linux 环境从 DiOS 根目录执行。使用默认 Python 断言设置。每次创建新的隔离状态，按权限结果、状态、摘要和关联关系比对，运行标识会变化。

```sh
PYTHONPATH=integrations/non1/workforce-registry/tests:backend:backend/tests:sdk/python/tests \
  python "$OUT/scenario.py" > "$OUT/scenario.json"
```

```python
import asyncio
import json
from test_management import ManagementTests, RuntimeAPI


async def scenario(f):
    api = RuntimeAPI(f, "a")
    dep = await f.request("/departments", dict(name="Test"))
    owner = await f.request("/members", dict(name="Owner", department_id=dep["id"]))
    employee = await f.request("/employees", dict(
        key="P037", name="P037", department_id=dep["id"], owner_id=owner["id"],
        template="assistant", account="a"))
    base = "/employees/" + employee["id"]
    runs = []

    async def finish(run):
        await f.finish()
        raw = await f.console.store.get(run)
        detail = await api.get(run)
        assert detail["state"] == "succeeded" and raw["attempt_id"]
        runs.append(dict(run=run, attempt=raw["attempt_id"],
                         artifacts=[(a["id"], a["digest"]) for a in detail["artifacts"]]))
        return raw["input"]["work_authorization_ref"]

    await finish((await f.trial(employee))["run_id"])
    active = await f.request(base + "/publish", dict(expected_version=1))
    assert active["state"] == "active"
    root = "/work-items"
    work = await f.request(root, dict(key="quote", title="模拟采购核价",
        goal="复核模拟报价", department_id=dep["id"], work_type="review",
        sample="first-item", completion="manual"))
    path = root + "/" + work["work_item"]["id"]

    async def step(action, **body):
        nonlocal work
        work = await f.request(path + "/" + action, dict(
            expected_version=work["work_item"]["version"], **body))
        return work["work_item"]

    await step("assign", employee=employee["id"])
    reader = {"Authorization": "Bearer " + f.reader.read_text()}
    await f.request(path + "/dispatch", dict(expected_version=work["work_item"]["version"]),
                    expected=403, headers=reader)
    assert (await f.request(path))["work_item"] == work["work_item"]
    grants = []
    for decision, note in [("reject", "补充来源"), ("accept", "确认测试结果")]:
        if decision == "accept":
            await step("rework", key="retry", goal="补充模拟报价来源")
        grants.append(await finish((await step("dispatch"))["run_id"]))
        assert (await step("refresh"))["state"] == "awaiting_confirmation"
        await step("confirm", decision=decision, note=note)
    rounds = (await f.request(path))["rounds"]
    assert [x["state"] for x in rounds] == ["needs_revision", "confirmed"]
    assert [x["run_id"] for x in rounds] == [x["run"] for x in runs[1:]]
    assert len(set(grants)) == 2 and len({x["attempt"] for x in runs}) == 3
    return dict(employee=employee["id"], principal=(await api.identity())["principal"]["subject"],
        profile_digest=(await api.profiles())[0]["profile_digest"],
        work=work["work_item"]["id"], reader_dispatch=403, distinct_authorizations=True,
        trial=runs[0], rounds=[dict(run, number=row["round_number"], state=row["state"],
        decision=row["decision"]) for run, row in zip(runs[1:], rounds)])


async def main():
    fixture = ManagementTests()
    await fixture.asyncSetUp()
    try:
        print(json.dumps(await scenario(fixture), ensure_ascii=False, indent=2))
    finally:
        await fixture.asyncTearDown()


asyncio.run(main())
```

在本记录目录执行 `shasum -a 256 -c sha256.txt` 复核[归档文件](sha256.txt)。
