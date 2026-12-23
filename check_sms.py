"""Synthetic isolated export test. No file or credentials are persisted."""

import json, sys
from urllib.request import Request, urlopen


def run(url):
    headers = {"Content-Type": "application/json"}

    def post(path, body):
        req = Request(url.rstrip("/") + path, json.dumps(body).encode(), headers)
        with urlopen(req, timeout=100) as response:
            return json.load(response)

    headers["Authorization"] = "Bearer " + post("/demo/session", {})["token"]
    member = dict(
        member_key="sample",
        care_manager="Team",
        risk_level="High",
        open_gaps=["A"],
        phone="804-555-0101",
        preferred_language="es",
        contact_prefs=dict(sms=True, do_not_contact=False),
    )
    batch = dict(
        snapshot_date="2026-12-13",
        data=[
            member,
            dict(
                member,
                member_key="blocked",
                contact_prefs=dict(sms=True, do_not_contact=True),
            ),
        ],
    )
    for _ in range(2):
        post("/ingest/members", batch)
        assert post("/exports/quillon/sms", {}) == [
            dict(phone="+18045550101", language="es", template_code="GENERIC_REMINDER")
        ]
    post(
        "/ingest/claims",
        dict(
            data=[
                dict(
                    member_key="sample",
                    code="A",
                    note="closes_gap",
                    received_date="2026-12-15",
                    service_date="2026-12-14",
                )
            ]
        ),
    )
    assert post("/exports/quillon/sms", {}) == []
    print("SMS export passed: exclusion, replay and regeneration after closure.")


if __name__ == "__main__":
    run(sys.argv[1])
