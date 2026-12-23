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
