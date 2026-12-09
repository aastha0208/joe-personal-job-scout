from joe.models import PostingFacts, Profile, Quoted, Requirement
from joe.rules import allowed_outcomes, nearest_allowed, run_gates

PROFILE = Profile.load("data/profile.example.yaml")  # Halifax NS, remote only, floor C$170K


def facts(arr=None, loc=None, days=None, cmax=None, cur=None, reqs=()):
    return PostingFacts(
        work_arrangement=Quoted(value=arr, quote=arr),
        eligible_locations=Quoted(value=loc, quote=loc),
        office_days_per_week=Quoted(value=days, quote=days),
        comp_max=cmax, comp_currency=cur,
        requirements=[Requirement(text=t, must_have=m, quote=t) for t, m in reqs],
    )


def gates(**kw):
    g = run_gates(facts(**kw), PROFILE)
    return {k: v.status for k, v in g.items()}, allowed_outcomes(g)


def test_remote_canada_passes_everything():
    s, allowed = gates(arr="remote", loc="Remote (United States | Canada)", cmax=205000, cur="CAD")
    assert s == {"location": "pass", "office_days": "pass", "compensation": "pass", "avoided_work": "pass"}
    assert allowed == ["APPLY", "EXPLORE", "SKIP"]


def test_hybrid_elsewhere_is_skip_only():
    s, allowed = gates(arr="hybrid", loc="Toronto, ON", days="3")
    assert s["location"] == "fail" and s["office_days"] == "fail"
    assert allowed == ["SKIP"]


def test_remote_us_only_fails_location():
    s, allowed = gates(arr="remote", loc="Remote - United States")
    assert s["location"] == "fail"
    assert allowed == ["SKIP"]


def test_canada_limited_to_other_provinces_fails():
    # e.g. "we hire in Canada only in BC, ON and QC"
    s, _ = gates(arr="remote", loc="Canada (BC, ON, QC only)")
    assert s["location"] == "fail"


def test_remote_without_location_caps_at_explore():
    s, allowed = gates(arr="remote", loc=None)
    assert s["location"] == "unknown"
    assert allowed == ["EXPLORE", "SKIP"]


def test_unstated_arrangement_is_unknown():
    s, allowed = gates()
    assert s["location"] == "unknown" and s["office_days"] == "unknown"
    assert "APPLY" not in allowed


def test_comp_below_floor_caps_but_doesnt_skip():
    s, allowed = gates(arr="remote", loc="Canada", cmax=150000, cur="CAD")
    assert s["compensation"] == "fail"
    assert allowed == ["EXPLORE", "SKIP"]


def test_usd_band_is_converted():
    s, _ = gates(arr="remote", loc="Canada", cmax=140000, cur="USD")  # ≈ C$189K > 170K
    assert s["compensation"] == "pass"


def test_no_band_does_not_cap():
    s, allowed = gates(arr="remote", loc="Canada")
    assert s["compensation"] == "unknown"
    assert "APPLY" in allowed


def test_avoided_work_only_counts_must_haves():
    s, _ = gates(arr="remote", loc="Canada", reqs=[("PhD in computer science", False)])
    assert s["avoided_work"] == "pass"
    s, allowed = gates(arr="remote", loc="Canada", reqs=[("PhD in computer science", True)])
    assert s["avoided_work"] == "fail" and allowed == ["EXPLORE", "SKIP"]


def test_nearest_allowed_steps_toward_caution():
    assert nearest_allowed("APPLY", ["EXPLORE", "SKIP"]) == "EXPLORE"
    assert nearest_allowed("APPLY", ["SKIP"]) == "SKIP"
    assert nearest_allowed("EXPLORE", ["SKIP"]) == "SKIP"
    assert nearest_allowed("SKIP", ["SKIP"]) == "SKIP"


def test_home_city_with_unstated_arrangement_passes():
    """Regression: 'Based out of Halifax' failed for a candidate in Halifax (treated as remote-limited-to)."""
    s, allowed = gates(loc="Based out of Halifax")
    assert s["location"] == "pass" and "EXPLORE" in allowed
    assert gates(arr="remote", loc="Remote - Nova Scotia only")[0]["location"] == "pass"
    assert gates(loc="Based out of Calgary")[0]["location"] == "fail"  # elsewhere still fails


def test_home_city_hybrid_allowance_uses_maximum_required_days():
    constraints = PROFILE.constraints.model_copy(update={"home_city_hybrid_max_office_days_per_week": 4})
    profile = PROFILE.model_copy(update={"constraints": constraints})
    cases = [
        ("hybrid", "Halifax, NS", "3-4", "pass"),
        ("hybrid", "Halifax", "4 to 5", "fail"),
        ("hybrid", "Sydney, NS", "3", "fail"),
        ("hybrid", "Toronto, ON", "3", "fail"),
        ("hybrid", None, "3-4", "unknown"),
        ("hybrid", "Halifax", None, "unknown"),
        ("onsite", "Halifax", None, "fail"),
    ]
    for arrangement, location, days, expected in cases:
        result = run_gates(facts(arrangement, location, days), profile)
        assert result["office_days"].status == expected
        if expected == "pass":
            assert "APPLY" in allowed_outcomes(result)
