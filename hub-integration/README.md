# Label and packing HUB authentication

This adapter is intended for a staged copy of the active Python service. Append `from backend.hub_sso import install as install_hub_sso; install_hub_sso(app, globals())` after its existing route installers, mount `hub_sso.py` in backend, and insert `/hub-sso.js` immediately after the title in the existing index and packing HTML files.

Set LABEL_HUB_CONFIG to a protected JSON file containing origin (the exact HUB HTTPS origin without a trailing slash) and clients (distinct label and packing secrets). Missing configuration prevents the updated release from starting. Register the corresponding clients on HUB with the same fixed HTTPS /auth/hub/callback URL. The module from the HUB launch URL is preserved in a server-side, single-use login state.

Explicitly link HUB UUIDs to existing local users in hub_accounts before enabling access. Never infer identity from a matching email or promote a HUB master into a local owner. Company membership, local active status, role, menu grants, and data authorization remain enforced by the original handlers. Temporary local-password gates are replaced by HUB authentication; local login, signup, password change and password reset HTTP endpoints are disabled. The local account and menu screens still manage company-specific authorization. Local user creation does not create a HUB identity or implicit link.

Every API requires current HUB authorization for its service: /api/packing and descendants require packing, other data APIs require label. /api/me and logout accept either current service grant. Old local sessions without a HUB grant are rejected. The callback rotates the cookie, carries over other service grants for the same mapped user, and preserves the CSRF secret for existing tabs. /api/hub-access checks a selected module without returning business data. The client checks it when a tab becomes visible and every 30 seconds. API authentication rejection clears the current page and returns to HUB authentication. Already delivered data cannot be remotely recalled.

Validate separately before switching services. check_staged.py must run inside a fresh container with only staged code mounted, a /tmp LABEL_DATA_DIR, and no production data volume or real client secrets. It starts a loopback fake HUB and tests the actual application import, HTTP exchange, replay checks, separate grants, company and menu preservation, explicit identity mapping, revocation, local disable and provider outage. Mock ASGI boundary tests run with `python3 -m unittest discover -s integrations/label -p 'test_*.py' -v`.

Deployment and real account mapping remain pending until the staged image check succeeds. This directory contains adapter code and tests, not the private application source or any production data/configuration.

## Activation

After both real-image staging checks pass and `bootstrap_owner.py` creates the chosen HUB master and saves the explicit owner-link plan, run the pinned, checksum-verified `activate.py --label-origin https://your-label-host` as root on the same server. This is the step that restarts the HUB and label/packing application containers. The proxy container is left running.

Activation verifies staged source hashes and compares the patched entry point/HTML with the live originals, checks that the selected master and label owner remain active, and makes fresh online SQLite backups. It generates separate service secrets in `deploy/hub-sso-private/`, preserves the existing company/role/menu assignments, and records the explicit UUID mapping in the existing audit trail. It preserves data mounts, service aliases, resource/security settings, and all unrelated Compose settings. Persisted Compose mounts keep the adapter active on subsequent label restarts. `deploy/hub-sso.env` is a protected environment file for later HUB deployments; pass it as `HUB_SSO_ENV_FILE` to the updated HUB installer.

The activation check uses an isolated, short-lived administrator session to verify real HTTPS code exchange, label and packing scope separation, the mapped owner and global logout. The test session is deleted after the check and is limited to five minutes if an abnormal interruption prevents cleanup. It never asks for or logs the owner's password. Activation failures restore previous application containers and Compose configuration; it never replaces a live business DB with a backup automatically.

The printed `RECOVERY` folder contains a standalone copy of the activation script and protected original container/configuration snapshots. Manual rollback is `sudo python3 /printed/recovery/activate.py --rollback /printed/recovery`. Old images, original source files and named data volumes are preserved. The label/packing service secrets are kept outside the backup folder so pruning old database backups does not remove the active configuration.

This activation covers the HUB and the label/packing server. The logistics server requires its separate HUB integration deployment; it is not modified remotely by this script.

Validation commands:

```sh
python3 -m unittest discover -s hub-integration -p 'test_*.py' -v
python3 hub-integration/checks/check_docker_switch.py
HUB_SOURCE_ROOT=/path/to/SCM_WORK_HUB python3 hub-integration/checks/check_https_sso.py
```

The explicit Docker checks create and remove only their own temporary containers, networks and volumes. The HTTPS check uses a temporary certificate trusted only within the test process and the real HUB code against an isolated label adapter fixture. No production data or secrets are used.

Compose 2.40.3 can render equivalent `security_opt` spellings from multiple files into an override that fails its own uniqueness validation when merged again. The activation tool canonicalizes equivalent security options, rejects conflicting `no-new-privileges` values, and writes list values with Compose's explicit `!override` tag. This replaces complete rendered lists rather than appending them a second time. Ordered command/entrypoint arguments are preserved. The regression test reproduces the rejection using real Compose and verifies both the fixed merge and a subsequent default `docker compose config` reload. Private command/API diagnostics are saved with mode 0600 instead of embedding potentially sensitive details in terminal errors.
