# 外部输入接续的本地验证

2026-12-15，macOS arm64，Python 3.12.14，SQLite 临时库。基线 56b316b 和本次[协议实现](../../external-input.md)。[后端日志](final07.txt) 123 项含 29 跳过，[同刻到期及权限加测](tie07.txt) 2 项，[公开 SDK](sdk07.txt) 22 项，共 118 项通过，29 项跳过。跳过原有 16 项显式 Docker 回归、12 项隔离 PostgreSQL 和 1 项 Linux Unix 对端凭据测试。未验证生产、真实模型、真实外部写入、远程 Worker 或连续 110 秒同步调用。日志去掉本地路径。Authlib 弃用提示仍存在。

## 复现

用独立检出和 Python 3.12 环境。后端与 SDK 各有同名测试，分开运行。补测已并入同一测试模块。

```sh
python -m venv backend/.venv
backend/.venv/bin/python -m pip install -r backend/requirements.txt ./sdk/python
PYTHONPATH=backend:backend/tests backend/.venv/bin/python -m unittest -v test_runtime_external_input test_runtime_worker_tool_channel test_runtime_tool_invocations test_runtime_principals test_runtime_worker test_runtime_task_console test_runtime_recovery test_runtime_execution_budgets test_application_contracts
PYTHONPATH=sdk/python/tests backend/.venv/bin/python -m unittest -v test_sdk test_external_input test_application_contracts test_child_tasks
```

首轮使用外部虚拟环境，原 CLI 固定查找 backend/.venv，备份命令失败。隔离副本绑定该目录后全组重跑，test_cli_backup_verify_restore_and_drain 通过。首次回环脚本遗漏 contracts 路由，严格客户端拒绝写入。挂载原 application_contracts.router 后[复验](loop.txt)成功。

[本地脚本](../../../../backend/tests/serve_external_input.py) 使用真实 HTTP、主体校验、原 RuntimeStore 和 Worker，合成执行器替代 Docker，在绑定会话后直接调用通道处理器。仅回环，临时文件含测试凭据，退出时删除。准备私有空目录，使用尚不存在的文件路径。

```sh
PYTHONPATH=backend backend/.venv/bin/python backend/tests/serve_external_input.py "$PRIVATE_DIR/session.json"
```

另一进程用 SDK 加载该文件的 base_url 和 token，构造 required_contract="1" 的 TaskClient。用 profile_id、sample_id、目标及新键调用 submit，轮询 pending_question，按问题版本和新键回复。原 Run 从 waiting_input 到 queued，随后 wait 得到 succeeded。用 other_token 查原问题得到 404。预置 run_id 可另测。测试口不接入真实平台。

## 观察与故障

- 同一问并发双回复只有一次排队，旧回复不能回答第二题。相同键更换操作人或正文、错误版本、跨主体、缺少 run.reply 均拒绝。旧 Worker 续租被拒，等待时取消、撤权、到期均不恢复。
- 登记未派发工具和伪造关联均拒绝。先退出再到达完整回执时恢复原结果，原工具仅调用一次。撤权后的迟到回执可入账但无法恢复。结果未知保持等待，超量终止。合成传输没有实际业务写入。
- 在退出回执已保存而等待尚未提交时注入断连。核实退出后恢复等待，收到回复才重新排队。非零退出或同时上报最终结果均失败。未证明退出时沿原核实流程处理。
