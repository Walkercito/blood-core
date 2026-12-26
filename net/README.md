# Spaces

Transport and trust between cores: who may reach a core over the network, and what they may do there. The folders `link/` (namespace `bc.quic`), `space/`, `net/` and `lab/` hold it. `core/spaces.blood` runs the nodes, and `core/rights.blood` asks for the rights. A core without a space opens no socket for it.

- `link/`: one UDP socket and its QUIC connections. `quic.c` calls ngtcp2 and OpenSSL, `link.blood` keeps the slots and limits, `relay.blood` carries sealed packets, `carrier.blood` and `tcp.c` carry them over TCP, `knocks.blood` shares out the places, `dir.c` checks and locks the directory, `names.c` looks up a host name and can block, `provider.c` lists the algorithms of OpenSSL that get into `bc`.
- `space/`: the signed log and what follows from it: members, rights, invites, and what the recovery key may do (`recover.blood`). It has no sockets.
- `net/`: one `Node` for each space. `home` makes, opens and saves it; `peers` holds the connections and their frames; `sync` keeps the logs level; `visit` finds the members, `known` remembers where they were; `standing` applies what the logs say; `acts` writes; `relay` and `proxy` are the ways through others; `rescue` is the recovery; `steps` gives each refusal its kind in the API of `bc` and its next step.
- `lab/`: a program for the proofs with real processes. It is not part of the package.
- `scripts/`: `proof.sh [CASE...]` (19 cases with real processes in namespaces: NAT, blocked UDP, proxy, two addresses, IPv6, full socket, floods, two whole cores that meet directly, through `bc relay` and through a proxy) and `measure.sh`. Each ends in about a minute. `native.sh` makes the libraries, and the others call it first.

## Libraries

OpenSSL 4.1.1 and ngtcp2 1.27.0 are linked statically. `scripts/native.sh` takes the official releases, checks them against the sha256 in the script, and builds only what is used. The first run needs the network, `curl`, `perl`, `make` and `cc`, and takes less than a minute. The next runs need no network. All files stay in `.blood/native`; the license texts are in `out/licenses` there. Without that folder the C code does not compile, so a build never takes the libraries of the system.

No update of the system reaches these copies. After a security release of one of the two, change its version and sha256 in the script and make a new release of `bc`. `link/provider.c` names what the link uses of OpenSSL, with names from inside the library: when a new version changes one, the build stops, or the first connection in `proof.sh` fails.

## Use

A core opens the spaces in `spaces/` of its state folder at start, once its holder has answered. The file `bind` there names the address of the socket; without it the space stays closed. One `Node` serves each space, in the loop of the core:

1. Poll `node.link.fd()` for reading, and for nothing else.
2. When it is readable, call `node.link.readable(now)`.
3. Call `node.step(now, wall)` and handle the `News`.
4. Sleep until `node.deadline(now)`.

`now` is monotonic, `wall` is the time of day; both are in nanoseconds.

- `Node.found`, `join`, `open` and `serve` make a node: a new space, a space from an invite, a known directory, a relay. `found` takes the public half of the recovery key; the caller makes the key with `Seed.new`.
- `invite`, `cancel`, `card`, `link_with`, `act` and `leave` change the space.
- `reach(key)` gives the connection to a member, or starts to call it. The answer comes as `News.Up` or `News.Unreachable`.
- `start(id)` opens a line to a connected member. `News.Line` tells which line can be read or written; `link.send`, `recv`, `finish` and `drop` move the bytes.
- `caller(id)` says who is on a connection and with which level. `bc.space.may(needed, caller, clock)` allows or refuses one call; `needed` comes from the table of calls of the core, and `None` means that no other machine may make this call.
- `history` lists the entries. `preview` gives a `Plan` and writes nothing. The client shows it and calls `plan.sign(secret)`; `recover(plan, signature, now)` does this plan or refuses with `space_changed`. The node never sees the secret.
- `Proxy.read(env)` and `set_proxy` give the node the HTTP proxy of the environment.
- `Refusal` has a stable `code` and a text. `step_after(code)` gives the kind of the error in `bc` and what to do next. It gives `None` for a word that a peer sent.

Rules for the owner:

- Ask `may` for each call, and again right before text is typed into a terminal: the state of the terminal can change in between.
- Give the recovery key to a person before you call `found`, and do not store it. The node cannot tell whether anybody has it. Before `recover`, show `Plan.change`: who comes back, who goes, and which links and rights change. After `News.Recovered`, show the same list.
- Keep the node open after `News.Out`: a recovery can still bring this core back.
- When `is_clock_behind(wall)` is true, the clock was once far in the future and expired rights stay ended. To correct it, stop the core and remove the file `seen`.
- Text of a remote can hold characters that nobody sees or that turn the line around. Remove them before you show it.
- Show `View.synced` for each space: the last time that this core was level with another member.
- Keep `trouble` visible: the disk refused a save and the core tries again.
- The names of relays with a host name come from `relay_names`; look them up outside the loop and give the result to `resolve`. `core/lookups.blood` does it in a program of its own.

## Decisions

**QUIC from ngtcp2 and OpenSSL.** Remote bytes reach only code that many others use and test. The C part started as a reduced copy of Blood's `pkg/quic` (`link/LICENSE.blood-quic`).

**Raw Ed25519 keys (RFC 7250), no certificates.** Any other certificate type and any other key type is refused before other work, in both directions, so no stranger can reach an X.509 parser. The key exchange is X25519MLKEM768 only. There is no early data and no switch that skips the check.

**One key, one socket and one directory for each space.** With one socket for all spaces, a client must name the space in clear text and an observer can link the cores of a person. The port is chosen once, stays the same after a restart and can be set, because people open it in a firewall. A member of a linked space calls the socket of the target space with the key of its own space.

**A log of signed entries, not a server.** Each entry names its predecessors by hash, and each core checks the log from the first entry. The result does not depend on the order of arrival.

**Both removals count.** When two admins remove each other at the same time, both are out. If the older one won, a stolen first key could never be removed.

**The rest that a removed admin wrote at the same time is void**, and so is what depends only on it. Otherwise a removed admin could date an entry back and let in a new key. Entries in the past of the removal stay. Only the recovery key can bring a revoked key back.

**A void entry can narrow a right and never widen one.** The smaller of the void value and the one before counts, until a valid later entry sets it. A removed admin can thus still narrow with entries dated back. That is weaker than the removals that it could write anyway, and one new entry corrects it. A name in a void entry does not count.

**An admin can destroy a space.** An admin can remove everybody or fill the log. No rule can stop this without also protecting a thief. Keep admins few. The answer is the recovery key.

**The recovery key takes a space back.** It is a second Ed25519 key, made by the client. The first entry of the log holds its public half; the private half never reaches a core and is never on disk, in a log or in an error. The client makes the bytes that it signs from the plan that it showed, so a core cannot get a signature for another plan. It can still lie about what the plan changes, because the client does not have the log. It signs one kind of entry: `Recover { round, out }`. The space is then the state at its parents, without the keys in `out`. All other entries that do not have it in their past are void, removals too, and are dropped. So it undoes later destruction and a seal, and it empties the log.

- *Whoever has this key can rewind the space and bring removed members back.* Keep it away from every core of the space: on paper or in a password manager, not in a file. It gives no access by itself, but a thief can bring back a removed admin whose key they also hold.
- *A lost key cannot be replaced.* A replacement signed by admins would give a stolen admin key the recovery too. Without the key, the answer to a destroyed space is a new space.
- The higher round wins. In one round the hash of the entry decides, the same on each core. An old `Recover` thus changes nothing.
- A core replaces its log only when the whole past of the `Recover` is there and valid. Until then the old log counts and other peers are asked. A waiting copy is named by its `Recover` and all peers fill the same one, so nobody can hold it up. Only the recovery key can start one; there are at most 4, and one without news for 60 s goes.
- It arrives from anybody, also at a core that thinks that it is out, and also over a linked space.
- *A linked core holds only 1024 entries and 256 removals.* If a recovery keeps more, the linked core cannot take it, and its old log may still name members that the recovery left out. So nobody from that space has access there, also after a restart, until a recovery that fits arrives. The owner of the linked core gets `News.Outgrown` with `recovery_too_long`, again at each start. `Plan.too_long` warns before you sign: recover from an older point, or make a new space and link that one.
- Removals after the base are dropped too. Look at the list before you sign. Invites that were spent stay spent.
- A member that is in `out` hears of it only when it calls again.

**A card and a link name the round and the heads of the log.** The first copy of a linked log must have a higher round, or the same round and these heads. So nobody can show a new link an old log.

**A log over its limit is sealed and grants nothing.** The limits are 2048 entries and 512 removals, with separate room so that a full log can still remove a member. Only entries whose author was an admin in the past of the entry count, so a stranger or a plain member cannot seal a space. Cores that hold different parts come to the same result when they merge. The error is `space_sealed` and names the next step.

**A removal can be hidden for a time.** A member that talks only to a core that has not heard of its removal still gets in there, and a member can lie about what it has. No signature can show this. A peer that names entries and does not give them is cut off, a core never forgets an entry, and every connection carries new entries. Two things help: the time of the last sync, and an expiry for members that need access only for a time.

**Expiry uses the clock of the computer.** A clock that jumps back while a core runs does not bring a member back; the core also keeps the highest time on disk. Give more time before the expiry ends: after it, the member can still fetch the log and nothing else. The expiry of an admin that another admin writes at the same time ends the access, not the entries.

**An invite is one string with 128 random bits, for one use, for 10 minutes.** The secret goes through the TLS session after the new core checked the key of the inviter. The inviter keeps only a hash, compares in constant time and spends the invite on disk before it answers, so a crash cannot make it usable twice. Only the key that took it may ask again. Whoever holds the string can use it first; the inviter reports the name and key that joined. Errors never repeat the text.

**One wrong invite for each connection.** The limits on guests and handshakes do the rest. There is no lock after many wrong tries, because a stranger could use it to stop real invites, and 128 bits need none.

**Rights are the smaller of two wishes.** Each member has a level that it gets and a level that it gives: none, see, talk, full. A link adds its own. One pure function decides, and a call for which nobody named a level is refused. `talk` sends text only to a terminal where an agent runs, without `force` and not onward to a third core.

**Links are not transitive and need both sides.** Members of linked spaces see the log of each other: names, public keys, relays and members. After an unlink the log stays on disk, is hidden and grants nothing.

**A stranger proves its membership on a copy.** What it brings enters the log only if it makes the stranger a member.

**A relay serves only the space that its operator named.** It has its own key, cannot write to the log and sees no content. It does see names, public keys, addresses, times and sizes, and it holds the logs of the linked spaces too. A new relay can be shown an old log until an honest member arrives. Whoever is out here gets no way through the relay, by a linked space neither. Without a relay, one side must be reachable.

**A direct path is tried first, then a relay, then the relay is left.** Over a relay the two cores exchange the addresses at which they are seen and send packets to each other at the same time. A NAT that picks a new port for each target stays on the relay. The connection survives the change.

**Without UDP, the same sealed packets go over one TCP connection to the relay.** A core tries this after 1.5 s without an answer, also through the HTTP proxy of `HTTPS_PROXY` (with `NO_PROXY`, user and password; no text repeats them; write a `/` in a password as `%2F`). It asks for UDP again every 30 s and then leaves TCP. A queue over 64 KiB drops packets, as a network does, and QUIC sends less. The relay listens on TCP at the port of its UDP socket; 443 works. A proxy with an `https://` address is refused, because there is no CA to check it before it gets the password. The proxy is never asked for an address of its own computer (`localhost`, `127.0.0.0/8`, `::1`, `0.0.0.0`, their other spellings) or for a name that is no plain DNS name.

**That TCP connection is real TLS 1.3, checked against the key of the relay.** Many firewalls look for TLS on port 443 and drop other protocols, and imitating TLS is easier to detect than using it. It adds no trust: the keys of the cores are checked by QUIC inside. It does not pass a firewall that breaks TLS open with its own CA.

**One rule shares out the places for strangers.** Handshakes and guests use the same function: strangers get half, all relays together a quarter, and the rest is only for addresses where a member of the own space proved its key. That list has 512 places, 4 for each member, and is on disk. Only a finished connection of a member writes to it. After the handshake the key is known, and then the space counts: linked spaces get 32 connections each and 384 together, so 128 stay for the own one.

**Packets are answered from the address that they came to.** A computer with many addresses or with IPv4 and IPv6 needs no setting. Several addresses of one member are called 250 ms apart, so a dead IPv6 route costs no long wait.

**The directory must be private.** A core refuses a link, another owner, or write access for others, for the directory and its files, and holds a lock on it while it runs. The directories above it are not checked.

## Limits

| What | Limit |
| --- | --- |
| Connections for each socket | 512; 384 of linked spaces, 32 of one; 16 of strangers, for 15 s each |
| Handshakes | 64 places, each for at least 1 s: 32 for strangers, 16 for relays; 4 for one IPv4 address or IPv6 /64 |
| Connections with one key | 4 |
| Buffers of a connection | 256 KiB each way for each stream, made on first use; 64 streams; at most 1 MiB received and not read (64 KiB for a stranger) |
| Members, links, relays | 256, 32, 8; 4 relays of a linked space are used |
| Log | 2048 entries and 512 removals; 1024 and 256 for a linked space |
| Work in one step | 48 signatures, 16 frames of each peer, one linked log from the disk |
| Strangers that prove their membership | 4 at a time |
| TCP connection to a relay | 64 KiB waiting; 15 s to finish; at most 4 in one search |
| Relay | 64 MiB/s for each client (`--rate`), at most 0.1 s ahead of it; 32 open ways for each client |

- During a flood from real addresses, a member at an address where nobody saw it, or of a linked space, competes with the strangers. An attacker behind the same address as a member can use the 4 places of this address.
- Somebody with the key of a removed admin and 4 addresses can hold the places for proofs, so a member that no other member has announced must wait.
- A core behind a NAT that began on TCP learns its public UDP address only at the next connection to the relay. If the other side is behind a NAT too, the two stay on the relay until then.
- A member can make a core send packets to 8 public addresses that it names, at a limited rate. Addresses for groups and of the own computer are ignored.
- An admin of a linked space sees from which resolver this core looks up the names of its relays.
- An admin of a linked space also chooses names and ports that this core asks its HTTP proxy to connect to. Private addresses such as `10.0.0.1` are allowed, because a relay can be there, and a DNS name can lead to an address of the proxy itself. The bytes that follow are TLS. Whoever runs the proxy must limit where it connects to.
- A core that links a space only after its log grew over the limit of linked spaces hears `log_too_old` from its members, without a word about the length.
- The log of the own space goes to whoever holds a card of the linked space, because giving the card is the consent. Addresses go only to a peer that is in.
- A log that is full by honest use is emptied only by a `Recover`.
- The own log file is signed by the key of the core, so loading does not check each entry again.
