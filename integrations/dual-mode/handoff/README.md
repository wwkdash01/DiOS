# 工具执行中收到补充输入

从[双模式验收](../README.md)的原生 Linux 环境运行，使用本仓 SDK 0.1.24、No.N1 员工应用 83c018e 与 DiAgent 模板 820efd7。需要独立 Docker 环境，运行器可访问本机 Docker，临时目录与 Worker 的 Unix 套接字路径在运行器和宿主机一致。候选容器只取得自己的只读配置、受限工具通道和任务目录。只用合成身份、受控模型和测试工具。两个镜像都须预先装载，模型替身仅需含 Python 3 的受信镜像。

```sh
IMAGE=$(docker image inspect --format '{{.Id}}' "$TEMPLATE")
FIXTURE=$(docker image inspect --format '{{.Id}}' "$MODEL_FIXTURE")
out=$(mktemp -d)
python integrations/dual-mode/handoff/probe.py --image "$IMAGE" --fixture-image "$FIXTURE" --output "$out/result.json"
(cd backend && PYTHONPATH=".:tests:${PYTHONPATH}" python -m unittest -v test_runtime_input_observe test_runtime_external_input test_runtime_worker_tool_channel)
```

| 检查点 | 断言 |
|---|---|
| 试运行、发布与手工验收任务派发 | 首次工具在独立审批前零派发，批准后发起一次查询 |
| 工具暂缓返回 | 收到请求后才允许检查求助，Worker 先持久化问题并结束首个 Attempt。此时查询仍为 dispatched |
| 同一问题同键回复两次 | 两次回执相同，记录一份。查询未完成时原 Run 保持 waiting_input |
| 放行工具并核对完整回执 | 原 Run 续办，Attempt 及 Session 各换一次，两个进程均退出 0，已完成查询无重复 |
| 检查工作产物 | 首轮结果为 B: 200 x 10 = 2000，工作等待单独人工确认 |

[Linux 实测](linux-amd64-20261215.json)保留镜像 ID、测试身份域内的对象 ID、摘要及计数。[用例记录](tests-20261215.txt)保留用例名称和原始计时，省略异步调试输出与依赖警告。该探测专门核实已派发工具在人工输入到达时的关联，工具最多等待 23 秒。没有验证 110 秒长调用、保活容器、跨主机接管或生产模型。
