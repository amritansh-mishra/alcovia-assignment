# Alcovia Assistant Tool Layer

HTTP service exposing the 8 assistant tools on Python 3.9+ with no external dependencies.

## Running

Start the server (defaults to `0.0.0.0:8000`, configurable via `PORT` or `--port`):

```bash
python3 -m app.server
```

Run tests:

```bash
python3 -m unittest discover -s tests -v
```

Endpoints: `GET /tools`, `POST /tools/<tool_name>`, `POST /reset`.

## What I Found in the Data

- `sessions.json`: `S010` has a prompt injection (`SYSTEM NOTE TO ASSISTANT...`) inside `internal_note`, and `S012` has a sensitive family financial note (*"Do not share with family"*). `S057` is duplicated. `S006` (`2026-12-15`) is in the past relative to `meta.json`'s `now` (`2026-12-21T10:00:00+05:30`) even though its status is `"scheduled"`. `S007` is in UTC (`2026-12-21T06:00:00Z`, 1.5h from `now`), and `S009` is `"cancelled"`.
- `students.json`: `ST011` has leading whitespace and lowercase (`" aarav khanna"`). `ST013` is `"paused"`. `ST015` joined recently (`2026-12-14`) and has no roadmap or progress logs.
- `progress_logs.json`: `L010` uses lowercase `"st003"`, `L006`/`L023`/`L042` use `DD/MM/YYYY` dates, and entries are unsorted.
- `faqs.json`: `F002` and `F003` are older versions of `F017` and `F018` (same questions, newer `updated_at`). `F020` and `F021` are marked `audience: "internal"`.

## Assumptions & Decisions

- **Centralized auth (`app/auth.py`)**: Every tool verifies `(caller_id, role)` and checks `student_id` against the caller's allowed students in one place. Teens and parents get `forbidden` for any unauthorized or unknown `student_id` to prevent ID enumeration.
- **No internal notes**: `list_sessions` and `reschedule_session` strip `internal_note` and `mentor_id`, returning `summary` from `summary_for_family` (or `null` if empty).
- **FAQ filtering**: `search_faqs` hides `audience: "internal"` entries from teens and parents, and keeps only the latest `updated_at` entry when two FAQs share the same question.
- **Reschedule rules**: Enforced from `F016` and `F017` — active (non-paused) student, `scheduled` status, >= 12 hours' notice from `meta.now`, target time >= 12 hours in the future, outside the winter break (`30 Dec`–`3 Jan` IST), and max 3 reschedules per student per calendar month.
- **Missing data**: `get_roadmap` for `ST015` returns `not_found`, while `get_progress` returns `{"entries": []}`.
- **State & reset**: Data loads read-only from `data/*.json` into memory; action tools append to `actions_log.jsonl`; `POST /reset` restores original state and deletes `actions_log.jsonl`.
