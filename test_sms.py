from test_api import api, member, send, claim

URL = "/exports/quillon/sms"


def sms(key="a", number="(804) 555-0101", **kw):
    return member(
        key,
        phone=number,
        contact_prefs={"sms": True, "phone": False, "do_not_contact": False},
        preferred_language="en",
        **kw
    )


def test_regenerate(api):
    row = sms(open_gaps=["A"])
    send(api, row)
    first = api.post(URL)
    assert first.status_code == 200
    assert first.headers["cache-control"] == "no-store"
    assert "attachment" in first.headers["content-disposition"]
    assert first.json() == [
        {"phone": "+18045550101", "language": "en", "template_code": "GENERIC_REMINDER"}
    ]
    send(api, row)
    assert api.post(URL).content == first.content
    assert api.post(URL, headers={"Authorization": "Bearer other"}).json() == []
    assert api.post(URL, headers={"Authorization": ""}).status_code == 401
    api.post("/ingest/claims", json={"data": [claim]})
    assert api.post(URL).json() == []


def test_exclusions(api):
    rows = [
        sms("dead", "8045550102", deceased_date="2026-11-30"),
        sms("closed", "8045550103", open_gaps=[]),
        sms("bad", "5550104"),
    ]
    for i, prefs in enumerate(
        [
            None,
            {},
            dict(sms=True),
            dict(sms=True, do_not_contact=True),
            dict(phone=True, sms=False, do_not_contact=False),
            dict(sms="true", do_not_contact=False),
        ]
    ):
        rows.append(dict(sms(str(i), "804555011" + str(i)), contact_prefs=prefs))
    send(api, *rows)
    assert api.post(URL).json() == []
    send(api, sms())
    send(
        api,
        dict(sms(), contact_prefs={"sms": False, "do_not_contact": False}),
        day="2026-12-14",
    )
    send(api, sms())
    assert api.post(URL).json() == []


def test_shared_destination(api, capsys):
    send(
        api,
        sms(),
        dict(sms("b", "+1 804-555-0101"), preferred_language="es"),
        dict(sms("c"), contact_prefs={"sms": True, "do_not_contact": True}),
    )
    rows = api.post(URL).json()
    assert [r["language"] for r in rows] == ["en", "es"]
    assert rows[0]["phone"] == rows[1]["phone"]
    log = capsys.readouterr().out
    assert (
        "8045550101" not in log
        and "blocked_or_unknown" in log
        and "run_time" in log
        and "row_count" in log
    )


def test_exports_sms(api):
    import os, json, pytest
    from pathlib import Path
    from collections import Counter
    from sms import destination

    if not os.getenv("EXPORT_DIR"):
        pytest.skip("provide original exports")
    root = Path(os.environ["EXPORT_DIR"])
    docs = [json.loads(p.read_text()) for p in root.glob("members_page_*.json")]
    claims = json.loads((root / "recent_claims.json").read_text())
    for page in docs:
        api.post("/ingest/members", json=page)
    api.post("/ingest/claims", json=claims)
    rows = api.post(URL).json()
    source = [r for page in docs for r in page["data"]]

    expected = []
    for r in source:
        p = destination(r["phone"])
        closed = {
            c["code"]
            for c in claims["data"]
            if c["member_key"] == r["member_key"] and c["note"] == "closes_gap"
        }
        if (
            p
            and r["contact_prefs"]["sms"]
            and not r["contact_prefs"]["do_not_contact"]
            and not r["deceased_date"]
            and set(r["open_gaps"]) - closed
        ):
            expected.append((p, "es" if r["preferred_language"] == "es" else "en"))
    print("REVIEW ROWS", len(rows), Counter(r["language"] for r in rows))
    assert (
        Counter((r["phone"], r["language"]) for r in rows) == Counter(expected) and rows
    )
    assert all(
        set(r) == {"phone", "language", "template_code"}
        and r["template_code"] == "GENERIC_REMINDER"
        for r in rows
    )
