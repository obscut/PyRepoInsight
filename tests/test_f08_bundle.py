"""F08 交付包测试：确定性、离线校验、篡改/恶意包拒绝、公式注入与隐私扫描。"""
from __future__ import annotations

import io
import json
import zipfile

import pytest

from analysis.services import snapshots as snapshot_service
from core import bundle
from core.bundle import (
    BundleBuildError, BundleVerifyError, _escape_cell, verify_bundle,
)


@pytest.fixture
def snapshot_root(tmp_path, settings):
    root = tmp_path / "snapshots"
    settings.PYREPO_SNAPSHOT_DIR = root
    return root


@pytest.fixture
def registered(snapshot_root, db):
    snapshot, _ = snapshot_service.register_from_fixture("normal")
    return snapshot


def _read_zip(path):
    with zipfile.ZipFile(path) as zf:
        return {info.filename: zf.read(info.filename) for info in zf.infolist()}


# ----------------------------------------------------------------------
# 正常构建 / 确定性 / 校验
# ----------------------------------------------------------------------
@pytest.mark.django_db
def test_build_and_verify_bundle(registered, tmp_path):
    out = tmp_path / "demo.zip"
    built = bundle.build_bundle(str(registered.id), out)
    assert built["bytes"] > 0 and built["sha256"]
    result = verify_bundle(out)
    assert result["ok"] is True
    names = {f["path"] for f in result["manifest"]["files"]}
    assert any(n.startswith("trace/") for n in names)
    assert any(n.startswith("research/") for n in names)
    zip_names = set(_read_zip(out))
    assert {"README.md", "report.md", "dictionary.md", "manifest.json"} <= zip_names


@pytest.mark.django_db
def test_build_is_deterministic(registered, tmp_path):
    first = bundle.build_bundle(str(registered.id), tmp_path / "a.zip")
    second = bundle.build_bundle(str(registered.id), tmp_path / "b.zip")
    assert (tmp_path / "a.zip").read_bytes() == (tmp_path / "b.zip").read_bytes()
    assert first["sha256"] == second["sha256"]


@pytest.mark.django_db
def test_refuse_overwrite_existing_target(registered, tmp_path):
    out = tmp_path / "once.zip"
    bundle.build_bundle(str(registered.id), out)
    with pytest.raises(BundleBuildError) as exc:
        bundle.build_bundle(str(registered.id), out)
    assert exc.value.code == "TARGET_EXISTS"


@pytest.mark.django_db
def test_missing_sections_marked(tmp_path, snapshot_root, db):
    snapshot, _ = snapshot_service.register_from_fixture("empty")
    built = bundle.build_bundle(str(snapshot.id), tmp_path / "empty.zip")
    manifest = built["manifest"]
    assert "changes" in manifest["missing_sections"]
    assert "research" in manifest["missing_sections"]
    result = verify_bundle(tmp_path / "empty.zip")
    assert result["ok"] is True


# ----------------------------------------------------------------------
# 篡改包
# ----------------------------------------------------------------------
@pytest.mark.django_db
def test_tampered_entry_fails_digest(registered, tmp_path):
    original = tmp_path / "orig.zip"
    bundle.build_bundle(str(registered.id), original)
    entries = _read_zip(original)

    target = next(n for n in entries if n.endswith("edges.csv"))
    tampered = dict(entries)
    tampered[target] = entries[target].replace(b"A", b"X", 1)

    evil = tmp_path / "evil.zip"
    with zipfile.ZipFile(evil, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in sorted(tampered.items()):
            zf.writestr(name, data)

    with pytest.raises(BundleVerifyError) as exc:
        verify_bundle(evil)
    assert exc.value.code == "DIGEST_MISMATCH"


# ----------------------------------------------------------------------
# 恶意包构造
# ----------------------------------------------------------------------
def _make_zip(path, entries, *, symlink=False, duplicate=False, size_limit=None):
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        items = list(entries.items())
        if duplicate:
            items += list(entries.items())
        for name, data in items:
            info = zipfile.ZipInfo(name, date_time=bundle.FIXED_ZIP_DATE)
            info.compress_type = zipfile.ZIP_DEFLATED
            if symlink:
                info.external_attr = 0o120777 << 16
            else:
                info.external_attr = 0o644 << 16
            zf.writestr(info, data)


@pytest.mark.django_db
def test_reject_absolute_path(tmp_path):
    evil = tmp_path / "abs.zip"
    _make_zip(evil, {"/etc/passwd": b"root:x:0:0"})
    with pytest.raises(BundleVerifyError) as exc:
        verify_bundle(evil)
    assert exc.value.code == "ABSOLUTE_PATH"


@pytest.mark.django_db
def test_reject_path_traversal(tmp_path):
    evil = tmp_path / "traversal.zip"
    _make_zip(evil, {"../evil.txt": b"x"})
    with pytest.raises(BundleVerifyError) as exc:
        verify_bundle(evil)
    assert exc.value.code == "PATH_TRAVERSAL"


@pytest.mark.django_db
def test_reject_duplicate_entry(tmp_path):
    evil = tmp_path / "dup.zip"
    _make_zip(evil, {"report.md": b"# x"}, duplicate=True)
    with pytest.raises(BundleVerifyError) as exc:
        verify_bundle(evil)
    assert exc.value.code == "DUPLICATE_ENTRY"


@pytest.mark.django_db
def test_reject_symlink_entry(tmp_path):
    evil = tmp_path / "link.zip"
    _make_zip(evil, {"link": b"/target"}, symlink=True)
    with pytest.raises(BundleVerifyError) as exc:
        verify_bundle(evil)
    assert exc.value.code == "SYMLINK_ENTRY"


@pytest.mark.django_db
def test_reject_unlisted_file(registered, tmp_path):
    base = tmp_path / "base.zip"
    bundle.build_bundle(str(registered.id), base)
    entries = _read_zip(base)
    entries["extra_secret.txt"] = b"unlisted"
    evil = tmp_path / "unlisted.zip"
    with zipfile.ZipFile(evil, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in sorted(entries.items()):
            zf.writestr(name, data)
    with pytest.raises(BundleVerifyError) as exc:
        verify_bundle(evil)
    assert exc.value.code == "UNLISTED_FILE"


@pytest.mark.django_db
def test_reject_oversized_entry(registered, tmp_path, monkeypatch):
    base = tmp_path / "base.zip"
    bundle.build_bundle(str(registered.id), base)
    entries = _read_zip(base)
    big = next(iter(entries))
    entries[big] = b"x" * 128
    evil = tmp_path / "big.zip"
    with zipfile.ZipFile(evil, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in sorted(entries.items()):
            zf.writestr(name, data)
    monkeypatch.setattr(bundle, "MAX_BUNDLE_BYTES", 64)
    with pytest.raises(BundleVerifyError) as exc:
        verify_bundle(evil)
    assert exc.value.code == "FILE_TOO_LARGE"


# ----------------------------------------------------------------------
# 公式注入防护 / 隐私扫描
# ----------------------------------------------------------------------
@pytest.mark.parametrize("value,expected", [
    ("=SUM(A1)", "'=SUM(A1)"),
    ("+1", "'+1"),
    ("-1", "'-1"),
    ("@cmd", "'@cmd"),
    ("normal", "normal"),
    ("", ""),
])
def test_escape_cell(value, expected):
    assert _escape_cell(value) == expected


@pytest.mark.django_db
def test_bundle_no_secret_or_absolute_path(registered, tmp_path):
    out = tmp_path / "priv.zip"
    bundle.build_bundle(str(registered.id), out)
    entries = _read_zip(out)
    for name, data in entries.items():
        text = data.decode("utf-8", errors="replace")
        assert "ghp_" not in text
        assert "/home/" not in text and "/Users/" not in text
        assert not bundle._ABS_PATH_RE.search(text)


@pytest.mark.django_db
def test_manifest_contains_statistics(registered, tmp_path):
    out = tmp_path / "stat.zip"
    built = bundle.build_bundle(str(registered.id), out)
    stats = built["manifest"]["statistics"]
    assert "rq1" in stats and "rq2" in stats and "rq3" in stats
    assert "history_totals" in stats
    # 资格不被提升
    assert stats["qualification"]["main_statistics_allowed"] is False


# ----------------------------------------------------------------------
# 离线独立复算（STATISTICS_MISMATCH）
# ----------------------------------------------------------------------
@pytest.mark.django_db
def test_recompute_matches_normal_fixture(registered, tmp_path):
    out = tmp_path / "recompute.zip"
    bundle.build_bundle(str(registered.id), out)
    result = bundle.recompute_summary(out)
    computed = result["computed"]
    # RQ1 严格标签：3/3，coverage 1.0
    assert computed["rq1"]["strict_label"] == {
        "numerator": 3, "denominator": 3, "coverage": 1.0}
    # RQ3 ΔCC 配对数 4
    assert computed["rq3"]["paired"]["delta_cc"]["n_pairs"] == 4
    # 历史合计：4 提交 / 7 触达 / 15 增 / 2 删 / 17 文本 churn
    assert computed["history_totals"] == {
        "commits": 4, "touches": 7, "added": 15, "deleted": 2, "text_churn": 17}
    # 严格口径 Bug：2/4，50.0
    assert computed["history_bugs_per_100_landings"] == {
        "numerator": 2, "denominator": 4, "value": 50.0}


@pytest.mark.django_db
def test_recompute_flags_manipulated_statistics(registered, tmp_path):
    """篡改 manifest.statistics 并重算摘要通过完整性校验 → 复算仍报 STATISTICS_MISMATCH。"""
    original = tmp_path / "orig.zip"
    bundle.build_bundle(str(registered.id), original)
    entries = _read_zip(original)
    manifest = json.loads(entries["manifest.json"].decode("utf-8"))
    # 篡改统计值：RQ1 覆盖率改成 0.5
    manifest["statistics"]["rq1"]["coverage"] = 0.5
    # 重算清单摘要，使完整性校验通过
    manifest["digest"] = bundle.C.digest_obj(manifest["files"])
    entries["manifest.json"] = bundle.json_dumps(manifest).encode("utf-8")

    evil = tmp_path / "tampered-stat.zip"
    with zipfile.ZipFile(evil, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in sorted(entries.items()):
            zf.writestr(name, data)

    with pytest.raises(BundleVerifyError) as exc:
        bundle.recompute_summary(evil)
    assert exc.value.code == "STATISTICS_MISMATCH"
    assert "rq1.strict_label.coverage" in exc.value.message


@pytest.mark.django_db
def test_recompute_flags_manipulated_bug_metric(registered, tmp_path):
    """篡改每百次落地 Bug 数（分母/分子/value）→ STATISTICS_MISMATCH。"""
    original = tmp_path / "orig.zip"
    bundle.build_bundle(str(registered.id), original)
    entries = _read_zip(original)
    manifest = json.loads(entries["manifest.json"].decode("utf-8"))
    manifest["statistics"]["history_bugs_per_100_landings"] = {
        "numerator": 1, "n": 4, "denominator": 4, "value": 25.0}
    manifest["digest"] = bundle.C.digest_obj(manifest["files"])
    entries["manifest.json"] = bundle.json_dumps(manifest).encode("utf-8")

    evil = tmp_path / "tampered-bug.zip"
    with zipfile.ZipFile(evil, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in sorted(entries.items()):
            zf.writestr(name, data)

    with pytest.raises(BundleVerifyError) as exc:
        bundle.recompute_summary(evil)
    assert exc.value.code == "STATISTICS_MISMATCH"
    assert "history_bugs_per_100_landings" in exc.value.message


@pytest.mark.django_db
def test_recompute_empty_fixture_no_missing_block_error(tmp_path, snapshot_root, db):
    """缺失 research 区块的旧包：仅比对存在字段，不因缺区块报错。"""
    snapshot, _ = snapshot_service.register_from_fixture("empty")
    out = tmp_path / "empty.zip"
    bundle.build_bundle(str(snapshot.id), out)
    result = bundle.recompute_summary(out)
    computed = result["computed"]
    assert "rq1" not in computed and "rq2" not in computed and "rq3" not in computed
    assert computed["history_totals"] == {
        "commits": 0, "touches": 0, "added": 0, "deleted": 0, "text_churn": 0}
    assert computed["history_bugs_per_100_landings"]["denominator"] == 0
    assert computed["history_bugs_per_100_landings"]["value"] is None


def test_abs_path_scanner_ignores_urls_but_catches_real_paths():
    """回归：URL 中的 "https://" 不得被误判为盘符绝对路径（Run 7 functions.csv 装饰器含 URL）。"""
    text = ("pytest.mark.parametrize('url', ['https://example.com', "
            "'http://127.0.0.1'])")
    assert bundle._ABS_PATH_RE.search(text) is None
    for bad in ("C:\\Users\\alice\\repo", "D:/work/repo", "/home/alice/x",
                "/Users/bob/x", "/root/x", "/var/log/x"):
        assert bundle._ABS_PATH_RE.search(bad), bad
