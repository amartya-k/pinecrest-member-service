import pytest, os, json, uuid
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from fastapi.testclient import TestClient
from main import app, tenant
from merge import normalize, project, digest


@pytest.fixture
def api(monkeypatch):
    monkeypatch.setenv("API_KEY", "fixture")
    monkeypatch.setenv("SECOND_KEY", "other")
    schema = "test_" + uuid.uuid4().hex
    import psycopg

    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        conn.execute("create schema " + schema)
        monkeypatch.setenv("PGOPTIONS", "-c search_path=" + schema)
    with TestClient(app, headers={"Authorization": "Bearer fixture"}) as c:
        yield c
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        conn.execute("drop schema " + schema + " cascade")


def member(key="a", **fields):
    return dict(
        dict(
            member_key=key,
            care_manager="M",
            open_gaps=["A", "B"],
            risk_level="High",
            contact_prefs={"phone": True, "do_not_contact": False},
            phone="555",
        ),
        **fields
    )


def send(c, *rows, day="2026-12-13"):
    r = c.post("/ingest/members", json={"snapshot_date": day, "data": rows})
    assert r.status_code == 200, r.text
    return r.json()


def lookup(c, key="a"):
    return c.post("/members/lookup", json={"member_key": key}).json()


claim = dict(
    member_key="a",
    service_date="2026-12-11",
    received_date="2026-12-16",
    code="A",
    note="closes_gap",
)


def test_replay(api):
    with ThreadPoolExecutor(4) as pool:
        assert sum(pool.map(lambda _: send(api, member())["inserted"], range(4))) == 1
    assert lookup(api)["contactable"]
    assert (
        api.post(
            "/members/lookup",
            json={"member_key": "a"},
            headers={"Authorization": "Bearer other"},
        ).status_code
        == 404
    )
    assert (
        api.post(
            "/members/lookup",
            json={"member_key": "a"},
            headers={"Authorization": "bad"},
        ).status_code
        == 401
    )


def test_claim_first(api):
    for n in [1, 0]:
        assert (
            api.post(
                "/ingest/claims",
                json={"data": [claim, dict(claim, code="B", note="informational")]},
            ).json()["inserted"]
            == 2 * n
        )
    send(api, member())
    assert lookup(api)["open_gaps"] == ["B"]


def test_events(api):
    older = member(last_contact_at="2026-10-02T14:00:00Z")
    newer = member(last_contact_at="2026-10-02T12:00:00-05:00", risk_level="Low")
    send(api, newer, older)
    assert lookup(api)["risk_level"] == "Low"
    send(api, member(contact_prefs=None), day="2026-12-14")
    assert not lookup(api)["contactable"]
    assert "17:00" in lookup(api)["last_contact_at"]


@pytest.mark.parametrize(
    "bad",
    [
        {"deceased_date": "2025-04-02"},
        {"contact_prefs": None},
        {"contact_prefs": {"phone": True, "do_not_contact": True}},
        {"contact_prefs": {"phone": True}},
    ],
)
def test_safety(api, bad):
    send(api, member(), member(**bad))
    assert not lookup(api)["contactable"]


def test_invalid(api):
    assert send(api, {}, member(last_contact_at="yesterday"), member())["rejected"] == 2
    assert lookup(api)["member_key"] == "a"


def test_queue(api):
    send(
        api,
        member("c"),
        member("b"),
        member("low", risk_level="Low"),
        member("x", open_gaps=[]),
        member("off", contact_prefs=None),
        member("y", care_manager="Y"),
        member("urgent", risk_level="Very High"),
        member("a", open_gaps=["A"]),
    )

    def page(offset):
        return api.post(
            "/worklist", json={"care_manager": "M", "limit": 2, "offset": offset}
        ).json()

    assert [m["member_key"] for i in [0, 2, 4] for m in page(i)["data"]] == [
        "urgent",
        "b",
        "c",
        "a",
        "low",
    ]
    assert page(4)["next_offset"] is None
    assert api.post("/members/audit", json={"member_key": "a"}).json()[0]["winner"]
    assert "pinecrest_members 8" in api.get("/metrics").text
    assert api.get("/readyz").status_code == api.get("/healthz").status_code == 200


def test_exports(api):
    if not os.getenv("EXPORT_DIR"):
        pytest.skip("set EXPORT_DIR for private fixture validation")
    root = Path(os.environ["EXPORT_DIR"])
    files = [root / "recent_claims.json", *sorted(root.glob("members_page_*.json"))]

    def load(files):
        for path in files:
            kind = "claims" if path.name.startswith("recent") else "members"
            result = api.post(
                "/ingest/" + kind, json=json.loads(path.read_text())
            ).json()
            assert result["rejected"] == 0
        return api.get("/admin/status").json()["counts"]

    counts = load(files)
    assert counts == load(reversed(files))
    assert counts["members"] == 112 and counts["claims"] == 8
    all_rows = api.post("/members/search", json={"limit": 150}).json()["data"]
    assert sum(m["contact_prefs"]["do_not_contact"] for m in all_rows) == 18
    assert all(
        not m["contactable"] for m in all_rows if m["contact_prefs"]["do_not_contact"]
    )
    assert sum(m["last_contact_at"] is None for m in all_rows) == 21
    raw = {
        m["member_key"]: m for p in files[1:] for m in json.loads(p.read_text())["data"]
    }
    closed = sum(
        len(raw[m["member_key"]]["open_gaps"]) - len(m["open_gaps"]) for m in all_rows
    )
    print("VALIDATION", counts, closed)
    assert closed == 4


def test_sandbox(api, monkeypatch):
    monkeypatch.setenv("DEMO_ENABLED", "true")
    token = api.post("/demo/session").json()["token"]
    api.headers["Authorization"] = "Bearer " + token
    send(api, member())
    assert lookup(api)["member_key"] == "a"
    api.headers["Authorization"] = "Bearer " + api.post("/demo/session").json()["token"]
    assert api.get("/admin/status").json()["counts"]["members"] == 0
    from main import db

    with db() as c:
        c.execute("update sessions set expires=now()")
    assert api.get("/admin/status").status_code == 401
    assert api.post("/demo/session").status_code == 200


def test_redaction(api, capsys):
    secret = "private-test-name"
    assert secret not in api.post("/members/lookup", json={"member_key": [secret]}).text
    send(api, member(first_name=secret))
    assert secret not in capsys.readouterr().out


def test_order_independence():
    events = []
    for row in (
        member(),
        member(contact_prefs=None),
        member(last_contact_at="2026-10-01T12:00:00+01:00"),
    ):
        d = normalize("members", row, "2026-12-13")
        events.append((digest(d), "members", d))
    assert project(events) == project(events[::-1])
    assert not project(events)["contactable"]
