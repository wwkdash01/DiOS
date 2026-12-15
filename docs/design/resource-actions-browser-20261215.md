# Console · 令牌退出与资源操作复验

2026-12-15，前端与 783067e 一致并叠加 [AccessGate](../../frontend/src/components/AccessGate.tsx) 改动。补充[执行目录与资源登记](profile-catalog-browser-20261215.md)的登录切换、编辑、检索及导入。Chrome 158.0.8127.91、Playwright、Python 3.12、Node 26、临时 SQLite 和生产前端构建。[10 项浏览器检查](evidence/resource-actions-20261215/browser.json)通过，页面异常为空。操作身份与来源均为合成测试数据。

## 身份切换

- 用主体 a 的 Access Token 登录，核对配置身份并刷新。在 390 × 844 视口将顶部导航横向滚至[退出登录](evidence/resource-actions-20261215/mobile.png)，点击后回到[空登录表单](evidence/resource-actions-20261215/signed-out.png)。原页面卸载，当前标签页的令牌与输入框清空。原标签页重新登录主体 b，看不到 a 的身份和模型管理入口。退出只移除当前页面会话，不会在服务端吊销令牌或退出其他标签页。
- 夹具停用 a 后，原令牌重试被拒，页面无会话凭据。同一页继续登录运维操作员，核对资源后退出。显式令牌模式未请求 OAuth 登出。提交登录期间按钮禁用。
- 匿名模式与企业登录用浏览器路由模拟。匿名模式不展示退出操作。企业登录保留代理身份、原 POST 退出和 CSRF 头，测试代理回复 204 后显示企业登录入口。本次未连接企业身份提供方。先前独立网关验证见[原始记录](evidence/console-browser-entry-20261124.json)。

## 资源处理

1. 点击模型卡片编辑实际模型名，保存后刷新并核对[卡片](evidence/resource-actions-20261215/model.png)。
2. 从能力注册表检索 MCP，先验证空结果，再通过原检索代理读取[本机合成 Registry](evidence/resource-actions-20261215/registry.png)。从匹配项注册，打开编辑，修改地址并刷新确认[结果](evidence/resource-actions-20261215/mcp.png)。
3. 从 Skills 目录检索无匹配项和已有名称。运维在 Git 地址框提交一次性本机仓库，后端实际浅克隆并校验 SKILL.md，返回 201。在页面修改说明，刷新后核对[登记内容](evidence/resource-actions-20261215/skill.png)。重复提交完全相同来源，出现 409，刷新后仍仅一条，编辑保留。独立核对工作区文件。主体 b 用浏览器上下文直接请求同一导入接口，返回 401。三种资源编辑各收到一次 PUT 200。
4. 未访问外部 Registry、远程 Git、模型或 MCP 服务。未测试同名异源替换、运行中资源热更新或跨实例吊销。编辑只验证登记值。原有删除与绑定验证另见前次报告。

## 复现

在独立副本中使用新建的私有临时目录作为父目录。CASE_DIR 必须指向其下尚不存在的子目录。使用未占用的回环端口。脚本为本机合成 Git 源初始化独立裸仓库并载入单文件夹具，只允许 file 协议。服务端仅接受此来源的导入，MCP Registry 指向同一回环服务。测试不需要预配置外部账号或远程地址。

```sh
python -m pip install -r backend/requirements.txt ./sdk/python
(cd frontend && npm ci && npm run build && ./node_modules/.bin/eslint src/components/AccessGate.tsx)
npm install --no-save --package-lock=false playwright@1.62.1
python scripts/serve_resource_actions.py --root "$CASE_DIR" --dist frontend/dist --port 13479
```

待 ready 文件出现，再在另一终端用同一目录运行

```sh
BROWSER_CHANNEL=chrome node scripts/probe_resource_actions.mjs "$CASE_DIR" 13479
(cd docs/design/evidence/resource-actions-20261215 && shasum -a 256 -c sha256.txt)
```

初次探针未展开配置详情，定位到隐藏身份字段。展开后可见。模拟企业会话时最初只替换身份接口，后续请求因无代理身份而返回 401。改为仅给同源回环 API 模拟代理注入，再从空目录复跑。服务停止时清理临时凭据，销毁测试目录前只归档脱敏日志及截图。[前端构建](evidence/resource-actions-20261215/web-build.log)通过，Vite 仍提示较大的脚本块。AccessGate 文件 ESLint 无错误。
