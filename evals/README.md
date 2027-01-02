# Coke 评测

## 本地验证

使用独立的本机 MongoDB。以下命令将渠道 API 替换为模拟回执，不发送真实消息。

```bash
export COKE_MONGODB_HOST=127.0.0.1 COKE_MONGODB_PORT=27099
python3 -m pytest -q tests/unit/test_eval_runner_infra.py tests/unit/test_eval_trace.py tests/integration/test_eval_delivery.py
python3 -m pytest -q tests/integration/test_monthly_poll.py
```

第一组检查评分、进程隔离、报告、Runtime 和模拟出口。第二组独立检查调度与结算，包含历史 recurrence 格式。排查失败时同时核对当前 RRULE 格式和渠道回执。入队、API 接受和手机收到是三个不同的观察点。

## 模型评测

会调用配置的模型并产生费用。每次试验创建独立进程和临时库，完成后删除该库。不要指向生产 MongoDB。

```bash
python3 evals/run_eval.py --suite all --k 2 --jobs 8
```

私有用例放在 Git 忽略的 `evals/private/`。将授权使用的历史语料放在 `reminder_test_cases.json`，派生用例放在 `real_cases.json`。缺少私有用例时，`--suite all` 会提示并运行公开套件，`--suite real` 会报告缺少的文件。

默认只跑 core，默认每例两次、四个进程。可用 --id 指定逗号分隔的用例，或用 --tag 筛选。COKE_EVAL_JUDGE_MODEL 可选择同一服务已获授权的另一模型，默认沿用被评模型。相同模型的主观评分可能有共同偏差。

- JSON 用例用 turn_expect 指定逐轮断言。same_as_turn 和 archive_from_turn 从 1 开始，核对提醒 ID。required_action 检查该轮 reminder_action 的 action。turn_specs 可设置 actor、text 和带时区的 clock，缺省每轮相隔十秒。
- 固定时间作用于业务 scope 和提醒服务，系统超时仍使用真实时钟。模型评测的 outbox 模拟接受。渠道故障看上面的独立测试。
- 报告逐试次原子写入 reports。complete 为真仅表示已收齐试次，还需检查 error_count 和 failed cases。每例必须 k 次全部通过。--compare 只接受完整且指纹相同的报告。
- 本地报告含对话、工具参数和操作记录，勿提交或外发。git_sha 为运行时 HEAD，未提交的评测器改动由 fingerprint 区分。异常试次可能只有错误信息。
