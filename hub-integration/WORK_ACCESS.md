# Native menu administration from the HUB

This integration stages the first part of detailed permissions: the existing
label and packing menu levels and explicit local account mapping. Logistics
currently retains its separate viewer/editor/admin model; this release does not
claim to implement per-operation logistics permissions.

`stage_work_access.py` downloads digest-pinned generic integration files, copies
running application source into a private candidate directory, and tests it in
isolated containers with disposable data. It does not restart services, change
production accounts, load production secrets into tests, or mount production data.
A successful stage is not an activation. Do not point a running service at the
candidate before a backed-up, verified activation procedure is prepared.

The master browser API requires the existing session, same-origin and CSRF
checks. Its destination comes from the configured label SSO callback. The HUB
issues a separate, short-lived, one-use administrative proof bound to the exact
payload and target. The label service authenticates with its existing client key
and exchanges that proof; it cannot choose or impersonate an arbitrary master.
The exchange rechecks the master's current role, active status and session.
Administrative proofs are not normal SSO codes and never create SSO tokens.

Local account mapping is explicit. Existing mappings cannot be replaced from the
UI, another HUB user's local account cannot be adopted, and the native owner
cannot be reassigned or restricted. New accounts receive random opaque local
credentials; matching names or email addresses never causes automatic linking.
Existing mapped users' passwords and business records are retained.

The company type and native role must agree. Menu grants keep their native
view/manage levels and the original company and operation checks remain in force.
Business-manager status is explicit because it overrides individual menu levels.
Removing that status restores the selected menu restrictions. Existing local
sessions are revoked on change. An optimistic version prevents stale writes;
a local transaction records actor, target, reason and before/after snapshots.
The HUB also records a readable service-access event after a successful response.
A lost response requires reloading to check the committed result before retrying.

## Activation and recovery

`activate_work_access.py` accepts a verified `--stage`, a previously verified
SSO activation `--helper`, and an `--expected-host`. It verifies that both running
containers and all staged/runtime source still match the checked candidate. It
creates online SQLite backups with integrity checks and keeps private snapshots
of the current container configuration and release pointers. Application Compose
changes are limited to the entry-point and new bridge mounts; the proxy,
authentication configuration and existing business hotfix mounts are preserved.

The two application containers are replaced using their existing immutable images,
users, security options, network aliases and volumes. HTTPS verification checks
existing SSO and common logout plus the new master-proof catalog exchange,
CSRF/service authentication and owner mapping. Activation changes no account
grants or business records. An exception restores the original containers,
Compose configuration and release pointers without replacing either live database.

The printed recovery directory contains a standalone copy of the activation
script and its helper. To restore a completed activation, run the saved script
with `--expected-host <host> --rollback <recovery-directory>`. Old source folders
remain intact, and removed stopped containers can be recreated from their saved
configuration. The additive feature tables may remain after a rollback; live
business databases are never overwritten by the automatic recovery procedure.
