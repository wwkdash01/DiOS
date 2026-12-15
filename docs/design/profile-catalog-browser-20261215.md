# Console · 执行配置指纹与资源登记

2026-12-15 工程复测 · 关联 #28、#33、#34。基线 `d659f17d9cb7149f0f2fae56586e3c4e4acfbb85`，叠加本报告对应的 Console 和测试夹具变更。前端与测试模块负责复现。产品评审、独立安全评审和发布决定待确认。

## 操作路径与边界

由[浏览器初核](console-browser-20261215.md)中尚未验证的非空目录出发。运维操作员从「应用接入」核对平台接口，从「任务与成果」选择执行 Agent 并展开「执行配置与指纹」，可以查看当前身份、Profile ID 和完整 SHA-256。聚焦指纹框可选中全文。受控主体从自己的任务页读取同样的字段。目录刷新失败时清空原先加载的配置。

指纹直接取自 [profiles 目录](../../backend/app/services/task_console.py#L137-L164)，沿用服务器对当前身份的授权过滤。它用于比对版本，不授予执行或资源管理权限。实际提交时仍须通过身份、策略和版本检查。本轮没有新增 API。

| 测试身份 | 操作与观察 |
|---|---|
| [运维操作员](evidence/profile-catalog-20261215/operator.png) | 平台接口包含 e2ag-work。选中 review，确认指纹与 API 返回的 64 个字符逐字一致 |
| [获准主体 a](evidence/profile-catalog-20261215/authorized.png) | 同一目录可读，主体、ID 与指纹均可见。在 390 × 844 视口切换英语，指纹不变。额外注入一次目录 503，刷新后旧指纹消失 |
| [无配置权限主体 b](evidence/profile-catalog-20261215/restricted.png) | 重新登录后目录为空、选择器禁用、页面无指纹 |
| 两个主体 | 各自重新登录，菜单不显示模型管理。直接读取模型、MCP、Skill、应用登记，或尝试写入三类资源，均返回 401 |

## 资源登记与撤下

运维操作员从「模型」和「能力注册表」进入。模型与远程 MCP 地址无效、Skill 名称不符合规则时，显示提示且保存按钮不可用。以下核验只涉及本地表单与数据库，没有探测外部服务，也没有运行 Agent。

1. 依次创建 demo-model、demo-mcp、demo-skill，均返回 201。每次刷新页面核对登记记录。
2. 从「智能体」创建 Task 模式 demo-agent，选择模型、绑定 Skill 和 MCP，刷新后核对[卡片](evidence/profile-catalog-20261215/bound.png)与后端记录。
3. 清空模型选择，分别取消两项绑定，刷新后确认[卡片](evidence/profile-catalog-20261215/unbound.png)和后端均不再引用三项资源。
4. 对三项登记分别先取消删除并重查记录，再确认删除，逐项返回 204，刷新重查为空。删除前提示先解除绑定，运行中的实例不会随登记删除而停止。删除 Skill 还会移除工作区内相应目录。本轮使用无本地目录的手工登记样例。

删除登记不等同于全局禁用、撤销运行中授权或清除已分发配置。没有验证真实模型连接、MCP 调用、Skill 执行、企业 SSO 或跨实例撤销。前端不持有新的管理权限。

## 复现与证据

环境为 macOS、Python 3.12.14、Node 26.14.0、Playwright 1.62.1、Chrome 158.0.8127.91。以独立副本运行[目录服务](../../scripts/serve_profile_catalog_fixture.py)，仅监听回环地址。测试服务使用原有 PrincipalTests、临时 SQLite 和独立资源工作区，禁止发起运行、导入 Git 与连接生产目录。使用未占用端口，指定尚不存在的 `CASE_DIR`。在仓库根目录的独立环境运行以下命令。

```sh
python -m pip install -r backend/requirements.txt ./sdk/python
(cd frontend && npm ci && npm run build)
npm install --no-save --package-lock=false playwright@1.62.1
python scripts/serve_profile_catalog_fixture.py --root "$CASE_DIR" --dist frontend/dist --port 13349
```

待 `$CASE_DIR/ready` 出现，在相同目录的另一终端运行[浏览器探针](../../scripts/probe_profile_catalog_browser.mjs)。每次复测使用新的状态目录。若仅需 SDK 对照，可省略 `--dist`，以回环服务根地址请求 `/api/os/runtime/identity`、`profiles`、`samples` 和 `contracts`。身份文件为 `permitted.token`、`restricted.token` 和 `operator.token`，只供隔离环境使用。结束后停止服务并清理测试目录。

```sh
BROWSER_CHANNEL=chrome node scripts/probe_profile_catalog_browser.mjs "$CASE_DIR" 13349
```

[构建](evidence/profile-catalog-20261215/web-build.log)通过，Vite 提示存在超过 500 kB 的代码块。改动文件的 ESLint 检查无错误，TaskRunsPage 的 availableSamples 依赖警告在基线也可复现。[浏览器记录](evidence/profile-catalog-20261215/browser.json)包含 15 项检查和页面写入状态码，页面异常为空。探针另用浏览器上下文的请求客户端核对拒绝和保存结果。仅归档结果与截图，禁止复制身份文件、数据库或工作区。进入[证据目录](evidence/profile-catalog-20261215/)执行 `shasum -a 256 -c sha256.txt` 复核。
