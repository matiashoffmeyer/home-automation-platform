"""Trail Buddy's BRouter profile: hiking-mountain with roads pushed hard down (user 2026-12-02).

brouter_profile.py lives in the Trail Buddy add-on (from golden-repo, git-ignored here): skipped
where it is not checked out.
"""

import io
import json
import os
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
ADDON = os.path.normpath(os.path.join(HERE, "..", "..", "addons", "trailbuddy"))
if not os.path.exists(os.path.join(ADDON, "brouter_profile.py")):
    pytest.skip("brouter_profile.py not here (golden-repo file)", allow_module_level=True)
sys.path.insert(0, ADDON)
import brouter_profile as bp  # noqa: E402

STOCK = """---context:way
assign ispaved or surface=paved surface=asphalt
assign isunpaved not or surface= ispaved
assign costfactor
  max 1.0 rawcost

assign downhillcostfactor
  max 1.0 rawcost
assign uphillcostfactor
  max 1.0 rawcost
---context:node
"""


class _Body(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        pass


def test_patch_adds_the_penalty_to_all_three_costs_after_ispaved():
    out = bp.patch(STOCK)
    assert out.count("add tb_road_penalty") == 3
    assert out.index("assign isunpaved") < out.index("assign tb_road_penalty")
    assert out.index("assign tb_road_penalty") < out.index("assign costfactor")


def test_patch_refuses_a_changed_stock_profile():
    with pytest.raises(bp.ProfileError):
        bp.patch(STOCK.replace("assign uphillcostfactor", "assign upcost"))


def test_profile_uploads_once_and_falls_back_to_stock_when_refused():
    calls = []

    def ok(req, timeout=0):
        calls.append(req.full_url)
        if req.full_url.endswith(".brf"):
            return _Body(STOCK.encode())
        assert b"tb_road_penalty" in req.data
        return _Body(json.dumps({"profileid": "custom_42"}).encode())

    p = bp.Profile(opener=ok)
    assert p.name() == "custom_42" and p.name() == "custom_42"
    assert len(calls) == 2  # kept, not uploaded per leg
    assert p.name(renew=True) == "custom_42" and len(calls) == 4

    def refused(req, timeout=0):
        if req.full_url.endswith(".brf"):
            return _Body(STOCK.encode())
        return _Body(json.dumps({"error": "ParseException"}).encode())

    p = bp.Profile(opener=refused)
    assert p.name() == bp.BASE
    p.open = ok
    assert p.name() == bp.BASE  # waits RETRY_S before trying again
