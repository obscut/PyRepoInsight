"""F14 集成验收：F12 `cases` 区块（docs/F12-F13-cases-contract.md）。

覆盖：夹具登记（migration 0012 后 cases 区块可发布）、Real/Fake 双后端同值、
list_cases / get_case、缺失区块 409、未知 case 404、非法 case_id 400、
schema/仓库/锚点校验、与既有八入口和 contract 断言的兼容性。
"""
from __future__ import annotations

import copy
import shutil
from pathlib import Path

import pytest
from django.conf import settings

from analysis.services import contracts as C
from analysis.services import gateway
from analysis.services.fake_gateway import FakeGateway


def _sid(backend, repo: str) -> str:
    env = C.ok(backend.list_snapshots(repo=repo))
    return env["data"]["items"][0]["snapshot_id"]


@pytest.fixture
def fake_backend():
    return FakeGateway()


@pytest.fixture
def snapshot_root(tmp_path, settings):
    root = tmp_path / "snapshots"
    settings.PYREPO_SNAPSHOT_DIR = root
    return root


@pytest.fixture
def real_backend(snapshot_root, db, settings):
    from analysis.services import snapshots as snapshot_service
    for case in ("normal", "normal-peer", "empty", "partial", "gamma"):
        snapshot_service.register_from_fixture(case)
    return gateway.RealGateway()


@pytest.fixture(params=["fake", "real"])
def backend(request, fake_backend, real_backend):
    return fake_backend if request.param == "fake" else real_backend


# ----------------------------------------------------------------------
# list_cases / get_case：双后端同值
# ----------------------------------------------------------------------
def test_list_cases(backend):
    sid = _sid(backend, "fixture/alpha")
    data = C.ok(backend.list_cases(sid))["data"]
    assert data["snapshot_id"] == sid
    assert data["repo"] == "fixture/alpha"
    assert data["origin"] == "FIXTURE"
    assert data["rule_version"] == "F12-metrics-1"
    ids = [item["case_id"] for item in data["items"]]
    assert ids == ["758", "721", "1032", "814", "792",
                   "901", "902", "903", "904"]
    assert data["total"] == 9
    first = data["items"][0]
    assert first["label"] == "main" and first["pr_number"] == 758
    assert first["files_total"] == 2 and first["missing_count"] == 0
    by_id = {i["case_id"]: i for i in data["items"]}
    assert by_id["814"]["label"] == "fixture"
    assert by_id["792"]["label"] == "p2-counter"


def test_get_case_758(backend):
    sid = _sid(backend, "fixture/alpha")
    data = C.ok(backend.get_case(sid, "758"))["data"]
    assert data["snapshot_id"] == sid and data["repo"] == "fixture/alpha"
    case = data["case"]
    assert case["case_id"] == "758" and case["label"] == "main"
    assert case["issue_number"] == 756 and case["pr_number"] == 758
    assert case["summary"]["production_files"] == 1
    assert case["summary"]["production_churn"] == 8
    prod = case["files"][0]
    assert prod["category"] == "PRODUCTION"
    pair = prod["pair"]
    assert pair["status"] == "matched"
    assert pair["qualified_name"].endswith("DeflateDecoder.decode")
    assert pair["before"]["cc"] == 2 and pair["after"]["cc"] == 3
    assert pair["delta"]["loc"] == 5 and pair["delta"]["cc"] == 1
    assert pair["delta"]["loop"] == 1 and pair["delta"]["max_nesting"] == 1
    diff = prod["diff"]
    assert diff["available"] is True and diff["origin"] == "synthetic"
    tags = {ln["tag"] for ln in diff["hunks"][0]["lines"]}
    assert tags == {" ", "-", "+"}
    for ln in diff["hunks"][0]["lines"]:
        if ln["tag"] == " ":
            assert ln["old_no"] is not None and ln["new_no"] is not None
        elif ln["tag"] == "-":
            assert ln["old_no"] is not None and ln["new_no"] is None
        else:
            assert ln["old_no"] is None and ln["new_no"] is not None
    # 生产与测试分开：测试文件不进生产汇总
    test_file = case["files"][1]
    assert test_file["category"] == "TEST"
    assert test_file["churn"]["added"] == 4


def test_get_case_814_block_cc_null(backend):
    sid = _sid(backend, "fixture/alpha")
    case = C.ok(backend.get_case(sid, "814"))["data"]["case"]
    prod = case["files"][0]
    assert prod["before"]["loc"] == 86
    assert prod["before"]["max_block_cc"] is None
    assert prod["after"]["max_block_cc"] == 5
    assert prod["pair"]["before"]["cc"] is None
    assert prod["pair"]["delta"]["cc"] is None
    assert "BLOCK_CC_UNAVAILABLE" in prod["missing"]
    assert case["summary"]["missing"] == ["BLOCK_CC_UNAVAILABLE"]


def test_state_cases(backend):
    sid = _sid(backend, "fixture/alpha")
    deleted = C.ok(backend.get_case(sid, "901"))["data"]["case"]["files"][0]
    assert deleted["status"] == "D" and deleted["after"] is None
    assert deleted["delta"] is None and deleted["pair"]["status"] == "deleted"

    renamed = C.ok(backend.get_case(sid, "902"))["data"]["case"]["files"][0]
    assert renamed["status"] == "R" and renamed["delta"] is None
    assert renamed["churn"] == {"added": 0, "deleted": 0}
    assert renamed["old_path"] != renamed["new_path"]
    assert renamed["diff"]["hunks"] == [] and renamed["diff"]["reason"] == "PURE_RENAME"

    ambiguous = C.ok(backend.get_case(sid, "903"))["data"]["case"]["files"][0]
    assert ambiguous["status"] == "AMBIGUOUS"
    assert ambiguous["pair"]["status"] == "ambiguous"
    assert ambiguous["pair"]["reason"] == "AMBIGUOUS_NAME"
    assert ambiguous["pair"]["delta"] is None

    missing = C.ok(backend.get_case(sid, "904"))["data"]["case"]["files"][0]
    assert missing["status"] == "MISSING_SOURCE"
    assert missing["before"] is None and missing["after"] is None
    assert missing["diff"]["available"] is False
    assert missing["diff"]["reason"] == "NO_OBJECT"
    assert set(missing["missing"]) == {"OLD_OBJECT_MISSING", "NEW_OBJECT_MISSING"}

    feature = C.ok(backend.get_case(sid, "1032"))["data"]["case"]["files"][0]
    assert feature["before"]["loc"] == 40 and feature["after"]["sloc"] == 46
    assert feature["before"]["control"] is None
    assert feature["before"]["analysis_status"] == "SKIPPED_NON_PYTHON"
    assert "NOT_PYTHON" in feature["missing"]


def test_case_id_errors(backend):
    sid = _sid(backend, "fixture/alpha")
    with pytest.raises(C.GatewayError) as exc:
        backend.get_case(sid, "999")
    assert exc.value.code == "NOT_FOUND" and exc.value.field == "case_id"
    for bad in ("../etc/passwd", "a/b", "", "x" * 40, "case id", None, 758):
        with pytest.raises(C.GatewayError) as exc:
            backend.get_case(sid, bad)
        assert exc.value.code == "INVALID_PARAM", bad
    with pytest.raises(C.GatewayError) as exc:
        backend.list_cases("00000000-0000-0000-0000-000000000000")
    assert exc.value.code == "NOT_FOUND"
    with pytest.raises(C.GatewayError) as exc:
        backend.get_case("not-a-uuid", "758")
    assert exc.value.code == "INVALID_UUID"


def test_missing_cases_block_is_409(backend):
    for repo in ("fixture/partial", "fixture/empty", "fixture/gamma"):
        sid = _sid(backend, repo)
        with pytest.raises(C.GatewayError) as exc:
            backend.list_cases(sid)
        assert exc.value.code == "SECTION_UNAVAILABLE", repo
        assert exc.value.http_status == 409
        with pytest.raises(C.GatewayError) as exc:
            backend.get_case(sid, "758")
        assert exc.value.code == "SECTION_UNAVAILABLE"
    snap = C.ok(backend.get_snapshot(_sid(backend, "fixture/alpha")))["data"]
    assert snap["sections"]["cases"] is True
    assert snap["counts"]["cases"] == 9
    assert snap["available_sections"] == ["trace", "changes", "research", "history"]
    other = C.ok(backend.get_snapshot(_sid(backend, "fixture/empty")))["data"]
    assert other["sections"]["cases"] is False
    assert other["counts"]["cases"] is None


def test_module_level_envelopes(fake_gw=None):
    gateway.set_gateway(FakeGateway())
    try:
        sid = gateway.list_snapshots(repo="fixture/alpha")["data"]["items"][0]["snapshot_id"]
        env = gateway.list_cases(sid)
        assert env["schema"] == "gateway-1" and env["error"] is None
        env = gateway.get_case(sid, "758")
        assert env["data"]["case"]["pr_number"] == 758
        env = gateway.get_case(sid, "999")
        assert env["data"] is None and env["error"]["code"] == "NOT_FOUND"
        env = gateway.get_case(sid, "../x")
        assert env["data"] is None and env["error"]["code"] == "INVALID_PARAM"
        partial = gateway.list_snapshots(repo="fixture/partial")["data"]["items"][0]["snapshot_id"]
        env = gateway.list_cases(partial)
        assert env["data"] is None and env["error"]["code"] == "SECTION_UNAVAILABLE"
    finally:
        gateway.reset_gateway()


# ----------------------------------------------------------------------
# 夹具登记校验（F12 契约）
# ----------------------------------------------------------------------
def _copy_normal(tmp_path: Path) -> Path:
    src = Path(settings.PYREPO_FIXTURE_DIR) / "normal"
    dst = tmp_path / "normal"
    shutil.copytree(src, dst)
    return dst


def test_fixture_rejects_wrong_schema(tmp_path, snapshot_root, db):
    from analysis.services import snapshots as snapshot_service
    dst = _copy_normal(tmp_path)
    path = dst / "cases" / "cases.json"
    doc = __import__("json").loads(path.read_text(encoding="utf-8"))
    doc["schema"] = "F12-cases-0"
    path.write_text(__import__("json").dumps(doc, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(snapshot_service.SnapshotRegistrationError) as exc:
        snapshot_service.register_from_fixture(str(dst))
    assert exc.value.code == "INVALID_CASES"


def test_fixture_rejects_duplicate_case_id(tmp_path, snapshot_root, db):
    from analysis.services import snapshots as snapshot_service
    dst = _copy_normal(tmp_path)
    path = dst / "cases" / "cases.json"
    doc = __import__("json").loads(path.read_text(encoding="utf-8"))
    doc["cases"][1]["case_id"] = doc["cases"][0]["case_id"]
    path.write_text(__import__("json").dumps(doc, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(snapshot_service.SnapshotRegistrationError) as exc:
        snapshot_service.register_from_fixture(str(dst))
    assert exc.value.code == "INVALID_CASES"


def test_fixture_rejects_repo_mismatch(tmp_path, snapshot_root, db):
    from analysis.services import snapshots as snapshot_service
    dst = _copy_normal(tmp_path)
    path = dst / "cases" / "cases.json"
    doc = __import__("json").loads(path.read_text(encoding="utf-8"))
    doc["repo"] = "fixture/other"
    path.write_text(__import__("json").dumps(doc, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(snapshot_service.SnapshotRegistrationError) as exc:
        snapshot_service.register_from_fixture(str(dst))
    assert exc.value.code == "REPOSITORY_MISMATCH"


def test_fixture_doc_has_no_absolute_paths():
    path = Path(settings.PYREPO_FIXTURE_DIR) / "normal" / "cases" / "cases.json"
    text = path.read_text(encoding="utf-8")
    for needle in ("D:\\", "D:/", "C:\\", "/Users/", "/home/", "github_pat_"):
        assert needle not in text, needle
    assert '"origin": "FIXTURE"' in text
    assert '"origin": "synthetic"' in text


def test_cases_spec_registered():
    assert C.ARTIFACT_SPECS["cases"]["cases.json"] == (
        "cases_summary", "application/json", None)
    assert C.BLOCK_PRIMARY_KIND["cases"] == "cases_summary"
    assert C.CASES_SCHEMA == "F12-cases-1"
    assert "cases" in C.OPTIONAL_BLOCKS
    assert "cases" not in C.BLOCKS  # 核心四区块语义不变
    assert "cases" in __import__("analysis.models", fromlist=["Artifact"]).Artifact.SECTIONS