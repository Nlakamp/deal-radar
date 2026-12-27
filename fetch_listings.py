"""Step 1 of 2: pull every listing for your hunt from Facebook Marketplace and Gumtree, via Apify.

Reads config.json + config.local.json. Needs your Apify token in a file called .env (APIFY_TOKEN=...).
No Facebook login is used, ever: Apify's official Marketplace scraper reads public listings.

Spend safety (please don't remove these):
  * It works out the worst-case cost BEFORE starting and refuses to run if that's over budget_usd.
  * Every run is started with a hard spend cap that Apify itself enforces (maxTotalChargeUsd).
  * It prints the real cost at the end.

Facebook search results have no description, so faults mentioned only in the ad text are invisible. After the
search, a second pass buys the full ad for the most promising listings only (facebook.full_ads in config.json,
default 0 = off, because it has not been tested on a real run yet).

Run:  python fetch_listings.py           (asks before spending)
      python fetch_listings.py --yes     (no question)
Writes raw/fb.json and raw/gt.json.
"""
import json
import math
import os
import re
import statistics
import sys
import time
import urllib.parse
from pathlib import Path

import requests

from settings import load_config

HERE = Path(__file__).resolve().parent
API = "https://api.apify.com/v2"
FB_ACTOR = "apify~facebook-marketplace-scraper"   # official Apify actor, pay per listing
GT_ACTOR = "memo23~gumtree-cheerio"               # Gumtree AU/UK/SA, pay per result
FB_PER_ITEM = 0.0062                              # US$ per listing on the free plan (check the actor's Pricing tab)
FB_DETAILS = 0.0062                               # US$ extra per listing for the "Listing details" add-on (free plan)
FB_FULL_AD = FB_PER_ITEM + FB_DETAILS             # opening one ad later pays for the listing again, plus its details
FULL_ADS_DEFAULT = 0                              # off until one paid single-ad run has proved it works
GT_PER_ITEM = 0.00175                             # US$ per result


def token():
    env = HERE / ".env"
    if env.exists():
        for line in env.read_text(encoding="utf-8").splitlines():
            if line.startswith("APIFY_TOKEN="):
                return line.split("=", 1)[1].strip().strip('"')
    if os.environ.get("APIFY_TOKEN"):
        return os.environ["APIFY_TOKEN"]
    sys.exit("No Apify token. Make a file called .env in this folder containing:  APIFY_TOKEN=your_token_here")


def start(actor, run_input, cap_usd, tok):
    r = requests.post(f"{API}/acts/{actor}/runs", params={"token": tok, "maxTotalChargeUsd": round(cap_usd, 2)},
                      json=run_input, timeout=60)
    r.raise_for_status()
    return r.json()["data"]


def wait(run, tok, label):
    while True:
        d = requests.get(f"{API}/actor-runs/{run['id']}", params={"token": tok}, timeout=60).json()["data"]
        if d["status"] in ("SUCCEEDED", "FAILED", "ABORTED", "TIMED-OUT"):
            items = requests.get(f"{API}/datasets/{d['defaultDatasetId']}/items", params={"token": tok, "clean": 1}, timeout=120).json()
            cost = d.get("usageTotalUsd") or 0
            print(f"  {label}: {d['status']}, {len(items)} listings, US${cost:.2f}")
            return items, cost
        time.sleep(10)


FAULT_WORDS = (r"not running|non[- ]?runn|won'?t (start|run|idle)|doesn'?t (start|run)|no spark|seized|blown|knock|"
               r"\bparts?\b|project|repair|broken|\bas[- ]is\b|needs|\bfix|mechanic|rebuil|no title|salvage")
PLACEHOLDER_PRICE = 50                            # "$1" ads: the real price is hidden, so cheapness means nothing


def will_be_dropped(title, price, cfg):
    """True if build_data.py would throw this listing out on its title and price alone, so its full ad is wasted money."""
    if re.search(cfg.get("exclude") or r"$^", title, re.I):
        return True
    group = next((m for m in cfg.get("models", []) if re.search(m["match"], title.lower())), {})
    if cfg.get("exclude_brands") and not group.get("any_brand") and re.search(cfg["exclude_brands"], title, re.I):
        return True
    return price > group.get("price_max", cfg["price_max"] * 1.2)


def pick_for_full_ad(items, cfg, limit):
    """The listings most worth paying to read: a fault hinted at in the title first, then the cheapest for its search."""
    pool, seen = [], set()
    for x in items:
        title = x.get("marketplace_listing_title") or ""
        price = float((x.get("listing_price") or {}).get("amount") or 0)
        lid = str(x.get("id") or "")
        if not lid or lid in seen or x.get("is_sold") or price < PLACEHOLDER_PRICE or will_be_dropped(title, price, cfg):
            continue
        seen.add(lid)
        pool.append((x.get("_query"), lid, title, price))
    typical = {q: statistics.median(p for q2, _, _, p in pool if q2 == q) for q in {row[0] for row in pool}}
    pool.sort(key=lambda r: (not re.search(FAULT_WORDS, r[2], re.I), r[3] / typical[r[0]]))
    return [lid for _, lid, _, _ in pool[:limit]]


def fetch_full_ads(ids, tok):
    """Full ad text for these listing ids. A failure here never loses the search that was already paid for."""
    urls = [{"url": f"https://www.facebook.com/marketplace/item/{i}/"} for i in ids]
    cap = math.ceil(len(ids) * FB_FULL_AD * 100) / 100
    try:
        run = start(FB_ACTOR, {"startUrls": urls, "resultsLimit": len(ids), "includeListingDetails": True}, cap, tok)
        items, cost = wait(run, tok, "Facebook full ads")
    except (requests.RequestException, KeyError, ValueError) as e:
        # Never print the exception text: it contains the request URL, which contains the token.
        print(f"  Couldn't read the full ads ({type(e).__name__}). Carrying on with titles only; check the spend in Apify.")
        return [], 0.0
    wanted, ads = set(ids), []
    for x in items:
        m = re.search(r"/item/(\d+)", x.get("itemUrl") or "")
        lid = m.group(1) if m else str(x.get("id") or "")
        if lid in wanted and x.get("listingTitle") and (x.get("description") or {}).get("text"):
            ads.append({**x, "id": lid})
    print(f"  Read the full text of {len(ads)} of {len(ids)} ads.")
    return ads, cost


def main():
    cfg = load_config()
    tok = token()
    fb, gt = cfg["facebook"], cfg["gumtree"]
    fb_n = fb["results_per_query"] * len(fb["queries"])
    gt_n = gt["max_items"] if gt.get("enabled") else 0
    full_n = min(max(0, int(fb.get("full_ads", FULL_ADS_DEFAULT))), fb_n)
    worst = fb_n * FB_PER_ITEM + full_n * FB_FULL_AD + gt_n * GT_PER_ITEM
    print(f"Worst case: {fb_n} Facebook (+ full ad text for {full_n}) + {gt_n} Gumtree listings = about US${worst:.2f} (your budget: US${cfg['budget_usd']:.2f})")
    if worst > cfg["budget_usd"]:
        sys.exit("Over budget. Lower results_per_query / full_ads / max_items in config.json, or raise budget_usd.")
    if "--yes" not in sys.argv and input("Go ahead? (y/n) ").strip().lower() != "y":
        sys.exit("Stopped, nothing spent.")

    (HERE / "raw").mkdir(exist_ok=True)
    total = 0.0
    fb_items = []
    for q in fb["queries"]:
        url = (f"https://www.facebook.com/marketplace/{fb['city_slug']}/search/?minPrice={cfg['price_min']}"
               f"&maxPrice={cfg['price_max']}&exact=false&query={urllib.parse.quote(q)}")
        run = start(FB_ACTOR, {"startUrls": [{"url": url}], "resultsLimit": fb["results_per_query"], "includeListingDetails": False},
                    fb["results_per_query"] * FB_PER_ITEM * 1.2 + 0.05, tok)
        items, cost = wait(run, tok, f"Facebook '{q}'")
        fb_items += [{**x, "_query": q} for x in items]
        total += cost
    (HERE / "raw" / "fb.json").write_text(json.dumps(fb_items, ensure_ascii=False), encoding="utf-8")

    ids = pick_for_full_ad(fb_items, cfg, full_n)
    if ids:
        ads, cost = fetch_full_ads(ids, tok)
        total += cost
        # Added alongside the search rows: build_data.py prefers the copy that has a description.
        (HERE / "raw" / "fb.json").write_text(json.dumps(fb_items + ads, ensure_ascii=False), encoding="utf-8")

    gt_items = []
    if gt.get("enabled"):
        run = start(GT_ACTOR, {"gumtreeSearchRegion": gt["region"], "gumtreeSearchCategoryId": gt["category_id"],
                               "gumtreeSearchLocationId": gt["location_id"], "gumtreeSearchKeywords": gt["keywords"],
                               "gumtreeSearchMinPrice": cfg["price_min"], "gumtreeSearchMaxPrice": cfg["price_max"],
                               "maxItems": gt["max_items"], "includeListingDetails": True, "includePhoneDetails": False,
                               "enrichEmails": False, "gumtreeSearchSort": "most_recent"},
                    gt["max_items"] * GT_PER_ITEM * 1.2 + 0.05, tok)
        gt_items, cost = wait(run, tok, "Gumtree")
        total += cost
    (HERE / "raw" / "gt.json").write_text(json.dumps(gt_items, ensure_ascii=False), encoding="utf-8")
    print(f"Done. {len(fb_items)} Facebook + {len(gt_items)} Gumtree listings saved to raw/. Real cost: US${total:.2f}")
    print("Next:  python build_data.py")


if __name__ == "__main__":
    main()
