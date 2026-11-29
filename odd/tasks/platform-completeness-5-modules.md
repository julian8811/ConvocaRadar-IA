# Feature: Platform Completeness Suite (5 Audited Modules)
Route: Direct inline (single orchestrator, ODD tracked)
Migrations: None required (uses existing 0028 schema)

## Specs
- M1 (Automated Dispatch, `@mentions`, In-App Notifications & Weekly Faculty Bulletins): Auto-dispatch pending alerts inside `periodic_sweep` (`dispatch_pending_alerts`), generate weekly faculty bulletins with 14-day share links (`run_weekly_faculty_bulletins`), emit `@mention` alerts in `create_note`, and expose `GET /notifications` + `POST /notifications/{alert_id}/read` with header bell popover in `app-shell.tsx`.
- M2 (Admin Member Management & Self-Service Settings): `POST /organizations/current/members` (create/invite with temp password + reset URL), `POST /organizations/current/members/{id}/reset-link`, `DELETE /organizations/current/members/{id}` (admin-only, blocks self/last-admin deletion); plus editable org/profile & change-password forms in `/settings` and invite/reset/delete controls in `/admin`.
- M3 (2-Level Endorsement Approval & Official Letter): Expand endorsement statuses with `faculty_approved` (Nivel 1 Decanatura: manager/admin) -> `approved` (Nivel 2 Institucional: admin only), automatic requester alert on review decision, and `GET /endorsements/{id}/letter?format=pdf|docx` returning official Carta de Aval Institucional; plus reviewer notes & download buttons in `/endorsements`.
- M4 (LLM Proposal Copilot + `.docx` Export, Curator Edit & Bookmarklet): Add async LLM-backed `generate_proposal_draft_async` using configured `llm_api_base`/`llm_model` with deterministic fallback, `format="docx"` export on `POST /opportunities/{id}/proposal-draft`, RBAC-guarded curator editing on `PATCH /opportunities/{id}`, modal in `/opportunities/[id]`, and 1-click bookmarklet + `?quick_capture_url=` support in `/opportunities`.
- M5 (Network Inline Editing & Bulk CSV/XLSX Import): Add `GET /network/import-template` and `POST /network/import` for Research Groups, External Partners, and Institutional Assets with duplicate skipping by lowercase name/title, plus inline edit & file upload UI in `/network`.

## Tasks
- [x] T1 | M1-M5 | inline | verified | Schemas (`org.py`, `opportunity.py`, `intelligence.py`, `__init__.py`) + `services/doc_builder.py`
- [x] T2 | M1-M3 | inline | verified | Backend `services/alerts.py`, `main.py`, `api/v1/collaboration.py`
- [x] T3 | M4-M5 | inline | verified | Backend `services/proposal_copilot.py`, `decision_ai.py`, `opportunities.py`, `network.py`
- [x] T4 | M1-M5 | inline | verified | Frontend `types.ts`, `api.ts`, `app-shell.tsx`, `settings`, `admin`, `endorsements`, `OpportunityWorkspacePanels`, `opportunities/[id]`, `opportunities`, `network`
- [x] T5 | M1-M5 | inline | verified | Verification: `pytest` 64/64 passed (28.47s), `tsc --noEmit` exit 0, `next build --webpack` 22/22 routes exit 0

## Log
- L1: User request (verbatim): `"implementa"` (following the audit of the 5 missing functional modules).
- L2: Local verification passed after final edits: `pytest` 64/64 passed in 28.47s (5 new module tests + 6 institutional intelligence tests + 53 regression tests), `tsc --noEmit` exit 0, `next build --webpack` compiled 22/22 routes cleanly (production server `10.3.1.128` not yet updated).
- L3: User approved deploy + hardening (`"si"`). Deployed cleanly to `10.3.1.128` (`/srv/apps/convocaradar`) with backup `backups/pre-hardening-20261127/`:
  - Hardened `docker-compose.yml` (all host ports bound to `127.0.0.1`, `mem_limit` per service: worker 2g / api 1g / postgres 1g / minio 512m / web 512m / backup 256m, `json-file` log rotation 20m×5). Verified via `ss -tln` & `docker stats`.
  - Hardened Nginx (`client_max_body_size 20m`, `gzip on`, `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY/SAMEORIGIN`, `Referrer-Policy: strict-origin-when-cross-origin`, `Permissions-Policy`), verified via HTTP smoke checks (`200` on `/observatorio/{network,post-award,settings,endorsements}`, `/api/v1/health`, `/api/v1/network/import-template?entity=groups`; `401` on `/api/v1/notifications`).
  - Found & fixed `FacultyProfile.embedding` ORM type mismatch in `apps/api/app/models.py` (`JSON` instead of `EmbeddingVector(1024)` to match PostgreSQL `json` column), verified locally (`19 passed in 7.96s`) and redeployed `api` + `worker` (all containers `healthy`).
  - Ran `faculty_match_task` across 884 open/closing_soon opportunities without crashes (`processed_opps=884`, `matches_after=0` because existing `faculty_profiles.embedding` JSON length ~310 chars/dims vs 1024-dim `opportunity_embeddings` or `< 0.35` threshold) and `backfill_funding_amounts` (`total=108, updated=0`); audited the 6 failed alerts (all `source_health` emails to `consultor.ceitto@colmayor.edu.co`).
