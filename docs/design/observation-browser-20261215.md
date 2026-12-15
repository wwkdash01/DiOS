# Console · 执行轨迹与消费对账

2026-12-15 在 `a24b11c` 开发副本叠加本次 [Web 观测](../../frontend/src/apps/console/components/RunTrace.tsx)和[后端采样](../../backend/app/services/run_traces/)改动。使用 Chrome 158 访问前端生产构建。主流程从「任务与成果」发起，补充请求验证越权拒绝。实测由两组隔离数据组成，分别保留[容器执行记录](evidence/observations-20261215/trace/observations.json)和[审批与回执记录](evidence/observations-20261215/tools/observations.json)。

## 执行时长

横轴为相对开始时间，色块对应有起点与用时的阶段。父子阶段和重叠区间不可累加。极短阶段在图上至少占两个像素，表格保留毫秒原值。点击阶段核对状态、来源及可见的关联标识。整轮尚未结束或缺少记录时显示未知。未采集模型内部排队、推理和首个 token 时间。

- 被测服务使用真实 Docker 容器、签名应用调用和合成模型 HTTP 服务。测试进程通过[实验环境](../../integrations/run-traces/lab.py)准备调用，Console 运维操作员从[最近服务调用](evidence/observations-20261215/trace/service.png)选择，再按 [X-Call-Id](evidence/observations-20261215/trace/lookup.png)复查。此次网关收件到首段文本 1525.717 ms，其中就绪检查 1413.519 ms。发往镜像至首段 100.837 ms，整轮 1600.488 ms。上述数值不含浏览器渲染，不作为性能基线。
- 在一次性数据库中，另一次完成的服务调用按[旧记录回归](../../backend/tests/test_run_traces.py)移除可选计时行。[历史调用](evidence/observations-20261215/trace/legacy.png)返回 NOT_RECORDED，无虚构条形。无对应调用的 ID 返回 404，旧图清空。
- 页面提交任务后先查[排队中的轨迹](evidence/observations-20261215/trace/queued.png)，再触发一次真实 Worker 和 DockerRuntimeAdapter。禁网的固定程序返回合成 JSONL 成功结果。[任务完成](evidence/observations-20261215/trace/task.png)后查到排队 352 ms、执行 412.993 ms，整轮 764.993 ms，并可查授权阶段与会话。夹具显式等待页面查询才触发领取。waiting_model 仅代表任务上报的阶段。
- [工具审批](evidence/observations-20261215/tools/invocation.png)、[MCP 派发](evidence/observations-20261215/tools/tool.png)和[授权读者](evidence/observations-20261215/tools/reader.png)使用[调用回执演练](invocations-browser-20261215.md)的独立回环服务。测试手动建立任务会话，将数据库时钟推进 61 秒以恢复未知结果，其中 61000 ms 是账本的派发至结果确认区间，不能用于推断真实网络延迟。仅分享该任务的 run.read 和 tool.read 即可查看相应阶段。另一组无关主体访问任务轨迹、诊断导出返回 404，查看 Worker、限额、账户及服务调用返回 403。

## 运维与消费

- 操作员查询 Worker 心跳与实际并发，任务执行后核对注册行。为避免记录主机名不归档该行截图。[调度健康](evidence/observations-20261215/trace/scheduler.png)显示未采集周期记录，此处没有启动常驻调度。[共享额度](evidence/observations-20261215/trace/capacity.png)从并发 2 改为 1，单任务最多 3 次工具派发。
- 从[消费账户](../../frontend/src/apps/console/components/ConsumptionPanel.tsx)新建 tokens 账户，上限从 30 [修改为 40](evidence/observations-20261215/trace/account.png)，每轮预留 10。选择 reservation_only，仅控制平台派发。供应商硬上限未受支持，选择 required 会阻止匹配任务领取。
- 操作员在对象面板发布合成对账凭据，任务详情提供完整 Attempt ID。登记实际用量 7，先用[错误摘要](evidence/observations-20261215/trace/mismatch.png)收到 409，再以正确版本和摘要[完成结算](evidence/observations-20261215/trace/settled.png)，预留归零，已结算 7，剩余 33。此项验证受权人工登记的页面流程，未连接真实供应商账单。
- 从任务详情导出诊断 ZIP，复用[诊断包校验程序](../../backend/tests/test_diagnostic_export.py)核对清单、大小和 SHA-256。只保留[校验摘要](evidence/observations-20261215/export.json)和记录数。压缩包、运行数据库、明文凭据、测试密钥均不公开。

## 复现

在独立副本和专用 Docker 环境使用 Python 3.12、Node 26 与本机 Chrome，预置[镜像演练](release-browser-20261215.md)的双模式镜像和夹具镜像。下列 ID 是本次 Desktop 本地构建。仅使用受信的不可变本机 ID，Docker 接口只提供给受信夹具。用新的权限受限目录启动两组回环服务，勿公开整个测试目录。

```sh
python -m pip install -r backend/requirements.txt './sdk/python[acp]'
(cd frontend && npm ci && npm run build)
npm install --no-save --package-lock=false playwright@1.62.1
export BROWSER_CHANNEL=chrome
export DOCKER_HOST=$(docker context inspect --format '{{.Endpoints.docker.Host}}')
IMAGE=sha256:8c681970ed3eebda7b2270f3655431dbe608588a7c9eb6e29aaab997c47443a9
FIXTURE=sha256:99cac22eb195211970b984b833d1dfa510bd85ba094d1f372f9a4c8ba41176b6
ROOT=$(mktemp -d)
check_observations() (
  set -eu
  kind="$1"
  port="$2"
  shift 2
  directory="$ROOT/$kind"
  python "scripts/serve_${kind}_fixture.py" --dist frontend/dist --root "$directory" "$@" &
  pid=$!
  trap 'kill -TERM "$pid" 2>/dev/null || true; wait "$pid" || true' EXIT
  while [ ! -e "$directory/ready" ]; do kill -0 "$pid"; sleep 1; done
  if [ "$kind" = invocation ]; then node scripts/probe_invocation_browser.mjs "$directory"; fi
  node scripts/probe_observation_browser.mjs "$directory" "$port"
)
check_observations observation 13505 --image "$IMAGE" --fixture-image "$FIXTURE" --desktop-relay
check_observations invocation 13497
PYTHONPATH=backend:backend/tests python - "$ROOT/observation/local.zip" <<'PY'
from pathlib import Path
import sys
from test_diagnostic_export import unpack
diagnostic, manifest = unpack(Path(sys.argv[1]).read_bytes())
assert manifest["redaction"] == "allowlist-v1"
print(manifest["files"])
PY
(cd docs/design/evidence/observations-20261215 && shasum -a 256 -c sha256.txt)
```

[前端构建](evidence/observations-20261215/web-build.log)和本次 TS、TSX 文件 ESLint 通过，Vite 提示主包超过 500 kB。参照[一次性 PostgreSQL 环境](object-postgres-20261215.md)使用 Linux、PostgreSQL 16.16 和含 ag-ui-protocol 的测试依赖运行以下测试。[结果摘录](evidence/observations-20261215/regression.log)为 79 项中 78 项通过，跳过要求专用 Docker 镜像的消费单测。临时容器及测试网络已清理。[校验清单](evidence/observations-20261215/sha256.txt)覆盖截图、观测报告与测试摘要。

```sh
(cd backend && PYTHONPATH=.:tests python -m unittest -v tests.test_diagnostic_export tests.test_run_traces tests.test_runtime_capacity tests.test_runtime_capacity_api tests.test_runtime_consumption tests.test_runtime_diagnostics)
```
