import uuid

from django.db import models
from django.utils import timezone


class Repository(models.Model):
    slug = models.CharField(max_length=201, unique=True)
    # F02.1: 稳定身份（REST numeric id），离线/已删除仓库允许 NULL。
    github_id = models.BigIntegerField(null=True, blank=True, unique=True)
    # F02.1: GraphQL node_id，与 github_id 分离，字符串形态。
    node_id = models.CharField(max_length=64, null=True, blank=True)
    created = models.DateTimeField(default=timezone.now)

    def __str__(self):
        return self.slug


class AnalysisRun(models.Model):
    repository = models.ForeignKey(Repository, on_delete=models.PROTECT)
    created = models.DateTimeField(auto_now_add=True)
    state = models.CharField(max_length=12, default="PENDING")
    error = models.TextField(blank=True)
    source_hash = models.CharField(max_length=64)
    version = models.CharField(max_length=100)

    class Meta:
        db_table = "qwerty"
        constraints = [
            models.CheckConstraint(condition=models.Q(state__in=[
                "PENDING", "RUNNING", "SUCCESS", "FAILED"]), name="valid_state"),
            models.UniqueConstraint(fields=["state"], condition=models.Q(state="RUNNING"),
                                    name="one_running")
        ]


class FixCommit(models.Model):
    # Includes feature controls and unclassified candidates.
    run = models.ForeignKey(AnalysisRun, on_delete=models.CASCADE, related_name="commits")
    sha = models.CharField(max_length=40)
    parent = models.CharField(max_length=40, blank=True)
    merge = models.BooleanField()
    kind = models.CharField(max_length=16)
    month = models.CharField(max_length=7)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["run", "sha"], name="unique_sample")]


class IssueFixLink(models.Model):
    commit = models.OneToOneField(FixCommit, on_delete=models.CASCADE, related_name="link")
    issue = models.PositiveIntegerField()
    pr = models.PositiveIntegerField()
    grade = models.CharField(max_length=1)
    evidence = models.JSONField()
    matched = models.DateTimeField(auto_now_add=True)


class FileSnapshotMetric(models.Model):
    commit = models.ForeignKey(FixCommit, on_delete=models.CASCADE, related_name="files")
    path = models.TextField()
    old_path = models.TextField()
    change = models.CharField(max_length=8)
    status = models.CharField(max_length=24)
    metrics = models.JSONField(default=dict)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["commit", "path"], name="unique_path")]


# =====================================================================
# F02.1 数据采集模型（V1.2.1 冻结设计）
# 与旧离线分析模型（Repository / AnalysisRun / FixCommit / ...）完全解耦，
# 通过 CollectionRun 作为采集运行根。所有时间字段为 UTC DateTimeField。
# 注意：旧表 qwerty 与四张旧表不得改动。
# =====================================================================

class CollectionRun(models.Model):
    """一次在线采集任务（区别于离线分析 AnalysisRun）。"""
    STATES = [
        "PENDING", "RUNNING", "WAITING_RATE_LIMIT", "PAUSED",
        "SUCCESS", "PARTIAL", "FAILED", "CANCELLED",
    ]

    repository = models.ForeignKey(Repository, on_delete=models.PROTECT)
    created = models.DateTimeField(auto_now_add=True)
    state = models.CharField(max_length=18, default="PENDING")
    window_start = models.DateTimeField(null=True, blank=True)
    window_end = models.DateTimeField(null=True, blank=True)
    protocol_hash = models.CharField(max_length=64, blank=True)
    profile = models.CharField(max_length=32, blank=True)
    # B5-01: 本次运行实际使用的 REST API 版本（冻结版本，恢复时校验一致）
    api_version = models.CharField(max_length=32, blank=True)
    # B5-10: 采集配置摘要（仓库身份/Profile/窗口/API 版本/协议版本），恢复时校验一致
    config_summary = models.CharField(max_length=64, blank=True)
    error = models.TextField(blank=True)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(state__in=[
                    "PENDING", "RUNNING", "WAITING_RATE_LIMIT", "PAUSED",
                    "SUCCESS", "PARTIAL", "FAILED", "CANCELLED",
                ]), name="collection_run_valid_state"),
        ]

    def clean(self):
        from django.core.exceptions import ValidationError
        if self.state not in self.STATES:
            raise ValidationError({"state": f"invalid state: {self.state}"})


class RepositorySnapshot(models.Model):
    run = models.ForeignKey(CollectionRun, on_delete=models.CASCADE, related_name="repo_snapshots")
    repository = models.ForeignKey(Repository, on_delete=models.CASCADE)
    owner = models.CharField(max_length=200)
    name = models.CharField(max_length=200)
    default_branch = models.CharField(max_length=200, blank=True)
    is_fork = models.BooleanField(default=False)
    parent_owner = models.CharField(max_length=200, blank=True)
    parent_name = models.CharField(max_length=200, blank=True)
    parent_github_id = models.BigIntegerField(null=True, blank=True)
    collected_at = models.DateTimeField()
    source_updated_at = models.DateTimeField(null=True, blank=True)
    payload_hash = models.CharField(max_length=64)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["run", "repository"], name="uniq_repo_snapshot"),
        ]


class IssueSnapshot(models.Model):
    run = models.ForeignKey(CollectionRun, on_delete=models.CASCADE, related_name="issue_snapshots")
    repository = models.ForeignKey(Repository, on_delete=models.CASCADE)
    number = models.PositiveIntegerField()
    is_pull_request = models.BooleanField(default=False)
    # B5-09: F03 原始证据复核所需字段（稳定标识 / 标题 / 正文）
    node_id = models.CharField(max_length=64, blank=True)
    title = models.TextField(blank=True)
    body = models.TextField(blank=True)
    created_at = models.DateTimeField(null=True, blank=True)
    closed_at = models.DateTimeField(null=True, blank=True)
    labels = models.JSONField(default=list, blank=True)
    collected_at = models.DateTimeField()
    source_updated_at = models.DateTimeField(null=True, blank=True)
    payload_hash = models.CharField(max_length=64)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["run", "repository", "number"], name="uniq_issue_snapshot"),
        ]

    def clean(self):
        from django.core.exceptions import ValidationError
        if self.is_pull_request:
            raise ValidationError(
                {"is_pull_request": "PR 对象不得写入 IssueSnapshot，应归 PullRequestSnapshot"})


class PullRequestSnapshot(models.Model):
    MERGE_SHA_STATUSES = [
        "AVAILABLE", "NOT_APPLICABLE", "NOT_REQUESTED", "UNAVAILABLE",
        "ACCESS_DENIED", "RATE_LIMITED", "FAILED", "CONFLICT",
    ]
    MERGE_SHA_SOURCE = "GRAPHQL_MERGE_COMMIT"

    run = models.ForeignKey(CollectionRun, on_delete=models.CASCADE, related_name="pr_snapshots")
    repository = models.ForeignKey(Repository, on_delete=models.CASCADE)
    number = models.PositiveIntegerField()
    state = models.CharField(max_length=16, blank=True)
    # B5-09: F03 原始证据复核所需字段（稳定标识 / 标题 / 正文 / 标签 / 创建时间）
    node_id = models.CharField(max_length=64, blank=True)
    title = models.TextField(blank=True)
    body = models.TextField(blank=True)
    labels = models.JSONField(default=list, blank=True)
    created_at = models.DateTimeField(null=True, blank=True)
    # B5-02: PR 声明提交数量（GraphQL commits.totalCount），250 条截断检测依据
    declared_commit_count = models.PositiveIntegerField(null=True, blank=True)
    merged_at = models.DateTimeField(null=True, blank=True)
    observed_base_sha = models.CharField(max_length=40, blank=True)
    observed_head_sha = models.CharField(max_length=40, blank=True)
    base_ref = models.CharField(max_length=200, blank=True)
    head_ref = models.CharField(max_length=200, blank=True)
    is_fork = models.BooleanField(default=False)
    base_repository_id = models.BigIntegerField(null=True, blank=True)
    head_repository_id = models.BigIntegerField(null=True, blank=True)
    fork_repo_owner = models.CharField(max_length=200, blank=True)
    fork_repo_name = models.CharField(max_length=200, blank=True)
    collected_at = models.DateTimeField()
    source_updated_at = models.DateTimeField(null=True, blank=True)
    payload_hash = models.CharField(max_length=64)
    observed_merge_sha = models.CharField(max_length=40, blank=True)
    merge_sha_source = models.CharField(max_length=24, null=True, blank=True)
    merge_sha_status = models.CharField(max_length=24, blank=True)
    merge_sha_observed_at = models.DateTimeField(null=True, blank=True)
    merge_sha_payload_hash = models.CharField(max_length=64, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["run", "repository", "number"], name="uniq_pr_snapshot"),
            models.CheckConstraint(
                condition=(
                    models.Q(merge_sha_status="AVAILABLE",
                             merge_sha_source="GRAPHQL_MERGE_COMMIT",
                             observed_merge_sha__gt="")
                    | models.Q(observed_merge_sha="")
                ),
                name="merge_sha_consistency"),
        ]

    def clean(self):
        from django.core.exceptions import ValidationError
        if self.merge_sha_status not in self.MERGE_SHA_STATUSES and self.merge_sha_status:
            raise ValidationError({"merge_sha_status": "invalid status"})
        if self.merge_sha_source and self.merge_sha_source != self.MERGE_SHA_SOURCE:
            raise ValidationError({"merge_sha_source": "only GRAPHQL_MERGE_COMMIT allowed"})
        # observed_merge_sha 非空 必须 status=AVAILABLE 且 source=GRAPHQL_MERGE_COMMIT
        if self.observed_merge_sha:
            if self.merge_sha_status != "AVAILABLE" or self.merge_sha_source != self.MERGE_SHA_SOURCE:
                raise ValidationError(
                    {"observed_merge_sha": "非空时要求 status=AVAILABLE 且 source=GRAPHQL_MERGE_COMMIT"})
        # status=AVAILABLE 必须 observed 非空
        if self.merge_sha_status == "AVAILABLE" and not self.observed_merge_sha:
            raise ValidationError({"observed_merge_sha": "status=AVAILABLE 要求 observed_merge_sha 非空"})


class PullRequestCommit(models.Model):
    SOURCES = ["PR_COMMITS_API", "COMPARE_API"]

    run = models.ForeignKey(CollectionRun, on_delete=models.CASCADE, related_name="pr_commits")
    pr = models.ForeignKey(PullRequestSnapshot, on_delete=models.CASCADE, related_name="commits")
    sha = models.CharField(max_length=40)
    role = models.CharField(max_length=16, default="member")
    source = models.CharField(max_length=24)
    observed_at = models.DateTimeField()
    payload_hash = models.CharField(max_length=64)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["pr", "sha", "source"], name="uniq_pr_commit"),
        ]

    def clean(self):
        from django.core.exceptions import ValidationError
        if self.role != "member":
            raise ValidationError({"role": "PullRequestCommit 只记录 PR 成员提交"})
        if self.source not in self.SOURCES:
            raise ValidationError({"source": "invalid source"})
        # run 必须与 pr.run 同一次 CollectionRun
        if self.run_id != self.pr.run_id:
            raise ValidationError({"run": "run 与 pr 不属于同一次 CollectionRun"})


class PRCommitCollectionEvidence(models.Model):
    COLLECTION_METHODS = ["PR_COMMITS_API", "COMPARE_API"]
    BASE_HEAD_RELATIONS = [
        "DIVERGED", "BASE_ANCESTOR_OF_HEAD", "HEAD_ANCESTOR_OF_BASE",
        "IDENTICAL", "UNKNOWN",
    ]
    COMPARISON_STATUSES = ["AHEAD", "BEHIND", "DIVERGED", "IDENTICAL", "NOT_AVAILABLE"]
    REQUEST_STATUSES = ["SUCCESS", "FAILED", "RATE_LIMITED", "ABORTED"]
    COVERAGE_STATUSES = [
        "COMPLETE_DIRECT", "COMPLETE_RECOVERED", "TRUNCATED",
        "UNVERIFIED", "UNAVAILABLE", "FAILED",
    ]

    pr = models.ForeignKey(PullRequestSnapshot, on_delete=models.CASCADE, related_name="collection_evidence")
    run = models.ForeignKey(CollectionRun, on_delete=models.CASCADE, related_name="collection_evidence")
    collection_method = models.CharField(max_length=24)
    requested_base_sha = models.CharField(max_length=40, blank=True)
    requested_head_sha = models.CharField(max_length=40, blank=True)
    response_base_commit_sha = models.CharField(max_length=40, blank=True)
    merge_base_commit_sha = models.CharField(max_length=40, blank=True)
    base_head_relation = models.CharField(max_length=32, blank=True)
    comparison_status = models.CharField(max_length=24, blank=True)
    request_status = models.CharField(max_length=24, blank=True)
    ahead_by = models.PositiveIntegerField(null=True, blank=True)
    behind_by = models.PositiveIntegerField(null=True, blank=True)
    total_commits = models.PositiveIntegerField(null=True, blank=True)
    expected_commit_count = models.PositiveIntegerField(null=True, blank=True)
    direct_commit_count = models.PositiveIntegerField(null=True, blank=True)
    collected_unique_count = models.PositiveIntegerField(null=True, blank=True)
    recovered_unique_count = models.PositiveIntegerField(null=True, blank=True)
    missing_count = models.PositiveIntegerField(null=True, blank=True)
    page_count = models.PositiveIntegerField(null=True, blank=True)
    commit_set_hash = models.CharField(max_length=64, blank=True)
    coverage_status = models.CharField(max_length=24, blank=True)
    anchor_verified = models.BooleanField(null=True, blank=True)
    membership_verified = models.BooleanField(null=True, blank=True)
    # B5-04: BASE 包含 HEAD 等历史范围问题的锚点验证结果（null=未评估）
    historical_anchor_verified = models.BooleanField(null=True, blank=True)
    error_reason = models.TextField(blank=True)
    observed_at = models.DateTimeField()

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["pr", "collection_method", "requested_base_sha", "requested_head_sha"],
                name="uniq_commit_evidence"),
            models.CheckConstraint(
                condition=(
                    models.Q(collection_method="COMPARE_API",
                             requested_base_sha__gt="",
                             requested_head_sha__gt="")
                    | models.Q(collection_method="PR_COMMITS_API")
                ),
                name="evidence_sha_contract"),
        ]

    def clean(self):
        from django.core.exceptions import ValidationError
        if self.collection_method not in self.COLLECTION_METHODS:
            raise ValidationError({"collection_method": "invalid method"})
        # COMPARE_API 必须提供双 SHA
        if self.collection_method == "COMPARE_API" and (
                not self.requested_base_sha or not self.requested_head_sha):
            raise ValidationError(
                {"requested_base_sha": "COMPARE_API 必须提供 requested_base_sha 与 requested_head_sha"})
        if self.run_id != self.pr.run_id:
            raise ValidationError({"run": "run 与 pr 不属于同一次 CollectionRun"})


class CollectionCoverage(models.Model):
    run = models.OneToOneField(CollectionRun, on_delete=models.CASCADE, related_name="coverage")
    execution_success = models.BooleanField(null=True, blank=True)
    scope_complete = models.BooleanField(null=True, blank=True)
    population_complete = models.BooleanField(null=True, blank=True)
    evidence_complete = models.BooleanField(null=True, blank=True)


class CollectionStreamCoverage(models.Model):
    STREAMS = [
        "issues", "pull_requests", "pr_commits",
        "issue_timeline", "pr_timeline", "compare",
    ]
    COVERAGE_STATUSES = ["COMPLETE", "PARTIAL", "EMPTY", "NOT_APPLICABLE", "FAILED"]

    run = models.ForeignKey(CollectionRun, on_delete=models.CASCADE, related_name="stream_coverages")
    stream = models.CharField(max_length=32)
    coverage_status = models.CharField(max_length=24)
    expected_count = models.PositiveIntegerField(null=True, blank=True)
    collected_count = models.PositiveIntegerField(null=True, blank=True)
    missing_count = models.PositiveIntegerField(null=True, blank=True)
    collection_method = models.CharField(max_length=32, blank=True)
    error_reason = models.TextField(blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["run", "stream"], name="uniq_stream_coverage"),
        ]

    def clean(self):
        from django.core.exceptions import ValidationError
        if self.stream not in self.STREAMS:
            raise ValidationError({"stream": "invalid stream"})
        if self.coverage_status not in self.COVERAGE_STATUSES:
            raise ValidationError({"coverage_status": "invalid status"})


class CollectionPage(models.Model):
    run = models.ForeignKey(CollectionRun, on_delete=models.CASCADE, related_name="pages")
    stream = models.CharField(max_length=32)
    target_key = models.TextField()
    attempt = models.PositiveSmallIntegerField(default=1)
    page_index = models.PositiveIntegerField()
    cursor = models.TextField(blank=True)
    request_url = models.TextField()
    next_url = models.TextField(blank=True)
    http_status = models.PositiveSmallIntegerField()
    response_headers = models.JSONField(default=dict)
    raw_payload_location = models.TextField()
    raw_payload_hash = models.CharField(max_length=64)
    rate_limited = models.BooleanField(default=False)
    fetched_at = models.DateTimeField()

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["run", "stream", "target_key", "page_index", "attempt"],
                name="uniq_collection_page"),
        ]

    def clean(self):
        from django.core.exceptions import ValidationError
        if not self.raw_payload_location.startswith(("blob:", "file:")):
            raise ValidationError(
                {"raw_payload_location": "只允许 blob: 或 file: 前缀，禁止 inline"})


class Checkpoint(models.Model):
    run = models.ForeignKey(CollectionRun, on_delete=models.CASCADE, related_name="checkpoints")
    stream = models.CharField(max_length=32)
    target_key = models.TextField()
    cursor = models.TextField(blank=True)
    gap_start = models.CharField(max_length=64, blank=True)
    gap_end = models.CharField(max_length=64, blank=True)
    rate_limit_reset_at = models.DateTimeField(null=True, blank=True)
    updated = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["run", "stream", "target_key"], name="uniq_checkpoint"),
        ]


# =====================================================================
# F03 缺陷修复链路追踪模型（docs/F03-plan.md）
# 只读消费 F02 冻结快照，禁止回写 F02 表；旧表 qwerty 不得改动。
# =====================================================================

class TraceRun(models.Model):
    """一次独立关联分析任务（区别于采集 CollectionRun）。"""
    STATES = ["PENDING", "RUNNING", "SUCCESS", "FAILED"]
    MODES = ["RESEARCH", "DIAGNOSTIC"]

    collection_run = models.ForeignKey(
        CollectionRun, on_delete=models.PROTECT, related_name="trace_runs")
    manifest_sha256 = models.CharField(max_length=64)
    # F03/1.3：补采证据清单（ClosingEvidence 快照）的 SHA-256，构成独立输入版本；
    # 与 F02 回执 manifest_sha256 并列，原有 F02 回执不覆盖、不替代。
    evidence_manifest_sha256 = models.CharField(max_length=64, default="")
    rule_version = models.CharField(max_length=32)
    # git_anchor：本地 Git 对象目录与默认分支固定 SHA（"PATH@SHA"），可空
    git_anchor = models.CharField(max_length=520, blank=True)
    mode = models.CharField(max_length=16, default="RESEARCH")
    state = models.CharField(max_length=16, default="PENDING")
    error = models.TextField(blank=True)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    # F03/1.4：人工抽检（研究资格）状态；PENDING 时不得进入正式主统计
    AUDIT_STATUSES = ["PENDING", "APPROVED", "REJECTED"]
    audit_status = models.CharField(max_length=16, default="PENDING")
    audit_reviewer = models.CharField(max_length=128, blank=True)
    audit_sample_count = models.PositiveIntegerField(null=True, blank=True)
    audit_correct_count = models.PositiveIntegerField(null=True, blank=True)
    audit_notes = models.TextField(blank=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(state__in=[
                    "PENDING", "RUNNING", "SUCCESS", "FAILED",
                ]), name="trace_run_valid_state"),
            models.CheckConstraint(
                condition=models.Q(mode__in=["RESEARCH", "DIAGNOSTIC"]),
                name="trace_run_valid_mode"),
            models.CheckConstraint(
                condition=models.Q(audit_status__in=[
                    "PENDING", "APPROVED", "REJECTED"]),
                name="trace_run_valid_audit_status"),
            # 同一输入重复运行复用同一 TraceRun（幂等），绝不自动切换采集运行。
            # F03/1.3：补采证据清单摘要进入输入身份，不同补采结果不得共用 TraceRun。
            models.UniqueConstraint(
                fields=["collection_run", "manifest_sha256",
                        "evidence_manifest_sha256", "rule_version"],
                name="uniq_trace_run_input"),
        ]

    def clean(self):
        from django.core.exceptions import ValidationError
        if self.state not in self.STATES:
            raise ValidationError({"state": f"invalid state: {self.state}"})
        if self.mode not in self.MODES:
            raise ValidationError({"mode": f"invalid mode: {self.mode}"})


class TraceEvidence(models.Model):
    """引用、事件、提交等关联依据；按来源与定位去重。"""
    EVIDENCE_TYPES = [
        "CLOSING_EVENT", "BODY_REFERENCE", "CROSS_REFERENCE",
        "COMMIT_MESSAGE", "TIMELINE_EVENT", "LABEL",
        # F02.2 GraphQL 直接关闭证据（F03/1.3 决策消费：仅带时间者可为 A 级直接证据）
        "CLOSER_PR", "CLOSER_COMMIT", "CLOSING_ISSUES_REF", "CLOSED_BY_PR_REF",
    ]

    run = models.ForeignKey(TraceRun, on_delete=models.CASCADE, related_name="evidence")
    evidence_type = models.CharField(max_length=32)
    source_stream = models.CharField(max_length=32)
    # 目标种类与编号必须与仓库身份一起解析（跨仓同号隔离）
    target_kind = models.CharField(max_length=16)
    target_number = models.PositiveIntegerField(null=True, blank=True)
    # 来源标识：事件 source_id / 快照 node_id / "page:<sha256>"
    source_key = models.TextField()
    # JSON 定位（事件 payload 路径、正文片段等），哈希后参与去重
    locator = models.JSONField(default=dict)
    locator_hash = models.CharField(max_length=64)
    # 匹配片段位置（正文文本偏移），可解释性输出用
    match_span = models.JSONField(default=dict, blank=True)
    event_time = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["run", "evidence_type", "source_stream",
                        "source_key", "locator_hash"],
                name="uniq_trace_evidence"),
        ]

    def clean(self):
        from django.core.exceptions import ValidationError
        if self.evidence_type not in self.EVIDENCE_TYPES:
            raise ValidationError({"evidence_type": "invalid type"})
        if self.target_kind not in ("issue", "pr", "commit", "repository"):
            raise ValidationError({"target_kind": "invalid kind"})


class IssuePREdge(models.Model):
    """Issue 与 PR 的多对多关联（同一 Issue 可关联多个 PR，反向亦然）。"""
    GRADES = ["A", "B", "C", "UNKNOWN", "CONFLICT"]
    # F03.2 链路分类：Bug Fix / Feature 判定（标签优先于关键词，混合单列复核）
    CLASSIFICATIONS = ["BUG_FIX", "FEATURE", "OTHER", "MIXED", "UNCLASSIFIED"]

    run = models.ForeignKey(TraceRun, on_delete=models.CASCADE, related_name="issue_pr_edges")
    issue_snapshot = models.ForeignKey(
        IssueSnapshot, on_delete=models.CASCADE, related_name="pr_edges")
    pr_snapshot = models.ForeignKey(
        PullRequestSnapshot, on_delete=models.CASCADE, related_name="issue_edges")
    evidence = models.ManyToManyField(TraceEvidence, related_name="issue_pr_edges")
    grade = models.CharField(max_length=16, default="UNKNOWN")
    reason = models.TextField(blank=True)
    # 证据冲突与撤销信息保留，供人工复核
    conflict_reason = models.TextField(blank=True)
    revoked = models.BooleanField(default=False)
    revoked_reason = models.TextField(blank=True)
    classification = models.CharField(max_length=16, default="UNCLASSIFIED")
    classification_reason = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["run", "issue_snapshot", "pr_snapshot"],
                name="uniq_issue_pr_edge"),
            models.CheckConstraint(
                condition=models.Q(grade__in=[
                    "A", "B", "C", "UNKNOWN", "CONFLICT"]),
                name="issue_pr_edge_valid_grade"),
            models.CheckConstraint(
                condition=models.Q(classification__in=[
                    "BUG_FIX", "FEATURE", "OTHER", "MIXED", "UNCLASSIFIED"]),
                name="issue_pr_edge_valid_classification"),
        ]

    def clean(self):
        from django.core.exceptions import ValidationError
        if self.grade not in self.GRADES:
            raise ValidationError({"grade": "invalid grade"})
        if self.issue_snapshot.run_id != self.pr_snapshot.run_id:
            raise ValidationError({"pr_snapshot": "issue 与 pr 不属于同一次 CollectionRun"})
        if self.run.collection_run_id != self.issue_snapshot.run_id:
            raise ValidationError({"run": "TraceRun 与快照采集运行不一致"})


class PRCommitEdge(models.Model):
    """PR 与提交关系：role 区分 PR_MEMBER（成员）与 LANDED（落地），
    不以成员 SHA 代替落地 SHA。"""
    ROLES = ["PR_MEMBER", "LANDED"]

    run = models.ForeignKey(TraceRun, on_delete=models.CASCADE, related_name="pr_commit_edges")
    pr_snapshot = models.ForeignKey(
        PullRequestSnapshot, on_delete=models.CASCADE, related_name="commit_edges")
    sha = models.CharField(max_length=40)
    role = models.CharField(max_length=16)
    # 来源：F02 采集流或本地 Git 核验
    source = models.CharField(max_length=32, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["run", "pr_snapshot", "sha", "role"],
                name="uniq_pr_commit_edge"),
        ]

    def clean(self):
        from django.core.exceptions import ValidationError
        if self.role not in self.ROLES:
            raise ValidationError({"role": "invalid role"})
        if self.run.collection_run_id != self.pr_snapshot.run_id:
            raise ValidationError({"run": "TraceRun 与快照采集运行不一致"})


class Landing(models.Model):
    """已核实的落地范围：基线 SHA、目标 SHA、合并策略与范围状态。
    未确认（scope_status != CONFIRMED）时禁止输出 F04 基线。"""
    MERGE_STRATEGIES = ["MERGE", "SQUASH", "REBASE", "UNKNOWN"]
    SCOPE_STATUSES = [
        "CONFIRMED", "UNVERIFIED", "REJECTED", "MISSING_HISTORY", "ROLLBACK",
    ]

    run = models.ForeignKey(TraceRun, on_delete=models.CASCADE, related_name="landings")
    pr_snapshot = models.ForeignKey(
        PullRequestSnapshot, on_delete=models.CASCADE, related_name="landings")
    base_sha = models.CharField(max_length=40)
    head_sha = models.CharField(max_length=40)
    merge_strategy = models.CharField(max_length=16, default="UNKNOWN")
    verification_method = models.CharField(max_length=64, blank=True)
    scope_status = models.CharField(max_length=24, default="UNVERIFIED")
    # 净变更落地提交 SHA 列表（F04 输入，仅 CONFIRMED 时可消费）
    landed_commits = models.JSONField(default=list, blank=True)
    error_reason = models.TextField(blank=True)
    verified_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["run", "pr_snapshot", "base_sha", "head_sha"],
                name="uniq_landing"),
            models.CheckConstraint(
                condition=models.Q(merge_strategy__in=[
                    "MERGE", "SQUASH", "REBASE", "UNKNOWN"]),
                name="landing_valid_strategy"),
            models.CheckConstraint(
                condition=models.Q(scope_status__in=[
                    "CONFIRMED", "UNVERIFIED", "REJECTED",
                    "MISSING_HISTORY", "ROLLBACK"]),
                name="landing_valid_scope_status"),
        ]

    def clean(self):
        from django.core.exceptions import ValidationError
        if self.merge_strategy not in self.MERGE_STRATEGIES:
            raise ValidationError({"merge_strategy": "invalid strategy"})
        if self.scope_status not in self.SCOPE_STATUSES:
            raise ValidationError({"scope_status": "invalid status"})
        # CONFIRMED 必须给出核验方法与落地列表
        if self.scope_status == "CONFIRMED" and (
                not self.verification_method or not self.landed_commits):
            raise ValidationError(
                {"scope_status": "CONFIRMED 要求 verification_method 与 landed_commits"})
        if self.run.collection_run_id != self.pr_snapshot.run_id:
            raise ValidationError({"run": "TraceRun 与快照采集运行不一致"})


class GitHubEvent(models.Model):
    TIMESTAMP_SOURCES = ["CREATED_AT", "SUBMITTED_AT", "UNKNOWN"]

    run = models.ForeignKey(CollectionRun, on_delete=models.CASCADE, related_name="events")
    source_id = models.CharField(max_length=64)
    type = models.CharField(max_length=32)
    payload = models.JSONField()
    # B5-08: 事件所属对象（F03 稳定查询 Issue #N / PR #N 的全部事件）
    target_kind = models.CharField(max_length=16, null=True, blank=True)
    target_number = models.PositiveIntegerField(null=True, blank=True)
    # B5-08: 事件时间语义——未知时间允许 NULL，采集时间独立记录，
    # timestamp_source 标明时间来源，UNKNOWN 不得进入精确时间统计。
    created_at = models.DateTimeField(null=True, blank=True)
    collected_at = models.DateTimeField()
    timestamp_source = models.CharField(max_length=16, blank=True)
    # 无稳定 id 的事件用确定性去重键并记录缺失
    source_id_generated = models.BooleanField(default=False)
    payload_hash = models.CharField(max_length=64)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["run", "target_kind", "target_number", "source_id"],
                                    name="uniq_event_per_target"),
        ]


class ClosingEvidence(models.Model):
    """F02.2 GraphQL 直接关闭证据（docs/F02.2-evidence-design.md）。

    F02 侧只存事实、不判级：等级由 F03/1.3 决策消费（无事件时间者最高 B）。
    补采挂在既有冻结 CollectionRun 上（新表 + 新审计页，不改该 Run 既有行）。
    事件时间缺失（event_at=null）绝不用采集时间冒充历史时间。
    关联对象身份 = related_repository（所属仓库）+ 编号；event_node_id 为
    ClosedEvent 全局 node id，区分同一对象的多次关闭事件。
    """
    EVIDENCE_TYPES = [
        "CLOSER_PR", "CLOSER_COMMIT", "CLOSING_ISSUES_REF", "CLOSED_BY_PR_REF",
    ]
    AVAILABILITY_STATUSES = [
        "AVAILABLE", "EMPTY", "ACCESS_DENIED", "FAILED", "CONFLICT",
    ]

    run = models.ForeignKey(CollectionRun, on_delete=models.CASCADE,
                            related_name="closing_evidences")
    repository = models.ForeignKey(Repository, on_delete=models.CASCADE,
                                   related_name="+")
    issue_number = models.PositiveIntegerField(null=True, blank=True)
    pr_number = models.PositiveIntegerField(null=True, blank=True)
    # 关联对象（另一侧 Issue/PR/Commit）所属仓库（owner/name）；空值=归属未知，
    # 禁止借用本仓库同号对象（A4.1 P0-03）。
    related_repository = models.CharField(max_length=200, blank=True)
    # ClosedEvent 全局 node id：同一 PR 多次关闭/重开再关闭时区分事件。
    event_node_id = models.CharField(max_length=128, blank=True)
    evidence_type = models.CharField(max_length=32)
    closer_type = models.CharField(max_length=16, blank=True)
    commit_sha = models.CharField(max_length=40, blank=True)
    event_at = models.DateTimeField(null=True, blank=True)
    observed_at = models.DateTimeField()
    source = models.CharField(max_length=48)
    raw_payload_sha256 = models.CharField(max_length=64, blank=True)
    availability_status = models.CharField(max_length=24)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["run", "evidence_type", "issue_number", "pr_number",
                        "commit_sha", "event_node_id", "related_repository"],
                name="uniq_closing_evidence"),
        ]

    def clean(self):
        from django.core.exceptions import ValidationError
        if self.evidence_type not in self.EVIDENCE_TYPES:
            raise ValidationError({"evidence_type": "invalid type"})
        if self.availability_status not in self.AVAILABILITY_STATUSES:
            raise ValidationError({"availability_status": "invalid status"})


# =====================================================================
# F04 修复前后代码分析模型（docs/F04-plan.md）
# 只读消费 F03 冻结结果（TraceRun/IssuePREdge/Landing），禁止回写 F02/F03
# 表与旧表 qwerty；本地 Git 只读访问，全部对象由冻结 SHA 定位。
# =====================================================================

class ChangeAnalysisRun(models.Model):
    """一次修复前后代码分析任务。同一 (trace_run, rule_version, input_digest)
    复用同一运行；SUCCESS 结果只读，重复执行不重建。"""
    STATES = ["PENDING", "RUNNING", "SUCCESS", "FAILED"]

    trace_run = models.ForeignKey(
        TraceRun, on_delete=models.PROTECT, related_name="change_analysis_runs")
    rule_version = models.CharField(max_length=32)
    # 冻结的工具链版本（python/radon），口径变更即视为新算法版本
    tool_versions = models.JSONField(default=dict)
    # 输入指纹：合格输入记录（PR/SHA/Issue 映射）规范化 JSON 的 SHA-256
    input_digest = models.CharField(max_length=64)
    state = models.CharField(max_length=16, default="PENDING")
    error = models.TextField(blank=True)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(state__in=[
                    "PENDING", "RUNNING", "SUCCESS", "FAILED"]),
                name="change_analysis_run_valid_state"),
            models.UniqueConstraint(
                fields=["trace_run", "rule_version", "input_digest"],
                name="uniq_change_analysis_run_input"),
        ]

    def clean(self):
        from django.core.exceptions import ValidationError
        if self.state not in self.STATES:
            raise ValidationError({"state": f"invalid state: {self.state}"})


class ChangeSet(models.Model):
    """一个 PR 的修复前后净变更范围（F03 落地边界 + 差异汇总指标）。"""
    MERGE_STRATEGIES = ["MERGE", "SQUASH", "REBASE", "UNKNOWN"]

    run = models.ForeignKey(
        ChangeAnalysisRun, on_delete=models.CASCADE, related_name="changesets")
    pr_number = models.PositiveIntegerField()
    # 实际差异边界：落地提交首个的第一父（合并前基线）与末个落地提交
    base_sha = models.CharField(max_length=40)
    head_sha = models.CharField(max_length=40)
    # 落地提交列表（与 F03 Landing.landed_commits 一致的只读拷贝）
    landed_commits = models.JSONField(default=list, blank=True)
    # 同一 PR 关联的全部 Issue 编号（多 Issue 只计一次变更，保留全部映射）
    issue_numbers = models.JSONField(default=list, blank=True)
    merge_strategy = models.CharField(max_length=16, default="UNKNOWN")
    # 汇总指标：changed_functions 只计 MODIFIED/ADDED/DELETED/RENAMED
    changed_files = models.PositiveIntegerField(default=0)
    added_lines = models.PositiveIntegerField(default=0)
    deleted_lines = models.PositiveIntegerField(default=0)
    churn = models.PositiveIntegerField(default=0)
    changed_functions = models.PositiveIntegerField(default=0)
    added_functions = models.PositiveIntegerField(default=0)
    deleted_functions = models.PositiveIntegerField(default=0)
    matched_functions = models.PositiveIntegerField(default=0)
    # F04.1 分层计数：全部文本、生产、测试、其他（文档/配置/生成/第三方）
    total_files = models.PositiveIntegerField(default=0)
    total_churn = models.PositiveIntegerField(default=0)
    production_files = models.PositiveIntegerField(default=0)
    production_added_lines = models.PositiveIntegerField(default=0)
    production_deleted_lines = models.PositiveIntegerField(default=0)
    production_churn = models.PositiveIntegerField(default=0)
    production_changed_functions = models.PositiveIntegerField(default=0)
    test_files = models.PositiveIntegerField(default=0)
    test_churn = models.PositiveIntegerField(default=0)
    test_changed_functions = models.PositiveIntegerField(default=0)
    other_files = models.PositiveIntegerField(default=0)
    other_churn = models.PositiveIntegerField(default=0)
    error_reason = models.TextField(blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["run", "pr_number"], name="uniq_changeset_pr"),
            models.CheckConstraint(
                condition=models.Q(merge_strategy__in=[
                    "MERGE", "SQUASH", "REBASE", "UNKNOWN"]),
                name="changeset_valid_strategy"),
        ]

    def clean(self):
        from django.core.exceptions import ValidationError
        if self.merge_strategy not in self.MERGE_STRATEGIES:
            raise ValidationError({"merge_strategy": "invalid strategy"})


class FileChange(models.Model):
    """单文件变更：路径、类型、双侧 SHA、LOC/SLOC 与分析状态。

    LOC/SLOC 缺失侧为 null（绝不填零）；BINARY/NON_PYTHON 不产出 LOC/SLOC。
    """
    CHANGE_TYPES = [
        "MODIFIED", "ADDED", "DELETED", "RENAMED", "BINARY", "NON_PYTHON",
    ]
    ANALYSIS_STATUSES = [
        "OK", "SKIPPED_BINARY", "SKIPPED_NON_PYTHON",
        "READ_ERROR", "AST_ERROR",
    ]

    changeset = models.ForeignKey(
        ChangeSet, on_delete=models.CASCADE, related_name="files")
    path = models.TextField()
    # RENAMED 时保留旧路径（NON_PYTHON/BINARY 的重命名同样保留）；其余为空
    old_path = models.TextField(blank=True)
    change_type = models.CharField(max_length=16)
    before_sha = models.CharField(max_length=40, blank=True)
    after_sha = models.CharField(max_length=40, blank=True)
    # 差异统计（git diff-tree -M --numstat 口径；BINARY 计 0）
    added_lines = models.PositiveIntegerField(default=0)
    deleted_lines = models.PositiveIntegerField(default=0)
    before_loc = models.PositiveIntegerField(null=True, blank=True)
    after_loc = models.PositiveIntegerField(null=True, blank=True)
    before_sloc = models.PositiveIntegerField(null=True, blank=True)
    after_sloc = models.PositiveIntegerField(null=True, blank=True)
    # F04.1 文件分层（core/file_category.py，规则版本 file-category-1）
    file_category = models.CharField(max_length=16, default="OTHER")
    # F04.1 逐旧文件最大块 CC（radon blocks：函数/类）与最大函数 CC；缺失为 null
    before_max_block_cc = models.PositiveIntegerField(null=True, blank=True)
    before_max_function_cc = models.PositiveIntegerField(null=True, blank=True)
    analysis_status = models.CharField(max_length=24, default="OK")
    failure_reason = models.TextField(blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["changeset", "path", "old_path"],
                name="uniq_file_change"),
            models.CheckConstraint(
                condition=models.Q(change_type__in=[
                    "MODIFIED", "ADDED", "DELETED", "RENAMED",
                    "BINARY", "NON_PYTHON"]),
                name="file_change_valid_type"),
            models.CheckConstraint(
                condition=models.Q(analysis_status__in=[
                    "OK", "SKIPPED_BINARY", "SKIPPED_NON_PYTHON",
                    "READ_ERROR", "AST_ERROR"]),
                name="file_change_valid_analysis_status"),
            models.CheckConstraint(
                condition=models.Q(file_category__in=[
                    "PRODUCTION", "TEST", "DOCUMENTATION", "CONFIGURATION",
                    "GENERATED", "VENDORED", "OTHER"]),
                name="file_change_valid_category"),
        ]

    def clean(self):
        from django.core.exceptions import ValidationError
        if self.change_type not in self.CHANGE_TYPES:
            raise ValidationError({"change_type": "invalid type"})
        if self.analysis_status not in self.ANALYSIS_STATUSES:
            raise ValidationError({"analysis_status": "invalid status"})


class FunctionChange(models.Model):
    """函数级变更：限定名、位置、类型、匹配方式与双侧度量。

    CC/LOC/SLOC 缺失侧（新增/删除函数）为 null，绝不填零。
    """
    CHANGE_TYPES = [
        "MODIFIED", "ADDED", "DELETED", "RENAMED", "UNCHANGED", "UNMATCHED",
    ]
    MATCH_METHODS = ["P1", "P2", "UNMATCHED"]

    file = models.ForeignKey(
        FileChange, on_delete=models.CASCADE, related_name="functions")
    # 限定名：模块.类.方法（嵌套类/嵌套函数以点连接）；P1/P2 匹配比较不含
    # 模块前缀的局部限定名（文件重命名会改变模块名）
    qualified_name = models.TextField()
    # 所属类限定链（嵌套类以点连接）；模块级函数为空
    class_name = models.CharField(max_length=255, blank=True)
    decorators = models.JSONField(default=list, blank=True)
    # 起止行（含 def 行、不含装饰器行）；缺失侧为 null，绝不填零
    start_line_before = models.PositiveIntegerField(null=True, blank=True)
    end_line_before = models.PositiveIntegerField(null=True, blank=True)
    start_line_after = models.PositiveIntegerField(null=True, blank=True)
    end_line_after = models.PositiveIntegerField(null=True, blank=True)
    # 以后侧为准；新增/删除函数取唯一一侧
    is_async = models.BooleanField(default=False)
    change_type = models.CharField(max_length=16)
    match_method = models.CharField(max_length=16)
    before_cc = models.PositiveIntegerField(null=True, blank=True)
    after_cc = models.PositiveIntegerField(null=True, blank=True)
    before_loc = models.PositiveIntegerField(null=True, blank=True)
    after_loc = models.PositiveIntegerField(null=True, blank=True)
    before_sloc = models.PositiveIntegerField(null=True, blank=True)
    after_sloc = models.PositiveIntegerField(null=True, blank=True)
    # F04.1：源文本（含装饰器）是否变化、可执行逻辑（去 docstring 的 AST）是否变化；
    # 单侧（ADDED/DELETED/UNMATCHED）不适用时为 null
    text_changed = models.BooleanField(null=True, blank=True)
    logic_changed = models.BooleanField(null=True, blank=True)
    unmatched_reason = models.CharField(max_length=32, blank=True, default="")

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["file", "qualified_name", "change_type",
                        "start_line_before", "start_line_after"],
                name="uniq_function_change"),
            models.CheckConstraint(
                condition=models.Q(change_type__in=[
                    "MODIFIED", "ADDED", "DELETED", "RENAMED",
                    "UNCHANGED", "UNMATCHED"]),
                name="function_change_valid_type"),
            models.CheckConstraint(
                condition=models.Q(match_method__in=["P1", "P2", "UNMATCHED"]),
                name="function_change_valid_match_method"),
        ]

    def clean(self):
        from django.core.exceptions import ValidationError
        if self.change_type not in self.CHANGE_TYPES:
            raise ValidationError({"change_type": "invalid type"})
        if self.match_method not in self.MATCH_METHODS:
            raise ValidationError({"match_method": "invalid method"})

# =====================================================================
# F06–F08 快照、产物与任务编排模型（docs/F06-F08-handoff.md、F08-development.md）
# 只新增表，不修改 F01–F05 既有表语义；所有时间为 UTC。
# =====================================================================

class ImmutableRecordError(Exception):
    """已发布记录不可修改 / 删除（快照与产物只追加）。"""


class AnalysisSnapshot(models.Model):
    """冻结的分析快照：绑定一次采集/追踪/代码分析/研究结果及其受控产物副本。

    发布后不可修改（save 更新或 delete 均抛 ImmutableRecordError）；F06 历史版本、
    比较与交付包通过 Artifact 追加，不修改快照本体。输入相同（input_key）复用。
    """
    SOURCES = ["REAL", "FIXTURE", "LEGACY"]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    source = models.CharField(max_length=16, default="REAL")
    # 规范仓库 slug（owner/name，小写）
    repository = models.CharField(max_length=201)
    window_start = models.DateTimeField()
    window_end = models.DateTimeField()
    git_anchor_sha = models.CharField(max_length=64, blank=True, default="")
    # 本机 Git 对象目录（仅服务端内部使用，禁止导出到交付包）
    git_path = models.CharField(max_length=520, blank=True, default="")
    # 历史 run ID 保持整数（FIXTURE/LEGACY 无对应 ORM 行时可为空）
    collection_run_id = models.IntegerField(null=True, blank=True)
    trace_run_id = models.IntegerField(null=True, blank=True)
    change_run_id = models.IntegerField(null=True, blank=True)
    f04_input_digest = models.CharField(max_length=64, blank=True, default="")
    f05_input_digest = models.CharField(max_length=64, blank=True, default="")
    # 模块版本字典，如 {"f03":"F03/1.4","f04":"F04/1.1","f05":"F05/1.2",
    # "stats_method":"F05-stats-3","file_category":"file-category-1"}
    versions = models.JSONField(default=dict, blank=True)
    # 资格原样传递（tier / main_statistics_allowed / mode / legacy_replay / gates / audit）
    qualification = models.JSONField(default=dict, blank=True)
    # 采集缺口与完整性摘要（trace gaps、history completeness 等）
    coverage = models.JSONField(default=dict, blank=True)
    # 受控副本清单摘要（所有登记产物 path/bytes/sha256 的规范化 JSON 的 SHA-256）
    manifest_sha256 = models.CharField(max_length=64)
    # 输入身份：source/repo/window/anchor/run ids/versions/digests 的规范化 SHA-256
    input_key = models.CharField(max_length=64, unique=True)
    created = models.DateTimeField(default=timezone.now)
    published_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(source__in=["REAL", "FIXTURE", "LEGACY"]),
                name="snapshot_valid_source"),
            models.CheckConstraint(
                condition=models.Q(window_end__gt=models.F("window_start")),
                name="snapshot_valid_window"),
        ]

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ImmutableRecordError("已发布快照不可修改")
        slug = (self.repository or "").strip()
        if slug != slug.lower() or "/" not in slug:
            from django.core.exceptions import ValidationError
            raise ValidationError({"repository": "规范仓库 slug 必须为小写 owner/name"})
        if self.window_end <= self.window_start:
            from django.core.exceptions import ValidationError
            raise ValidationError({"window_end": "窗口结束必须晚于开始（UTC 半开区间）"})
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ImmutableRecordError("已发布快照不可删除")

    def __str__(self):
        return f"{self.repository}@{self.window_start:%Y-%m-%d}..{self.window_end:%Y-%m-%d} [{self.id}]"


class Artifact(models.Model):
    """快照的受控产物：版本化只追加，路径为快照根目录下的相对路径。

    同一 (snapshot, kind, revision) 唯一；文件名在同一 section/revision 内唯一。
    """
    SECTIONS = ["trace", "changes", "research", "history", "comparison",
                "bundle", "report", "cases"]
    VISIBILITIES = ["PUBLIC", "INTERNAL"]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    snapshot = models.ForeignKey(
        AnalysisSnapshot, on_delete=models.PROTECT, related_name="artifacts")
    section = models.CharField(max_length=16)
    kind = models.CharField(max_length=48)
    revision = models.PositiveIntegerField(default=1)
    # 受控相对路径（相对快照目录），如 trace/v1/summary.json
    path = models.CharField(max_length=255)
    filename = models.CharField(max_length=160)
    bytes = models.BigIntegerField()
    sha256 = models.CharField(max_length=64)
    schema = models.CharField(max_length=48, blank=True, default="")
    content_type = models.CharField(max_length=64, default="application/octet-stream")
    visibility = models.CharField(max_length=16, default="PUBLIC")
    created = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["snapshot", "kind", "revision"], name="uniq_artifact_kind_revision"),
            models.UniqueConstraint(
                fields=["snapshot", "path"], name="uniq_artifact_path"),
            models.CheckConstraint(
                condition=models.Q(section__in=[
                    "trace", "changes", "research", "history", "comparison",
                    "bundle", "report", "cases"]),
                name="artifact_valid_section"),
        ]

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ImmutableRecordError("产物只追加，不可修改")
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ImmutableRecordError("产物只追加，不可删除")


class PipelineJob(models.Model):
    """统一后台任务：ANALYZE / REGISTER / EXPORT / HISTORY 共用。"""
    KINDS = ["ANALYZE", "REGISTER", "EXPORT", "HISTORY"]
    STATES = ["QUEUED", "RUNNING", "SUCCESS", "PARTIAL", "FAILED",
              "WAITING_RATE_LIMIT", "INTERRUPTED"]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    kind = models.CharField(max_length=16, default="ANALYZE")
    request_id = models.CharField(max_length=64, unique=True)
    # 规范化 spec 与其 SHA-256（同 request_id 不同 spec 摘要 → 冲突）
    spec = models.JSONField(default=dict)
    spec_digest = models.CharField(max_length=64)
    repo = models.CharField(max_length=201, blank=True, default="")
    window_start = models.DateTimeField(null=True, blank=True)
    window_end = models.DateTimeField(null=True, blank=True)
    profile = models.CharField(max_length=32, blank=True, default="")
    state = models.CharField(max_length=24, default="QUEUED", db_index=True)
    stage = models.CharField(max_length=32, default="QUEUED")
    attempt = models.PositiveIntegerField(default=1)
    lease_owner = models.CharField(max_length=64, blank=True, default="")
    heartbeat = models.DateTimeField(null=True, blank=True)
    retry_at = models.DateTimeField(null=True, blank=True)
    error_code = models.CharField(max_length=64, blank=True, default="")
    # 脱敏错误文本（禁止凭据、完整本地路径、原始响应）
    error = models.TextField(blank=True, default="")
    progress_done = models.PositiveIntegerField(default=0)
    progress_total = models.PositiveIntegerField(default=0)
    result = models.JSONField(default=dict, blank=True)
    snapshot = models.ForeignKey(
        AnalysisSnapshot, null=True, blank=True, on_delete=models.PROTECT,
        related_name="jobs")
    created = models.DateTimeField(auto_now_add=True)
    updated = models.DateTimeField(auto_now=True)
    started = models.DateTimeField(null=True, blank=True)
    finished = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(kind__in=[
                    "ANALYZE", "REGISTER", "EXPORT", "HISTORY"]),
                name="pipeline_job_valid_kind"),
            models.CheckConstraint(
                condition=models.Q(state__in=[
                    "QUEUED", "RUNNING", "SUCCESS", "PARTIAL", "FAILED",
                    "WAITING_RATE_LIMIT", "INTERRUPTED"]),
                name="pipeline_job_valid_state"),
        ]

    def __str__(self):
        return f"{self.kind} {self.id} {self.state}"


class PipelineStep(models.Model):
    """任务阶段记录：重试保留旧 attempt 记录，不覆盖历史。"""
    STATES = ["PENDING", "RUNNING", "SUCCESS", "PARTIAL", "FAILED",
              "SKIPPED", "WAITING_RATE_LIMIT", "INTERRUPTED"]

    job = models.ForeignKey(PipelineJob, on_delete=models.CASCADE, related_name="steps")
    stage = models.CharField(max_length=32)
    attempt = models.PositiveIntegerField(default=1)
    state = models.CharField(max_length=24, default="PENDING")
    input_digest = models.CharField(max_length=64, blank=True, default="")
    output_digest = models.CharField(max_length=64, blank=True, default="")
    upstream_ids = models.JSONField(default=dict, blank=True)
    progress_done = models.PositiveIntegerField(default=0)
    progress_total = models.PositiveIntegerField(default=0)
    error_code = models.CharField(max_length=64, blank=True, default="")
    error = models.TextField(blank=True, default="")
    started = models.DateTimeField(null=True, blank=True)
    finished = models.DateTimeField(null=True, blank=True)
    updated = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["job", "stage", "attempt"], name="uniq_pipeline_step"),
            models.CheckConstraint(
                condition=models.Q(state__in=[
                    "PENDING", "RUNNING", "SUCCESS", "PARTIAL", "FAILED",
                    "SKIPPED", "WAITING_RATE_LIMIT", "INTERRUPTED"]),
                name="pipeline_step_valid_state"),
        ]
