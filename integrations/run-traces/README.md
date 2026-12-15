# 独立单轮追踪演练

使用 Python 3.12 和仓库 backend/requirements.txt，在专用隔离环境从 DiOS 根目录执行。先从受信构建加载候选和独立的夹具，IMAGE 与 FIXTURE 必须分别为完整本地 Docker image ID。夹具需提供 Python、Starlette、Uvicorn。参考[双模式联测](../dual-mode/README.md)。本脚本不加载远程镜像，不接受目标地址。输出文件必须不存在。

```sh
out=$(mktemp -d)
python integrations/run-traces/probe.py --image "$IMAGE" --fixture-image "$FIXTURE" --output "$out/service.json"
```

Docker Desktop 加 --desktop-relay，临时映射仅限回环端口。lab.py 使用独立内部桥、合成身份和模型、临时 SQLite、原生管理器与隔离 API。真实 Uvicorn 客户端记录首文本和完成时间，使用新的授权断言查询同一轮，再验跨用户拒绝。退出后只回收独立命名的实例、夹具及网络。若进程被外部强制终止，先检查独立验收机资源再重跑。

[回执及能力边界](../../docs/design/review-run-traces.md)。多档并发另见[本机负载矩阵](../run-capacity/README.md)。
