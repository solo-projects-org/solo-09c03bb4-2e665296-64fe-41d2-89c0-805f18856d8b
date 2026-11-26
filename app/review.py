"""Independent re-check of an assessment result from request + certificates.

The reviewer never runs the extremum (min-cost flow) solver. It only:

1. re-parses and validates the original request exactly like the producer;
2. checks the witness tables against the scheduling constraints using
   deterministic matrix / flow-feasibility checks;
3. recomputes the weighted on-time rates and the rate difference with exact
   fractions;
4. verifies the dual optimality certificates (non-negative reduced costs,
   complementary slackness, and the matching dual bound), which proves the
   claimed values are the true extrema of the feasible transportation polytope.

A table that is merely feasible with a correctly recomputed difference, but is
not an actual extremum, fails the certificate step and is rejected.
"""

from __future__ import annotations

from fractions import Fraction
from typing import Any

from .core import (
    AssessmentError,
    AssessmentRequest,
    MissingMeasurementError,
    RequestDataError,
    ScheduleConflictError,
    _cell_rate_difference,
    find_blocked_cells,
    find_possible_positive_cells,
    fraction_from_dict,
    validate_schedule_shape,
)
from .parsing import parse_assessment_request

CERTIFICATE_KEY = "optimality_certificate"


class VerificationError(AssessmentError):
    """A review check failed; the carried result cannot be trusted."""

    code = "verification_failed"
    http_status = 422

    def __init__(self, message: str, reasons: list[dict] | None = None):
        super().__init__(message, reasons)
        self.reasons = reasons or []


def _as_nonneg_int(value: Any, description: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        if isinstance(value, float) and value.is_integer():
            value = int(value)
        else:
            raise VerificationError(
                f"{description}必须是非负整数。",
                [{"code": "invalid_schedule_entry", "field": description, "value": value}],
            )
    if value < 0:
        raise VerificationError(
            f"{description}不能为负数。",
            [{"code": "negative_schedule_entry", "field": description, "value": value}],
        )
    return value


def _extract_schedule(bound: dict, bound_name: str) -> list[list[int]]:
    for key in ("schedule", "schedule_matrix", "table"):
        if key in bound:
            raw = bound[key]
            break
    else:
        raise VerificationError(
            f"{bound_name}缺少见证表 schedule。",
            [{"code": "missing_schedule", "bound": bound_name}],
        )
    if not isinstance(raw, list) or not raw or not all(isinstance(row, list) for row in raw):
        raise VerificationError(
            f"{bound_name}的见证表必须是非空二维数组。",
            [{"code": "invalid_schedule_shape", "bound": bound_name}],
        )
    table = [
        [
            _as_nonneg_int(cell, f"{bound_name}.schedule[{i}][{j}]")
            for j, cell in enumerate(row)
        ]
        for i, row in enumerate(raw)
    ]
    return table


def _extract_bound(payload: dict, bound_name: str, aliases: tuple[str, ...]) -> dict:
    found = None
    for key in aliases:
        candidate = payload.get(key)
        if isinstance(candidate, dict):
            found = candidate
            break
    if found is None:
        raise VerificationError(
            f"待复核结果缺少 {bound_name} 界对象。",
            [{"code": "missing_bound", "bound": bound_name}],
        )
    return found


def _verify_schedule_constraints(
    request: AssessmentRequest,
    table: list[list[int]],
    bound_name: str,
    reasons: list[dict],
) -> None:
    m = len(request.row_totals)
    n = len(request.column_totals)
    prefix = f"{bound_name}.schedule"

    if len(table) != m or any(len(row) != n for row in table):
        reasons.append(
            {
                "code": "schedule_dimension_mismatch",
                "bound": bound_name,
                "expected": [m, n],
                "actual": [len(table), (len(table[0]) if table else 0)],
            }
        )
        return

    for i, row_total in enumerate(request.row_totals):
        actual = sum(table[i])
        if actual != row_total:
            reasons.append(
                {
                    "code": "row_total_violation",
                    "bound": bound_name,
                    "row": i,
                    "row_number": i + 1,
                    "expected": row_total,
                    "actual": actual,
                    "field": f"{prefix}[{i}]",
                }
            )

    for j, col_total in enumerate(request.column_totals):
        actual = sum(table[i][j] for i in range(m))
        if actual != col_total:
            reasons.append(
                {
                    "code": "column_total_violation",
                    "bound": bound_name,
                    "column": j,
                    "column_number": j + 1,
                    "expected": col_total,
                    "actual": actual,
                    "field": f"{prefix}[*][{j}]",
                }
            )

    for (i, j), value in request.fixed_cells.items():
        if table[i][j] != value:
            reasons.append(
                {
                    "code": "fixed_cell_violation",
                    "bound": bound_name,
                    "row": i,
                    "column": j,
                    "row_number": i + 1,
                    "column_number": j + 1,
                    "expected": value,
                    "actual": table[i][j],
                }
            )


def _rates_for_table(
    request: AssessmentRequest, table: list[list[int]], bound_name: str
) -> tuple[Fraction, Fraction]:
    total = sum(sum(row) for row in table)
    if total <= 0:
        raise VerificationError(
            f"{bound_name}见证表的排班总数必须为正。",
            [{"code": "empty_schedule", "bound": bound_name}],
        )
    baseline = Fraction(0)
    current = Fraction(0)
    for i, row in enumerate(table):
        for j, shifts in enumerate(row):
            if shifts == 0:
                continue
            bm = request.baseline.measured[i][j]
            bo = request.baseline.on_time[i][j]
            cm = request.current.measured[i][j]
            co = request.current.on_time[i][j]
            if not bm or bo is None or not cm or co is None:
                raise VerificationError(
                    f"{bound_name}见证表在第 {i + 1} 行第 {j + 1} 列使用了缺实测的格。",
                    [
                        {
                            "code": "witness_uses_unmeasured_cell",
                            "bound": bound_name,
                            "row": i,
                            "column": j,
                            "row_number": i + 1,
                            "column_number": j + 1,
                        }
                    ],
                )
            baseline += shifts * Fraction(bo, bm)
            current += shifts * Fraction(co, cm)
    return baseline / total, current / total


def _fraction_field(bound: dict, keys: tuple[str, ...], bound_name: str) -> Fraction:
    for key in keys:
        if key in bound:
            try:
                return fraction_from_dict(bound[key])
            except RequestDataError as exc:
                raise VerificationError(
                    f"{bound_name}的 {key} 不是合法分数。",
                    [{"code": "invalid_fraction", "bound": bound_name, "field": key}] + exc.details,
                ) from exc
    raise VerificationError(
        f"{bound_name}缺少差值分数字段。",
        [{"code": "missing_difference", "bound": bound_name}],
    )


def _verify_rates_and_difference(
    request: AssessmentRequest,
    bound: dict,
    table: list[list[int]],
    bound_name: str,
    reasons: list[dict],
) -> Fraction:
    baseline_rate, current_rate = _rates_for_table(request, table, bound_name)
    actual_diff = current_rate - baseline_rate

    claimed_diff = _fraction_field(
        bound, ("difference", "value", "fraction", "difference_fraction"), bound_name
    )
    if claimed_diff != actual_diff:
        reasons.append(
            {
                "code": "difference_mismatch",
                "bound": bound_name,
                "claimed": str(claimed_diff),
                "recomputed": str(actual_diff),
            }
        )

    if "baseline_weighted_on_time_rate" in bound:
        try:
            claimed_base = fraction_from_dict(bound["baseline_weighted_on_time_rate"])
        except RequestDataError:
            claimed_base = None
        if claimed_base != baseline_rate:
            reasons.append(
                {
                    "code": "baseline_rate_mismatch",
                    "bound": bound_name,
                    "claimed": None if claimed_base is None else str(claimed_base),
                    "recomputed": str(baseline_rate),
                }
            )
    if "current_weighted_on_time_rate" in bound:
        try:
            claimed_current = fraction_from_dict(bound["current_weighted_on_time_rate"])
        except RequestDataError:
            claimed_current = None
        if claimed_current != current_rate:
            reasons.append(
                {
                    "code": "current_rate_mismatch",
                    "bound": bound_name,
                    "claimed": None if claimed_current is None else str(claimed_current),
                    "recomputed": str(current_rate),
                }
            )

    return actual_diff


def _verify_certificate(
    request: AssessmentRequest,
    bound: dict,
    table: list[list[int]],
    bound_name: str,
    minimize: bool,
    actual_diff: Fraction,
    reasons: list[dict],
) -> None:
    certificate = bound.get(CERTIFICATE_KEY)
    if not isinstance(certificate, dict):
        reasons.append(
            {
                "code": "missing_optimality_certificate",
                "bound": bound_name,
                "message": "该界没有最优性凭证，无法证明见证表达到真正的极值。",
            }
        )
        return

    m = len(request.row_totals)
    n = len(request.column_totals)
    fixed = request.fixed_cells

    try:
        direction = certificate.get("direction")
        expected_direction = "minimize" if minimize else "maximize"
        if direction != expected_direction:
            reasons.append(
                {
                    "code": "certificate_direction_mismatch",
                    "bound": bound_name,
                    "expected": expected_direction,
                    "actual": direction,
                }
            )

        try:
            row_pot = [fraction_from_dict(v) for v in certificate["row_potentials"]]
            col_pot = [fraction_from_dict(v) for v in certificate["column_potentials"]]
            reduced_raw = certificate["reduced_costs"]
        except (KeyError, TypeError, RequestDataError) as exc:
            reasons.append(
                {
                    "code": "malformed_certificate",
                    "bound": bound_name,
                    "message": "凭证缺少 row_potentials/column_potentials/reduced_costs 或含非法分数。",
                    "detail": str(exc),
                }
            )
            return

        if len(row_pot) != m or len(col_pot) != n:
            reasons.append(
                {
                    "code": "certificate_dimension_mismatch",
                    "bound": bound_name,
                    "row_potentials": len(row_pot),
                    "column_potentials": len(col_pot),
                    "expected": [m, n],
                }
            )
            return
        if (
            not isinstance(reduced_raw, list)
            or len(reduced_raw) != m
            or any(not isinstance(row, list) or len(row) != n for row in reduced_raw)
        ):
            reasons.append(
                {
                    "code": "certificate_reduced_costs_shape",
                    "bound": bound_name,
                    "expected": [m, n],
                }
            )
            return

        reduced: list[list[Fraction | None]] = [
            [None if cell is None else fraction_from_dict(cell) for cell in row]
            for row in reduced_raw
        ]

        # Fixed cells do not belong to the residual flow; their certificate
        # slot must be null and their witness value must match the fixed record.
        for (i, j) in fixed:
            if reduced[i][j] is not None:
                reasons.append(
                    {
                        "code": "reduced_cost_for_fixed_cell",
                        "bound": bound_name,
                        "row": i,
                        "column": j,
                    }
                )

        row_residual = list(request.row_totals)
        col_residual = list(request.column_totals)
        for (i, j), value in fixed.items():
            row_residual[i] -= value
            col_residual[j] -= value
        residual_total = sum(row_residual)

        # 1. Reduced costs must be exactly recomputable from the potentials.
        #    A cell edge with remaining residual capacity (witness flow below
        #    the edge capacity) must have a non-negative reduced cost; a fully
        #    saturated edge may be negative (its reverse residual edge then
        #    carries the negated, non-negative reduced cost).
        # 2. Complementary slackness: positive witness flow => zero reduced cost.
        # Cells whose row or column has no residual supply/demand can never
        # carry flow and are outside the certificate scope (null reduced cost);
        # the witness must keep them at zero.
        for i in range(m):
            for j in range(n):
                if (i, j) in fixed:
                    continue
                coefficient = _cell_rate_difference(request, i, j)
                edge_cost = coefficient if minimize else -coefficient
                expected_rc = edge_cost + row_pot[i] - col_pot[j]

                if row_residual[i] <= 0 or col_residual[j] <= 0:
                    if reduced[i][j] is not None:
                        reasons.append(
                            {
                                "code": "reduced_cost_for_inactive_cell",
                                "bound": bound_name,
                                "row": i,
                                "column": j,
                            }
                        )
                    if table[i][j] != 0:
                        reasons.append(
                            {
                                "code": "flow_on_inactive_cell",
                                "bound": bound_name,
                                "row": i,
                                "column": j,
                                "schedule_value": table[i][j],
                            }
                        )
                    continue

                if reduced[i][j] != expected_rc:
                    reasons.append(
                        {
                            "code": "reduced_cost_mismatch",
                            "bound": bound_name,
                            "row": i,
                            "column": j,
                            "row_number": i + 1,
                            "column_number": j + 1,
                            "claimed": None if reduced[i][j] is None else str(reduced[i][j]),
                            "recomputed": str(expected_rc),
                        }
                    )
                    continue
                assert reduced[i][j] is not None
                if table[i][j] < residual_total and reduced[i][j] < 0:
                    reasons.append(
                        {
                            "code": "negative_reduced_cost",
                            "bound": bound_name,
                            "row": i,
                            "column": j,
                            "reduced_cost": str(reduced[i][j]),
                        }
                    )
                if table[i][j] > 0 and reduced[i][j] != 0:
                    reasons.append(
                        {
                            "code": "complementary_slackness_violation",
                            "bound": bound_name,
                            "row": i,
                            "column": j,
                            "row_number": i + 1,
                            "column_number": j + 1,
                            "schedule_value": table[i][j],
                            "reduced_cost": str(reduced[i][j]),
                        }
                    )

        # 3. Dual bound on the residual transportation problem.
        dual_bound = (
            sum(col_residual[j] * col_pot[j] for j in range(n))
            - sum(row_residual[i] * row_pot[i] for i in range(m))
        )

        # The objective (in signed edge-cost units) of the carried witness.
        objective_sum = (
            sum(
                Fraction(table[i][j]) * _cell_rate_difference(request, i, j)
                for i in range(m)
                for j in range(n)
            )
        )
        fixed_objective = sum(
            value * _cell_rate_difference(request, i, j)
            for (i, j), value in fixed.items()
        )
        if minimize:
            bound_objective = fixed_objective + dual_bound
        else:
            bound_objective = fixed_objective - dual_bound

        if bound_objective != objective_sum:
            reasons.append(
                {
                    "code": "dual_bound_does_not_match_witness",
                    "bound": bound_name,
                    "witness_objective": str(objective_sum),
                    "dual_bound_objective": str(bound_objective),
                }
            )

        # Cross-check the producer's own bound bookkeeping when present.
        if "dual_bound" in certificate:
            try:
                stored_dual = fraction_from_dict(certificate["dual_bound"])
            except RequestDataError:
                stored_dual = None
            if stored_dual != dual_bound:
                reasons.append(
                    {
                        "code": "stored_dual_bound_mismatch",
                        "bound": bound_name,
                        "stored": None if stored_dual is None else str(stored_dual),
                        "recomputed": str(dual_bound),
                    }
                )
        if "fixed_objective" in certificate:
            try:
                stored_fixed = fraction_from_dict(certificate["fixed_objective"])
            except RequestDataError:
                stored_fixed = None
            if stored_fixed != fixed_objective:
                reasons.append(
                    {
                        "code": "stored_fixed_objective_mismatch",
                        "bound": bound_name,
                        "stored": None if stored_fixed is None else str(stored_fixed),
                        "recomputed": str(fixed_objective),
                    }
                )

        # The objective divided by the total must equal the claimed difference.
        total = sum(request.row_totals)
        if objective_sum / total != actual_diff:
            reasons.append(
                {
                    "code": "certificate_objective_rate_mismatch",
                    "bound": bound_name,
                    "objective": str(objective_sum),
                    "recomputed_difference": str(actual_diff),
                }
            )
    except VerificationError:
        raise
    except Exception as exc:  # malformed certificate content must not crash review
        reasons.append(
            {
                "code": "certificate_parse_error",
                "bound": bound_name,
                "message": "解析最优性凭证时出现错误。",
                "detail": str(exc),
            }
        )


def _split_review_payload(payload: Any) -> tuple[dict, dict]:
    if not isinstance(payload, dict):
        raise RequestDataError("复核请求体必须是 JSON 对象。")

    request_obj = payload.get("request")
    result_obj = payload.get("result")
    if not isinstance(request_obj, dict) or not isinstance(result_obj, dict):
        # Convenience: allow the original request fields and the result fields
        # to be nested under the documented keys only; be strict otherwise.
        raise RequestDataError(
            "复核请求必须同时包含 request（原核算请求）与 result（带凭证的核算结果）。",
            [{"code": "missing_request_or_result"}],
        )
    return request_obj, result_obj


def review(payload: Any) -> dict:
    """Verify a produced assessment result without re-running optimization."""
    request_obj, result_obj = _split_review_payload(payload)

    if result_obj.get("status") not in (None, "ok"):
        raise VerificationError(
            "待复核结果不是成功出数的结果，无法复核。",
            [{"code": "result_not_ok", "status": result_obj.get("status")}],
        )

    # Same parser and domain validation as the producer side.
    request = parse_assessment_request(request_obj)
    conflicts = validate_schedule_shape(request)
    if conflicts:
        raise ScheduleConflictError("原请求的排班记录本身存在冲突，无法复核。", conflicts)

    total = sum(request.row_totals)
    possible = find_possible_positive_cells(request)

    # The measurement guard is structural: any cell that can possibly be
    # positive in some feasible table and lacks a period measurement blocks
    # the review, even if the supplied witnesses never use that cell.
    blocked = find_blocked_cells(request, possible)
    if blocked:
        raise MissingMeasurementError(
            "原请求存在可能排有班次但某一期没有实测班次的格；复核不予放行。",
            blocked,
        )

    reasons: list[dict] = []

    min_bound = _extract_bound(result_obj, "最小", ("minimum", "min"))
    max_bound = _extract_bound(result_obj, "最大", ("maximum", "max"))

    min_table = _extract_schedule(min_bound, "minimum")
    max_table = _extract_schedule(max_bound, "maximum")

    _verify_schedule_constraints(request, min_table, "minimum", reasons)
    _verify_schedule_constraints(request, max_table, "maximum", reasons)

    min_diff = _verify_rates_and_difference(request, min_bound, min_table, "minimum", reasons)
    max_diff = _verify_rates_and_difference(request, max_bound, max_table, "maximum", reasons)

    if min_diff > max_diff:
        reasons.append(
            {
                "code": "bound_order_violation",
                "minimum": str(min_diff),
                "maximum": str(max_diff),
            }
        )

    declared_total = result_obj.get("total_scheduled_shifts")
    if declared_total is not None and declared_total != total:
        reasons.append(
            {
                "code": "total_shifts_mismatch",
                "claimed": declared_total,
                "recomputed": total,
            }
        )

    # Certificates are checked even if earlier checks failed: collect all
    # reasons so the caller gets the complete rejection explanation.
    _verify_certificate(
        request, min_bound, min_table, "minimum", True, min_diff, reasons
    )
    _verify_certificate(
        request, max_bound, max_table, "maximum", False, max_diff, reasons
    )

    if reasons:
        raise VerificationError(
            "复核未通过：见证表或最优性凭证存在问题，结果不能采信。",
            reasons,
        )

    return {
        "status": "verified",
        "message": "复核通过：见证表满足全部排班约束，加权率差核算正确，且对偶凭证证明两界均为真正极值。",
        "total_scheduled_shifts": total,
        "minimum": {
            "difference": {
                "numerator": min_diff.numerator,
                "denominator": min_diff.denominator,
                "fraction": f"{min_diff.numerator}/{min_diff.denominator}",
            }
        },
        "maximum": {
            "difference": {
                "numerator": max_diff.numerator,
                "denominator": max_diff.denominator,
                "fraction": f"{max_diff.numerator}/{max_diff.denominator}",
            }
        },
        "checks": [
            "request_parsed_and_validated",
            "schedule_feasibility",
            "fixed_cells",
            "measurement_guard",
            "weighted_rates_and_difference",
            "dual_reduced_costs",
            "complementary_slackness",
            "dual_bound",
            "bound_order",
        ],
        "solver_invoked": False,
    }
