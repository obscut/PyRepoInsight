import csv
import hashlib
import json
from dataclasses import replace
from datetime import date
from zipfile import ZipFile

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from analysis.models import AnalysisRun
from core.research import Cohort, compare
from demo import build

ONE = Cohort("test/one", 1, date(2025, 1, 1), date(2026, 1, 1),
             "b" * 64, "SUCCESS", True, 40, 4)
TWO = replace(ONE, repository="test/two", run_id=2)


@pytest.mark.parametrize("change", [
    dict(repository="test/one"), dict(run_id=1), dict(complete=False),
    dict(state="FAILED"), dict(start=ONE.end), dict(end=date(2026, 2, 1)),
    dict(protocol="a" * 64), dict(confirmed=41), dict(total=-1), dict(confirmed=True)
])
def test_gate(change):
    with pytest.raises(ValueError):
        compare([ONE, replace(TWO, **change)])


def test_rates():
    with pytest.raises(ValueError):
        compare([ONE])
    a, b = compare([ONE, replace(TWO, total=0, confirmed=0)])
    assert a["per_100"] == 10 and b["per_100"] is None
    assert compare([ONE, replace(TWO, confirmed=0)])[1]["per_100"] == 0


@pytest.mark.django_db
def test_package(tmp_path, client):
    repo, path = build(tmp_path)
    call_command("analyze", repo, path)
    run = AnalysisRun.objects.get()
    out = tmp_path / "dataset.zip"
    call_command("dataset", run.pk, out)
    with ZipFile(out) as z:
        meta = json.loads(z.read("metadata.json"))
        assert meta["complete"] is False and meta["window"] is None
        assert meta["source_sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
        assert set(z.namelist()) == set(meta["sha256"]) | {"metadata.json"}
        for name, digest in meta["sha256"].items():
            assert hashlib.sha256(z.read(name)).hexdigest() == digest
            assert b"Closes #" not in z.read(name)
        summary = list(csv.reader(z.read("summary.csv").decode().splitlines()))
        assert summary[1:] == [["bug", "1", "1", "2"], ["feature", "1", "1", "1"]]
        assert client.get("/").context["groups"] == [("bug", 1, 1, 2), ("feature", 1, 1, 1)]
    with pytest.raises(CommandError):
        call_command("dataset", run.pk, out)
    run.state = "FAILED"
    run.save()
    with pytest.raises(CommandError):
        call_command("dataset", run.pk, tmp_path / "failed.zip")
