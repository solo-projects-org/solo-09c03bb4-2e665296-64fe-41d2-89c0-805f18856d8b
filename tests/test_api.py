from __future__ import annotations

import unittest

try:
    from fastapi.testclient import TestClient
    from app.main import app

    _CLIENT = TestClient(app)
except Exception:  # pragma: no cover - dependencies are installed in Docker/CI.
    TestClient = None
    _CLIENT = None


@unittest.skipIf(_CLIENT is None, "FastAPI test dependencies are not installed")
class ApiTests(unittest.TestCase):
    def test_health_and_alias(self):
        response = _CLIENT.get("/health")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "ok")

        payload = {
            "row_totals": [2, 2, 2],
            "column_totals": [3, 3],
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
        for path in ["/api/v1/assessments", "/evaluate", "/api/v1/evaluate"]:
            response = _CLIENT.post(path, json=payload)
            self.assertEqual(response.status_code, 200, response.text)
            body = response.json()
            self.assertEqual(body["status"], "ok")
            self.assertEqual(body["minimum"]["fraction"], "1/12")
            self.assertEqual(body["maximum"]["fraction"], "1/4")
            self.assertEqual(body["min"]["fraction"], "1/12")
            self.assertEqual(body["max"]["fraction"], "1/4")
            self.assertEqual(body["minimum"]["schedule"], [[0, 2], [1, 1], [2, 0]])
            self.assertEqual(body["maximum"]["schedule"], [[0, 2], [2, 0], [1, 1]])

    def test_missing_measurements_returns_all_blocked_cells(self):
        payload = {
            "row_totals": [2, 2],
            "column_totals": [2, 2],
            "baseline": {
                "measured_shifts": [[4, 0], [2, 2]],
                "on_time_shifts": [[3, 0], [1, 2]],
            },
            "current": {
                "measured_shifts": [[0, 5], [2, 2]],
                "on_time_shifts": [[0, 4], [2, 1]],
            },
        }
        response = _CLIENT.post("/api/v1/assessments", json=payload)
        self.assertEqual(response.status_code, 422)
        body = response.json()
        self.assertEqual(body["status"], "missing_measurements")
        self.assertEqual({(x["row"], x["column"]) for x in body["blocked_cells"]}, {(0, 0), (0, 1)})
        self.assertNotIn("minimum", body)
        self.assertNotIn("maximum", body)

    def test_schedule_conflict_returns_409(self):
        payload = {
            "row_totals": [1, 1],
            "column_totals": [2, 0],
            "fixed_cells": [{"row": 0, "column": 0, "shifts": 0}],
            "baseline": {
                "measured_shifts": [[1, 0], [1, 0]],
                "on_time_shifts": [[1, 0], [1, 0]],
            },
            "current": {
                "measured_shifts": [[1, 0], [1, 0]],
                "on_time_shifts": [[1, 0], [1, 0]],
            },
        }
        response = _CLIENT.post("/api/v1/assessments", json=payload)
        self.assertEqual(response.status_code, 409)
        body = response.json()
        self.assertEqual(body["status"], "schedule_conflict")
        self.assertTrue(body["conflicts"])

    def test_invalid_on_time_count_returns_422(self):
        payload = {
            "row_totals": [1],
            "column_totals": [1],
            "baseline": {"measured_shifts": [[1]], "on_time_shifts": [[2]]},
            "current": {"measured_shifts": [[1]], "on_time_shifts": [[1]]},
        }
        response = _CLIENT.post("/api/v1/assessments", json=payload)
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["status"], "invalid_request")


@unittest.skipIf(_CLIENT is None, "FastAPI test dependencies are not installed")
class CertificateAndReviewApiTests(unittest.TestCase):
    PAYLOAD = {
        "row_totals": [2, 2, 2],
        "column_totals": [3, 3],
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

    def test_default_response_has_no_certificate(self):
        response = _CLIENT.post("/api/v1/assessments", json=self.PAYLOAD)
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertNotIn("optimality_certificate", body["minimum"])
        self.assertNotIn("certificates_included", body)

    def test_certificate_query_flag_and_body_flag(self):
        for kwargs in (
            {"params": {"certificates": "true"}, "json": self.PAYLOAD},
            {"params": {"include_certificates": "1"}, "json": self.PAYLOAD},
            {"json": {**self.PAYLOAD, "include_certificates": True}},
        ):
            response = _CLIENT.post("/api/v1/assessments", **kwargs)
            self.assertEqual(response.status_code, 200, response.text)
            body = response.json()
            self.assertTrue(body["certificates_included"])
            self.assertIn("optimality_certificate", body["minimum"])
            self.assertIn("optimality_certificate", body["maximum"])
            self.assertEqual(
                body["minimum"]["optimality_certificate"]["direction"], "minimize"
            )
            self.assertEqual(
                body["maximum"]["optimality_certificate"]["direction"], "maximize"
            )

    def test_review_endpoint_verifies_genuine_result(self):
        produced = _CLIENT.post(
            "/api/v1/assessments",
            params={"certificates": "true"},
            json=self.PAYLOAD,
        ).json()
        for path in ("/api/v1/reviews", "/api/v1/review", "/review"):
            response = _CLIENT.post(
                path, json={"request": self.PAYLOAD, "result": produced}
            )
            self.assertEqual(response.status_code, 200, response.text)
            body = response.json()
            self.assertEqual(body["status"], "verified")
            self.assertFalse(body["solver_invoked"])

    def test_review_rejects_non_extremum_witness(self):
        produced = _CLIENT.post(
            "/api/v1/assessments",
            params={"certificates": "true"},
            json=self.PAYLOAD,
        ).json()
        # A feasible table (the max witness) relabelled as the minimum. Its
        # difference is recomputed honestly but it is not the true minimum.
        produced["minimum"]["schedule"] = produced["maximum"]["schedule"]
        produced["minimum"]["difference"] = produced["maximum"]["difference"]
        response = _CLIENT.post(
            "/api/v1/reviews", json={"request": self.PAYLOAD, "result": produced}
        )
        self.assertEqual(response.status_code, 422)
        body = response.json()
        self.assertEqual(body["status"], "verification_failed")
        self.assertFalse(body["verified"])
        codes = {reason["code"] for reason in body["reasons"]}
        self.assertTrue(
            codes
            & {
                "complementary_slackness_violation",
                "dual_bound_does_not_match_witness",
                "negative_reduced_cost",
            }
        )

    def test_review_rejects_missing_measurement_request(self):
        blocked_payload = {
            "row_totals": [2, 2],
            "column_totals": [2, 2],
            "baseline": {
                "measured_shifts": [[4, 0], [2, 2]],
                "on_time_shifts": [[3, 0], [1, 2]],
            },
            "current": {
                "measured_shifts": [[0, 5], [2, 2]],
                "on_time_shifts": [[0, 4], [2, 1]],
            },
        }
        zero = {"numerator": 0, "denominator": 1, "fraction": "0/1"}
        forged = {
            "status": "ok",
            "total_scheduled_shifts": 4,
            "minimum": {
                "difference": zero,
                "schedule": [[0, 2], [2, 0]],
                "optimality_certificate": {
                    "direction": "minimize",
                    "row_potentials": [zero, zero],
                    "column_potentials": [zero, zero],
                    "reduced_costs": [[zero, zero], [zero, zero]],
                    "fixed_objective": zero,
                    "dual_bound": zero,
                },
            },
            "maximum": {
                "difference": zero,
                "schedule": [[0, 2], [2, 0]],
                "optimality_certificate": {
                    "direction": "maximize",
                    "row_potentials": [zero, zero],
                    "column_potentials": [zero, zero],
                    "reduced_costs": [[zero, zero], [zero, zero]],
                    "fixed_objective": zero,
                    "dual_bound": zero,
                },
            },
        }
        response = _CLIENT.post(
            "/api/v1/reviews",
            json={"request": blocked_payload, "result": forged},
        )
        self.assertEqual(response.status_code, 422)
        body = response.json()
        self.assertEqual(body["status"], "missing_measurements")
        self.assertEqual(
            {(cell["row"], cell["column"]) for cell in body["blocked_cells"]},
            {(0, 0), (0, 1)},
        )


if __name__ == "__main__":
    unittest.main()
