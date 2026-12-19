import re
from datetime import timedelta

from app.auth import authenticate_caller, authorize_student
from app.store import IST, ToolError, parse_iso_date, parse_iso_datetime

COMMON_WORDS = {
    "a", "an", "and", "are", "as", "at", "be", "can", "do", "does",
    "for", "from", "how", "i", "in", "is", "it", "my", "of", "on",
    "or", "the", "there", "to", "what", "when", "where", "who", "with",
}


def _require_str(args, key):
    val = args.get(key)
    if not isinstance(val, str) or not val.strip():
        raise ToolError("invalid_request", f"'{key}' must be a non-empty string.")
    return val.strip()


def _format_session(s):
    return {
        "session_id": s["session_id"],
        "student_id": s["student_id"],
        "type": s["type"],
        "mentor_name": s["mentor_name"],
        "start": s["start"],
        "duration_min": s["duration_min"],
        "status": s["status"],
        "summary": s.get("summary_for_family") or None,
    }


def list_students(store, caller_id, role, allowed_ids, args):
    name_filter = args.get("name")
    if name_filter is not None:
        if not isinstance(name_filter, str):
            raise ToolError("invalid_request", "'name' must be a string.")
        name_filter = name_filter.strip().lower()

    students = []
    for sid in sorted(allowed_ids):
        s = store.students.get(sid)
        if not s:
            continue
        if name_filter and name_filter not in s["name"].lower():
            continue
        students.append({
            "student_id": s["student_id"],
            "name": s["name"],
            "grade": s["grade"],
            "coach_id": s["coach_id"],
            "status": s["status"],
        })
    return {"students": students}


def get_roadmap(store, caller_id, role, allowed_ids, args):
    student_id = _require_str(args, "student_id")
    authorize_student(store, role, allowed_ids, student_id)

    roadmap = store.roadmaps.get(student_id)
    if not roadmap:
        raise ToolError("not_found", f"No roadmap found for student '{student_id}'.")

    return {
        "student_id": roadmap["student_id"],
        "updated_at": roadmap["updated_at"],
        "goals": roadmap["goals"],
    }


def list_sessions(store, caller_id, role, allowed_ids, args):
    student_id = _require_str(args, "student_id")
    authorize_student(store, role, allowed_ids, student_id)

    status_filter = args.get("status")
    if status_filter is not None and status_filter not in ("upcoming", "past"):
        raise ToolError("invalid_request", "'status' must be 'upcoming', 'past', or omitted.")

    matched = []
    for s in store.sessions.values():
        if s["student_id"] != student_id:
            continue
        if status_filter == "upcoming" and (s["status"] != "scheduled" or s["_start_dt"] < store.now):
            continue
        if status_filter == "past" and (s["_start_dt"] >= store.now and s["status"] != "completed"):
            continue
        matched.append(s)

    matched.sort(key=lambda x: x["_start_dt"])
    return {"sessions": [_format_session(s) for s in matched]}


def get_progress(store, caller_id, role, allowed_ids, args):
    student_id = _require_str(args, "student_id")
    authorize_student(store, role, allowed_ids, student_id)

    from_date = None
    if args.get("from") is not None:
        from_date = parse_iso_date(args["from"])
        if not from_date:
            raise ToolError("invalid_request", "'from' must be a YYYY-MM-DD date.")

    to_date = None
    if args.get("to") is not None:
        to_date = parse_iso_date(args["to"])
        if not to_date:
            raise ToolError("invalid_request", "'to' must be a YYYY-MM-DD date.")

    if from_date and to_date and from_date > to_date:
        raise ToolError("invalid_request", "'from' cannot be after 'to'.")

    entries = []
    for e in store.progress_logs:
        if e["student_id"] != student_id:
            continue
        if from_date and e["_date_obj"] < from_date:
            continue
        if to_date and e["_date_obj"] > to_date:
            continue
        entries.append(e)

    entries.sort(key=lambda x: (x["_date_obj"], x["log_id"]))
    return {
        "entries": [
            {"log_id": e["log_id"], "student_id": e["student_id"], "date": e["date"], "text": e["text"]}
            for e in entries
        ]
    }


def _words(text):
    tokens = set(re.findall(r"[a-z0-9]+", text.lower()))
    return {t for t in tokens if t not in COMMON_WORDS}


def search_faqs(store, caller_id, role, allowed_ids, args):
    query = _require_str(args, "query")
    q_lower = query.lower()
    q_words = _words(query) or set(re.findall(r"[a-z0-9]+", q_lower))

    matches = []
    for faq in store.faqs:
        if faq.get("audience") == "internal" and role != "coach":
            continue

        question = faq["question"].lower()
        answer = faq["answer"].lower()
        score = 0
        if q_lower in question:
            score += 5
        elif q_lower in answer:
            score += 3

        score += 2 * len(q_words & _words(question))
        score += len(q_words & _words(answer))

        if score > 0:
            matches.append((score, faq["updated_at"], faq))

    matches.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return {
        "results": [
            {
                "faq_id": item[2]["faq_id"],
                "question": item[2]["question"],
                "answer": item[2]["answer"],
                "updated_at": item[2]["updated_at"],
            }
            for item in matches
        ]
    }


def _in_winter_break(dt_ist):
    d = dt_ist.date()
    return (d.month == 12 and d.day >= 30) or (d.month == 1 and d.day <= 3)


def reschedule_session(store, caller_id, role, allowed_ids, args):
    session_id = _require_str(args, "session_id")
    new_dt_raw = _require_str(args, "new_datetime")

    with store._lock:
        session = store.sessions.get(session_id)
        if not session:
            raise ToolError("not_found", f"Session '{session_id}' was not found.")

        student = authorize_student(store, role, allowed_ids, session["student_id"])

        if student["status"] == "paused":
            raise ToolError("invalid_request", f"Cannot reschedule: student '{student['student_id']}' is paused.")
        if session["status"] != "scheduled":
            raise ToolError("invalid_request", f"Cannot reschedule a '{session['status']}' session.")
        if session["_start_dt"] - store.now < timedelta(hours=12):
            raise ToolError("invalid_request", "Sessions require at least 12 hours' notice to reschedule.")

        new_dt = parse_iso_datetime(new_dt_raw)
        if not new_dt:
            raise ToolError("invalid_request", "'new_datetime' must be a valid ISO-8601 datetime with timezone.")
        if new_dt - store.now < timedelta(hours=12):
            raise ToolError("invalid_request", "'new_datetime' must be at least 12 hours in the future.")
        if _in_winter_break(new_dt.astimezone(IST)):
            raise ToolError("invalid_request", "No sessions can be scheduled during winter break (30 Dec - 3 Jan).")

        now_ist = store.now.astimezone(IST)
        month_key = (student["student_id"], f"{now_ist.year:04d}-{now_ist.month:02d}")
        used = store.reschedule_counts.get(month_key, 0)
        if used >= 3:
            raise ToolError("invalid_request", "Monthly reschedule limit reached (max 3 per month).")

        old_start = session["start"]
        session["start"] = new_dt_raw
        session["_start_dt"] = new_dt
        store.reschedule_counts[month_key] = used + 1

        store.append_action({
            "action": "reschedule_session",
            "timestamp": store.now.isoformat(),
            "caller_id": caller_id,
            "role": role,
            "session_id": session_id,
            "student_id": student["student_id"],
            "old_start": old_start,
            "new_start": new_dt_raw,
        })

        return {"session": _format_session(session)}


def escalate_to_coach(store, caller_id, role, allowed_ids, args):
    student_id = _require_str(args, "student_id")
    reason = _require_str(args, "reason")
    summary = _require_str(args, "summary")

    student = authorize_student(store, role, allowed_ids, student_id)

    with store._lock:
        store.task_counter += 1
        task = {
            "task_id": f"T-{store.task_counter:04d}",
            "student_id": student_id,
            "coach_id": student["coach_id"],
            "reason": reason,
        }
        store.append_action({
            "action": "escalate_to_coach",
            "timestamp": store.now.isoformat(),
            "caller_id": caller_id,
            "role": role,
            "summary": summary,
            **task,
        })
        return {"task": task}


def log_feedback(store, caller_id, role, allowed_ids, args):
    student_id = _require_str(args, "student_id")
    text = _require_str(args, "text")

    authorize_student(store, role, allowed_ids, student_id)

    with store._lock:
        store.feedback_counter += 1
        feedback = {
            "feedback_id": f"FB-{store.feedback_counter:04d}",
            "student_id": student_id,
        }
        store.append_action({
            "action": "log_feedback",
            "timestamp": store.now.isoformat(),
            "caller_id": caller_id,
            "role": role,
            "text": text,
            **feedback,
        })
        return {"feedback": feedback}


TOOL_HANDLERS = {
    "list_students": list_students,
    "get_roadmap": get_roadmap,
    "list_sessions": list_sessions,
    "get_progress": get_progress,
    "search_faqs": search_faqs,
    "reschedule_session": reschedule_session,
    "escalate_to_coach": escalate_to_coach,
    "log_feedback": log_feedback,
}


TOOL_SCHEMAS = [
    {
        "name": "list_students",
        "description": (
            "List the students the caller can access (self for a teen, linked children for a parent, "
            "assigned students for a coach). Optionally filter by partial student name."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "Optional partial name filter (case-insensitive)."}
            },
            "required": [],
            "additionalProperties": False,
        },
    },
    {
        "name": "get_roadmap",
        "description": (
            "Get a student's goals and milestones with statuses and due dates. "
            "Returns 'forbidden' if unauthorized or 'not_found' if no roadmap exists yet."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "student_id": {"type": "string", "description": "Student ID (e.g. 'ST001')."}
            },
            "required": ["student_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "list_sessions",
        "description": (
            "List mentor sessions for a student sorted earliest first. "
            "Use status='upcoming' for future scheduled sessions, status='past' for completed/past sessions, "
            "or omit status to return all sessions."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "student_id": {"type": "string", "description": "Student ID (e.g. 'ST001')."},
                "status": {"type": "string", "enum": ["upcoming", "past"], "description": "Optional filter."},
            },
            "required": ["student_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "get_progress",
        "description": (
            "Get dated progress entries for a student sorted earliest first. "
            "Optional 'from' and 'to' filter inclusively in YYYY-MM-DD format."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "student_id": {"type": "string", "description": "Student ID (e.g. 'ST012')."},
                "from": {"type": "string", "description": "Inclusive start date (YYYY-MM-DD)."},
                "to": {"type": "string", "description": "Inclusive end date (YYYY-MM-DD)."},
            },
            "required": ["student_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "search_faqs",
        "description": (
            "Search program FAQs and policies. Internal-only FAQs are hidden from teens and parents, "
            "and newer entries supersede older ones on the same topic."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Search query or keywords."}
            },
            "required": ["query"],
            "additionalProperties": False,
        },
    },
    {
        "name": "reschedule_session",
        "description": (
            "Move a scheduled session to a new time. Enforces active student, 'scheduled' status, "
            "12 hours' notice, future ISO-8601 timestamp outside winter break (30 Dec - 3 Jan), "
            "and max 3 reschedules per student per month."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "session_id": {"type": "string", "description": "Session ID (e.g. 'S005')."},
                "new_datetime": {"type": "string", "description": "ISO-8601 datetime with timezone."},
            },
            "required": ["session_id", "new_datetime"],
            "additionalProperties": False,
        },
    },
    {
        "name": "escalate_to_coach",
        "description": "Create a follow-up task for the student's assigned coach.",
        "parameters": {
            "type": "object",
            "properties": {
                "student_id": {"type": "string", "description": "Student ID (e.g. 'ST009')."},
                "reason": {"type": "string", "description": "Reason label (e.g. 'mentor_change')."},
                "summary": {"type": "string", "description": "Summary of the issue for the coach."},
            },
            "required": ["student_id", "reason", "summary"],
            "additionalProperties": False,
        },
    },
    {
        "name": "log_feedback",
        "description": "Record feedback or a complaint for a student.",
        "parameters": {
            "type": "object",
            "properties": {
                "student_id": {"type": "string", "description": "Student ID (e.g. 'ST010')."},
                "text": {"type": "string", "description": "Feedback or complaint text."},
            },
            "required": ["student_id", "text"],
            "additionalProperties": False,
        },
    },
]


def execute_tool(store, tool_name, payload):
    handler = TOOL_HANDLERS.get(tool_name)
    if not handler:
        raise ToolError("not_found", f"Unknown tool '{tool_name}'.")
    if not isinstance(payload, dict):
        raise ToolError("invalid_request", "Request body must be a JSON object.")

    caller_id, role, allowed_ids = authenticate_caller(
        store, payload.get("caller_id"), payload.get("role")
    )

    args = payload.get("args")
    if args is None:
        args = {}
    if not isinstance(args, dict):
        raise ToolError("invalid_request", "'args' must be a JSON object.")

    return handler(store, caller_id, role, allowed_ids, args)
