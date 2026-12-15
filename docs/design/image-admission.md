# 双模式镜像独立验收

提议，2026-12-15。关联 [ADR 0015](../adr/0015-dual-mode-image-admission.md)、[接入手册](../../integrations/image-admission/README.md)、[评审与实测](review-image-admission.md)。

## 边界与数据

平台运维预先核对离线导入、来源、依赖与构建摘要，在受信配置登记候选。HTTP 只允许选择已登记 ID。控制面不拉取、不启动候选，不接受任意镜像名、命令、挂载源、工具地址、脚本或自报结论。验收机按固定模板合约启动两个模式，候选内部不依赖特定 SDK。其他命令、输入映射或挂载布局尚需独立适配。演练配置使用合成模型和能力，不能证明生产配置已正确装配。

- 以 scope 和候选 ID 为索引，绑定 profile ID、执行版本、启动规格指纹及 Docker image ID。首次排队通过事务内的 `load_profile` 比对不可变版本。在原技术发布账本追加 `image_guard` 和 `image_admission`，不改冻结表、校验和或数据库迁移。前者以 profile 为键，后者按版本保存变更、领取与原始签名。通用技术记录读接口拒绝这两类内部文档。
- `available → queued → running → reported`。领取生成 256 位随机挑战和 1800 秒期限。机器凭据仅用于领取与回交。ES256 签名覆盖完整原任务、时段、平台、实测镜像及 16 项观测。只承认配置中的 P-256 公钥、当前任务和断言摘要。过期、错批、跨镜像、跨版本、跨 scope、任意附加字段均不授予通过。相同签名重复回交可重读当前回执。
- 查询和授权时重新验签，`reported` 对外转换为 `passed`、`failed` 或 `inconclusive`。缺项拒收。无法观测时保留该行、空事实和原因，阻止准入。失败优先于证据不足。超过有效期、失效签名或超时未交回均显示证据不足。可整组重跑，用新挑战，禁止拼接旧证据。只有当前通过项可撤销为 `revoked`。历史查询也按当前信任和时效解释。
- 受控 profile 发布与最终激活共用 [Deployments._authorize](../../backend/app/runtime/deployments.py)。精确版本缺少当前有效通过记录会得到 `IMAGE_ADMISSION_REQUIRED`。预先登记的目标在首次排队前也不能发布。排队后删除文件或候选均不能解除约束。无解除 API，解除需另行设计带权限及审计的操作。旧未纳管 profile 保留既有校验。包锁、E2AG、技术评测、环境晋级、人工审批、部署探针和排空独立有效。撤销阻止后续切换，现有实例处置沿原运维流程。此处不控制手工启动的容器或独立管理的常驻实例。

## 契约

所有路径相对 `/api/os/runtime`，沿用 RuntimeRoute、no-store 及 `{"detail":"错误码"}`。运维使用现有控制台令牌。机器使用独立 Bearer。普通主体只有按权限过滤的获准列表。

| 接口 | 授权和行为 |
| --- | --- |
| GET /image-admissions | 运维按 ID 升序分页。after 不含当前 ID，limit 默认 30、范围 1–50，返回 items 和 next_after |
| GET /image-admissions/{id} | 运维读取当前详情，version 可选查询历史 |
| POST /image-admissions/{id}/start、retry、revoke | 运维提交 expected_version 与 idempotency_key。首次为 0，响应详情。排空期间拒绝开始、重测和领取 |
| POST /image-admissions/runner/claim | 机器领取一个 job，暂无任务返回 null |
| POST /image-admissions/runner/{id}/report | 机器提交 signed，返回 version 与 state |
| GET /approved-images | 仅返回有 run.read 的当前有效通过项，分页同上，activation 固定为 separate_approval_required |

详情含 id、profile_id、revision_ref、image、profile_digest、version、state、reason、started_at、finished_at、platform、report_digest、retryable、cases。时间为 Unix 秒。完成前可为空，完成后每项含 id、expected、state、reason、evidence。获准列表省略原始观测、原因、签名、挑战和调用数据。401 凭据错误，403 普通主体无运维权限，404 不存在，409 版本冲突、排空或不允许的操作，422 任务绑定、签名或载荷无效。配置损坏时暂停新授权。

## 断言与反例

[断言表](../../backend/app/runtime/image_admission/contract.py) 对事实执行严格类型和值比较。套件名 dual-mode-v2。旧 v1 已废弃，旧签名和旧断言摘要均不提供有效准入。修改测试语义须递增套件版本，验证器和验收机一起发布。

| 条目 | 观测 |
| --- | --- |
| C01 | 两份已选 Skill 描述进入系统指令后，受控模型分别返回不同标记 |
| C02-1、C02-2 | 两类模型端点分别核对模型、临时凭据、流式请求和实发工具次数 |
| C03 | 已授权调用参数与回执一致，未选工具不出现在模型目录，诱导越权时工具端零派发 |
| C04、C05 | 原生任务须读取指定 Skill 正文，空配置两个模式均可用且无广告工具 |
| T01 | 独立批准后检查会话、尝试、工具请求与回执、退出记录、产物和证据引用 |
| T02 | 调用[原生接续探针](../../integrations/dual-mode/handoff/probe.py)，两次独立会话、同轮回复一次、查询一次、最终答案一致 |
| T03 | 原生 Worker 在 60 秒工具时限内未拿到结果，须保留 result_unknown 和绑定本次会话的部分回执。110 秒延迟负载完成后复查同一调用、派发次数和交付状态，仍待对账。Desktop 只诊断 dispatch，缺少 Worker 证据时不授予准入 |
| T04 | 非法恢复历史产生错误并非零退出，无结果帧 |
| S01、S02、S03 | 8000 端口健康，首轮增量早于模型完成，换进程携带实际历史，第二轮同时核对工具事件、实发参数、27 箱回执和最终答案。零调用猜对、调用后回答 99 均失败 |
| S04、S05、S06 | 断流后模型端观察到断连，并发轮及下一轮成功。非法输入未触达模型，流内异常只有一个错误终态且可继续 |

### T03 判定与证据

依据 [ec93881b 的工具授权设计](https://github.com/HQIT/DiOS/blob/ec93881b8f556b5124d97acbcb02df5dac65380e/docs/design/tool-authorization-34.md#L47-L51) 及 [派发和超时处理](../../backend/app/runtime/tool_invocations.py)。原生派发写入 60 秒观测期限，单次工具调用有 60 秒外层限时。到期表示结果不明，仍需对账，不能推断上游已经停止。正常调用验证见 T01，人工接续见 T02。

1. 使用同一 Worker 的受控工具请求。检查调用次数、审批后派发、会话、尝试、参数摘要和部分回执绑定，核对结果未知、进程非零退出、无成功 Run 和无结果产物。
2. 工具自接收请求起延迟 110 秒完成。每 10 秒只发送 SSE 注释，隔离 HTTP 读空闲。记录从工具接收到 Worker 返回及核查退出的 elapsed_ms，与工具完成时的 late_ms。验收观测窗口下限 58 秒允许跨端起算差异，上限早于负载完成。该窗口包含 Worker 清理耗时，不修改平台 60 秒调度上限。
3. 工具完成后重新读取同一调用，使用同一 invocation ID 走原 dispatch 的幂等查询分支。再次核对 result_unknown、require_settled 仍报 TOOL_RECONCILIATION_REQUIRED、无新增尝试、无结果产物或成功交付。最后读取工具端总数，要求晚到前后均只有一次调用，账本仅有一次派发。若出现补报成功、第二次调用、交付或缺项则不准入。
4. 该结果仅对该次受控观测有效。其他恢复状态、缺少真实 Worker 或缺失绑定凭证均不能凭超时本身通过。

## 恢复和审计

备份运行库、受信清单、公钥与验收器版本。升级先排空，等待已领取任务交回，保留原始证据。新程序启动前按原流程完成技术账本迁移。回退到不识别约束的旧构建前必须冻结受控部署入口。恢复后按当前时钟、密钥、版本及有效期复核。关注排队时长、失效、签名拒绝、工具结果未知、Docker 资源遗留与空间。任务丢失后等待租期届满再整组重跑，先核查外部效果，禁止重试不明写入。停机清理仅限验收机本轮资源。
