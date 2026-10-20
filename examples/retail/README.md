# Retail example

Three related tables (`customers`, `orders`, `payments`) with defects planted by a seeded
generator, so you can see exactly what DataForge reports.

```bash
export PYTHONPATH=src                       # from the repository root
python examples/retail/generate.py examples/retail/data
cd examples/retail
python -m dataforge run dataforge.json --now 2026-10-17T09:00:00
python -m dataforge report dataforge.json --now 2026-10-17T09:00:00   # out/dashboard.html
python -m dataforge issues dataforge.json list
```

What is planted (seed 11) and where it shows up:

| Defect | Dataset | Reported as |
|---|---|---|
| 1 customer with no country | customers | completeness: `country` (required) |
| 2 malformed emails | customers | validity: `email` pattern mismatch |
| repeated emails | customers | uniqueness: `email` |
| 5 orders pointing at non-existent customers | orders | validity: `ref:customer_id` |
| 2 negative order totals | orders | validity: `total` below min |
| 4 payments for non-existent orders | payments | validity: `ref:order_id` |
| 3 payments of 0.00 | payments | custom: `rule_1` (`amount > 0`) |

Try fixing something: append customers 201-250 to `data/customers.csv` and rerun. The orders
reference check turns healthy (the reference file's content is part of the run id, so `orders`
reruns even though its own file did not change), the issue is auto-resolved, and `payments`
reports "unchanged input". `tests/test_example_retail.py` asserts all of this.
