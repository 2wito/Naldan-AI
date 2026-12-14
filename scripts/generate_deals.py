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
    "רעננה": (33000, ["רעננה צפון", "מרכז העיר", "נווה זמר", "לב הפארק"]),
    "הרצליה": (36000, ["הרצליה פיתוח", "נווה עמל", "מרכז העיר", "גליל ים"]),
    "תל אביב": (52000, ["הצפון הישן", "רמת החייל", "פלורנטין", "נווה צדק", "בבלי"]),
}


def main() -> None:
    rng = random.Random(SEED)
    start = date(2024, 1, 1)
    span_days = (date(2026, 11, 30) - start).days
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
