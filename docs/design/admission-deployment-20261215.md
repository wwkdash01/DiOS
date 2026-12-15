# 镜像准入与现有部署的应用查询复测

2026-12-15 · DiOS 0bfe2ba · DiAgent 0a24a81 · [准入契约](image-admission.md) · [查询说明](approved-images.md)

## 要验证的行为

旧部署已就绪，另一个候选刚通过双模式验收。应用经受控 MCP 读取可见版本和部署状态，区分“准入通过”和“部署已切换”。复用现有执行授权、机器签名、只读工具与修订绑定。查询不得切换版本或泄露审批记录。

## 步骤与结果

1. 在独立测试库按[发布演练](release-images-browser-20261215.md)创建一个受 E2AG 管理的执行修订，使用原生 Docker Worker 完成禁网健康探测。候选准入管理启用前已有一条就绪部署。目录按 deployment_id 绑定到该部署。
2. 对同一 Profile 登记另一修订和独立镜像摘要，按[独立控制面设置](../../integrations/image-admission/README.md)启用准入。在首次验收前请求切换，得到 IMAGE_ADMISSION_REQUIRED。未改动原部署。
3. 在原生 Linux/amd64 隔离运行器使用同一候选镜像执行 Task 和 Service。受信夹具镜像与候选镜像分离。运行器经受限回环通道领取、执行并签名上报到上述控制面。控制面验证 ES256 签名并重算，返回版本 3、passed。[16 项结果](evidence/admission-deployment-20261215/linux-amd64.json)来自这一批次，未导入历史结果。受控模型和工具均为合成服务。
4. 通过已签名的应用请求调用 dios_list_approved_images，参数为 `{}`。主体 A 有 run.read 和 run.submit，读取 1 条。对比本轮 revision_ref、profile_digest、image 和版本，均与上报一致。旧部署仍为 ready，返回 DIFFERENT_ACTIVE_REVISION 和 separate_approval_required。仅有提交权限的 B 读取 0 条。刷新后复用原记录。响应未包含运维凭据、签名、内部探针详情或审批人信息。[脱敏结果](evidence/admission-deployment-20261215/observation.json)
5. 此次查询没有发起生产审批、切换或回滚。仅能说明当前部署指向另一修订。能否上线及工作负载实际加载的版本另行核对。

## 失败记录与复核

初次准备时运行器的受信镜像参数误传为候选，运行器拒绝执行。另一次复制构建上下文时收紧了公开源码的文件权限，普通运行用户无法导入模板，探针超时后终止该批次。重新按版本库的源码读取权限构建，先以镜像默认用户核实模块导入，再用新测试库完整执行。旧批次均未计入本报告。受控调用仍以 60 秒为限。T03 只派发一次，63,496 ms 观测到结果未知，工具在 110,056 ms 才返回，未重发、未生成成功产物。

[查询回归](evidence/admission-deployment-20261215/regression.log) 4 项通过，覆盖可见绑定、分页及撤权。从仓库根目录核对文件。原生演练使用只允许可信操作者管理的 Docker 环境，测试账户、机器凭据及模型夹具均另行生成。公开投影只供复核，不含可再次提交的签名。

```sh
(cd docs/design/evidence/admission-deployment-20261215 && shasum -a 256 -c sha256.txt)
PYTHONPATH=backend:backend/tests:adapters/platform-mcp/tests python -m unittest -v test_images image_integration
```
