"""Run against a synthetic-only sandbox with Python's standard library."""

import json, sys
from pathlib import Path
from urllib.request import Request, urlopen


def run(url, root=None):
    headers = {"Content-Type": "application/json"}

    def request(path, body=None):
        req = Request(
            url.rstrip("/") + path,
            None if body is None else json.dumps(body).encode(),
            headers,
        )
        with urlopen(req, timeout=100) as r:
            return json.load(r)

    assert request("/readyz")["ok"]
    headers["Authorization"] = "Bearer " + request("/demo/session", {})["token"]
    pages = [
        dict(
            snapshot_date="2026-12-13",
            data=[
                dict(
                    member_key="example",
                    risk_level="High",
                    care_manager="Team",
                    contact_prefs=dict(phone=True, do_not_contact=False),
                    phone="555-0100",
                    open_gaps=["A", "B"],
                )
            ],
        )
    ]
    claims = dict(
        data=[
            dict(
                member_key="example",
                service_date="2026-12-14",
                received_date="2026-12-15",
                code="A",
                note="closes_gap",
            )
        ]
    )
    if root:
        pages = [
            json.loads(p.read_text())
            for p in sorted(Path(root).glob("members_page_*.json"))
        ]
        claims = json.loads((Path(root) / "recent_claims.json").read_text())
        assert len(pages) == 3
    for i in range(2):
        for kind, batch in [("claims", claims)] + [
            ("members", p) for p in reversed(pages)
        ]:
            result = request("/ingest/" + kind, batch)
            assert not result["rejected"] and (not i or not result["inserted"])
    counts = request("/admin/status")["counts"]
    assert counts["members"] == (112 if root else 1)
    assert counts["claims"] == (8 if root else 1)
    first = pages[0]["data"][0]
    record = request("/members/lookup", {"member_key": first["member_key"]})
    if not root:
        assert record["open_gaps"] == ["B"]
    queue = request("/worklist", {"care_manager": first["care_manager"]})["data"]
    assert queue and all(m["contactable"] and m["open_gaps"] for m in queue)
    print("Replay and worklist checks passed", counts)


if __name__ == "__main__":
    run(*sys.argv[1:])
