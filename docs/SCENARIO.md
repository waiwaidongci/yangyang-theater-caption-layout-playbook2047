# 剧院座椅字幕屏换语操作指南的操作演示

在工程根目录对新库运行 `python3 -m service --db state/demo.sqlite3 demo`。输出逐步列出结构化响应。使用 `python3 -m service actions` 获取其余操作，`find-caption-control-playbook` 是一个可单独调用的业务入口。按下表准备前置状态后，再执行该动作。

| 步骤 | 动作 | 核对字段或状态 |
| --- | --- | --- |
| 1 | `open-evidence-shelf` | `clock` |
| 2 | `register-audience` | `epoch` |
| 3 | `stage-caption-guide-layouts` | `accepted`、`rejected` |
| 4 | `stage-caption-guide-layouts` | `replayed` |
| 5 | `publish-caption-guide-layouts` | `generation` |
| 6 | `find-caption-control-playbook` | `decision`、`edition` |
| 7 | `open-caption-layout-file` | `turn`、`decision` |
| 8 | `prepare-evidence-copy` | `status` |
| 9 | `issue-evidence-copy` | `status` |
| 10 | `stage-caption-guide-layouts` | `accepted` |
| 11 | `find-caption-control-playbook` | `decision`、`generation` |
| 12 | `publish-caption-guide-layouts` | `generation` |
| 13 | `read-current-evidence` | `changed`、`decision` |
| 14 | `issue-evidence-copy` | HTTP 410 |
| 15 | `refine-evidence-question` | `turn` |
| 16 | `revoke-audience` | `epoch` |
| 17 | `read-current-evidence` | HTTP 403 |

## 开演前的改版影响复核

17 步日班流程覆盖单张问题单与单份回执的失效链路。面对 96 份问题单、12 轮复核更正时，
引座台改用批量复核动作 `review-caption-revision-impact`：它按原编号回读全部换发回执、
当前完整路径与比例，整批锁定同一版次和权限纪元，并保证同批重跑不新增复核、失败保留上一份、
权限失效或回执撤回时不出原文且不计可签发。

- 契约与字段：[改版影响复核](REVISION_IMPACT.md)
- 96 单 × 12 轮可执行彩排（含 5 秒内延迟实测）：`python3 examples/review_batch_demo.py`
- 回归：`python3 -m unittest tests.test_review -v`
