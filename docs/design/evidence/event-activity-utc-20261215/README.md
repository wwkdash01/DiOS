# 事件活动时间 · SQLite 复测

2026-12-15，Python 3.12。按 UTC 写入运行中和已完成的 A2A 任务，关闭写入会话，另开 SQLite 会话经 HTTP 读取全局甘特图及单事件活动。两条接口在修复前均因 SQLite 读回的无时区时间与 UTC 当前时间相减而抛出 TypeError。[复现摘录](before.log)仅保留两个测试名、异常和结果。

[活动查询](../../../../backend/app/api/os/events.py)在计算和返回前按原写入约定为无时区时间补 UTC，带偏移量的时间按同一时刻转换。运行中结束时间仍为空。没有迁移存储，历史上以其他本地时间写入且丢失偏移量的数据无法据此恢复。

[回归测试](../../../../backend/tests/test_event_activity_time.py)含两项数据库往返，以及一项 UTC+08:00 转换。连同审批与投递回归共 [12 项通过](after.log)。从 backend 目录复测。

```sh
PYTHONPATH=.:tests python -m unittest test_event_activity_time test_e2ag_approval test_e2ag_dispatcher -v
```
