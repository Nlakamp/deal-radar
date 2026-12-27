"""Step 2 of 2: turn the raw listings into your Deal Radar dashboard.

Reads config.json + config.local.json + raw/fb.json + raw/gt.json (from fetch_listings.py). For every listing it works out:
  year, model, km, price, distance from your home, a fair market price (fitted on THIS data: price vs
  year + km, per model), the value of the aftermarket accessories, what's broken (kept and labelled, never
  hidden), red flags such as stolen, money owing or scam wording,
  a score out of 10, and Claude's top picks. Photos are saved locally because Facebook photo links expire.

Run:  python build_data.py      then open index.html in your browser.
Free: no paid APIs. (Distance for some Facebook listings uses OpenStreetMap's free geocoder, slowly, politely.)
"""
import io
import json
import math
import re
import sys
from datetime import date
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import requests
from PIL import Image

import profit
from settings import load_config

HERE = Path(__file__).resolve().parent
CFG = load_config()
RAW = HERE / "raw"
THUMBS = HERE / "thumbs"
HOME = (CFG["home"]["lat"], CFG["home"]["lng"])
MAX_KM_AWAY = CFG["radius_km"]

EXTRAS = [  # (regex, label, est. used value) — rough resale value of the add-on. GUESSES, not researched prices
    (r"\b(fmf|yoshimura|pro circuit|akrapovic|vance (&|and) hines|two brothers|aftermarket exhaust|slip[- ]?on)\b", "Exhaust", 150),
    (r"\b(race tech|re-?valved|ohlins|öhlins|(rebuilt|upgraded|aftermarket) (suspension|forks?|shock))\b", "Suspension", 200),
    (r"big bore|(new|fresh) top ?end|\bhot cams?\b", "Engine work", 200),
    (r"\b(jet kit|power commander|fuel controller|fuel programmer)\b", "Fuelling", 80),
    (r"(new|fresh) (tires?|tyres?)", "New tyres", 100),
    (r"(new|fresh) (chain|sprockets?)", "New chain", 60),
    (r"\b(pro ?taper|renthal)\b", "Handlebars", 40),
    (r"skid ?plate|bash ?plate", "Skid plate", 40),
    (r"saddle ?bags?|panniers?", "Luggage", 100),
    (r"(spare|extra|box of) parts", "Spare parts", 100),
    (r"(extra|spare|second) (set of )?(wheels?|rims?)", "Spare wheels", 150),
]
FAULTS = [  # (regex, short label, severity 1-3) — things you can fix or part out. Labelled, never hidden.
    (r"\bparts only|\bfor parts\b|\bparts (?:bike|or repair)|\bpart(?:ing|ed)?[- ]out\b|\bwrecking\b|\bdonor (?:bike|car)|\bparts machine\b|\b(?:whole or|sell(?:ing)? (?:it )?(?:for|as)) parts\b", "Parts only", 3),
    (r"\bneeds? (?:an? )?(?:new |full |complete )*(?:engine|motor|gearbox|transmission|top[- ]end|bottom[- ]end|piston|rings|crank|rebuil[dt])"
     r"|\bblown\b(?! (?:fork|seal|shock|fuse|bulb))|\bseized\b|\blocked up\b|\b(?:engine|motor|rod) knock|\bknocking\b|\b(?:no|low) compression"
     r"|\bspun bearing|\bbad (?:engine|motor|top[- ]end|bottom[- ]end)|\bblows? smoke|\bburn(?:s|ing) oil", "Engine trouble", 3),
    (r"\bnot (?:currently )?(?:running|starting)|\bnon[- ]?run(?:ning|ner)|\bisn't running|\bno (?:start|spark)\b"
     r"|\b(?:won't|doesn't|does not|will not|wouldn't|can't get it to|hasn't) (?:currently )?(?:run|start|turn over|crank|fire)\b|\bran when parked|\blast ran\b",
     "Not running", 3),
    (r"\bmissing\b(?! (?:an? |the )?(?:title|paper|vin))|\bincomplete\b|\bbasket case|\bin (?:boxes|pieces)\b|\brolling chassis\b|\b(?:no|without (?:an? )?|minus (?:the )?) ?(?:engine|motor)\b(?! (?:issue|problem|knock|noise|light|leak|trouble|work|damage))|\b(?:disassembled|taken apart)\b", "Missing parts", 2),
    (r"\bcrash(?:ed)?\b(?![- ]?(?:bar|guard|cage|protect|pad))|\bwreck(?:ed)?\b|\blaid (?:it )?(?:down|over)\b|\btotall?ed\b|\baccidents?\b|\bsmashed\b|\b(?:front|rear)[- ]end damage|\bcrash damage|\b(?:been|was|got) dropped"
     r"|\bbent (?:fork|frame|bar|handle|rim|wheel|sub)|\bcracked (?:frame|case|engine)", "Crash damage", 2),
    (r"\b(?:jumps|pops) out of|\bclutch (?:slips|is slipping|issue|problem)|\bslipping clutch|\bneeds? (?:a )?(?:new )?clutch|\bstuck in gear"
     r"|\b(?:won't|doesn't) shift|\b(?:gearbox|transmission) (?:issue|problem)", "Gearbox / clutch", 2),
    (r"\belectrical (?:issue|problem|fault|gremlin)|\b(?:needs? (?:a )?(?:new )?|bad |dead )(?:battery|stator|cdi|wiring|starter)", "Electrical", 2),
    (r"engine light|limp mode", "Warning light", 2),
    (r"\bproject\b|\bas[- ]is\b|\bmechanic'?s? special|\bfixer", "Project", 2),
    (r"\bneeds? (?:a |the )?carb|\bcarb(?:uretor)? (?:needs|issue|problem|is clogged)|\bclogged carb|\bfuel pump (?:is )?(?:bad|out|issue)", "Carb / fuel", 2),
    (r"\bleak(?:s|ing|y)?\b|\bblown (?:fork )?seal", "Leaks", 1),
    (r"\brust(?:y|ed)?\b", "Rust", 1),
    (r"unregistered|\bnot registered|no rego|unrego|deregistered|expired (?:tags|registration|rego)", "Not registered", 1),
    (r"\bneeds? (?:new )?(?:tyres|tires)|\bneeds? (?:some |a little |a bit of |minor )?(?:work|tlc|love|fixing|repairs?)\b|minor repairs|\bfor repair\b|\brepairable\b", "Needs work", 1),
]
FLAGS = [  # (regex, short label, severity 1-3) — reasons to be careful or walk away. These stop a listing being a pick, except PAPERWORK.
    (r"\bstolen\b|\bno vin\b|\bvin (?:number )?(?:is |has been )?(?:removed|missing|scratched|ground|filed)"
     r"|\b(?:frame|serial) numbers? (?:is |are |has been )?(?:removed|missing|scratched|ground|filed)", "Possibly stolen", 3),
    (r"\bliens?\b(?! (?:release|has been released|satisf))|\bfinance owing|\bmoney (?:owing|owed)|\bstill owe|\bowed? on it\b|\b(?:under|still on) finance"
     r"|\bencumbered|\bloan (?:on it|balance)|\bpay-?off (?:amount|balance)|\btake over payments", "Money owing", 3),
    (r"\bgift ?cards?\b|western union|moneygram|\bfriends (?:and|&) family|\bdeposit (?:is )?(?:required|first|before|up ?front)|\bpay(?:ment)? (?:first|before)\b"
     r"|\bshipping (?:agent|company)|\bebay (?:protection|buyer)|\bverification code|\bdeploy(?:ed|ment)\b|\bsight unseen|\b(?:no|can't|cannot) (?:be )?view(?:ing|ed)?\b",
     "Scam warning signs", 3),
    (r"\bwritten off|\bwrite-?off|\bwovr\b|\bstatutory\b|\bsalvaged?\b|\b(?:rebuilt|branded) title", "Written off / salvage", 3),
    (r"\bno (?:title|papers|paperwork)\b(?! (?:issue|problem))|\bwithout (?:a )?title|\b(?:lost|missing) (?:the |a )?title|\btitle (?:is |was |got )?(?:lost|missing)"
     r"|\b(?:don't|do not|doesn't|does not) have (?:a |the )?title|\bbill of sale only|\bonly (?:a )?bill of sale", "No title", 2),
    (r"ex[- ]?min(e|ing)|mine site|mine auction|minesite|ex[- ]?driller|driller", "Ex-mine", 3),
    (r"\bfleet\b", "Ex-fleet", 2),
    (r"egr delete|dpf delete|dpf removed|delete kit|\btuned?\b(?![- ]?up)|remap", "Deleted / tuned", 2),
    (r"\bswap\b|swaps|trade for", "Swap ad", 1),
]
PAPERWORK = {"No title", "Written off / salvage"}      # shown in red, but still worth parting out, so still allowed as a pick
GOOD = [(r"full service history|fsh\b|log ?books?|logbook|service history|toyota serviced", "Service history"),
        (r"one owner|1 owner|single owner", "One owner"),
        (r"timing belt (done|replaced|changed)|new timing belt|cambelt (done|replaced)", "Belt done"),
        (r"warranty", "Warranty")]
EXCLUDE = CFG.get("exclude") or r"$^"


def hav(a, b):
    r = 6371
    p1, p2 = math.radians(a[0]), math.radians(b[0])
    dp, dl = p2 - p1, math.radians(b[1] - a[1])
    return 2 * r * math.asin(math.sqrt(math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2))


KM_PER_MILE = 1.609
NUM = r"(?<![\d$.,/:])(\d{1,3}(?:,\d{3})+|\d+(?:\.\d+)?)"
SINCE_REBUILD = (r"^\W{0,3}(?:on it )?(?:since|after|on)\b (?:the |a |an |its |my )?"
                 r"(?:(?:new|fresh|full|complete|engine|motor)\s)*(?:new|fresh|rebuil|top[- ]end|bottom[- ]end|piston|rings|crank|build)")


def usage_from(text):
    """Read wear from the ad: (km or None, engine hours or None, hours since a rebuild or None, unit the ad used)."""
    t = text.lower()
    num = lambda s: float(s.replace(",", ""))
    km = unit = hours = since = None

    def ok(m, before, after):       # skip "50 miles away", "every 3000 km", "100 km/h", "2 hours drive"
        return not re.search(rf"\b(?:{before})\W+(?:the |about |approx )?$", t[max(0, m.start() - 24):m.start()]) \
            and not re.search(rf"^\W{{0,2}}(?:{after})", t[m.end():m.end() + 24])

    found = []
    for m in re.finditer(r"\b(?:odo(?:meter)?|mileage|miles|kms?)(?:\s*[:=]\s*|\s+(?:reads|shows|is)\s+)(\d[\d,]*)(\s?k\b)?\s*(km|mi)?", t):
        u = m.group(3) or ("mi" if m.group(0).startswith("mil") else "km" if m.group(0).startswith("km") else CFG.get("distance_unit", "km"))
        found.append((num(m.group(1)) * (1000 if m.group(2) else 1), u))
    for m in re.finditer(NUM + r"\s?(k)?\s?(kms?|klms?|ks|kilomet(?:re|er)s?|miles?|mi)\b", t):
        if ok(m, "every|within|last|next|each|another|travel|drive|deliver|up to",
              r"/|p/?h\b|per\b|an hour|away|from|radius|range|ago|north|south|east|west|of (?:me|town|here)|or so away|drive|" + SINCE_REBUILD[8:]):
            found.append((num(m.group(1)) * (1000 if m.group(2) else 1), "mi" if m.group(3).startswith("mi") else "km"))
    for m in re.finditer(r"(?<![\d$.,])(\d{2,3})(?:\.\d)?\s?k\b", t):       # "180k": the ad gives no unit
        if int(m.group(1)) >= 20:
            found.append((int(m.group(1)) * 1000, CFG.get("distance_unit", "km")))
    for v, u in found:
        v = v * KM_PER_MILE if u == "mi" else v
        if 100 <= v <= 700000:
            km, unit = int(round(v)), u
            break

    for m in re.finditer(NUM + r"\s?\+?\s?(?:engine |motor |total )?(?:hrs?|hours?)\b|\b(?:hrs|hours)\s*[:=]\s*(\d+)", t):
        v = num(m.group(1) or m.group(2))
        if not 0 < v <= 5000 or not ok(m, "within|last|next|every|each|after|spent|in", r"away|from|drive|notice|of (?:work|labou?r)|per\b|a (?:day|week)|later|ago|north|south|east|west"):
            continue
        if re.search(SINCE_REBUILD, t[m.end():m.end() + 45]):
            since = since or v
        else:
            hours = hours or v
    return km, hours, since, unit


def reading_label(x):
    """What the card shows, in the ad's own unit: '3,200 mi · 85 hrs'."""
    out = []
    if x["km"]:
        out.append(f"{x['km'] / KM_PER_MILE:,.0f} mi" if x["unit"] == "mi" else f"{x['km']:,} km")
    if x["hours"]:
        out.append(f"{x['hours']:g} hrs")
    if x["since"]:
        out.append(f"{x['since']:g} hrs since rebuild")
    return " · ".join(out)


# "no rust", "never been crashed", "doesn't need work", "no leaks or rust" don't count as a fault
NEGATED = (r"\b(?:no|zero|nil|without|free of|not|never|nothing|doesn't|don't|isn't)[ -]+"
           r"(?:(?:any|a|an|the|in|been|is|was|ever|major|known|visible|real|signs? of|engine|motor|oil|electrical|mechanical|\w+ or)[ -]+)*$")


def hit(rx, low):
    return any(not re.search(NEGATED, low[max(0, m.start() - 40):m.start()]) and not re.search(r"^[ -]*free\b", low[m.end():m.end() + 8])
               for m in re.finditer(rx, low))


def model_of(text):
    t = text.lower()
    for m in CFG["models"]:
        if re.search(m["match"], t):
            return m["name"]
    return None


def year_of(text):
    # 1980 to 2029, but not a price ($2000) or an odometer/hours reading (2000 miles)
    m = re.search(r"(?<![$\d.,])\b(19[89]\d|20[0-2]\d)\b(?!\s?(?:kms?|klms?|kilomet|mi\b|miles?|hours?|hrs?|dollars|obo))", text, re.I)
    return int(m.group(1)) if m else None


def norm_fb(x):
    if not x.get("listingTitle") and x.get("marketplace_listing_title"):   # search-results schema
        sub = " ".join(d.get("subtitle", "") for d in (x.get("custom_sub_titles_with_rendering_flags") or []))
        rg = ((x.get("location") or {}).get("reverse_geocode") or {})
        title = x.get("marketplace_listing_title") or ""
        km = None
        m = re.search(r"([\d.,]+)\s*(K)?\s*(km|mi)", sub, re.I)
        if m:
            km = int(float(m.group(1).replace(",", "")) * (1000 if m.group(2) else 1) * (KM_PER_MILE if m.group(3).lower() == "mi" else 1))
        return dict(id="fb_" + str(x["id"]), src="fb", title=title.strip(), desc="", price=float((x.get("listing_price") or {}).get("amount") or 0),
                    lat=None, lng=None, suburb=rg.get("city") or "", region=rg.get("state") or "", img=((x.get("primary_listing_photo") or {}).get("photo_image_url")),
                    url=x.get("listingUrl"), seller="Private", gb="?", fuel=None, km=km, sold=x.get("is_sold"))
    title = x.get("listingTitle") or x.get("customTitle") or ""
    desc = (x.get("description") or {}).get("text") or ""
    loc = x.get("location") or {}
    photos = x.get("listingPhotos") or []
    img = ((photos[0] or {}).get("image") or {}).get("uri") if photos else None
    txt = f"{title}\n{desc}"
    gb = "Auto" if re.search(r"\bauto(matic)?\b", txt, re.I) else "Manual" if re.search(r"\bmanual\b|\b\d ?sp(eed)? man", txt, re.I) else "?"
    return dict(id="fb_" + str(x["id"]), src="fb", title=title.strip(), desc=desc.strip(), price=float((x.get("listingPrice") or {}).get("amount") or 0),
                lat=loc.get("latitude"), lng=loc.get("longitude"), suburb=((x.get("locationText") or {}).get("text") or ""),
                img=img, url=x.get("itemUrl"), seller="Private", gb=gb, fuel=None, km=None, sold=x.get("isSold"))


GEO_CACHE = HERE / "geo_cache.json"


def geocode(city, region=""):
    city = ", ".join(p for p in (city, region, CFG["country"]) if p)      # "Salem" alone could be in any state
    cache = json.loads(GEO_CACHE.read_text()) if GEO_CACHE.exists() else {}
    if city in cache:
        return cache[city]
    import time
    time.sleep(1.1)
    r = requests.get("https://nominatim.openstreetmap.org/search", params={"q": city, "format": "json", "limit": 1},
                     headers={"User-Agent": "deal-radar-starter/1.0 (personal vehicle search)"}, timeout=30).json()
    cache[city] = [float(r[0]["lat"]), float(r[0]["lon"])] if r else None
    GEO_CACHE.write_text(json.dumps(cache, indent=1))
    return cache[city]


def norm_gt(x):
    s = {d["name"]: d["value"] for d in (x.get("summaryInfo") or [])}
    loc = x.get("adLocationData") or {}
    imgs = x.get("images") or []
    odo = re.sub(r"[^\d]", "", s.get("Odometer", "")) or None
    st = s.get("Seller Type", "")
    return dict(id="gt_" + str(x["id"]), src="gt", title=(x.get("title") or "").strip(), desc=(x.get("description") or "").strip(),
                price=float((x.get("adPriceData") or {}).get("amount") or 0), lat=loc.get("latitude"), lng=loc.get("longitude"),
                suburb=loc.get("suburb") or "", img=(imgs[0].get("large") if imgs else None), url=x.get("shareLink"),
                seller="Dealer" if "dealer" in st.lower() else "Private", gb={"Automatic": "Auto", "Manual": "Manual"}.get(s.get("Transmission"), "?"),
                fuel=s.get("Fuel Type"), km=int(odo) if odo else None, sold=False)


def fit(sub, *cols):
    """Straight-line fit of price on the given columns. Returns (predict function, slopes)."""
    X = np.array([[r[c] for c in cols] for r in sub], float)
    y = np.array([r["price"] for r in sub], float)
    mid = X.mean(axis=0)
    slope, *_ = np.linalg.lstsq(X - mid, y - y.mean(), rcond=None)
    return lambda r: y.mean() + float(np.dot(np.array([r[c] for c in cols], float) - mid, slope)), slope


def build_rows(fb, gt):
    """Raw listings in, scored rows out (best first)."""
    rows, seen = [], set()
    fbn = sorted((norm_fb(r) for r in fb), key=lambda r: r["desc"] == "")
    twins = {}
    for x in fbn:                                 # a full ad lacks some fields its search result had (e.g. km)
        first = twins.setdefault(x["id"], x)
        for k in ("km", "img", "suburb", "price"):
            first[k] = first[k] or x[k]
    for x in fbn + [norm_gt(r) for r in gt]:
        if x["id"] in seen or x["sold"]:
            continue
        seen.add(x["id"])
        if x["lat"] is None and x["suburb"]:
            ll = geocode(x["suburb"], x.get("region", ""))
            if ll:
                x["lat"], x["lng"] = ll
        x.setdefault("unit", CFG.get("distance_unit", "km"))
        txt = f"{x['title']}\n{x['desc']}"
        x["model"], x["year"] = model_of(x["title"]) or model_of(x["desc"]), year_of(x["title"]) or year_of(x["desc"])
        if not x["model"] or not x["price"] or not x["lat"] or not x["img"]:
            continue
        if re.search(EXCLUDE, txt, re.I):
            continue
        mc = next(m for m in CFG["models"] if m["name"] == x["model"])
        if CFG.get("exclude_brands") and not mc.get("any_brand") and re.search(CFG["exclude_brands"], txt, re.I):
            continue
        if x["price"] > mc.get("price_max", CFG["price_max"] * 1.2):      # a group can have its own, lower limit
            continue
        if x["year"] and not (mc.get("min_year", 1900) <= x["year"] <= mc.get("max_year", 2100)):
            continue
        if CFG.get("require_any") and not re.search(CFG["require_any"], txt, re.I):
            continue
        if not (CFG["price_min"] * 0.5 <= x["price"] <= CFG["price_max"] * 1.2):
            continue
        km, x["hours"], x["since"], unit = usage_from(txt)
        age = date.today().year - x["year"] if x["year"] else 0      # no year in the ad: kept, shown as "Year unknown"
        if x["km"] and x["km"] < 100 and age >= 3:      # "1 km" on an old bike: a filled-in blank, not a reading
            x["km"] = None
        if not x["km"]:
            x["km"], x["unit"] = km, unit
        x["reading"] = reading_label(x)
        x["dist"] = round(hav(HOME, (x["lat"], x["lng"])))
        if x["dist"] > MAX_KM_AWAY:
            continue
        low = txt.lower().replace("\u2019", "'")
        x["extras"] = [(lab, v) for rx, lab, v in EXTRAS if re.search(rx, low)]
        x["faults"] = [(lab, sev) for rx, lab, sev in FAULTS if hit(rx, low)]
        x["flags"] = [(lab, sev) for rx, lab, sev in FLAGS if hit(rx, low)]
        if x["km"] and age >= 5 and x["km"] < 150 * age:      # could be real on a dirt bike, could be a typo
            x["flags"].append(("Very low reading, check it", 0))
        x["good"] = [lab for rx, lab in GOOD if re.search(rx, low)]
        rows.append(x)

    # fair price per model = what a WORKING one asks: price ~ year + km, or year alone when the ad gives no km.
    # Fitted on clean rows only. Too few to compare, or an unbelievable answer: fair stays None and the listing stays.
    for m in [mc["name"] for mc in CFG["models"]]:
        mine = [r for r in rows if r["model"] == m]
        for r in mine:
            r["fair"] = None
        clean = [r for r in mine if r["year"] and not any(s >= 3 or lab in PAPERWORK for lab, s in r["faults"] + r["flags"])]
        if len(clean) < 6:
            if mine:
                print(f"{m}: only {len(clean)} clean listings, too few for a market price. All {len(mine)} are still shown.")
            continue
        by_year, slope = fit(clean, "year")
        with_km = [r for r in clean if r["km"]]
        by_km = None
        if len(with_km) >= 6:
            by_km, slope = fit(with_km, "year", "km")
        floor = min(r["price"] for r in clean) * 0.5
        for r in (r for r in mine if r["year"]):      # no year, no market price
            v = by_km(r) if by_km and r["km"] else by_year(r)
            r["fair"] = int(round(v / 100) * 100) if v >= max(floor, 50) else None
        print(f"{m}: fair price fitted on {len(clean)} listings. Each year newer adds about ${slope[0]:,.0f}"
              + (f", each extra 10,000 km costs about ${-slope[1] * 10000:,.0f}" if by_km else " (not enough km readings to use them)"))

    for r in rows:
        r["extrasValue"] = min(sum(v for _, v in r["extras"]), 6000)
        r["delta"] = r["fair"] - r["price"] if r["fair"] else None
        sev = sum(s for _, s in r["flags"])
        fault = sum(s for _, s in r["faults"])
        value = max(-1, min(1, r["delta"] / r["fair"] / 0.2)) if r["fair"] else 0      # +-20% of fair = full swing
        s = 6 + value * 2.2 + min(r["extrasValue"], 4000) / 4000 * 0.8 + 0.4 * len(r["good"]) - 0.9 * sev - 0.3 * fault
        s -= max(0, ((r["km"] or 0) - 250000) / 100000) * 0.8
        s -= 0.6 if r["gb"] == "Manual" else 0
        r["score"] = round(max(1, min(9.8, s)), 1)
        danger = sum(s for lab, s in r["flags"] if lab not in PAPERWORK)
        r["risk"] = "hi" if danger >= 3 else "md" if danger >= 1 or (r["km"] or 0) > 300000 else "lo"

    rows.sort(key=lambda r: -r["score"])
    for r in rows:
        # a broken one is cheap for a reason; a "perfect" one at this price needs explaining
        if r["fair"] and r["price"] < 0.65 * r["fair"] and not any(s >= 2 for _, s in r["faults"]) \
                and "Written off / salvage" not in [lab for lab, _ in r["flags"]]:
            r["flags"].append(("Too cheap, ask why", 2))
            r["risk"] = "md" if r["risk"] == "lo" else r["risk"]

    def worth_it(r):      # the more that's wrong, the further under a working one it has to be (up to half price)
        return r["fair"] and r["delta"] > r["fair"] * min(0.5, 0.1 * sum(s for lab, s in r["faults"] + r["flags"] if (lab, s) in r["faults"] or lab in PAPERWORK))

    picks = [r for r in rows if r["risk"] == "lo" and worth_it(r) and (r["km"] or 0) < 320000][:8]
    for r in rows:
        r["pick"] = r in picks
        why = []
        if r["faults"]:
            why.append(r["faults"][0][0].lower())
        why += [lab.lower() for lab, _ in r["flags"] if lab in PAPERWORK]
        if (r["delta"] or 0) > 500:
            why.append(f"${r['delta']:,.0f} under " + ("a working one" if r["faults"] else "market"))
        if r["good"]:
            why.append(r["good"][0].lower())
        if r["extrasValue"] >= 1500:
            why.append(f"${r['extrasValue']:,} of extras")
        if r["dist"] <= 25:
            why.append(f"{r['dist']} km away")
        r["why"] = ", ".join(why[:3])
    return rows


def main():
    fb = json.load(open(RAW / "fb.json", encoding="utf-8"))
    gt = json.load(open(RAW / "gt.json", encoding="utf-8"))
    rows = build_rows(fb, gt)

    THUMBS.mkdir(exist_ok=True)

    def grab(r):
        out = THUMBS / f"{r['id']}.jpg"
        if out.exists():
            return True
        try:
            import subprocess
            b = subprocess.run(["curl", "-s", "-L", "--max-time", "30", "-A", "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36",
                                "-e", "https://www.gumtree.com.au/" if r["src"] == "gt" else "https://www.facebook.com/", r["img"]], capture_output=True).stdout
            im = Image.open(io.BytesIO(b)).convert("RGB")
            im.thumbnail((480, 480))
            im.save(out, "JPEG", quality=78, optimize=True)
            return True
        except Exception:
            return False

    with ThreadPoolExecutor(12) as ex:
        ok = list(ex.map(grab, rows))
    rows = [r for r, k in zip(rows, ok) if k]
    profit.add_profit(rows)       # fix-and-resell vs part-out, sorted by the better one
    profit.choose_picks(rows)

    out = [dict(id=r["id"], src=r["src"], year=r["year"], model=r["model"], title=r["title"][:70], price=int(r["price"]), km=r["km"], reading=r["reading"],
                fair=r["fair"], delta=r["delta"], dist=r["dist"], suburb=r["suburb"], gb=r["gb"], seller=r["seller"],
                extras=[e for e, _ in r["extras"]], extrasValue=r["extrasValue"], faults=[f for f, _ in r["faults"]], flags=[f for f, _ in r["flags"]], good=r["good"],
                score=r["score"], risk=r["risk"], pick=r["pick"], why=r["why"],
                profit=r["profit"], url=r["url"]) for r in rows]
    meta = dict(title=CFG.get("title", "Deal Radar"), home=CFG["home"]["name"], radius=CFG["radius_km"], unit="mi" if CFG.get("distance_unit") == "mi" else "km",
                models=[m["name"] for m in CFG["models"]])
    js = ("// Generated by build_data.py. Re-run it after fetch_listings.py to refresh."+"\n"
          + "window.META = " + json.dumps(meta, ensure_ascii=False) + ";\n"
          + "window.CARS = " + json.dumps(out, ensure_ascii=False) + ";\n")
    (HERE / "data.js").write_text(js, encoding="utf-8")
    print(f"{len(out)} listings on your dashboard ({sum(r['src'] == 'fb' for r in out)} Facebook, {sum(r['src'] == 'gt' for r in out)} Gumtree), {sum(r['pick'] for r in out)} picks. Open index.html")


if __name__ == "__main__":
    main()
