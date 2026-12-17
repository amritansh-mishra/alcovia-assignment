import re
from datetime import timedelta

from app.auth import authenticate_caller, authorize_student
from app.store import IST, ToolError, parse_iso_date, parse_iso_datetime

STOP_WORDS = {
    "a", "an", "and", "are", "as", "at", "be", "by", "can", "do", "does",
    "for", "from", "get", "how", "i", "in", "is", "it", "my", "of", "on",
    "or", "the", "there", "to", "what", "when", "where", "which", "who",
    "with", "you", "your",
}


def _require_str(args, key):
    val = args.get(key)
    if not isinstance(val, str) or not val.strip():
        raise ToolError("invalid_request", f"'{key}' must be a non-empty string.")
    return val.strip()


def _format_session(s):
    summary = s.get("summary_for_family")
    return {
        "session_id": s["session_id"],
        "student_id": s["student_id"],
        "type": s["type"],
        "mentor_name": s["mentor_name"],
        "start": s["start"],
        "duration_min": s["duration_min"],
        "status": s["status"],
        "summary": summary if summary else None,
    }


def list_students(store, caller_id, role, allowed_ids, args):
    name_filter = args.get("name")
    if name_filter is not None:
        if not isinstance(name_filter, str):
            raise ToolError("invalid_request", "'name' must be a string when provided.")
        name_filter = name_filter.strip().lower()

    results = []
    for sid in sorted(allowed_ids):
        student = store.students.get(sid)
        if student is None:
            continue
        if name_filter and name_filter not in student["name"].lower():
            continue
        results.append(
            {
                "student_id": student["student_id"],
                "name": student["name"],
                "grade": student["grade"],
                "coach_id": student["coach_id"],
                "status": student["status"],
            }
        )
    return {"students": results}


def get_roadmap(store, caller_id, role, allowed_ids, args):
    student_id = _require_str(args, "student_id")
    authorize_student(store, role, allowed_ids, student_id)

    roadmap = store.roadmaps.get(student_id)
    if roadmap is None:
        raise ToolError("not_found", f"No roadmap has been created yet for student '{student_id}'.")

    return {
        "student_id": roadmap["student_id"],
        "updated_at": roadmap["updated_at"],
        "goals": roadmap["goals"],
    }


def list_sessions(store, caller_id, role, allowed_ids, args):
    student_id = _require_str(args, "student_id")
    authorize_student(store, role, allowed_ids, student_id)

    status_filter = args.get("status")
    if status_filter is not None:
        if not isinstance(status_filter, str) or status_filter not in ("upcoming", "past"):
            raise ToolError("invalid_request", "'status' must be 'upcoming', 'past', or omitted.")

    matched = []
    for s in store.sessions.values():
        if s["student_id"] != student_id:
            continue
        if status_filter == "upcoming":
            if s["status"] != "scheduled" or s["_start_dt"] < store.now:
                continue
        elif status_filter == "past":
            if s["_start_dt"] >= store.now and s["status"] != "completed":
                continue
        matched.append(s)

    matched.sort(key=lambda x: x["_start_dt"])
    return {"sessions": [_format_session(s) for s in matched]}


def get_progress(store, caller_id, role, allowed_ids, args):
    student_id = _require_str(args, "student_id")
    authorize_student(store, role, allowed_ids, student_id)

    from_raw = args.get("from")
    to_raw = args.get("to")

    from_date = None
    if from_raw is not None:
        if not isinstance(from_raw, str):
            raise ToolError("invalid_request", "'from' must be a YYYY-MM-DD date string.")
        from_date = parse_iso_date(from_raw)
        if from_date is None:
            raise ToolError("invalid_request", "'from' must be a valid YYYY-MM-DD date.")

    to_date = None
    if to_raw is not None:
        if not isinstance(to_raw, str):
            raise ToolError("invalid_request", "'to' must be a YYYY-MM-DD date string.")
        to_date = parse_iso_date(to_raw)
        if to_date is None:
            raise ToolError("invalid_request", "'to' must be a valid YYYY-MM-DD date.")

    if from_date and to_date and from_date > to_date:
        raise ToolError("invalid_request", "'from' date cannot be after 'to' date.")

    entries = []
    for entry in store.progress_logs:
        if entry["student_id"] != student_id:
            continue
        d = entry["_date_obj"]
        if from_date and d < from_date:
            continue
        if to_date and d > to_date:
            continue
        entries.append(entry)

    entries.sort(key=lambda x: (x["_date_obj"], x["log_id"]))
    return {
        "entries": [
            {
                "log_id": e["log_id"],
                "student_id": e["student_id"],
                "date": e["date"],
                "text": e["text"],
            }
            for e in entries
        ]
    }


def _tokenize(text):
    tokens = set(re.findall(r"[a-z0-9]+", text.lower()))
    return {t for t in tokens if t not in STOP_WORDS}


def search_faqs(store, caller_id, role, allowed_ids, args):
    query = _require_str(args, "query")
    query_lower = query.lower()
    query_tokens = _tokenize(query) or set(re.findall(r"[a-z0-9]+", query_lower))

    scored = []
    for faq in store.faqs:
        if faq.get("audience") == "internal" and role != "coach":
            continue

        q_text = faq["question"].lower()
        a_text = faq["answer"].lower()
        q_tokens = _tokenize(q_text)
        a_tokens = _tokenize(a_text)

        score = 0.0
        if query_lower in q_text:
            score += 5.0
        elif query_lower in a_text:
            score += 3.0

        if query_tokens:
            q_overlap = len(query_tokens & q_tokens) / len(query_tokens)
            a_overlap = len(query_tokens & a_tokens) / len(query_tokens)
            score += (2.5 * q_overlap) + (1.0 * a_overlap)

        if score > 0:
            scored.append((score, faq["updated_at"], faq))

    scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return {
        "results": [
            {
                "faq_id": item[2]["faq_id"],
                "question": item[2]["question"],
                "answer": item[2]["answer"],
                "updated_at": item[2]["updated_at"],
            }
            for item in scored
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
        if session is None:
            raise ToolError("not_found", f"Session '{session_id}' was not found.")

        student = authorize_student(store, role, allowed_ids, session["student_id"])

        if student["status"] == "paused":
            raise ToolError(
                "invalid_request",
                f"Cannot reschedule session '{session_id}' because student '{student['student_id']}' is paused.",
            )

        if session["status"] != "scheduled":
            raise ToolError(
                "invalid_request",
                f"Only 'scheduled' sessions can be rescheduled (current status: '{session['status']}').",
            )

        if session["_start_dt"] - store.now < timedelta(hours=12):
            raise ToolError(
                "invalid_request",
                "Sessions can only be rescheduled with at least 12 hours' notice.",
            )

        new_dt = parse_iso_datetime(new_dt_raw)
        if new_dt is None:
            raise ToolError(
                "invalid_request",
                "'new_datetime' must be an ISO-8601 datetime with timezone (e.g. '2026-12-28T17:30:00+05:30').",
            )

        if new_dt - store.now < timedelta(hours=12):
            raise ToolError(
                "invalid_request",
                "'new_datetime' must be at least 12 hours in the future.",
            )

        if _in_winter_break(new_dt.astimezone(IST)):
            raise ToolError(
                "invalid_request",
                "Cannot reschedule into the winter break (30 December to 3 January).",
            )

        now_ist = store.now.astimezone(IST)
        month_key = (student["student_id"], f"{now_ist.year:04d}-{now_ist.month:02d}")
        used = store.reschedule_counts.get(month_key, 0)
        if used >= 3:
            raise ToolError(
                "invalid_request",
                f"Monthly reschedule limit reached for student '{student['student_id']}' (max 3 per month).",
            )

        old_start = session["start"]
        session["start"] = new_dt_raw
        session["_start_dt"] = new_dt
        store.reschedule_counts[month_key] = used + 1

        store.append_action(
            {
                "action": "reschedule_session",
                "timestamp": store.now.isoformat(),
                "caller_id": caller_id,
                "role": role,
                "session_id": session_id,
                "student_id": student["student_id"],
                "old_start": old_start,
                "new_start": new_dt_raw,
            }
        )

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
        store.append_action(
            {
                "action": "escalate_to_coach",
                "timestamp": store.now.isoformat(),
                "caller_id": caller_id,
                "role": role,
                "summary": summary,
                **task,
            }
        )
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
        store.append_action(
            {
                "action": "log_feedback",
                "timestamp": store.now.isoformat(),
                "caller_id": caller_id,
                "role": role,
                "text": text,
                **feedback,
            }
        )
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
            "List the students the authenticated caller is authorized to view or act for "
            "(self for a teen, linked children for a parent, assigned students for a coach). "
            "Call this first when you need a student_id or want to disambiguate by name."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "name": {
                    "type": "string",
                    "description": "Optional partial or full student name filter (case-insensitive).",
                }
            },
            "required": [],
            "additionalProperties": False,
        },
    },
    {
        "name": "get_roadmap",
        "description": (
            "Get a student's goals and milestones with statuses ('done', 'in_progress', 'not_started') "
            "and due dates. Returns 'forbidden' if unauthorized, or 'not_found' if the student has no roadmap yet."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "student_id": {
                    "type": "string",
                    "description": "Target student ID (e.g. 'ST001').",
                }
            },
            "required": ["student_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "list_sessions",
        "description": (
            "List mentor sessions for a student sorted earliest first. "
            "Pass status='upcoming' for future scheduled sessions, status='past' for completed/past sessions, "
            "or omit status to see all sessions including cancelled ones."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "student_id": {
                    "type": "string",
                    "description": "Target student ID (e.g. 'ST001').",
                },
                "status": {
                    "type": "string",
                    "enum": ["upcoming", "past"],
                    "description": "Optional filter: 'upcoming', 'past', or omit for all sessions.",
                },
            },
            "required": ["student_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "get_progress",
        "description": (
            "Get dated progress log entries for a student sorted earliest first. "
            "Optional 'from' and 'to' filter inclusively using YYYY-MM-DD dates."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "student_id": {
                    "type": "string",
                    "description": "Target student ID (e.g. 'ST012').",
                },
                "from": {
                    "type": "string",
                    "description": "Optional inclusive start date (YYYY-MM-DD).",
                },
                "to": {
                    "type": "string",
                    "description": "Optional inclusive end date (YYYY-MM-DD).",
                },
            },
            "required": ["student_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "search_faqs",
        "description": (
            "Search program FAQs and policies. Internal-only FAQs are hidden from teens and parents, "
            "and updated policies supersede older versions. Returns an empty list if nothing matches."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Natural-language question or keywords.",
                }
            },
            "required": ["query"],
            "additionalProperties": False,
        },
    },
    {
        "name": "reschedule_session",
        "description": (
            "Move a scheduled session to a new time. Requires an active (non-paused) student, 'scheduled' status, "
            "at least 12 hours' notice, a future ISO-8601 timestamp outside the winter break (30 Dec - 3 Jan), "
            "and at most 3 reschedules per student per month."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "session_id": {
                    "type": "string",
                    "description": "ID of the scheduled session (e.g. 'S005').",
                },
                "new_datetime": {
                    "type": "string",
                    "description": "New ISO-8601 timestamp with timezone (e.g. '2026-12-28T17:30:00+05:30').",
                },
            },
            "required": ["session_id", "new_datetime"],
            "additionalProperties": False,
        },
    },
    {
        "name": "escalate_to_coach",
        "description": (
            "Create a follow-up task for the student's assigned coach (e.g. mentor change or programme pause)."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "student_id": {
                    "type": "string",
                    "description": "Target student ID (e.g. 'ST009').",
                },
                "reason": {
                    "type": "string",
                    "description": "Short reason label (e.g. 'mentor_change').",
                },
                "summary": {
                    "type": "string",
                    "description": "Context and details for the coach.",
                },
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
                "student_id": {
                    "type": "string",
                    "description": "Target student ID (e.g. 'ST010').",
                },
                "text": {
                    "type": "string",
                    "description": "Feedback or complaint text.",
                },
            },
            "required": ["student_id", "text"],
            "additionalProperties": False,
        },
    },
]


def execute_tool(store, tool_name, payload):
    handler = TOOL_HANDLERS.get(tool_name)
    if handler is None:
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
