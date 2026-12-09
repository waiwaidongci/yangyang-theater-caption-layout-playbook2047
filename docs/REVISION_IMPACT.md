# 改版影响复核（引座台批量回读）

开演前，引座台要把 96 份问题单在 12 轮复核更正后的换发量与逐单结果对齐。
`review-caption-revision-impact` 在现有字幕服务上增加这一批量复核：它与字幕回读入口
`find-caption-control-playbook` 共用同一套 CLI/HTTP 动作分发和同一条 `index.answer`
回读路径，不另建检索。短名 `review-revision-impact` 是同一动作的别名。

## 发起

CLI：

```sh
python3 -m service --db state/live.sqlite3 review-caption-revision-impact \
  --input - <<'JSON'
{
  "shelf": "reading-room",
  "actor": "usher-desk-1",
  "channel": "usher-desk",
  "batch": "evening-impact-batch-2026-12-09",
  "numbers": ["counter-question-01", "counter-question-02"]
}
JSON
```

HTTP（与其他动作相同的通用路由）：

```sh
curl -fsS http://127.0.0.1:19819/v1/actions/review-caption-revision-impact \
  -H 'Content-Type: application/json' \
  -d @review-request.json
```

请求字段全部必填且不接受多余字段：

| 字段 | 说明 |
| --- | --- |
| `shelf` | 证据架编号，须已登记 |
| `actor` | 发起复核的引座员身份，须对这些问题单有归属 |
| `channel` | 发起渠道，通常为 `usher-desk`；须在当前权限画像的渠道内 |
| `batch` | 批次编号（1–48 位标识符），是“同一批”的幂等与留存键 |
| `numbers` | 原问题编号列表，1–96 个、不重复；即 `question_files.id`（如 `counter-question-12`），复核始终按这些原编号回查 |

## 响应

HTTP/CLI 的外层仍是 `{"result": <报告>, "replayed": false}`（业务读取不走请求回执重放，
每次都重新读取状态与权限）。报告本体：

```json
{
  "review_id": "evening-impact-batch-2026-12-09",
  "batch": "evening-impact-batch-2026-12-09",
  "revision": 1,
  "rerun": false,
  "shelf": "reading-room",
  "actor": "usher-desk-1",
  "channel": "usher-desk",
  "edition": "correction-round-12",
  "generation": 13,
  "profile_epoch": 1,
  "clock": 10,
  "total": 2,
  "numbers": ["counter-question-01", "counter-question-02"],
  "items": [
    {
      "position": 1,
      "number": "counter-question-01",
      "found": true,
      "edition": "correction-round-12",
      "generation": 13,
      "profile_epoch": 1,
      "turn": 2,
      "receipts": [
        {"copy": "receipt-01", "turn": 1, "status": "issued",
         "receipt": "9f2c…", "proof_matches": false, "issuable_now": true,
         "pin_matches": true, "valid": false},
        {"copy": "receipt-01-r2", "turn": 2, "status": "issued",
         "receipt": "31ab…", "proof_matches": true, "issuable_now": true,
         "pin_matches": true, "valid": true}
      ],
      "receipt_count": 2,
      "issued_receipt_count": 2,
      "pending_receipt_count": 0,
      "withdrawn_receipt_count": 0,
      "valid_receipt_count": 1,
      "complete": true,
      "issuable": true,
      "text_returned": true,
      "reissue_needed": false,
      "blocked_reasons": [],
      "current_proof": "…",
      "decision": {"state": "self_service_path", "issuable": true, "locale": "zh-cn",
                   "track": "evening-guide", "fallback": false,
                   "instructions": [{"step": "open", "instruction": "…"}]},
      "citations": [{"document": "bulletin-confirm", "edition": "correction-round-12",
                     "revision": "…", "heading": "…", "quotation": "…", "reference": "…"}]
    }
  ],
  "summary": {
    "requested": 2, "accounted": 2, "found": 2, "unknown_numbers": 0,
    "text_returned": 2, "complete_paths": 1, "issuable": 1,
    "permission_blocked": 0, "withdrawn_blocked": 0, "reissue_needed": 0,
    "receipts": {"rows": 2, "issued": 2, "pending": 0, "withdrawn": 0,
                 "valid": 1, "stale_issued": 1}
  },
  "ratios": {
    "complete_path": {"count": 1, "total": 2, "ratio": 0.5, "percent": 50.0},
    "issuable": {"count": 1, "total": 2, "ratio": 0.5, "percent": 50.0},
    "text_returned": {"count": 2, "total": 2, "ratio": 1.0, "percent": 100.0},
    "reissue_needed": {"count": 0, "total": 2, "ratio": 0.0, "percent": 0.0},
    "valid_receipt": {"count": 1, "total": 2, "ratio": 0.5, "percent": 50.0},
    "issued_receipt": {"count": 2, "total": 2, "ratio": 1.0, "percent": 100.0},
    "withdrawn_receipt": {"count": 0, "total": 2, "ratio": 0.0, "percent": 0.0}
  },
  "reconciliation": {
    "items": 2,
    "receipts_summed_from_items": 2,
    "receipts_in_table": 2,
    "issued_summed_from_items": 2,
    "issued_in_table": 2,
    "matches": true
  }
}
```

要点：

- **同一版次与权限纪元**：报告顶层的 `edition`/`generation`/`profile_epoch` 在建批前只解析一次，
  整批在同一个 `BEGIN IMMEDIATE` 事务快照内计算；每个回读结果都核对与该钉值一致，
  逐单的 `edition`、`profile_epoch` 与顶层相同。
- **换发回执回读**：每个原编号下的全部 `evidence_copies` 都以 `receipts[]` 回读，
  含 `copy`、`turn`、`status`（`pending`/`issued`/`withdrawn`）、与签发时同一推导的
  `receipt` 指印，以及 `proof_matches`、`issuable_now`、`pin_matches`、`valid`。
  `valid` 仅当回执仍为 `issued`、其证明与该回合当前回读一致、当前决策可签发且钉值一致。
- **可用完整路径**：放行的单据在 `decision` 中返回现有回读入口的有序观众路径
  （`self_service_path` 且 `issuable`，含每步原文 `instructions`）与读者绑定的 `citations`。
  `complete` 表示当前确有可用完整路径；`issuable` 表示按门控规则仍可签发。
- **比例**：`ratios` 每项给出 `count/total/ratio/percent`，分母在键名中明确
  （单据类以 `numbers` 数为分母，回执类以回执行数为分母）；`summary` 给出全部计数，
  `reconciliation` 把逐单累加值与 `evidence_copies` 表的原始计数对账，`matches` 为真才说明
  换发量与逐单结果一致。
- **换卡量**：`summary.reissue_needed` 统计“当前有可用完整路径、未被门控、且最新回合没有
  有效回执”的单据数，即需要备足的换发卡数。

## 门控与失败语义

- **当前权限失效**：发起身份在当前纪元无有效画像（未登记、已撤销、已过期）或渠道不在其
  渠道集合内时，动作返回 `403 profile_unavailable` / `403 channel_denied`，整批不产出报告、
  不返回任何原文。
- **回执已撤回**：单据存在 `withdrawn` 回执时，该单不返回 `decision`/`citations` 等原文，
  `text_returned=false`、`issuable=false`，并计入 `summary.withdrawn_blocked`。
- **未知或非本人原编号**：逐单记 `found=false`、`blocked_reasons=["question_file_unknown"]`，
  不中断整批；仍计入 `accounted` 与比例分母。
- **同批重跑不新增复核**：`revision_review_batches` 以 `batch` 为主键，每批只有一行。
  同 `batch` 且 `(shelf, actor, channel, numbers_digest)` 相同的重跑会重新读取当前状态、
  重算并原地替换报告，`revision` 加一，响应 `rerun=true`；不会插入第二条复核。
  同一 `batch` 被另一组编号或另一身份/渠道复用时返回 `409 review_batch_conflict`。
- **失败保留上一份**：复核在事务末尾才写报告；校验、权限或批次冲突等硬失败使事务回滚，
  已存在的上一份成功报告与 `revision` 原样保留。回读计算本身按单隔离，单条异常落为
  该单的 `blocked_reasons`，不拖垮整批。
- **回读上一份**：`get-caption-revision-review` 请求 `{shelf, actor, channel, batch}`，
  同样先校验当前权限，返回最近成功报告（`review`）、行 `revision`、时间戳与
  `current_pin`（当前版次/纪元，便于和报告钉值比较）。权限失效时该读取同样 403，
  不会借留存报告绕过原文门控。

## 性能

整批一次事务、按 `(file, turn)` 缓存回读结果，无 N+1 写入。96 单、每单 1 份回执的
彩排场景实测复核约 23 ms；96 单 × 12 回合/回执（1152 次回读、约 380 KiB 报告）实测
约 0.26–0.28 s，均满足 5 秒以内返回。HTTP 服务端读超时为 8 秒，留有裕量。

## 验收与彩排

```sh
python3 -m unittest tests.test_review -v     # 96 单×12 轮对账、5 秒断言、幂等与留存、门控、HTTP/CLI
python3 examples/review_batch_demo.py        # 全新库播种 96 单/12 轮并运行复核，打印计数、比例与延迟
```

`examples/review_batch_demo.py` 会把完整逐单报告写到 `state/review-demo.review.json`，
并在对账失败、超过 5 秒或重跑版本号异常时以非零码退出。
