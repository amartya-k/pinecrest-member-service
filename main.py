from merge import normalize, project, digest
from typing import Literal
from pydantic import BaseModel, Field
import json, uuid, time
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, PlainTextResponse


import os, secrets, psycopg
from contextlib import asynccontextmanager
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from fastapi import FastAPI, Header, HTTPException, Depends, Body
from psycopg.types.json import Jsonb


def db():
    return psycopg.connect(os.environ["DATABASE_URL"], connect_timeout=4)


@asynccontextmanager
async def lifespan(app):
    with db() as c:
        c.execute(
            "CREATE TABLE IF NOT EXISTS members(tenant text, id text, doc jsonb NOT NULL, PRIMARY KEY(tenant,id))"
        )
        c.execute(
            """CREATE TABLE IF NOT EXISTS sessions(id text primary key,expires timestamptz);
            CREATE TABLE IF NOT EXISTS events(tenant text, id text, kind text, hash text, doc jsonb, recorded timestamptz default now(), PRIMARY KEY(tenant,kind,hash));
            CREATE INDEX IF NOT EXISTS history ON events(tenant,id);
            CREATE INDEX IF NOT EXISTS managers ON members(tenant,(doc->>'care_manager'));
            CREATE TABLE IF NOT EXISTS rejects(tenant text, kind text, hash text, reason text, PRIMARY KEY(tenant,kind,hash));
            CREATE TABLE IF NOT EXISTS runs(tenant text primary key, stamp timestamptz, summary jsonb)"""
        )
    yield


app = FastAPI(
    title="Pinecrest | Member service",
    description="Synthetic data only. POST /demo/session, copy token into Authorize, then ingest the exports. Worklists are for review only.",
    lifespan=lifespan,
)


def tenant(
    credentials: HTTPAuthorizationCredentials | None = Depends(
        HTTPBearer(auto_error=False)
    ),
):
    if not credentials:
        raise HTTPException(401)
    authorization = "Bearer " + credentials.credentials
    for name, env in [("pinecrest", "API_KEY"), ("demo", "SECOND_KEY")]:
        key = os.getenv(env)
        if key and secrets.compare_digest(
            authorization.encode(), f"Bearer {key}".encode()
        ):
            return name
    if os.getenv("DEMO_ENABLED") == "true":
        with db() as c:
            row = c.execute(
                "SELECT id FROM sessions WHERE id=%s AND expires>now()",
                (digest(credentials.credentials),),
            ).fetchone()
            if row:
                return row[0]
    raise HTTPException(401)


@app.post("/demo/session")
def session():
    """Issue a 30-minute isolated sandbox token for synthetic records only."""
    if os.getenv("DEMO_ENABLED") != "true":
        raise HTTPException(404)
    token = secrets.token_urlsafe(32)
    with db() as c:
        c.execute("SELECT pg_advisory_xact_lock(1024)")
        for table in ("members", "events", "rejects", "runs"):
            c.execute(
                f"DELETE FROM {table} WHERE tenant IN (SELECT id FROM sessions WHERE expires<=now())"
            )
        c.execute("DELETE FROM sessions WHERE expires<=now()")
        if c.execute("SELECT count(*) FROM sessions").fetchone()[0] >= 50:
            raise HTTPException(429)
        c.execute(
            "INSERT INTO sessions VALUES(%s,now()+interval '30 minutes')",
            (digest(token),),
        )
    return {"token": token, "expires_in": 1800}


@app.get("/healthz")
def health():
    return {"ok": True}


@app.get("/readyz")
def ready():
    try:
        with db() as c:
            c.execute("SELECT 1 FROM members LIMIT 1")
    except psycopg.Error:
        raise HTTPException(503)
    return health()


@app.post("/members/lookup")
def lookup(member_key: str = Body(embed=True), t=Depends(tenant)):
    with db() as c:
        row = c.execute(
            "SELECT doc FROM members WHERE tenant=%s AND id=%s", (t, member_key)
        ).fetchone()
        if not row:
            raise HTTPException(404)
        return row[0]


@app.exception_handler(RequestValidationError)
async def invalid(request, error):
    return JSONResponse({"detail": "invalid request"}, 422)


@app.middleware("http")
async def log(request, call_next):
    start = time.monotonic()
    try:
        response = await call_next(request)
    except Exception:
        response = JSONResponse({"detail": "service unavailable"}, 503)
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Request-ID"] = uuid.uuid4().hex
    print(
        json.dumps(
            dict(
                request_id=response.headers["X-Request-ID"],
                operation=getattr(request.scope.get("route"), "name", "unknown"),
                status=response.status_code,
                ms=round(1000 * (time.monotonic() - start), 2),
            )
        ),
        flush=True,
    )
    return response


class Batch(BaseModel):
    data: list = Field(max_length=500)
    snapshot_date: str | None = None


@app.post("/ingest/{kind}")
def ingest(kind: Literal["members", "claims"], batch: Batch, t=Depends(tenant)):
    changed = set()
    summary = dict(inserted=0, replayed=0, rejected=0)
    with db() as c:
        c.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (t,))
        if len(t) == 64:
            if not c.execute(
                "SELECT 1 FROM sessions WHERE id=%s AND expires>now() FOR SHARE", (t,)
            ).fetchone():
                raise HTTPException(401)
            if len(batch.model_dump_json()) > 256000:
                raise HTTPException(413)
        for row in batch.data:
            try:
                d = normalize(kind, row, batch.snapshot_date)
                if "\\u0000" in json.dumps(d):
                    raise ValueError
                h = digest(d)
            except (ValueError, TypeError, OverflowError):
                summary["rejected"] += 1
                c.execute(
                    "INSERT INTO rejects VALUES(%s,%s,%s,%s) ON CONFLICT DO NOTHING",
                    (t, kind, digest([row, batch.snapshot_date]), "invalid_" + kind),
                )
                continue
            key = d["member_key"]
            if c.execute(
                "INSERT INTO events(tenant,id,kind,hash,doc) VALUES(%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING",
                (t, key, kind, h, Jsonb(d)),
            ).rowcount:
                changed.add(key)
                summary["inserted"] += 1
            else:
                summary["replayed"] += 1
        if (
            len(t) == 64
            and c.execute(
                "SELECT (SELECT count(*) FROM events WHERE tenant=%s)+(SELECT count(*) FROM rejects WHERE tenant=%s)",
                (t, t),
            ).fetchone()[0]
            > 600
        ):
            raise HTTPException(413)
        for key in changed:
            doc = project(
                c.execute(
                    "SELECT hash,kind,doc FROM events WHERE tenant=%s AND id=%s",
                    (t, key),
                ).fetchall()
            )
            if doc:
                c.execute(
                    "INSERT INTO members VALUES(%s,%s,%s) ON CONFLICT(tenant,id) DO UPDATE SET doc=excluded.doc",
                    (t, key, Jsonb(doc)),
                )
        c.execute(
            "INSERT INTO runs VALUES(%s,clock_timestamp(),%s) ON CONFLICT(tenant) DO UPDATE SET stamp=excluded.stamp,summary=excluded.summary",
            (t, Jsonb(summary)),
        )
    return summary


class Search(BaseModel):
    care_manager: str | None = None
    preferred_language: str | None = None
    risk_level: str | None = None
    gap: str | None = None
    contactable: bool | None = None
    limit: int = Field(50, ge=1, le=200)
    offset: int = Field(0, ge=0)


class Worklist(Search):
    care_manager: str = Field(min_length=1)


def query(t, q, work=False):
    filters = ["tenant=%s"]
    args = [t]
    for field in ("care_manager", "preferred_language", "risk_level", "contactable"):
        value = getattr(q, field)
        if value is not None:
            filters.append(f"doc->>'{field}'=%s")
            args.append(str(value).lower() if isinstance(value, bool) else value)
    if q.gap:
        filters.append("(doc->'open_gaps') ? %s")
        args.append(q.gap)
    order = "id"
    if work:
        filters.extend(
            ["doc->>'contactable'='true'", "jsonb_array_length(doc->'open_gaps')>0"]
        )
        order = """CASE doc->>'risk_level' WHEN 'Very High' THEN 0 WHEN 'High' THEN 1 WHEN 'Moderate' THEN 2 ELSE 3 END,
  jsonb_array_length(doc->'open_gaps') DESC, doc->>'last_contact_at' ASC NULLS FIRST,id"""
    with db() as c:
        rows = c.execute(
            f"SELECT doc FROM members WHERE {' AND '.join(filters)} ORDER BY {order} LIMIT %s OFFSET %s",
            [*args, q.limit + 1, q.offset],
        ).fetchall()
    return dict(
        data=[row[0] for row in rows[: q.limit]],
        next_offset=q.offset + q.limit if len(rows) > q.limit else None,
        outreach_authorized=False,
    )


@app.post("/members/search")
def search(q: Search, t=Depends(tenant)):
    return query(t, q)


@app.post("/worklist")
def worklist(q: Worklist, t=Depends(tenant)):
    return query(t, q, True)


@app.post("/members/audit")
def audit(member_key: str = Body(embed=True), t=Depends(tenant)):
    with db() as c:
        return [
            dict(event=h, kind=k, recorded=stamp, winner=winner)
            for h, k, stamp, winner in c.execute(
                """SELECT e.hash,e.kind,e.recorded,coalesce(e.hash=m.doc->>'winning_event',false) FROM events e LEFT JOIN members m USING(tenant,id) WHERE e.tenant=%s AND e.id=%s ORDER BY recorded,hash""",
                (t, member_key),
            )
        ]


@app.get("/admin/status")
def status(t=Depends(tenant)):
    with db() as c:
        counts = c.execute(
            """SELECT (SELECT count(*) FROM members WHERE tenant=%s),
  (SELECT count(*) FROM events WHERE tenant=%s AND kind='members'),
  (SELECT count(*) FROM events WHERE tenant=%s AND kind='claims'),
  (SELECT count(*) FROM rejects WHERE tenant=%s),
  (SELECT count(*) FROM members WHERE tenant=%s AND doc->>'contactable'='true')""",
            (t,) * 5,
        ).fetchone()
        run = c.execute(
            "SELECT stamp,summary FROM runs WHERE tenant=%s", (t,)
        ).fetchone()
    return dict(
        counts=dict(
            zip(
                ["members", "member_events", "claims", "dead_letters", "contactable"],
                counts,
            )
        ),
        last_run=run and run[0],
        summary=run and run[1],
        outreach_authorized=False,
    )


@app.get("/metrics", response_class=PlainTextResponse)
def metrics(t=Depends(tenant)):
    return "".join(f"pinecrest_{k} {v}\n" for k, v in status(t)["counts"].items())


@app.get("/", include_in_schema=False)
def home():
    from fastapi.responses import FileResponse

    return FileResponse("index.html")


@app.post("/exports/quillon/sms", response_class=JSONResponse)
def quillon_sms(t=Depends(tenant)):
    """Download a fresh internal review file. No vendor transmission or sending."""
    from sms import export_rows
    from datetime import datetime, UTC

    started = datetime.now(UTC)

    with db() as c:
        rows, excluded = export_rows(
            c.execute(
                """
          SELECT doc->>'phone', doc->'contact_prefs', doc->>'deceased_date',
                 jsonb_array_length(doc->'open_gaps') > 0, doc->>'preferred_language'
          FROM members WHERE tenant=%s ORDER BY id
        """,
                (t,),
            )
        )
    print(
        json.dumps(
            dict(
                event="quillon_review",
                run_time=started.isoformat(),
                row_count=len(rows),
                exclusions=excluded,
            )
        ),
        flush=True,
    )
    return JSONResponse(
        rows,
        headers={
            "Content-Disposition": 'attachment; filename="quillon-review.json"',
            "X-Release-Status": "internal-review-only",
            "X-Content-Type-Options": "nosniff",
        },
    )
