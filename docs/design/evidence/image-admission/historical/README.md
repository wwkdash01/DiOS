# 已废弃的 dual-mode-v1 探针结果

仅保留历史事实。此批采用的判定已废弃，不能提交、换算或补录为 dual-mode-v2 证据。按作者工具授权设计复跑新套件。

[Desktop 脱敏回执](desktop.json) 由 rehearse.py 加 --desktop-relay 生成。Python 3.12、本机 Docker Desktop、独立 SQLite、临时凭据、合成目录及受控模型。对同一完整镜像 ID 执行两种入口，验收机通过 HTTP 领取，ES256 回交，控制面独立复算，读取版本 3 和获准列表。平台字段 linux/arm64 表示镜像平台，宿主为 macOS arm64。签名摘要用于对账，公开报告不含私钥、原始签名及工具凭据，不可直接导入控制面。

- 12 项通过，包括两个模型格式、空配置双入口、非法恢复、所有 Service 项。S03 换实例读取历史，工具实发一次，参数 sample-1，回执与答案均为 27。
- C04、T01、T02 在此宿主无原生 Worker 证据。不能与其他批次拼接。
- T03 失败。原生 ToolInvocations 和 McpHttpTransport 调用单个受控同步工具，约 60,014 ms 返回 result_unknown，工具约 110,010 ms 才完成。SSE 空注释隔离读空闲，不发送中间业务结果。未重试、未调大总限。此为调度层诊断，未证明 Worker 回收、重启或原 110 秒调用成功。整组失败，获准项 0。

[Linux 原生离线探针](linux.json) 单独运行 run.py --image，使用 Python 3.12、本机 Docker、linux/amd64 镜像、原生 Worker、受控模型和固定场景工具替身。运行器位于内部桥网络，为访问被测 Service，将运行器额外接入本轮内部桥。没有替换业务逻辑。此批和 Desktop 使用不同平台构建，候选及夹具 ID 各自见文件。每批独立计算，严禁跨批合并。

Linux 15/16 通过。T01 有一个会话、一次调用、退出 0 和结果产物，T02 换实例完成同轮续办，未重复查询。T03 仅一次 MCP 调用，原生派发总限 60 秒，至观察 Worker 退出及结果未知共 61,785 ms，退出码 143，无成功产物。工具在 110,064 ms 才完成。整组失败。此为离线检测，profile_digest、revision_ref 和 receipt 均为空，没有机器签名、获准记录或部署操作。Desktop 的签名演练不覆盖 Linux 制品。
