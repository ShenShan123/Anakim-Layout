"""Blinding, measured waveform targets and paired scoring for the modality pilot."""

import json
from types import SimpleNamespace

import pytest

from benchmarks import agent_modalities as study


def test_raw_trace_key_uses_true_time_grid_and_scored_window(tmp_path):
    runs = []
    for name, points, mean in [
        ("p", [(11, 1), (11.8, 1), (12, 1)], 1),
        ("c", [(11, 1.000060), (11.3, 1.000048), (12, 1.000020)], 1.00004),
    ]:
        directory = tmp_path / name
        runs.append(directory)
        post = directory / "post"
        post.mkdir(parents=True)
        study.write(directory / "result.json", dict(gds_sha256=name*64, post_high_v=mean))
        (post / "functional.cir").write_text("tran 1n 12n 0 1n\nlet trace0 = v(out)\n")
        (post / "traces.dat").write_text("".join(f"{t}e-9 {v}\n" for t, v in points))
    samples, key, hashes = study._samples(*runs)
    assert samples == pytest.approx(list(range(60, 19, -4)))
    assert key == pytest.approx(dict(crossing_ns=11.5, mean_uv=40))
    assert hashes == [study.file_hash(d / "post/traces.dat") for d in runs]
    study.write(runs[-1] / "result.json", dict(gds_sha256="c"*64, post_high_v=2))
    with pytest.raises(ValueError, match="scored high"):
        study._samples(*runs)


def test_choose_under_area_cap_and_find_first_regression():
    def frame(i, wire, area, tt, ss):
        return dict(frame=i, wire_nm=wire, area_um2=area, max_error_v={"TT": tt, "SS": ss})

    menu = [frame(0, 900, 20, 3, 9), frame(1, 600, 20, 6, 4), frame(2, 700, 21, 1, 2)]
    assert study._decisions(menu) == dict(regression_frame=2, increase_nm=100, winner=1, worst_corner="TT")


@pytest.fixture()
def packs(tmp_path, monkeypatch):
    # A renderer-independent fixture tests the transport and aggregation.
    manifest = tmp_path / "manifest.json"
    study.write(manifest, {})
    session = SimpleNamespace(design=SimpleNamespace(design_id="test"), store=SimpleNamespace(manifest=manifest))
    menu = [dict(frame=i, wire_nm=wire, area_um2=3, max_error_v={"TT": error})
            for i, (wire, error) in enumerate(((80, 5), (100, 4), (70, 7)))]
    frames = [SimpleNamespace(plan={"gds_sha256": f"{i:064d}"}) for i in range(3)]
    geometry = dict(trunk_net="A", riser_net="B", contact=False, cut_layer="via2", contact_y_nm=40)
    monkeypatch.setattr(study, "_validated", lambda s: (frames, menu, ["a", "b", "c"]))
    monkeypatch.setattr(study, "_geometry", lambda f: ([], geometry))
    monkeypatch.setattr(study, "_samples", lambda a, b: ([], dict(mean_uv=4, crossing_ns=11.6), []))
    monkeypatch.setattr(study, "_visuals", lambda *args: ((k, k) for k in list(study.CONDITIONS)[1:]))
    monkeypatch.setattr(study, "_png", lambda data, p: p.write_text(data))
    root = tmp_path / "study"
    study.prepare(session, root)
    key = study.read(root / "study.json")["key"]
    rows = [dict(condition=name, seed=seed, model="test", answer=key.copy(), seconds=1, retries=0)
            for name in study.CONDITIONS for seed in (1, 2)]
    return root, rows


def test_identical_prompts_and_matched_conditions(packs):
    root, rows = packs
    prompts = []
    for condition, images in study.CONDITIONS.items():
        folder = root / "packs" / condition
        prompts.append((folder / "prompt.json").read_bytes())
        assert {p.stem for p in folder.glob("*.png")} == set(images)
    assert len(set(prompts)) == 1 and "key" not in json.loads(prompts[0])
    assert len({study.file_hash(p) for p in (root / "packs").glob("*/aligned.png")}) == 1
    rows[0]["answer"].update(contact=0, mean_uv=4.26)
    rows[1]["answer"].update(crossing_ns=11.609)
    outcome = study.score(root, rows)
    assert outcome["results"][1]["structured"]["score"] == len(study.QUESTIONS)-2
    assert outcome["summary"]["aligned"]["wins"] == outcome["summary"]["aligned"]["ties"] == 1
    assert outcome["summary"]["sections"]["ties"] == 2
    assert outcome["summary"]["sections"]["totals"]["seconds"] == 2
    assert outcome["summary"]["sections"]["totals"]["cost_usd"] is None
    assert outcome["summary"]["sections"]["totals"]["image_bytes"] > 0
    assert outcome["summary"]["structured"]["totals"]["image_bytes"] == 0


def test_incomplete_unpaired_and_changed_packs_rejected(packs):
    root, rows = packs
    with pytest.raises(ValueError, match="all five"):
        study.score(root, rows[:-1])
    with pytest.raises(ValueError, match="duplicate"):
        study.score(root, rows + rows[:1])
    with pytest.raises(ValueError, match="same model"):
        study.score(root, [dict(rows[0], model="other")] + rows[1:])
    with pytest.raises(ValueError, match="cost"):
        study.score(root, [dict(rows[0], cost_usd=-1)] + rows[1:])
    (root / "packs/video/video.png").write_text("different evidence")
    with pytest.raises(ValueError, match="modified pack"):
        study.score(root, rows)
