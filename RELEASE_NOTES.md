# Bhumi Ice-Cream — Security & UI Update

## Included
- Redesigned responsive Owner User Management page with account summaries, search, role/status indicators, last-login information, permissions and reset controls.
- Remember Me login option (14-day persistent session); non-remembered sessions use browser-session cookies.
- Password visibility toggle on login form (local display only; does not reveal stored passwords).
- Owner-confirmed password reset, forced password change on next login, self-service password change, and session-version invalidation.
- Owner-only Activity Logs dashboard with search and action filter.
- Audit events for authenticated application requests, successful/failed login, and account security actions.
- Additive SQLite/PostgreSQL schema changes for session versions, last login, forced password change and expanded audit metadata.
- Original business rows, four account rows, and existing audit rows preserved.

## Security notes
- Existing scrypt password hashes are retained.
- No feature reveals stored passwords.
- Sensitive submitted values are excluded from audit details; only safe field names are recorded.
- Audit events are append-only through the application UI, but SQLite database owners can still alter the file directly.
- No live cloud deployment or PostgreSQL migration was performed by this package build.

## CSRF sign-in recovery patch (November 2026)
- Versioned the Flask session cookie name to `bhumi_session_v2` so stale cookies from earlier builds are not reused.
- Explicitly creates the CSRF token before rendering the login/setup forms.
- If a stale/missing CSRF token is submitted to the public login/setup form, the app now issues a fresh token and renders a fresh form with a warning instead of leaving the user stuck on the generic Bad Request page.
- CSRF validation remains enabled for every POST request; protection has not been disabled.
