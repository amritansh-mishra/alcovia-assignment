import json
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

IST = timezone(timedelta(hours=5, minutes=30))


class ToolError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


def parse_iso_datetime(value):
    if not isinstance(value, str):
        return None
    text = value.strip().replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(text)
        return dt if dt.tzinfo else None
    except ValueError:
        return None


def parse_iso_date(value):
    if not isinstance(value, str):
        return None
    try:
        return datetime.strptime(value.strip(), "%Y-%m-%d").date()
    except ValueError:
        return None


def _parse_log_date(value):
    for fmt in ("%Y-%m-%d", "%d/%m/%Y"):
        try:
            return datetime.strptime(value.strip(), fmt).date()
        except ValueError:
            pass
    return None


class DataStore:
    def __init__(self, data_dir, log_path):
        self.data_dir = Path(data_dir)
        self.log_path = Path(log_path)
        self._lock = threading.RLock()
        self.reset()

    def _load(self, filename):
        with (self.data_dir / filename).open() as f:
            return json.load(f)

    def reset(self):
        with self._lock:
            self.now = parse_iso_datetime(self._load("meta.json")["now"])

            self.students = {}
            for s in self._load("students.json"):
                s["name"] = s["name"].strip()
                self.students[s["student_id"]] = s

            self.parents = {p["parent_id"]: p for p in self._load("parents.json")}
            self.coaches = {c["coach_id"]: c for c in self._load("coaches.json")}
            self.roadmaps = {r["student_id"]: r for r in self._load("roadmaps.json")}

            self.sessions = {}
            for s in self._load("sessions.json"):
                sid = s["session_id"]
                if sid not in self.sessions:
                    s["_start_dt"] = parse_iso_datetime(s["start"])
                    self.sessions[sid] = s

            self.progress_logs = []
            for entry in self._load("progress_logs.json"):
                parsed = _parse_log_date(entry["date"])
                self.progress_logs.append({
                    "log_id": entry["log_id"],
                    "student_id": entry["student_id"].strip().upper(),
                    "date": parsed.isoformat(),
                    "_date_obj": parsed,
                    "text": entry["text"],
                })

            latest_faqs = {}
            for faq in self._load("faqs.json"):
                key = " ".join(faq["question"].lower().split())
                if key not in latest_faqs or faq["updated_at"] > latest_faqs[key]["updated_at"]:
                    latest_faqs[key] = faq
            self.faqs = list(latest_faqs.values())

            self.reschedule_counts = {}
            self.task_counter = 0
            self.feedback_counter = 0

            if self.log_path.exists():
                self.log_path.unlink()

    def append_action(self, record):
        with self._lock:
            with self.log_path.open("a") as f:
                f.write(json.dumps(record) + "\n")
