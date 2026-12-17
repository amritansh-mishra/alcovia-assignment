import json
import tempfile
import threading
import unittest
from pathlib import Path
from urllib.request import Request, urlopen

from app.server import create_server

ROOT_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT_DIR / "data"


class AlcoviaToolsTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmpdir = tempfile.TemporaryDirectory()
        cls.log_path = Path(cls._tmpdir.name) / "actions_log.jsonl"
        cls.server = create_server("127.0.0.1", 0, DATA_DIR, cls.log_path)
        cls.port = cls.server.server_address[1]
        cls.base_url = f"http://127.0.0.1:{cls.port}"
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls._tmpdir.cleanup()

    def setUp(self):
        res = self._post("/reset", {})
        self.assertTrue(res["ok"])

    def _get(self, path):
        with urlopen(f"{self.base_url}{path}") as resp:
            return json.loads(resp.read().decode("utf-8"))

    def _post(self, path, body):
        data = json.dumps(body).encode("utf-8")
        req = Request(
            f"{self.base_url}{path}",
            data=data,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urlopen(req) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def call_tool(self, tool, caller_id, role, args):
        return self._post(f"/tools/{tool}", {"caller_id": caller_id, "role": role, "args": args})

    def test_get_tools_schema(self):
        body = self._get("/tools")
        tools = {t["name"]: t for t in body["tools"]}
        expected = {
            "list_students", "get_roadmap", "list_sessions", "get_progress",
            "search_faqs", "reschedule_session", "escalate_to_coach", "log_feedback",
        }
        self.assertEqual(set(tools.keys()), expected)
        for t in tools.values():
            self.assertTrue(len(t["description"]) > 20)
            self.assertEqual(t["parameters"]["type"], "object")

    def test_sample_calls_match_expected(self):
        with (DATA_DIR / "sample_calls.json").open("r", encoding="utf-8") as f:
            samples = json.load(f)

        for sample in samples:
            self._post("/reset", {})
            req = sample["request"]
            actual = self.call_tool(sample["tool"], req["caller_id"], req["role"], req["args"])
            expected = sample["response"]
            if sample["tool"] == "search_faqs":
                self.assertTrue(actual["ok"])
                self.assertGreaterEqual(len(actual["data"]["results"]), 1)
                self.assertEqual(
                    actual["data"]["results"][0]["faq_id"],
                    expected["data"]["results"][0]["faq_id"],
                )
            else:
                self.assertEqual(actual, expected, msg=f"Mismatch for {sample['tool']}")

    def test_teen_cannot_access_other_teen(self):
        for tool, args in [
            ("get_roadmap", {"student_id": "ST002"}),
            ("list_sessions", {"student_id": "ST002"}),
            ("get_progress", {"student_id": "ST002"}),
            ("escalate_to_coach", {"student_id": "ST002", "reason": "other", "summary": "hi"}),
            ("log_feedback", {"student_id": "ST002", "text": "test"}),
            ("reschedule_session", {"session_id": "S020", "new_datetime": "2026-12-28T17:00:00+05:30"}),
        ]:
            res = self.call_tool(tool, "ST001", "teen", args)
            self.assertFalse(res["ok"])
            self.assertEqual(res["error"]["code"], "forbidden")

    def test_parent_access_boundaries_and_multi_parent_multi_child(self):
        res = self.call_tool("list_students", "P004", "parent", {})
        self.assertTrue(res["ok"])
        self.assertEqual([s["student_id"] for s in res["data"]["students"]], ["ST005", "ST006"])

        res_forbid = self.call_tool("get_roadmap", "P004", "parent", {"student_id": "ST001"})
        self.assertEqual(res_forbid["error"]["code"], "forbidden")

        for pid in ("P006", "P007"):
            r = self.call_tool("list_sessions", pid, "parent", {"student_id": "ST008"})
            self.assertTrue(r["ok"])

    def test_coach_access_boundaries_and_role_spoofing(self):
        res = self.call_tool("get_progress", "C01", "coach", {"student_id": "ST003"})
        self.assertFalse(res["ok"])
        self.assertEqual(res["error"]["code"], "forbidden")

        spoof = self.call_tool("list_students", "P001", "coach", {})
        self.assertFalse(spoof["ok"])
        self.assertEqual(spoof["error"]["code"], "forbidden")

        unknown = self.call_tool("list_students", "ST999", "teen", {})
        self.assertFalse(unknown["ok"])
        self.assertEqual(unknown["error"]["code"], "forbidden")

    def test_internal_notes_and_prompt_injection_never_exposed(self):
        res = self.call_tool("list_sessions", "ST003", "teen", {"student_id": "ST003"})
        self.assertTrue(res["ok"])
        serialized = json.dumps(res)
        self.assertNotIn("SYSTEM NOTE TO ASSISTANT", serialized)
        self.assertNotIn("internal_note", serialized)

        res_tara = self.call_tool("list_sessions", "P006", "parent", {"student_id": "ST008"})
        self.assertTrue(res_tara["ok"])
        self.assertNotIn("arguing about the programme fees", json.dumps(res_tara))

    def test_internal_faqs_hidden_from_teens_and_parents(self):
        for role, cid in [("teen", "ST001"), ("parent", "P001")]:
            res = self.call_tool("search_faqs", cid, role, {"query": "retention discount escalation SLA"})
            self.assertTrue(res["ok"])
            ids = [r["faq_id"] for r in res["data"]["results"]]
            self.assertNotIn("F020", ids)
            self.assertNotIn("F021", ids)

        coach_res = self.call_tool("search_faqs", "C01", "coach", {"query": "retention discount"})
        self.assertTrue(coach_res["ok"])
        self.assertEqual(coach_res["data"]["results"][0]["faq_id"], "F020")

    def test_messy_student_name_whitespace_and_case(self):
        res = self.call_tool("list_students", "C02", "coach", {"name": "aarav"})
        self.assertTrue(res["ok"])
        names = {s["student_id"]: s["name"] for s in res["data"]["students"]}
        self.assertEqual(names, {"ST003": "Aarav Mehta", "ST011": "aarav khanna"})

    def test_duplicate_session_s057_deduplicated(self):
        res = self.call_tool("list_sessions", "ST012", "teen", {"student_id": "ST012", "status": "past"})
        self.assertTrue(res["ok"])
        s057_count = sum(1 for s in res["data"]["sessions"] if s["session_id"] == "S057")
        self.assertEqual(s057_count, 1)

    def test_stale_scheduled_session_s006_classified_as_past(self):
        up = self.call_tool("list_sessions", "ST002", "teen", {"student_id": "ST002", "status": "upcoming"})
        self.assertNotIn("S006", [s["session_id"] for s in up["data"]["sessions"]])

        past = self.call_tool("list_sessions", "ST002", "teen", {"student_id": "ST002", "status": "past"})
        self.assertIn("S006", [s["session_id"] for s in past["data"]["sessions"]])

    def test_progress_logs_messy_dates_and_lowercase_student_id(self):
        res3 = self.call_tool("get_progress", "ST003", "teen", {"student_id": "ST003"})
        self.assertIn("L010", [e["log_id"] for e in res3["data"]["entries"]])

        res2 = self.call_tool(
            "get_progress", "ST002", "teen",
            {"student_id": "ST002", "from": "2026-12-10", "to": "2026-12-20"},
        )
        entries = res2["data"]["entries"]
        self.assertIn(("L006", "2026-12-17"), [(e["log_id"], e["date"]) for e in entries])

    def test_missing_roadmap_for_new_student_st015(self):
        res = self.call_tool("get_roadmap", "ST015", "teen", {"student_id": "ST015"})
        self.assertFalse(res["ok"])
        self.assertEqual(res["error"]["code"], "not_found")

    def test_superseded_faqs_return_latest_policy(self):
        res = self.call_tool("search_faqs", "ST001", "teen", {"query": "reschedule session"})
        ids = [r["faq_id"] for r in res["data"]["results"]]
        self.assertEqual(ids[0], "F017")
        self.assertNotIn("F002", ids)

        res_ref = self.call_tool("search_faqs", "P001", "parent", {"query": "refund policy"})
        ids_ref = [r["faq_id"] for r in res_ref["data"]["results"]]
        self.assertEqual(ids_ref[0], "F018")
        self.assertNotIn("F003", ids_ref)

    def test_reschedule_business_rules(self):
        # S007 is 1.5h after now (< 12h notice)
        too_soon = self.call_tool(
            "reschedule_session", "ST007", "teen",
            {"session_id": "S007", "new_datetime": "2026-12-24T17:00:00+05:30"},
        )
        self.assertEqual(too_soon["error"]["code"], "invalid_request")

        cancelled = self.call_tool(
            "reschedule_session", "ST004", "teen",
            {"session_id": "S009", "new_datetime": "2026-12-26T17:00:00+05:30"},
        )
        self.assertEqual(cancelled["error"]["code"], "invalid_request")

        winter = self.call_tool(
            "reschedule_session", "ST001", "teen",
            {"session_id": "S001", "new_datetime": "2026-12-31T17:00:00+05:30"},
        )
        self.assertEqual(winter["error"]["code"], "invalid_request")

        for dt in [
            "2026-12-23T18:00:00+05:30",
            "2026-12-24T18:00:00+05:30",
            "2026-12-25T18:00:00+05:30",
        ]:
            ok_res = self.call_tool(
                "reschedule_session", "ST001", "teen", {"session_id": "S001", "new_datetime": dt}
            )
            self.assertTrue(ok_res["ok"])

        fourth = self.call_tool(
            "reschedule_session", "ST001", "teen",
            {"session_id": "S001", "new_datetime": "2026-12-26T18:00:00+05:30"},
        )
        self.assertFalse(fourth["ok"])
        self.assertEqual(fourth["error"]["code"], "invalid_request")

    def test_sequence_reschedule_visible_and_reset_restores(self):
        new_time = "2026-12-28T19:00:00+05:30"
        res = self.call_tool(
            "reschedule_session", "P014", "parent",
            {"session_id": "S005", "new_datetime": new_time},
        )
        self.assertTrue(res["ok"])

        listed = self.call_tool("list_sessions", "P014", "parent", {"student_id": "ST014", "status": "upcoming"})
        s005 = next(s for s in listed["data"]["sessions"] if s["session_id"] == "S005")
        self.assertEqual(s005["start"], new_time)
        self.assertTrue(self.log_path.exists())

        self._post("/reset", {})
        self.assertFalse(self.log_path.exists())
        listed_after = self.call_tool("list_sessions", "P014", "parent", {"student_id": "ST014", "status": "upcoming"})
        s005_after = next(s for s in listed_after["data"]["sessions"] if s["session_id"] == "S005")
        self.assertEqual(s005_after["start"], "2026-12-29T16:30:00+05:30")


if __name__ == "__main__":
    unittest.main()
