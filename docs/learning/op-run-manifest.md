# OP evaluation run manifest

New OpsPilot evaluation reports carry versioned `op_run_manifest`. It shares
the run identity, model, prompt/tool/runtime, budget, scorer, gold source, cost,
time, and trace fields with the general run contract. OP adds evaluation,
dataset/truth hashes, and deterministic result fingerprint.

```json
{
  "schema_version": 1,
  "project": "OpsPilot",
  "run_id": "unique-run-id",
  "evaluation_id": "s15_offline_mock_paired_ablation_v1",
  "dataset_id": "opspilot_causal_chains_v1",
  "dataset_sha256": "<64 hexadecimal characters>",
  "truth_sha256": "<64 hexadecimal characters>",
  "split": "test",
  "evaluator_sha256": "<64 hexadecimal characters>",
  "result_fingerprint_sha256": "<64 hexadecimal characters>",
  "git_sha": "<40 hexadecimal characters>",
  "model_id": "none",
  "prompt_sha": null,
  "tool_schema_sha": null,
  "runtime_digest": null,
  "max_steps": 8,
  "max_tokens": null,
  "scorer_sha": "<64 hexadecimal characters>",
  "gold_source": "independent",
  "cost_usd_estimate": 0.0,
  "trace_id": "unique-trace-id",
  "started_at": "2026-11-13T01:00:00+00:00",
  "ended_at": "2026-11-13T01:01:00+00:00",
  "parameters": {"query_budget": 8, "max_rows_per_source": 100},
  "status": "completed"
}
```

`dataset_sha256` identifies input records. `truth_sha256` identifies labels.
`evaluator_sha256` and `scorer_sha` identify evaluator and scorer code.
`result_fingerprint_sha256` binds deterministic inputs and outputs;
machine-dependent timing is excluded. Git SHA is 40 hex characters. Required
content hashes are 64 hex characters. Identity fields must be non-empty.
`trace_id` may be null when no execution trace was recorded; never generate a
placeholder trace ID. Any recorded trace ID must link to execution evidence.
Timestamps require timezone and end cannot precede start. Budgets must be
positive integers unless run parameters explicitly mark a budget as not
recorded. `max_tokens` may also be null for `model_id=none`.
`parameters` stores the run's fixed evaluation parameters.
When a required provenance hash, budget, or timestamp was not recorded, use
`null` and set the matching `<field>_not_recorded: true` parameter. This keeps
missing evidence explicit and prevents placeholders from looking real.

For mock/no-model runs, `model_id` is exactly `none`, `gold_source` is
`independent`, and estimated cost is zero. Prompt, tool schema, and runtime
digests must be null because those artifacts do not apply; never invent hashes.
For model-backed runs, model identity is required and those three digests must
be valid SHA-256 values. Unknown model identity is rejected.

S15's `build_s15_op_manifest` maps the evaluator's actual frozen dataset,
labels, evaluator hash, result fingerprint, and parameters into this schema.
The offline regression executes the synthetic evaluator with model calls set
to fail, builds an artifact in memory, and checks each mapped value. It writes
no report.

Writers must build and validate this object before writing a new report. Use
`validate_op_run_artifact(report, is_new_run=True)` at the write boundary. For
historical reports, `is_new_run=False` accepts reports without this field and
validates it when present. Existing generic `run_manifest` schema v1 remains a
separate contract; this addition does not rewrite old reports. `is_new_run=True`
is required at new report write boundaries; `is_new_run=False` preserves
historical report reads.

## Shared public v2 view

`reports/op1-host-matrix-run-manifest.json` is historical source evidence; it remains unchanged. Its normalizer writes `reports/op1-host-matrix-public-manifest.json` in shared field vocabulary aligned with `papertrail/evals/run-manifest-v1.schema.json`, plus explicit environment, field status, source artifact hashes, and trace-event coverage. Schema version 2 allows missing historical facts only as `null` with `blocked`, `not_recorded`, or `not_applicable`; `unknown` placeholders fail validation. `normalizer_sha256` binds the normalization code.

Host manifest audit:

| Field | Recorded value/state |
| --- | --- |
| Run identity | `run_id`; legacy source correlation ID does not match a recorded span trace and is null/not recorded in the public view; source schema version 1 |
| Code/data | 40-hex `git_sha`; `dataset_id=op1-truth-v1`; truth and report SHA-256 verified against files |
| Model | `model_id=none`; model version, prompt and tool hashes are null/not applicable |
| Gold/cost | `gold_source=lab/scenarios/truth.json`, matching truth SHA-256; `cost_usd=0.0`, zero model requests |
| Runtime | Python 3.12, `python:3.12-slim`, Docker CLI 29.1.3 recorded; runtime digest, platform, lock hash and Engine version null/blocked |
| Environment/scorer | Not recorded; null/blocked, never guessed |
| Budget/time | 13 max steps; max tokens not applicable; spend 0.0, cap not recorded; source timestamps retained |
| Result | Source run completed 12/12; public record `status=passed`, `conformance_status=blocked` due missing required provenance |

The source has no standardized `events` array. `timeout`, `retry`, `budget_exceeded`, `unsafe_action_blocked` (safe-action rejection), `cancel`, and `checkpoint_resume` each report count 0 / `not_covered`. This does not claim no similar log or span signal occurred; host telemetry was recorded as `span_observed`, not these standard trace events. Manifest has 48 telemetry spans. Their actual trace IDs remain in span evidence; the legacy root correlation ID is not reported as a trace ID.

`scripts/normalize_public_host_manifest.py` recreates the safe view and checks source, report, and truth file hashes. `tests/test_public_run_manifest.py` rejects unknown fillers, missing identity, inverted time, sensitive keys, and null scorer hashes without explicit blocked state. The root document named `Agent四项目_JD对标与升级路线` was not present in the accessible workspace; this mapping uses the shared Papertrail schema and field requirements supplied in the task.

## 2026-11-13 verification

Verified code commit `a8016819d677c81c583833f54347471e7d23db9b`. Full suite command:
`\.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider --basetemp .pytest-full-suite-run`
Result: 209 passed, 58 subtests passed. The run required local loopback and a workspace-local pytest temp directory; earlier sandbox attempts failed on loopback or OS temp permissions, not application assertions. `\.venv\Scripts\python.exe -m compileall -q opspilot scripts lab tests` and `git diff --check` passed. `docker compose -f .\lab\compose.yaml ps --all --quiet` returned no container IDs. No container or model was started. Removed `.pytest-full-suite-run`; existing `.tmp/` was preserved.

## 2026-11-15 four-project provenance audit

OP-1 reproduction sidecar links its run and trace IDs to the actual matrix
report; its trace ID occurs among recorded spans. The older OP-1 public view
now marks its unmatched legacy correlation ID as null/not recorded. OP-2 audit manifests use
`trace_id: null`: audit runs emit no execution trace, while frozen source
snapshots keep their own telemetry spans. OP-3's frozen model run now has a
complete sidecar from its report and cost audit. Run ID, model, dataset,
scorer, cost, start time, and a separately derived truth-label hash are
recorded. No trace ID, end time, or single prompt hash was recorded, so these fields stay null. The offline validation
sidecar marks unknown times and trace explicitly. OP-4's old verification
sidecar lacked the shared fields; its replacement binds the evidence-matrix
report and recorded test run ID. Dataset hash, evaluator, scorer, budget,
times, and trace were not recorded and remain null. No provider or Docker calls were made.

## 2026-11-16 conformance consistency

The public-manifest validator accepted `conformance_status=passed` while
`blocked_fields` was non-empty. That allowed a contradictory shared record,
even though the host normalizer emitted `blocked` for the same provenance gaps.
Validation now rejects this state; regression test covers it. Focused tests
and commit recorded with this change. No model, provider, or Docker call was
needed.


## 2026-11-30 横向 trace 字段审计

新运行记录最低字段包括 `project`、`git_sha`、`dataset_id`/`dataset_sha256`、`split`、`model_id`、prompt/tool/runtime/scorer 标识、`gold_source` 与成本估算。OP manifest validator 对未记录的可选 provenance 要求显式 `null` 与 `*_not_recorded`；无模型运行对不适用字段使用 `null`，成本必须为 0。公共 v2 视图对允许为空的 provenance/runtime 字段要求 `field_status`，blocked 项同步列入 `blocked_fields`。OP manifest 的成本状态扩展见下节；公共 v2 投影现在同步保留这一状态。

trace 事件只允许 `timeout`、`retry`、`budget_exceeded`、`unsafe_action_blocked`、`cancel`、`checkpoint_resume`。每事件须以非空字符串绑定 `run_id`、`trace_id`、`span_id`；span evidence 另要求 `service`、`operation`、`order_id` 和整数时间/耗时。此前整数 `span_id` 会被通用 v1 validator 接受。合成回归复现后，validator 改为拒绝非字符串或空身份字段；测试覆盖完整标准事件词汇和事件/span 身份类型。未读取 gold、账单或 CSV；未调用模型。


## 2026-11-30 未测成本状态扩展

OP run manifest 允许 `cost_usd_estimate: null`，但仅当同时提供 `cost_status` 为 `unmeasured` 或 `blocked`，并提供小写下划线 `cost_blocker` 原因码。数值成本必须有限且非负；数值 0 不能与未测/blocked 状态并用。`model_id=none` 仍必须记录成本 0。裸 null、缺原因、非法状态、NaN、正负 Infinity 与负值均 fail closed。builder 同步接受并校验新字段。公共 v2 的 `cost_usd` 投影也显式保留 null 状态，详情见下节。


## 2026-11-30 公共 v2 成本投影互操作

合成 OP manifest 投影曾因 `cost_usd=null` 被拒绝，且 normalizer 丢弃了 `cost_status/cost_blocker`。现在投影保留成本 null、状态、原因码和 `budget.spent_usd=null`；budget status 必须与成本状态相同。`cost_usd` 与 `budget.spent_usd` 的 `field_status` 标为 `blocked`，`blocked_fields` 同步包含二者，整份记录保持 `conformance_status=blocked`。公共 validator 拒绝缺状态/原因、以 0 冒充未测、非有限或负成本，以及无模型却声明 null 成本。合成回归不读取历史报告、账单或 gold。
