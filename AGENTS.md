# blood-core

`bc` keeps terminals alive behind a small API: a clean rewrite of [herdr-core](https://github.com/herdrdev/herdr-core) in [Blood](https://github.com/anomalyco/blood). It is a runtime, not a multiplexer: it reports what it observed and holds no agent or vendor logic.

## Rules

- Everything is Blood. `bc` never runs, links or calls the Rust `hc`; herdr-core is a reference for behavior, not a source to copy. The one exception for programs of that family is `import/`, and only when the user asks: `bc import herdr` runs the app `herdr` once to take its terminals over, and `bc import hc` ends the core of a running `hc` and speaks to its holder in its place.
- Only `///` docstrings, never `//` comments. If code needs a remark, rename or split it, or put the why in the docstring.
- Write a docstring only for what the code cannot show: a reason, a limit, a unit, a trap. Never restate a name or a signature.
- Two processes from one binary. The holder owns PTYs and is the parent of every program; the core parses, serves clients and may crash or restart. Keep parsing out of the holder, because a parser bug there kills the programs.
- Each process is one thread around one `std.sys.Poll` loop with non-blocking descriptors. Never block in a step.
- Input from a socket is untrusted: bound it, decode it, and drop the connection when it is wrong.
- Tests and manual runs use their own temporary socket. Never touch a running `hc` or `bc`.

## Layout

A directory does not change a namespace: every file in `core/` except `term`, `rest`, `status`, `person`, `paint` and `wheel` (all `bc.term`), `images`, `scan`, `stitch`, `report`, `resume`, `launch`, `login`, `manager`, `service`, `owner`, `child`, `guard` (also `bc.child`), `server` and `supervise` (also `bc.server`) is `bc.core`. Tests sit next to their module as `*_tests.blood`.

- `main.blood`: the entry; picks the client, the core or the holder.
- `core/`: serves clients, parses screens, keeps the records, holds the lines to other machines. `table.blood` has each method once: add one there, with its record in `shared/ask.blood`, and the schema follows. Its `guest` column is all that a machine may ask of this core.
- `holder/`: owns the PTYs and the programs, and knows nothing else.
- `client/`: the command line and the viewer.
- `import/`: only this folder knows other programs. `command.blood` and `shared.blood` (`bc.import`) are the command and what each source needs. `bc.herdr` (`herdr`, `handoff`, `successor`) takes the place of the next server of the app Herdr, which then passes its PTYs, and goes on as a holder beside the usual one; `fds.c` receives the descriptors, because the standard library cannot. `bc.hc` (`hc`, `takeover`, `bridge`) takes the place of the core of `hc`, whose holder cannot give its programs away: for a core of `bc` it is a holder, and it keeps the lock of `hc` as long as one of them runs.
- `shared/`: the protocols, the records of the API, framing, connections and session paths. Only `reach.blood` knows ssh.
- `link/` (`bc.quic`), `space/`, `net/`: other machines without ssh. QUIC with its C code, the signed log of members and rights, and one node for each space; `net/README.md` has the decisions and limits. Only `core/spaces.blood` and `client/relay.blood` run nodes; `network.blood`, `invites.blood` and `admin.blood` hold their methods, `rights.blood` asks what a member may do, and `lookups.blood` looks up names beside the loop. `space/` has no sockets.
- `lab/`: the program of the proofs (`bc.lab`), not part of `bc`.
- `scripts/`: `check.sh`, and the end-to-end scenarios with their harness. `build.sh` is the one place that says how `bc` is built; `native.sh`, which it calls, makes OpenSSL and ngtcp2 from pinned sources once; `proof.sh` runs the network cases in namespaces, so run it after a change in `link/`, `space/`, `net/` or `core/spaces.blood`.

## Checks

- `scripts/check.sh`: format, native parts, lint, unit tests and all scenarios. `lint`, `test` or `scenarios` after it runs one part, as the CI does. They need `python3` (3.14), `zsh` and `unshare`. `python3 -B scripts/e2e.py ./bc NAME...` runs single scenarios.
- `scripts/proof.sh [CASE...]`: the network cases, about a minute. It needs `unshare`, `ip`, `nft`, `tc`, `ss` and `cc`, but no root, and touches only its own namespaces.
- `scripts/profile.sh`: makes `scripts/bc.profdata` again, in about a minute. The compiler makes the code small, except where this profile says that it runs often. An old profile is safe: a function that changed since is only built without it, so small and slower, and the build counts it as `stale`. Make it again before a release, after a change in the code that draws, reads output or answers requests, and when the build names stale functions that run often. It needs `llvm-profdata` and no network. `scripts/build.sh bc off` builds without it.
- The test suite of herdr-core is not in this repository: the maintainer runs it against `bc` before a release.

## Versions and tags

- Every commit on `main` has an annotated tag `v0.<phase>.<revision>`. A new phase starts at `v0.<phase>.0`; each later commit adds 1 to the third number. The message of the tag is the subject of the commit.
- Install the hook once with `pre-commit install`. It runs `scripts/version.py`, which writes the version of the next tag in `README.md`, `package.blood` and `shared/api.blood`. When it changes them the commit stops: stage the three files and commit again.
- For the first commit of a phase, run `scripts/version.py v0.<phase>.0` and commit with `SKIP=version`.
- After the commit: `git tag -a vX.Y.Z -m "<subject>"`, then `git push --follow-tags`.

## Working in Blood

Blood is pre-1.0 and changes often, so trust the installed toolchain over memory or its repository.

- Loop: edit, `blood check`, `blood test`. Format with `dprint fmt`: `scripts/check.sh`, the last step, refuses unformatted code.
- `blood guide <topic>` explains, `blood map --sig 'std.sys.*'` lists signatures. Package sources are in `~/.cache/blood/v1/pkgs`; they can be older than the Blood repository.
- `linear` values are consumed on every exit, `?` included: use `defer X.close(move x)`.
- To mutate a `Vec` of linear elements, index it (`v[i].field`). A `for x in mut v` loop is refused.
- `$name` in a string interpolates; write `$$` for a dollar sign.
- There is no SIGCHLD: `bc.pidfd` gives a descriptor that is readable when a child exits (Linux only).

## Standards

- One responsibility per unit, dependencies injected from a composition root. Add an interface only for a second real implementation or a test seam: small pieces stay cheap to change and to review.
- Meaningful literals (limits, roles, timeouts, event names) live as named constants, enums or tokens, and config goes through typed settings, so every rule has one place to change.
- No unjustified `Any`/`any`. Validate external input (HTTP, forms, env, WS) with the stack's schema and infer the type from it, so a bad shape fails at the edge and not deep in the logic.
- Done means `scripts/check.sh` passes and a run of `./bc` shows the changed behavior working, with the output. A green check proves shape, not behavior.
- Commits: Conventional Commits, imperative, 72 chars at most, no mention of AI and no `Co-Authored-By` trailer, because the history is the maintainer's. Stage explicit paths so nothing unrelated rides along.
- Commit only when the human approved commits for this task; otherwise stop and show the diff. In an unattended task the prompt is that approval for a new branch: commit as you go, push the branch and open a PR. Merge only when the human asks for it, in the chat or in the task prompt, because the merge is the step that ships; without that request, stop at the PR.
- Secrets only in `.env` or a secret manager, never in code, commits or docs, because git keeps them forever. Do not invent facts (legal, company, metrics): cite the source or ask.
- When the human asks for Linear, it is the source of truth for tracking: follow the `linear-workflow` skill.
