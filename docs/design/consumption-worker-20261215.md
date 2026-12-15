# 消费对账 · 原生 Worker 补测

2026-12-15 对[观测回归](observation-browser-20261215.md)中跳过的 Docker 用例单独补测。原测试指定 `dios-backend:registry-acceptance-20261126`，当前环境无此镜像。仅在隔离临时副本将唯一的镜像标签字符串替换为本机资格镜像的不可变 ID，保留其余代码、启动命令与断言。未新增 Docker 标签，仓库[原测试](../../backend/tests/test_runtime_consumption.py)未改。

[测试日志](evidence/consumption-worker-20261215/native.log)记录单项通过。[观测摘要](evidence/consumption-worker-20261215/behavior.json)保留源文件及临时副本 SHA-256、镜像 ID 与结果。原生 Docker 运行固定 Python 协议程序，E2AG Worker 成功，结算 2 单位，授权撤销后无法领取，要求不支持的供应商硬限制时创建 0 次尝试。此项证明替代镜像下的运行行为。作者原镜像仍需单独验证，不并入原套件通过数。[校验清单](evidence/consumption-worker-20261215/sha256.txt)覆盖摘要和日志。

在仅连接本机 Docker 的受信测试进程内，安装后端和 SDK 依赖后从仓库根执行。只使用已核实的本地镜像。

```sh
(
  set -eu
  export IMAGE=sha256:b1424c35b0e071aa46d4009372f7c5127a5371a1e3881998387e1a2d26bdbc07
  export DOCKER_HOST=$(docker context inspect --format '{{.Endpoints.docker.Host}}')
  docker image inspect "$IMAGE" --format '{{.Id}}'
  export TMPDIR=$(mktemp -d)
  export DIOS_DATABASE_URL="sqlite+aiosqlite:///$TMPDIR/local.sqlite"
  export DIOS_MANAGED_RUNTIME_LOCK_DIR="$TMPDIR/locks"
  export PYTHONPATH="$TMPDIR:backend:backend/tests" DIOS_TEST_DOCKER=1
  python - <<'PY'
import os
from pathlib import Path
tag = "dios-backend:registry-acceptance-20261126"
source = Path("backend/tests/test_runtime_consumption.py").read_text()
assert source.count(tag) == 1
(Path(os.environ["TMPDIR"]) / "isolated.py").write_text(source.replace(tag, os.environ["IMAGE"]))
PY
  shasum -a 256 backend/tests/test_runtime_consumption.py "$TMPDIR/isolated.py"
  python -m unittest -v isolated.NativeConsumptionTests
)
```
