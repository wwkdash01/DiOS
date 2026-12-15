# Console · 运行对象与知识来源

2026-12-15 在 `8a3d479` 的前端加入[对象面板](../../frontend/src/apps/console/components/ObjectPanel.tsx)及[知识检索](../../frontend/src/apps/console/components/KnowledgePanel.tsx)，使用同一开发副本的后端与隔离 SQLite。Chrome 158 的[操作记录](evidence/objects-20261215/browser.json)覆盖六组检查，记录 19 次非 GET 页面请求（包含检索和预期拒绝）、8 次补充拒绝检查。未观察到页面异常。测试使用原生 API、对象存储和精确到版本的授权。测试用户和文本均为合成数据。

## 运行对象

从「任务与成果」未选择具体任务时的「运行对象」进入。按类型、对象 ID 和版本定位，列表只显示有权读取的版本。预览通过下载鉴权，最多读取 1 MiB 对象并以纯文本显示其前 64 KiB。原文不写入本地存储，下载时即时请求，未生成可复用的外部链接。

- 主体 a 获得 1024 字节发布上限，发布同一文件两版，查询版本列表，选择[第一版并预览](evidence/objects-20261215/version.png)，下载字节与发布内容一致。主体 b 未获发布权，写入返回 403，版本列表为空，[直接打开](evidence/objects-20261215/hidden.png)、下载和关系查询均返回 404。普通主体无运维操作，策略及生命周期查询返回 403。
- 运维操作员建立第一版到第二版的[关联](evidence/objects-20261215/relations.png)，在核对既有授权后[替换第一版授权清单](evidence/objects-20261215/policy.png)，保留 a 并给 b 增加 object.read。此时 b 能查第一版元数据，无法看见指向第二版的关系，预览返回 404。
- 操作员设置第一版的保留期限。一小时内的[删除请求被拦截](evidence/objects-20261215/blocked.png)，返回 409 OBJECT_RETENTION_ACTIVE。另一版无保留期，经填写原因并二次确认后[逻辑删除](evidence/objects-20261215/deleted.png)，发布者直接读取和下载均返回 404。此项没有验证底层字节回收。

## 知识检索

- 操作员查看[检索能力](evidence/objects-20261215/capabilities.png)，按精确对象版本和来源定位信息[添加来源](evidence/objects-20261215/source.png)。a 的[查询命中](evidence/objects-20261215/citation.png)包含来源修订、版本和出处，下载与原文相符。仅具元数据权限的 b 查询相同关键词无结果，看不到配置编辑器，直接读来源返回 404，尝试写入返回 403。另一作用域的凭据 c 读取来源或下载对象均返回 401。
- 操作员为 b 补充第一版 object.download。b 可查正文、下载第一版。操作员撤销该主体的授权后，b 在原页面点击旧引用下载返回 404，页面[清除正文和下载操作](evidence/objects-20261215/revoked.png)，[重新检索无结果](evidence/objects-20261215/no-results.png)。页面不主动接收权限变更通知，已展示的内容在重新操作时更新，已下载的文件无法收回。
- 操作员将来源改为第二版。a 的[新结果](evidence/objects-20261215/updated.png)仅含第二版，来源修订变为 2。移除来源后再查无匹配。此次浏览器覆盖默认检索提供方，未执行外部知识服务或模型调用。

## 复现

使用 Python 3.12、Node 26、本机 Chrome，隔离副本中不带生产配置。在仓库根执行以下命令。夹具只监听回环地址，自动生成测试身份。临时目录含凭据和数据库，不要公开。

```sh
python -m pip install -r backend/requirements.txt ./sdk/python
(cd frontend && npm ci && npm run build)
npm install --no-save --package-lock=false playwright@1.62.1
(
  set -eu
  ROOT=$(mktemp -d)
  python scripts/serve_object_fixture.py --root "$ROOT/case" --dist frontend/dist &
  pid=$!
  trap 'kill -TERM "$pid" 2>/dev/null || true; wait "$pid" || true' EXIT
  while [ ! -e "$ROOT/case/ready" ]; do kill -0 "$pid"; sleep 1; done
  BROWSER_CHANNEL=chrome node scripts/probe_object_browser.mjs "$ROOT/case"
)
(cd docs/design/evidence/objects-20261215 && shasum -a 256 -c sha256.txt)
```

[生产构建](evidence/objects-20261215/web-build.log)和改动文件 ESLint 通过，Vite 仍提示主包超过 500 kB。macOS 运行子任务通道测试遇到 TOOL_CHANNEL_PLATFORM_UNSUPPORTED，完整回归在隔离 Linux 容器执行，[66 项中 58 通过](evidence/objects-20261215/linux-regression.log)，8 项因缺少 PostgreSQL 跳过。[校验清单](evidence/objects-20261215/sha256.txt)覆盖 15 个文件。Linux 环境使用以下命令。

```sh
(cd backend && PYTHONPATH=.:tests python -m unittest tests.test_file_publication tests.test_runtime_objects tests.test_runtime_object_access tests.test_runtime_object_lifetime tests.test_runtime_object_collection tests.test_runtime_knowledge tests.test_runtime_knowledge_fts)
```
