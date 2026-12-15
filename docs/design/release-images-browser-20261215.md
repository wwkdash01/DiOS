# Console · 双镜像发布与回滚实测

2026-12-15 在基线 `0bfe2ba` 上补测[原发布流程](release-browser-20261215.md)。Chrome 158.0.8127.91、Playwright 1.62.1、Node 26.14、Python 3.12.14、Docker Desktop Engine 29.8.2（linux/arm64）。前端使用[生产构建](evidence/release-images-20261215/build.log)，主包仍有体积提示。后端仅监听回环地址，测试库、工作目录、Docker scope 和审批身份均独立生成。

## 结果与回查

[镜像清单](evidence/release-images-20261215/pair.json)记录同一基础镜像上的两个无标签快照。两个镜像以同一命令运行各自的 `/release-check.py`，文件内固化不同版本名，并读取自身字节计算 SHA-256。每个镜像最上层的文件系统摘要也不同。WorkPolicy 分别登记两个执行配置指纹，目录中的 `review` 固定指向部署 `test-agent`。测试只在启动前写入一次此指针，切换期间不改目录。

| 页面动作 | 部署版本 | 活动修订前缀 | 镜像 ID 前缀 | 探测 Run 前缀 | 页面提交的 Run 前缀 | 下载文件中的程序摘要前缀 |
| --- | --- | --- | --- | --- | --- | --- |
| 发布初版 | 3 | a2b4731f5976 | 1689faf0d46c | 6951cc26 | a6b048fb | [blue · 6a7694342519](evidence/release-images-20261215/task-3.png) |
| 切换新版 | 6 | 71eb1ac532b7 | 0f4380d20948 | 8ff44f11 | 92676edd | [green · 642805c6c82d](evidence/release-images-20261215/task-6.png) |
| 回滚初版 | 9 | a2b4731f5976 | 1689faf0d46c | bb8d2208 | 18cb7cb8 | [blue · 6a7694342519](evidence/release-images-20261215/task-9.png) |

[浏览器与容器记录](evidence/release-images-20261215/browser.json)包含两轮评测、三次部署探测、三次页面任务。以 `switches[].evaluation` 关联 `evaluations`，从评测的 `measurement.run_id`、切换的 `probe` 和 `task.run` 找到 `executions[].id`。核对三者修订、配置指纹、实际容器镜像与任务输出的程序摘要。8 次执行均为 succeeded，8 个不同容器的网络模式均为 none。镜像 ID 在原 Docker 适配器启动成功后、Worker 清理前向本机守护进程读取。页面无未处理异常。

## 操作与拒绝分支

1. 以运维测试身份从“评测与晋级”创建含一个样例的套件 contract，要求 summary 为 healthy、限时 60 秒。新建 test 环境并[绑定部署](evidence/release-images-20261215/binding.png)与能力 review。旧版本更新套件返回 409 VERSION_CONFLICT。
2. 选初版修订，启动评测。对账前申请晋级，页面显示[证据不满足](evidence/release-images-20261215/missing.png)，返回 409 EVALUATION_GATE_FAILED。完成初版核验，设为基准，评测新版后[比较两次通过记录](evidence/release-images-20261215/comparison.png)。评测运行分别为 488e7835 和 e01e06f8 开头。
3. 依次以预期部署版本 0、3、6 申请晋级、晋级、回滚，最后一次勾选回滚并复用初版评测。首次用运维凭据审批返回 409 APPROVER_UNAUTHENTICATED，输入框清空。每次由测试脚本填写独立审批凭据及意见，核对发起人为 operator:console，审批人为 reviewer:independent。点击执行已批准的晋级，在“任务与成果”核验发布状态。另读部署详情验证探测 Run 与发布记录一致。
4. 每次 ready 后另开浏览器上下文，从“任务与成果”选择 review，以相同目标发起新任务，核对返回的部署和修订。等待成果，点击“下载原文件”，解析 JSON 并核对版本名和程序摘要。升级和回滚均检查上一修订。[回滚详情](evidence/release-images-20261215/restored.png)中的 v3 为晋级记录版本，部署版本见上表。
5. 回滚后用旧版本直接提交部署返回 409 VERSION_CONFLICT，尝试直接更新已绑定部署返回 409 ENVIRONMENT_PROMOTION_REQUIRED。对 review 仅有 run.read 的主体在页面看不到发布表单，补充 HTTP 请求核实 Studio、评测和应用管理返回 401，包、部署和修订兼容性返回 403。

## 复现与边界

按[原复现说明](release-browser-20261215.md)准备前端、Playwright、后端依赖和本地 Chrome。以下在仓库根目录、仅连接本机 Unix socket 的隔离测试环境运行。基镜像需预置可信 Python 环境、无入口点和卷。构造器只向两个未启动的临时容器写入测试程序，快照后移除临时容器，不拉取、不覆盖标签。仅使用本次生成的可信清单。每次重新构造得到的镜像 ID 可能有变化。

```sh
set -eu
export DOCKER_HOST=$(docker context inspect --format '{{.Endpoints.docker.Host}}')
export BROWSER_CHANNEL=chrome
IMAGE=sha256:8c681970ed3eebda7b2270f3655431dbe608588a7c9eb6e29aaab997c47443a9
ROOT=$(mktemp -d)
python scripts/release_image_pair.py "$IMAGE" > "$ROOT/pair.json"
run_release_ui() (
  directory="$ROOT/$1"
  shift
  python scripts/serve_release_fixture.py --root "$directory" --dist frontend/dist --port 13579 "$@" &
  pid=$!
  trap 'kill -TERM "$pid" 2>/dev/null || true; wait "$pid" || true' EXIT
  while [ ! -e "$directory/ready" ]; do kill -0 "$pid"; sleep 1; done
  node scripts/probe_release_browser.mjs "$directory" 13579
)
run_release_ui pair --image-pair "$ROOT/pair.json"
run_release_ui original --image "$IMAGE"
(cd backend && PYTHONPATH=.:tests python -m unittest test_technical_releases test_deployment_console)
(cd docs/design/evidence/release-images-20261215 && shasum -a 256 -c sha256.txt)
```

运行中不要公开临时目录或上传数据库。完成后只按本次清单核对生成的两个镜像，保留基础镜像及其他资源。浏览器脚本负责按页面流程唤起受信 Worker，手工单独点击页面时需另有相应 Worker 接单。

初跑时控件精确标签匹配超时，改用组合框角色与可访问名称。随后发现部署核验响应不含探测详情，改为额外只读查询部署详情。修正后全流程从空库重跑，另库[原单镜像回归](evidence/release-images-20261215/original.json)和[后端 7 项测试](evidence/release-images-20261215/tests.log)通过。[校验清单](evidence/release-images-20261215/sha256.txt)覆盖随附证据。

范围限单机 Docker、合成程序、测试环境及自动化独立凭据。未执行模型质量评测、真人签核、签名镜像准入、生产切换、在途任务迁移或多节点验证。原[物理 Worker 脚本](../../scripts/qualify_physical_worker.py)依赖第二台 Linux 主机和 SSH，本次没有运行。
