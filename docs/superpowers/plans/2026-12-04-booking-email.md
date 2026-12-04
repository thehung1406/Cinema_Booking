# Booking Email Implementation Plan

> **For agentic workers:** Execute inline in the current session, preserving unrelated working changes.

**Goal:** Add the approved HTML booking email and document automatic Gmail delivery.

**Architecture:** Keep the existing booking event, dispatcher, retries and SMTP adapter. Add an HTML alternative in `build_message` using escaped snapshot values and standard-library formatting.

**Tech Stack:** Python EmailMessage, html.escape, existing pytest suite, Docker Compose.

**Spec:** `docs/superpowers/specs/2026-12-04-booking-email-design.md`

## Global Constraints

- No new dependency, secrets, live outbound email, or unrelated source edits.
- Keep plain text, stable Message-ID, configured sender and recipient.
- Gmail settings remain opt-in; default SMTP is Mailpit.

## Review Focus

HTML injection in all user-controlled fields; missing optional fields; Decimal currency; MIME fallback; STARTTLS before authentication.

### Task 1: HTML email

- [x] Add `services/notification-service/tests/test_email.py` covering MIME, content, escaping, optional fields and Gmail-compatible SMTP sequencing.
- [x] Run tests to observe missing HTML fail (4 failures before implementation).
- [x] Add `render_booking_html(detail)` and HTML alternative in `services/notification-service/src/notification_service/email.py`.
- [x] Run Notification tests and render desktop/mobile preview.

### Task 2: Gmail configuration instructions

- [x] Add safe Mailpit defaults to `.env.microservices.example`.
- [x] Document Gmail App Password, SMTP settings, dispatcher recreation and verification in `services/notification-service/README.md`.
- [x] Review diff, whitespace and test results. Leave changes uncommitted for the user.

## Verification and limits

- Ran Notification suite inside the existing dependency-equipped test runner, with source imports bound to the workspace: 6 passed, 9 skipped (dedicated Notification test database not configured); one existing Starlette/AnyIO deprecation warning.
- Rendered and visually inspected `tmp/booking-email/desktop.png` at 700px and `tmp/booking-email/mobile.png` at 390px using the design skill's screenshot script.
- Scoped `git diff --check` passed.
- Current dispatcher remains Mailpit, port 1025, no SMTP credentials. No live worker recreation or outbound Gmail send was performed.
- SMTP sequencing test uses a local fake, not a real Gmail authentication check. Gmail and Outlook rendering remain to be checked with an actual mailbox.
