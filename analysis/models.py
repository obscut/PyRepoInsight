from django.db import models


class Repository(models.Model):
    slug = models.CharField(max_length=201, unique=True)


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
