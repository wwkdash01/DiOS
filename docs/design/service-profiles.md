# DS · 托管 Service 的受控资源装配

2026-12-15，待评审。执行模块起草，独立安全与运维评审待认领。基线 `664d77c`，关联 #33、#34 和双模式镜像资源约束，增量归属待确认。沿用 [ADR 0014 提案](../adr/0014-managed-service-turn-identity.md)、[单轮授权](service-runs.md)、[工具网关](service-tool-gateway.md)。尚无人工接受记录。

## 目标与边界

[旧工作区同步](../../backend/app/services/agent_runtime.py)会读取模型集合和挂载共享资源。受控 Service 应仅得到一个已核准的模型、对应 Secret、所选 Skill 和按轮授权的工具。Task 和没有绑定此部署清单的旧客户端继续使用原入口。AG-UI 调用必须有绑定，缺少时拒绝，不能借用旧路径。运维维护配置和凭据，应用只选择获准的目标与轮次。模型只能提交工具名及业务参数。

## 配置契约

`DIOS_SERVICE_PROFILES_FILE` 为受信的绝对路径 JSON。下例为结构说明，摘要占位需替换。读取模型与 Skill 指令时逐一核对 SHA-256，拒绝非普通文件和符号链接。配置摘要涵盖路径、内容摘要、凭据引用、版本和 profile_id。部署文件和目录必须由运维保护，后端到 Docker 主机的绝对路径须一致。

```json
{
  "version": 1,
  "agents": {
    "demo-front": {
      "profile_id": "front-service",
      "config": {"path": "/srv/release/agent.json", "sha256": "<64 lowercase hex>"},
      "skills": {"check": {"path": "/srv/release/check/SKILL.md", "sha256": "<64 lowercase hex>"}},
      "secret": {"ref": "model/demo", "version": "v1"}
    }
  }
}
```

`agent.json` 可采用以下形式。无工具时省略 tool_gateway，tools 为空数组。无 Skill 时 skills 为空数组，清单中对应映射为空对象。

```json
{
  "provider": "openai",
  "model": "demo",
  "base_url": "http://model:8080/v1",
  "skills": ["check"],
  "tools": ["lookup"],
  "tool_gateway": "http://gateway:8000/v1/service-tools/mcp"
}
```

- [Schema 和校验器](../../backend/app/services/service_profiles.py) 限制 provider 为 openai 或 anthropic，模型名 1–128 字符，HTTP(S) 地址无内嵌凭据、查询串或片段。内部合成网络用 HTTP。其他部署须保护传输、限定可达目标并审查代理出口。
- 工具最多 64 个，tool_limit 可设 1–64。名称按镜像约束，每个最多 64 字符且不重复。禁止 load_skill、dios_task_submit、dios_task_get 和 dios_task_list。工具名还要经过网关的目录、版本、主体、资源及调用状态核验。无匹配授权一律拒绝。
- Skill 最多 16 个，名称为至多 64 字符的小写字母和数字段，段间单个连字符。仅挂载对应 SKILL.md，每个最多 65536 字节，UTF-8，YAML 前置信息的 name 一致且 description 非空。配置列表与清单逐一匹配，禁止多挂目录。
- Agent 的 mode 为 service，model、skills 与清单相符，env、mcp_server_ids 和 mcp_config_path 为空。镜像仅从挂载文件取配置。部署需设置 DIOS_DIAGENT_SERVICE_IMAGE 为本地完整 sha256 镜像 ID、DIOS_MANAGED_RUNTIME_USER 为非零用户（模板使用 10001:10001）、DIOS_DOCKER_NETWORK 为指定受控网络。禁止 host、bridge、none、default 和借用其他容器网络。
- DIOS_RUNTIME_SECRETS_FILE 沿用 [FileSecretMounts](../../backend/app/runtime/secret_provider.py) 的文件目录格式及固定版本校验，scope 对应 DIOS_RUNTIME_SCOPE，profiles 包含 profile_id。仅以只读方式挂到 /run/secrets/model_key。模型 URL 与凭据的配对属于受信配置审批范围。挂载目标必须可被容器非 root 用户读取。验证时使用 [configure](../../integrations/dual-mode/service/check.py) 临时生成的目录，不存储真实凭据。

## 生命周期、失败与回退

```mermaid
sequenceDiagram
    participant A as 准入
    participant R as agent_runtime
    participant D as DockerAdapter
    participant G as 网关
    A->>A: 校验 Agent 与清单，绑定主体及配置摘要
    A->>R: call_id 和已准入配置摘要
    R->>R: 原生锁内复查版本和 Secret，生成只读 LaunchSpec
    R->>D: 新建或复核镜像及运行指纹
    D-->>R: 实例和端点
    R-->>A: 健康状态
    G->>A: 按轮次令牌复查活动调用、配置及工具名
```

受控实例使用 `python -m dual_agent service`。沿用原生镜像、网络、内存、非特权用户和只读根设置。替换共享挂载，仅保留配置、指令文件和模型 Secret，删除旧宿主别名。环境附加非敏感部署摘要，参与 LaunchSpec 指纹。重用运行中实例通过原有 DockerAdapter.start 的已有对象分支复核指纹，不会隐式重启已退出对象。版本冲突时拒绝复用。已有实例单次健康探测失败时拒绝本轮，保留其他会话。新建实例失败沿用原有处置流程。

没有新增数据库列，单轮策略指纹同时绑定部署摘要。换版前按[升级流程](managed-upgrade-10-30.md)排空并备份。新旧摘要不兼容时先核对在途请求，安全回收旧实例，再切换到批准版本。回退同时恢复镜像、只读资源、策略和 Secret 版本；迁移期间禁止撤掉清单后再从旧入口启动同一受控 Agent。运行中撤权由网关和单轮策略实施，已发出的工具请求须另行核实。

## 评审与证据

[原生验证](../../integrations/dual-mode/service/)记录 Desktop 下两轮复用和只读挂载。[测试](../../backend/tests/test_service_profiles.py)覆盖模板边界、资源漂移、越权组合与失效凭据。旧运行、恢复和排空回归仍有 1 项基线日志计数失败，见[复现记录](review-service-runs.md)。本次另发现流关闭时直接取消轮询读事务可能导致 SQLite 锁等待，已改为通知轮询退出并等待读事务自然释放。

受信宿主文件在校验与绑定间仍有替换窗口，必须使用受保护的不可变发布目录。传统有网 Docker 配置不提供严格禁网保证，出口控制和容量须按部署实测。安全责任人需复核发布目录、模型与凭据对应、镜像和网络；运维负责人需复核 Linux 部署、排空与回退；应用和镜像负责人需核准实际工具及终态。当前只提供工程验证，发布接受待签核。
