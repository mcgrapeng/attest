# Contributing to attest

Thanks for looking. attest is small on purpose: one Python tool, one skill
contract, no third-party dependencies.

## Setup

```bash
git clone https://github.com/mcgrapeng/attest.git && cd attest
python3 install.py
```

Python 3.11+ is the only requirement. `node` is needed for the JavaScript
fixtures, `pytest` + `pytest-cov` for the Python one, and `skillspector` for
the security scan.

## Repository layout

The skill lives in `skills/attest/` — `SKILL.md`, `scripts/` and `assets/`.
Everything else at the repository root is development tooling for the skill
(`fixtures/`, `evals/`, `.github/`) and the packaging entry points
(`install.py`, `package.py`).

The skill is in a subdirectory on purpose: a `SKILL.md` at the repository root
is invisible to the skills.sh index and to the Anthropic marketplace template,
so the tool would exist but never be found.

## The gates

Every change has to pass all of them. They are the same commands CI runs:

```bash
for t in skills/attest/scripts/test_*.py; do python3 "$t"; done   # regression suite
bash fixtures/run_fixtures.sh                        # golden fixtures
python3 evals/run_evals.py                           # behaviour evals
bash .github/check-skillspector.sh                   # security scan (takes ~5 min)
python3 skills/attest/scripts/check_env_inheritance.py             # environment containment
python3 skills/attest/scripts/test_readme_sync.py                  # README consistency
python3 package.py --check                          # packaging smoke
```

`test_readme_sync.py` is the one people forget: it checks that the English and
Chinese READMEs have the same sections, that the numbers quoted in both match
the repository, that every path they mention exists, and that the sample
report is the tool's verbatim output. If you change a criterion count or a
command, run it before you commit.

The security scan is **not** part of that test by default — it takes four to
five minutes, and CI already runs it as a separate job. Run it explicitly with
`ATTEST_SCAN=1 python3 skills/attest/scripts/test_readme_sync.py`.

### Optional: the skill contract's own score

`skillevaluator tier1 skills/attest --no-llm` (needs `pip install skillevaluator`)
scores `SKILL.md` itself: structure, wording, and the harnesses it must load
in. It is not in CI because its Security Scan step cannot complete on any
skill — the scanner exits non-zero when it finds something, which that step
reads as "the scanner broke". `bash .github/skillspector-baseline.py --out
/tmp/ss-baseline.yaml` translates the reviewed rule-level allowlist into the
baseline SkillSpector expects, and with that baseline the scan exits zero and
the Security Scan step can report:

```bash
python3 .github/skillspector-baseline.py --out /tmp/ss-baseline.yaml
skillevaluator security-scan skills/attest --skillspector-baseline /tmp/ss-baseline.yaml
```

**Run it on a clean tree.** The evaluator scans the working tree in place, and
SkillSpector gives `SC8` (bytecode) a risk-score floor of **51** — one point
above the policy threshold of 50. A `__pycache__` left by a local regression
run therefore fails the whole scan even though the published package cannot
contain bytecode (`package.py` excludes it and aborts if it is there). So:
clean `__pycache__` *after* running the tests, right before scanning.

Two of its findings are known and accepted:

- `Unexpected 'LICENSE' in skill root` — the LICENSE has to ship inside the
  package (`package.py` requires it at that path), and the validator's
  allowed-root list only knows `README.md`. `SKILLEVALUATOR_SCHEMA_ALLOWED_DIRS`
  extends the allowed *directories* only, so this one cannot be silenced. Do
  not "fix" it by moving the file.
- `No troubleshooting section documented` and `No mention of error handling` —
  false positives: the section exists as `## Troubleshooting（出错了怎么办）`
  (the validator looks for the English heading), and the LLM rubric scores it
  9/10.

**Why the Security Scan step stays `incomplete` for this skill.** The validator
only accepts an analysis whose *only* gaps are unresolved references. Scanning
the published package leaves three kinds of gap, and two of them are inherent
to what this tool is:

| Gap | Where | Can it go away? |
| --- | --- | --- |
| `reference_missing` ×6 | `SKILL.md` (`$SKILL_DIR/...` paths + one prose example) | No — `$SKILL_DIR` is the runtime convention, and a path that resolves only at runtime cannot resolve at scan time |
| `obfuscated_instruction_text` ×2 | `decision_points.py`, `readiness.py` | Not without rewriting the files |
| `static_parse_limit` ×2 | `readiness.py` ("expansion boundary"), `req_plan.py` ("printf invocation") | Not without changing how attest assembles command lines |

The last two are the scanner's bounded parser meeting code that *builds*
commands at runtime — which is exactly what a tool that runs the target
repository's own test, coverage and reconciliation commands has to do. Making
them disappear would mean rewriting the core of the tool (or splitting three
very large scripts) to satisfy a parser, which is a bad trade: the gate would
only be green, not more true. So: expect `incomplete` here and read the
finding counts instead (0 critical, 0 high, the medium ones reported verbatim).

One budget knob is worth setting, because a truncated scan is *less* evidence:
`SKILLSPECTOR_MAX_STATIC_ANALYSIS_SECONDS_PER_ARTIFACT=900` (default 300)
stops SkillSpector from giving up on the largest scripts.

Its `Harness Compatibility` check is the one that matters here: it fails when
`SKILL.md` gets too long for a harness that counts CJK characters as four.
Keep it under 15,000 weighted characters — measure with the validator's own
`_openclaw_read_chars`, not with a byte count. (The other advisory,
`OW-REF-BUDGET`, says `readiness.py` / `req_plan.py` / `decision_points.py`
exceed OpenClaw's 64 KB single-file read cap. Splitting those three core
scripts is a multi-thousand-line refactor for an advisory that only means
"the model pages more" — not worth it.)

### Optional: live A/B (Tier 3)

Tier 3 runs a real agent with and without the skill. The cases come from this
repository's own behaviour evals — `evals/make_tier3_dataset.py` translates
them into the dataset shape and stages the fixtures the way the sandbox
expects them:

```bash
python3 package.py --out /tmp/dist && unzip -q /tmp/dist/attest.skill -d /tmp/se_t3/skills
python3 evals/make_tier3_dataset.py --out /tmp/se_t3/skills/attest
skillevaluator tier3 validate /tmp/se_t3/skills/attest --strict
skillevaluator tier3 evaluate /tmp/se_t3/skills/attest -a opencode --max-cases 1
```

**Give the sandbox containers a proxy.** Harbor installs the agent CLI inside
the container by downloading it (nvm → node → `npm i -g opencode-ai`), and the
container reaches the internet *directly* — bypassing the host's proxy, which on
this machine is the fast path. Without a proxy the install hangs (there is no
timeout on its `curl`), the trial dies, and the run is scored `incomplete`
instead of reporting a result. So export the host's proxy with a
container-reachable host address:

```bash
export HTTP_PROXY=http://host.docker.internal:7890 HTTPS_PROXY=$HTTP_PROXY
export http_proxy=$HTTP_PROXY https_proxy=$HTTPS_PROXY
export ALL_PROXY=$HTTP_PROXY all_proxy=$HTTP_PROXY
export NO_PROXY=101.237.37.116,127.0.0.1,localhost no_proxy=$NO_PROXY
```

With that, the install takes ~50s instead of hanging. Two more traps on this
machine: `--env-mode local` is unusable with opencode (Harbor passes `--model`,
which opencode 1.19.5 rejects), and Harbor pins codex to
`model_reasoning_effort=high`, which this gateway rejects (it accepts
`xhigh`/`medium`/`low`) — edit `_HARBOR_AGENT_KWARGS` in
`skillevaluator/tier3/harbor/runner.py` if you want to use codex.

Tier 2 (duplicate detection) needs an embeddings endpoint; a local
OpenAI-compatible one is enough:

```bash
export SKILL_EVAL_LLM_PROVIDER=openai-compatible
export SKILL_EVAL_LLM_BASE_URL=http://127.0.0.1:11434/v1   # ollama
export SKILL_EVAL_LLM_API_KEY=ollama
export SKILL_EVAL_EMBEDDING_MODEL=qwen3-embedding:0.6b
skillevaluator tier2 skills/attest
```

**Split the embeddings endpoint from the judge.** Both the dedup judge and the
embedding client read the provider config, but the *embedding* one honours
`SKILL_EVAL_EMBEDDING_BASE_URL` on its own. Point the judge at a fast remote
model and keep the embeddings local, or the judge runs on the same 14B model
that is already resident on this machine — and on a memory-starved box it
stalls for tens of minutes per cluster instead of a few seconds:

```bash
export SKILL_EVAL_LLM_BASE_URL="$OPENAI_BASE_URL"        # judge: remote
export SKILL_EVAL_EMBEDDING_BASE_URL=http://127.0.0.1:11434/v1   # embeddings: local
export SKILL_EVAL_EMBEDDING_API_KEY=ollama
export SKILL_EVAL_EMBEDDING_MODEL=qwen3-embedding:0.6b
```

**Start Docker with `docker desktop start`.** `open -a Docker` reports
success and then the app exits without creating
`~/.docker/run/docker.sock`, so every Harbor job fails with "Docker daemon is
not running". The CLI subcommand waits for the engine properly.

## What a pull request looks like

- One behavioural change per commit, with the regression assertion in the same
  commit. A fix without an assertion will be sent back.
- Comments and identifiers in English; user-facing strings in the tool's output
  are Chinese, because the tool prints Chinese. The README is English by
  default with a Chinese counterpart at `README.zh-CN.md`.
- If a change alters what the tool reports, update `skills/attest/SKILL.md` in the same
  change — the skill contract and the implementation are read together.

## Releasing

Releases are cut from `master` only. One command does the whole thing:

```bash
./tools/release.sh v2.1.0
```

It tags the release, pushes the tag, **updates the floating major tag** (`v2`),
and creates the GitHub release with the notes taken from that version's
CHANGELOG section. The script refuses to run if `CHANGELOG.md` has no section
for the version, if the branch is not `master`, or if the working tree is dirty.

The floating tag is not optional. `uses:` cannot contain any context —
`${{ inputs.x }}`, `${{ env.x }}` and `${{ matrix.x }}` all fail with
`Unrecognized named-value` — so the reference has to be a literal. A floating
major tag is what lets a release ship without editing the workflow file.

After the release, verify it by hand:

```bash
gh workflow run action-tag-check.yml --ref master -f tag=v2.1.0
```

That workflow has to be dispatched manually: under a `push` event, Actions
resolves a same-repository tag reference in the context of that push, and the
tag's commit is not in the push's object set, so the resolution fails — with an
error that misleadingly blames the first external action in the file.

## What is being built next

Issues labelled *good first issue* are the smallest useful steps; a pull
request that fixes something nobody filed is welcome too.

The highest-value contributions right now, in order:

| If you can… | The most useful contribution is… |
| --- | --- |
| Write Rust or Go | Port the readiness checker's module recognition |
| Maintain a public repository | Let us run attest on it and publish the report |
| Use an agent we do not support | Port the skill contract to that agent's plugin format |
| Review the criteria | Argue with one — a criterion that cannot be argued with is a bug |
| Write documentation | A language that is not English or Chinese yet |
| Nothing above | Report a case where the tool was wrong, in either direction |

The tool's own self-test report is the model to
follow: run it against real repositories, publish the verdicts **including the
ones that make the tool look wrong**, and file each one as an issue with the
evidence attached.

## Reporting a problem

Open an issue with: the repo you ran it on, the module path, the command, and
the output. If the tool claimed something it should not have, that is the
interesting kind of report — attach the exact wording so it can become a
fixture.

Security problems do not go in an issue — see [SECURITY.md](SECURITY.md).
Everyone participating is expected to follow the
[Code of Conduct](CODE_OF_CONDUCT.md).
