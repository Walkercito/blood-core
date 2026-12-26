# Spaces

A space is a set of machines whose cores reach each other without ssh. Each machine has its own key. The members share a signed log that says who is in the space and what each one may do. There is no server in the middle; a relay only passes on encrypted packets.

```
bc space new home --recovery-out ~/home.key      # on the first machine
bc space invite --gets talk --gives see          # prints an invite for one machine, good for ten minutes
bc space join -                                  # on the other machine: the invite comes from the input
bc ls --on box
```

`join -` takes the string alone or the whole answer of `invite`, so with a shell on both machines one line is enough: `bc space invite --gets talk --gives see | ssh box bc space join -`.

## Rights

Each member has two levels: `--gets` is what it may do on the others, `--gives` is what the others may do on it. The lower one of the two sides counts. At least one of the two is not `none`.

| Level | It may |
| --- | --- |
| `none` | nothing |
| `see` | list and read terminals, wait for them |
| `talk` | also send a message to an agent, without `--force` |
| `full` | everything, **the same as a shell as this user** |

- `see` shows the command line and the folder of every terminal, and all that is on its screen. Do not put secrets there.
- A full-screen program is scrolled with the wheel to read its history. That is input, so only `full` gets the history; the others get the screen.
- `talk` trusts the program in the terminal, not only `bc`. An agent does what a message asks if it agrees. An agent can also end between the last check and the text. A program that shows a file and also reads commands can pass for an agent when the file holds a status. For a stranger use `see`.
- These are never an agent for `talk`, whatever they report: a shell, an interpreter without a script, a database client, a debugger, and what passes text on to somewhere else (`ssh`, `tmux`, `sudo`, `docker`).
- An agent that a person starts in a shell counts from its first status after `bc` has seen it there, which can take half a second.
- After `A; B` in one shell line, `B` gets no message of a `talk` member until its status changes, when it reports the same status as `A`.
- Keys, an interrupt, `--force`, `run`, `exec`, `stream`, `forward`, `file` and an attached viewer that types need `full`.
- When a right is taken, what the member runs with `exec`, `stream` or `forward` ends and nothing more is typed. A `file` call that has not begun to change its file changes nothing; one that has goes on to its end. A terminal that it started goes on, and `keep` or a resume of its program can start it again. Look at `bc ls`.
- Nobody goes through one machine to a third one with the rights of the first.

## Take rights away

- `bc space rights NAME --gets see`: a lower level, for all members.
- `bc space revoke NAME`: it is out of the space, for all members.
- `bc machine block NAME`: only this machine cuts it off. The others do not learn of it.
- `bc space leave`: this machine goes. An admin that answers must confirm it, so a machine that never meets an admin again cannot leave cleanly; `bc machine block` stops the traffic at once.
- `bc machine rm NAME` only removes the name of a member that is gone. It refuses one that is still in the space, because the name would come back; use `revoke` or `leave`.

A machine that was put out shows `offline` and `key revoked`, not `removed`: it does not believe one other machine, or a relay, about that. After a recovery, a machine that was put out learns it only when it meets a member again.

## Streams and ports

`bc stream box pg_dump app > app.sql` runs a program there with its input and output here. `bc forward box 8080:80` makes port 80 of `box` reachable on `127.0.0.1:8080` here, until you stop it.

- Both need `full`.
- `forward` reaches only `127.0.0.1` of that machine. It cannot go on to a third one. Every user of this computer can connect to the port here.
- One line carries 32 streams at once, and each connection through `forward` is one. The next one is refused.
- A stream does not go over to the next line. When the line breaks it ends with `lost`, and the program there ends.

## Relays

Members find a direct way, also through most routers. Where none exists, a relay passes their packets on. It cannot read them, and it cannot change the space, but it sees who talks to whom, when and how much. A path through a relay is left as soon as a direct one works.

1. Take a computer that all members can reach, and open one port on it for UDP and for TCP. Port 443 passes most firewalls.
2. Run `bc relay --space ID --at relay.example.org:443` there. `ID` is the `network_id` of `bc space ls --json`. It prints one line of JSON with its URL and runs until you stop it. It is no member and needs no `bc` server.
3. Give the URL to an admin of the space, who runs `bc space relay add URL`.

- The key of the relay is in its folder, `~/.local/state/blood-core-relay/…` or `--dir`. Keep that folder: with a new key the URL is another one.
- A core looks up the name of a relay again every five minutes until it has a connection, and after a failure each minute.
- Without UDP a core reaches the relay over TCP, also through the proxy of `HTTPS_PROXY`. A core takes that variable from the login shell, or from the shell that ran `bc server start`. A value that cannot be used is named in `core.log`, without the value.
- A relay passes on at most 64 MiB each second for each client. `--rate N` sets another number, for example when you pay for traffic; `--rate 0` takes the limit away. A stream through it is slower than a direct one. A client that reaches this limit also waits longer for its keys.
- A relay at `127.0.0.1` or `localhost` is not used: another member could name a program of your own computer that way. `bc space relay add` refuses such an address. A name that turns out to mean your own computer is named in `core.log`.

## The recovery key

`bc space new` shows it once in a terminal, or writes it to a new file with mode 0600. No core keeps it. With it a person can undo what a stolen admin did: `bc space recover --key-file F` shows the plan and changes nothing; the same command with `--yes PLAN` does it. A lost key cannot be replaced: make a new space.

## Limits

- 256 members in all spaces of one core. Machines that you add with ssh have their own 256.
- One member may wait for 64 answers at once here, 16 of them for a text in the output of at most 4 KiB, and hold 4 event streams. It may have 32 parts of messages queued for one terminal. A longer text is refused, and one request more gets `busy`. The limits are for each member: many members together can use more.
- Of the 16 files that can be on their way to a core, and of the 16 programs that can run there without a terminal, one member can have 8 and all members together 12. A file that finds no place waits for up to two minutes.
- Every member keeps a line to every member that it can reach: about 52 KiB each.
- When a line breaks, a call that only reads is asked once more over the next line. A `bc wait` goes on, also with `--output`: the other machine keeps looking for the text for ten minutes, also when the line that broke is further back in a chain. It also goes on when either core starts again with `server restart`; after a crash of the other core a wait for a text ends with `lost`. A call that changes something is never repeated: it ends with `lost`, or with `unavailable` when nothing was sent.
- A file of up to 64 KB goes to another machine in one call, a larger one in pieces. On a line below about 1 Mbit/s the first such file holds up other calls, for seconds or more. Below about 23 kbit/s it takes longer than `machine_timeout` (30 s) and ends with `lost`: look whether it is there, then send it again. After that this core sends files over that line in pieces.
- `server restart` or `server stop` that a member asks for can lose its answer, because the core that answers ends.
- OpenSSL and ngtcp2 are inside `bc`. A security fix of them needs a new `bc`.
