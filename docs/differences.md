# Differences from herdr-core

`bc` follows the behavior of herdr-core (`hc`): methods, fields, kinds of errors and exit codes. This list has the places where it differs on purpose. A name like `keep::x` is a test of herdr-core that fails only because of that difference.

## Terminals

| `bc` | `hc` | Why |
| --- | --- | --- |
| A line for the shell runs with `/bin/sh` | `sh`, found in the `PATH` of the program | A `PATH` cannot choose another shell. `remote::a_shell_or_a_shell_line…` |
| `kill` of a terminal with `--keep --rm` answers with the record of its end | Fails, because the terminal is already removed | The caller learns how it ended. `keep::failed_shell_restart_stays_live_and_retries` |
| `kill` answers only with an end that is true: when the holder does not answer in 5 s, it fails with `unavailable` (exit code 5), and the saved kill goes on, also for a program that has not started yet | After 3 s it answers with the record, still `live`, and exit code 0; a program that has not started yet counts as `killed` at once | A script does not take a program that runs for one that is gone. `keep::pending_programs_refuse_input…` |
| `run` refuses `die_with_parent` | Takes it and ignores it | Nobody believes that it does something |
| After a kill, `unsaved` says that the disk refused the record | Not told | A restart could bring the terminal back |
| A `run` that the disk refuses to record starts nothing | The program runs, and the error says that it may have | A repeated `run` does not start a second program. `persistence::failed_registry_and_stderr_writes…` |
| Nothing that a program prints after the exit of the first program of its terminal is kept | The next core shows it, the running one does not | The terminal closes at the exit, so both cores show the same. `holder_output::a_descendant_with_the_pty_open…` |
| The values of a `run` are on no disk. A kept shell that starts after a crash or a stop has only the environment of the new core | They are saved and given to it again | They are often secrets. `keep::recovery_saves_only_client_overrides…` |
| The environment goes from the old core to the next one directly at a restart. After a crash or a start that failed, it comes from whoever starts the core. A value that is not text is left out, with a line in `core.log` | A private file holds it for three minutes | No file with secrets that a crash can leave. `environment::a_failed_or_competing_start…`, `environment::invalid_or_stale_snapshots…` |
| A state folder that others may open is closed to them (0700) at the next command. Until then no program is resumed | It stays as it is, and no program is resumed | The records are private, and resuming goes on working. `resume::a_shared_state_directory…` |
| When the line between core and holder breaks twice within a second, the core gives the holder up: it ends it with its programs if the line closed, and ends itself if the data was wrong. In the second case the programs live on for the next core | The core tries again every five seconds | A core without its holder can show and start nothing. `reconnect::explicit_stop…` |

## Messages and waits

| `bc` | `hc` | Why |
| --- | --- | --- |
| A parent that did not turn on bracketed paste gets the note about the end of a child without its last lines | With the last lines | Such a program takes each line as an input of its own. The note names the command that reads them. `m6::a_plain_programs_end_is_a_note…` |
| A call to another machine that may have happened there ends as `lost`, with the command to look first | `unavailable` | A caller that repeats on `unavailable` would start or send twice. `remote::a_frozen_machine_never_freezes_hc`, `remote::remote_sends_outlive_a_draft…` |
| `ended` is `false` when a message ends a wait for `any` child and the children still work | `true` for children here, `false` for those on other machines | One meaning everywhere |
| `events --on M` follows one machine alone, with the right that `ls` needs there; `--terminal t3` is then the one on `M` | No `--on` | The core follows its machines already, and a reader wants less than all |
| `read`, `get` and other calls that only look end after about 5 s when the bc of a member hangs, with what is wrong; the line stays | They wait for the timeout of the machine | A caller that looks can do something else. Calls that change something or carry data keep the longer limit |
| A wait for `all` children that times out lists the finished ones too, also those that ended before it began and are not removed | Only the others | It says more |
| A `wait` goes on over `server restart`, on both sides of a line, and misses no text that came meanwhile. After a crash a wait for a text ends with `lost` | It ends with the core | A wait changes nothing, so it can be asked again |

## Machines

| `bc` | `hc` | Why |
| --- | --- | --- |
| A machine that calls and is also added here becomes one machine only with a proof: a random value that this core gave it on its own line | The id of the core is enough | An id is not secret, so another machine could claim it and get the rights of the caller. `remote::peers::mutual_peer_names…` also writes a private file |
| Spaces, and a core can be in several. An ssh machine and a member keep their own names (`mac`, `mac.home`) | One network with a hosted login | See [spaces.md](spaces.md). `bc` has no hosted login |
| An invite makes no admin: `space rights NAME --admin on` does it after the join. It is good for ten minutes, or for `--ttl` if that is shorter: `--ttl` is the life of the membership. It gives `see` in both directions if nothing else is asked for. It has no QR code and no `--hidden` | It makes an admin unless something limits it, and everything is open in both directions | Whoever finds an invite cannot take the space. `network::invite_hidden_decoupled…` |
| The URL of an own relay has its key, and the relay serves the space it was started for | The relay is claimed with a token | Nobody can claim it first. `network::self_hosted_…` |
| A machine that was put out and meets only a relay shows `offline` and `key revoked` | `removed`, from the cloud | It does not believe one other party about that. `network::offline_worker_learns_signed_revocation_from_cloud` |
| `machine.add` of the API answers at once and dials in the background; `machine.connect` tells the outcome. The command `machine add` waits, and leaves nothing in the list after a failure or Ctrl-C, as `hc` does: it adds with `tentative` | The method waits too | A caller is not held while `ssh` works, and a program can keep a machine that is off now |
| `machine add`, `connect`, `login` and `update` print the record of the machine on a terminal too | A sentence on a terminal | One form for persons and programs. `machines::a_box_that_asks_for_a_code…`, `machines::a_box_without_hc_gets_this_one…` |
| The target of a machine stays as the person wrote it | Written again as `ssh://…` | It is what `ssh` gets. `machines::interactive_add…` |
| A machine without `bc` is `bc_missing` | `hc_missing` | The name of the program. `machines::a_machine_reached_through_any_command…` |

## Commands and the API

| `bc` | `hc` | Why |
| --- | --- | --- |
| An error is JSON when stderr is not a terminal, or with `--json` | When stdout is not a terminal, or with `--json` | With `bc … > file`, a person still reads the error as text |
| `update` needs `--from` | Looks for a release | `install.sh` gets the newest release, and `bc` itself never asks the network for one. `distribution`, `update::an_up_to_date_binary…` |
| `update` without a running core starts none, and `pid` is null | Starts one | Nothing needs it before the next command |
| `forward` to a port that is taken, and a stream beyond the limit (16 programs without a terminal on a machine, 32 streams on a line), end with exit code 5 (`unavailable`) | 1 | The code says that a later try can work. `network::streams::streams_share_a_live_terminal_line` |
| `connect --session S` goes to S, whatever `BC_SOCKET` says | `HC_SOCKET` wins | What a person types counts more than what the shell has set |
| A line of more than 16 MiB to `connect` is `invalid_request`, and the connection ends | `parse_error` | The core does not read it, so it cannot say what is wrong inside |
| `run` refuses a setting below zero and names the file; other commands go on with the defaults | It counts as 0 | A slip of the finger does not turn a limit off |
| `import herdr` and `import hc` move the terminals of the app Herdr and of `hc` here while their programs go on. `terminal.reserve` and `terminal.adopt` serve them | No such command | Who comes from one of them does not have to restart the agents |
| `schema` answers without a core and starts none | Asks the core | Nothing in it depends on the core |
| Linux only | Also macOS and Windows | Out of the scope of `bc` for now. Six `machines::…windows…` and `…powershell…` tests, and `macos_distribution` |
| The start as a service is off (`service = true` turns it on) | On | It was not measured on a real systemd |
| The words of some messages | | Same kind and exit code, and the text says the same or more. Both `login_environment` tests about a profile that prints too much or never ends |

`bc schema` shows all methods and parameters. What it has beyond `hc` adds to a call and changes none: for example `run --output`, `task` in the record, `whole` in a wait, `records` in the events, and the `hint` and `kind` of a machine that is not connected.
