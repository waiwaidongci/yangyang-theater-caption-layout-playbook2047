# HTTP 接口

| 方法 | 路径 | 响应 |
| --- | --- | --- |
| GET | /health | 数据库就绪状态与 WAL 模式 |
| GET | /v1/actions | 可执行的业务动作名 |
| POST | /v1/actions/{action} | 执行 JSON 对象并返回 result 及 replayed |
| GET | /v1/audit?limit=25 | 最近已提交动作，limit 可取 1–100 |

POST 请求使用 application/json 和固定 Content-Length，最多 256 KiB。错误返回
`{"error":{"code":"…","message":"…"}}`。400 表示请求格式错误，404 表示路由或动作
不存在，409 表示状态冲突，422 表示业务参数非法，503 表示暂时不可用。

只有明确声明可重放的动作才使用 Idempotency-Key。业务读取始终重新读取状态或权限。
审计接口只返回动作、时间和输入摘要。

## 改版影响复核

| 动作 | 用途 |
| --- | --- |
| `review-caption-revision-impact`（别名 `review-revision-impact`） | 引座台按 1–96 个原问题编号批量复核改版影响，返回换发回执、可用完整路径、比例与对账块；整批锁定同一版次和权限纪元 |
| `get-caption-revision-review` | 在当前权限仍有效时回读某批次最近一次成功留存的复核报告 |

请求体与响应字段、门控（权限失效 403、回执撤回不出原文且不计可签发）、同批重跑不新增
复核、失败保留上一份等契约见 [改版影响复核](REVISION_IMPACT.md)。批次号与成员集合冲突返回
`409 review_batch_conflict`；批次不存在或非本人返回 `404 review_batch_unknown`。
该动作是业务读取，不使用 Idempotency-Key 重放，批次幂等由 `batch` 编号在领域层保证。
