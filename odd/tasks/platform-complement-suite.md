# Platform Complement Suite (Waves 1–3)

Feature tracking for auditing and implementing complementary ConvocaRadar platform capabilities across backend (`apps/api`) and frontend (`apps/web`).

## Specs

- **S1 — Automatic Faculty/Axis Matching & Matrix Exposure**: Automatically run `faculty_match_task` on newly discovered/unmatched opportunities during worker sweeps, fix empty alert recipient resolution, expose `POST /faculties/matches/run-batch`, and surface faculty/axis matches on opportunity detail pages.
- **S2 — Resilient & Multichannel Alerts + Deadlines + Saved Searches**: Add automatic Resend -> SMTP fallback in `send_email`, multichannel alert dispatch (`email`, `webhook`, `teams`, `slack`), deadline alerts (`T-15`, `T-7`, `T-3`), failed alert retry endpoint, and Saved Searches / Subscriptions CRUD + execution.
- **S3 — Semantic Search, Revisions Timeline, Side-by-Side Compare & ICS Calendar**: Wire `pgvector` semantic search (`GET /opportunities/semantic-search`) into `/opportunities`, add `GET /opportunities/{id}/revisions`, `GET /opportunities/compare`, `GET /opportunities/calendar.ics` and `GET /opportunities/{id}/calendar.ics` (RFC 5545 with VALARM triggers).
- **S4 — Collaborative Pipeline / Kanban, Checklist & Notes**: Extend `Opportunity` with nullable `assigned_to_user_id`, `lead_faculty_id`, `awarded_amount`, add workflow transitions (`PATCH /opportunities/{id}/workflow`, `GET /pipeline/board`), auto-seeded `OpportunityChecklistItem` CRUD, and `OpportunityNote` with `@mentions`.
- **S5 — RBAC Roles, Member Management & Endorsement Portal**: Extend `Role` additively (`admin`, `manager`, `member`, `researcher`, `viewer`), add `require_roles`, member role endpoints, and `EndorsementRequest` workflow (`/endorsements`, `/opportunities/{id}/endorsements`) with researcher view & admin/manager review.
- **S6 — Decision AI (TdR Analyzer, Grounded Q&A, Go/No-Go, Executive Brief)**: Parse attached PDFs/TdR, answer questions strictly grounded in opportunity/document excerpts, evaluate institutional Go/No-Go eligibility, and export downloadable Colmayor-branded Executive Application Briefs (`.md` / `.html`).
- **S7 — Institutional ROI & Backlog Analytics**: Expose `GET /dashboard/roi` with conversion funnel, potential vs awarded amounts, faculty breakdown, top funders, endorsement counts, pending backlog, and short-summary metrics, plus monthly calendar endpoint (`GET /calendar/events`).
- **S8 — Frontend Integration (`apps/web`)**: Add `/pipeline`, `/calendar`, `/endorsements` pages; upgrade `/opportunities`, `/opportunities/[id]`, `/alerts`, `/dashboard`, `/sources`, `/admin` and role-aware navigation in `app-shell.tsx`.
- **S9 — Schema Migration & Compatibility**: Additive SQLite + PostgreSQL compatible Alembic migration `0027_platform_complement_suite` (`down_revision = "0026_opportunity_revisions"`), preserving all existing endpoints, roles, and workflow statuses.
- **S10 — Automated Verification**: Verify offline determinism, RBAC, ICS/Brief/AI outputs, API tests (`pytest`), TypeScript (`tsc --noEmit`), and Next.js production build (`next build`) locally without touching production `10.3.1.128`.

## Tasks

- [x] **T1** — Data models, Pydantic schemas, RBAC `require_roles`, and Alembic migration `0027` (`S4`, `S5`, `S9`) — Route: inline
- [x] **T2** — Wave 1 Backend: Faculty matching automation, alert fallback/multicanal, deadlines, saved searches, revisions, compare, ICS (`S1`, `S2`, `S3`) — Route: inline
- [x] **T3** — Wave 2 Backend: Collaboration API (workflow, pipeline board, checklist, notes, members, endorsements, monthly calendar) (`S4`, `S5`, `S7`) — Route: inline
- [x] **T4** — Wave 3 Backend: Decision AI (`decision_ai` service + router), `/dashboard/roi`, `/admin/opportunities/enrich-spanish` (`S6`, `S7`) — Route: inline
- [x] **T5** — Frontend integration (`apps/web` types, api client, shell, new & upgraded pages) (`S1`–`S8`) — Route: inline
- [x] **T6** — Comprehensive automated test suite (`test_platform_complement_suite.py`), full `pytest`, `tsc --noEmit`, and `next build` (`S10`) — Route: inline

## Log

- **L1 (2026-11-26)**: `"realiza todas tus sugerencias"` — User authorized implementing all 3 waves from the platform audit in local repo with full verification before any production deployment.
- **L2 (2026-11-26)**: Verification completed cleanly without touching production `10.3.1.128`:
  - `alembic` upgrade/downgrade/upgrade on fresh SQLite DB: `ALEMBIC_0027_UP_DOWN_UP_OK` (`0026` -> `0027` -> `0026` -> `0027`, exit code 0).
  - `pytest` on `test_platform_complement_suite.py` (8/8 passed) + `test_reporte_operativo.py` (9/9 passed) + `test_export_digest_escaping.py`, `test_alerts_count_endpoint.py`, `test_dashboard_triage.py`, `test_dashboard_pipeline.py`, `test_opportunities_faculty_filter.py` (all passed; 4 pre-existing unrelated failures in `test_enriquecimiento_gate.py`).
  - `pytest` on `test_security_hardening.py`, `test_sources.py`, `test_alerts_bulk.py`, `test_api.py`: 88 passed (5 pre-existing unrelated failures in `test_api.py` due to 2026-03/06 fixture dates and `payload["logs"]` shape).
  - `pnpm --filter @convocaradar/web exec tsc --noEmit && pnpm --filter @convocaradar/web run build`: exited 0; 20/20 Next.js routes built cleanly.
