"""F02.1 采集模型约束与校验测试。

覆盖：唯一约束、CheckConstraint、full_clean() 归属一致性负向测试，
以及旧模型（qwerty / AnalysisRun）不受影响。
"""
from datetime import datetime, timezone

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError
from django.db import transaction

from analysis.models import (
    Repository,
    CollectionRun,
    RepositorySnapshot,
    IssueSnapshot,
    PullRequestSnapshot,
    PullRequestCommit,
    PRCommitCollectionEvidence,
    CollectionCoverage,
    CollectionStreamCoverage,
    CollectionPage,
    Checkpoint,
    GitHubEvent,
)

NOW = datetime(2026, 12, 1, tzinfo=timezone.utc)
_repo_counter = [0]


def _repo():
    _repo_counter[0] += 1
    return Repository.objects.create(
        slug=f"acme/widget{_repo_counter[0]}",
        github_id=10000 + _repo_counter[0],
        node_id=f"R_kgDOxyz{_repo_counter[0]}")


def _run(repo=None):
    return CollectionRun.objects.create(
        repository=repo or _repo(), state="PENDING", profile="research")


def _pr(run=None):
    run = run or _run()
    return PullRequestSnapshot.objects.create(
        run=run, repository=run.repository, number=1, collected_at=NOW,
        payload_hash="p" * 64, observed_base_sha="b" * 40, observed_head_sha="h" * 40)


@pytest.mark.django_db
def test_repository_github_id_unique_and_nullable():
    Repository.objects.create(slug="a/b", github_id=1)
    Repository.objects.create(slug="c/d", github_id=None)  # 离线仓库允许 NULL
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            Repository.objects.create(slug="e/f", github_id=1)


@pytest.mark.django_db
def test_repository_slug_still_unique():
    Repository.objects.create(slug="x/y")
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            Repository.objects.create(slug="x/y")


@pytest.mark.django_db
def test_collection_run_state_check_constraint():
    run = _run()
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            CollectionRun.objects.create(repository=run.repository, state="BOGUS")
    # 合法状态不报错
    run.state = "WAITING_RATE_LIMIT"
    run.save()


@pytest.mark.django_db
def test_issue_snapshot_rejects_pr():
    run = _run()
    with pytest.raises(ValidationError):
        IssueSnapshot(run=run, repository=run.repository, number=1,
                      is_pull_request=True, collected_at=NOW,
                      payload_hash="p" * 64).full_clean()


@pytest.mark.django_db
def test_pull_request_commit_must_be_member():
    run = _run()
    pr = _pr(run)
    with pytest.raises(ValidationError):
        PullRequestCommit(run=run, pr=pr, sha="a" * 40, role="merge",
                          source="COMPARE_API", observed_at=NOW,
                          payload_hash="p" * 64).full_clean()


@pytest.mark.django_db
def test_pull_request_commit_run_consistency():
    run1 = _run()
    run2 = _run()
    pr = _pr(run1)
    with pytest.raises(ValidationError):
        PullRequestCommit(run=run2, pr=pr, sha="a" * 40, role="member",
                          source="COMPARE_API", observed_at=NOW,
                          payload_hash="p" * 64).full_clean()


@pytest.mark.django_db
def test_evidence_compare_api_requires_both_sha():
    run = _run()
    pr = _pr(run)
    # COMPARE_API 缺 SHA -> 违反 CheckConstraint
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            PRCommitCollectionEvidence.objects.create(
                run=run, pr=pr, collection_method="COMPARE_API",
                observed_at=NOW)
    # PR_COMMITS_API 不强制
    PRCommitCollectionEvidence.objects.create(
        run=run, pr=pr, collection_method="PR_COMMITS_API", observed_at=NOW)


@pytest.mark.django_db
def test_evidence_run_consistency():
    run1 = _run()
    run2 = _run()
    pr = _pr(run1)
    ev = PRCommitCollectionEvidence(
        run=run2, pr=pr, collection_method="PR_COMMITS_API", observed_at=NOW)
    with pytest.raises(ValidationError):
        ev.full_clean()


@pytest.mark.django_db
def test_merge_sha_consistency():
    run = _run()
    pr = _pr(run)
    # observed 非空但 status 不是 AVAILABLE -> clean 拒绝
    pr.observed_merge_sha = "m" * 40
    pr.merge_sha_status = "UNAVAILABLE"
    with pytest.raises(ValidationError):
        pr.full_clean()
    # 正确组合通过
    pr.merge_sha_status = "AVAILABLE"
    pr.merge_sha_source = "GRAPHQL_MERGE_COMMIT"
    pr.full_clean()


@pytest.mark.django_db
def test_collection_page_location_forbids_inline():
    run = _run()
    page = CollectionPage(
        run=run, stream="compare", target_key="pr#1", page_index=1,
        request_url="https://api.github.com/x", http_status=200,
        raw_payload_location="inline:xxxx", raw_payload_hash="h" * 64,
        fetched_at=NOW)
    with pytest.raises(ValidationError):
        page.full_clean()


@pytest.mark.django_db
def test_collection_page_unique_key_with_attempt():
    run = _run()
    base = dict(run=run, stream="compare", target_key="pr#1", page_index=1,
                request_url="https://api.github.com/x", http_status=200,
                raw_payload_location="blob:abc", raw_payload_hash="h" * 64,
                fetched_at=NOW)
    CollectionPage.objects.create(**base)
    # 同 target_key + page_index + attempt -> 冲突
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            CollectionPage.objects.create(**base)
    # 不同 attempt 允许
    CollectionPage.objects.create(**{**base, "attempt": 2})


@pytest.mark.django_db
def test_stream_coverage_enum():
    run = _run()
    with pytest.raises(ValidationError):
        CollectionStreamCoverage(run=run, stream="issues",
                                 coverage_status="BOGUS").full_clean()
    with pytest.raises(ValidationError):
        CollectionStreamCoverage(run=run, stream="bogus_stream",
                                 coverage_status="COMPLETE").full_clean()


@pytest.mark.django_db
def test_old_models_intact():
    """旧表 qwerty / AnalysisRun 仍可正常使用。"""
    repo = _repo()
    run = CollectionRun.objects.create(repository=repo, state="SUCCESS")
    assert run.state == "SUCCESS"
    # AnalysisRun 旧模型仍可用（db_table=qwerty）
    from analysis.models import AnalysisRun
    ar = AnalysisRun.objects.create(
        repository=repo, state="SUCCESS", source_hash="s" * 64, version="v1")
    assert ar.state == "SUCCESS"
