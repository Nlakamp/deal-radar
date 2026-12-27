"""Loads the search settings: config.json (shared, public) with config.local.json (private, git-ignored) laid on top.

Anything that shows where you live (home, city, distance) belongs in config.local.json, never in config.json.
"""
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def merge(base, extra):
    out = dict(base)
    for k, v in extra.items():
        out[k] = merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def load_config(folder=HERE):
    cfg = json.loads((folder / "config.json").read_text(encoding="utf-8"))
    local = folder / "config.local.json"
    if local.exists():
        cfg = merge(cfg, json.loads(local.read_text(encoding="utf-8")))
    missing = [name for name, ok in [
        ("home.lat and home.lng", cfg["home"].get("lat") is not None and cfg["home"].get("lng") is not None),
        ("country", cfg.get("country")),
        ("facebook.city_slug", cfg["facebook"].get("city_slug")),
        ("gumtree.location_id and category_id", not cfg["gumtree"].get("enabled")
         or (cfg["gumtree"].get("location_id") and cfg["gumtree"].get("category_id"))),
    ] if not ok]
    if missing:
        sys.exit("Your area isn't set up yet, so nothing was searched or spent. Copy config.local.example.json to "
                 "config.local.json and fill in: " + ", ".join(missing))
    return cfg
