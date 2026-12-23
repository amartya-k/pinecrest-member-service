# Pinecrest member service

[Live service](https://pinecrest-member-service-5l9k.onrender.com/) · [API docs](https://pinecrest-member-service-5l9k.onrender.com/docs) · [Readiness](https://pinecrest-member-service-5l9k.onrender.com/readyz)

FastAPI and PostgreSQL turn synthetic snapshots and claims into one record per tenant and member. **Review only. Never use real patient data or initiate outreach.** The free instance may need time to wake up.

## Try it

Click **Run replay check** on the homepage. Each check creates a fresh session and checks duplicate delivery, claim-before-member reconciliation, lookup and the manager queue. For a terminal check with Python 3.12, run either command from this repository.

```sh
url=https://pinecrest-member-service-5l9k.onrender.com
python smoke.py "$url"
# Optional, with the original synthetic exports in a local folder
python smoke.py "$url" /path/to/exports
```

In Swagger, execute POST /demo/session and paste only the returned token into **Authorize**. Tokens expire after 30 minutes. Sessions start empty, are limited to 600 unique events and rejects combined, and are purged on subsequent session creation. At most 50 unexpired sessions can coexist. Each demo has its own data. Input files and credentials are excluded from Git.

| Route | Input or result |
|---|---|
| POST /ingest/members | Original page object including snapshot_date and data, up to 500 rows |
| POST /ingest/claims | Original recent_claims.json object with data |
| POST /members/lookup and /members/audit | JSON body with member_key. Audit returns event fingerprints and winning snapshot |
| POST /members/search | Optional care_manager, preferred_language, gap, risk_level, contactable, offset and limit |
| POST /worklist | Same filters with required care_manager. Use next_offset while present |
| GET /admin/status and /metrics | Tenant totals, latest batch summary or Prometheus gauges |
| GET /healthz and /readyz | Public process and database checks |

Example bodies for the two ingest routes, lookup and worklist, respectively.

```json
{"snapshot_date":"2026-12-13","data":[{"member_key":"example","care_manager":"Team","risk_level":"High","open_gaps":["A","B"],"phone":"555-0100","contact_prefs":{"phone":true,"do_not_contact":false}}]}
```
```json
{"data":[{"member_key":"example","code":"A","service_date":"2026-12-14","received_date":"2026-12-15","note":"closes_gap"}]}
```
```json
{"member_key":"example"}
```
```json
{"care_manager":"Team","limit":25}
```

## Run and test locally

Use a disposable PostgreSQL database. The test account needs schema creation rights. These shell commands use a locally generated password.

```sh
export POSTGRES_PASSWORD=$(openssl rand -hex 16)
docker run --name pine-db --rm -d -p 127.0.0.1:5432:5432 -e POSTGRES_PASSWORD postgres:16
until docker exec pine-db pg_isready -U postgres; do sleep 1; done
export DATABASE_URL="postgresql://postgres:$POSTGRES_PASSWORD@127.0.0.1:5432/postgres"
export API_KEY=$(openssl rand -hex 32)
export DEMO_ENABLED=true
python3.12 -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt pytest httpx
python -m pytest -q
# Include the optional full dataset check
EXPORT_DIR=/path/to/exports python -m pytest -q
uvicorn main:app --no-access-log
```

Open http://127.0.0.1:8000 or run python smoke.py http://127.0.0.1:8000 in another terminal. For Docker, build with `docker build -t pine .` and supply DATABASE_URL pointing to a container-accessible PostgreSQL host, API_KEY and DEMO_ENABLED. Render uses render.yaml with private database networking. Disable public sessions outside the demo. API_KEY and optional SECOND_KEY are server-configured bearer credentials for separate persistent tenants. Never put credentials or member fields in URLs. Disable request-body, query and SQL parameter logging throughout the hosting stack.

## Data findings and assumptions

* Three pages (50, 50, 12) yield 112 unique keys, 18 opt-outs, 94 snapshot phone candidates and 21 null outreach timestamps. Spanish accounts for 45 records. Four of eight claims close a matching gap. Tests inject conflicts and deceased records absent from the original data.
* snapshot_date versions demographics. Within a day, latest UTC last_contact_at wins, null ranks last, then canonical SHA-256 breaks ties. Latest outreach history is independent. Keep the latest populated language. Assume snapshot days share a time zone.
* Same-day consent must unanimously allow phone and explicitly deny do_not_contact. Any death indication persists. A later complete snapshot can supersede earlier consent. contactable is snapshot eligibility only. The offline feed cannot prove freshness, so outreach_authorized remains false. No sending endpoint exists.
* Only closes_gap removes the matching code when received on or after the snapshot. A later snapshot can reopen a gap. Confirm this with clinical owners before production.
* Rank eligible open gaps by member risk, gap count descending, never contacted then oldest contact, and key. Risk weighting is provisional. Offset pagination assumes a stable dataset.
* Malformed rows produce deduplicated rejection fingerprints and reasons. Re-submit corrected rows from source. Rejected records cannot update consent. Inspect rejection counts before relying on results. Database errors roll back the batch. Structured logs contain route names, random request IDs, durations and status only.

## Architecture at five million members per tenant

The current service serializes each tenant's writes with a transaction-scoped advisory lock and recomputes only affected keys from an immutable event ledger. A composite primary key supports point reads. PostgreSQL provides atomicity and indexing at the cost of write amplification, connection overhead and a primary write ceiling. JSONB sorting and historical replay become expensive.

For 120 feeds, place bounded durable queues between connectors and workers. Partition by tenant and member, reserve capacity for consent, and slow polling when queue age or database saturation rises. Respect five requests per second and Retry-After. Retry transient failures with jittered exponential backoff, cap attempts and quarantine poison events. Acknowledge only after commit. Use tenant, event kind and normalized payload digest for replay safety until stable source event IDs exist.

Batch writes, pool connections and replace tenant locks with ordered per-key locking. Materialize eligibility and ranking columns with a partial manager index and keyset pagination. Archive older history behind checkpoints. Measure committed rows per second, oldest queued event, lock waits, rejection rates, retries and p95 lookup latency under burst, replay and skewed tenant loads. Validate the 200 ms target before rollout.

## Deferred work

Production needs identity-provider sessions, least-privilege roles, durable quarantine with restricted recovery, ingress limits, source freshness monitoring, clinical sign-off and atomic worklist reservations. Block outreach until the consent feed is verified, the proposed five-minute cutoff is approved and consent is rechecked at dispatch. No live upstream polling, SMS, clinical decisions or scale benchmark is included.

## AI usage

ChatGPT helped draft stakeholder questions and the initial design. Codex implemented the service, tests, deployment and documentation. The initial AI plan used last_contact_at as the entire member version. Checking metadata showed that it tracks outreach only, and 21 rows had no timestamp. The implementation uses snapshot_date for the member version and normalizes outreach separately. The candidate provided the assessment materials, conducted the stakeholder exchange with AI assistance and approved deployment. Codex performed implementation and automated verification.

## Quillon SMS export

On the [deployed API](https://pinecrest-member-service-5l9k.onrender.com/docs#/default/quillon_sms_exports_quillon_sms_post), create a demo session, authorize, import member pages and claims, and execute **POST /exports/quillon/sms**. Empty sessions produce an empty array. The response is a no-store JSON attachment for internal review. No public file URL, vendor integration or SMS dispatch exists.

For an isolated check with no uploaded files, run `python check_sms.py https://pinecrest-member-service-5l9k.onrender.com`. Only synthetic data is supported.

Each run reads one consistent tenant snapshot, ordered by internal member key. Each member with remaining gaps, explicit SMS permission, explicit global clearance, no death indication and a valid US-format destination contributes one row. Voice permission is independent. Shared numbers may repeat for distinct members and must be reviewed for household privacy and duplicate messaging. Replay never adds another row for the same member.

Only phone (US numbering plan normalized to E.164, no deliverability guarantee), language (es for Spanish, otherwise en by assumption), and template_code (GENERIC_REMINDER) leave the endpoint. No clinical codes or member identifiers. Aggregate run logs include UTC time, row count and one exclusion reason per excluded member. Local fixture checks produced 33 rows including 16 Spanish after claims.

Before handoff, verify fresh consent, destination ownership, language fallback and vendor format. Require Marcus Iyer's approval of the exact file before any transfer. Discard obsolete copies, rerun after merges and repeat review. Revert the export commits to disable generation without touching member data. A rollback cannot recall a released file.
