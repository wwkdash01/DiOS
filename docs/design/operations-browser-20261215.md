# Console · 服务状态、兼容任务与事件投递

2026-12-15 工程复测。基线 `a738ff4` 叠加同批前端和探针。Chrome 实际操作 1 个运维操作员与 3 个合成主体，[20 项检查](evidence/operations-20261215/browser.json)通过，页面异常为空。使用临时 SQLite、真实本机 Docker 和已有控制面。独立安全评审和发布决定待确认。

## 身份与服务

- 运维操作员通过「模型」和「能力注册表」创建合成模型、MCP、Skill，经「智能体」创建与编辑任务 Agent。刷新后可见[已绑定资源](evidence/operations-20261215/agent.png)。手工登记不会授予工具调用权。本次未向模型或 MCP 地址发送请求。
- 受控主体从「任务与成果」首页展开[获准服务与实例状态](../../frontend/src/apps/console/components/ServiceTargets.tsx)。仅按[授权目标接口](agent-targets.md)返回的列表查询，配置请求带当前版本和 Profile 指纹。无权主体 c 看不到目标。b [只能查看](evidence/operations-20261215/read-only.png)，尝试写入返回 403，目标未变。a 可将一个无实例的目标[对齐登记](evidence/operations-20261215/aligned.png)，回读模型、Skill、工具范围、指纹。工具来自部署配置，页面没有任意追加工具或修改授权入口。
- a 查看另一个[已运行的 Service](evidence/operations-20261215/healthy.png)。测试服务通过已有的 service_profiles.launch 和 DockerRuntimeAdapter 启动真实模板，健康探测经 /health。未验证实例实际装配的版本。状态和对齐均不触发启动。单轮停止需要[签名应用的当前调用身份](service-runs.md)，Console 不代签、不停止共享实例，未在此浏览器用例验证单轮停止。
- 三个主体都没有智能体管理菜单。直接读取 Agent、连接器、兼容恢复和事件审批队列均返回 401。该控制面仍使用原运维门禁。连接器配置表单对 secret_fields 使用密码输入框，运维 API 仍可读原配置。不要归档原请求、数据库或表单内容。

## 兼容任务与协议

操作员从智能体页展开[兼容任务、恢复与 A2A 接入](../../frontend/src/apps/console/components/CompatibilityPanel.tsx)，读取当前运行域的恢复状态并确认主动对账。测试刻意指定本机不存在的兼容任务镜像。授权通过后事件已投递，任务保留 working 和持久化启动意图。对账观测到 absent 并保留一项未决，页面明确提示核对环境，避免重复投递。没有把缺失实例当作已停止或恢复成功。

页面核对平台、[Agent Card](evidence/operations-20261215/agent-card.png)和 Profile Card，展示版本、流式、推送和技能信息。选中兼容任务后经详情与 [tasks/get](evidence/operations-20261215/compatibility.png)核验失败状态。另用 review 入口查询不存在的任务，HTTP 200 内的 [RPC -32001](evidence/operations-20261215/protocol.png)按协议错误呈现。未通过此面板另发消息或新建执行。

## 连接器、订阅与事件审批

1. 按类型和支持的来源模式筛选，创建 [Git Webhook](evidence/operations-20261215/connector.png)，将平台从 GitLab 改成 GitHub。Agent 订阅 git.push，编辑为[仅匹配指定仓库](evidence/operations-20261215/subscription.png)，切到拓扑页核对 Agent 和订阅加载。非定时订阅不显示定时器状态。
2. 从事件目录手动触发，非法 JSON 在发送前拒绝。合成输入沿用原测试的敏感动作和环境标签，仅触发 E2AG 判定，不读取真实凭据。按事件 ID 检查来源、目标和正文后操作。[拒绝](evidence/operations-20261215/rejected.png)后关联任务为 0，[通过](evidence/operations-20261215/approved.png)后为 1。当前计数器按进程统计，不能用作最终任务成功率。决定使用固定的 console-operator 来源，后端只验证运维门禁，没有独立审批人认证。此接口与[工具审批](../../integrations/dual-mode/README.md)分开。
3. 回环测试源以独立 HTTP 请求模拟 Webhook。错误签名 403，有效签名 200。在页面[按事件 ID 核对](evidence/operations-20261215/webhook.png)未匹配仓库的投递记录。
4. 另一条订阅指向缺少工作区的合成旧登记。页面显示[投递失败](evidence/operations-20261215/failed.png)。从详情手动重试，原接口仅安排重试。测试服务在成功响应后立即执行一次原 EventRetryWorker 扫描，省去后台轮询等待。根因未消除，[重试仍失败](evidence/operations-20261215/retry.png)，次数为 1，关联活动含两次失败记录。单事件和全局活动查询使用[已修复的 UTC 计算](evidence/event-activity-utc-20261215/README.md)。
5. 从页面依次删除订阅、任务 Agent 和连接器，均为 204。删除登记没有清理未决任务的语义。脚本只操作隔离测试目录，生产环境须先核对在途执行。

## 复现

在隔离副本安装仓库依赖，预先装载受信的双模式镜像。设置 TEMPLATE 为本机完整镜像 ID，CASE_DIR 使用尚不存在的目录。测试机需允许本机 Docker 读取同路径的临时文件。Docker Desktop 加 `--desktop-relay`，使用[原联测的回环转发](../../integrations/dual-mode/service/README.md)。原生 Linux 可直达容器内部网络时省略该参数。仅可信测试服务访问 Docker，模板容器不挂载 Docker socket。

```sh
python -m pip install -r backend/requirements.txt ./sdk/python
(cd frontend && npm ci && npm run build)
npm install --no-save --package-lock=false playwright@1.62.1
CASE_DIR="$(mktemp -d)/case"
python scripts/serve_operations_fixture.py --root "$CASE_DIR" --dist frontend/dist --image "$TEMPLATE" --desktop-relay
```

[回环测试服务](../../scripts/serve_operations_fixture.py)就绪后，在另一终端使用同一个 CASE_DIR 启动[浏览器探针](../../scripts/probe_operations_browser.mjs)。审批、对账、重试与配置等主操作均通过页面执行。请求客户端仅交叉检查权限、写入前后状态和审批关联任务数。浏览器记录保留路径与状态码，省略请求正文、令牌和查询参数。

```sh
BROWSER_CHANNEL=chrome node scripts/probe_operations_browser.mjs "$CASE_DIR" 13496
(cd docs/design/evidence/operations-20261215 && shasum -a 256 -c sha256.txt)
```

结束后正常停止服务以清理临时容器及网络，删除测试目录。环境为 macOS arm64、Python 3.12、Node 26、Playwright 1.62.1、Chrome 158。[构建通过](evidence/operations-20261215/web-build.log)，Vite 提示存在超过 500 kB 的代码块。改动的 TypeScript 和 TSX 文件 ESLint 通过。
