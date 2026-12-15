# 消费对账 · 按上游源码重建后的回归

2026-12-15 复查[观测回归](observation-browser-20261215.md)中缺少镜像的 Docker 用例。[前次替代镜像单项结果](consumption-worker-20261215.md)作为独立记录保留。本次从历史源码重新构建，直接运行仓库中未修改的[测试](../../backend/tests/test_runtime_consumption.py)和[作者验收脚本](../../scripts/qualify_consumption.py)。

## 来源核查

- 上游 [Registry 验收记录](evidence/registry-acceptance-20261126.json)随提交 `0e60d74d4e25f82e7b2e016593908e2f7793b8fa` 入库。标签为 `dios-backend:registry-acceptance-20261126`，对应镜像 ID 为 `sha256:a593c6a2076bcd86a6f1fe86c1e54b31710e21a0632dd6b4d618684c8cc7c2ba`。其基镜像 ID 与[上一版目录记录](evidence/package-catalog-20261126.json)的 `sha256:bf39bbe0839e675efa5a1b12dbd8a49a46353059f84613ac731ea654ade91906` 一致。
- 下一提交 `cfd697c` 引入消费测试。[作者消费记录](evidence/consumption-ledger-20261126.json)中原生执行使用上述 Registry 镜像。测试先在本机按标签查找镜像，再取其 ID 传给 Worker。源码未要求固定历史 ID。公开材料未给出这两层历史镜像的可拉取地址或完整增量构建步骤。
- 测试前确认本地无目标标签及两个历史镜像。按历史提交的 [Compose 源码构建上下文](../../docker-compose.build.yml)导出 `backend`，用[原 Dockerfile](../../backend/Dockerfile)直接构建到所需标签。该配方从 `python:3.12-slim` 开始，部分依赖未固定版本。本次 Linux arm64 镜像为 `sha256:03f15b0f681f8f8b8f147aa33b93fb7675b98f12a807c8a0df0705591495b0df`。这次验证覆盖源码重建后的行为，无法证明与作者历史镜像逐字节相同。
- 在只读、禁网、非 root 容器中运行 [pip check、Registry CLI 和导入检查](evidence/consumption-rebuild-20261215/validate.log)。镜像内 138 个后端文件的 SHA-256 全部匹配作者 Registry 验收记录。[安装版本](evidence/consumption-rebuild-20261215/freeze.txt)记录重建环境，实际基础镜像和构建输入摘要见[复跑摘要](evidence/consumption-rebuild-20261215/summary.json)。

## 运行结果

受信测试进程使用 Python 3.12.14，本地 Docker Desktop 和一次性的 PostgreSQL 16.16。数据库仅绑定回环随机端口，数据在 tmpfs，另有各自隔离的 SQLite。下列三组检查含重叠用例，按组报告。

| 范围 | 结果 |
| --- | --- |
| [原生 Worker 单项](evidence/consumption-rebuild-20261215/single.log) | 1/1 通过。E2AG 成功运行，凭据结算 2，撤权后不再领取，要求不支持的供应商费用硬上限时零次执行 |
| [原观测回归](evidence/consumption-rebuild-20261215/observations.log) | 79/79 通过，无跳过，含此前未启动的原生容器用例 |
| [作者消费验收脚本](evidence/consumption-rebuild-20261215/author.log) | 80/80 通过，无跳过。核对 158 个文件摘要，原生观测镜像 ID 与本次构建结果一致 |

首次执行作者脚本时，当前环境将 Python 依赖放在仓库外，导致[本地 CLI](../../cli/dios)找不到固定路径 `backend/.venv`，备份恢复测试失败。随后在同一提交 `0bfe2ba` 的独立检出中按 CLI 约定放置虚拟环境，完整复跑上述三组检查。原生用例按作者测试运行合成 Python 协议程序，未接入供应商计费。测试完成后清理本轮数据库容器和本轮构建的本地镜像标签。

## 复现

在专用 Docker 环境与干净的 Python 3.12 虚拟环境执行。测试进程以当前用户的本地 Docker 权限运行，工作负载不挂 Docker 接口。若已有同名镜像，应先核实其来源，不覆盖或移除现有标签。下例只移除本轮创建的容器和仍指向本轮构建结果的标签。所需历史提交须可在本地读取。

```bash
set -euo pipefail
ROOT=$(mktemp -d)
export TMPDIR="$ROOT"
tag=dios-backend:registry-acceptance-20261126
src=0e60d74d4e25f82e7b2e016593908e2f7793b8fa
export DOCKER_HOST=$(docker context inspect --format '{{.Endpoints.docker.Host}}')
docker info >/dev/null
if docker image inspect "$tag" >/dev/null 2>&1; then exit 1; fi
git archive "$src" backend | tar -x -C "$ROOT"
db=""
cleanup() {
  if [ -n "$db" ]; then docker rm -fv "$db" >/dev/null; fi
  if [ -s "$ROOT/id" ] && [ "$(docker image inspect "$tag" --format '{{.Id}}')" = "$(cat "$ROOT/id")" ]; then
    docker image rm "$tag" >/dev/null
  fi
}
trap cleanup EXIT
docker build --iidfile "$ROOT/id" --tag "$tag" "$ROOT/backend"
image=$(cat "$ROOT/id")
test "$(docker image inspect "$tag" --format '{{.Id}}')" = "$image"
check_image() {
  docker run --rm -i --network none --read-only --tmpfs /tmp --user 10001:10001 \
    -e PYTHONDONTWRITEBYTECODE=1 -e PIP_NO_CACHE_DIR=1 "$image" "$@"
}
check_image python -m pip check
check_image python -m app.runtime.cli registry --help
check_image python -c 'from app.runtime import package_admission, package_catalog, package_lock, package_registry'
check_image python -c '
import sys,json,pathlib,hashlib
manifest=json.load(sys.stdin)["source_sha256"]
files={k:v for k,v in manifest.items() if k.startswith("backend/")}
assert len(files)==138
for k,v in files.items():
    assert hashlib.sha256(pathlib.Path(k.removeprefix("backend/")).read_bytes()).hexdigest()==v, k
' < docs/design/evidence/registry-acceptance-20261126.json

python -m venv backend/.venv
source backend/.venv/bin/activate
python -m pip install -r backend/requirements.txt './sdk/python[acp]'
export POSTGRES_PASSWORD=$(openssl rand -hex 24)
db=$(docker run --rm -d -e POSTGRES_PASSWORD --tmpfs /var/lib/postgresql/data \
  -p 127.0.0.1::5432 postgres:16-alpine)
for i in {1..60}; do
  if docker exec "$db" pg_isready -U postgres -h 127.0.0.1 >/dev/null; then break; fi
  sleep 1
done
port=$(docker port "$db" 5432/tcp | head -1 | cut -d: -f2)
export DIOS_TEST_POSTGRES_URL="postgresql+asyncpg://postgres:${POSTGRES_PASSWORD}@127.0.0.1:$port/postgres"
export DIOS_TEST_DOCKER=1 DIOS_DATABASE_URL="sqlite+aiosqlite:///$ROOT/test.sqlite"
export DIOS_MANAGED_RUNTIME_LOCK_DIR="$ROOT/locks" PYTHONPATH="$PWD/backend:$PWD/backend/tests"
(cd backend && python -m unittest -v tests.test_runtime_consumption.NativeConsumptionTests)
(cd backend && python -m unittest -v tests.test_diagnostic_export tests.test_run_traces \
  tests.test_runtime_capacity tests.test_runtime_capacity_api tests.test_runtime_consumption tests.test_runtime_diagnostics)
python scripts/qualify_consumption.py --output "$ROOT/consumption.json"
```

原始运行报告可能包含主机与进程标识，仅供本地核验。[校验清单](evidence/consumption-rebuild-20261215/sha256.txt)覆盖公开的摘要和日志。
