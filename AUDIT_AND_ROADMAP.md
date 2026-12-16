# Bloodline Connect: project audit and redesign plan

Bloodline Connect is a small donor/request registry, not a blood-bank operating system, and it is not ready for clinical or public production use. The upgraded copy fixes several immediate security and UX problems, but the domain model still treats donation records as if they were close to transfusable supply. The next work must separate donor coordination from clinical collection, testing, product release, and inventory.

## Market comparison and practical feature gaps

Official product pages show a wide difference between a donor-coordination tool and a full blood-establishment system. These are vendor-published feature summaries, not independent product evaluations.

| System | Publicly described strengths | What Bloodline currently lacks |
|---|---|---|
| MAK-System ePROGRESA / BECS | End-to-end automation from donor recruitment through collection, processing, testing, release, inventory, shipping, and hospital ordering; interfaces to hospital, laboratory, manufacturing, and third-party systems; scaled use across small to national operations [1] | Every processing, testing, controlled release, stock, distribution, and integration stage. |
| WellSky Blood Centers | Donor recruitment and drive scheduling; donor history, eligibility and deferral tracking, self-interview and consent workflows; product manufacturing controls; inventory restriction, quarantine, returns, and outdates; connectivity to partner systems [2] | Campaign and appointment management, staff eligibility workflows, donor communication history, product/component lifecycle, quality controls, quarantine, expiry, returns, and integrations. |
| American Red Cross Online Blood Drive Management | Appointment scheduling; donor registration and drive rosters; donor lists filterable by name and blood type; recruitment email; printable schedules; drive results, trends, and planning materials [3] | Drive and appointment scheduling, communications, roster operations, printable schedules, and campaign-level performance reporting. |

Bloodline has basic administrator and donor accounts, donor profiles, a hospital request register, a donation-history table, simple search filters, and summary counts. Those functions are a useful coordination prototype. They do not implement the lifecycle controls presented by full blood-center products.

The public product descriptions do not establish what those vendors lack. Their pages do not give enough evidence to conclude whether local/offline operation, transparent pricing, simple single-site setup, or user-controlled export are supported or absent. These remain good questions for vendor evaluation, not verified competitive weaknesses. A realistic niche for this project is a clear, low-friction local donor/request coordination tool with user-owned data and easy export. It should not claim parity with a regulated blood-establishment system.

## High-risk findings in the uploaded code

| Priority | Finding | Why it matters | Action in the delivered copy |
|---|---|---|---|
| Critical | Public registration accepted `role=admin`. | Anyone could request administrator access and view or change donor and request records. | Public registration is donor-only. The first administrator is created through one-time setup; subsequent administrator creation requires an administrator session. |
| Critical | The source used a fixed session secret, enabled Flask debug mode, and seeded predictable `admin123` / `donor123` credentials in ordinary startup paths. | Session forgery, debugger exposure, and shared/default credentials can compromise accounts and personal data. | The app generates a private local key in `instance/`, runs with debug off and loopback binding, removes implicit system-admin creation, and makes demo seeding opt-in. Staff-created passwords must be at least 12 characters. |
| High | Every signed-in user could browse donor, request, and donation lists. A donor saw internal navigation to restricted operations. | Donor names and contact information are sensitive. Role-based hiding in the interface alone is not access control. | Operational lists and workflows require administrator role. Donor dashboard and navigation are role-specific. |
| High | Mutating routes had no CSRF defense; logout used a GET link; login accepted an untrusted `next` redirect. | Cross-site requests can trigger account changes; GET logout is easy to invoke accidentally; unsafe redirects can lead off-site. | All POST routes validate session-bound CSRF tokens, logout is POST-only, and the login redirect is restricted to local paths. |
| High | Recording any donation immediately changed its linked hospital request to fulfilled. | A donor-record event does not prove collection, screening, component preparation, compatibility, release, or delivery. A single donation could falsely close a multi-unit request. WHO recommends screening every donation before use and calls for quality-assured blood safety workflows [4]. | Donation history no longer changes request state or inventory. The interface tells staff that recording history does not fulfil a hospital request. |
| High | SQLAlchemy relationships cascade deletion through donors, requests, and donation history. Delete buttons could erase operational records. | Hard deletion destroys history and makes accountability and correction harder. | Deletion is blocked for linked donors/requests and for administrators who still own records. Soft deactivation and formal transfer are still needed. |
| Medium | The uploaded project included a populated SQLite database. The user confirmed its records are dummy data. | Bundling demo rows into the working app obscures first-run setup and can be mistaken for real operational data. | The clean project archive excludes the database. A fresh empty SQLite database is created under `instance/`; demo fixtures are opt-in. |
| High | `schema.sql` did not include the `email` columns used by the ORM, or the donor `password` column. The donation table also requires every donation to reference a hospital request. | A fresh MySQL schema could fail when the application reads those fields. The required link implies that collected donation history fulfils a request, although clinical processing sits between those events. | The supplied fresh-install SQL now includes the missing ORM fields. The legacy request link remains for data compatibility and must be removed or redesigned through a reviewed migration before treating donation records as independent collection events. |
| Medium | Form validation relied heavily on browser attributes, which can be bypassed. Several routes convert dates and numbers directly and can error on malformed input. | Invalid values can crash a request or create inconsistent data. Unique donor phone handling is not enforced by the schema. | HTML password requirements and selected guards were added. Server-side validation, uniqueness constraints, and graceful field-level errors remain unfinished. |
| Medium | One large Flask module mixes setup, persistence, access control, business rules, and page handlers. `create_all()` is used without a migration history. | Small edits can create cross-feature regressions; production schema upgrades and rollback are unsafe. | No large-scale refactor was attempted in this first pass. The recommended target is a modular monolith with migrations and testable service functions. |
| Medium | The UI used dark glass cards, animated background particles, hover tilting, inconsistent standalone pages, and long mixed-role navigation. | Motion and decoration compete with task completion, reduce mobile clarity, and can make low-resource devices feel slower. | A responsive, calm light interface replaces the particle canvas and remote font dependency. Donor/admin paths differ, form targets are larger, keyboard focus and a skip link are visible, and reduced-motion preferences are respected. |

## What changed in the local-first project

The delivered copy has a donor-only registration flow, a one-time first-admin setup page, a generated local session secret, safer cookie defaults, protected POST forms, POST-only logout, tighter role checks, and a guarded login redirect. Its local database and secret now live in the Flask `instance/` directory. The local server binds to `127.0.0.1` and does not run Flask's debug server.

The refreshed interface uses a white/neutral surface, clear hierarchy, stable layout, responsive navigation and tables, visible focus styles, and reduced motion. A donor sees profile tasks, not patient-request information or administrator modules. The project contains smoke tests for setup, CSRF, role access, page rendering, and the distinction between donation history and request fulfilment.

The project remains intentionally small. These changes do not turn it into validated clinical software. The FDA's blood-establishment system guidance describes documented validation plans, acceptance criteria, testing, change control, and operating documentation for systems used in that regulated context [5]. The precise applicable requirements depend on where and how a system is used.

## Recommended target architecture

Use a **modular monolith** for the next version. One locally runnable Flask application is simpler to develop, test, back up, and deploy than a premature microservice architecture. Split the existing module into clear boundaries:

- `auth`: login, first-admin bootstrap, password changes, sessions, roles, and account recovery.
- `donors`: consent, contact preferences, availability, donor communication history, deferral status managed by qualified staff, and privacy/export requests.
- `campaigns`: blood drives, appointment slots, capacity, roster, cancellations, reminders, staff, venue, and drive outcome reports.
- `requests`: hospital identity, request owner, needed-by date, units, urgency, status transitions, provenance, and closure reason.
- `donation_history`: dated donor visits and collection events, kept separate from product stock.
- `inventory` (later, only with blood-service requirements): individually identified donation/component units, testing state, holds/quarantine, release authorization, expiry, storage location, movement history, issue/return, and recall traceability.
- `audit`: append-only actor/action/time/record history for sensitive access and changes.
- `notifications`: an outbox for email/SMS reminders, delivery results, consent, retries, and opt-out.

Use SQLite for one-user local development, with migration tooling from the first schema revision. Choose a supported server database such as PostgreSQL only when multi-user deployment is planned. Never treat changing a connection string as a migration plan. Keep validation and business rules in service functions that can be tested without rendering templates. Use explicit state-transition rules rather than arbitrary status strings. The existing required `Donation.request_id` relationship needs a migration that preserves old records while allowing a donation-history event to exist independently of a hospital request.

The donor suitability workflow should record staff assessment and policy version, not calculate medical eligibility from an age or last-donation date alone. WHO's donor selection guidance covers donor assessment, medical history, and infection-risk assessment as an integrated process [6]. This prototype should display operational reminders only and leave final decisions to qualified personnel applying local rules.

## Practical redesign: donor and staff journeys

**Donor:** Understand the purpose and privacy of the service; create an account; verify a contact channel before urgent outreach; see and edit contact details and availability; choose notification preferences; view personal donation history; update or withdraw consent; find a drive and request an appointment; cancel or reschedule without calling staff. Never expose a patient name, hospital contact, or another donor's profile in this journey.

**Staff:** Land on a dashboard with urgent items, overdue follow-ups, today's drives, and clear next actions. Search a donor without knowing an internal ID. Create a request with a required-by time and requesting facility; see status history and who changed it. Schedule drives and appointments with capacity. Confirm collection records as historical events only. Give clear inline validation, preserve entered values after errors, show empty states with next steps, use reversible archive actions, and show a confirmation summary before destructive or irreversible operations.

The updated prototype implements only a portion of the donor/staff distinction. The rest is roadmap work. WCAG 2.2 includes keyboard focus visibility, target-size, error identification, and accessible authentication criteria that should inform a later audited UX pass [7].

## Release plan and acceptance gates

### Gate 1: safe local prototype

Complete the current build's validation gaps. Add server-side field validation and canonicalization, uniqueness constraints for identifiers and contact handles, form errors that keep safe field values, pagination, explicit status-transition rules, and donor/request archival. Replace free-form statuses with enums or database constraints. Add a local backup and restore command and test restore against a clean copy. Keep the app on loopback only.

**Accept when:** malformed input returns a friendly error, duplicate accounts cannot be created, donor users cannot access admin data, backups restore all rows, no debug mode is enabled, secrets and databases are ignored by version control, and the test suite covers each workflow and permission boundary.

### Gate 2: usable single-site deployment

Add database migrations, admin account invitation rather than public role selection, password reset, login throttling, MFA for staff, audit records, consent/contact preferences, data export/deletion policy, operational logging, HTTPS deployment configuration, automated backups with restore drills, dependency scanning, and access review. Confirm the applicable privacy and blood-service rules with the operator's jurisdiction and responsible professionals.

**Accept when:** a second deployment can be recreated from documented steps; schema upgrade and rollback procedures are tested; access and change history are exportable; backup recovery has a measured recovery time and data-loss point; and privacy, incident, and retention responsibilities are assigned.

### Gate 3: blood-service operations

Do not implement the following from assumption or generic internet examples. First obtain validated user requirements and approved workflows from a licensed blood service. If real product operations are required, decide whether a cleared/validated vendor system is more appropriate. For a custom system, create a regulated quality plan covering risk assessment, requirements traceability, system validation, test evidence, controlled release, training, change management, incident handling, interfaces, and ongoing validation. Add product-level traceability and laboratory interfaces only after qualified domain review.

**Accept when:** qualified blood-service leadership signs off requirements and test cases; product state and unique identifiers are independently verified; simulated and real-world cases are validated; user training and SOPs exist; interfaces reconcile records; recall/trace exercises pass; and the applicable regulatory authority and quality system approve the intended use.

## Local laptop startup checklist

1. Extract the clean project ZIP into a writable folder.
2. Create and activate a virtual environment, then install `requirements.txt`.
3. Run `python backend.py` and open `http://127.0.0.1:5000/setup`.
4. Create a unique administrator password of at least 12 characters.
5. The old populated database was confirmed as dummy data and is not included. The app creates a fresh empty database automatically. Enable demo seeding only on a disposable test database.
6. Run `python -m unittest discover -s tests -v`.
7. Keep the app bound to localhost. Do not port-forward, host on a public network, or use for clinical decisions.

## Research references

[1]: https://mak-system.com/products/eprogesa/ "MAK-System ePROGRESA / BECS product overview"
[2]: https://wellsky.com/hospital-donor-management-system/ "WellSky Blood Centers and hospital donor management"
[3]: https://www.redcrossblood.org/hosting-a-blood-drive/manage-my-blood-drive/blood-drive-coordinator-toolkit/drive-management-system-overview.html "American Red Cross Online Blood Drive Management"
[4]: https://www.who.int/news-room/fact-sheets/detail/blood-safety-and-availability "WHO Blood safety and availability"
[5]: https://www.fda.gov/files/vaccines%2C%20blood%20%26%20biologics/published/Guidance-for-Industry--Blood-Establishment-Computer-System-Validation-in-the-User%27s-Facility.pdf "FDA Guidance for Industry: Blood Establishment Computer System Validation in the User’s Facility"
[6]: https://www.who.int/publications/i/item/9789241548519 "WHO Blood donor selection: guidelines on assessing donor suitability for blood donation"
[7]: https://www.w3.org/TR/WCAG22/ "W3C Web Content Accessibility Guidelines 2.2"
