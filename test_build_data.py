"""Made-up listings that check which bikes stay on the dashboard. Free: no scraping, no internet.

Run:  python -m pytest test_build_data.py
"""
import importlib.util
import json
from pathlib import Path

import pytest

if importlib.util.find_spec("settings"):      # don't need anyone's private area to run these
    import settings
    settings.load_config = lambda *a: json.loads((Path(__file__).parent / "config.json").read_text(encoding="utf-8"))

import build_data as b


@pytest.fixture(autouse=True)
def hunt(monkeypatch):
    monkeypatch.setattr(b, "CFG", {"price_min": 100, "price_max": 6000, "require_any": "", "distance_unit": "mi",
                                   "models": [{"name": "Honda CRF", "match": r"\bcrf"}, {"name": "Yamaha YZ", "match": r"\byz"}]})
    monkeypatch.setattr(b, "HOME", (40.0, -100.0))
    monkeypatch.setattr(b, "MAX_KM_AWAY", 200)
    monkeypatch.setattr(b, "EXCLUDE", r"^[^\n]*\btao ?tao\b")


def ad(id, title, desc="", price=1000):
    return {"id": id, "listingTitle": title, "description": {"text": desc}, "listingPrice": {"amount": price}, "locationText": {"text": "Sampletown"},
            "location": {"latitude": 40.1, "longitude": -100.1}, "listingPhotos": [{"image": {"uri": "x"}}], "itemUrl": "x"}


MARKET = [ad(f"m{i}", f"{2010 + i} Honda CRF250R", f"Runs great, {3000 - 200 * i} miles", 2400 + 200 * i) for i in range(8)]


def build(*ads):
    return {r["id"][3:]: r for r in b.build_rows(MARKET + list(ads), [])}


def labels(r, key):
    return [lab for lab, _ in r[key]]


@pytest.mark.parametrize("words, label", [
    ("Parts only", "Parts only"), ("selling for parts or repair", "Parts only"), ("motor is seized", "Engine trouble"),
    ("needs a top end", "Engine trouble"), ("Not running", "Not running"), ("Won\u2019t start, no spark", "Not running"),
    ("ran when parked", "Not running"), ("Project bike", "Project"), ("missing plastics", "Missing parts"),
    ("was wrecked", "Crash damage"), ("crashed, bent forks", "Crash damage"), ("totaled by insurance", "Crash damage"),
    ("front end damage", "Crash damage"), ("no motor, rolling chassis", "Missing parts"), ("selling as parts", "Parts only"), ("clutch slips", "Gearbox / clutch"), ("needs carb cleaned", "Carb / fuel")])
def test_broken_bikes_stay_and_are_labelled(words, label):
    r = build(ad("x", "2014 Honda CRF250R", words, 900))["x"]
    assert label in labels(r, "faults") and r["risk"] == "lo" and r["pick"]


def test_cheap_and_no_reading_bikes_stay():
    rows = build(ad("nokm", "2013 Honda CRF250R", "Runs good", 2500), ad("cheap", "2013 Yamaha YZ85", "Runs good", 450))
    assert rows["nokm"]["km"] is None and rows["nokm"]["fair"] and rows["nokm"]["reading"] == ""
    assert rows["cheap"]["fair"] is None and not rows["cheap"]["pick"]       # only one YZ: shown, just not priced


def test_bike_with_no_year_stays_unpriced():
    r = build(ad("x", "Honda CRF250R", "Not running", 300))["x"]
    assert r["year"] is None and r["fair"] is None and "Not running" in labels(r, "faults") and not r["pick"]


def test_unwanted_brand_still_dropped():
    assert "x" not in build(ad("x", "2014 Tao Tao CRF copy", "not running", 200))


@pytest.mark.parametrize("words", ["never crashed, no leaks or rust", "doesn't need any work", "crash bars and new piston fitted",
                                   "has not been wrecked", "price dropped", "never been in an accident", "no engine issues"])
def test_good_news_is_not_a_fault(words):
    assert build(ad("x", "2014 Honda CRF250R", words, 2500))["x"]["faults"] == []


def test_a_no_before_a_comma_does_not_hide_the_next_fault():
    assert {"Not running", "Engine trouble"} <= set(labels(build(ad("x", "2014 Honda CRF250R", "no start, seized"))["x"], "faults"))


@pytest.mark.parametrize("words, label", [
    ("bike was stolen and recovered", "Possibly stolen"), ("no VIN on frame", "Possibly stolen"), ("still has a lien", "Money owing"),
    ("I still owe on it", "Money owing"),
    ("deposit required to hold", "Scam warning signs"), ("pay with gift cards", "Scam warning signs")])
def test_risky_ads_are_flagged_and_never_picked(words, label):
    r = build(ad("x", "2014 Honda CRF250R", f"Not running. {words}", 700))["x"]
    assert label in labels(r, "flags") and r["risk"] != "lo" and not r["pick"]


@pytest.mark.parametrize("words, label", [("no title", "No title"), ("bill of sale only", "No title"), ("salvage title", "Written off / salvage")])
def test_title_problems_are_flagged_but_can_be_parted_out(words, label):
    r = build(ad("x", "2014 Honda CRF250R", f"Crashed, parts bike. {words}", 700))["x"]
    assert label in labels(r, "flags") and label.lower() in r["why"] and r["pick"]
    stolen = build(ad("x", "2014 Honda CRF250R", f"Crashed, parts bike. {words}, no VIN", 700))["x"]
    assert "Possibly stolen" in labels(stolen, "flags") and not stolen["pick"]


@pytest.mark.parametrize("words", ["clean title, no liens", "lien release in hand", "not stolen", "lien free", "title in hand"])
def test_clean_paperwork_is_not_flagged(words):
    assert build(ad("x", "2014 Honda CRF250R", words, 2500))["x"]["flags"] == []


def test_too_cheap_only_when_nothing_explains_it():
    rows = build(ad("odd", "2014 Honda CRF250R", "Runs perfect", 500), ad("bust", "2014 Honda CRF250R", "Seized", 500),
                 ad("theft", "2014 Honda CRF250R", "No VIN", 500))
    assert "Too cheap, ask why" in labels(rows["odd"], "flags") and rows["odd"]["risk"] == "md"
    assert "Too cheap, ask why" not in labels(rows["bust"], "flags")
    assert rows["theft"]["risk"] == "hi"                                     # being cheap must not soften a worse warning


def test_broken_bike_at_nearly_full_price_is_not_a_pick():
    assert not build(ad("x", "2014 Honda CRF250R", "Seized motor", 3000))["x"]["pick"]


@pytest.mark.parametrize("text, want", [
    ("3,200 miles", "3,200 mi"), ("12k miles", "12,000 mi"), ("8500 km", "8,500 km"), ("mileage: 4100", "4,100 mi"), ("22k on it", "22,000 mi"),
    ("85 hours", "85 hrs"), ("about 40.5 hrs on bike", "40.5 hrs"), ("hours: 120", "120 hrs"), ("20 hours on new top end", "20 hrs since rebuild"),
    ("5 hrs since rebuild, 90 hours total", "90 hrs · 5 hrs since rebuild"), ("1,500 miles, 60 hrs", "1,500 mi · 60 hrs"),
    ("200 miles away", ""), ("does 100 km/h", ""), ("within 150 miles", ""), ("2 hours drive", ""), ("oil every 5 hours", ""), ("paid $20k", ""),
    ("300 miles on new top end", "")])
def test_readings(text, want):
    km, hours, since, unit = b.usage_from(text)
    assert b.reading_label(dict(km=km, hours=hours, since=since, unit=unit)) == want


@pytest.mark.parametrize("sub, want", [("13K miles", "13,000 mi"), ("13K km", "8,080 mi"), ("850 miles", "850 mi"), ("1 mile", "")])
def test_facebook_search_subtitle(sub, want):
    x = dict(ad("x", ""), marketplace_listing_title="2014 Honda CRF250R", custom_sub_titles_with_rendering_flags=[{"subtitle": sub}],
             listing_price={"amount": 2500}, primary_listing_photo={"photo_image_url": "x"})
    del x["listingTitle"]
    n = b.norm_fb(x)
    n.update(lat=40.1, lng=-100.1)
    b_norm = b.norm_fb
    b.norm_fb = lambda r: n
    try:
        assert b.build_rows([x], [])[0]["reading"] == want
    finally:
        b.norm_fb = b_norm
