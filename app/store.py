import json
import threading
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

IST = timezone(timedelta(hours=5, minutes=30))


class ToolError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


def parse_iso_datetime(value):
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return None
    return dt


def parse_flexible_date(value):
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    for fmt in ("%Y-%m-%d", "%d/%m/%Y"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def parse_iso_date(value):
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        return datetime.strptime(value.strip(), "%Y-%m-%d").date()
    except ValueError:
        return None


class DataStore:
    def __init__(self, data_dir, log_path):
        self.data_dir = Path(data_dir)
        self.log_path = Path(log_path)
        self._lock = threading.RLock()
        self.reset()

    def _load(self, filename):
        with (self.data_dir / filename).open("r", encoding="utf-8") as f:
            return json.load(f)

    def reset(self):
        with self._lock:
            meta = self._load("meta.json")
            now_dt = parse_iso_datetime(meta["now"])
            if now_dt is None:
                raise ValueError("Invalid 'now' timestamp in meta.json")
            self.now = now_dt

            self.students = {}
            for s in self._load("students.json"):
                item = dict(s)
                item["name"] = item["name"].strip()
                self.students[item["student_id"]] = item

            self.parents = {p["parent_id"]: dict(p) for p in self._load("parents.json")}
            self.coaches = {c["coach_id"]: dict(c) for c in self._load("coaches.json")}
            self.roadmaps = {r["student_id"]: dict(r) for r in self._load("roadmaps.json")}

            self.sessions = {}
            for s in self._load("sessions.json"):
                sid = s["session_id"]
                if sid in self.sessions:
                    continue
                dt = parse_iso_datetime(s["start"])
                if dt is None:
                    continue
                item = dict(s)
                item["_start_dt"] = dt
                self.sessions[sid] = item

            self.progress_logs = []
            for entry in self._load("progress_logs.json"):
                parsed = parse_flexible_date(entry["date"])
                if parsed is None:
                    continue
                self.progress_logs.append(
                    {
                        "log_id": entry["log_id"],
                        "student_id": entry["student_id"].strip().upper(),
                        "date": parsed.isoformat(),
                        "_date_obj": parsed,
                        "text": entry["text"],
                    }
                )

            # Deduplicate superseded FAQs by keeping the latest updated_at per question
            latest_faqs = {}
            for faq in self._load("faqs.json"):
                key = " ".join(faq["question"].lower().split())
                prev = latest_faqs.get(key)
                if prev is None or faq["updated_at"] > prev["updated_at"]:
                    latest_faqs[key] = dict(faq)
            self.faqs = list(latest_faqs.values())

            self.reschedule_counts = {}
            self.task_counter = 0
            self.feedback_counter = 0

            if self.log_path.exists():
                self.log_path.unlink()

    def append_action(self, record):
        with self._lock:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            with self.log_path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(record, ensure_ascii=False) + "\n")
