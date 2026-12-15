# 受控任务的模型、Skill 与工具装配复核

2026-12-15。复用[双模式任务联测](../README.md)的合成 review 配置，核对装配前的授权范围、只读挂载及资源漂移。[复核脚本](check.py)在可信进程中执行，未接入 Worker 热路径，未改变通用 Profile、策略或接口。

## 复跑

按上级目录的说明安装 DiOS 和 No.N1 依赖。第一条命令不需要 Docker。第二条另要求已在本机装载可信 Python 镜像 `TEMPLATE`，Docker 可读取本地临时目录。镜像 ID、配置摘要、拒绝码和挂载观测写入标准输出。临时工作区路径参与 Profile 指纹，每次执行可以不同。

```sh
cd integrations/dual-mode/resources
python check.py
python check.py --image "$TEMPLATE"
sha256sum -c sha256.txt
```

[Docker Desktop arm64 记录](desktop-arm64-20261215.json)与无容器执行得到相同的 17 项拒绝。脚本先校验原始装配，再逐项改变合成资源，恢复后重新校验原始装配。模型目标为内部合成端点 `http://fixture:8080/v1`，MCP 登记使用回环地址。脚本不连接这些端点。

| 责任边界 | 验证结果 |
|---|---|
| [Console 目录](../../../backend/app/services/task_console.py) | 可写 bind 被拒绝。Docker 探针以 UID 10001 在 network=none、只读根、无客户端代理注入的容器内读取挂载，agent.json、check/SKILL.md、模型凭据均不能以追加方式打开。Docker 检查结果中三处挂载 RW 均为 false |
| [LaunchSpec](../../../backend/app/runtime/adapter.py) 与本脚本 | 固定路径替换模型名、地址、工具列表、Skill 列表或指令文件，原 LaunchSpec 指纹均不变。脚本额外比较受信的配置与指令文件 SHA-256，并拒绝额外 Skill 目录和符号链接。扩大通道别名会改变 Profile 指纹 |
| [工具登记](../../../backend/app/runtime/tool_catalog.py) 与 [E2AG](../../../backend/app/services/e2ag.py) | 未登记候选或已停用工具不可用。替换 MCP 端点且未重新固定版本被登记层拒绝。更新版本但未重新授权时，装配复核调用原有权限判定并拒绝。没有从候选发现自动授予调用权 |
| [凭据](../../../backend/app/runtime/secret_provider.py) | 固定 model/demo 的 v1 和挂载目标，替换凭据字节或引用其他配置都被拒绝。公开记录不含凭据值或其摘要 |
| [原生严格隔离](../../../backend/app/runtime/execution_isolation.py) | 配置内部模型网络时返回 EXECUTION_ISOLATION_CONFLICT。仅把网络改为 none 时，模板使用的 /opt/dios 配置和 Skill 目标仍触发 EXECUTION_ISOLATION_MOUNT_DENIED |

## 限制

本次 Docker 探针单独用读取和写入检查命令验证挂载，不调用 Worker，不挂载工具通道或 Docker socket。原生严格隔离还限定工作区与通道、凭据的挂载目标，单独的禁网探针无法证明模板能在该策略下运行。实际 Worker、模型替身、审批及回执见上级联测，其模型使用隔离内部网络。

只读绑定不能阻止宿主侧替换资源。脚本中的可信配置与 Skill 摘要只适用于这份固定样例。独立检查与容器启动之间仍存在文件替换窗口，部署时应使用受保护、不可变的发布目录并独立核准摘要和工具授权。未验证真实模型、代理出口、远程 MCP、Service 运行或在线策略更新。
