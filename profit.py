"""Estimate what each bike would make you, two ways: fixed and resold, or parted out.

build_data.py calls add_profit(rows). Every figure comes from profit_costs.json, where guesses are marked and the rest
name a source. Your own costs and past sales go in my_numbers.json (same layout, not on GitHub) and win over both.

Try it on made-up bikes, free:  python profit.py samples/bikes.json
"""
import json
import re
import statistics
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
KM_PER_MILE = 1.609
MIN_COMPS = 4           # fewer similar bikes than this and the book value is used instead
COMP_YEARS = 3          # "similar" means the same type of bike within this many years
PLACEHOLDER_PRICE = 50  # a "$1" ad hides its real price, so there is no profit to work out
ENGINE_FAULTS = {"no_engine", "engine", "top_end", "not_running", "unknown"}
PARTING = r"\bpart(?:ing|ed)[- ](?:it |this |bike )?out\b"      # the seller may be selling pieces, not the bike
TOO_CHEAP = "Too cheap, ask why"
NAMED = (TOO_CHEAP, "No title", "Written off / salvage")      # picks can have these; the pick says so
NEGATED = r"(?:\bno|\bnever|\bnot|\bnothing|\bwithout|\bzero|\bisn'?t|\bdoesn'?t|\bdon'?t)(?: been| any| have)?\W+$"


def _merge(base, extra):
    for k, v in extra.items():
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            _merge(base[k], v)
            if k not in ("settings", "faults", "bikes") and ("usd" in v or "value" in v):
                base[k].pop("guess", None)
                base[k]["source"] = "your own figure"
        else:
            base[k] = v
    return base


def load_costs(folder=HERE):
    costs = json.loads((folder / "profit_costs.json").read_text(encoding="utf-8"))
    mine = folder / "my_numbers.json"
    return _merge(costs, json.loads(mine.read_text(encoding="utf-8"))) if mine.exists() else costs


def _between(points, year, key):
    """Straight line between the listed years; flat before the first and after the last."""
    points = sorted(points, key=lambda p: p["year"])
    if year <= points[0]["year"]:
        return points[0][key]
    for a, b in zip(points, points[1:]):
        if year <= b["year"]:
            return a[key] + (b[key] - a[key]) * (year - a["year"]) / (b["year"] - a["year"])
    return points[-1][key]


def _says(rx, text):
    return any(not re.search(NEGATED, text[max(0, m.start() - 16):m.start()]) for m in re.finditer(rx, text))


def bike_type(title, desc, year, costs):
    """The title decides. The description only helps when the title names no known bike."""
    for text in (title.lower(), desc.lower()):
        for name, b in costs["bikes"].items():         # a model name that changed meaning, e.g. KX250
            late = b.get("match_from")
            if late and year and year >= late["year"] and re.search(late["match"], text):
                return name
        for name, b in costs["bikes"].items():
            if re.search(b["match"], text):
                return name
    return None


def find_faults(row, costs):
    text = f"{row['title']}\n{row.get('desc') or ''}".lower().replace("\u2019", "'")
    found = [k for k, f in costs["faults"].items() if _says(f["match"], text)]
    covers = lambda k: costs["faults"][k].get("covers", [])
    for label, *_ in (row.get("faults") or []) + (row.get("flags") or []):      # what build_data.py already labelled
        k = costs["fault_labels"].get(label)
        # keep the more exact reading when both name the same trouble ("needs top end" vs "Engine trouble")
        if k and k not in found and not any(k in covers(o) or o in covers(k) for o in found):
            found.append(k)
    covered = {c for k in found for c in covers(k)}
    found = [k for k in found if k not in covered]
    exact = [k for k in found if not costs["faults"][k].get("only_if_alone")]
    return exact if set(exact) - {"no_title", "salvage"} else found


def _repair(key, bike, costs, age):
    """(parts cost, hours, is it a guess) for one fault on one type of bike."""
    f = costs["faults"][key]
    if f.get("parts"):                                 # a flat price, including one you set yourself
        return f["parts"]["usd"], f["hours"], bool(f["parts"].get("guess"))
    if f["cost_from"] == "mix":
        some = [(share, _repair(k, bike, costs, age)) for k, share in f["mix"].items()]
        return sum(s * r[0] for s, r in some), sum(s * r[1] for s, r in some), True
    if f["cost_from"] in ("used_engine", "used_frame"):
        e = bike["parts"][f["cost_from"][5:]]
        return e["usd"] * age + e["ship"], f["hours"], bool(e.get("guess"))
    fig = bike[f["cost_from"]]
    return fig["usd"] * f.get("cost_times", 1), f["hours"], bool(fig.get("guess"))


def _resale(row, year, kind, rows, costs):
    """What this bike would sell for once fixed, and where that number came from."""
    near = lambda y: bool(y) and abs(y - year) <= COMP_YEARS
    ratio = costs["settings"]["resale_sold_vs_asking"]["value"]
    mine = [s["price"] for s in costs["my_sales"] if s["type"] == kind and near(s["year"])]
    if mine:
        return statistics.median(mine), f"your own {len(mine)} past sale{'s' if len(mine) > 1 else ''}", "yours"
    comps = [r["price"] for r in rows if r is not row and r["_kind"] == kind and not r["_broken"] and near(r["year"])
             and r["price"] >= PLACEHOLDER_PRICE]
    if len(comps) >= MIN_COMPS:
        mid = statistics.median(comps)
        return mid * ratio, f"{len(comps)} similar bikes asking about ${mid:,.0f}, less {1 - ratio:.0%}", "comps"
    book = _between(costs["bikes"][kind]["resale"], year, "usd")
    return book, "a rough book value (too few similar bikes for sale)", "book"


def estimate(row, rows, costs):
    kind, faults = row["_kind"], row["_faults"]
    if not kind or (row.get("price") or 0) < PLACEHOLDER_PRICE:
        return None
    bike, fdefs = costs["bikes"][kind], costs["faults"]
    s = {k: v["value"] for k, v in costs["settings"].items()}
    year = row.get("year") or s["year_if_not_stated"]
    age = _between(costs["part_value_by_age"], year, "factor")
    price = round(row["price"])
    travel = round(2 * (row.get("dist") or 0) / KM_PER_MILE * s["travel_per_mile"])

    # Route 1: fix it and sell it whole
    resale, resale_from, basis = _resale(row, year, kind, rows, costs)
    for k in faults:
        resale *= fdefs[k].get("resale_worth", 1)
    repairs, fix_hours = [], 0
    for k in faults:
        cost, hours, guess = _repair(k, bike, costs, age)
        if not s["do_repairs_yourself"]:
            cost += hours * s["shop_rate_per_hour"]
        fix_hours += hours
        if cost:
            repairs.append(dict(label=fdefs[k]["label"], cost=round(cost), guess=guess))
    unknown = not row["_runs"] and not ENGINE_FAULTS & set(faults)      # a crashed bike may have a bad engine too
    if unknown:
        repairs.append(dict(label="Set aside: ad doesn't say if it runs", cost=s["unknown_condition_allowance"], guess=True))
    if s["do_repairs_yourself"]:
        fix_time = fix_hours * s["your_time_per_hour"]
    else:
        fix_hours, fix_time = 0, 0
    resale, fix_fee = round(resale), round(resale * s["resale_fee_rate"])
    fix = resale - fix_fee - price - travel - s["prep_cost"] - sum(r["cost"] for r in repairs) - round(fix_time)

    # Route 2: strip it and sell the parts
    parts, shipping, buyer_shipping, sold = [], 0, 0, 0
    for name, p in bike["parts"].items():
        worth = 1
        for k in faults:
            f = fdefs[k]
            worth *= f.get("engine_worth", 1) if name == "engine" else f.get("others_worth", 1)
            worth *= f.get("part_worth", {}).get(name, 1)
            worth *= f.get("frame_worth", 1) if name == "frame" else 1
        if not worth:
            continue
        value = p["usd"] * age * worth * s["parts_sold_vs_asking"] * s["parts_share_that_sells"]
        parts.append(dict(label=costs["part_labels"][name], value=round(value), guess=bool(p.get("guess"))))
        ship = p["ship"] * s["parts_share_that_sells"]
        shipping += ship * s["parts_shipping_you_pay"]
        buyer_shipping += ship * (1 - s["parts_shipping_you_pay"])
        sold += 1
    revenue = sum(p["value"] for p in parts)
    fees = round((revenue + buyer_shipping) * (1 + s["ebay_buyer_sales_tax"]) * s["parts_fee_rate"] + sold * s["parts_fee_per_order"])
    part_costs = fees + round(shipping) + s["part_out_supplies"]
    part = revenue - part_costs - price - travel - round(s["part_out_hours"] * s["your_time_per_hour"])

    best = "fix" if fix >= part else "part"
    profit = max(fix, part)
    warn = []
    if not row.get("year"):
        warn.append(f"No year in the ad, so this assumes {year}. Ask the seller.")
    if unknown:
        warn.append("The ad doesn't say whether it runs. Ask before you drive out.")
    if basis == "book":
        warn.append("Too few similar bikes to compare, so the resale value is a rough book figure.")
    if {"not_running", "unknown"} & set(faults):
        warn.append("Cause unknown: the repair cost is an average of a carb clean, a top end and a full rebuild.")
    if row["_parting"]:
        warn.append("The seller may be selling parts, not the whole bike. Check what the price covers.")
    if "frame" in faults:
        warn.append("The title follows the frame's VIN. Sort out the paperwork before you swap frames.")
    if {"crash", "heavy_crash"} & set(faults):
        warn.append("Crash damage varies a lot. Look for a bent frame before you buy.")
    if "no_title" in faults:
        warn.append("No title: check the VIN for theft before you buy, even for parts.")
    return dict(partsAd=row["_parting"], asIs=not faults, unsure=unknown, best=best, profit=profit, maxPay=max(0, price + profit - s["target_profit"]), type=bike["label"], warn=warn,
                travel=travel, target=s["target_profit"],
                fix=dict(profit=fix, resale=resale, resaleFrom=resale_from, fee=fix_fee, repairs=repairs, prep=s["prep_cost"],
                         hours=round(fix_hours, 1), time=round(fix_time)),
                part=dict(profit=part, revenue=revenue, parts=parts, fees=fees, shipping=round(shipping),
                          supplies=s["part_out_supplies"], hours=s["part_out_hours"],
                          time=round(s["part_out_hours"] * s["your_time_per_hour"])))


def add_profit(rows, costs=None):
    """Give every row r["profit"] (None if it can't be estimated) and sort by the better route, best first."""
    costs = costs or load_costs()
    minor = {"carb", "clutch", "forks", "tires", "battery", "chain", "brakes", "bodywork"}
    for r in rows:
        text = f"{r['title']}\n{r.get('desc') or ''}".lower()
        r["_kind"] = bike_type(r["title"], r.get("desc") or "", r.get("year"), costs)
        r["_faults"] = find_faults(r, costs)
        r["_parting"] = _says(PARTING, text)
        r["_runs"] = _says(costs["runs"], text)
        r["_broken"] = r["_parting"] or bool(set(r["_faults"]) - minor)
    for r in rows:
        r["profit"] = estimate(r, rows, costs)
    for r in rows:
        for k in ("_kind", "_faults", "_runs", "_broken", "_parting"):
            del r[k]
    # possibly stolen, money owing or scam wording: a big "profit" there means nothing, so those go last
    rows.sort(key=lambda r: (r.get("risk") == "hi", -r["profit"]["profit"] if r["profit"] else float("inf")))
    return rows


def choose_picks(rows, n=8):
    """Replace the picks with the bikes that should clear your target profit. Leaves non-bike hunts alone."""
    if not any(r["profit"] for r in rows):
        return
    def safe(r):      # a running bike has to be cheap to be worth flipping, so "too cheap" is named, not ruled out
        flags = r.get("flags") or []
        doubts = [f for f in flags if f[1] >= 1 and f[0] not in NAMED]
        return r["risk"] == "lo" or (r["risk"] == "md" and any(f[0] == TOO_CHEAP for f in flags) and not doubts)

    good = [r for r in rows if r["profit"] and r["profit"]["profit"] >= r["profit"]["target"] and safe(r) and not r["profit"]["partsAd"]][:n]
    for r in rows:
        r["pick"] = any(r is g for g in good)
        if r["pick"]:
            p = r["profit"]
            r["why"] = f"{'Part out' if p['best'] == 'part' else 'Buy and resell' if p['asIs'] else 'Fix and resell'}: about ${p['profit']:,} profit"
            doubt = [f[0].lower() for f in r.get("flags") or [] if f[0] in NAMED]
            doubt += ["ask if it runs"] if p["unsure"] else []
            r["why"] += f" ({', '.join(doubt)})" if doubt else ""


def main():
    rows = add_profit(json.loads(Path(sys.argv[1]).read_text(encoding="utf-8")))
    for i, r in enumerate(rows, 1):
        p = r["profit"]
        if not p:
            print(f"{i:2}. {r['title'][:48]:48} ${r['price']:>6,.0f}  no estimate")
            continue
        print(f"{i:2}. {r['title'][:48]:48} ${r['price']:>6,.0f}  fix {p['fix']['profit']:>+6,}  parts {p['part']['profit']:>+6,}"
              f"  -> {'FIX' if p['best'] == 'fix' else 'PART OUT':8}  pay up to ${p['maxPay']:,.0f}")


if __name__ == "__main__":
    main()
