# Console · 执行主体、受控委派与任务成果

2026-12-15 工程复测。沿用 [主体接口](../../backend/app/api/os/runtime_principals.py)、[委派校验](../../backend/app/services/delegation_access.py)、[原生任务接口](../../backend/app/api/os/runtime_tasks.py)及现有授权目录。未新增根授权、角色、目录列表或凭据。独立安全评审与发布决定待确认。

## 操作与权限

受控主体从「任务与成果」首页展开[执行主体与受控委派](../../frontend/src/apps/console/components/AuthorityPanel.tsx)。按 ID 查询目标。仅主体管理请求将当前登录的显式令牌作为 Bearer 发送。启动令牌、Cookie 均不授予此项管理权。读取成功后，服务端在不可缓存的响应头 `DiOS-Principal-Actions` 标明该目标允许的操作，正文保持原有字段。缺头或无写权限时只读。启停经确认后带上作用域、签发方、版本和幂等键，服务端在事务内再次检查权限。启用不恢复旧授权。

委派签发配置来自 identity 返回的 delegation.issue 动作。指定已有上级引用、接收执行者、到期时间和完整权限项，按服务端登记值填写。查询或撤销使用已签发的引用，请保存该引用供日后查找。页面根据配置动作提供入口，精确到引用的签发人、配置授权和版本由服务端核验。仅支持普通派生委派，未开放根签发和父任务交接管理。任务提交带当前目录提供的执行配置指纹。定时任务仍走原接口。

| 合成身份与操作 | [浏览器记录](evidence/authority-20261215/browser.json) |
|---|---|
| b 管理 a | 无动作头模拟旧服务时默认只读。授权后[停用](evidence/authority-20261215/disabled.png)，a 读取身份 401。再启用后修订号递增两次。旧修订请求 409 且记录不变 |
| c [只读](evidence/authority-20261215/read-only.png) | 越权写入 403 且无更改。查询其他目标拒绝并清除旧投影。读取 a 的任务和下载均 404 |
| b 签发给 service:a | 未授予的资源版本 403。按 review 的执行、接收成果两项权限签发 201。刷新并按引用[找回](evidence/authority-20261215/delegated.png)。非签发人查询 404。旧版撤销 409，委派仍有效 |
| a 执行 | 旧配置指纹 409，无新任务。携带有效引用提交 202，查看会话与[成果对象](evidence/authority-20261215/evidence.png)，[预览](evidence/authority-20261215/result.png)及下载，原文件 SHA-256 与记录相符。b [撤销委派](evidence/authority-20261215/revoked.png)后 a 再提交 409，无新增任务 |
| a 两次独立运行 | [请求取消](evidence/authority-20261215/cancel-request.png)时进程仍在运行，退出后为 [cancelled](evidence/authority-20261215/cancel-final.png)。另一次[撤销工作授权](evidence/authority-20261215/revoke-request.png)后进程退出，最终为 [failed / AUTH_REVOKED](evidence/authority-20261215/revoke-final.png)。两者均未产生成果 |

## 复跑

独立回环测试，使用本地 Docker、Python 3.12、Chrome、Playwright 1.62.1 与现有 PrincipalTests。预先装载[测试固定的 OPA 镜像](../../backend/tests/test_runtime_opa_integration.py)及含 dios-sdk 的可信 Python 镜像 `TEMPLATE`。本次使用与[受控工具联测](../../integrations/dual-mode/README.md)相同的镜像 ID，覆盖命令为合成 SDK 程序，通过真实 Worker、DockerRuntimeAdapter 和 OPA 执行。任务容器 network=none，不挂载凭据或 socket。没有调用模型、工具或外部身份系统。测试服务绑定回环端口，主机环境须允许运行本机容器并共享临时目录，禁止指向远程 Docker。

```sh
python -m pip install -r backend/requirements.txt ./sdk/python
(cd backend && PYTHONPATH=.:tests python -m unittest test_principal_lifecycle_api test_runtime_principals -v)
(cd frontend && npm ci && npm run build)
npm install --no-save --package-lock=false playwright@1.62.1
CASE_DIR="$(mktemp -d)/case"
python scripts/serve_authority_fixture.py --root "$CASE_DIR" --dist frontend/dist --image "$TEMPLATE" --port 13492
```

[测试服务](../../scripts/serve_authority_fixture.py)就绪后在新终端使用相同 CASE_DIR 运行[探针](../../scripts/probe_authority_browser.mjs)。每次均使用新目录，测试后停止服务并清理临时数据。只归档截图和 browser.json，禁止归档身份文件。

```sh
BROWSER_CHANNEL=chrome node scripts/probe_authority_browser.mjs "$CASE_DIR" 13492
(cd docs/design/evidence/authority-20261215 && shasum -a 256 -c sha256.txt)
```

[后端 16 项](evidence/authority-20261215/backend.log)通过，保留依赖弃用提示并移除绝对路径。[构建](evidence/authority-20261215/web-build.log)通过，有代码块大小提示。改动前端文件 ESLint 无错误或警告。浏览器 11 项检查通过，无页面异常。探针用请求客户端交叉核验拒绝、读回与下载内容，另在 390 × 844 英语视口检查管理面板宽度。
