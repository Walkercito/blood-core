<div align="center">

<img src="docs/images/icon.svg" alt="blood-core icon" width="128">

# blood-core

`bc` keeps terminals alive behind a small API.

Programs and coding agents go on when the command that started them, the
connection or the core ends. A rewrite of
[herdr-core](https://github.com/herdrdev/herdr-core) in
[Blood](https://github.com/anomalyco/blood).

[![Version](https://img.shields.io/badge/version-v0.1.1-0f6b5f)](https://github.com/Walkercito/blood-core/tags)
[![CI](https://github.com/Walkercito/blood-core/actions/workflows/ci.yml/badge.svg)](https://github.com/Walkercito/blood-core/actions/workflows/ci.yml)
[![Tests](https://img.shields.io/badge/tests-436%20unit%20%2B%20455%20scenarios-2ea44f)](scripts/check.sh)
[![Blood 0.0.22](https://img.shields.io/badge/blood-0.0.22-8b1e1e)](https://github.com/anomalyco/blood/releases/tag/v0.0.22)
[![Linux and macOS](https://img.shields.io/badge/platform-linux%20%7C%20macos-555555)](docs/differences.md)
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

On Linux (x86_64 or arm64, glibc 2.35 or later) or macOS (Apple silicon, 15 or
later):

```bash
curl -fsSL https://raw.githubusercontent.com/Walkercito/blood-core/main/install.sh | sh
bc run --bg --name build make -j8
bc wait build
bc read build
```

The script checks the SHA-256 of the release and puts `bc` in `~/.local/bin`. Run
it again to update: the terminals go on. On Windows, use it inside WSL: there is
no build for Windows itself.

### From source

Install Blood 0.0.22 in `~/.blood/bin` or your `PATH`, and have a C compiler,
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

`bc help` lists every command. `bc --skill` is the manual for an agent.

## Layout

```
main.blood   # picks the client, the core or the holder
core/        # serves clients, parses screens, keeps the records
holder/      # owns the terminals and their programs
client/      # command line and viewer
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
- IPv6 and home routers are not tested yet.
- macOS does not show the environment of its own programs. When one of them
  starts its own session, `kill` does not find it.

## License

[Apache-2.0](LICENSE), with [NOTICE](NOTICE). `bc --licenses` prints them with
the licenses of all that `bc` contains.
