# C0 共享契约与测试夹具（gateway-1）

> 适用：F06（仓库历史与多仓比较） / F07（Web 操作台） / F08（任务编排与导出）。
> 本文件只描述"已经落地的共享层"：所有接口以源码为准
> （`analysis/services/contracts.py`、`storage.py`、`snapshots.py`、`rows.py`、
> `gateway.py`、`fake_gateway.py`），若后续需要变更契约字段、口径或错误码，
> 必须升级 `GATEWAY_SCHEMA` 并同步夹具、页面与导出，不允许由单一模块私自改。

## 1. 分层与边界

```text
F07 Web（Django Templates/Views/JS）      F08 任务编排与导出
        │                                        │
        └────────────► gateway（信封 gateway-1）◄────────┘
                                │
            ┌───────────────────┼─────────────────────┐
        RealGateway         FakeGateway        analysis.services.history / compare / jobs
   （ORM + 快照目录）   （内存 fixtures）
        │
   contracts / storage / readers / rows / snapshots
```

- 页面、JSON 状态接口与导出只通过 `analysis.services.gateway` 的模块级函数取数；
  不允许视图直读 ORM 模型或扫描 `var/` 目录。
- F06 实现 `analysis/services/history.py`、`compare.py` 与 `core/history_*.py`；
  F08 实现 `analysis/services/jobs.py`、`pipeline.py`、`adapters.py` 与导出；
  F07 只做展示与表单。
- 领域层不耦合 HTTP：业务错误抛 `GatewayError(code, message, field=...)`，
  由 `contracts.ERROR_HTTP` 映射为 400 / 403 / 404 / 409 / 500
  （`NOT_IMPLEMENTED` 仅存在于 C0 桩，最终实现不得返回）。

## 2. 统一信封

```json
{"schema": "gateway-1", "data": {}, "warnings": [], "error": null}
{"schema": "gateway-1", "data": null,
 "error": {"code": "NOT_FOUND", "message": "快照不存在", "field": "snapshot_id"}}
```

模块级函数（`gateway.list_snapshots(...)` 等）永远返回信封，不抛异常；
`RealGateway` / `FakeGateway` 方法成功返回 `data`，失败抛 `GatewayError`。

| 方法 | 参数 | data |
|---|---|---|
| `list_snapshots` | `repo=None, page=1, size=25` | `{items, total, page, size}`；item 含 `snapshot_id, repo, window_start/end, source, git_anchor_sha, collection_run/trace_run/change_run, f03/f04/f05_rule_version, tier, main_statistics_allowed, history_version, available_sections, created_at` |
| `get_snapshot` | `snapshot_id` | `{meta, coverage, counts, qualification, sections, available_sections, artifacts, warnings}` |
| `get_rows` | `snapshot_id, section, filters=None, page=1, size=25, sort=None` | `{section, block, items, total, page, size, columns, sort:{by,dir}, filters, revision, snapshot_id}` |
| `get_report` | `snapshot_id` | `{snapshot_id, repo, rq1, rq2, rq3, quality, qualification, exclusions, research_ready, inference_ready, record_counts, dataset, input, mode, rule_version, stats_method_version, main_statistics_allowed, notes}` |
| `compare_snapshots` | `ids`（≥2 个不同快照 UUID） | 见 §4 |
| `submit` | `spec, request_id` | F08 任务服务，见 `analysis/services/jobs.py` 文档串 |
| `retry` | `job_id, request_id` | 同上 |
| `get_job` | `job_id` | 同上 |
| `list_jobs` | `page=1, size=25` | 同上 |
| `list_artifacts` | `snapshot_id` | `{snapshot_id, items:[artifact brief], total}` |
| `open_artifact` | `snapshot_id, artifact_id` | `{artifact, path, filename, content_type, bytes, sha256}`；校验失败 `ARTIFACT_CORRUPT` |

`get_rows` 的 `section` 白名单：`edges, landings, changesets, files, functions,
issues, months, hotspots`；所属区块未生成 → `SECTION_UNAVAILABLE`；
过滤键、排序键、取值非法 → `INVALID_PARAM(field=...)`。
`edges` 行额外富化 `landing`（PR 落地信息）与 `exclusion_reasons`（按
`issue#N` / `pr#N` 词元匹配 exclusions）。

`get_report` 在快照缺 F05 研究结果时抛 `REPORT_UNAVAILABLE`；
`main_statistics_allowed` 原样取 F05 资格判定，Web / F08 不得提升。

**暂存快照可见性（F08.1 FIX-01，网关谓词）**：`qualification.provisional is True`
且尚无 `snapshot_published` 回执 Artifact 的快照为“暂存”，对
`list_snapshots / get_snapshot / get_rows / get_report / compare_snapshots /
list_artifacts / open_artifact` 一律不可见（统一 `NOT_FOUND`，列表不分页计入），
`FakeGateway.mark_provisional` 同语义；`qualification` 缺 `provisional` 键的旧行 /
夹具快照视为正式（Python 侧逐条判断，不依赖 SQLite JSON 缺键语义）。F08
`jobs._validate_snapshot_exists` 对 EXPORT / HISTORY 任务同样拒绝暂存快照。
详见 [F08-operations.md](F08-operations.md) §4 与 §10。

## 3. 快照存储与不可变规则

- 根目录：`settings.PYREPO_SNAPSHOT_DIR`（默认 `var/snapshots`）。
- 布局：`<snapshot_uuid>/<section>/v<N>/<file>`，section ∈
  `trace | changes | research | history | comparison | bundle | report`。
- 行 artifact 的 `path` 一律为快照目录内 POSIX 相对路径；禁止绝对路径与 `..`。
- 写路径：`storage.new_staging_dir(snapshot_id)` → 在 staging 顶层生成文件 →
  `storage.publish_section(snapshot_id, section, revision, staging, specs)`；
  `specs = [{"name": "history.json", "kind": "history_summary",
  "schema": "F06-history-1", "content_type": "application/json"}, ...]`。
  同 `(snapshot, kind, revision)` 或目标目录已有内容 → `ArtifactConflictError`。
- `revision = storage.next_revision(snapshot_id, section)`（从 1 开始）。
  相同输入重算 → 复用（`reused=True`），不新建 revision、不回写旧版本。
- `AnalysisSnapshot` 发布后 `save()` / `delete()` 抛 `ImmutableRecordError`；
  `Artifact` 只追加，不可修改或删除。
- `storage.verify_artifact(artifact)` 核对字节数与 SHA-256，失败抛
  `ArtifactIntegrityError`（gateway → `ARTIFACT_CORRUPT`）。

产物规格（`contracts.ARTIFACT_SPECS`）：
- `history`：`history.json`(history_summary / `F06-history-1`)、`commits.csv`、
  `touches.csv`、`months.csv`、`hotspots.csv`。
- `comparison`：比较结果 JSON + 行级 CSV（F06 定义文件名与 kind，挂在首个参与
  快照或独立记录，须在产物清单中登记）。
- `bundle`：交付 ZIP（F08 定义 kind，如 `report_bundle`，只追加）。

## 4. 比较结果 data 约定（F06 `compare_snapshots`）

```json
{
  "protocol": {...}, "protocol_digest": "...",
  "snapshots": ["<uuid>", "..."],
  "metric_order": ["commits", "merges", ...],
  "rows": [{
    "snapshot_id": "...", "repo": "...", "source": "REAL|FIXTURE",
    "window_start": "...", "window_end": "...", "anchor": "...",
    "history_version": 1, "f05_rule_version": "F05/1.2",
    "sample_warning": "",
    "metrics": {"commits": {"label": "...", "unit": "...", "value": 4,
                            "available": true, "reason": "OK",
                            "n": 4, "numerator": null, "denominator": null}}
  }],
  "reasons": [], "warnings": []
}
```

- 协议结构见 `contracts.history_protocol(window_start, window_end, versions)`
  与 `contracts.protocol_digest(protocol)`（与夹具 `history/history.json`
  的 `protocol` / `protocol_digest` 同构）。
- 拒绝整次比较（`GatewayError`，`field="ids"`，可带 `extra` 说明参与快照）：
  `INCOMPATIBLE_WINDOW`、`INCOMPATIBLE_PROTOCOL`、`DUPLICATE_REPOSITORY`、
  `HISTORY_INCOMPLETE`、`MIXED_SOURCE`（`REAL` 与 `FIXTURE` 混用）、
  `HISTORY_MISSING`（以上均映射 HTTP 409，见 `contracts.ERROR_HTTP`）。
- 单指标不可用（缺 F05、分母为零、窗口内无提交等）不拒绝整次比较：
  `value=null, available=false, reason=<机器可读原因>`。

## 5. 历史产物规格（F06）

`history.json`（schema `F06-history-1`）顶层字段：
`schema, repo, anchor, window{start,end}, history_rule("history-1"), protocol,
protocol_digest, input_digest, completeness{commits_completed, diffs_completed,
missing_objects[], affected_metrics[], reasons[]}, gaps[], totals{commits, merges,
months, paths, touches, added, deleted, text_churn, binary_touches,
binary_files_not_counted}, metrics{bugs_per_100_landings:{value, numerator,
denominator, unit, available, reason, scope, strict_bug_prs[], note}},
git_version, source{collection_run, trace_run, change_run}`。

- `commits.csv`：`sha, first_parent, committed_at_utc, month, is_merge, strict_bug`
- `touches.csv`：`sha, path, old_path, status, category, binary, added, deleted`
- `months.csv`：`month, partial_month, commits, paths, touches, added, deleted,
  binary_count, coverage`（窗口内自然月补零；历史不完整时受影响字段为空、
  `coverage=INCOMPLETE`）
- `hotspots.csv`：`path, category, commit_count, text_churn, binary_count,
  last_commit_at`（按 `(-commit_count, text_churn desc nulls last, path)` 排序）

服务接口（`analysis/services/history.py` 文档串）：
`generate_history(snapshot_id, *, git_path="", write=True) -> {snapshot_id,
revision, reused, protocol_digest, history}`；`latest_history_summary(snapshot_id)`。

## 6. 脱敏夹具（`tests/fixtures/v3/`）

由 `tests/fixtures/v3/build_fixtures.py` 确定性生成（重新生成：
`python tests/fixtures/v3/build_fixtures.py`，会重建 5 个目录）。全部为合成数据，
不含真实仓库内容；快照根目录用 `settings.PYREPO_FIXTURE_DIR`。

| 目录 | repo | 窗口 | 区块 | 说明 |
|---|---|---|---|---|
| `normal` | fixture/alpha | 2020-01-01..2020-04-01 | trace+changes+research+history | 完整主夹具；3 主样本 PR(11 BUG_FIX/101, 12 BUG_FIX/102, 13 FEATURE/103) + B/C/CONFLICT 额外边；8 文件(生产4/测试2/其他2)；10 函数；8 函数配对；4 提交(含 1 merge)、7 touches(含 rename `alpha/util_old.py→alpha/util.py` 与二进制 `assets/logo.png`)；2020-02 补零；`bugs_per_100_landings=50.0`(2/4) |
| `normal-peer` | fixture/beta | 同上（同协议） | 完整 | 2 主样本 PR(21 BUG_FIX, 22 FEATURE)；2 提交；`bugs_per_100_landings=50.0`(1/2)；可与 normal 比较 |
| `empty` | fixture/empty | 同上 | trace+history | 0 边/0 落地/0 排除；窗口内 0 提交；`bugs_per_100_landings=null/F05_UNAVAILABLE`；changes/research 缺失 |
| `partial` | fixture/partial | 同上 | trace+changes+history | research 缺失；history `diffs_completed=false`、`missing_objects` 非空、months `coverage=INCOMPLETE`、`bugs_per_100_landings=null/HISTORY_INCOMPLETE` |
| `gamma` | fixture/gamma | 2020-02-01..2020-05-01 | 完整 | 窗口不同且 `f05=F05/1.1`、`F05-stats-2`、`tier=ENGINEERING_VALID`、`legacy_replay=true` → 与 normal 比较应拒绝 |

登记入口：
- `snapshots.register_from_fixture(case_or_path)` → `(snapshot, reused)`
- `snapshots.register_from_runs(collection_id, trace_id, change_id, trace_dir,
  change_dir, report_dir)` → `(snapshot, reused)`（ORM↔CSV 一致性对账；
  Run 7 已实测登记成功）
- 管理命令：`python manage.py register_snapshot --fixture normal` 或
  `--collection 7 --trace 12 --change 6 --trace-dir ... --change-dir ... --report-dir ...`
- 离线演示/测试注入：`gateway.set_gateway(FakeGateway())` /
  `gateway.reset_gateway()`（FakeGateway 从同一套 fixture 内存读取）。
- pytest 中登记真实快照时务必把 `settings.PYREPO_SNAPSHOT_DIR` 重定向到
  `tmp_path`（见 `tests/test_c0_contracts.py` 的 `snapshot_root` 夹具）；
  禁止依赖开发库 `qwerty.sqlite3`、`var/` 或外网。

## 7. 模型（`analysis/models.py`，迁移 `0011_f08_snapshots_jobs`）

- `AnalysisSnapshot`：`id(uuid), source(REAL|FIXTURE|...), repository,
  window_start/window_end, git_anchor_sha, git_path, collection_run_id,
  trace_run_id, change_run_id, f04_input_digest, f05_input_digest, versions(JSON),
  qualification(JSON), coverage(JSON), manifest_sha256, input_key(unique),
  created, published_at`。
- `Artifact`：`id(uuid), snapshot(FK PROTECT), section, kind, revision, path
  (unique per snapshot), filename, bytes, sha256, schema, content_type,
  visibility, created`；`unique(snapshot, kind, revision)`。
- `PipelineJob`：`id(uuid), kind(ANALYZE|REGISTER|EXPORT|HISTORY), request_id
  (unique), spec(JSON), spec_digest, repo, window_start/window_end, profile,
  state(QUEUED|RUNNING|SUCCESS|PARTIAL|FAILED|WAITING_RATE_LIMIT|INTERRUPTED),
  stage, attempt, lease_owner, heartbeat, retry_at, error_code, error,
  progress_done/total, result(JSON), snapshot(FK null), created/updated/
  started/finished`。
- `PipelineStep`：`job(FK CASCADE), stage, attempt, state(PENDING|RUNNING|
  SUCCESS|FAILED|SKIPPED|...), input_digest, output_digest, upstream_ids,
  progress_done/total, error_code, error, started/finished, updated`；
  `unique(job, stage, attempt)`。

## 8. 设置项（`config/settings.py`）

已启用 `CsrfViewMiddleware`；`PYREPO_SNAPSHOT_DIR` / `PYREPO_FIXTURE_DIR` /
`PYREPO_WORKSPACE_DIR` / `PYREPO_JOB_HEARTBEAT_SECONDS`(15) /
`PYREPO_JOB_LEASE_SECONDS`(120)。路由 `config/urls.py` 已挂 `/app/` →
`analysis.web.urls`（当前为空占位，由 F07 填充）。

## 9. 测试入口

```powershell
.\.venv\Scripts\python.exe -m pytest -q tests/test_c0_contracts.py   # C0 契约（29 项）
.\.venv\Scripts\python.exe -m pytest -q                              # 全量回归
.\.venv\Scripts\python.exe manage.py check
.\.venv\Scripts\python.exe manage.py makemigrations --check --dry-run
```

`tests/test_c0_contracts.py` 用同一组断言跑 `FakeGateway` 与 `RealGateway`
（真实网关在测试库登记 5 个夹具，快照根目录重定向到 `tmp_path`）。
其中 `RealGateway.compare_snapshots` 在 C0 阶段委托桩（`NOT_IMPLEMENTED`），
由 F06 的 `tests/test_f06_compare.py` 在实现后覆盖真实比较。

## 10. 各模块可依赖 / 不可越界的清单

| 模块 | 可写路径（独占） | 只读依赖 |
|---|---|---|
| C0（已完成） | `analysis/services/{contracts,storage,readers,snapshots,rows,gateway,fake_gateway}.py`、`tests/fixtures/v3/**`、`tests/test_c0_contracts.py`、`docs/C0-contract.md` | — |
| F06 | `core/history_git.py`、`core/history_metrics.py`、`core/history_compare.py`、`analysis/services/history.py`、`analysis/services/compare.py`、`analysis/management/commands/history.py`、`analysis/management/commands/compare_snapshots.py`、`tests/test_f06_*.py`、`docs/F06-implementation.md` | C0 服务、`analysis.models`、Run 7 目录只读 |
| F08 | `analysis/services/jobs.py`、`pipeline.py`、`adapters.py`、`core/bundle.py`、`analysis/management/commands/{pipeline_worker,export_snapshot,verify_bundle}.py`、`tests/test_f08_*.py`、`docs/F08-operations.md` | C0 服务、`analysis.models`、F06 `generate_history` 接口、F02–F05 命令/核心函数 |
| F07 | `analysis/web/**`、`analysis/templates/analysis/app/**`、`analysis/static/**`、`config/urls.py`、`config/settings.py`（仅静态资源相关）、`tests/test_f07_*.py`、`docs/F07-demo.md` | `gateway` 模块级函数、`contracts.ERROR_HTTP`、`FakeGateway` |

需要修改共享层（`models.py` / `gateway.py` / `rows.py` / `snapshots.py` /
`contracts.py`）时，不得直接改，应在交付说明中写明原因与补丁建议，由 C0 统一变更。