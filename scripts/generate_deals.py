"""Generate data/deals.csv: ~80 FICTIONAL sale deals (sample data only).

Run: python scripts/generate_deals.py
Uses a fixed seed so the file is reproducible.
"""
import csv
import random
from datetime import date, timedelta
from pathlib import Path

SEED = 42
N_DEALS = 80

# Fictional base price per sqm (ILS) per city, plus neighborhood names.
CITIES = {
    "רעננה": (32000, ["רעננה צפון", "מרכז העיר", "נווה זמר", "לב הפארק"]),
    "כפר סבא": (27000, ["כפר סבא הירוקה", "הדרים", "מרכז העיר", "שכונת הזמר"]),
    "הרצליה": (35000, ["הרצליה פיתוח", "נווה עמל", "מרכז העיר", "גליל ים"]),
    "הוד השרון": (26000, ["מגדיאל", "נווה נאמן", "גיל עמל", "מרכז העיר"]),
}


def main() -> None:
    rng = random.Random(SEED)
    start = date(2023, 1, 1)
    span_days = (date(2025, 12, 31) - start).days
    rows = []
    for _ in range(N_DEALS):
        city = rng.choice(list(CITIES))
        base, hoods = CITIES[city]
        rooms = rng.choice([3, 3, 4, 4, 4, 5, 5, 6])
        sqm = rooms * 22 + rng.randint(-8, 18)
        floor = rng.randint(0, 15)
        deal_date = start + timedelta(days=rng.randint(0, span_days))
        # Price drifts up ~5% a year, with noise.
        years = (deal_date - start).days / 365
        price_sqm = base * (1 + 0.05 * years) * rng.uniform(0.88, 1.12)
        price = round(price_sqm * sqm / 1000) * 1000
        rows.append([city, rng.choice(hoods), rooms, sqm, floor, price, deal_date.isoformat()])

    rows.sort(key=lambda r: r[6])
    out = Path(__file__).resolve().parent.parent / "data" / "deals.csv"
    with out.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["city", "neighborhood", "rooms", "sqm", "floor", "price", "deal_date"])
        w.writerows(rows)
    print(f"Wrote {len(rows)} fictional deals to {out}")


if __name__ == "__main__":
    main()
