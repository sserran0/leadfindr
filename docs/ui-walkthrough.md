# Web UI walkthrough

How the leadfindr web UI is built, one PR at a time, and why it's built that way.
Each section matches a PR so the history and this doc tell the same story.

```
Browser (React, PR 2-4)  --HTTP/JSON-->  FastAPI (api.py, PR 1)  -->  db.py / outreach.py  -->  SQLite
                                          same functions the CLI uses
```

---

## PR 1: the API (`src/leadfinder/api.py`)

### What it does

| Endpoint | Purpose |
|---|---|
| `GET /api/meta` | Values for filter dropdowns and forms: stages, outcomes per channel, cities, categories |
| `GET /api/leads` | The leads table: search, filters, sorting, paging |
| `GET /api/leads/{id}` | One lead with its outreach history and linked SOS/OSM records |
| `POST /api/leads/{id}/log` | Log a call, email or visit (moves the stage forward) |
| `PATCH /api/leads/{id}` | Set the stage by hand (used by the pipeline board's drag and drop) |
| `POST /api/leads/{id}/dnc` | Add to do-not-contact |
| `GET /api/pipeline` | Leads grouped by stage for the board |

Try them all at **http://127.0.0.1:8000/docs** after `python -m leadfinder serve`. FastAPI
generates that page from the code, including the request and response shapes.

### Design decisions worth knowing

**1. The API reuses the CLI's logic instead of re-implementing it.**
`POST /log` calls `outreach.log_attempt()`, the same function behind `leadfinder log`.
So the rules (stages only move forward on their own, you can't log outreach to
someone on the do-not-contact list) live in one place. If the UI and CLI each had their
own copy, they would drift apart. The API layer is deliberately thin: it parses the
request, calls existing code, and turns errors into HTTP status codes.

**2. One database connection per request.**
`get_conn()` is a FastAPI *dependency*: FastAPI calls it for each request, hands the
connection to the endpoint, and closes it afterwards (the code after `yield`). SQLite
connections shouldn't be shared between threads, and FastAPI runs regular `def`
endpoints in a thread pool, so sharing one global connection would be a bug.

**3. Sorting goes through a whitelist.**
Column names can't be passed as SQL parameters (`?`), so it's tempting to paste the
`sort` query value straight into the SQL. That would be a SQL injection hole
(`?sort=name; DROP TABLE leads`). `SORTS` maps allowed names to SQL, and anything else
is a 400 error. There's a test for exactly that request.

**4. Errors are 4xx with a readable message, never a 500.**
- Unknown lead: **404**
- Invalid filter, sort, outcome, or a do-not-contact lead: **400**, with the same
  message the CLI prints
- Wrong types or out-of-range values (`limit=1000`, `stage=bogus` in a body):
  **422**, produced automatically by FastAPI from the type hints and Pydantic models

The UI can show `detail` from the error body directly to the user.

**5. Paging is stable.**
Sorting always ends with `l.id` as a tiebreaker. Without it, rows with the same sort value
(say, 200 leads in the "cafe" category) can come back in a different order on each
request, so moving from page 1 to page 2 could skip or repeat rows. NULLs sort last in
both directions so "no date yet" doesn't fill the top of the table.

**6. Defaults match how you actually work.**
Chains and do-not-contact leads are hidden unless you ask for them (`include_chains`,
`include_dnc`). The pipeline board shows the count of `new` leads but not the leads
themselves, because there are about 11,000 of them.

**7. One command runs everything.**
When the React app has been built (`web/dist`, from PR 2), the API also serves it. Any
non-API path returns `index.html` so React can handle routes like `/pipeline`. During
development you'll run Vite's dev server separately for hot reload instead.

**8. It only listens on your machine.**
`serve` binds to `127.0.0.1` by default, so nobody else on your Wi-Fi can open it. That
matters because the database holds business contact info and there's no login.

### Questions you might get asked

- *Why FastAPI instead of Flask?* Request validation and the `/docs` page come from type
  hints, so there's less code to write and the API is documented automatically.
- *Why not async endpoints?* `sqlite3` is a blocking library. Plain `def` endpoints run in
  a thread pool, which is the right fit. `async def` with blocking calls inside would
  stall the server.
- *How fast is it?* Every endpoint answers in under 20 ms on the real database
  (~12,500 leads). The per-row subqueries (times contacted, last contacted) only run
  for the 50 rows on the current page, not the whole table.
