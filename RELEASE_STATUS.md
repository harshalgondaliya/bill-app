# Release status — Security & UI update

Package: Bhumi Ice-Cream Security Update

Implemented:
- Responsive Owner User Management UI redesign and account search/statistics.
- Remember Me (14-day persistent session) and login password show/hide control.
- Owner-confirmed account password reset; no password reveal; forced change on next sign-in.
- Self-service password change and session-version invalidation.
- Expanded audit event schema, application request events, login success/failure events, and Owner-only audit dashboard.
- Additive SQLite and PostgreSQL schema migrations.
- Existing four accounts, password hashes, original audit history and business data retained.

Verified: Python compilation, 26 Jinja templates, SQLite integrity/foreign keys, exact historical row comparisons, and Flask test-client role/security smoke checks.

Not included: live cloud account creation, live PostgreSQL migration, cloud deployment, or real-device visual QA. Review `TEST_REPORT.md` and `README.md` before using in production.
