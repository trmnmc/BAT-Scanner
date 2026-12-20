"""The offline pipeline run adds Top Picks blocks (fixtures + committed comps; no network)."""

import json

from scraper.__main__ import main


def _run(tmp_path, *extra):
    out = tmp_path / "auctions.json"
    code = main(["--offline", "--out", str(out), "--no-history", *extra])
    assert code == 0
    return json.loads(out.read_text())


def test_offline_run_adds_pick_blocks(tmp_path):
    snap = _run(tmp_path)
    live = [a for a in snap["auctions"] if a.get("ends_at")]
    assert live
    for a in live:
        assert a["pick"]["model_version"] == "picks.1"
        assert isinstance(a["pick"]["eligible"], bool)
    assert not any("Top Picks" in w for w in snap["warnings"])


def test_missing_model_means_no_picks_and_a_warning(tmp_path):
    snap = _run(tmp_path, "--picks-model", str(tmp_path / "nope.json"))
    assert all("pick" not in a for a in snap["auctions"])
    assert any("Top Picks" in w for w in snap["warnings"])


def test_a_failing_picks_pass_never_stops_the_run(tmp_path, monkeypatch):
    from scraper import picks

    def boom(*a, **k):
        raise RuntimeError("bad model")
    monkeypatch.setattr(picks, "evaluate", boom)
    snap = _run(tmp_path)
    assert all("pick" not in a for a in snap["auctions"])
    assert any("Top Picks" in w and "failed" in w for w in snap["warnings"])
