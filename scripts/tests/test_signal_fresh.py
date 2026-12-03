"""B339 option C: OpenCelliD's latest export merged with the 2024 snapshot (signal_cov.Fresh).

signal_cov.py lives in the Trail Buddy add-on (from golden-repo, git-ignored here): skipped
where it is not checked out.
"""

import gzip
import io
import json
import os
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
ADDON = os.path.normpath(os.path.join(HERE, "..", "..", "addons", "trailbuddy"))
if not os.path.exists(os.path.join(ADDON, "signal_cov.py")):
    pytest.skip("signal_cov.py not here (golden-repo file)", allow_module_level=True)
sys.path.insert(0, ADDON)
import signal_cov as s  # noqa: E402

HEAD = (
    "radio,mcc,net,area,cell,unit,lon,lat,range,samples,changeable,created,updated,averageSignal\n"
)


class _Body(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        pass


def _export(rows):
    body = HEAD + "".join(rows)
    return gzip.compress(body.encode())


def _opener(snaps, blob):
    def op(req, timeout=0):
        if "/api/datasets/" in req.full_url:
            return _Body(
                json.dumps([{"type": "directory", "path": f"raw/{n}"} for n in snaps]).encode()
            )
        return _Body(blob)

    return op


def _rows(n):
    # n cells around Kaş (36.2 N, 29.6 E) and one in Copenhagen
    out = [f"LTE,286,1,100,{i},0,29.6{i % 10},36.2{i % 10},2000,5,1,0,0,0\n" for i in range(n)]
    return out + ["LTE,238,1,5,7,0,12.57,55.68,1000,9,1,0,0,0\n"]


def test_merge_takes_the_export_for_a_cell_in_both():
    old = [
        [36.0, 29.0, "LTE", 1000, 2, "LTE:286:1:100:1"],
        [36.1, 29.1, "GSM", 1000, 2, "GSM:286:2:5:9"],
    ]
    new = [[36.05, 29.05, "LTE", 3000, 40, "LTE:286:1:100:1"]]
    got = s.merge(old, new)
    assert [c[5] for c in got] == ["GSM:286:2:5:9", "LTE:286:1:100:1"]
    assert got[1][3] == 3000  # the export's place and range


def test_merge_keeps_old_cells_without_an_id():
    assert s.merge([[1.0, 2.0, "LTE", 0, 0]], []) == [[1.0, 2.0, "LTE", 0, 0]]


def test_cell_id_from_tile_floats():
    assert s.cell_id("LTE", 286.0, 1.0, 45307.0, 3715.0) == "LTE:286:1:45307:3715"
    assert s.cell_id("LTE", None, 1, 2, 3) == ""


def test_refresh_splits_into_squares_and_tiles_find_them(tmp_path, monkeypatch):
    monkeypatch.setattr(s.Fresh, "FLUSH_ROWS", 7)  # several gzip members per square
    monkeypatch.setattr(s.Fresh, "MIN_ROWS", 100)
    f = s.Fresh(str(tmp_path), _opener(["2026-09-01", "2026-10-06"], _export(_rows(1000))))
    assert f.refresh() is True
    assert f.snap == "2026-10-06"
    sq = f.square(36, 29)
    assert len(sq) == 1000 and sq[0][2] == "LTE" and sq[0][5].startswith("LTE:286:1:100:")
    assert len(f.square(55, 12)) == 1
    x, y = s._xy(55.68, 12.57)
    assert [c[5] for c in f.tile(x, y)] == ["LTE:238:1:5:7"]
    assert f.refresh() is False  # checked a moment ago


def test_a_cut_off_export_keeps_the_one_in_use(tmp_path, monkeypatch):
    f = s.Fresh(str(tmp_path), _opener(["2026-10-06"], _export(_rows(10))))
    with pytest.raises(s.SignalError):
        f.refresh()
    assert f.snap is None
    assert not (tmp_path / "2026-10-06").exists()


def test_cells_drop_tiles_merged_with_another_export():
    class F:
        snap = "2026-10-06"

        def tile(self, x, y):
            return [[1.0, 2.0, "LTE", 1000, 3, "LTE:1:1:1:1"]]

    c = s.Cells(fresh=F())
    c.tiles = {"1,1": [[0.0, 0.0, "GSM", 0, 0]]}
    c.snap = None
    c._header = lambda: {}
    c._entry = lambda tid: None
    c.load([(1, 1)])
    assert c.tiles["1,1"] == [[1.0, 2.0, "LTE", 1000, 3, "LTE:1:1:1:1"]]
    assert c.snap == "2026-10-06"
