# DiOS · 浏览器业务操作验证

2026-12-15 · 工程初核 · [HQIT/DiOS fix/tool-result-reference-27 @ ec93881](https://github.com/HQIT/DiOS/tree/ec93881b8f556b5124d97acbcb02df5dac65380e)。产品验收与独立复核待办。仅使用该提交的隔离副本，未用本地增量替代原仓。

## 最先影响交付的断点

1. 模型、MCP、Skill 可以登记，测试 Agent 可绑定并在重载后保留。创建的是配置记录。没有调用外部模型、启动真实 Agent 或证明执行授权。
2. [前端允许主体访问的菜单](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/frontend/src/apps/console/ConsolePage.tsx)限于任务页。[主体管理](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/runtime_principals.py#L18-L46)要有明确的主体授权。启动令牌不能代办，不能只给运维用户加一个通用按钮。
3. [执行配置目录](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/services/task_console.py#L145-L164)包含 profile_digest，[控制台类型](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/frontend/src/api/runtime.ts#L49)和初次选择路径未见可直接读取该值的入口。No.N1 的岗位模板要求手填 64 位指纹。本次目录为空，下一轮用有数据的账户复验后再判断。
4. [作者的浏览器接入说明](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/docs/design/console-browser-entry-33.md)限制了网关开放范围。开发入口能操作不代表企业 SSO 已有相同权限。保留控制面隔离。

## 验证条件和原始记录

- 本轮开发入口为测试运维令牌、隔离 SQLite 和本机回环服务。运行库经原生 Database.migrate 初始化。只登记本地假地址，关闭连接器轮询与托管自动恢复。手动事件使用无匹配来源，核实提交和查看日志，未作执行成功结论。
- 在独立 Python 3.12 环境安装 backend/requirements.txt 和本仓 SDK。原仓 6 个浏览器探针、40 个检查通过，数据由作者的测试服务提供。本轮探针在隔离副本选用 Chrome 通道，部分直接打开详情页，不能替代全流程验收。[测试记录目录](evidence/console-browser-20261215/probes/)。
- [首轮](evidence/console-browser-20261215/d-tests.log)的 10 个异常或失败均涉及工作区路径校验。macOS 临时目录带符号链接，按真实绝对路径设置 TMPDIR 后以同一套代码和命令[重跑](evidence/console-browser-20261215/d-retest.log)。97 项中 59 通过、38 跳过。PostgreSQL、真实 OPA、原生 Docker 等条件没有纳入本轮。两次结果都保留。
- 后端使用 python -m unittest -v，运行 test_principal_lifecycle_api、test_runtime_delegation_lifecycle、test_managed_upgrade、test_managed_adoption、test_runtime_consumption、test_runtime_knowledge、test_runtime_objects、test_runtime_deployments。每项使用 tests. 模块前缀。

本轮环境为 Python 3.12.14、Node 26.14.0、Chrome 158。前端按锁文件运行 npm ci、[npm run build](evidence/console-browser-20261215/build.txt)。另存[手工路径的浏览器请求与页面快照](evidence/console-browser-20261215/browser/actions.jsonl)和[按源码声明的机器记录](evidence/console-browser-20261215/endpoints.json)。请求记录含来源标识、方法、路径和状态码，页面快照含回环 URL 和可见文本，未保存请求头和凭据。原仓既有验收与本轮复核分开。

### 复现与判定

1. 取本页固定版本，在隔离环境使用临时状态目录。测试账户、模型地址、输入及工作内容为合成数据。截图中的 W0 为测试数据前缀。不要将可用凭据写入报告。
2. 使用 Chromium 浏览器，语言 zh-CN，桌面视口 1660 × 1140。先从导航进入目标业务，再核对请求、页面结果以及关闭重开后的状态。测试服务预置的对象须单独记录。
3. 请求成功只说明入口已响应。每个用例以业务终态和可见性为准。拒绝场景必须核查未执行和未越权。未操作、依赖缺失以及仅通过后端验证的动作不得签收。
4. 对照下表的操作、证据及未验证范围。页面变化时按相同权限、初始状态和完成条件复测。测试后停止隔离服务。

运行应用前使用项目内的 Database.migrate 初始化隔离运行库，禁用连接器轮询及托管恢复。按顺序新建模型、远程 MCP 登记、Skill，创建 Task 模式记录，选择模型，分别绑定两项资源，刷新核对计数。新建并停用订阅，手工提交无接收方事件，核对日志。启动本仓 scripts/serve_*_fixture.py 后运行匹配的 probe_*_browser.mjs。诊断导出使用独立的 run_evidence 测试服务。每组使用独立临时目录及回环端口。

### 浏览器探针复测

在仓库根目录准备独立 Python 环境，执行 `python -m pip install -r backend/requirements.txt ./sdk/python`，再在 `frontend` 下运行 `npm ci` 和 `npm run build`。探针从仓库根目录下的 `node_modules` 导入 Playwright，需另行安装。原脚本默认启动 Playwright 的 Chromium，首轮 Chrome 通道所用 Playwright 版本未留档。

以下以执行隔离为例。为每组创建全新的临时目录，在根目录运行服务，待 `ready.json` 出现、服务就绪后，在另一终端以相同目录运行探针。每次结束后停止该服务，避免端口占用。其余组合按表替换文件名中的标识。

```sh
python scripts/serve_execution_isolation_fixture.py --root "$CASE_DIR"
node scripts/probe_execution_isolation_browser.mjs "$CASE_DIR"
```

| 服务标识 | 探针标识 | 检查记录 |
|---|---|---|
| `execution_isolation` | `execution_isolation` | [4 项](evidence/console-browser-20261215/probes/execution_isolation/browser.json) |
| `budget_tree` | `budget_tree` | [4 项](evidence/console-browser-20261215/probes/budget_tree/browser.json) |
| `consumption` | `consumption` | [6 项](evidence/console-browser-20261215/probes/consumption/browser.json) |
| `package_catalog` | `package_catalog` | [16 项](evidence/console-browser-20261215/probes/package_catalog/browser.json) |
| `run_evidence` | `run_evidence` | [6 项](evidence/console-browser-20261215/probes/run_evidence/browser.json) |
| `run_evidence` | `diagnostic_export` | [4 项](evidence/console-browser-20261215/probes/diagnostic_export/browser.json) |

首轮执行隔离桌面截图含宿主机名称，未公开。此组的[桌面](evidence/console-browser-20261215/probes/execution_isolation/isolation-zh.png)和[移动端](evidence/console-browser-20261215/probes/execution_isolation/isolation-mobile.png)截图取自同版本干净副本复测，4 项检查与首轮一致，未重复计数。复测使用 Playwright 1.62.1、Chrome 158.0.8127.91。仅在临时副本给 `chromium.launch` 增加 `channel: 'chrome'`，并用下方命令代替服务启动命令，在服务进程内以合成名称报告 Worker 节点。未修改原仓脚本。

```sh
python -c 'import runpy,socket; socket.gethostname=lambda:"fixture-worker"; runpy.run_path("scripts/serve_execution_isolation_fixture.py",run_name="__main__")' --root "$CASE_DIR"
```

日志中运行目录、解释器和虚拟环境路径已替换为占位符。在[证据目录](evidence/console-browser-20261215/)执行 `shasum -a 256 -c sha256.txt` 可复核归档文件。另见[联合测试](../../integrations/non1/evidence/joint-20261215/README.md)，其中的身份和返工验证独立于浏览器操作。

## 按业务逐项核对

| 业务 | 本轮观察 | 缺口或待验项 |
|---|---|---|
| WD01 应用接入与运行身份 | 应用接入、任务与成果均能从导航进入。契约、登记应用、执行配置和样例请求成功，本次目录为空。 [实测页面](evidence/console-browser-20261215/browser/d-应用接入.png) | 模板要求粘贴完整指纹。DiOS 目录返回指纹，前端没有发现运行前直接取得指纹的路径，需拿已登记配置复验。 |
| WD02 模型、MCP 与 Skill | 在页面新建模型、MCP、Skill，分别收到 201。创建 Agent 后可以选取并绑定，刷新后保持。 [实测页面](evidence/console-browser-20261215/browser/d02-skill.png) | 尚未运行模型或调用工具。登记成功不能证明执行授权生效。 |
| WD03 执行主体和委派 | 主体、授权和委派有后端测试。受控主体登录后菜单只保留任务页。 | 查指定主体、启停、签发、查询与撤销委派没有找到管理入口。必须按管理权限提供入口，不能直接用启动令牌代办。 |
| WD04 任务、成果与运行证据 | 实测任务页、清单加载。作者测试环境中查看执行轮次、会话和证据通过。 [实测页面](evidence/console-browser-20261215/browser/d-任务与成果.png) | 无真实 Worker、执行配置和任务输入。发起、取消、撤权、结果下载须端到端补测。 |
| WD05 Agent 配置与服务 | 创建 Task 模式的 Agent 记录、选模型、绑定 Skill 和 MCP 后重开，页面显示各 1 项。 [实测页面](evidence/console-browser-20261215/browser/d05-bound.png) | 这只验证配置保存。共享 Service 单轮授权、取消和运行就绪另验，不能由旧 Agent 编辑页推定。 |
| WD06 托管执行及协议接入 | A2A 有任务查询、恢复状态及对账接口。 | 未找到托管执行的状态与对账操作。Agent Card、RPC 属机器协议，确认运维动作范围后再提。 |
| WD07 连接器与订阅 | 通用 Webhook 连接器能新建、刷新和停用。新建并停用手动事件订阅成功，拓扑可读。 [实测页面](evidence/console-browser-20261215/browser/d07-connector-options.png) | 删除连接器只有 API 封装，刷新后卡片及配置抽屉都没有删除。订阅的删除是另一项操作。 |
| WD08 事件与事件审批 | 无接收方的手动事件提交成功，日志显示 0 匹配、denied，活动总览可查。 [实测页面](evidence/console-browser-20261215/browser/d08-emit.png) | 没有找到事件待审批列表及决定操作。单事件活动详情和系统指标还需与现有统计页面核实等价性。 |
| WD09 单次工具调用 | 任务详情有工具列表、审批、派发、对账和回执恢复组件。作者样例能区分待批和结果未知。 | 未见独立发起工具请求的操作。先核实是否仅限执行端，单次工具审批与事件审批分别验。 |
| WD10 定时运行与异常处置 | 任务计划列表能加载，任务计划具备创建、控制、重新授权、历史与异常处置接线。 | 订阅调度另有历史和异常处理接口。未见相应的历史查询、重试与丢弃操作。 |
| WD11 配置 Studio 与发布申请 | Studio 能进，发布列表读取成功，界面包含导入、比较、建议、审批、发布。 [实测页面](evidence/console-browser-20261215/browser/d-Studio.png) | 缺真实执行配置、评审角色及发布环境，未验证发布和回退。 |
| WD12 能力包、应用兼容、接管旧执行 | 上游浏览器测试的能力包分页、筛选、版本、证据、错误重试等 16 项通过。 | 未找到存量执行接管预览、确认和版本兼容性观测、接受入口。应用兼容预检和运行后接受不同。 |
| WD13 评测、晋级、部署和回滚 | 评测与晋级页能进。评测、套件、部署列表可读，有晋级与回滚申请、核验发布状态入口。 [实测页面](evidence/console-browser-20261215/browser/d-评测与晋级.png) | 是否仍需单独申请部署要先验受控发布替代路径。未做真实晋级或回滚。 |
| WD14 升级排空与恢复接单 | 升级状态、排空、处理可核验服务和恢复接单均有 API。 | 未查到 Console 对应操作。仅限受权运维，保留作者的未决请求阻断机制。 |
| WD15 镜像准入新增能力 | 现有能力包看板已验。 | 同一镜像 Task 与 Service 的自动准入、逐项报告及复验属于新增功能。 |
| WD16 运行对象与授权 | 运行证据可追到固定来源版本，浏览器探针通过。 | 通用对象的版本、下载、授权、留存和删除未见完整管理入口。先区分平台运维与 No.N1 的业务空间。 |
| WD17 知识来源与检索 | DiOS 有知识能力、查询和来源 API。 | 未见来源配置管理入口。检索业务已有 No.N1 页面，管理、检索和机器调用应分别核验。 |
| WD18 Worker、容量、消耗和审计 | Worker、调度健康、概览、容量能加载。预算树、消耗展示、诊断导出等通过上游浏览器测试。 [实测页面](evidence/console-browser-20261215/browser/d-任务与成果.png) | 消费账户配置和结算提交未见 Console 操作。已有结算结果展示可复用。调度指标机器采集不单独建页。 |

## 按后端声明核对页面

共 153 处声明。包含机器回调、认证变体和同一业务的多步请求，不能换算为页面覆盖率。仅将本次实际观察到的请求附上状态码。工具响应 200 后还要看业务终态。

“页面已请求”说明浏览器发出了请求。“模拟执行端”和“样例覆盖”按前述测试条件解读。“未见操作”表示已在当前页面和源码检索范围内检查，仍须依授权和场景判断是否需要新增入口。“待实测”包含有接线线索但缺相应数据的动作。等价路径、系统协议与职责不清的项目单列，未自动排除。

### WD01 应用接入与运行身份

核对位置包括 [ApplicationContracts](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/frontend/src/apps/console/components/ApplicationContracts.tsx)、[TaskRunsPage](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/frontend/src/apps/console/components/TaskRunsPage.tsx)。

| 操作与接口 | 后端实现 | 本轮观察 |
|---|---|---|
| `GET /api/os/runtime/contracts` | [contracts](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/application_contracts.py#L28) | 页面已请求 200 |
| `GET /api/os/runtime/applications` | [applications](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/application_contracts.py#L33) | 页面已请求 200 |
| `POST /api/os/runtime/applications/compatibility` | [check](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/application_contracts.py#L42) | 待实测 |
| `POST /api/os/runtime/identity/logout/{provider_id}` | [backchannel_logout](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/runtime_tasks.py#L117) | 系统／协议 |
| `GET /api/os/runtime/identity` | [identity](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/runtime_tasks.py#L204) | 页面已请求 200 |
| `GET /api/os/runtime/profiles` | [profiles](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/runtime_tasks.py#L210) | 页面已请求 200 |
| `GET /api/os/runtime/samples` | [samples](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/runtime_tasks.py#L284) | 页面已请求 200 |

### WD02 模型、MCP 与 Skill

核对位置包括 [ModelManager](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/frontend/src/apps/console/components/ModelManager.tsx)、[McpServersPage](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/frontend/src/apps/console/components/McpServersPage.tsx)、[SkillsPage](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/frontend/src/apps/console/components/SkillsPage.tsx)。

| 操作与接口 | 后端实现 | 本轮观察 |
|---|---|---|
| `GET /api/os/models` | [list_models](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/models.py#L12) | 页面已请求 200 |
| `POST /api/os/models` | [create_model](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/models.py#L18) | 页面已请求 201 |
| `GET /api/os/models/{model_id}` | [get_model](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/models.py#L32) | 核对等价操作 |
| `PUT /api/os/models/{model_id}` | [update_model](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/models.py#L40) | 待实测 |
| `DELETE /api/os/models/{model_id}` | [delete_model](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/models.py#L52) | 待实测 |
| `GET /api/os/mcp-registry/search` | [search_registry](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/mcp_registry.py#L118) | 待实测 |
| `GET /api/os/mcp-servers` | [list_mcp_servers](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/mcp_servers.py#L34) | 页面已请求 200 |
| `POST /api/os/mcp-servers` | [create_mcp_server](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/mcp_servers.py#L40) | 页面已请求 201 |
| `GET /api/os/mcp-servers/{server_id}` | [get_mcp_server](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/mcp_servers.py#L64) | 核对等价操作 |
| `PUT /api/os/mcp-servers/{server_id}` | [update_mcp_server](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/mcp_servers.py#L72) | 待实测 |
| `DELETE /api/os/mcp-servers/{server_id}` | [delete_mcp_server](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/mcp_servers.py#L96) | 待实测 |
| `GET /api/os/skills` | [list_skills](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/skills.py#L45) | 页面已请求 200 |
| `POST /api/os/skills` | [create_skill](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/skills.py#L51) | 页面已请求 201 |
| `GET /api/os/skills/registry` | [search_registry](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/skills.py#L65) | 页面已请求 200 |
| `POST /api/os/skills/import-git` | [import_from_git](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/skills.py#L78) | 待实测 |
| `GET /api/os/skills/{skill_id}` | [get_skill](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/skills.py#L121) | 核对等价操作 200 |
| `PUT /api/os/skills/{skill_id}` | [update_skill](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/skills.py#L129) | 待实测 |
| `DELETE /api/os/skills/{skill_id}` | [delete_skill](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/skills.py#L141) | 待实测 |

### WD03 执行主体和委派

核对位置包括 [DelegationEvidence](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/frontend/src/apps/console/components/DelegationEvidence.tsx)、[TaskRunsPage](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/frontend/src/apps/console/components/TaskRunsPage.tsx)。

| 操作与接口 | 后端实现 | 本轮观察 |
|---|---|---|
| `GET /api/os/runtime/principals/{id}` | [read](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/runtime_principals.py#L32) | 未见操作 |
| `PUT /api/os/runtime/principals/{id}/enabled` | [enabled](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/runtime_principals.py#L37) | 未见操作 |
| `POST /api/os/runtime/delegations` | [delegation_issue](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/runtime_tasks.py#L192) | 未见操作 |
| `GET /api/os/runtime/delegations/{reference}` | [delegation_show](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/runtime_tasks.py#L196) | 未见操作 |
| `POST /api/os/runtime/delegations/{reference}/revoke` | [delegation_revoke](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/runtime_tasks.py#L200) | 未见操作 |

### WD04 任务、成果与运行证据

核对位置包括 [TaskRunsPage](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/frontend/src/apps/console/components/TaskRunsPage.tsx)、[RunEvidencePanel](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/frontend/src/apps/console/components/RunEvidencePanel.tsx)。

| 操作与接口 | 后端实现 | 本轮观察 |
|---|---|---|
| `GET /api/os/runtime/runs` | [listing](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/runtime_tasks.py#L293) | 页面已请求 200 |
| `POST /api/os/runtime/runs` | [submit](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/runtime_tasks.py#L355) | 待实测 |
| `GET /api/os/runtime/runs/{run_id}` | [detail](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/runtime_tasks.py#L361) | 样例覆盖 |
| `GET /api/os/runtime/runs/{run_id}/evidence` | [evidence](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/runtime_tasks.py#L365) | 样例覆盖 |
| `POST /api/os/runtime/runs/{run_id}/cancel` | [cancel](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/runtime_tasks.py#L370) | 待实测 |
| `POST /api/os/runtime/runs/{run_id}/revoke` | [revoke](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/runtime_tasks.py#L377) | 待实测 |
| `GET /api/os/runtime/runs/{run_id}/artifacts/{artifact_id}/preview` | [preview](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/runtime_tasks.py#L384) | 待实测 |
| `GET /api/os/runtime/runs/{run_id}/artifacts/{artifact_id}/download` | [download](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/runtime_tasks.py#L397) | 待实测 |

### WD05 Agent 配置与服务

核对位置包括 [AgentList](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/frontend/src/apps/console/components/AgentList.tsx)、[ModelSelect](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/frontend/src/apps/console/components/ModelSelect.tsx)。

| 操作与接口 | 后端实现 | 本轮观察 |
|---|---|---|
| `GET /api/os/agents` | [list_agents](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/agents.py#L54) | 页面已请求 200 |
| `POST /api/os/agents` | [create_agent](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/agents.py#L69) | 页面已请求 201 |
| `GET /api/os/agents/{agent_id}` | [get_agent](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/agents.py#L104) | 核对等价操作 |
| `PUT /api/os/agents/{agent_id}` | [update_agent](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/agents.py#L116) | 页面已请求 200 |
| `DELETE /api/os/agents/{agent_id}` | [delete_agent](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/agents.py#L145) | 待实测 |

### WD06 托管执行及协议接入

核对位置包括 [TaskRunsPage](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/frontend/src/apps/console/components/TaskRunsPage.tsx)、[ApplicationContracts](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/frontend/src/apps/console/components/ApplicationContracts.tsx)。

| 操作与接口 | 后端实现 | 本轮观察 |
|---|---|---|
| `GET /api/os/a2a/runtime/recovery` | [managed_recovery_status](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/a2a.py#L32) | 未见操作 |
| `POST /api/os/a2a/runtime/reconcile` | [managed_recovery_tick](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/a2a.py#L38) | 未见操作 |
| `GET /api/os/a2a/.well-known/agent-card.json` | [platform_agent_card](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/a2a.py#L54) | 系统／协议 |
| `GET /api/os/a2a/agents/{agent_id}/.well-known/agent-card.json` | [agent_card](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/a2a.py#L59) | 系统／协议 |
| `POST /api/os/a2a/agents/{agent_id}` | [agent_jsonrpc](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/a2a.py#L81) | 系统／协议 |
| `GET /api/os/a2a/tasks` | [list_tasks](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/a2a.py#L155) | 未见操作 |
| `GET /api/os/a2a/tasks/{task_id}` | [get_task](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/a2a.py#L191) | 未见操作 |
| `GET /api/os/runtime/a2a/profiles/{profile_id}/.well-known/agent-card.json` | [card](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/runtime_a2a.py#L121) | 系统／协议 |
| `POST /api/os/runtime/a2a/profiles/{profile_id}` | [rpc](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/runtime_a2a.py#L128) | 系统／协议 |

### WD07 连接器与订阅

核对位置包括 [ConnectorsPage](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/frontend/src/apps/console/components/ConnectorsPage.tsx)、[SubscriptionEditor](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/frontend/src/apps/console/components/SubscriptionEditor.tsx)。

| 操作与接口 | 后端实现 | 本轮观察 |
|---|---|---|
| `GET /api/os/connectors` | [list_connectors](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/connectors.py#L34) | 页面已请求 200 |
| `GET /api/os/connectors/source-patterns` | [list_connector_source_patterns](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/connectors.py#L40) | 页面已请求 200 |
| `GET /api/os/connectors/types` | [list_connector_types](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/connectors.py#L60) | 页面已请求 200 |
| `POST /api/os/connectors` | [create_connector](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/connectors.py#L66) | 页面已请求 201 |
| `GET /api/os/connectors/{connector_id}` | [get_connector](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/connectors.py#L77) | 核对等价操作 200 |
| `PUT /api/os/connectors/{connector_id}` | [update_connector](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/connectors.py#L85) | 页面已请求 200 |
| `DELETE /api/os/connectors/{connector_id}` | [delete_connector](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/connectors.py#L106) | 未见操作 |
| `GET /api/os/subscriptions` | [list_all_subscriptions](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/subscriptions.py#L83) | 页面已请求 200 |
| `GET /api/os/agents/{agent_id}/subscriptions` | [list_subscriptions](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/subscriptions.py#L101) | 页面已请求 200 |
| `POST /api/os/agents/{agent_id}/subscriptions` | [create_subscription](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/subscriptions.py#L115) | 页面已请求 201 |
| `PUT /api/os/agents/{agent_id}/subscriptions/{sub_id}` | [update_subscription](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/subscriptions.py#L144) | 页面已请求 200 |
| `DELETE /api/os/agents/{agent_id}/subscriptions/{sub_id}` | [delete_subscription](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/subscriptions.py#L175) | 待实测 |

### WD08 事件与事件审批

核对位置包括 [EventLogList](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/frontend/src/apps/console/components/EventLogList.tsx)、[TopologyPage](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/frontend/src/apps/console/components/TopologyPage.tsx)。

| 操作与接口 | 后端实现 | 本轮观察 |
|---|---|---|
| `POST /api/os/events/webhook/{source}` | [receive_webhook](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/events.py#L49) | 系统／协议 |
| `GET /api/os/events/catalog` | [event_catalog](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/events.py#L101) | 页面已请求 200 |
| `POST /api/os/events/manual` | [trigger_manual_event](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/events.py#L127) | 页面已请求 200 |
| `GET /api/os/events` | [list_events](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/events.py#L171) | 页面已请求 200 |
| `GET /api/os/events/activity-gantt` | [get_activity_gantt](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/events.py#L216) | 页面已请求 200 |
| `GET /api/os/events/{event_id}/activity-overview` | [get_event_activity_overview](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/events.py#L314) | 待核职责 |
| `GET /api/os/events/approvals/pending` | [list_pending_approvals](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/events.py#L383) | 未见操作 |
| `POST /api/os/events/approvals/{approval_id}/decision` | [decide_event_approval](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/events.py#L393) | 未见操作 |
| `GET /api/os/events/{event_id}` | [get_event](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/events.py#L415) | 核对等价操作 200 |
| `POST /api/os/events/{event_id}/retry` | [retry_event_manually](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/events.py#L423) | 待实测 |
| `GET /api/os/events/system/metrics` | [get_metrics](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/events.py#L448) | 待核职责 |

### WD09 单次工具调用

核对位置包括 [ToolActions](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/frontend/src/apps/console/components/ToolActions.tsx)、[RunEvidencePanel](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/frontend/src/apps/console/components/RunEvidencePanel.tsx)。

| 操作与接口 | 后端实现 | 本轮观察 |
|---|---|---|
| `GET /api/os/runtime/runs/{run_id}/tools` | [tool_list](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/runtime_tasks.py#L431) | 待实测 |
| `POST /api/os/runtime/runs/{run_id}/tools` | [tool_request](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/runtime_tasks.py#L436) | 待核职责 |
| `GET /api/os/runtime/runs/{run_id}/tools/{invocation_id}` | [tool_detail](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/runtime_tasks.py#L441) | 核对等价操作 |
| `POST /api/os/runtime/runs/{run_id}/tools/{invocation_id}/approval` | [tool_approval](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/runtime_tasks.py#L446) | 待实测 |
| `POST /api/os/runtime/runs/{run_id}/tools/{invocation_id}/dispatch` | [tool_dispatch](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/runtime_tasks.py#L455) | 待实测 |
| `POST /api/os/runtime/runs/{run_id}/tools/{invocation_id}/reconcile` | [tool_reconcile](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/runtime_tasks.py#L460) | 待实测 |
| `POST /api/os/runtime/runs/{run_id}/tools/{invocation_id}/receipt-recover` | [tool_receipt_recover](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/runtime_tasks.py#L465) | 待实测 |

### WD10 定时运行与异常处置

核对位置包括 [RunSchedulesPanel](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/frontend/src/apps/console/components/RunSchedulesPanel.tsx)、[SchedulerHealthPanel](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/frontend/src/apps/console/components/SchedulerHealthPanel.tsx)。

| 操作与接口 | 后端实现 | 本轮观察 |
|---|---|---|
| `GET /api/os/runtime/run-schedules` | [listing](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/run_schedules.py#L56) | 页面已请求 200 |
| `POST /api/os/runtime/run-schedules` | [create](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/run_schedules.py#L68) | 待实测 |
| `POST /api/os/runtime/run-schedules/{identity}/control` | [control](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/run_schedules.py#L76) | 待实测 |
| `POST /api/os/runtime/run-schedules/{identity}/reauthorize` | [reauthorize](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/run_schedules.py#L83) | 待实测 |
| `GET /api/os/runtime/run-schedules/{identity}/occurrences` | [history](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/run_schedules.py#L88) | 待实测 |
| `POST /api/os/runtime/run-schedules/{identity}/occurrences/{item_id}/resolve` | [resolve](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/run_schedules.py#L98) | 待实测 |
| `GET /api/os/runtime/schedules` | [list_schedules](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/runtime_schedules.py#L28) | 未见操作 |
| `GET /api/os/runtime/schedules/{subscription_id}/occurrences` | [history](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/runtime_schedules.py#L33) | 未见操作 |
| `POST /api/os/runtime/schedules/occurrences/{occurrence_id}/resolve` | [resolve](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/runtime_schedules.py#L45) | 未见操作 |

### WD11 配置 Studio 与发布申请

核对位置包括 [ConfigurationStudio](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/frontend/src/apps/console/components/ConfigurationStudio.tsx)、[StudioReleasePanel](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/frontend/src/apps/console/components/StudioReleasePanel.tsx)。

| 操作与接口 | 后端实现 | 本轮观察 |
|---|---|---|
| `GET /api/os/runtime/studio/profiles/{profile_id}` | [source](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/configuration_studio.py#L42) | 待实测 |
| `POST /api/os/runtime/studio/compare` | [compare](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/configuration_studio.py#L47) | 待实测 |
| `POST /api/os/runtime/studio/suggestions` | [suggest](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/configuration_studio.py#L52) | 待实测 |
| `POST /api/os/runtime/studio/suggestions/{run_id}/review` | [proposal](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/configuration_studio.py#L59) | 待实测 |
| `GET /api/os/runtime/studio/releases` | [release_list](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/configuration_studio.py#L91) | 页面已请求 200 |
| `GET /api/os/runtime/studio/releases/{release_id}` | [release_detail](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/configuration_studio.py#L96) | 待实测 |
| `POST /api/os/runtime/studio/releases` | [release_request](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/configuration_studio.py#L101) | 待实测 |
| `GET /api/os/runtime/studio/releases/{release_id}/probe` | [release_probe](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/configuration_studio.py#L115) | 待实测 |
| `POST /api/os/runtime/studio/releases/{release_id}/approval` | [release_approval](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/configuration_studio.py#L120) | 待实测 |
| `POST /api/os/runtime/studio/releases/{release_id}/publish` | [release_publish](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/configuration_studio.py#L133) | 待实测 |

### WD12 能力包、应用兼容、接管旧执行

核对位置包括 [PackageCatalogPage](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/frontend/src/apps/console/components/PackageCatalogPage.tsx)、[ApplicationContracts](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/frontend/src/apps/console/components/ApplicationContracts.tsx)。

| 操作与接口 | 后端实现 | 本轮观察 |
|---|---|---|
| `GET /api/os/runtime/packages` | [packages](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/runtime_packages.py#L17) | 样例覆盖 |
| `GET /api/os/runtime/packages/{checksum}/releases` | [releases](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/runtime_packages.py#L36) | 样例覆盖 |
| `GET /api/os/runtime/packages/{checksum}` | [detail](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/runtime_packages.py#L40) | 样例覆盖 |
| `POST /api/os/runtime/adoptions/preview` | [preview](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/runtime_adoption.py#L40) | 未见操作 |
| `POST /api/os/runtime/adoptions` | [adopt](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/runtime_adoption.py#L45) | 未见操作 |
| `GET /api/os/runtime/revisions/{revision_ref}/compatibility` | [compatibility_detail](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/runtime_tasks.py#L249) | 待实测 |
| `POST /api/os/runtime/revisions/{revision_ref}/compatibility/observe` | [compatibility_observe](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/runtime_tasks.py#L254) | 未见操作 |
| `POST /api/os/runtime/revisions/{revision_ref}/compatibility/accept` | [compatibility_accept](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/runtime_tasks.py#L259) | 未见操作 |

### WD13 评测、晋级、部署和回滚

核对位置包括 [TechnicalReleases](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/frontend/src/apps/console/components/TechnicalReleases.tsx)、[DeploymentsPanel](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/frontend/src/apps/console/components/DeploymentsPanel.tsx)。

| 操作与接口 | 后端实现 | 本轮观察 |
|---|---|---|
| `GET /api/os/runtime/technical/records/{kind}` | [listing](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/technical_releases.py#L78) | 页面已请求 200 |
| `GET /api/os/runtime/technical/records/{kind}/{record_id}` | [detail](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/technical_releases.py#L88) | 待实测 |
| `PUT /api/os/runtime/technical/suites/{suite_id}` | [put_suite](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/technical_releases.py#L97) | 待实测 |
| `PUT /api/os/runtime/technical/environments/{environment_id}` | [put_environment](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/technical_releases.py#L104) | 待实测 |
| `PUT /api/os/runtime/technical/bindings/{deployment_id}` | [bind](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/technical_releases.py#L111) | 待实测 |
| `POST /api/os/runtime/technical/evaluations` | [evaluate](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/technical_releases.py#L118) | 待实测 |
| `POST /api/os/runtime/technical/evaluations/{evaluation_id}/reconcile` | [reconcile](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/technical_releases.py#L125) | 待实测 |
| `GET /api/os/runtime/technical/comparison` | [comparison](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/technical_releases.py#L130) | 待实测 |
| `POST /api/os/runtime/technical/promotions` | [promote](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/technical_releases.py#L139) | 待实测 |
| `POST /api/os/runtime/technical/promotions/{promotion_id}/approval` | [decide](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/technical_releases.py#L153) | 待实测 |
| `POST /api/os/runtime/technical/promotions/{promotion_id}/publish` | [publish](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/technical_releases.py#L166) | 待实测 |
| `GET /api/os/runtime/deployments` | [deployments](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/runtime_tasks.py#L264) | 页面已请求 200 |
| `GET /api/os/runtime/deployments/{deployment_id}` | [deployment_detail](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/runtime_tasks.py#L269) | 待实测 |
| `POST /api/os/runtime/deployments` | [deployment_request](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/runtime_tasks.py#L274) | 核对等价操作 |
| `POST /api/os/runtime/deployments/{deployment_id}/reconcile` | [deployment_reconcile](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/runtime_tasks.py#L280) | 待实测 |

### WD14 升级排空与恢复接单

核对位置包括 [DeploymentsPanel](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/frontend/src/apps/console/components/DeploymentsPanel.tsx)、[RuntimeOverviewPanel](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/frontend/src/apps/console/components/RuntimeOverviewPanel.tsx)。

| 操作与接口 | 后端实现 | 本轮观察 |
|---|---|---|
| `GET /api/os/upgrade/status` | [status](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/upgrade.py#L41) | 未见操作 |
| `POST /api/os/upgrade/drain` | [drain](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/upgrade.py#L46) | 未见操作 |
| `POST /api/os/upgrade/settle-services` | [settle_services](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/upgrade.py#L51) | 未见操作 |
| `POST /api/os/upgrade/resume` | [resume](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/upgrade.py#L61) | 未见操作 |

### WD15 镜像准入新增能力

核对位置包括 [PackageCatalogPage](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/frontend/src/apps/console/components/PackageCatalogPage.tsx)、[TechnicalReleases](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/frontend/src/apps/console/components/TechnicalReleases.tsx)。

新增需求，无同义接口声明。

### WD16 运行对象与授权

核对位置包括 [RunEvidencePanel](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/frontend/src/apps/console/components/RunEvidencePanel.tsx)、[TaskRunsPage](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/frontend/src/apps/console/components/TaskRunsPage.tsx)。

| 操作与接口 | 后端实现 | 本轮观察 |
|---|---|---|
| `GET /api/os/runtime/objects/{kind}/{object_id}/versions/{version}/lifecycle` | [object_lifecycle](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/runtime_objects.py#L74) | 待核职责 |
| `PUT /api/os/runtime/objects/{kind}/{object_id}/versions/{version}/retention` | [object_retention](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/runtime_objects.py#L81) | 未见操作 |
| `POST /api/os/runtime/objects/{kind}/{object_id}/versions/{version}/delete` | [object_delete](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/runtime_objects.py#L95) | 未见操作 |
| `POST /api/os/runtime/objects/files` | [publish_file](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/runtime_objects.py#L109) | 待核职责 |
| `GET /api/os/runtime/objects/{kind}/{object_id}/versions` | [object_versions](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/runtime_objects.py#L148) | 待核职责 |
| `GET /api/os/runtime/objects/{kind}/{object_id}/versions/{version}` | [object_version](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/runtime_objects.py#L154) | 待核职责 |
| `GET /api/os/runtime/objects/{kind}/{object_id}/versions/{version}/relations` | [object_relations](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/runtime_objects.py#L158) | 样例覆盖 |
| `GET /api/os/runtime/objects/{kind}/{object_id}/versions/{version}/download` | [object_download](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/runtime_objects.py#L171) | 待核职责 |
| `GET /api/os/runtime/objects/{kind}/{object_id}/versions/{version}/policy` | [object_policy](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/runtime_objects.py#L186) | 未见操作 |
| `PUT /api/os/runtime/objects/{kind}/{object_id}/versions/{version}/policy` | [object_policy_change](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/runtime_objects.py#L193) | 未见操作 |
| `POST /api/os/runtime/objects/relations` | [object_link](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/runtime_objects.py#L209) | 未见操作 |

### WD17 知识来源与检索

核对位置包括 [RegistryPage](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/frontend/src/apps/console/components/RegistryPage.tsx)、[TaskRunsPage](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/frontend/src/apps/console/components/TaskRunsPage.tsx)。

| 操作与接口 | 后端实现 | 本轮观察 |
|---|---|---|
| `GET /api/os/runtime/knowledge/capabilities` | [capabilities](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/runtime_knowledge.py#L26) | 待核职责 |
| `POST /api/os/runtime/knowledge/search` | [search](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/runtime_knowledge.py#L30) | 待核职责 |
| `GET /api/os/runtime/knowledge/sources/{source_id}` | [source](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/runtime_knowledge.py#L34) | 未见操作 |
| `PUT /api/os/runtime/knowledge/sources/{source_id}` | [change](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/runtime_knowledge.py#L38) | 未见操作 |

### WD18 Worker、容量、消耗和审计

核对位置包括 [WorkerStatusPanel](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/frontend/src/apps/console/components/WorkerStatusPanel.tsx)、[CapacityPanel](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/frontend/src/apps/console/components/CapacityPanel.tsx)、[RunDiagnostics](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/frontend/src/apps/console/components/RunDiagnostics.tsx)。

| 操作与接口 | 后端实现 | 本轮观察 |
|---|---|---|
| `GET /api/os/runtime/workers` | [workers](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/runtime_tasks.py#L288) | 页面已请求 200 |
| `GET /api/os/runtime/overview` | [overview](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/runtime_tasks.py#L297) | 页面已请求 200 |
| `GET /api/os/runtime/scheduler-health` | [scheduler_health](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/runtime_tasks.py#L302) | 页面已请求 200 |
| `GET /api/os/runtime/scheduler-metrics` | [scheduler_metrics](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/runtime_tasks.py#L323) | 系统／协议 |
| `GET /api/os/runtime/capacity` | [capacity_status](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/runtime_tasks.py#L341) | 页面已请求 200 |
| `PUT /api/os/runtime/capacity` | [capacity_update](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/runtime_tasks.py#L348) | 待实测 |
| `GET /api/os/runtime/runs/{run_id}/diagnostic-export` | [diagnostic_export](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/runtime_tasks.py#L388) | 样例覆盖 |
| `GET /api/os/runtime/consumption` | [status](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/runtime_consumption.py#L18) | 待核职责 |
| `PUT /api/os/runtime/consumption/accounts` | [account](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/runtime_consumption.py#L22) | 未见操作 |
| `POST /api/os/runtime/consumption/settlements` | [settle](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/backend/app/api/os/runtime_consumption.py#L26) | 未见操作 |
