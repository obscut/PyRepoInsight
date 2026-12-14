import csv
from core.research import describe
from .reporting import samples_for
from django.http import HttpResponse
from django.shortcuts import render, get_object_or_404
from django.views.decorators.http import require_GET

from .models import AnalysisRun


@require_GET
def dashboard(request):
    runs = AnalysisRun.objects.select_related("repository").order_by("-pk")
    run = get_object_or_404(runs, pk=request.GET["run"]) if request.GET.get("run", "").isdigit() else runs.first()
    samples, groups = [], []
    if run and run.state == "SUCCESS":
        samples = list(samples_for(run))
        groups = [(k, n, valid, score if score is not None else "\u2014")
                  for k, n, valid, score in describe(samples)]
    return render(request, "index.html", dict(runs=runs[:20], run=run, samples=samples, groups=groups))


@require_GET
def export(request, pk):
    run = get_object_or_404(AnalysisRun, pk=pk, state="SUCCESS")
    response = HttpResponse(content_type="text/csv; charset=utf-8",
                            headers={"Content-Disposition": f'attachment; filename="run-{pk}.csv"'})
    response.write("\ufeff")
    out = csv.writer(response)
    keys = "loc functions classes imports loops branches depth max_cc mi volume".split()
    out.writerow(["repo", "month", "issue", "pr", "grade", "kind", "sha", "parent", "merge",
                  "old_path", "path", "change", "status", *keys])

    def safe(value):
        return "'" + value if value.lstrip().startswith(("=", "+", "-", "@")) else value

    for c in run.commits.select_related("link").prefetch_related("files").order_by("pk"):
        for f in c.files.all():
            out.writerow([safe(run.repository.slug), c.month, c.link.issue, c.link.pr, c.link.grade,
                          c.kind, c.sha, c.parent, c.merge, safe(f.old_path), safe(f.path),
                          f.change, f.status, *(f.metrics.get(k) for k in keys)])
    return response
