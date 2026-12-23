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


@app.post("/ingest/members")
def ingest(data: list[dict] = Body(embed=True), t=Depends(tenant)):
    with db() as c:
        for d in data:
            if not d.get("member_key"):
                raise HTTPException(422)
            c.execute(
                "INSERT INTO members VALUES(%s,%s,%s) ON CONFLICT DO NOTHING",
                (t, d["member_key"], Jsonb(d)),
            )
    return {"received": len(data)}
