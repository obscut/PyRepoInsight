"""F06 多仓比较服务测试（analysis.services.compare）。

登记 v3 夹具 normal / normal-peer / empty / partial / gamma，覆盖 C0 §4 全部拒绝码
与“单指标不可用不拒绝整次比较”。夹具数据自包含，不访问外网。
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

import pytest

from analysis.models import AnalysisSnapshot
from analysis.services import compare as compare_service
from analysis.services import snapshots as snapshot_service
from analysis.services.contracts import GatewayError

UTC = timezone.utc


@pytest.fixture
def registered(settings, db, tmp_path):
    # 登记副本写入测试临时目录，绝不落到仓库根目录
    settings.PYREPO_SNAPSHOT_DIR = str(tmp_path / "snapshots")
    ids = {}
    for case in ("normal", "normal-peer", "empty", "partial", "gamma"):
        snap, _ = snapshot_service.register_from_fixture(case)
        ids[case] = str(snap.id)
    return ids


def test_compare_normal_peer_two_rows(registered):
    result = compare_service.compare_snapshots(
        [registered["normal"], registered["normal-peer"]])
    assert len(result["rows"]) == 2
    assert result["metric_order"][0] == "commits"
    normal, peer = result["rows"]
    assert normal["metrics"]["commits"]["value"] == 4
    assert peer["metrics"]["commits"]["value"] == 2
    assert normal["metrics"]["bugs_per_100_landings"]["value"] == 50.0
    assert peer["metrics"]["bugs_per_100_landings"]["value"] == 50.0
    assert result["protocol_digest"]


def test_compare_incompatible_window(registered):
    with pytest.raises(GatewayError) as exc:
        compare_service.compare_snapshots(
            [registered["normal"], registered["gamma"]])
    assert exc.value.code == "INCOMPATIBLE_WINDOW"


def test_compare_history_incomplete(registered):
    with pytest.raises(GatewayError) as exc:
        compare_service.compare_snapshots(
            [registered["normal"], registered["partial"]])
    assert exc.value.code == "HISTORY_INCOMPLETE"


def test_unavailable_metric_does_not_reject(registered):
    result = compare_service.compare_snapshots(
        [registered["normal"], registered["empty"]])
    assert len(result["rows"]) == 2
    empty = next(r for r in result["rows"] if r["repo"] == "fixture/empty")
    bug = empty["metrics"]["bugs_per_100_landings"]
    assert bug["available"] is False
    assert bug["reason"] == "F05_UNAVAILABLE"
    assert bug["value"] is None


def test_single_snapshot_invalid_param(registered):
    with pytest.raises(GatewayError) as exc:
        compare_service.compare_snapshots([registered["normal"]])
    assert exc.value.code == "INVALID_PARAM"


def test_duplicate_snapshot_invalid_param(registered):
    with pytest.raises(GatewayError) as exc:
        compare_service.compare_snapshots(
            [registered["normal"], registered["normal"]])
    assert exc.value.code == "INVALID_PARAM"


def test_mixed_source_rejected(registered):
    real = AnalysisSnapshot.objects.create(
        source="REAL", repository="tmp/real-rejected",
        window_start=datetime(2020, 1, 1, tzinfo=UTC),
        window_end=datetime(2020, 4, 1, tzinfo=UTC),
        manifest_sha256="0" * 64, input_key=uuid.uuid4().hex)
    with pytest.raises(GatewayError) as exc:
        compare_service.compare_snapshots(
            [registered["normal"], str(real.id)])
    assert exc.value.code == "MIXED_SOURCE"


def test_duplicate_repository_rejected(registered):
    first = AnalysisSnapshot.objects.create(
        source="REAL", repository="tmp/dup-repo",
        window_start=datetime(2020, 1, 1, tzinfo=UTC),
        window_end=datetime(2020, 4, 1, tzinfo=UTC),
        manifest_sha256="0" * 64, input_key=uuid.uuid4().hex)
    second = AnalysisSnapshot.objects.create(
        source="REAL", repository="tmp/dup-repo",
        window_start=datetime(2020, 1, 1, tzinfo=UTC),
        window_end=datetime(2020, 4, 1, tzinfo=UTC),
        manifest_sha256="0" * 64, input_key=uuid.uuid4().hex)
    with pytest.raises(GatewayError) as exc:
        compare_service.compare_snapshots(
            [str(first.id), str(second.id)])
    assert exc.value.code == "DUPLICATE_REPOSITORY"


def test_history_missing_rejected(registered):
    real = AnalysisSnapshot.objects.create(
        source="REAL", repository="tmp/real-no-history",
        window_start=datetime(2020, 1, 1, tzinfo=UTC),
        window_end=datetime(2020, 4, 1, tzinfo=UTC),
        manifest_sha256="0" * 64, input_key=uuid.uuid4().hex)
    other = AnalysisSnapshot.objects.create(
        source="REAL", repository="tmp/real-no-history-2",
        window_start=datetime(2020, 1, 1, tzinfo=UTC),
        window_end=datetime(2020, 4, 1, tzinfo=UTC),
        manifest_sha256="0" * 64, input_key=uuid.uuid4().hex)
    with pytest.raises(GatewayError) as exc:
        compare_service.compare_snapshots([str(real.id), str(other.id)])
    assert exc.value.code == "HISTORY_MISSING"


def test_missing_snapshot_not_found(registered):
    with pytest.raises(GatewayError) as exc:
        compare_service.compare_snapshots(
            [registered["normal"], str(uuid.uuid4())])
    assert exc.value.code == "NOT_FOUND"
