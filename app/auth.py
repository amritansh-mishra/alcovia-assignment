from app.store import ToolError

VALID_ROLES = ("teen", "parent", "coach")


def authenticate_caller(store, caller_id, role):
    if not isinstance(caller_id, str) or not caller_id.strip():
        raise ToolError("invalid_request", "'caller_id' must be a non-empty string.")
    if not isinstance(role, str) or role not in VALID_ROLES:
        raise ToolError("invalid_request", "'role' must be 'teen', 'parent', or 'coach'.")

    cid = caller_id.strip()

    if role == "teen":
        if cid not in store.students:
            raise ToolError("forbidden", "Caller is not a recognized student.")
        return cid, role, {cid}

    if role == "parent":
        parent = store.parents.get(cid)
        if parent is None:
            raise ToolError("forbidden", "Caller is not a recognized parent.")
        return cid, role, set(parent.get("student_ids", []))

    coach = store.coaches.get(cid)
    if coach is None:
        raise ToolError("forbidden", "Caller is not a recognized coach.")
    return cid, role, set(coach.get("student_ids", []))


def authorize_student(store, role, allowed_ids, student_id):
    if not isinstance(student_id, str) or not student_id.strip():
        raise ToolError("invalid_request", "'student_id' must be a non-empty string.")

    sid = student_id.strip()

    if sid not in allowed_ids:
        # Avoid leaking valid student IDs to teens/parents
        if role == "coach" and sid not in store.students:
            raise ToolError("not_found", f"Student '{sid}' was not found.")
        raise ToolError("forbidden", f"You do not have permission to access student '{sid}'.")

    student = store.students.get(sid)
    if student is None:
        raise ToolError("not_found", f"Student '{sid}' was not found.")
    return student
