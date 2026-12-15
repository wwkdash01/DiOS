# Console · 发布、接管和升级

2026-12-15 在基线 `f19e5ca` 叠加本次 Web 和镜像准入 `dual-mode-v2` 改动。Chrome 158 使用前端生产构建、回环 API 和独立 SQLite。主流程由 Playwright 点击页面，补充请求检查绕过页面的拒绝行为。登录主体、审批人、回执和任务数据来自一次性夹具。独立审批凭据由程序填写，未进行真人签核、生产升级或高可用集群演练。

## 发布与回滚

[操作清单](evidence/releases-20261215/release/browser.json)记录页面写请求、拒绝结果和十次成功的 Worker 执行。受信测试进程按预期配置指纹在 Docker 中以禁网模式执行固定程序，输出合成建议或探测结果。两个执行修订使用同一镜像，变更配置说明。这里验证配置切换、探测与回滚，未验证不同镜像的迁移或模型效果。

- Studio 复制配置，比较非法和合法草稿，查看[受控建议](evidence/releases-20261215/release/suggestion.png)，应用差异并提交申请，按编号打开、独立批准、发布，在[活动修订与探测](evidence/releases-20261215/release/published.png)回查。运维登录凭据不能代替独立凭据，批准发布和批准晋级均返回 409，页面清空凭据。
- 核对[能力包版本、文件和精确发布记录](evidence/releases-20261215/policy/package.png)。应用固定执行修订并检查接口要求，常规版本兼容，修改 worker-jsonl 为 `>=9` 后显示[不兼容](evidence/releases-20261215/release/incompatible.png)。观察回环 A2A Agent Card 后按[精确摘要确认](evidence/releases-20261215/release/remote.png)。这一步保留兼容性观察，未控制远端应用代码。
- 新建套件与测试环境并[绑定部署](evidence/releases-20261215/release/binding.png)。旧版本修改和[缺少评测证据的晋级](evidence/releases-20261215/release/missing.png)被阻止。执行两轮评测并对账、[比较结果](evidence/releases-20261215/release/comparison.png)。三次独立审批后分别部署初版、切换新版、[回滚至初版](evidence/releases-20261215/release/restored.png)，每次核对探测与部署状态。
- 已绑定部署直接更新收到 `ENVIRONMENT_PROMOTION_REQUIRED`。另一次[未绑定部署](evidence/releases-20261215/release/direct.png)经页面创建、更新和回滚。对 review 仅有 run.read 的主体访问 Studio、评测及应用管理返回 401，访问包、部署和修订兼容性返回 403。

## 存量接管与升级

[接管操作记录](evidence/releases-20261215/cutover/browser.json)使用两个隔离 Docker 容器。普通任务主体查询升级和预览接管返回 401。不存在的任务[无法接管](evidence/releases-20261215/cutover/unavailable.png)。操作员[核对原进程和摘要](evidence/releases-20261215/cutover/preview.png)，确认原控制器静默后[接管](evidence/releases-20261215/cutover/adopted.png)，前后容器 ID 与启动时间一致，未新增授权。夹具构造静默条件，实际运维需另行核实。

对两套执行台账发起排空。中断两次服务调用，注入一份完整回执，另一份延后到达。未知数从 2 降至 1，仍[阻止结算](evidence/releases-20261215/cutover/blocked.png)，直接结算返回 409。补齐第二份回执并对账后才降至 0。结算停止测试服务，页面显示[可以切换](evidence/releases-20261215/cutover/ready.png)。[恢复接单](evidence/releases-20261215/cutover/running.png)后旧版本请求被拒。未执行二进制替换。

## 镜像准入

[操作员页面](../../frontend/src/apps/console/components/ImageAdmissions.tsx)只能选受信目录中的不可变镜像，复验重跑整组。版本历史只读，准入通过也需要另行激活。以下两套测试分库，签名密钥和身份临时生成。

- [真实桌面执行](evidence/releases-20261215/desktop/browser.json)在 Docker Desktop Linux arm64 使用独立[探针进程](../../integrations/image-admission/run.py)。[首轮](evidence/releases-20261215/desktop/initial.png)及[复验](evidence/releases-20261215/desktop/retry.png)均将页面收到的 16 项结果与[第一份](evidence/releases-20261215/desktop/runner-1.json)和[第二份](evidence/releases-20261215/desktop/runner-2.json)报告逐项比对。各 12 项通过，C04、T01、T02、T03 受桌面中继限制未决，整组 inconclusive，未进入已获准列表。T03 需要原生通道证明超时后的未知结果及未重发。此处仅记录桌面验证。
- [合成权限测试](evidence/releases-20261215/policy/browser.json)使用测试镜像 ID 与单测签名器，注入 [S03 失败](evidence/releases-20261215/policy/initial.png)，再[模拟全组通过](evidence/releases-20261215/policy/retry.png)。仅授予 review 的 run.read、权限列表为空的主体[可查获准版本](evidence/releases-20261215/policy/read-only.png)，看不到私有报告，零动作主体[查无结果](evidence/releases-20261215/policy/restricted.png)。两者访问管理记录均返回 403。操作员撤销后准入消失。这套夹具不执行镜像。

## 复现

在隔离副本使用 Python 3.12、Node 26、本机 Chrome 和专用 Docker。预先准备受信的双模式镜像与探针夹具镜像，以下为本次本机 ID。其他平台请使用对应构建的不可变 ID。禁用生产配置，临时目录内含测试凭据和数据库，不要发布。

```sh
python -m pip install -r backend/requirements.txt './sdk/python[acp]'
(cd frontend && npm ci && npm run build)
npm install --no-save --package-lock=false playwright@1.62.1
export BROWSER_CHANNEL=chrome
export DOCKER_HOST=$(docker context inspect --format '{{.Endpoints.docker.Host}}')
IMAGE=sha256:8c681970ed3eebda7b2270f3655431dbe608588a7c9eb6e29aaab997c47443a9
FIXTURE=sha256:99cac22eb195211970b984b833d1dfa510bd85ba094d1f372f9a4c8ba41176b6
ROOT=$(mktemp -d)
rehearse_console() (
  set -eu
  directory="$ROOT/$1"
  kind="$2"
  shift 2
  python "scripts/serve_${kind}_fixture.py" --root "$directory" --dist frontend/dist "$@" &
  pid=$!
  trap 'kill -TERM "$pid" 2>/dev/null || true; wait "$pid" || true' EXIT
  while [ ! -e "$directory/ready" ]; do kill -0 "$pid"; sleep 1; done
  node "scripts/probe_${kind}_browser.mjs" "$directory"
)
rehearse_console release release --image "$IMAGE"
rehearse_console cutover cutover --image "$IMAGE"
rehearse_console desktop release --image "$IMAGE" --fixture-image "$FIXTURE" --desktop-relay
rehearse_console policy release --policy-test
(cd backend && PYTHONPATH=.:tests python -m unittest tests.test_configuration_studio tests.test_studio_release tests.test_application_contracts tests.test_package_catalog tests.test_technical_releases tests.test_deployment_console tests.test_managed_adoption tests.test_managed_upgrade tests.test_image_admission)
(cd docs/design/evidence/releases-20261215 && shasum -a 256 -c sha256.txt)
```

[前端构建](evidence/releases-20261215/web-build.log)通过，Vite 提示主包大于 500 kB。本次改动的 11 个前端文件通过 ESLint。[后端回归](evidence/releases-20261215/regression.log)共 68 项，66 通过，跳过两个需显式开启 Docker 的单测。上述真实浏览器执行单独启用 Docker。[校验清单](evidence/releases-20261215/sha256.txt)覆盖截图、浏览器和探针报告及两份日志。
