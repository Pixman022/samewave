# Deploy and verify Samewave

## Architecture

- Repository: `Pixman022/samewave` (independent of Fresnica)
- Hosting: a single HTTPS Render web service (`render.yaml`)
- Public URL: assigned by Render during deployment, **not** GitHub Pages
- `server.py`: serves `/`, `/static/*`, `/api/suggest-code`, `/health`, `/ws`
- File bytes: WebRTC DataChannel between browsers. The signalling process never intentionally relays file payloads.

GitHub Pages serves static assets only and cannot execute `server.py`; it is **not** a complete hosting option for this app.

## Current hosted services (2026-12-30)

The repository default branch is the legacy release source, not a universal deployment target. Existing services are free single-instance deployments; all have `/health` configured. After the repository rename to `Pixman022/samewave`, all three services automatically report the new source repository URL with their prior Live revisions, branches, auto-deploy settings and public URLs unchanged.

| Service | URL | Verified Live revision | Auto-deploy |
| --- | --- | --- | --- |
| Official public | https://samewave-fxde.onrender.com/ | `ae55289cc8e05fde006b26874babe14bc72ae8cf` | Off (tested revision; branch `release/samewave-free-entry` points to the same commit) |
| Independent QA | https://samewave-recovery-test.onrender.com/ | `f65ff78566896e5926d9182c9f299d81121a5f75` | Off (pinned tested commit; configured branch `qa/receive-recovery-field-preview`) |
| Legacy | https://lan-room-transfer.onrender.com/ | `3595a57a1ffc1ab8313e4401cff889f70fcbee54` | On (`main`) |

Earlier on 2026-12-25 the shield candidate `8e28970` passed [full CI 4/4](https://github.com/Pixman022/samewave/actions/runs/51730965424) and the [strict local-device shield native Chromium gate](https://github.com/Pixman022/samewave/actions/runs/51730965462). It was temporarily deployed only to the independent QA service (`dep-dcn01o6k1f9s73fan9dg`, Live at 05:37:01 UTC). Actual browser entry and pairing, a synthetic signalling peer's arrival, synchronized block status across two same-profile tabs, and refusal to unblock without a ready direct path passed online; the strict native test, not that online smoke, demonstrated actual transfer isolation and unaffected peer downloads. No real-device field test is claimed.

The same exact revision became Live on the official service (`dep-dcn03nei0phs73e8lsug`, 05:41:17 UTC) and the independent QA service was restored to the original experimental revision `f65ff78566896e5926d9182c9f299d81121a5f75` (`dep-dcn0516k1f9s73fb0h30`, 05:44:01 UTC). The original QA revision and service configuration, branch and auto-deploy policy remain the same; both services returned HTTP 200 `/health` and six matching public asset hashes. The legacy deployment `dep-dci91vc9v7es73bcc9bg` remains unchanged. The previous official revision `a86b32dd5e586e92210d39506f0e1a4f9dbaa338` and deployment `dep-dcmtts4ipgvc73aj7at0` are this rollout's rollback reference.

Later on 2026-12-25 the diagnostic-only revision `41372c3ed84e49ded1925164d20415f815ae429b` passed [full CI 4/4](https://github.com/Pixman022/samewave/actions/runs/51734872863) and became Live on the official service (`dep-dcn1bc7b9u1s73amhppg`, 07:05:57 UTC). Ordinary diagnostics retain six recent redacted receive outcomes and report the omitted-job count; no transport, file identity, user-visible interface or server behavior was changed. HTTP 200 `/health`, six matching public asset hashes and no error/fatal logs were verified; independent QA and legacy deployments and service settings were unchanged. Rollback reference for this diagnostic-only release: `8e28970a04a2c486c5bd422d5fff1b231da528af` / `dep-dcn03nei0phs73e8lsug`.

On 2026-12-28, exact revision [`7afec588`](https://github.com/Pixman022/samewave/commit/7afec5888fb7e3a3daa03fc917a9f4ec2c386e4e) passed [CI 4/4](https://github.com/Pixman022/samewave/actions/runs/52249816146) (311 Node and 60 Python tests, including strict same-host Chromium ordinary withdrawal, cancellation/retry, and two induced active-file interruptions across one six-file queue). It fixes a receiver-side ordering race that could fail unrelated same-peer queued jobs as `sender-busy` after an active file is withdrawn. QA deployment `dep-dcp1998ae00c73f7ec20` was Live at 07:50:31 UTC; ten asset hashes, HTTP 200 `/health`, actual browser pairing with a synthetic WSS participant, keepalive and exit and the unverified-direct-path refusal passed. This was signalling/UI smoke only; online P2P file transfer was not verified. The strict CI native file-gate exercised actual RTC and checked the downloaded bytes and SHA-256 independently. Formal deployment `dep-dcp1astckfvc73aaf2t0` was Live at 07:53:51 UTC with ten matching entry assets, `/health` 200 and no new error/fatal logs. Independent QA was restored to its original `f65ff785` exact pin (`dep-dcp1bkbtqb8s739e8cog`, Live at 07:55:26 UTC, ten matching assets and HTTP 200 `/health`). No auto-deploy, branch assignment, service configuration, pricing or legacy runtime changes were made. Rollback reference for this formal release: `41372c3ed84e49ded1925164d20415f815ae429b` / `dep-dcn1bc7b9u1s73amhppg`.

On 2026-12-30, exact revision [`dbabda3e`](https://github.com/Pixman022/samewave/commit/dbabda3e028b0dbf9a100699bbb622a2d6caea75) passed [candidate CI](https://github.com/Pixman022/samewave/actions/runs/52657299941) and the [isolated first-use UI gate](https://github.com/Pixman022/samewave/actions/runs/52657300209). It retains keyboard focus on receive actions across catalog updates, reveals a keyboard-focused file action when the sticky toast would obscure it, and clarifies same-site pairing guidance in Chinese and English. The normal-entry online QA smoke verified actual pairing signalling, the bilingual waiting-for-devices guidance and Exit; it did not exercise online native RTC file transfer. QA deployment `dep-dcq6fr3l550s73an9kf0` became Live with this exact revision at 02:10:21 UTC, ten matching public asset Git hashes and HTTP 200 `/health`. The official release branch was non-force fast-forwarded from `7afec588` to this tested revision; the [release-branch CI](https://github.com/Pixman022/samewave/actions/runs/52660805209) subsequently succeeded. Official deployment `dep-dcq6h0flot8c73f9r610` became Live at 02:12:44 UTC, with ten matching public asset hashes, HTTP 200 `/health` and no new error/fatal logs during post-release checks. Independent QA was restored to the exact prior experimental `f65ff785` pin (`dep-dcq6hpl9el5s7380tlo0`, Live at 02:14:32 UTC; ten matching asset hashes and HTTP 200 `/health`). Legacy remained `3595a57` / `dep-dci91vc9v7es73bcc9bg`; all three service configurations and free plans were unchanged. Rollback reference for that official release: `7afec5888fb7e3a3daa03fc917a9f4ec2c386e4e` / `dep-dcp1astckfvc73aaf2t0`. The native tests are controlled same-host/browser-emulated evidence, not validation on separate physical devices, iOS Safari or natural LAN interruptions.

Later on 2026-12-30, the idle-catalog withdrawal correction [`9378b17b`](https://github.com/Pixman022/samewave/commit/9378b17b31a96eec2f01ad7ec76cbf4f4bc62457) passed [CI 4/4](https://github.com/Pixman022/samewave/actions/runs/52675866619), including 317 Node and 61 Python tests. It invalidates only the affected peer's catalog on transfer-readiness loss, even when no receive is active, preserving verified saves and unrelated peers. Previously disclosed withdrawals whose send failed are retained for bounded, ordered replay when that path is verified again, before surviving offers are announced. There is no wire-format change or busy retry loop. Controlled same-host native Chromium observations verified both receiver-side and sender-side readiness loss, partial and complete-offer withdrawal, prior verified-copy retention and downloaded surviving-file bytes/SHA-256; mixed-version idle loss on an unchanged prior tab and natural physical LAN loss remain unverified.

Combined candidate [`24cf83eb`](https://github.com/Pixman022/samewave/commit/24cf83eb2017b7653ef80c3fcfd6781be9c6c086) adds `.python-version` (3.14.10) and pins the actual existing production dependency set in `requirements.txt`: `aiohttp==3.14.5`, `aiohappyeyeballs==2.7.1`, `aiosignal==1.4.0`, `attrs==26.1.0`, `frozenlist==1.8.0`, `idna==3.22`, `multidict==7.3.0`, `propcache==0.5.4`, `yarl==1.25.1`. [Candidate CI 5/5](https://github.com/Pixman022/samewave/actions/runs/52676971794) verified both Python 3.14.10 and 3.13.18 in clean virtual environments (exact package manifest, `pip check`, 61 Python and 317 Node tests each) plus Chromium, Firefox and WebKit on 3.14.10. Docker's 3.13 baseline remains unchanged. The lock is for interpreter and package versions, not wheel hashes or a byte-identical build; it applies to this official release branch, not the legacy `main` runtime or the independently pinned older QA runtime.

The exact combined candidate became Live temporarily on QA (`dep-dcq8dodg1s2s73fgu9cg`, 04:22:21 UTC); actual Render build logs confirmed 3.14.10 via `.python-version` and all nine pinned versions, HTTP 200 `/health`, 12 matching public resource Git hashes (including two SHA-library modules), a normal-entry browser pairing created/connected and clean exit, and no new error/fatal logs. This is online signalling/UI smoke only. The official release branch was non-force fast-forwarded from `dbabda3e` to `24cf83eb`; [release-branch CI 5/5](https://github.com/Pixman022/samewave/actions/runs/52678595794) passed. The exact official deployment `dep-dcq8erdg1s2s73fh24ag` was Live at 04:24:41 UTC, with the same actual pinned Python/dependency versions, 12 matching resource Git hashes, HTTP 200 `/health` and no error/fatal logs. Independent QA was restored to `f65ff78566896e5926d9182c9f299d81121a5f75` (`dep-dcq8fk1ksfps738ba5u0`, Live 04:26:23 UTC; 12 matching resource hashes, HTTP 200 `/health`, no new error/fatal logs). Legacy `3595a57` / `dep-dci91vc9v7es73bcc9bg` was unchanged; all service branch assignments, auto-deploy settings and free plans remained unchanged. Rollback reference for that official release: `dbabda3e028b0dbf9a100699bbb622a2d6caea75` / `dep-dcq6h0flot8c73f9r610`; retained artifact availability depends on [Render rollback eligibility and retention](https://render.com/docs/rollbacks), so verify eligibility when needed. A later rebuild from that broadly constrained dependency manifest is not guaranteed to recreate the same installed versions.

The current official revision [`ae55289c`](https://github.com/Pixman022/samewave/commit/ae55289cc8e05fde006b26874babe14bc72ae8cf) preserves same-member automatic recovery and verified downloads, while requiring a new explicit receive selection when the original sending member cannot be confirmed. [Candidate CI 5/5](https://github.com/Pixman022/samewave/actions/runs/52694954747) and [release-branch CI 5/5](https://github.com/Pixman022/samewave/actions/runs/52697445590) passed (61 Python and 317 Node tests on each pinned Python lane, plus Chromium, Firefox and WebKit). Controlled same-host native Chromium verified bilingual related-row guidance, no automatic request to a newly allocated source, two explicit receives from zero, independent byte/SHA-256 checks for three downloaded files, and retention of the earlier verified copy. The existing same-member double-interruption, cancellation/retry, withdrawal and multi-tab/shield gates also passed. Natural selected-path interruption and physical device/LAN tests remain unverified.

QA temporarily deployed that exact revision (`dep-dcqage942hec73b3cf20`, Live at 06:44:45 UTC on 2026-12-30). After its acceptance, the official release branch was non-force fast-forwarded from `24cf83eb` to `ae55289c`; independent QA was restored while the release-branch CI ran, to `f65ff78566896e5926d9182c9f299d81121a5f75` (`dep-dcqaj9n40ujc73acgk2g`, Live at 06:50:59 UTC). After CI passed, the official deployment `dep-dcqal0740ujc73aclb7g` became Live at 06:54:25 UTC. Both candidate deployments verified the unchanged Python 3.14.10 and nine pinned dependencies in Render build logs, 12 matching public resource Git hashes, HTTP 200 `/health`, and a normal-entry browser pairing created/connected followed by clean exit; no new error/fatal logs were found. This online smoke is signalling/UI only, not an online RTC file-transfer test. Restored QA matched 12 resource hashes, returned HTTP 200 `/health`, and showed no new error/fatal logs. All service configurations, branch assignments, auto-deploy settings, free plans and the legacy Live deployment remained unchanged. Rollback reference for the current official release: `24cf83eb2017b7653ef80c3fcfd6781be9c6c086` / `dep-dcq8erdg1s2s73fh24ag`; verify retained artifact eligibility under [Render rollback retention](https://render.com/docs/rollbacks) when needed.

Earlier on 2026-12-25 `a86b32dd` passed the [six-file native recovery gate](https://github.com/Pixman022/samewave/actions/runs/51713809694); those synthetic downloads were same-host native-browser tests, not physical LAN or mobile field tests. A documentation-only merge is not a runtime release.

The official entry serves ordinary receive; the QA candidate is experimental and must not be promoted as a public streaming feature. Keep legacy invitations working. Do not switch branches, change auto-deploy or alter another service just to publish a candidate; `main` changes may trigger legacy deployment. For documentation-only changes that do not need a runtime rollout, use the documented `[skip render]` commit-message flag, then verify a `commit_ignored` event for that exact commit and the unchanged legacy Live deployment. Do not rely solely on a commit message or green CI.

For each authorized rollout, verify the specific service and intended exact tested revision, then use Render's deployment details to confirm the Live commit and `/health` (HTTP 200, signal-only). This confirms release identity and signalling-service availability, not a verified RTC path, pairing reliability or real file saves. If the configured branch does not point to the desired tested revision, use the relevant specific-commit deployment for that service or an authorized non-force fast-forward of the official release branch after checking its exact previous head. Never move unrelated branches or force-push to publish a candidate. CI success alone is not live evidence.

## Self-hosting: steps for a separate instance

1. Use an authorized copy of the repository source for your separate instance. Do not create a new repository or change an existing service merely to use the hosted public application.
2. For development, keep `.venv`, `__pycache__`, generated ZIPs and credentials out of commits.
3. Open https://render.com/deploy?repo=https://github.com/Pixman022/samewave and connect GitHub to Render if prompted.
4. Review the service plan (the Blueprint proposes `free`), launch deployment, and copy the exact URL assigned by Render.
5. Check `https://<assigned-host>/health` returns `{"ok":true,"service":"signal-only"}`.
6. Open the public URL on two *different* devices on the same Wi-Fi. Verify same room code joins and device presence syncs. Then run the small-file transfer test and inspect ICE transport stats.

## Runtime settings

- `PORT`: injected by Render
- `HOST=0.0.0.0`: configured in `render.yaml`
- `RENDER_EXTERNAL_URL`: injected by Render; used for exact WebSocket Origin enforcement and to enable trusted Render ingress IP extraction for request rate limits. With this environment variable present, only `CF-Connecting-IP` (single validated IPv4/IPv6 address) is accepted as the visitor IP, otherwise the socket IP is used. Never enable this trust mode on an endpoint directly reachable without Render/Cloudflare ingress; `X-Forwarded-For` is deliberately not trusted. Validate actual production header provenance separately.
- `PUBLIC_ORIGIN` (optional): override only if using a verified custom domain; the value must be the `https://` origin

## Historical service configuration follow-up (2026-12-10)

The Render API reported the existing free single-instance `lan-room-transfer` service Live at `a53e39b7`, auto-deploy on `main`, but `serviceDetails.healthCheckPath` was empty while `render.yaml` declares `/health`. The repository already implements `/health`; set the existing service's Health Check Path to `/health` in its Render Settings when supported, and verify a successful response plus matching Live SHA. The available Render connector has no direct service-setting update action; do not create or replace the service or claim the setting was changed. Independent HTTP access from this audit was unavailable. The local automated endpoint test is not a production probe.

## WebSocket admission limits

The signalling server rejects more than 60 WebSocket upgrades per observed client IP in a rolling minute (HTTP 429 before WebSocket negotiation), and closes any upgraded connection that has not successfully entered a room within 20 seconds. Successful room entries cancel the deadline; ongoing transfers and normal room keepalives are unaffected. Each live room also retains at most 100 disconnected member identities, evicting oldest disconnections before retaining more; online members are never evicted by this rule. A pruned identity can rejoin as a new member. These are per-process resource limits, not distributed denial-of-service protection. Multiple devices behind a shared NAT may share the same admission quota. Application frames use both a 120/minute per-WebSocket rolling limit and a 1,200/minute aggregate observed-IP ceiling; invalid binary frames count too and are never relayed. This preserves an individual connection limit while allowing ordinary multi-device signalling without sharing a single 120-message budget. Room entry stays limited to 15/minute per IP. A local ten-device signalling-only regression exercises all 45 pairs with one offer/answer, two host candidates and end-of-candidates per direction plus keepalives. Real-device ICE retries, VPN routing and physical file transfer remain separate field tests.

## Historical automatic deploy investigation (2026-11-23)

A green GitHub Actions result and a merged `main` commit do **not** prove
the hosted service is running that revision. This historical investigation
concerned the old `main`-linked service, not today's pinned official and QA services.

On 2026-11-23, `main` reached `801875d` with passing CI while the
Render service still reported `124ec0a` as Live. The Render service API
reported `autoDeploy=yes`, `autoDeployTrigger=commit` and branch `main`;
however, recent deploys had API triggers and no deploy for `801875d`.
The cause of this missing automatic trigger is **not confirmed**.

Historical troubleshooting steps for that legacy service:

1. In Render service **Settings**, confirm linked GitHub repository,
   branch `main`, Auto-Deploy = **On Commit**, and any build filters.
2. Check the Render GitHub App installation allows
   `Pixman022/samewave`; also inspect the service's Git
   credentials in Render Settings.
3. Reconcile the Render **Events** and **Deploys** pages with the GitHub
   `main` commit and CI run. If authorization is corrected, verify a later
   normal merge triggers a deploy before calling auto-deploy restored.
4. If an immediate rollout is necessary and the GitHub integration is
   still unavailable, the service owner can use Render's **Manual Deploy →
   Deploy latest commit**. Confirm the Live SHA and `/health` afterward.
   Do not use an untested historical commit as a workaround. Today's pinned official and QA releases use an explicitly verified, intended commit instead (see the current service section).

Render references:
[deploys](https://render.com/docs/deploys) ·
[Git provider authorization](https://render.com/docs/git-provider).

## Operating boundaries and remaining release gates

1. Route heuristic is **not** proof of LAN-only transport, especially VPN/public IPv6/hidden address cases; fail closed when unverifiable and run on-device network tests.
2. The fixed 32 MiB application-side size cap was removed; this is not a support guarantee. Ordinary receive retains file data in memory, with bounded incremental SHA-256 for larger files and segmented buffering in the new official entry. Eligible same-page interrupted transfers can resume only after matching a verified source and route. Experimental streaming is restricted to the QA site; previous same-host OPFS tests (including 4 GiB) do not prove a real selected OS destination, natural LAN interruption, or mobile behavior.
3. Four-digit codes are guessable; anonymous room membership exposes presence/metadata to anyone who obtains the code.
4. Render Free can sleep or restart; current rooms are in memory and disappear on process restart.
5. No complete production-grade abuse prevention or persistent multi-instance session coordination.

For browser compatibility and real-device validation, use `docs/test-matrix.md`.
