# Linux 原生联测入口与进程验证

2026-12-15 · 工程复核。以 DiOS ec93881 的测试源码和本次加载器修复为基础，使用 [联合测试入口](../../../../scripts/qualify_non1_joint.py)。此变更只影响联测，不修改 Worker、策略或 API。关联原有[白盒联测边界](../../README.md)。产品和发布签署待定。

## 问题与修改

指定原生镜像时，脚本为 NativeManagementTests 请求 check_actual_container_process_session_and_artifact，但该类只导出了 test_ 前缀的方法。首次运行返回 unittest 的 _FailedTest，其余用例仍会启动。另一个问题是夹具逐一更新 review 权限时假定每个测试主体都有该配置。管理主体未分配此权限。

保留原有选择器和发现入口。只更新已获准的配置，保留空权限。运行器若收集到套件加载错误，在启动任何工作前退出。[回归用例](../../test_joint_loader.py)覆盖完整选择与错误方法，[两项通过](loader.log)。测试入口失效时可以撤回本次测试代码和报告，无应用数据迁移。

## 条件和复现

使用 Linux x86_64、Python 3.12.16、Docker 29.5.3 和 cgroup v2。安装本仓 backend/requirements.txt、sdk/python 及 [No.N1 41a8499](https://github.com/HQIT/No.N1/tree/41a8499a3d5b939024da085317f1dfed9ba1f481) 的目录桥与 workforce-registry[web]。版本见 [result.json](result.json)。报告的 test_source_revision 是测试迁移来源。真实运行的基础镜像为 python:3.12-slim，加入上述依赖后的本地测试镜像 ID 为 `sha256:6015374df1cc2fa475794c47b79f825f73f6a0a1a28a95b6e95be85b2f673f9b`。工程师设置 TEST_IMAGE 指向自己的等效镜像，并在 DiOS 根目录执行。

```sh
python -m unittest -v integrations.non1.test_joint_loader
out=$(mktemp -d)
export NON1_NATIVE_EVIDENCE="$out/five.json"
python scripts/qualify_non1_joint.py --suite workforce-registry --native-image "$TEST_IMAGE" \
  --test test_management.NativeManagementTests.check_actual_container_process_session_and_artifact \
  --test test_workitem_joint_native.WorkItemNativeTests \
  --test test_employee_lifecycle.FiveNativeEmployees.check_five_independent_processes \
  --output "$out"
```

受信测试进程需要能调度本地 Docker，工作负载不挂载守护进程套接字。源树要包含 examples/runtime/review-inputs.json、applications/static-review 和测试脚本。首次远端复制漏带输入文件，修正后整组重跑。临时目录与 /tmp 下工具套接字路径要能从 Worker 与宿主机一致访问。容器内运行测试入口须提供可写的结果目录。macOS 的 Docker 共享挂载对 Unix socket 的 chmod 返回 EINVAL。Linux 验证使用原有路径及权限检查。

## 实测

[三项通过，无跳过](tests.log)。第一项回收真实进程、Session 与产物并发布员工。第二项使用合成工具资源，核对触发去重、首次失败后重试、预订和补偿分别一次、人工确认以及两个 Run 和三个 Attempt。第三项的[五员工记录](five.json)包含五个不同的 Run、Session 和进程 ID。五个执行区间重叠约 2.99 秒。[摘要清单](sha256.txt)可用 shasum -a 256 -c sha256.txt 核对。

测试进程执行受控脚本，资源传输为测试实现。未验证模型质量、多节点切换或客户业务，运行耗时不适合推算容量。
