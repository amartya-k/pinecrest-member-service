"""Deterministic projection of one member's unique events."""

from datetime import datetime, date, UTC
import hashlib, json
from typing import Literal
from pydantic import BaseModel, Field, ConfigDict, StrictStr


class Identity(BaseModel):
    member_key: str = Field(min_length=1, max_length=128, pattern=r"^\S+$")


class Member(Identity):
    model_config = ConfigDict(extra="ignore")
    care_manager: str
    risk_level: str
    open_gaps: list[StrictStr]
    last_contact_at: str | None = None
    last_contact_outcome: str | None = None
    preferred_language: str | None = None
    contact_prefs: dict | None = None
    deceased_date: str | None = None
    phone: str | None = None
    first_name: str | None = None
    last_name: str | None = None
    birth_year: int | None = None
    sex: str | None = None


class Claim(Identity):
    code: str = Field(min_length=1)
    service_date: date
    received_date: date
    note: Literal["informational", "closes_gap"]


def digest(d):
    return hashlib.sha256(
        json.dumps(d, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    ).hexdigest()


def normalize(kind, row, snapshot):
    if kind == "claims":
        claim = Claim.model_validate(row)
        if claim.received_date < claim.service_date:
            raise ValueError
        return claim.model_dump(mode="json")
    d = Member.model_validate(row).model_dump()
    d["snapshot_date"] = date.fromisoformat(snapshot).isoformat()
    if d["last_contact_at"] is not None:
        stamp = datetime.fromisoformat(d["last_contact_at"])
        if not stamp.tzinfo:
            raise ValueError
        d["last_contact_at"] = stamp.astimezone(UTC).isoformat(timespec="microseconds")
    d["open_gaps"] = sorted(set(d["open_gaps"]))
    return d


def project(events):
    versions = [
        (d["snapshot_date"], d["last_contact_at"] or "", h, d)
        for h, k, d in events
        if k == "members"
    ]
    if not versions:
        return None
    day, _, winner, source = max(versions)
    d = source.copy()
    latest = max(versions, key=lambda v: (v[1], v[0], v[2]))[3]
    for field in ("last_contact_at", "last_contact_outcome"):
        d[field] = latest[field]
    d["preferred_language"] = next(
        (
            v[3]["preferred_language"]
            for v in sorted(versions, reverse=True)
            if v[3]["preferred_language"]
        ),
        None,
    )
    # Same-day preferences are unordered. Require unanimous permission.
    prefs = [v[3]["contact_prefs"] or {} for v in versions if v[0] == day]
    denied = any(p.get("do_not_contact") is not False for p in prefs)
    d["contact_prefs"] = {
        "do_not_contact": denied,
        **{ch: all(p.get(ch) is True for p in prefs) for ch in ("phone", "sms")},
    }
    deaths = [
        v[3]["deceased_date"] for v in versions if v[3]["deceased_date"] is not None
    ]
    if deaths:
        d["deceased_date"] = min(deaths)
    closed = {
        c["code"]
        for _, k, c in events
        if k == "claims" and c["note"] == "closes_gap" and c["received_date"] >= day
    }
    d["open_gaps"] = sorted(set(d["open_gaps"]) - closed)
    d["contactable"] = bool(
        not deaths
        and not denied
        and d["contact_prefs"]["phone"]
        and (d["phone"] or "").strip()
    )
    d["winning_event"] = winner
    return d
