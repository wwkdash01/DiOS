# 运行对象 · PostgreSQL 补测

2026-12-15 使用 `f4eabc9` 对[对象与知识来源验收](object-browser-20261215.md)中缺少 PostgreSQL 的八项重新核对。独立 Linux 测试容器及 PostgreSQL 16.16 容器接入一次性内部网络，未映射端口。数据库数据目录使用 tmpfs。测试完成后移除两容器及网络。

[结果摘录](evidence/objects-postgres-20261215/regression.log)保留 PostgreSQL 八项、对应的 SQLite 备份测试与整体汇总。[校验值](evidence/objects-postgres-20261215/sha256.txt)覆盖这份摘录。全部 66 项，64 通过，2 项按测试本身的 SQLite 备份限定跳过。原八项新增通过六项，覆盖版本并发与重放、内容复用与关联、授权策略并发、删除与重启、派生关系和留存。两项 SQLite 备份测试均在 SQLite 通过，不据此推断 PostgreSQL 备份能力。

## 复现

使用本地 `postgres:16-alpine`（此次镜像 ID `sha256:f2f98726820d0342055351c6e9d36e705f5bfffb3dd53ff556325114b08afb6d`）及安装仓库依赖的 Python 3.12 Linux 镜像。设 `TEST_IMAGE` 指向该测试镜像，在无生产配置的仓库根执行。只在本轮的内部网络传递临时凭据，避免写入日志。

```sh
(
  set -eu
  net="objects-$(openssl rand -hex 10)"
  docker network create --internal "$net" >/dev/null
  db=""
  cleanup() {
    if [ -n "$db" ]; then docker rm -fv "$db" >/dev/null; fi
    docker network rm "$net" >/dev/null
  }
  trap cleanup EXIT
  export POSTGRES_PASSWORD="$(openssl rand -hex 20)"
  db=$(docker run -d -e POSTGRES_PASSWORD --tmpfs /var/lib/postgresql/data --network "$net" --network-alias fixture postgres:16-alpine)
  for n in $(seq 1 50); do
    if docker exec "$db" pg_isready -U postgres -h 127.0.0.1 >/dev/null; then break; fi
    sleep 1
  done
  export DIOS_TEST_POSTGRES_URL="postgresql+asyncpg://postgres:${POSTGRES_PASSWORD}@fixture/postgres"
  docker run --rm --network "$net" -e DIOS_TEST_POSTGRES_URL -e PYTHONDONTWRITEBYTECODE=1 \
    -v "$PWD/backend:/src/backend:ro" -v "$PWD/sdk:/src/sdk:ro" -v "$PWD/examples:/src/examples:ro" \
    -v "$PWD/applications:/src/applications:ro" -v "$PWD/capabilities:/src/capabilities:ro" \
    -w /src/backend -e PYTHONPATH=.:tests:../sdk/python/src:../applications/static-review/src \
    -e DIOS_DATABASE_URL=sqlite+aiosqlite:////tmp/reg6.sqlite -e DIOS_MANAGED_RUNTIME_LOCK_DIR=/tmp/locks \
    "$TEST_IMAGE" python -m unittest -v tests.test_file_publication tests.test_runtime_objects tests.test_runtime_object_access tests.test_runtime_object_lifetime tests.test_runtime_object_collection tests.test_runtime_knowledge tests.test_runtime_knowledge_fts
)
```
