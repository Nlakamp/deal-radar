"""Checks the fix vs part-out sums on made-up bikes. Free: no scraping, no internet.

Run:  python -m pytest test_profit.py
"""
import json

import pytest

import profit


@pytest.fixture
def costs(tmp_path):
    (tmp_path / "profit_costs.json").write_text((profit.HERE / "profit_costs.json").read_text(encoding="utf-8"), encoding="utf-8")
    return profit.load_costs(tmp_path)


def bike(title, desc="", price=700, year=2008, **k):
    return dict(title=title, desc=desc, price=price, year=year, dist=0, risk="lo", why="", **k)


def one(costs, *a, **k):
    return profit.add_profit([bike(*a, **k)], costs)[0]["profit"]


@pytest.mark.parametrize("title, year, kind", [
    ("Honda CRF250R", 2008, "mx250f"), ("Honda CRF250F", 2020, "trail"), ("Honda CRF250L", 2015, "dual"), ("Honda CRF 450R", 2008, "mx450"),
    ("Yamaha YZ250", 2005, "mx250_2t"), ("Yamaha YZ250F", 2005, "mx250f"), ("Kawasaki KX250", 2004, "mx250_2t"), ("Kawasaki KX250", 2021, "mx250f"),
    ("KTM 250 SX", 2015, "mx250_2t"), ("KTM 250 SX-F", 2015, "mx250f"), ("Honda XR100R", 2003, "trail"), ("Honda CRF150R", 2008, "mini_mx"),
    ("Suzuki DRZ400S", 2008, "dual"), ("Honda CBR600RR", 2007, "sport"), ("Harley Sportster 883", 2006, "sportster"), ("Honda Ruckus", 2012, "scooter"),
    ("Taotao 50cc moped", 2019, "moped"), ("Coolster 125 pit bike", 2015, None)])
def test_bike_types(costs, title, year, kind):
    assert profit.bike_type(title, "", year, costs) == kind


@pytest.mark.parametrize("words, faults", [
    ("motor is blown", ["engine"]), ("low compression, won't start", ["top_end"]), ("Won\u2019t start", ["not_running"]), ("no engine", ["no_engine"]),
    ("needs battery and tires", ["tires", "battery"]), ("runs great, no knocking, never crashed", []), ("needs nothing, new clutch", []),
    ("parts only", ["unknown"]), ("parts bike, seized", ["engine"]), ("doesn't need a clutch", [])])
def test_faults(costs, words, faults):
    assert sorted(profit.find_faults(bike("Honda CRF250R", words), costs)) == sorted(faults)


def test_labels_from_build_data_count_but_do_not_override_a_closer_reading(costs):
    assert profit.find_faults(bike("x", "", faults=[("Crash damage", 2)]), costs) == ["crash"]
    assert profit.find_faults(bike("x", "needs a top end", faults=[("Engine trouble", 3)]), costs) == ["top_end"]


@pytest.mark.parametrize("words", ["motor is blown", "runs great", "", "no engine, no title", "won't start"])
def test_the_sums_shown_add_up_to_the_profit(costs, words):
    p = one(costs, "Honda CRF250R", words)
    f, q = p["fix"], p["part"]
    assert f["profit"] == f["resale"] - 700 - p["travel"] - f["prep"] - f["fee"] - f["time"] - sum(r["cost"] for r in f["repairs"])
    assert q["profit"] == sum(x["value"] for x in q["parts"]) - 700 - p["travel"] - q["fees"] - q["shipping"] - q["supplies"] - q["time"]
    assert p["profit"] == max(f["profit"], q["profit"])


def test_best_first_and_unknown_last(costs):
    rows = profit.add_profit([bike("Coolster 125"), bike("Honda CRF250R", "seized", 1500), bike("Honda CRF250R", "seized", 300)], costs)
    assert [r["price"] for r in rows] == [300, 1500, 700] and rows[-1]["profit"] is None


def test_placeholder_price_gets_no_estimate(costs):
    assert one(costs, "Honda CRF250R", price=1) is None


def test_similar_working_bikes_beat_the_book_value(costs):
    market = [bike("Honda CRF250R", "runs great", 2000 + 100 * i, 2008) for i in range(5)] + [bike("Honda CRF250R", "seized", 100)]
    broken = next(r for r in profit.add_profit(market, costs) if r["price"] == 100)
    assert broken["profit"]["fix"]["resale"] == round(2200 * 0.9)


def test_your_own_numbers_win(tmp_path, costs):
    (tmp_path / "my_numbers.json").write_text(json.dumps({"faults": {"engine": {"parts": {"usd": 111}}}, "settings": {"your_time_per_hour": {"value": 10}},
                                                          "my_sales": [{"type": "mx250f", "year": 2009, "price": 3210}]}))
    p = one(profit.load_costs(tmp_path), "Honda CRF250R", "seized")
    assert p["fix"]["resale"] == 3210 and p["fix"]["repairs"][0]["cost"] == 111 and p["fix"]["time"] == 140


def test_every_figure_has_a_real_source_or_is_marked_a_guess(costs):
    def walk(o, path=""):
        if isinstance(o, dict):
            if "usd" in o or "value" in o or "factor" in o:
                assert (o.get("source") in costs["sources"]) != bool(o.get("guess")), path
            for k, v in o.items():
                walk(v, f"{path}/{k}")
        elif isinstance(o, list):
            for i, v in enumerate(o):
                walk(v, f"{path}/{i}")
    walk({k: v for k, v in costs.items() if k != "sources"})


def test_picks_need_the_target_profit_and_low_risk(costs):
    rows = [bike("Honda CRF250R", "won't start", 100), bike("Honda CRF250R", "won't start", 100), bike("Honda CRF250R", "runs great", 5000)]
    rows[1]["risk"] = "hi"
    profit.choose_picks(profit.add_profit(rows, costs))
    assert [r["pick"] for r in rows if r["risk"] == "hi" or r["price"] == 5000] == [False, False] and sum(r["pick"] for r in rows) == 1


def test_no_year_in_the_ad_is_estimated_and_says_so(costs):
    rows = profit.add_profit([bike("Honda CRF250R", "seized", year=None), bike("Honda CRF250R", "runs great", year=2006)], costs)
    p = next(r for r in rows if r["year"] is None)["profit"]
    assert any("assumes 2005" in w for w in p["warn"])
