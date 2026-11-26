"""Tractable randomized validation of certificates and review (not a unit test).

Run: python3 scratch_validate.py
Small cases are cross-checked against full brute-force enumeration; larger
cases only check that produced certificates round-trip through review.
"""
from __future__ import annotations

import os
import random
import sys
from fractions import Fraction

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from app.core import AssessmentRequest, _cell_rate_difference, assess
from app.review import review
from tests.test_core import enumerate_tables, make_period


def request_payload(row_totals, col_totals, fixed, baseline, current):
    return {
        "row_totals": row_totals,
        "column_totals": col_totals,
        "fixed_cells": [
            {"row": i, "column": j, "shifts": v} for (i, j), v in fixed.items()
        ],
        "baseline": {
            "measured_shifts": [list(r) for r in baseline.measured],
            "on_time_shifts": [list(r) for r in baseline.on_time],
        },
        "current": {
            "measured_shifts": [list(r) for r in current.measured],
            "on_time_shifts": [list(r) for r in current.on_time],
        },
    }


def main() -> None:
    rng = random.Random(99)

    # 1) Small cases: brute-force extrema + certificate review.
    small_cases = 200
    for case_index in range(small_cases):
        m = rng.randint(1, 3)
        n = rng.randint(1, 3)
        total = rng.randint(1, 7)
        flat = [rng.randint(0, 3) for _ in range(m * n)]
        flat[rng.randrange(len(flat))] += max(0, total - sum(flat))
        table = [flat[i * n : (i + 1) * n] for i in range(m)]
        row_totals = [sum(r) for r in table]
        col_totals = [sum(table[i][j] for i in range(m)) for j in range(n)]
        if sum(row_totals) == 0:
            row_totals[0] += 1
            table[0][0] += 1
            col_totals[0] += 1
        fixed = {
            (i, j): table[i][j]
            for i in range(m)
            for j in range(n)
            if rng.random() < 0.3
        }
        baseline = make_period(rng, m, n)
        current = make_period(rng, m, n)
        req = AssessmentRequest(
            tuple(row_totals), tuple(col_totals), dict(fixed), baseline, current
        )
        feasible = enumerate_tables(row_totals, col_totals, fixed)
        coeffs = [
            [_cell_rate_difference(req, i, j) for j in range(n)] for i in range(m)
        ]
        grand_total = sum(row_totals)
        values = [
            sum(
                Fraction(t[i][j]) * coeffs[i][j]
                for i in range(m)
                for j in range(n)
            )
            / grand_total
            for t in feasible
        ]
        brute_min, brute_max = min(values), max(values)

        result = assess(req, include_certificates=True)
        assert result.minimum.difference == brute_min, (case_index, "min")
        assert result.maximum.difference == brute_max, (case_index, "max")

        body = result.as_dict()
        verdict = review(
            {
                "request": request_payload(
                    row_totals, col_totals, fixed, baseline, current
                ),
                "result": body,
            }
        )
        assert verdict["status"] == "verified", case_index
        assert verdict["solver_invoked"] is False
    print(f"{small_cases} small cases: brute-force extrema match and review verified")

    # 2) Larger cases (no enumeration): certificate review must still pass.
    large_cases = 60
    for case_index in range(large_cases):
        m = rng.randint(3, 6)
        n = rng.randint(3, 6)
        total = rng.randint(50, 2000)
        weights = [rng.randint(1, 20) for _ in range(m * n)]
        scale = total / sum(weights)
        flat = [int(w * scale) for w in weights]
        flat[0] += total - sum(flat)
        table = [flat[i * n : (i + 1) * n] for i in range(m)]
        row_totals = [sum(r) for r in table]
        col_totals = [sum(table[i][j] for i in range(m)) for j in range(n)]
        fixed = {
            (i, j): table[i][j]
            for i in range(m)
            for j in range(n)
            if rng.random() < 0.15
        }
        baseline = make_period(rng, m, n, max_measured=40)
        current = make_period(rng, m, n, max_measured=40)
        req = AssessmentRequest(
            tuple(row_totals), tuple(col_totals), dict(fixed), baseline, current
        )
        result = assess(req, include_certificates=True)
        body = result.as_dict()
        verdict = review(
            {
                "request": request_payload(
                    row_totals, col_totals, fixed, baseline, current
                ),
                "result": body,
            }
        )
        assert verdict["status"] == "verified", case_index
        assert result.minimum.difference <= result.maximum.difference
    print(f"{large_cases} large cases: review verified without re-solving")


if __name__ == "__main__":
    main()
