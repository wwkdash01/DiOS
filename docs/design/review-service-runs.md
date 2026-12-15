# 评审记录 · 托管 Service v1

待评审，2026-12-15。执行模块草案，架构、安全、测试、交付与应用负责人待认领。工作起点 `bd9a4ed`，复验时工作树基线 `d47b7df` 加同批 Service 模块。关联 [设计](service-runs.md)、[ADR 提案](../adr/0014-managed-service-turn-identity.md)、[网关](service-tool-gateway.md)。下列工程检查不代替人工接受。

## 工程检查

环境为 macOS arm64、Python 3.12、独立 SQLite、本机原生锁，使用临时密钥、模拟用户和模型。未连接外部身份系统。后端测试依赖参见 [requirements.txt](../../backend/requirements.txt)。在仓库 backend 目录执行下列命令。

```sh
python -m unittest tests.test_service_runs tests.test_service_tool_gateway -v
python -m unittest tests.test_managed_runtime tests.test_managed_service_recovery tests.test_managed_upgrade
```

- [新增 22 项通过](evidence/service-runs/test.txt)，其中 [15 项路由及主体测试](../../backend/tests/test_service_runs.py) 使用内存镜像替身。涵盖签名和对象绑定、过期、重放、并发重复、越权停止、权限变化、失效和实例替换、停止后的新轮、断流、空闲和整轮时限、帧序、令牌反射、完整回执及排空。另 7 项见[网关测试](../../backend/tests/test_service_tool_gateway.py)。
- 旧回归 54/55。唯一失败为 [test_unhealthy_service_is_stopped_and_logs_retained](../../backend/tests/test_managed_runtime.py#L261)，期望 1 项，实得 2 项。对 `git archive bd9a4ed backend` 单独执行该用例同样失败。观察到目录有一个摘要文件和 `.dios-maintenance.lock`，源于[维护锁](../../backend/app/runtime/storage_lease.py)。未调整断言或删除锁。恢复回执、升级排空测试均通过。
- [独立 HTTP 实测](evidence/service-runs/events.jsonl) 使用真实双模式 Service 镜像、隔离 Uvicorn、受控模型、预启动实例和固定地址适配器。应用从两条合成线程各发三次并行配对请求，再分别验证模型报错、等待中跨人停止、本人停止、同时执行独立请求及停止后再发请求。记录中的 events 每项依次为事件类型、代码、客户端自请求起的毫秒数。未保存消息、令牌或签名。单次测量不代表容量。
- 10 次调用仅有一个实例标识，8 次成功，1 次收到模型错误，9 次有完整转发帧摘要。另 1 次停止收到 RUN_ERROR，调用为 unknown。跨人停止 404，本人停止 202。停止没有中断另一条流，后续请求成功。确认了受管准入、健康检查、实际 HTTP、SQLite 和流释放。预启动适配器固定实例身份，此处没有验证原生调度启动、真实观察到的实例轮换、镜像端模型中止或工具副作用。
- 复测 HTTP 时在隔离库注册 service Agent，按设计设置两名用户与空工具映射，签发有效期 60 秒的断言。用 [双模式输入](../../examples/runtime/dual-mode/service.json) 补充 protocolVersion 1.0，每轮替换唯一 ID。模型端提供正常、报错和等待三种行为。并发发起两条请求，在等待轮次启动后约 500 毫秒发两个主体的停止请求，核对表状态和剩余流。完整消息历史与浏览器重连由业务应用另验。

## 风险和处理

| 问题 | 责任域 | 条件与阻断 |
| --- | --- | --- |
| 登录映射、签名轮换、密钥托管、受信镜像和凭据隔离 | 身份与安全 | 高风险，独立审查前禁止发布接受 |
| 实际工具端撤权、计数与取消竞态 | 网关、镜像、应用 | 当前 HTTP 样本未开工具，跨系统实测另验 |
| 模型首 Token、容器执行开始、浏览器首段和历史回放 | 应用与镜像 | 客户端收到首帧不等同这些指标，业务验收待补 |
| Linux 原生部署、旧回归失败、代理超时、慢客户端及日志保留 | 运维与测试 | 固定组合复跑、容量与故障恢复待验 |
| 长期未知调用和部分正文丢失 | 执行与应用 | 禁止自动重发，核对业务事实并按原排空规则处理 |

## 决议与后续

本地结果供接口联调和评审。跨团队验收、独立安全审查、责任人签字及 G3 发布均未完成。信任配置、代理、镜像、数据库和授权模型变更触发复验。
