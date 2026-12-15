# 独立镜像验收机

[设计与 API](../../docs/design/image-admission.md) · [复核证据](../../docs/design/review-image-admission.md)

## 主机与隔离

仅在专用、可销毁的 Linux 验收环境执行。需要本机 Docker、Python 3.12、与容器同路径的临时文件和支持受管 Unix socket 的 /tmp。按[原生双模式联测](../dual-mode/README.md)安装后端、SDK、目录桥及注册服务。验收机不能复用生产 Docker、密钥、模型、业务权限或工作目录。候选代码接触原生 Worker 与内核，容器本身不能消除宿主风险。未经信任的制品应在一次性虚拟机及受控出站环境复核。受信验收机只能按审批清单加载镜像，控制节点不需要 Docker 权限。

预先核对构建与归档来源，离线加载候选和独立受信夹具。下例 IMAGE 与 FIXTURE 均为完整本地 Docker image ID，不能使用可移动标签或清单列表。夹具需允许以 UID 10001、只读根文件系统执行 Python、Starlette 及 Uvicorn。实际模型和工具响应逻辑由本目录 fixture.py 提供。平台从 Docker inspect 记录 OS/Architecture，无架构白名单。两种入口固定为 python -m dual_agent task 和 python -m dual_agent service。不存在可配置任意命令的任务参数。

## 从零演练

在仓库根目录执行，预先设置 IMAGE 和 FIXTURE。若为 Docker Desktop，在命令末尾另加 --desktop-relay，仅将专用内部网络的测试代理映射到 127.0.0.1 临时端口，无法验证 Linux 原生任务通道。输出文件必须不存在。

```sh
out=$(mktemp -d)
python integrations/image-admission/rehearse.py --image "$IMAGE" --fixture-image "$FIXTURE" --output "$out/exchange.json"
```

演练创建合成执行版本、临时 SQLite、独立机器令牌与 P-256 密钥、回环 HTTP 服务。运维发起一次验收，独立子进程领取、执行并签名上报。比较控制面重算结果和获准列表，退出时销毁私有材料。只测探针可改用 run.py 同样参数，离线结果没有账本回执、不能导入换取准入。返回码 0 表示全通过或一次轮询无任务，1 表示已产生失败或证据不足的报告。其他异常检查 stderr、服务端状态和本机资源。dual-mode-v2 按[原生工具授权](../../docs/design/tool-authorization-34.md#L47-L51) 验证 T03。保留 60 秒工具总限和 110 秒延迟负载，核对晚到后无重发、无成功交付且仍待对账。Desktop 不能产生该项原生 Worker 通过证据。旧 v1 必须重新领取并整组复验。

## 连接独立控制面

先按现有流程完成技术账本迁移、启用 Runtime Console、登记不可变 Execution Revision。在控制面只读部署清单中填写实际 scope、候选 ID、profile、执行版本、该版本的 LaunchSpec.fingerprint()、镜像 ID 和受信夹具 ID。部署方设置 DIOS_IMAGE_ADMISSION_FILE 为清单绝对路径，并保护清单及父目录，禁止镜像提交者、普通应用和验收机修改。示意 JSON 中尖括号代表替换项。

```json
{
  "version": 1,
  "scope": "one",
  "runner_token_sha256": "<64 lowercase hex>",
  "runner_public_key": "<P-256 public PEM>",
  "fixture_image": "sha256:<64 lowercase hex>",
  "max_age_seconds": 86400,
  "candidates": [{
    "id": "sample-1",
    "profile_id": "review",
    "revision_ref": "rev-<digest>",
    "image": "sha256:<64 lowercase hex>",
    "profile_digest": "<64 lowercase hex>"
  }]
}
```

验收机不同环境须使用不同私钥与机器令牌。以下命令仅供新建临时密钥，生产应由受信密钥管理流程提供。清单只需复制 runner.pub 和 runner.sha256 的内容，私钥和原始令牌只留在隔离验收机。

```sh
umask 077
dir=$(mktemp -d)
dir=$(cd "$dir" && pwd -P)
openssl ecparam -name prime256v1 -genkey -noout -out "$dir/runner.pem"
openssl ec -in "$dir/runner.pem" -pubout -out "$dir/runner.pub"
python - "$dir" <<'PY'
import hashlib, secrets, sys
from pathlib import Path
root = Path(sys.argv[1])
token = secrets.token_urlsafe(32).encode()
(root / "runner.token").write_bytes(token)
(root / "runner.sha256").write_text(hashlib.sha256(token).hexdigest())
PY
python integrations/image-admission/run.py --url "$ORIGIN" --fixture-image "$FIXTURE" --token-file "$dir/runner.token" --key-file "$dir/runner.pem"
```

ORIGIN 为不含路径的 HTTPS 源，临时联测允许回环 IP 的 HTTP。默认每 5 秒轮询，单次模式加 --once，可同时加 --output 指定脱敏报告路径。部署守护进程应监控退出、超时与存储容量。不得记录机器令牌、私钥、完整签名、请求正文或上游授权头。轮换公钥后重新验收。失败后查候选详情和当前位置，修复环境后以最新版本发起 retry，不接受单项补录。操作员在 Console 选择已登记项或按以下契约调用。

- GET /api/os/runtime/image-admissions 读取候选及版本。
- POST /api/os/runtime/image-admissions/sample-1/start，JSON 为 `{"expected_version":0,"idempotency_key":"first"}`。同一操作重试沿用请求，新的整组复验改用 retry 和新键。
- GET /api/os/runtime/image-admissions/sample-1 查 16 行，历史使用 ?version=3。通过时仍须单独审批和激活。吊销使用 revoke 和当前版本。
- GET /api/os/runtime/approved-images 供原业务主体核对获准项，按 run.read 过滤。不要据此推断已激活。

故障时保留脱敏输出和账本版本。验收机崩溃后不要重发未知工具请求。核查隔离主机资源，确认任务过期后再重测。不要在生产控制面执行验收脚本。
