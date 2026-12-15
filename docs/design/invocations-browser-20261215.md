# Console · 单次工具审批、回执和定时触发

2026-12-15 工程复测。后端使用 `b0f2da5` 干净副本，叠加本次页面与测试脚本。Chrome 158 执行[六组检查](evidence/invocations-20261215/browser.json)，记录 26 次页面写请求、10 次额外拒绝检查，页面异常为空。写请求包含预期失败。测试使用隔离 SQLite 和合成身份，所有主流程由 Playwright 操作生产构建的页面。独立凭据由测试程序输入，未进行真人现场签核。

## 工具调用

从「任务与成果」进入运行详情的[工具调用与审批](../../frontend/src/apps/console/components/ToolActions.tsx)。运维操作员填写已登记的工具 ID 和 JSON 对象，建议取自本任务近期调用。页面绑定当前执行轮次和会话，工具可用性由[原授权入口](../../backend/app/runtime/tool_invocations.py)实时校验。审批凭据与说明按调用隔离，提交后清空凭据。

- 连续申请两次 tool-a。数组在页面拒绝，缺少必填参数由服务端返回 422。错误会话 409，跨任务调用 ID 404，使用运维登录凭据审批 403，使用发起者的独立凭据自批 409。
- [读者 b](evidence/invocations-20261215/reader.png)仅获 run.read 与 tool.read，无审批或派发按钮。即使提供独立审批凭据，越权决定仍返回 404。主体 c 另获本任务的 tool.approve，使用其他主体的凭据返回 403。核对参数后[明确批准一项并拒绝另一项](evidence/invocations-20261215/decisions.png)。旧版本决定 409，主体 c 尝试派发 403。
- 另一个任务的申请仍待批时，夹具推进数据库时钟 61 秒。正确的独立凭据也无法批准[失去执行所有权的旧轮次](evidence/invocations-20261215/stale.png)。服务端返回 STALE_OWNER，页面收起该轮的申请和审批入口。
- 第一次获批派发经真实 MCP HTTP 客户端送达回环服务。在完整回执已保存、控制面尚未登记时注入一次写失败，派发返回 503。第三项申请使用独立凭据批准并正常派发成功。操作员撤销工作授权后再申请返回 403。超时后从[原调用](evidence/invocations-20261215/overdue.png)登记为待对账，再校验并恢复回执，状态依次为 result_unknown 和 succeeded。按调用 ID 查询[结果产物与最近的审计记录](evidence/invocations-20261215/receipt.png)，下载确认文本为 `sample-1: OK`。读者没有 artifact.read，看不到下载入口，直接读取返回 404。[回环服务记录](evidence/invocations-20261215/mcp-calls.jsonl)中两项获批查询各执行一次。恢复只确认本次调用的结果，未重新授予工作权限。

## 定时任务与订阅

- [执行计划](../../frontend/src/apps/console/components/RunSchedulesPanel.tsx)由运维操作员创建。非法 Cron 返回 422。创建每分钟触发的 UTC 计划后，两次登录并发暂停，旧版本收到 [409 与刷新提示](evidence/invocations-20261215/conflict.png)。恢复后切换合成服务策略，下一次触发被 SCHEDULE_BINDING_CHANGED 拦截。手动重试仍被拦截。跳过该轮，按当前策略重新授权，再次触发后[核对服务身份与历史](evidence/invocations-20261215/schedule.png)。新任务已接收，未在此验证执行完成。
- [订阅定时调度](../../frontend/src/apps/console/components/SubscriptionSchedules.tsx)显示当前和积压触发、历史及原因。两条合成订阅在派发前注入连接异常，按原调度器重试至 dead_letter。填写原因后分别[重试和跳过](evidence/invocations-20261215/subscriptions.png)，核对 pending、discarded 及处置记录。重试仅重新排队。操作员身份由原运维门禁验证，console-operator 是页面来源标签。读者 b 看不到计划创建入口，直接访问两类定时列表均返回 401。
- [调度器健康](evidence/invocations-20261215/scheduler.png)显示两类服务尚无周期证据。夹具手动触发原调度方法，未运行常驻循环。调度时钟和执行租约按场景推进，审计条目可有相同时间。会话按[作者单测](../../backend/tests/test_runtime_tool_invocations.py)手动注册、认领、核验 E2AG 并上报。此项不启动 Worker、容器或模型。实际 Worker 另见[双模式验收](../../integrations/dual-mode/README.md)。

## 复现

使用隔离副本、Python 3.12、Node 26 和本机 Chrome。为每次测试创建新目录，避免继承真实配置或账号。在仓库根执行以下命令。

```sh
python -m pip install -r backend/requirements.txt ./sdk/python
(cd frontend && npm ci && npm run build)
npm install --no-save --package-lock=false playwright@1.62.1
CASE_DIR="$(mktemp -d)/case"
python scripts/serve_invocation_fixture.py --root "$CASE_DIR" --dist frontend/dist &
SERVER=$!
trap 'kill "$SERVER" 2>/dev/null || true' EXIT
until test -f "$CASE_DIR/ready"; do kill -0 "$SERVER" || exit 1; sleep 1; done
BROWSER_CHANNEL=chrome node scripts/probe_invocation_browser.mjs "$CASE_DIR"
kill "$SERVER"
wait "$SERVER" || true
trap - EXIT
```

[回环服务](../../scripts/serve_invocation_fixture.py)创建临时凭据，在退出时删除。[浏览器探针](../../scripts/probe_invocation_browser.mjs)将截图及 browser.json 写入 CASE_DIR。仅额外拒绝检查直接请求接口。回环查询日志为 calls。不要归档临时数据库、凭据或原始请求。

```sh
(cd frontend && npx --no-install eslint src/api/runtime.ts src/lib/messages.ts src/apps/console/components/TaskRunsPage.tsx src/apps/console/components/ToolActions.tsx src/apps/console/components/SubscriptionSchedules.tsx)
(cd backend && PYTHONPATH=.:tests python -m unittest tests.test_run_schedules tests.test_runtime_tool_invocations tests.test_runtime_tool_receipts tests.test_durable_cron)
(cd docs/design/evidence/invocations-20261215 && shasum -a 256 -c sha256.txt)
```

[前端构建](evidence/invocations-20261215/web-build.log)和变更文件 ESLint 通过，Vite 保留大包提示。[回归摘要](evidence/invocations-20261215/regression.log)保留 unittest 最终计数，原有备份脚本的转义警告与本机路径未归档。[校验清单](evidence/invocations-20261215/sha256.txt)覆盖本次归档。新运行的随机标识、版本摘要和时间可能不同。
