<!--
SPDX-FileCopyrightText: 2026 Andrew White
SPDX-FileCopyrightText: 2026 Kyran Lange
SPDX-License-Identifier: MIT AND CC-BY-SA-4.0

Based on Andrew White's template (MIT); this project's adaptations and Repo-specific rules are
CC-BY-SA-4.0.
-->

# ADVERSARIAL_REVIEW.md — Agent Adversarial Review Standard

Adapted from v1.1.0 · Upstream: https://github.com/awdemos/adversarial-review
· Site: https://adversarial-review.com · Upstream license: MIT

## What this file is

This file is an agent-readable contract defining how an **adversarial review**
is run in this repository, what it hunts for, and how findings are reported.

The review uses a three-role loop: an authoring agent M produces the work, an
independent reviewer R proposes findings, and a challenger C audits R's review
rather than re-reviewing the change from scratch. The maintainer arbitrates
what remains unsettled. Self-review is not review, and agreement between agents
is not evidence.

## The protocol

When the maintainer starts an adversarial review (see `AGENTS.md` for when one
is called), R and C MUST:

1. **Review as an adversary, not a linter.** Assume the code is guilty until
   proven innocent. Hunt for ways the change fails, breaks invariants, or can
   be abused — not confirmation that it works. Every finding must name a
   concrete trigger: a code path, a command, or a reproduction. Hypothetical
   scenarios with no trigger are `UNVERIFIED` items, not findings.
2. **Make a separate pass per lens.** R reads the diff afresh for each lens in
   `## Lenses` and `## Repo-specific rules`, one at a time, never blending two.
   R then merges findings that share a root cause into one, under the lens it
   harms most, before C sees them. The verdict must list each lens as `COVERED`,
   saying what was exercised, or `SKIPPED`, saying why. Skipping silently is a
   failed review.
3. **Verify against the artifact, not a description of it.** Read the actual
   diff, commits, and surrounding code; a summary written by M is not evidence.
   Back every finding with evidence the reviewer produced: a command run, a
   code path read, or a test result. If a suspicion cannot be confirmed or
   refuted, report it under `UNVERIFIED` with what was attempted and why it
   could not be settled — never promote it to a finding, and never drop it.
4. **Rate severity honestly.**
   - **CRITICAL** — exploitable security hole, data loss, or broken core
     guarantee; must fix before merge.
   - **HIGH** — real defect or guarantee weakened under plausible conditions.
   - **MEDIUM** — correctness/robustness gap with a concrete failure mode.
   - **LOW** — hardening, clarity, or hygiene.
   Inflate nothing.
5. **Run the reviewer–challenger loop.** R proposes findings as structured
   data; C audits those findings, disputes weak ones, and hunts for misses. M
   does not edit while R and C are running. A lone agent reviewing its own
   output does not satisfy this rule.
6. **Reconcile every objection explicitly.** For each C disagreement, R either
   revises or drops the finding, or keeps it with the code citation that
   settles the objection. R answers each finding C raises the same way: adopt
   it, or refute it with a code citation. No objection may be silently dropped,
   and no finding dropped merely because C called it speculative. A `CRITICAL`
   or `HIGH` finding still disputed when the loop stops, whoever raised it,
   escalates to the maintainer rather than being settled by agreement.
7. **Fix-forward only after the report, and only in scope.** M applies fixes
   after R writes the report, addressing `CRITICAL`/`HIGH` findings first and
   staying within the reviewed scope; an out-of-scope issue is reported
   separately, not fixed silently. Re-review of `CRITICAL`/`HIGH` fixes is a
   fresh pass started by the maintainer.

## Review loop

| Role | Job | Constraint |
|------|-----|------------|
| Authoring agent M | Produce and edit the artifact after review | Never runs R or C; never edits during the inner loop |
| Reviewer R | Propose findings per lens, with severity and confidence; run verification commands; write the report | Reads the artifact directly; cites code |
| Challenger C | Audit R's findings, dispute weak ones, hunt for misses | Audits R's review in a fresh context; does not re-review everything from scratch |

- **Artifact frozen in the inner loop.** R writes a review, C audits it, and R
  responds; a round is one C audit and R's response. Stop once C returns `AGREE`
  on every finding and raises none, or after two rounds if only `LOW` findings
  are still disputed. Hard cap: five rounds. The report marks a finding still
  disputed at the stop as `DISPUTED`. A finding-free review is valid only if
  each covered lens records what was exercised; agreement alone is not
  acceptance.
- **Fresh context and different model families.** C MUST start each round in a
  fresh context, given the frozen scope/diff, this file, `AGENTS.md`, R's
  findings, `UNVERIFIED` items and lens verdicts, and every earlier round's
  verdicts and responses — never R's exploration transcript. C reads the cited
  code, and whatever else in the repository it needs, directly. R and C MUST
  run on different model families where the environment provides more than one;
  otherwise run them as distinct instances and record the limitation in the
  report.
- **Structured contract.** Each finding carries a stable id, severity,
  confidence in [0, 1], `path:line`, what breaks, concrete evidence, a
  suggested fix, and what evidence would change R's mind.
- **Typed verdicts from C.** C returns one verdict per finding id:
  - `AGREE` — finding stands exactly as written, severity and scope included;
    R keeps it unchanged.
  - `DISAGREE_EVIDENCE: <code citation>` — specific code contradicts the
    finding, or narrows its severity or scope; R drops or revises it in light
    of that code.
  - `DISAGREE_CONCERN: <epistemic objection>` — C cannot point to contradicting
    code; R must cite code confirming the bug (keep) or refuting it (drop). A
    confident rebuttal without a code citation does not settle the objection;
    that is how false consensus happens. It asks for evidence; it never
    dismisses a finding.
- **Miss-hunting.** C asks of every lens whether R missed a real defect, looking
  first at lenses R marked `SKIPPED` or clean and at code touching the priority
  invariants or known weak spots below. A new issue gets its own id, marked as
  raised by C, and must meet the same trigger and evidence bar as R's. C also
  tries to settle each `UNVERIFIED` item.
- **Scope check.** C returns `DISAGREE_EVIDENCE`, citing the diff, on a finding
  outside the reviewed commits, which R then reports as out of scope, and on a
  suggested fix that goes beyond its finding, which R then narrows.
- **Disposition.** The report records the disposition of every C verdict and
  every finding C raised.

## Lenses

| Lens | Hunts for |
|------|-----------|
| `security` | Injection, authn/authz gaps, secret handling, unsafe deserialization, dependency confusion, path traversal, tamper-evasion of integrity guarantees |
| `correctness` | Edge cases, error paths, race conditions, off-by-one, broken invariants, unhandled states |
| `spec-compliance` | Behavior that diverges from documented contract/README; tests that don't test what they claim |
| `performance` | Complexity regressions, unbounded growth, allocation hot paths, startup/latency cost, binary/dependency bloat |
| `abuse` | Ways the feature can be used against its intent: spam, forgery, downgrade, replay, truncation, griefing |
| `operational` | Deploy/persistence failure modes, migration hazards, observability gaps, rollback story |
| `governance` | License hygiene, container image licences and maintenance status, `AGENTS.md` and `README.md` parity, five-file service sync, and rule-change discipline |

## Output format

```markdown
## Adversarial review — <scope: commit range / files> (<date>)

M: <authoring agent id> · R: <reviewer id, model family> · C: <challenger id, model family>
Reviewing commit: <hash>

1. [CRITICAL] security — f1 — src/auth.rs:88 — session token accepted after
   logout. Evidence: `curl -X POST ...` reproduced in 2 requests; transcript
   below. Confidence: 0.93. Would change mind if: revocation checked in
   middleware. Fix: check revocation list in middleware, not only at issue time.
2. [HIGH] operational — f4 — src/migrate.rs:52 — DISPUTED — rolling back a
   partial migration loses rows written since it began. Evidence: code path
   src/migrate.rs:52-71 read; no test covers it. Confidence: 0.60. Would change
   mind if: writes are blocked while migrating. Fix: migrate in one transaction.
3. [MEDIUM] performance — f2 — src/parse.rs:40 — O(n^2) fold on startup;
   measured 42 ms per call at n=15k. Evidence: benchmark command and output
   below. Confidence: 0.81. Would change mind if: cold-cache benchmark shows
   <5 ms. Fix: precompute once, store by reference.
4. [LOW] spec-compliance — f5 (raised by C) — README.md:31 — documents a
   30-minute session; src/auth.rs:12 sets 60. Evidence: both lines read.
   Confidence: 0.95. Would change mind if: configuration overrides it. Fix:
   correct the README.

UNVERIFIED: suspected race in src/queue.rs:120 — attempted reproduction with
`stress -c 8` for 10 min, inconclusive. Needs a machine with >8 cores.

Reconciliation:
- f1: AGREE — stands as CRITICAL.
- f2: DISAGREE_EVIDENCE — downgraded from HIGH to MEDIUM; C cited benchmark
  methodology in src/parse.rs:12.
- f3: DISAGREE_EVIDENCE — dropped; C cited src/auth.rs:31 refuting the claim.
- f4: DISAGREE_CONCERN — unresolved on HIGH finding; escalated to maintainer.
- f5: raised by C; adopted by R, which confirmed both lines.

Verdict per lens: security COVERED (1 finding), correctness COVERED (clean:
212 paths read, error branches exercised via check X), performance COVERED
(1 finding), abuse SKIPPED (no externally reachable surface in this diff),
spec-compliance COVERED (1 finding), operational COVERED (1 finding, disputed),
governance COVERED (clean: image licences, `README.md` and `AGENTS.md` checked).
Not checked: live container startup on target Ubuntu host (out of scope for this diff).
Model families: distinct / same-family limitation recorded.
```

## Repo-specific rules

- Priority invariants that must never regress:
  - Published ports in `docker-compose.yml` bind to `${IP_ADDRESS}` (never
    `0.0.0.0`), with no host port collisions.
  - `mediabox.sh` and `change_vpn.sh` exit when run as root (`EUID -eq 0`), and
    containers run as the non-root `mediabox` system account (`PUID`/`PGID` or
    `user: "${PUID}:${PGID}"`).
  - `mediabox.sh` never installs or updates Docker Engine, Docker Compose, or
    host packages, and uses `docker compose` (v2 plugin), never legacy
    `docker-compose`.
  - Docker socket access uses read-only `dockerproxy` (`locip:2375`) unless a
    direct `/var/run/docker.sock` mount is required and justified; every
    `cap_add`, `pid: host`, `network_mode: host`, or `security_opt` is minimal
    and justified.
  - Torrent and Usenet clients (`delugevpn`, `sabnzbdvpn`) stay routed through
    PIA VPN (`VPN_ENABLED=yes`, `STRICT_PORT_FORWARD=yes`,
    `LAN_NETWORK=${CIDR_ADDRESS}`).
  - No secrets, credentials, API keys, or generated runtime files (`.env`,
    `*.env`, `wud/.env`, PIA/Deluge credentials, Homepage widget keys, Kometa
    tokens) are committed; generated secret files (`wud/.env`) are `chmod 600`.
  - `prep/*.yaml` remains the tracked source of truth for Homepage (retaining
    `locip`, `daemonpass`, and `thishost` placeholders and empty widget `key:`
    fields), while `homepage/*.yaml` stays generated and gitignored.
- Known weak spots that always get a second pass:
  - Shell quoting, word splitting, unquoted globs, `perl -i -pe` replacement
    escaping (credentials or IPs containing `/` or metacharacters), infinite
    `while [ ! -f ... ]` wait loops, and the `.env` -> `1.env` / `git stash` /
    `git pull` self-restart flow in `mediabox.sh` and `change_vpn.sh`.
  - Five-file service drift across `docker-compose.yml`, `mediabox.sh`,
    `.gitignore`, `prep/services.yaml`, and `README.md`.
  - Cross-service volume and path mismatches (`${DLDIR}/complete` vs
    `completed`/`incomplete`, `${BOOKDIR}/Audio Books` vs
    `content/books/audiobooks`, `plex-meta-manager/` shared by `kometa` and
    `kometa-quickstart`, and `wud` mounting `./docker-compose.yml` at
    `/opt/mediabox/docker-compose.yml:rw`).
  - Unintended changes to `jellyfin` (intentionally commented out in
    `docker-compose.yml`) or new runtime/backup files missing from `.gitignore`.
  - Container image provenance, licences, and WUD auto-update settings that
    could break or self-corrupt the running stack.
- Out of scope: upstream PIA profiles in `ovpn/` (unless modified in the
  reviewed diff) and legacy `prep/mediaboxconfig.html`.
- Review roles and fix workflow: R and C are external agents the maintainer
  starts, never M. Fixes follow `AGENTS.md`: run all validation checks, write a
  failing test first when adding testable logic, and get the maintainer's
  approval before committing; M deletes the report once its findings are
  resolved. Escalation authority: the repository's maintainer.
- Scope: the commits the maintainer names, such as `master..HEAD`; a finding
  outside them is reported as out of scope, not fixed.
- Report: R writes the final pre-fix report, in the Output format above, to
  `reviews/<branch>-<short commit hash>.md` (gitignored, replacing `/` in
  `<branch>` with `-`), creating the folder, and prints only that path and the
  per-lens verdict. Printing the report without writing the file is an
  incomplete review. M never edits the file.
- Commands, run once by R before C's first audit, so C audits what they reveal:
  `bash -n mediabox.sh change_vpn.sh`, the YAML parse check from `AGENTS.md`
  `## Setup`, and (where Docker is available) containerised ShellCheck and
  `docker compose --env-file /tmp/mediabox.env config -q` (removing any
  temporary env files afterwards; record under `Not checked` if Docker is
  unavailable).
