from __future__ import annotations

import copy
import json
import os
import unittest

from app.core import MissingMeasurementError, RequestDataError, assess
from app.parsing import parse_assessment_request
from app.review import VerificationError, review
from app.service import calculate

EXAMPLE_REQUEST = {
    "row_labels": ["干线", "支线", "微循环"],
    "column_labels": ["早高峰", "晚高峰"],
    "row_totals": [2, 2, 2],
    "column_totals": [3, 3],
    "total_shifts": 6,
    "fixed_cells": [{"row": 0, "column": 1, "shifts": 2}],
    "baseline": {
        "measured_shifts": [[2, 2], [2, 2], [2, 2]],
        "on_time_shifts": [[1, 1], [1, 1], [1, 1]],
    },
    "current": {
        "measured_shifts": [[2, 2], [2, 2], [2, 2]],
        "on_time_shifts": [[1, 1], [2, 1], [1, 2]],
    },
}


class CertificateGenerationTests(unittest.TestCase):
    def test_default_response_has_no_certificate(self):
        body = calculate(EXAMPLE_REQUEST)
        self.assertNotIn("optimality_certificate", body["minimum"])
        self.assertNotIn("optimality_certificate", body["maximum"])
        self.assertNotIn("certificates_included", body)

    def test_certificate_option_attaches_certificates(self):
        body = calculate(EXAMPLE_REQUEST, include_certificates=True)
        self.assertTrue(body["certificates_included"])
        for bound_name in ("minimum", "maximum"):
            cert = body[bound_name]["optimality_certificate"]
            self.assertEqual(cert["kind"], "min_cost_flow_dual")
            self.assertEqual(
                cert["direction"],
                "minimize" if bound_name == "minimum" else "maximize",
            )
            self.assertEqual(len(cert["row_potentials"]), 3)
            self.assertEqual(len(cert["column_potentials"]), 2)
            self.assertEqual(len(cert["reduced_costs"]), 3)
            self.assertEqual(len(cert["reduced_costs"][0]), 2)
            # Fixed cell (0,1) is outside the residual certificate scope.
            self.assertIsNone(cert["reduced_costs"][0][1])
            # Every present fraction object carries numerator/denominator.
            for fraction in cert["row_potentials"] + cert["column_potentials"]:
                self.assertIn("numerator", fraction)
                self.assertIn("denominator", fraction)

    def test_assess_without_certificates_keeps_boundresult_cert_none(self):
        request = parse_assessment_request(EXAMPLE_REQUEST)
        result = assess(request, include_certificates=False)
        self.assertIsNone(result.minimum.certificate)
        self.assertIsNone(result.maximum.certificate)
        result_with = assess(request, include_certificates=True)
        self.assertIsNotNone(result_with.minimum.certificate)


class ReviewHappyPathTests(unittest.TestCase):
    def setUp(self):
        self.good = calculate(EXAMPLE_REQUEST, include_certificates=True)

    def test_genuine_result_verifies_without_solver(self):
        verdict = review({"request": EXAMPLE_REQUEST, "result": self.good})
        self.assertEqual(verdict["status"], "verified")
        self.assertFalse(verdict["solver_invoked"])
        self.assertEqual(verdict["minimum"]["difference"]["fraction"], "1/12")
        self.assertEqual(verdict["maximum"]["difference"]["fraction"], "1/4")
        for check in (
            "schedule_feasibility",
            "measurement_guard",
            "weighted_rates_and_difference",
            "dual_reduced_costs",
            "complementary_slackness",
            "dual_bound",
        ):
            self.assertIn(check, verdict["checks"])

    def test_review_accepts_dict_alias_min_max(self):
        result = copy.deepcopy(self.good)
        result["min"] = result.pop("minimum")
        result["max"] = result.pop("maximum")
        verdict = review({"request": EXAMPLE_REQUEST, "result": result})
        self.assertEqual(verdict["status"], "verified")


class ReviewRejectionTests(unittest.TestCase):
    def setUp(self):
        self.good = calculate(EXAMPLE_REQUEST, include_certificates=True)

    def _reject(self, result):
        with self.assertRaises(VerificationError) as ctx:
            review({"request": EXAMPLE_REQUEST, "result": result})
        return {reason["code"] for reason in ctx.exception.reasons}

    def test_feasible_non_extremum_table_is_rejected(self):
        # The maximum witness is feasible and has a correctly computed
        # difference, but it is not the minimum; the certificate must reject it.
        fake = copy.deepcopy(self.good)
        fake["minimum"]["schedule"] = self.good["maximum"]["schedule"]
        fake["minimum"]["difference"] = copy.deepcopy(
            self.good["maximum"]["difference"]
        )
        for key in ("fraction", "value", "difference_fraction"):
            fake["minimum"][key] = self.good["maximum"][key]
        fake["minimum"]["numerator"] = self.good["maximum"]["numerator"]
        fake["minimum"]["denominator"] = self.good["maximum"]["denominator"]
        codes = self._reject(fake)
        self.assertTrue(
            codes
            & {
                "complementary_slackness_violation",
                "dual_bound_does_not_match_witness",
                "negative_reduced_cost",
            }
        )

    def test_tampered_active_potential_rejected(self):
        fake = copy.deepcopy(self.good)
        # Row index 2 has positive residual and is active in the certificate.
        fake["minimum"]["optimality_certificate"]["row_potentials"][2] = {
            "numerator": 7,
            "denominator": 1,
            "fraction": "7/1",
        }
        codes = self._reject(fake)
        self.assertIn("reduced_cost_mismatch", codes)

    def test_tampered_reduced_cost_rejected(self):
        fake = copy.deepcopy(self.good)
        fake["minimum"]["optimality_certificate"]["reduced_costs"][1][0] = {
            "numerator": 123,
            "denominator": 1,
            "fraction": "123/1",
        }
        codes = self._reject(fake)
        self.assertIn("reduced_cost_mismatch", codes)

    def test_tampered_dual_bound_rejected(self):
        fake = copy.deepcopy(self.good)
        fake["minimum"]["optimality_certificate"]["dual_bound"] = {
            "numerator": 42,
            "denominator": 1,
            "fraction": "42/1",
        }
        codes = self._reject(fake)
        self.assertIn("stored_dual_bound_mismatch", codes)

    def test_missing_certificate_rejected(self):
        fake = copy.deepcopy(self.good)
        del fake["minimum"]["optimality_certificate"]
        codes = self._reject(fake)
        self.assertIn("missing_optimality_certificate", codes)

    def test_schedule_violating_row_total_rejected(self):
        fake = copy.deepcopy(self.good)
        fake["minimum"]["schedule"][0][0] += 1
        codes = self._reject(fake)
        self.assertIn("row_total_violation", codes)
        self.assertIn("column_total_violation", codes)

    def test_fixed_cell_violation_rejected(self):
        fake = copy.deepcopy(self.good)
        # Cell (0,1) is fixed to 2.
        fake["minimum"]["schedule"][0][1] = 1
        codes = self._reject(fake)
        self.assertIn("fixed_cell_violation", codes)

    def test_wrong_difference_rejected(self):
        fake = copy.deepcopy(self.good)
        fake["minimum"]["difference"] = {
            "numerator": 999,
            "denominator": 1,
            "fraction": "999/1",
        }
        codes = self._reject(fake)
        self.assertIn("difference_mismatch", codes)

    def test_negative_schedule_entry_rejected(self):
        fake = copy.deepcopy(self.good)
        fake["minimum"]["schedule"][1][0] = -1
        with self.assertRaises(VerificationError) as ctx:
            review({"request": EXAMPLE_REQUEST, "result": fake})
        self.assertIn("negative_schedule_entry", {r["code"] for r in ctx.exception.reasons})

    def test_missing_request_or_result_rejected(self):
        with self.assertRaises(RequestDataError):
            review({"request": EXAMPLE_REQUEST})
        with self.assertRaises(RequestDataError):
            review({"result": self.good})
        with self.assertRaises(RequestDataError):
            review("not-an-object")


class MeasurementGuardReviewTests(unittest.TestCase):
    def setUp(self):
        path = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "examples",
            "request_blocked.json",
        )
        with open(path, encoding="utf-8") as handle:
            self.blocked_request = json.load(handle)

    def test_producer_and_review_block_same_cells(self):
        with self.assertRaises(MissingMeasurementError) as producer_ctx:
            calculate(self.blocked_request, include_certificates=True)
        producer_cells = {
            (item["row"], item["column"])
            for item in producer_ctx.exception.blocked_cells
        }

        zero = {"numerator": 0, "denominator": 1, "fraction": "0/1"}
        forged = {
            "status": "ok",
            "total_scheduled_shifts": 4,
            "minimum": {
                "kind": "minimum",
                "difference": zero,
                "schedule": [[0, 2], [2, 0]],
                "optimality_certificate": {
                    "kind": "min_cost_flow_dual",
                    "direction": "minimize",
                    "row_potentials": [zero, zero],
                    "column_potentials": [zero, zero],
                    "reduced_costs": [[zero, zero], [zero, zero]],
                    "fixed_objective": zero,
                    "dual_bound": zero,
                },
            },
            "maximum": {
                "kind": "maximum",
                "difference": zero,
                "schedule": [[0, 2], [2, 0]],
                "optimality_certificate": {
                    "kind": "min_cost_flow_dual",
                    "direction": "maximize",
                    "row_potentials": [zero, zero],
                    "column_potentials": [zero, zero],
                    "reduced_costs": [[zero, zero], [zero, zero]],
                    "fixed_objective": zero,
                    "dual_bound": zero,
                },
            },
        }
        with self.assertRaises(MissingMeasurementError) as review_ctx:
            review({"request": self.blocked_request, "result": forged})
        review_cells = {
            (item["row"], item["column"])
            for item in review_ctx.exception.blocked_cells
        }
        self.assertEqual(producer_cells, review_cells)


if __name__ == "__main__":
    unittest.main()
