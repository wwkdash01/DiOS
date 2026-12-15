# 双模式镜像的受控任务验收

[联测入口](qualify.py) 通过 No.N1 和 DiOS 的回环 HTTP 服务、原生 E2AG 授权、Worker 和 DockerRuntimeAdapter 执行 `python -m dual_agent task`。使用已安装的目录桥与员工注册服务、原有 Principal 测试目录及合成样例。独立内部网络中的[模型替身](model.py)校验模型名称、认证和恰好两个函数 `load_skill`、`tool-a`，依次读取 check 指令并要求工具返回所选样例。工具由 Worker 通过受控通道调用本地合成 MCP 服务。无外部模型、生产工具或真实人员，操作员通过脚本走 manual 接口。Service 入口另验。

## 原生 Linux 复跑

在隔离的 Python 3.12 环境中从 DiOS 根目录执行。设置 `NON1` 为 No.N1 源码目录，`TEMPLATE` 为已按 DiAgent 的 `templates/pydantic-ai` 构建并装载到本机的可信镜像。Worker 与本机 Docker 须看到相同绝对路径的临时目录及支持 Unix socket 的 /tmp。仅可信运行器需要本机 Docker 访问权。模型和任务容器都不挂载 Docker socket。

```sh
python -m pip install -r backend/requirements.txt ./sdk/python
python -m pip install "$NON1/applications/directory-bridge" "$NON1/applications/workforce-registry[web]"
IMAGE=$(docker image inspect --format '{{.Id}}' "$TEMPLATE")
out=$(mktemp -d)
python integrations/dual-mode/qualify.py --image "$IMAGE" --output "$out/report"
python integrations/dual-mode/verify.py "$out/report/result.json"
```

每次使用新目录。脚本临时生成身份、独立审批凭据及固定版本模型凭据，创建独占内部网络，结束时清理。仅全部断言通过才写入公开投影。随机网络、路径、端点、授权和会话会改变各轮指纹。在线校验读取原始进程退出记录、stdout、成果及工具回执，匹配授权、Run、Attempt、会话和参数。离线检查可比对公开事件、产物摘要和判断记录，无法还原已清理的私有回执。

## 2026-12-15 本地执行

[Docker Desktop arm64 报告](evidence/desktop-arm64-20261215.json)采用 DiOS e26f58a、DiAgent c12113f、No.N1 41a8499，Python 3.12.16、dios-sdk 0.1.23、dios-workforce-registry 0.7.11。镜像 ID 及通道源码 SHA-256 见报告。本地共享目录不支持通道 socket 所需的权限操作，故仅在临时 Linux 运行副本中将 worker_tool_channel.py 的父路径从 `Path('/tmp')` 改为 `Path(tempfile.gettempdir())`，将 TMPDIR 指向同路径共享的 Linux 卷。仓库原文件 SHA-256 为 `3ab924cec08b0eece8d4f0ae1397b7024018bef2e3025cb7dc956f9b5fc50ff6`。此报告不证明未适配的原生 Linux 结果。

| 操作 | 观测 |
| --- | --- |
| P037 试运行 | subject:a 使用 review 配置，subject:c 审批 tool-a，成功后发布 active |
| manual 首轮 | Checked sample-1. → reviewer 退回，needs_revision |
| 原工作返工再派 | Checked sample-1. Source: source-1. → reviewer 通过，confirmed。两轮授权、会话、回执、成果不同 |
| 独立工作拒绝工具 | execution_failed，无工具调用、工具回执、成果或人工决定。含试运行共三次 MCP 调用 |
| 权限与冲突 | 只读派发 403 且工作不变，自批 404，替换会话或参数摘要 409 |

```sh
cd integrations/dual-mode
sha256sum -c sha256.txt
python verify.py evidence/desktop-arm64-20261215.json
python -m unittest discover -v
```

## 2026-12-15 Linux x86_64 复核

[原生验证报告](evidence/native-amd64-20261215.json)对应 DiOS bd9a4ed 中的 Worker、DiAgent c12113f 的模板、No.N1 41a8499 的应用包和 Docker 29.5.3。使用与本目录清单一致的联测源码和 Linux 原生临时目录，工具通道源码 SHA-256 为 `3ab924cec08b0eece8d4f0ae1397b7024018bef2e3025cb7dc956f9b5fc50ff6`，与仓库文件相同。入口运行在只连接本机守护进程的隔离测试环境。工具套接字沿用 Worker 默认路径。未修改生产部署或使用真实模型凭据。

试运行、两轮交付和独立拒绝场景共四个 Run。验收器核对真实容器退出、会话、三次授权工具调用、两轮不同的成果和人工决定。下载报告后另行执行 `python verify.py evidence/native-amd64-20261215.json` 通过。身份、模型回答、工具业务数据和审批决定由测试驱动。未验证企业登录或人工作出的实际业务判断。
