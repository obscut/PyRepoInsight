def samples_for(run):
    for c in run.commits.select_related("link").prefetch_related("files").order_by("pk"):
        scores = [f.metrics["max_cc"] for f in c.files.all()
                  if f.status == "ok" and f.metrics.get("max_cc") is not None]
        yield c, max(scores, default=None)
