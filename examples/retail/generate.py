"""Generate the retail example: three related tables with *planted* data-quality defects.

    python examples/retail/generate.py examples/retail/data [--seed 11]

Deterministic for a given seed, so the defects (and the findings DataForge should report)
are exactly reproducible. ``generate`` returns the planted counts for tests.
"""
from __future__ import annotations

import argparse
import csv
import random
from datetime import datetime, timedelta
from pathlib import Path

COUNTRIES = ("KE", "UG", "TZ", "RW")
TIERS = ("basic", "pro")
STATUSES = ("new", "paid", "shipped", "void")
END = datetime(2026, 10, 17, 8, 0, 0)


def generate(directory: str | Path, seed: int = 11, customers: int = 200, orders: int = 600) -> dict[str, int]:
    rng = random.Random(seed)
    out = Path(directory)
    out.mkdir(parents=True, exist_ok=True)

    # --- customers -----------------------------------------------------------------------
    cust_rows = []
    for i in range(1, customers + 1):
        cust_rows.append({
            "customer_id": i, "email": f"customer{i}@shop.example",
            "country": rng.choice(COUNTRIES), "tier": rng.choice(TIERS),
            "signup_date": (END - timedelta(days=rng.randint(30, 900))).date().isoformat(),
        })
    dup_emails = 3
    for victim in rng.sample(range(10, customers), dup_emails):
        cust_rows[victim]["email"] = cust_rows[victim - 5]["email"]          # duplicate email
    bad_emails = 2
    for victim in rng.sample(range(10, customers), bad_emails):
        cust_rows[victim]["email"] = "no-at-sign.example"                     # invalid email
    null_country = 1
    cust_rows[rng.randrange(customers)]["country"] = ""                       # missing country
    _write(out / "customers.csv", cust_rows)

    # --- orders --------------------------------------------------------------------------
    order_rows = []
    for i in range(1, orders + 1):
        order_rows.append({
            "order_id": i, "customer_id": rng.randint(1, customers),
            "order_date": (END - timedelta(minutes=rng.randint(0, 60 * 24 * 3))).isoformat(),
            "total": round(max(1.0, rng.gauss(85, 30)), 2), "status": rng.choice(STATUSES),
        })
    orphan_customers = 5
    for victim in rng.sample(range(orders), orphan_customers):
        order_rows[victim]["customer_id"] = customers + rng.randint(1, 50)     # no such customer
    negative_totals = 2
    for victim in rng.sample(range(orders), negative_totals):
        order_rows[victim]["total"] = -abs(float(order_rows[victim]["total"]))
    _write(out / "orders.csv", order_rows)

    # --- payments ------------------------------------------------------------------------
    pay_rows = []
    for i, order in enumerate(order_rows, 1):
        if order["status"] == "new":
            continue
        pay_rows.append({
            "payment_id": 10_000 + i, "order_id": order["order_id"],
            "paid_at": (datetime.fromisoformat(str(order["order_date"]))
                        + timedelta(minutes=rng.randint(1, 90))).isoformat(),
            "amount": abs(float(order["total"])),
        })
    orphan_orders = 4
    for victim in rng.sample(range(len(pay_rows)), orphan_orders):
        pay_rows[victim]["order_id"] = orders + rng.randint(1, 99)             # payment for unknown order
    bad_amounts = 3
    for victim in rng.sample(range(len(pay_rows)), bad_amounts):
        pay_rows[victim]["amount"] = 0.0                                       # non-positive payment
    _write(out / "payments.csv", pay_rows)

    return {"customers": customers, "orders": orders, "payments": len(pay_rows),
            "duplicate_emails": dup_emails, "invalid_emails": bad_emails, "null_country": null_country,
            "orphan_customer_ids": orphan_customers, "negative_totals": negative_totals,
            "orphan_order_ids": orphan_orders, "non_positive_payments": bad_amounts}


def _write(path: Path, rows: list[dict[str, object]]) -> None:
    with open(path, "w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, list(rows[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("directory")
    parser.add_argument("--seed", type=int, default=11)
    args = parser.parse_args()
    for key, value in generate(args.directory, args.seed).items():
        print(f"{key:>22}: {value}")
