<div align="center">

<img src="docs/images/icon.svg" alt="blood-core icon" width="128">

# blood-core

`bc` keeps terminals alive behind a small API.

Programs and coding agents go on when the command that started them, the
connection or the core ends. A rewrite of
[herdr-core](https://github.com/herdrdev/herdr-core) in
[Blood](https://github.com/anomalyco/blood).

[![Version](https://img.shields.io/badge/version-v0.1.2-0f6b5f)](https://github.com/Walkercito/blood-core/tags)
[![CI](https://github.com/Walkercito/blood-core/actions/workflows/ci.yml/badge.svg)](https://github.com/Walkercito/blood-core/actions/workflows/ci.yml)
[![Tests](https://img.shields.io/badge/tests-453%20unit%20%2B%20463%20scenarios-2ea44f)](scripts/check.sh)
[![Blood 0.0.25](https://img.shields.io/badge/blood-0.0.25-8b1e1e)](https://github.com/anomalyco/blood/releases/tag/v0.0.25)
[![Linux](https://img.shields.io/badge/platform-linux-555555)](docs/differences.md)
[![License](https://img.shields.io/badge/license-Apache--2.0-3776AB)](LICENSE)

[Differences](docs/differences.md) · [Spaces](docs/spaces.md) · [Skill](skills/blood-core/SKILL.md) · [Rules](AGENTS.md)

</div>

## What it does

- **Terminals that stay.** The holder owns the programs and the core serves the
  clients. The core can restart or crash and the programs go on.
- **Made for agents.** Pipes get JSON. An agent can start others, send them
  messages, wait for them, and learn when one ends or asks something.
- **Input that does not collide.** `send` waits while a person types, and
  `--if idle` types nothing when the condition does not hold.
- **Other machines.** With ssh, or without it as members of a space: signed
  rights, encrypted lines, and no server in the middle.
- **One API.** The command line, the viewer and your own programs use the same
  socket. `bc schema` prints all of it as OpenRPC.
- **One file.** One binary for the client, the core and the holder.

## Start

On Linux, x86_64 or arm64, with glibc 2.35 or later:

```bash
curl -fsSL https://raw.githubusercontent.com/Walkercito/blood-core/main/install.sh | sh
bc run --bg --name build make -j8
bc wait build
bc read build
```

The script checks the SHA-256 of the release and puts `bc` in `~/.local/bin`. Run
it again to update: the terminals go on. On Windows, use it inside WSL. There is
no build for macOS or for Windows itself.

### From Herdr

`bc import herdr` moves the terminals of a running [Herdr](https://github.com/herdrdev/herdr)
to `bc`. The programs do not restart: agents, shells and servers go on where they
are. You can type it inside a Herdr pane too. `--session NAME` takes another
session of Herdr.

```bash
bc import herdr      # shows the terminals that moved
bc attach t1         # or another address or name that it showed
```

- The server of Herdr ends, and its window closes. Until it lets go, a failure
  leaves everything there. After that, `bc ls` shows the terminals.
- The label of a pane becomes the name of its terminal: `Fix: the Parser` is
  `fix-the-parser`. A name that is taken is left out. The labels of the terminal
  keep the pane, the workspace and the tab as Herdr named them. Splits do not come.
- Herdr gives up to 8 KiB of history for each pane, and none for an agent whose
  session it knows. A full-screen program draws itself again.
- Herdr keeps its saved panes. If you start it again, it opens them and resumes
  the agents, which then run twice. Set `resume_agents_on_restore = false` under
  `[session]` in the `config.toml` of Herdr to prevent that.

Tested with Herdr 0.9.5 on Linux. The exit code of a program that moved needs Linux
6.15 or later.

### From herdr-core

`bc import hc` moves the terminals of a running
[herdr-core](https://github.com/herdrdev/herdr-core) (`hc`) to `bc`. The programs do
not restart, and you can type it inside one of its terminals too. `--session NAME`
takes another session of `hc`.

```bash
bc import hc         # shows the terminals that moved
bc attach t1         # or another address or name that it showed
```

- Names, labels, folders, parents, turns and states come along, and so does the
  last output. When `bc` has no terminals yet, the numbers stay the same. `hc`
  writes them in another way after `t19`: its `t1b` is `t20`. The label
  `hc.address` keeps an address that changed.
- `hc` ends only its core. Its holder stays the parent of the programs until the
  last one ends, and a process of `bc` speaks to it. `hc` does not answer in that
  time. If that process dies, `hc` starts again and has its programs back.
- A program that moved does not know that it is in `bc` now. The terminals that it
  starts have no parent, unless it says `bc run --parent`.
- What had finished in `hc` stays there, and so do its documents and machines.

Tested with nine releases of `hc`, from 0.1.0 to 0.1.23, on Linux.

### From source

Install Blood 0.0.25 in `~/.blood/bin` or your `PATH`, and have a C compiler,
`make`, `perl` and `curl`. The first build needs the network. With clang 23 or
later `bc` is faster, because an older one cannot read the profile of the build.

```bash
git clone https://github.com/Walkercito/blood-core.git && cd blood-core
scripts/build.sh
```

`bc` is one file: copy it to a folder of your `PATH`.

## Commands

| Command | What it does |
|---|---|
| `bc` | Pick a terminal and attach, or start a new one |
| `bc run` | Run a program in a terminal; `--bg` does not wait |
| `bc ls`, `bc read` | List the terminals, read a screen and its history |
| `bc send`, `bc keys` | Send a text or press keys |
| `bc wait` | Wait until a program stops working or prints a text |
| `bc exec` | Run without a terminal: exact output and exit code |
| `bc machine`, `bc space` | Reach other machines |
| `bc import herdr`, `bc import hc` | Move the terminals of a running Herdr or herdr-core here |

`bc help` lists every command. `bc --skill` is the manual for an agent.

## Layout

```
main.blood   # picks the client, the core or the holder
core/        # serves clients, parses screens, keeps the records
holder/      # owns the terminals and their programs
client/      # command line and viewer
import/      # takes the terminals of Herdr and herdr-core over
shared/      # protocols, API records, framing
link/        # QUIC and TCP with TLS, in C behind Blood
space/       # signed log of members and rights
net/         # one node for each space
lab/         # program of the network proofs
scripts/     # build, checks and end-to-end scenarios
```

## Quality

```bash
scripts/check.sh   # format, lint, unit tests, scenarios
scripts/proof.sh   # network cases in namespaces, without root
```

A change is not done until `scripts/check.sh` passes. `dprint` 0.67.1 checks the
format.

## Configuration

`~/.config/blood-core/config.toml` has the settings; `bc help` lists them.

| Variable | What for |
|---|---|
| `BC_SESSION` | Selects a separate core |
| `BC_SOCKET` | Where the core listens |

## Exit codes

An error goes to stderr; with `--json` it is `{"error":{kind, message, hint}}`. The kind decides the code:

| Code | Kind | Meaning |
|---|---|---|
| 1 | any other | an error that has no number of its own |
| 2 | `usage` | a wrong command line |
| 3 | `not_found` | no such terminal, file or name |
| 4 | `machine_unknown` | no machine of that name |
| 5 | `unavailable` | no core, or it cannot do this now |
| 6 | `invalid_params` | a value that cannot be right |
| 7 | `needs_target` | a terminal must be named |
| 8 | `config` | `config.toml` is wrong |
| 9 | `blocked` | the program waits for an answer; nothing was typed |
| 10 | `status_mismatch` | the condition of `--if` does not hold; nothing was typed |
| 11 | `finished` | the program has ended |
| 124 | | a timeout of `run` or `exec` |
| 130 | `cancelled` | the person picked nothing |

`run` and `exec` otherwise end with the code of the program.

## Versions

Each commit on `main` has an annotated tag `v0.<phase>.<revision>`. A
[hook](.pre-commit-config.yaml) writes the version of the next tag in this page
and in `bc --version`.

## Security

- `see` in a space shows what is on the screens. `full` is the same as a shell
  as your user.
- The environment of a `run` is on no disk, because it can hold secrets.
- Linux only. IPv6, home routers and other processors than x86-64 are not
  tested yet.

## License

[Apache-2.0](LICENSE), with [NOTICE](NOTICE). `bc --licenses` prints them with
the licenses of all that `bc` contains.
