# Security Policy

## Reporting a vulnerability

Please **do not open a public issue** for a security problem.

- Use GitHub's private vulnerability reporting:
  <https://github.com/mcgrapeng/attest/security/advisories/new> (Report a
  vulnerability → New draft advisory). This opens a private thread with the
  maintainer; no details are published until the maintainer decides to publish.
- If that link is unavailable, email `mcgrapengzhang@gmail.com` with the same
  information and ask for a private reply.

Please include: what you found, how to reproduce it, the affected file and
version, and what an attacker could do with it. A proof of concept is welcome;
a working exploit against other people's repositories is not needed.

You can expect an acknowledgement within a few days and a fix or an explanation
of why not within two weeks.

## What is in scope

`attest` runs code that the **target repository** defines — its `test`,
`coverage`, `reconcile` and `eval:baseline:check` entries, or the matching
Makefile / tox targets. That is by design, and it is the part most worth
scrutinising:

- **A target repository could make `attest` execute arbitrary code.** That is
  the same trust level as running that repository's own test suite. If you find
  a path where `attest` executes something the target repository never
  declared, that is a vulnerability.
- **Secrets leaking into a child process.** The child environment is
  allowlisted (`PATH`, `HOME`, `LANG`, `TZ`, `TMPDIR`, `SHELL`, `USER`,
  `LOGNAME`, `TERM`, `CI`, `LC_*`, `PYTHON*`, plus the few
  `POSTGRES_URL` / `DATABASE_URL` / `MEMORY_*` / `REQ_PLAN_*` variables the
  tool needs). The `NODE_*` namespace is **not** allowlisted by prefix — only
  `NODE_PATH`, `NODE_ENV`, `NODE_NO_WARNINGS`, `NODE_DISABLE_COLORS` and
  `NODE_EXTRA_CA_CERTS` are passed through, and `NODE_OPTIONS` never is
  (it can load code — see below). Anything outside that list must not reach
  the child — in particular `AWS_*`, `GCP_*`, `AZURE_*`, `NPM_TOKEN`,
  `NODE_AUTH_TOKEN` and `NODE_OPTIONS`.
- **The tool writing into the target repository** outside the paths it was
  given. Since v2.0 the production code has **zero write outlets**: `req_plan.py`
  is down to a read-only `check`, and every write that happens at runtime
  (mutation copies, fault injection patches) lands in a temporary directory.
- **The tool making a claim it did not measure.** Reporting a criterion as
  *measured* when it was inferred is a correctness bug in the same family as a
  false green — report it even though nothing was exploited.

## What is out of scope

- Running `attest` against a repository you do not trust, and then reporting
  what that repository's own scripts did. That repository's scripts run with
  your privileges; `attest` does not add privileges.
- Denial of service through an expensive measurement (`--mutation-check`
  copies the workspace and runs the test suite repeatedly). This is documented
  and off by default.
- Vulnerabilities in the target repository's dependencies. Report those to the
  dependency's own maintainers.

## What the tool runs, and when

`readiness.py` **executes scripts the target repository defines itself** (the
`test`, `coverage`, `reconcile` and `eval:baseline:check` entries in
`package.json`, or the matching Makefile / tox targets). Three things to know:

1. **See what it will run first**. `--dry-run` lists the candidate scripts and
   the exact commands without executing them. In normal mode the tool prints
   that line before it runs anything — it is the audit trail, and it includes
   the repo's own `test` command, which is the largest thing the tool runs (it
   is executed once per test file).

   Script selection has **two** rules, and they differ by ecosystem:

   - **JS repos (`package.json`)** — an **explicit allowlist** of script names
     (exact names or allowlisted prefixes). A script that merely has a keyword
     in its name (for example `reconcile:reset`) is never auto-executed.
   - **Python repos (Makefile / tox.ini)** — matched by **keyword in the target
     name** (`cov` / `reconcile` / `integration` / `itest`), as a whole word:
     `coverage`, `test-coverage` and `py-cov` qualify; `recover` and `cover` do
     not. The coverage gate additionally accepts a Makefile anywhere at or above
     the module directory, so a repo-wide `make coverage` still counts; the
     reconcile and itest lanes additionally require the recipe or the command to
     mention this module.

   The Python rule is the looser one: a target whose name looks like a coverage
   gate will be run. The tool never runs anything the repo has not declared
   itself, and `--dry-run` shows exactly which targets would run — so if you do
   not want a target picked up, do not give it a gate-like name.

2. **Child processes get an allowlisted environment only**: `PATH`, `HOME`,
   `LANG`/`LANGUAGE`, `TZ`, `TMPDIR`/`TEMP`/`TMP`, `SHELL`, `USER`/`LOGNAME`,
   `TERM`, `CI`, `SYSTEMROOT`/`COMSPEC` (Windows), the prefixes `LC_*`,
   `PYTHON*`, plus the `POSTGRES_URL` / `DATABASE_URL` /
   `MEMORY_ITEST` / `MEMORY_RECONCILE_OUT_DIR` / `REQ_PLAN_RECONCILE_OUT_DIR`
   variables the tool itself needs.

   **Nothing outside that list is passed through**: your cloud provider keys
   (`AWS_*` / `GCP_*` / `AZURE_*`) and your registry credentials (`NPM_TOKEN`,
   `NODE_AUTH_TOKEN`, `PIP_INDEX_URL` with a password in it,
   `UV_INDEX_SECRET_PASSWORD`) do not reach the target repo's scripts. The
   `NPM_*` / `PNPM_*` / `YARN_*` / `PIP_*` / `UV_*` prefixes are not on the
   allowlist at all, and `NODE_AUTH_TOKEN` is on an explicit **deny** list.

   **`NODE_*` is allowlisted by name, not by prefix** (since v0.1.39): only
   `NODE_PATH`, `NODE_ENV`, `NODE_NO_WARNINGS`, `NODE_DISABLE_COLORS` and
   `NODE_EXTRA_CA_CERTS` pass through. A `NODE_*` variable that is not on that
   list — including any credential someone names `NODE_SECRET_TOKEN` — does not
   reach the child. `NODE_TLS_REJECT_UNAUTHORIZED` is deliberately excluded:
   it turns off TLS certificate verification, and inheriting it would let the
   child talk to any server without checking its certificate.

   **`NODE_OPTIONS` is never inherited.** It is an **entry point for
   executable code**: `NODE_OPTIONS=--require <path>` makes every `node` child
   process load that file. Passing the parent's value down would let whatever
   set it run code under the child's privileges. The fault lane sets its own
   `NODE_OPTIONS` (to load the injection patch) and keeps only the
   code-free options of the parent's (`--max-old-space-size` and friends);
   `--require` / `--import` / `--loader` are stripped.

   If a repo's test command needs npm or pip
   configuration, put it in a config file (`.npmrc`, `pip.conf`) rather than in
   the environment.

   The two connection strings *are* passed through: a repo's own integration
   lane has to reach its database, and that trade-off is deliberate. The levers
   that exist: unset `POSTGRES_URL` / `DATABASE_URL` in the environment and pass
   the connection string with `--database-url` (it is not read from the
   environment, so it never enters the child environment), or set `PGHOST` /
   `PGUSER` / `PGDATABASE` and let `psql` read the password from `.pgpass`.
   `.pgpass` alone is not enough: the schema query reads only the `PG*`
   variables, so without them the schema criterion degrades to "not measured"
   instead of being measured through `.pgpass`. The `psql` password travels in
   the `PGPASSWORD` environment variable, never in a command-line argument.

3. **Trusting a repo's `test` script means handing it your environment**. The
   risk level of that layer equals the risk level of every script it runs. The
   mutation lane's copy has `node_modules` / `.venv` as **symlinks to the real
   ones**, so a test that writes inside a dependency directory still writes to
   the real one.

**The generators are gone (v2.0).** `req_plan.py scaffold` used to write test
files into the repo, and two gates ran before anything was written: a pinned
path had to stay under `--out-dir` after normalisation, and test case names were
quote-escaped per language. Both gates existed because that path had two real
bugs in it — a path traversal and a code injection. Removing the generators
removed the class of bug rather than patching it: the production code now has
no write outlet at all.

## What scanners flag, and why

`attest` is flagged by automated skill scanners, and it will keep being
flagged. The reason is the tool's purpose: it runs the **target repository's**
own scripts, so a scanner sees subprocess execution and file writes and says so.

The three patterns a scanner will find, and what is actually behind them:

| Flagged | What it really is |
| --- | --- |
| Subprocess execution | `subprocess.run([...])` with an **argument list**, never `shell=True`, never a string command. The argv comes from the target repo's own `package.json` / `Makefile` / `tox.ini` |
| File writes | The production code has **zero write outlets**. Every runtime write lands in a temporary directory (`--mutation-check` copies the code, `--fault-lane` stages its injection patch there) and is deleted when the lane finishes |
| Environment access | The child process gets an **allowlisted** environment only (see above). The whole-`os.environ` inheritance check is a CI gate, not a convention |

`skills.sh` shows the aggregated verdict of several scanners for this skill,
and it is `critical`. That verdict comes from the pattern above, not from a
hidden hole: there is no `shell=True`, no `eval`, no `exec`, no outbound
network call and no credential read anywhere in `skills/attest/scripts/`.

If a scanner reports something that is **not** on this list, that is a real
finding — please report it.

## Scope of the code

The skill lives in `skills/attest/`. The scripts under
`skills/attest/scripts/` are the runtime; everything else in the repository is
tooling for developing the skill.
