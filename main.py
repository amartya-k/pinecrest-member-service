import os, secrets, psycopg
from contextlib import asynccontextmanager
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
            """CREATE TABLE IF NOT EXISTS events(tenant text, id text, kind text, hash text, doc jsonb, recorded timestamptz default now(), PRIMARY KEY(tenant,kind,hash)); CREATE INDEX IF NOT EXISTS history ON events(tenant,id); CREATE INDEX IF NOT EXISTS managers ON members(tenant,(doc->>'care_manager')); CREATE TABLE IF NOT EXISTS rejects(tenant text, kind text, hash text, reason text, PRIMARY KEY(tenant,kind,hash)); CREATE TABLE IF NOT EXISTS runs(tenant text primary key, stamp timestamptz, summary jsonb)"""
        )
    yield


app = FastAPI(lifespan=lifespan)


def tenant(authorization: str = Header("")):
    for name, env in [("pinecrest", "API_KEY"), ("demo", "SECOND_KEY")]:
        key = os.getenv(env)
        if key and secrets.compare_digest(
            authorization.encode(), f"Bearer {key}".encode()
        ):
            return name
    raise HTTPException(401)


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


from merge import normalize, project, digest
from typing import Literal
from pydantic import BaseModel, Field
import json, uuid, time
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, PlainTextResponse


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
