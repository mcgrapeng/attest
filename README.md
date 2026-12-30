<div align="center">

<img src="https://raw.githubusercontent.com/mcgrapeng/attest/master/skills/attest/assets/banner.svg" alt="attest — turns a coverage percentage into an auditable evidence list." width="100%" />

<p>
  <a href="#quick-start"><img src="https://img.shields.io/badge/Quick_start-0B0E13?style=for-the-badge&logoColor=white&labelColor=0B0E13&color=2DD4BF" alt="Quick start" /></a>
  <a href="https://github.com/mcgrapeng/attest/issues"><img src="https://img.shields.io/badge/Issues-0B0E13?style=for-the-badge&logoColor=white&labelColor=0B0E13&color=151A22" alt="Issues" /></a>
  <a href="https://skills.sh/b/mcgrapeng/attest"><img src="https://img.shields.io/badge/skills.sh-0B0E13?style=for-the-badge&logoColor=white&labelColor=0B0E13&color=151A22" alt="skills.sh" /></a>
  <a href="./README.zh-CN.md"><img src="https://img.shields.io/badge/%E7%AE%80%E4%BD%93%E4%B8%AD%E6%96%87-0B0E13?style=for-the-badge&logoColor=white&labelColor=0B0E13&color=151A22" alt="Simplified Chinese" /></a>
</p>

<p>
  <img src="https://img.shields.io/badge/license-MIT-0B0E13?style=flat-square&labelColor=0B0E13" alt="MIT" />
  <img src="https://img.shields.io/badge/python-3.11%2B-326CE5?style=flat-square&logo=python&logoColor=white" alt="Python 3.11+" />
  <img src="https://img.shields.io/badge/dependencies-none-326CE5?style=flat-square" alt="Zero third-party dependencies" />
  <img src="https://img.shields.io/badge/tests-52%2F52-4ACF7B?style=flat-square" alt="52 / 52 regression suites" />
  <img src="https://github.com/mcgrapeng/attest/actions/workflows/ci.yml/badge.svg" alt="CI" />
  <img src="https://img.shields.io/github/v/tag/mcgrapeng/attest?label=tag&color=0F766E" alt="Latest tag" />
</p>

**English** · [Simplified Chinese](./README.zh-CN.md)

</div>

---

<sub>25 criteria · 4 kinds of evidence · 2 slash commands · 8 things it refuses to judge</sub>

A coverage badge tells you **the code ran**.
A green CI tells you **the suite passed**.
Neither tells you **whether anyone would have noticed the bug**.

> A module reached 90% line coverage. The one path that mattered — the one that
> writes to the second store — had no assertion on it at all. The suite was
> green, the badge was green, and the data had been drifting for a month. That
> gap, *green without evidence*, is what attest closes.

It runs on your machine, against your repository — no service, no account, no
telemetry. **Your** tests, **your** coverage gate, **your** reconciliation
script.

<br/>

## What it looks like

<div align="center">
  <img alt="attest overview: the 25 criteria split into one measured pass, six static signals and eighteen with no signal, next to the eight things attest refuses to judge, above the verdict line of a real run"
       src="https://raw.githubusercontent.com/mcgrapeng/attest/master/skills/attest/assets/hero-overview.en.svg"
       width="100%">
</div>

<sub>One real run. Every criterion is either evidence you can re-run, or a
statement that it could not be measured.</sub>

**The four kinds of evidence** are the whole design:

<div align="center">
  <img alt="The four kinds of evidence attest reports: measured, static signal, not measured, not judged"
       src="https://raw.githubusercontent.com/mcgrapeng/attest/master/skills/attest/assets/evidence-kinds.en.svg"
       width="100%">
</div>

A criterion that could not be measured is reported as **not measured**, with the
missing precondition named. That is the difference between the third row and a
green tick, and it is the difference the whole tool exists for.

**The two-way reconciliation** — the plan against the code, the decision points
against the invariants:

<div align="center">
  <img alt="attest's two-way reconciliation: the plan's decision-point list against the decision points derived from the code, high-risk decision points against the invariants that claim them, and invariants against the decision points that claim them — each side marked human-written or machine-derived"
       src="https://raw.githubusercontent.com/mcgrapeng/attest/master/skills/attest/assets/reconcile-2way.en.svg"
       width="100%">
</div>

## Why it exists

Coverage measures **execution**. attest measures **evidence**. Those are not
the same thing, and the gap between them is where the defects live:

- Lines executed by a test that asserts nothing.
- A requirement pinned to a test case that was renamed last sprint.
- Two stores that disagree, where nothing in CI compares them.
- A dependency that fails, and a suite that was never told what should happen.

So attest answers the delivery question with **evidence**, sorted into four
kinds — and it refuses to convert a gap into a pass.

It is also **read-only on purpose**. The fault lane copies its injection patch
into a temporary directory and deletes it when the lane finishes; the mutation
lane copies your code before it breaks anything. `readiness.py` writes nothing
into your repository, and that is a product boundary rather than a missing
feature.

**It never prints a verdict.** The report ends with a fixed list of the eight
things it refuses to judge — requirement understanding, product behaviour,
performance, security, availability, operational readiness, concurrency
correctness, behaviour at scale — and asks who owns each one. The delivery
decision stays with whoever owns it. The name avoids *verify*, *certify* and
*sign-off* on purpose.

## Features

**Evidence, not verdicts**

- **Four kinds of evidence** — measured / static signal / not measured / not judged. A static signal can never carry a pass on its own.
- **"Not measured" names the precondition** — the missing dependency, the wrong module path, the absent `--plan`. It is never rounded up to a pass.
- **Thresholds belong to your repository** — attest drives *your* coverage gate and judges it by its exit code. Generic thresholds are a fallback and do not block by default.
- **Every number is re-runnable** — the report prints the command it ran. One command, same input, same output.

**The checks**

- **The 25 criteria** — test health, code shape, cross-store data, fault tolerance, requirement coverage. [Full list](#what-it-measures).
- **Two-way reconciliation** — the plan's decision points against the ones derived from your code, in both directions; each high-risk decision point needs an owning invariant or a written exemption.
- **A pin has to kill the defect** — a pin that only *exists* proves nothing; attest breaks the source at the pinned point and runs the pinned case.
- **Cross-store reconciliation** — runs *your* reconciliation script and judges the drift per tenant kind. Production drift blocks; test-tenant drift does not.
- **Fault lane** — injects one declared fault at a time into your own aggregate test command and compares against a no-injection baseline.
- **Reverse verification** — five golden fixtures inject a known defect each and assert the criteria go red. A tool that only prints green is worth believing only after you have seen it fail.

**Built for daily use**

- **Two slash commands** — `/attest-check` and `/attest-readiness`. [Quick start](#slash-commands).
- **Fast on the default run** — about 1s on the golden fixture, 3-7s on attest's own
  52 suites. What dominates is your test lane, not attest: its own share is the
  0.1s plan check. The expensive switches (`--repeat`, `--mutation-check`) add
  seconds, not a coffee break.
- **Zero third-party dependencies** — Python 3.11+ and nothing else. It drives your toolchain instead of installing one.
- **No telemetry, no account, no service.** It runs on your machine.

## Quick start

**Install it into your agent:**

```bash
npx skills add mcgrapeng/attest
```

**Then run it against any repository — one command, four kinds of evidence:**

```bash
python3 .agents/skills/attest/scripts/readiness.py src/auth --repo .
```

Or keep the repository and install the slash commands:

```bash
git clone https://github.com/mcgrapeng/attest.git && cd attest
python3 install.py
```

The installer symlinks the skill into `~/.agents/skills/attest` and the agent
directories, and links the two slash commands into each agent's command
directory. Python 3.11+ and nothing else: the tool has **no third-party
dependencies**, and it drives your repository's own toolchain (node, pytest, …)
rather than installing one of its own.

Those two routes leave the skill in different places: the skills CLI copies it
into the project (`.agents/skills/attest/`), `install.py` symlinks it into your
home (`~/.agents/skills/attest/`). The command above is the home route; from the
skills CLI, use `.agents/skills/attest/scripts/readiness.py`.

## Slash commands

`install.py` links two commands into every agent's command directory — the same
two files, four destinations.

| Command | What it does | Cost |
| --- | --- | --- |
| `/attest-check <plan>` | Checks every pin in the plan — file exists, case exists, dimension answered | ~0.1s |
| `/attest-readiness <module>` | The readiness verdict: 25 criteria, each with evidence or the reason it could not be measured | ~1s |

**The daily loop is two commands.** `/attest-check` after you touch the plan,
`/attest-readiness` before you push.

```bash
# ~2.5 seconds, 25 criteria, twelve of them measured
python3 ~/.agents/skills/attest/scripts/readiness.py src/auth --repo . \
  --plan <plan file> --repeat 3 --mutation-check --fault-lane
```
**`--repeat 3` and `--mutation-check` are almost free** — one extra second buys
ten measured criteria that are otherwise *not measured* on every single run.

### It checks, it does not generate

Since v2.0 attest has **two commands and no generators**. The plan and the
tests are written by the agent or by you — it has read the requirement and
knows what the expected values are. What only a machine can do is check that
the pins point at test cases that actually exist, and that the criteria are
measured rather than assumed.

That split is why the generators went away: `new`, `upgrade`, `assign`,
`scaffold`, `reconcile` and `baseline` all wrote files, and the write surface
is where the two real security bugs lived (a path traversal and a code
injection, both in `scaffold`). **The production code now has zero write
outlets.**

### In CI

```yaml
name: attest
on: [pull_request]

jobs:
  attest:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-node@v4
        with:
          node-version: '22'
      - run: npm ci
      - uses: mcgrapeng/attest@v2
        with:
          module: src/auth
```

| Input | Default | What it does |
| --- | --- | --- |
| `module` | — | **Required.** The module to check, relative to the repository root (`src/auth`) |
| `repo-path` | `.` | The repository root, when it is not the workspace root |
| `plan` | — | A requirement test plan to check the module against |
| `strict` | `false` | Fail the job when attest exits 1 (blocking items, or a key criterion it could not measure) |
| `comment` | `true` | Post the report as a pull request comment |

It publishes the evidence list to the job summary and the PR comment, and
**does not block the merge by default** (`strict: false`): attest reports
evidence, the repository decides. The job stays green even when attest exits 1
(blocking items or an unmeasurable key criterion); with `strict: true` that
exit code fails the job instead. Exit code 2 is the exception: attest could not
read the module, and the action fails the job whatever `strict` is set to.
Install the repository's own dependencies before the action runs: attest runs
the repository's own test command.

## What it measures

The tool prints all 25 criteria in Chinese; the names below are the English
names for the same 25, one-to-one (the mapping is in
[references/criteria.md](skills/attest/references/criteria.md)). **Measured**
means attest ran something; **static signal** means it read the source, and a
static signal can never carry a pass on its own.

**Seventeen of the 25 have a better tool already.** Only three mechanisms here
are attest's own: a pin must point at a case that exists, reconciliation of the
plan's decision points against the ones derived from the code in both
directions, and breaking the source at a pinned point to see whether the pinned
case kills it. For the rest — test health, coverage, mutation testing, schema
lint, cross-store reconciliation, requirement tracing — the report names the
mature tool that does it properly. attest's version is a regex-and-word-count
signal: it can warn you, it cannot promise you anything. The report prints that
list too, and `--json` carries it as `recommended_tools`.

The last three criteria are one mechanism seen from three sides: **reconciliation
in both directions**, between the plan and the code, and between the decision
points and the invariants. Each side of each reconciliation is written by one
party and derived by the other, so a gap on either side is named in the report.

| Criterion | How attest measures it |
| --- | --- |
| tests green | **Measured.** Runs the module's tests with the repo's own command; only assertion failures count — a setup error means the environment was not ready, not that the code is wrong |
| the test result is reproducible | **Measured.** Runs the same lane more than once and compares the verdicts: a suite that passes once and fails once is flaky, and the unstable cases are named (`--repeat 2`) |
| the failure says what was expected | **Measured.** Checks the failures that really happened: a failure that does not carry the expected value and the actual value is reported, because otherwise finding the defect means reading the source |
| core logic is covered | **Measured.** Drives the repo's own coverage gate; `--min-line-coverage` is only for repositories that have no gate |
| the tests can find defects | **Measured.** Breaks the source on purpose: red means the suite caught it, still green means this suite cannot find this class of defect (`--mutation-check`) |
| schema is basically compliant | **Measured.** Queries the PostgreSQL catalog: primary key, unique constraint, tenant column, RLS+FORCE, timestamps with a timezone. Single-tenant modules, global config tables and append-only tables are exempt from the tenant column and the unique constraint |
| data agrees across stores | **Measured.** Runs the module's own reconciliation script and judges the drift per tenant kind; the field-level comparison is part of this one |
| data matches the baseline | **Measured.** Runs the repo's own baseline script and parses the metric differences |
| the pin has discriminating power | **Measured.** Breaks the source at the pinned point and runs the pinned case: red means the pin kills this class of defect, still green means it does not |
| requirement is covered | **Static signal.** Reads the plan and the test files: every invariant's pin points at a case that really exists |
| vector collection attributes agree | **Static signal.** Whether one collection's dimension, metric and partition key agree across its call sites |
| test hygiene | **Static signal.** Fixed waits (a source of flakiness) and database writes without cleanup (a source of leftovers). A test file that really does not write to a database declares it — `/* attest:no-db-writes reason="…" */` — and the reason shows up in the report |
| every export is referenced by a test | **Static signal.** Exported functions and classes with zero references in the tests are named |
| not over-abstracted | **Static signal.** Exported symbols with almost no call sites anywhere in the repository |
| no reinvented wheels | **Static signal.** Same-named implementations elsewhere in the repository |
| uses mainstream open-source libraries | **Static signal.** The module's real dependency list, with path aliases and the standard library excluded |
| assertion oracles are independent | **Static signal.** Assertions whose expected value comes from the system under test |
| the plan matches the machine-derived decision points | **Static signal.** The decision points are reverse-derived from the source and compared with the plan in both directions |
| the decision points are covered | **Static signal.** Every high-risk decision point has an owning invariant or a written exemption, and the pin really exists |
| every invariant reaches a decision point | **Static signal.** The other direction of the same reconciliation: every invariant has at least one decision point claiming it — one with none is only pinned by a single test case. A composite invariant that has no claiming decision point by nature can be exempted in the plan with `<!-- attest:invariant-exempt I3 reason="…" -->`; the exemption needs a real reason and is reported, never silent |
| error paths never exercised | **Static signal.** Error-handling blocks extracted from the source, compared against line-level coverage: a block whose every line is uncovered was never reached by any test. Reported as a warning with the positions; a block that writes, changes state or decides authorisation is counted separately |
| error handling has no observability | **Static signal.** An error-handling block with no log, report or metric call inside it is named; the ones that were also never exercised are counted separately |
| dependency failure is tolerated | **Measured.** Injects one fault at a time into your repository's own aggregate test command and compares against a no-injection baseline: baseline green and still green means tolerated, baseline green and red means a blocking item. Attribution never reads the failure text |
| fault behaviour is asserted | **Measured.** The test called the assertion entry point for the injected fault (`globalThis.__attest_assert_fault('F1')` / `builtins.__attest_assert_fault('F1')`). Tolerated but not asserted is a warning, not a blocker |
| no half-written state after a fault | **Measured.** The plan names the table and how residual state is judged (`count` or `column:<col>=<values>`); the row counts before and after the injection come from the test lane's own database connection, and the report says which database was queried |

## How it compares

| | Coverage dashboard | Linter | AI test-plan generator | Mutation testing | Requirement traceability | **attest** |
|---|:---:|:---:|:---:|:---:|:---:|:---:|
| Tells you the code ran | yes | — | — | — | — | **yes** |
| Tells you an assertion would fail | — | — | maybe | yes | — | **yes** |
| Tells you a pin points at a case that exists | — | — | maybe | — | yes | **yes** |
| Tells you **not measured**, and why | — | — | — | — | — | **yes** |
| Uses **your** thresholds | — | partly | — | — | — | **yes** |
| Cross-store data drift | — | — | — | — | — | **yes** |
| Injects faults into your own suite | — | — | — | — | — | **yes** |
| Verdict instead of evidence | — | partly | yes | — | — | **never** |
| Writes into your repository | no | no | yes | yes | yes | **never** |
| Third-party dependencies | varies | varies | varies | huge | varies | **none** |
| Criteria published as a language-neutral spec | no | no | no | no | no | **yes** |

attest does not replace your coverage dashboard — it reads it, and drives your
own gate. It does not replace your linter; the checks a linter does better
(static smells, style, dependency policy) are not its business. It is not a
mutation-testing tool that reports a score: how many mutants have to die is
your project's threshold, not attest's call.

**What it does not settle.** A pin proves that a behaviour contract hangs on a
test case that exists. It does not prove that the contract is the right reading
of the requirement. Requirement understanding, product behaviour, performance,
security, availability, operational readiness, concurrency correctness and
behaviour at scale are out of scope by design: the report lists all eight every
time and asks who owns each one.

### The criteria are a spec, not a script

The 25 criteria are published as a **language-neutral specification**:
[references/criteria-spec.md](skills/attest/references/criteria-spec.md) gives
each one an id, an evidence class, the measurement method, the conditions under
which it must be reported as *not measured*, and whether it blocks. The ids and
the evidence classes are the contract; the names are not.

That means a Rust team, a Go team or a Java team can check the same criteria
without switching to Python: they implement the measurements, and the reports
line up. The Python implementation here is the reference implementation, not the
definition.

## The report

The image below is a real run against attest's own fixture
(`fixtures/ts-colocated`). attest prints in Chinese: the criterion names, the
four evidence sections and the verdict line are what you read in your terminal.
The English↔Chinese name mapping is in
[references/criteria.md](skills/attest/references/criteria.md). This page states
the same run in English:

<div align="center">
  <img alt="attest's actual output: one run of the readiness checker against attest's own fixture. The report has four sections — measured, static signal, not measured, not judged — and ends in a verdict line that counts 18 items with no signal instead of calling them passes. The tool prints in Chinese; references/criteria.md maps every name to English."
       src="https://raw.githubusercontent.com/mcgrapeng/attest/master/skills/attest/assets/hero-animated.svg"
       width="100%"></div>

| Part of the report | What it says |
| --- | --- |
| Repo header | Which repository, which module, how many source files and test files it found |
| **Measured** | Criteria attest actually ran: the command, its exit code and its output are in the report |
| **Static signal** | Criteria read out of the source; they can never carry a pass on their own |
| **Not measured** | Criteria it could not measure, each with the missing precondition named |
| **Not judged** | The eight things this tool refuses to judge, by design |
| Verdict | `0 blocking · 1 awaiting human review · 18 with no signal · 1 measured pass (plus 6 static signals) · 0 fault points · 0 unasserted faults` |

Look at the verdict line: **18 items with no signal**, not "18 passed". A criterion
that was not measured is reported as *not measured*. The rule behind that line is
not this run's verdict: **A blocking item, or a key criterion that could not
be measured at all** is what makes attest exit `1`. This run had neither, so it
ended with exit code `0`. The counters in that line overlap: the item awaiting
human review is also one of the static signals, so they do not add up to the
number of criteria. Without that overlap it is 1 measured pass + 18 with no
signal + 6 static signals. A second overlap appears once a plan declares faults:
if *dependency failure is tolerated* is only partially injected it is a warning
that was measured, so it counts as awaiting human review while being neither a
measured pass nor a static signal — on such a run the three-way split adds up to
24, not 25.

`--json` gives the same thing machine-readably (checks + verdict counters).
`--dry-run` lists the repo scripts that *would* run, and executes nothing.

**`--compare` turns it into a trend.** Save a snapshot after every run and
compare against the previous one:

```bash
# once: keep a snapshot
python3 ~/.agents/skills/attest/scripts/readiness.py src/auth --repo . \
  --json > last.json

# every time after that: what changed?
python3 ~/.agents/skills/attest/scripts/readiness.py src/auth --repo . \
  --compare last.json
```

It separates four movements, because lumping them together would lie:

| Movement | Meaning |
| --- | --- |
| **Better** | The evidence got harder — a static signal became a measured pass |
| **Worse** | The evidence got weaker. The important case is `fail → untested`: a blocking item that was reported last time is *not measured* this time. That looks like progress; it means the problem is still there and you stopped looking at it |
| **Newly surfaced** | It was not measured before and it is now. The code did not get worse — the measurement started working |
| **Criterion added / removed** | The criterion set changed, so the two runs are not the same set |

With `--plan`, the report grows a **decision-point coverage** section — the
decision points reverse-derived from the source, counted against the plan's own
list. From the same run: 2 decision points, 1 claimed, 0 waived, 1 gap; the
high-risk gaps are drop 0, error-path 0, resource 1, state 0; the derivation
level is L3 (backend B2, from global-npm); the discrimination self-check is
1/1 (100%), with 1 killed.

That gap line is the point: a high-risk decision point that **no invariant
owns and no exemption explains**.

## Where the line is

The boundaries are deliberate, and most of them are printed in the report rather
than buried in a document:

- **Eight things it does not judge**: requirement understanding, product
  behaviour, performance, security, availability, operational readiness,
  concurrency correctness, behaviour at scale. The report lists all eight every
  time. The plan asks who owns each one, and the delivery preconditions section
  names the ones nobody has claimed.
- **It does not write the plan or the tests.** The plan and the tests are written
  by the agent or by you — it has read the requirement, so it knows the expected
  values. What attest does is the part only a machine can do: check that a pin
  points at a test case that really exists.
- **The reconciliation and baseline scripts are yours to write.** The table and
  collection names come from the plan, but the comparison logic is yours to wire.
  A script with unfilled slots refuses to run rather than reporting "no drift".
- **The decision-point criteria judge hard only on a decision-point-granularity
  plan** with an L3 derivation. On an older plan they warn instead of failing,
  and say so.
- **The mutation-based checks only run when you ask.** `--mutation-check` and
  `--discriminating auto|quick|full` copy your code and break it on purpose, which
  is worth the time only when you want the proof.
- **The mutation engine is its own, and that is a decision, not an oversight.**
  Stryker and mutmut answer a different question: *how many of the mutants does
  this suite kill?* — they instrument the project and run the whole test runner.
  attest's second mutation criterion asks something narrower: *does **this one
  pin** kill this class of defect?* That needs a mutation at the pinned location
  and the **one** pinned test case as the only witness. Neither Stryker nor mutmut
  can do that: their per-test coverage analysis decides which test can kill which
  mutant, it does not restrict the run to one case. Keeping the engine in-house
  also keeps the promise of zero third-party dependencies and the guarantee that
  your repository is never written to — the mutants live in a copy.
- **The fault lane only runs when you ask.** `--fault-lane` runs your repository's
  own aggregate test command once with no injection and once per declared fault
  point, so it costs fault points + 1 full test runs; without the flag the three
  fault criteria are *not measured* and do not block.
- **Fault injection is in-process interception, so the evidence is medium
  strength.** What gets injected is a *fake* fault: it is not equivalent to a real
  network outage or a stopped container, and every line of the report names the
  method. Tolerating an injected fault is evidence about your degradation path — it
  is not proof that the system survives a real incident, and the report never
  summarises it as "the system is robust".
- **The two error-path criteria are warnings, not blockers.** An error path that no
  test ever reached, and an error-handling block with no log, report or metric call
  inside it, are coverage gaps rather than contract violations: failing on them
  would turn almost every repository red at once, so the report names the positions
  and the counts and leaves the call to whoever owns the module.
- **It reads TS/JS and Python.** For Rust and Go it stops at the plan.
- **Exit code 0 means "no blocking item and the key criterion was measured".** It
  is not a delivery verdict; that is what the name means.

## Status

**Actively developed. Released as `v2.1.0`.** The criteria and the skill
contract may still change: but they will change with a changelog entry, not
silently. MIT licensed.

Every number in this repository comes from a command you can re-run: **52 / 52** regression suites, **13 / 13** golden fixtures, **9 / 9** behaviour evals, **0** security findings outside a rule-level allowlist.

### v2.0: the tool shrank, the spec grew

v2.0 removed every generator — `new`, `upgrade`, `assign`, `scaffold`,
`reconcile`, `baseline` — and the reverse-verification switch. attest now has
**two commands** and **zero write outlets** in its production code.

The reason is the split between what an agent is good at and what only a
machine can do. An agent has read the requirement, so it knows the expected
values and can write the plan and the tests. What no agent can do reliably is
confirm that the pin in the plan points at a test case that exists — and
every generator kept a write surface alive, which is where the two real
security bugs lived (a path traversal and a code injection, both in
`scaffold`).

In exchange, the criteria are now published as a **language-neutral
specification** ([references/criteria-spec.md](skills/attest/references/criteria-spec.md)),
so the same 25 criteria can be implemented in Rust, Go or Java and compared
line by line.

Known gaps, in full: [CHANGELOG.md](CHANGELOG.md). The three that
matter most:

- The readiness checker implements **TS/JS and Python**. Rust and Go are read by
  the plan generator and stop there — on a Rust or Go module the readiness
  checker exits with code 2 and says so, rather than reporting on a module it
  cannot see. The criteria spec is language-neutral precisely so this can be
  fixed by writing a measurement, not by porting the tool.
- pytest's output is not a shape attest can parse, so Python's real-backend itest
  lane stays *not measured* instead of becoming a verdict.
- The mutation engine has seven operators and touches comparison operators and
  `in`. That is narrow on purpose; the plan is to borrow mature operators from
  `stryker-mutator` while keeping the execution framework in-house.

## FAQ

<details>
<summary><b>What do I need to run it?</b></summary>

Python 3.11+ and nothing else. attest has no third-party dependencies: it drives
your repository's own toolchain (node, pytest, …) instead of installing one of
its own. The target repository needs its own dependencies installed, because
attest runs that repository's test command.

</details>

<details>
<summary><b>My test script is compound (<code>xo &amp;&amp; c8 node --test … &amp;&amp; tsc</code>). Does attest cope?</b></summary>

Yes. It splits the script and runs the component that actually invokes a test
runner, with your file appended there. If it cannot tell which component runs
the tests, it says so instead of guessing.

</details>

<details>
<summary><b>What does exit code 1 mean in my CI?</b></summary>

Either a measured criterion is below the bar, or a key criterion could not be
measured at all. The GitHub Action does not fail the job on it by default
(`strict: false`); with `strict: true` it does.

</details>

<details>
<summary><b>Does attest write to my repository?</b></summary>

It reads your repository and runs your scripts, and it **does not write into
your repository**. Since v2.0 the production code has **zero write outlets** —
`req_plan.py` is down to a read-only `check`.

`--mutation-check` copies your code into a temporary directory first, and
`--fault-lane` copies its injection patch into a temporary directory and deletes
it when the lane finishes — neither writes into your repository. Everything that
touches a file at runtime happens in a temporary directory.

One more, and only when you ask for it: `--snapshot` writes a snapshot of this
run to `.attest/<module>.json` so the next run can compare against it. Nothing
is written unless that flag is passed.

</details>

<details>
<summary><b>Does it replace my coverage dashboard?</b></summary>

No, it reads it. attest drives your repository's own coverage gate and reports
the number your CI already produces; with no gate of its own, it measures
coverage itself as a fallback.

</details>

<details>
<summary><b>Can it fill the plan for me?</b></summary>

The three columns of a decision-point plan are a judgment call, and attest does
not make it for you — it only checks: an invariant that is not in the plan, a
waiver that says nothing, or a pin to a case that does not exist all get named.

Since v2.0 there is no batch-filling command (`assign` is gone). Writing and
filling belong to the agent, which has read the requirement and knows which
invariant each decision point belongs to. What attest keeps is the **check**.

</details>

<details>
<summary><b>Is this maintained?</b></summary>

It is released, versioned, and the changes to it are published:
[CHANGELOG.md](CHANGELOG.md). Security policy: [SECURITY.md](SECURITY.md).

</details>

## Contributing

Any-size contribution is welcome — bugs, docs, code, plan fixtures.

[`CONTRIBUTING.md`](./CONTRIBUTING.md) is the full guide: setup, the checks CI
runs, and the rules the code depends on (evidence over verdicts, read-only by
default, thresholds belong to your repository). For anything security related,
see [`SECURITY.md`](./SECURITY.md) instead of an issue.

## License

MIT — see [LICENSE](LICENSE).

## Star history

<div align="center">

<a href="https://star-history.com/#mcgrapeng/attest&Date">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://api.star-history.com/svg?repos=mcgrapeng/attest&type=Date&theme=dark" />
    <source media="(prefers-color-scheme: light)" srcset="https://api.star-history.com/svg?repos=mcgrapeng/attest&type=Date" />
    <img alt="Star history for mcgrapeng/attest" src="https://api.star-history.com/svg?repos=mcgrapeng/attest&type=Date" width="100%" />
  </picture>
</a>

</div>

---

<div align="center">

[MIT License](./LICENSE) © attest contributors

<br/>

[Issues](https://github.com/mcgrapeng/attest/issues) ·
[Releases](https://github.com/mcgrapeng/attest/releases) ·
[Simplified Chinese](./README.zh-CN.md)

</div>
