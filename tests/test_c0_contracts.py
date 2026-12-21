"""C0 共享契约测试：FakeGateway 与 RealGateway 对同一组夹具行为一致。

不依赖开发库、var/ 或外网：真实网关在 pytest 测试库中登记 tests/fixtures/v3，
快照根目录重定向到 tmp_path。
"""
from __future__ import annotations

import pytest

from analysis.services import contracts as C
from analysis.services import gateway as gw
from analysis.services import snapshots as snapshot_service
from analysis.services import storage
from analysis.services.fake_gateway import FakeGateway


@pytest.fixture
def snapshot_root(tmp_path, settings):
    root = tmp_path / "snapshots"
    settings.PYREPO_SNAPSHOT_DIR = root
    return root


@pytest.fixture(scope="function")
def real_gateway(snapshot_root, db):
    for case in ("normal", "normal-peer", "empty", "partial", "gamma"):
        snapshot_service.register_from_fixture(case)
    return gw.RealGateway()


@pytest.fixture(scope="function")
def fake_gateway(snapshot_root):
    return FakeGateway()


@pytest.fixture(params=["fake", "real"])
def backend(request, fake_gateway, real_gateway):
    return fake_gateway if request.param == "fake" else real_gateway


def _snap_id(backend, repo):
    env = C.ok(backend.list_snapshots(repo=repo))
    assert env["error"] is None
    items = env["data"]["items"]
    assert len(items) == 1, items
    return items[0]["snapshot_id"]


# ----------------------------------------------------------------------
# 信封 / 契约工具
# ----------------------------------------------------------------------
def test_envelope_contract():
    env = C.ok({"x": 1}, warnings=["w"])
    assert env == {"schema": "gateway-1", "data": {"x": 1},
                   "warnings": ["w"], "error": None}
    err = C.GatewayError("INVALID_PARAM", "bad", field="x")
    bad = C.fail(err)
    assert bad["schema"] == "gateway-1" and bad["data"] is None
    assert bad["error"] == {"code": "INVALID_PARAM", "message": "bad", "field": "x"}
    assert C.error_status(bad) == 400
    assert C.error_status(C.fail(C.GatewayError("NOT_FOUND", "no"))) == 404
    assert C.error_status(C.fail(C.GatewayError("CONFLICT", "x"))) == 409
    assert C.error_status(env) == 200


def test_time_and_repo_helpers():
    dt = C.parse_utc("2020-01-01T00:00:00Z")
    assert C.iso_utc(dt) == "2020-01-01T00:00:00Z"
    for bad in ("2020-01-01T00:00:00", "", None, "not-a-time"):
        with pytest.raises(C.GatewayError):
            C.parse_utc(bad, field="window_start")
    assert C.normalize_repo_slug("Encode/HTTPX") == "encode/httpx"
    for bad in ("encode", "encode/", "/httpx", "a/b/c", "encode/htt px"):
        with pytest.raises(ValueError):
            C.normalize_repo_slug(bad)
    assert C.validate_paging(None, None) == (1, C.DEFAULT_PAGE_SIZE)
    with pytest.raises(C.GatewayError):
        C.validate_paging(0, 25)
    with pytest.raises(C.GatewayError):
        C.validate_paging(1, C.MAX_PAGE_SIZE + 1)


# ----------------------------------------------------------------------
# 快照列表 / 详情
# ----------------------------------------------------------------------
def test_list_snapshots_and_filters(backend):
    env = C.ok(backend.list_snapshots())
    data = env["data"]
    assert data["total"] == 5
    assert {i["repo"] for i in data["items"]} == {
        "fixture/alpha", "fixture/beta", "fixture/empty",
        "fixture/partial", "fixture/gamma"}
    page = C.ok(backend.list_snapshots(page=1, size=2))["data"]
    assert len(page["items"]) == 2 and page["total"] == 5
    page3 = C.ok(backend.list_snapshots(page=3, size=2))["data"]
    assert len(page3["items"]) == 1
    empty_page = C.ok(backend.list_snapshots(page=9, size=2))["data"]
    assert empty_page["items"] == [] and empty_page["total"] == 5
    alpha = C.ok(backend.list_snapshots(repo="FIXTURE/ALPHA"))["data"]
    assert alpha["total"] == 1 and alpha["items"][0]["repo"] == "fixture/alpha"
    with pytest.raises(C.GatewayError) as exc:
        backend.list_snapshots(repo="bad repo!")
    assert exc.value.code == "INVALID_PARAM" and exc.value.field == "repo"


def test_get_snapshot_normal(backend):
    sid = _snap_id(backend, "fixture/alpha")
    data = C.ok(backend.get_snapshot(sid))["data"]
    meta = data["meta"]
    assert meta["repo"] == "fixture/alpha"
    assert meta["window_start"] == "2020-01-01T00:00:00Z"
    assert meta["window_end"] == "2020-04-01T00:00:00Z"
    assert meta["source"] == "FIXTURE"
    assert meta["collection_run"] == 1 and meta["trace_run"] == 1 and meta["change_run"] == 1
    assert meta["f03_rule_version"] == "F03/1.4"
    assert meta["f04_rule_version"] == "F04/1.1"
    assert meta["f05_rule_version"] == "F05/1.2"
    assert meta["history_version"] == 1
    assert data["available_sections"] == ["trace", "changes", "research", "history"]
    counts = data["counts"]
    assert counts["edges"] == 6
    assert counts["grades"] == {"A": 3, "B": 1, "C": 1, "CONFLICT": 1, "UNKNOWN": 0}
    assert counts["landings"] == 5
    assert counts["landings_confirmed"] == 3
    assert counts["exclusions"] == 6
    assert counts["changesets"] == 3 and counts["files"] == 8 and counts["functions"] == 10
    assert counts["production_files"] == 4
    assert counts["pr_samples"] == 3 and counts["main_pr_samples"] == 3
    assert counts["file_metrics"] == 4 and counts["function_pairs"] == 8
    assert counts["issues"] == 6
    assert counts["history_commits"] == 4 and counts["history_months"] == 3
    assert counts["history_hotspots"] == 5
    assert data["qualification"]["tier"] == "DESCRIPTIVE_READY"
    assert data["qualification"]["main_statistics_allowed"] is False
    assert data["warnings"] == []


def test_get_snapshot_missing_sections_keep_others(backend):
    empty = C.ok(backend.get_snapshot(_snap_id(backend, "fixture/empty")))["data"]
    assert empty["available_sections"] == ["trace", "history"]
    assert empty["counts"]["edges"] == 0
    assert empty["counts"]["history_commits"] == 0
    assert empty["sections"]["changes"] is False
    assert any("F05" in w for w in empty["warnings"])
    partial = C.ok(backend.get_snapshot(_snap_id(backend, "fixture/partial")))["data"]
    assert partial["available_sections"] == ["trace", "changes", "history"]
    assert partial["sections"]["research"] is False
    assert any("完整性不完整" in w for w in partial["warnings"])
    assert partial["coverage"]["history"]["completeness"]["diffs_completed"] is False


def test_get_snapshot_errors(backend):
    with pytest.raises(C.GatewayError) as exc:
        backend.get_snapshot("not-a-uuid")
    assert exc.value.code == "INVALID_UUID"
    with pytest.raises(C.GatewayError) as exc:
        backend.get_snapshot("00000000-0000-0000-0000-000000000000")
    assert exc.value.code == "NOT_FOUND"


# ----------------------------------------------------------------------
# 行数据
# ----------------------------------------------------------------------
def test_edges_filters_enrichment_and_sort(backend):
    sid = _snap_id(backend, "fixture/alpha")
    data = C.ok(backend.get_rows(sid, "edges"))["data"]
    assert data["total"] == 6 and len(data["items"]) == 6
    assert [r["issue"] for r in data["items"]] == [101, 102, 103, 104, 105, 106]
    first = data["items"][0]
    assert first["issue"] == 101 and first["pr"] == 11 and first["grade"] == "A"
    assert first["revoked"] is False
    assert first["evidence_types_list"][0] == "BODY_REFERENCE"
    assert first["landing"]["scope_status"] == "CONFIRMED"
    assert len(first["landing"]["landed_commits"]) == 1
    assert first["exclusion_reasons"] == []

    grade_a = C.ok(backend.get_rows(sid, "edges", filters={"grade": "A"}))["data"]
    assert grade_a["total"] == 3
    conflict = C.ok(backend.get_rows(sid, "edges", filters={"revoked": "yes"}))["data"]
    assert conflict["total"] == 1 and conflict["items"][0]["issue"] == 106
    assert conflict["items"][0]["exclusion_reasons"]
    by_issue = C.ok(backend.get_rows(sid, "edges", filters={"issue": "104"}))["data"]
    assert by_issue["total"] == 1 and by_issue["items"][0]["grade"] == "B"
    assert by_issue["items"][0]["landing"]["scope_status"] == "UNVERIFIED"

    sorted_desc = C.ok(backend.get_rows(sid, "edges", sort="issue:desc"))["data"]
    assert sorted_desc["items"][0]["issue"] == 106
    assert sorted_desc["sort"] == {"by": "issue", "dir": "desc"}
    paged = C.ok(backend.get_rows(sid, "edges", page=2, size=2))["data"]
    assert [r["issue"] for r in paged["items"]] == [103, 104]

    for bad_filters, field in (({"nope": "1"}, "nope"), ({"issue": "x"}, "issue"),
                               ({"revoked": "maybe"}, "revoked")):
        with pytest.raises(C.GatewayError) as exc:
            backend.get_rows(sid, "edges", filters=bad_filters)
        assert exc.value.code == "INVALID_PARAM" and exc.value.field == field
    with pytest.raises(C.GatewayError) as exc:
        backend.get_rows(sid, "edges", sort="nope")
    assert exc.value.code == "INVALID_PARAM" and exc.value.field == "sort"
    with pytest.raises(C.GatewayError) as exc:
        backend.get_rows(sid, "edges", size=101)
    assert exc.value.code == "INVALID_PARAM"


def test_files_and_functions_rows(backend):
    sid = _snap_id(backend, "fixture/alpha")
    files = C.ok(backend.get_rows(sid, "files"))["data"]
    assert files["total"] == 8
    assert [r["pr"] for r in files["items"]] == [11, 11, 12, 12, 12, 13, 13, 13]
    prod_files = C.ok(backend.get_rows(sid, "files",
                                       filters={"file_category": "PRODUCTION"}))["data"]
    assert prod_files["total"] == 4
    setup = C.ok(backend.get_rows(sid, "files", filters={"change_type": "NON_PYTHON"}))["data"]
    assert setup["total"] == 1
    assert setup["items"][0]["path"] == "setup.cfg"
    assert setup["items"][0]["analysis_status"] == "SKIPPED_NON_PYTHON"
    added = C.ok(backend.get_rows(sid, "files", filters={"path": "new_mod"}))["data"]
    assert added["total"] == 1 and added["items"][0]["before_loc"] is None
    assert added["items"][0]["after_loc"] == 12

    funcs = C.ok(backend.get_rows(sid, "functions", filters={"pr": 12}))["data"]
    assert funcs["total"] == 3
    added_fn = next(r for r in funcs["items"] if r["change_type"] == "ADDED")
    assert added_fn["before_cc"] is None and added_fn["delta_cc"] is None
    assert added_fn["after_cc"] == 3
    mod = C.ok(backend.get_rows(sid, "functions",
                                filters={"pr": 11, "path": "alpha/core.py"}))["data"]
    handle = next(r for r in mod["items"] if r["qualified_name"] == "alpha.core.handle")
    assert handle["delta_cc"] == 1 and handle["text_changed"] is True
    assert handle["is_async"] is False
    unmatched = C.ok(backend.get_rows(sid, "functions",
                                      filters={"change_type": "UNMATCHED"}))["data"]
    assert {r["qualified_name"] for r in unmatched["items"]} == {"alpha.feature.legacy"}
    added_new_mod = C.ok(backend.get_rows(sid, "functions",
                                         filters={"path": "new_mod"}))["data"]
    assert added_new_mod["total"] == 1
    assert added_new_mod["items"][0]["change_type"] == "ADDED"
    assert added_new_mod["items"][0]["match_method"] == "UNMATCHED"
    assert added_new_mod["items"][0]["before_cc"] is None
    ordered = C.ok(backend.get_rows(sid, "functions", filters={"pr": 11},
                                    sort="before_cc:desc"))["data"]
    assert ordered["items"][0]["before_cc"] == 6


def test_changesets_landings_issues(backend):
    sid = _snap_id(backend, "fixture/alpha")
    changesets = C.ok(backend.get_rows(sid, "changesets"))["data"]
    assert changesets["total"] == 3
    pr11 = changesets["items"][0]
    assert pr11["pr"] == 11 and pr11["churn"] == 7 and pr11["production_churn"] == 3
    assert pr11["total_churn"] == 7 and pr11["production_files"] == 1
    landings = C.ok(backend.get_rows(sid, "landings",
                                     filters={"scope_status": "CONFIRMED"}))["data"]
    assert landings["total"] == 3
    assert landings["items"][0]["landed_commits_list"][0]
    issues = C.ok(backend.get_rows(sid, "issues"))["data"]
    assert issues["total"] == 6
    strict = C.ok(backend.get_rows(sid, "issues",
                                   filters={"sample_set": "STRICT_LABEL"}))["data"]
    assert strict["total"] == 3
    fallback = C.ok(backend.get_rows(sid, "issues",
                                     filters={"sample_set": "MANUAL_REVIEW"}))["data"]
    assert fallback["total"] == 3 and fallback["items"][0]["issue"] == 104


def test_history_rows_months_zero_fill_and_hotspots_order(backend):
    sid = _snap_id(backend, "fixture/alpha")
    months = C.ok(backend.get_rows(sid, "months"))["data"]
    assert months["total"] == 3
    assert [m["month"] for m in months["items"]] == ["2020-01", "2020-02", "2020-03"]
    assert [m["commits"] for m in months["items"]] == [2, 0, 2]
    assert months["items"][1]["commits"] == 0 and months["items"][1]["partial_month"] is False
    assert sum(m["commits"] for m in months["items"]) == 4
    assert months["items"][0]["added"] == 10 and months["items"][0]["deleted"] == 1
    assert months["items"][2]["binary_count"] == 1
    hotspots = C.ok(backend.get_rows(sid, "hotspots"))["data"]
    assert [h["path"] for h in hotspots["items"]] == [
        "alpha/core.py", "tests/test_core.py", "README.md", "alpha/util.py",
        "assets/logo.png"]
    assert hotspots["items"][0]["commit_count"] == 3
    assert hotspots["items"][0]["text_churn"] == 10
    assert hotspots["items"][-1]["text_churn"] is None
    assert hotspots["items"][-1]["binary_count"] == 1
    default_top = C.ok(backend.get_rows(sid, "hotspots", size=10))["data"]
    assert default_top["total"] == 5


def test_section_unavailable_and_invalid_section(backend):
    empty = _snap_id(backend, "fixture/empty")
    for section in ("changesets", "files", "functions", "issues"):
        with pytest.raises(C.GatewayError) as exc:
            backend.get_rows(empty, section)
        assert exc.value.code == "SECTION_UNAVAILABLE"
    partial = _snap_id(backend, "fixture/partial")
    with pytest.raises(C.GatewayError) as exc:
        backend.get_rows(partial, "issues")
    assert exc.value.code == "SECTION_UNAVAILABLE"
    supported = backend.get_rows(empty, "months")
    assert supported["total"] == 3
    assert sum(m["commits"] for m in supported["items"]) == 0
    with pytest.raises(C.GatewayError) as exc:
        backend.get_rows(empty, "nope")
    assert exc.value.code == "INVALID_PARAM"


# ----------------------------------------------------------------------
# 报告
# ----------------------------------------------------------------------
def test_get_report(backend):
    sid = _snap_id(backend, "fixture/alpha")
    report = C.ok(backend.get_report(sid))["data"]
    assert report["rq1"]["strict_label"]["denominator"] == 3
    assert report["rq1"]["strict_label"]["numerator"] == 3
    assert report["rq2"]["file_validity"]["before_max_block_cc"]["n_valid"] == 3
    assert report["rq2"]["file_validity"]["before_max_block_cc"]["n_missing"] == 1
    assert report["rq3"]["paired"]["delta_cc"]["n_pairs"] == 4
    assert report["rq3"]["paired"]["delta_cc"]["test"]["p_value"] is None
    assert report["rq3"]["pr_metrics"]["before_max_cc"]["comparison"]["p_value"] is None
    assert report["main_statistics_allowed"] is False
    assert report["qualification"]["tier"] == "DESCRIPTIVE_READY"
    assert report["exclusions"]
    assert report["notes"]["main_statistics"]
    partial = _snap_id(backend, "fixture/partial")
    with pytest.raises(C.GatewayError) as exc:
        backend.get_report(partial)
    assert exc.value.code == "REPORT_UNAVAILABLE"


# ----------------------------------------------------------------------
# 比较
# ----------------------------------------------------------------------
def test_compare_compatible_and_incompatible(fake_gateway):
    # RealGateway.compare_snapshots 委托 F06 的 analysis.services.compare；
    # C0 阶段该服务为桩，RealGateway 的比较行为由 F06 测试（tests/test_f06_compare.py）覆盖。
    backend = fake_gateway
    alpha = _snap_id(backend, "fixture/alpha")
    beta = _snap_id(backend, "fixture/beta")
    gamma = _snap_id(backend, "fixture/gamma")
    data = C.ok(backend.compare_snapshots([alpha, beta]))["data"]
    assert len(data["rows"]) == 2
    assert [r["repo"] for r in data["rows"]] == ["fixture/alpha", "fixture/beta"]
    alpha_row = data["rows"][0]
    assert alpha_row["metrics"]["commits"]["value"] == 4
    assert alpha_row["metrics"]["bugs_per_100_landings"]["value"] == 50.0
    assert data["rows"][1]["metrics"]["commits"]["value"] == 2
    assert data["protocol_digest"]
    assert data["metric_order"][0] == "commits"
    assert any("FIXTURE" in w for w in data["warnings"])

    with pytest.raises(C.GatewayError) as exc:
        backend.compare_snapshots([alpha, gamma])
    assert exc.value.code == "INCOMPATIBLE_WINDOW"
    with pytest.raises(C.GatewayError) as exc:
        backend.compare_snapshots([alpha])
    assert exc.value.code == "INVALID_PARAM"
    with pytest.raises(C.GatewayError) as exc:
        backend.compare_snapshots([alpha, alpha])
    assert exc.value.code == "INVALID_PARAM"
    partial = _snap_id(backend, "fixture/partial")
    with pytest.raises(C.GatewayError) as exc:
        backend.compare_snapshots([alpha, partial])
    assert exc.value.code in ("HISTORY_INCOMPLETE", "INCOMPATIBLE_WINDOW",
                              "INCOMPATIBLE_PROTOCOL")


# ----------------------------------------------------------------------
# 产物
# ----------------------------------------------------------------------
def test_list_and_open_artifact(backend):
    sid = _snap_id(backend, "fixture/alpha")
    listing = C.ok(backend.list_artifacts(sid))["data"]
    # F12：fixture normal 追加 cases.json（cases_summary），产物总数 19 → 20
    assert listing["total"] == 20
    kinds = [a["kind"] for a in listing["items"]]
    assert kinds[0] == "trace_edges"
    assert set(kinds) == {
        "trace_summary", "trace_edges", "trace_exclusions", "trace_landings",
        "change_summary", "change_changesets", "change_files", "change_functions",
        "research_summary", "research_pr_samples", "research_file_metrics",
        "research_function_pairs", "research_rq1_issues", "research_group_summary",
        "history_summary", "history_commits", "history_touches",
        "history_months", "history_hotspots", "cases_summary"}
    summary = next(a for a in listing["items"] if a["kind"] == "trace_summary")
    assert summary["schema"] == "F03-summary-1"
    assert summary["bytes"] > 0 and len(summary["sha256"]) == 64

    opened = C.ok(backend.open_artifact(sid, summary["artifact_id"]))["data"]
    assert opened["filename"] == "summary.json"
    assert opened["content_type"] == "application/json"
    assert opened["artifact"]["sha256"] == summary["sha256"]
    with open(opened["path"], "rb") as stream:
        assert C.sha256_bytes(stream.read()) == summary["sha256"]

    other = _snap_id(backend, "fixture/beta")
    with pytest.raises(C.GatewayError) as exc:
        backend.open_artifact(other, summary["artifact_id"])
    assert exc.value.code == "NOT_FOUND"
    with pytest.raises(C.GatewayError) as exc:
        backend.open_artifact(sid, "not-a-uuid")
    assert exc.value.code == "INVALID_UUID"


def test_real_artifact_tamper_detected(real_gateway, snapshot_root):
    sid = _snap_id(real_gateway, "fixture/alpha")
    listing = C.ok(real_gateway.list_artifacts(sid))["data"]
    summary = next(a for a in listing["items"] if a["kind"] == "trace_summary")
    path = storage.verify_artifact(
        real_gateway._latest_artifacts(sid)["trace_summary"])
    with open(path, "ab") as stream:
        stream.write(b" ")
    with pytest.raises(C.GatewayError) as exc:
        real_gateway.open_artifact(sid, summary["artifact_id"])
    assert exc.value.code == "ARTIFACT_CORRUPT"


# ----------------------------------------------------------------------
# 登记：幂等、快照不可变、真实登记错误
# ----------------------------------------------------------------------
def test_fixture_registration_idempotent_and_immutable(snapshot_root, db):
    first, reused1 = snapshot_service.register_from_fixture("normal")
    assert reused1 is False and first.source == "FIXTURE"
    second, reused2 = snapshot_service.register_from_fixture("normal")
    assert reused2 is True and second.id == first.id
    assert first.manifest_sha256 and len(first.manifest_sha256) == 64
    from analysis.models import ImmutableRecordError
    with pytest.raises(ImmutableRecordError):
        first.repository = "fixture/other"
        first.save()
    with pytest.raises(ImmutableRecordError):
        first.delete()
    art = first.artifacts.first()
    with pytest.raises(ImmutableRecordError):
        art.sha256 = "0" * 64
        art.save()


def test_fixture_registration_rejects_inconsistent(tmp_path, settings, snapshot_root, db):
    import shutil
    src = snapshot_root.parent / "bad-fixture"
    shutil.copytree(settings.PYREPO_FIXTURE_DIR / "normal", src)
    # 破坏 counts：edges 计数 +1
    meta_path = src / "trace" / "summary.json"
    body = meta_path.read_text(encoding="utf-8").replace('"edges": 6', '"edges": 7')
    meta_path.write_text(body, encoding="utf-8")
    with pytest.raises(snapshot_service.SnapshotRegistrationError) as exc:
        snapshot_service.register_from_fixture(str(src))
    assert exc.value.code == "FIXTURE_INCONSISTENT"


def test_register_from_runs_rejects_binding(snapshot_root, db):
    from analysis.models import (ChangeAnalysisRun, CollectionRun, Repository,
                                 TraceRun)
    from django.utils import timezone
    repo = Repository.objects.create(slug="fixture/bind")
    cr1 = CollectionRun.objects.create(repository=repo, state="SUCCESS")
    cr2 = CollectionRun.objects.create(repository=repo, state="SUCCESS")
    tr = TraceRun.objects.create(collection_run=cr1, manifest_sha256="a" * 64,
                                 rule_version="F03/1.4", state="SUCCESS")
    change = ChangeAnalysisRun.objects.create(
        trace_run=tr, rule_version="F04/1.1", input_digest="b" * 64,
        state="SUCCESS")
    with pytest.raises(snapshot_service.SnapshotRegistrationError) as exc:
        snapshot_service.register_from_runs(
            cr2.id, tr.id, change.id, "/nonexistent", "/nonexistent",
            "/nonexistent")
    assert exc.value.code == "RUN_BINDING_MISMATCH"