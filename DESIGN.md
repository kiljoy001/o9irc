# Views and actors

The GUI will be a client of the application's 9P view. It reads presentation
data and writes commands as files. The network subsystem owns IRC parsing and
socket I/O; its actor owns the connection state and published view. The GUI can
restart without reconnecting the network actor.

The current vertical slice has two actors:

- `IrcNetwork` owns the IRC connection state and a slot-named `FileTree`
  (`o9irc.network.network0` through `o9irc.network.network7`). It handles
  incoming lines and command requests.
- `IrcSupervise` owns dial, registration, the read loop, the ping watchdog,
  and teardown. It runs until its network is removed; `connect`,
  `disconnect`, and `reconnect` are flags it observes between attempts.
- `IrcViews` is the `ViewController`. It mounts the network tree into the
  application view and handles writes to the live input file.

The app posts one `/srv/ircfs` 9P service. The actors compose their trees
inside that service. No internal actor opens a separate listener.

A failed dial or a dropped socket moves the service to `reconnecting` and
schedules a new attempt with exponential backoff from one second to one
minute plus jitter. `o9ircmaxattempts` caps consecutive failures; zero means
unlimited. Reaching `001` clears the attempt count and rejoins channels whose
`joined` flag is still set. A watchdog sends `PING` after 60 seconds of
silence and closes the socket after 120 seconds without any server line. The
supervisor owns exactly one socket at a time and closes it before a redial.

```text
/srv/ircfs
  /view/network       write: add | remove | rename | select
  /view/networks.list read: id<TAB>name<TAB>address<TAB>status
  /view/selected      read/write: selected network id
  /view/networks/<id>/         added networks; same layout as default
  /view/networks/default/
    status    read: disconnected | connecting | connected | reconnecting | closed
    lasterror read: the most recent connection failure
    nextattempt read: Unix time of the next dial, or 0
    profile   read: host<TAB>port<TAB>nick<TAB>channel<TAB>full name
    events    read: recent raw IRC lines as seq<TAB>line, oldest first
    statuslog read: recent server replies and events as seq<TAB>line, oldest first
    eventseq  read: base<TAB>next for the events stream
    statusseq read: base<TAB>next for the statuslog stream
    conversations read: key<TAB>display name, one conversation per line
    knownusers read: nick<TAB>user<TAB>host<TAB>account<TAB>away, one per line
    queue     read: number of outbound frames waiting for the pacer
    channels/<casefolded-target-hex>/
      name, kind, topic, topicsetter, nicks, modes, transcript,
      historypath, historystatus
    users/<casefolded-target-hex>/
      name, kind, topic, topicsetter, nicks, modes, transcript,
      user, host, account, away, historypath, historystatus
    channel   read: selected channel
    topic, topicsetter, nicks, modes, transcript, historypath, historystatus
              legacy selected-channel aliases
    input     write: one command per write
    connect, disconnect write: control this network
```

The service keeps eight internal network slots (`network0` through
`network7`). `lookup(name)` resolves an object by the name of the `main`
variable that created it, and the supervisors look their network up with that
literal name, so the object names stay fixed even when public ids change (see
LANGUAGE.md's `lookup` entry and TUTORIAL.md section 7). `network0` is always
the network with id `default`; it is permanent and never removable. The other
slots are attached to ids on demand.

Public network ids are stable host slugs (`libera`, `oftc`,
`192-168-1-182`, `localhost`). They are what appears under
`/view/networks/<id>/` and on disk. `networks.list` and `selected` are live
files, so clients see adds, removes, and selection changes without remounting.
A client that has walked into a removed `networks/<id>` gets a clean error on
the next walk or listing; a fid it already opened on a mounted file keeps
reading. Re-adding a removed id works and gets the next unused internal slot;
retired slots are not reused until the service restarts.

Storage lives under the history directory `R` (`$home/lib/o9irc`, or the
command-line history directory): `R/networks.index` maps id to display name,
`R/networks/default/` holds the primary network, and each added network gets
`R/networks/<id>/` with its `connection` profile, `autoconnect` flag, and
`.o9h` / `.o9i` history files. On the first start after the upgrade,
`R/connection` and every top-level `.o9h` / `.o9i` file in `R` are copied into
`R/networks/default/`; nothing is moved or deleted. An interrupted copy is
retried on the next start. Removing a network keeps
its directory so the same id finds its history if it is added again.

`nicks` is rendered from the live member set, with membership prefixes
attached (`@alice`, `+bob`, `@+carol`). JOIN, PART, QUIT, KICK, NICK, and
channel MODE updates rewrite it without requiring a rejoin. `modes` contains
the current channel mode letters, for example `+nt`. The internal member list
keeps the prefix set separate from the nick so mode changes and nick renames
do not rewrite the whole list. `topicsetter` records the last setter seen in
`TOPIC` or `333`. System events are also written to `transcript` as
`* alice joined` style lines; raw protocol lines remain in `events` and
`statuslog`. `knownusers` is updated from every `nick!user@host` prefix,
WHOIS replies, `AWAY`, `ACCOUNT`, and `CHGHOST`; existing query conversations
also expose the matching `user`, `host`, `account`, and `away` files.

`input` accepts `join`, `part`, `msg`, `notice`, `me`, `topic`, `mode`,
`kick`, `whois`, `away`, `invite`, `nick`, `say`, and `quit`. It also accepts
`profile<TAB>...` to save connection settings and `connect<TAB>...` to save
them and dial the server. User-visible commands are appended to an outbound
queue drained by a token-bucket pacer (`o9ircratelimit` lines per second,
default 2, and `o9ircrateburst`, default 5); `queue` shows the current depth.
PONG and registration bypass the queue. The profile is a private file in the
user's history
directory. The GUI opens Connection setup on a disconnected service and writes
these commands through the same 9P input file. A failed command
returns a write error. The `events` and `statuslog` files each keep at most
32 KiB and are bounded snapshots, so a slow client can fall behind. Every line
in both files starts with a stable per-network sequence number
(`seq<TAB>line`), and `eventseq`/`statusseq` publish `base<TAB>next`: `base`
is the oldest retained seq and `next` is the highest seq handed out. A client
polls the small sequence file, keeps its last seq as a cursor, and reads a new
line only when `next` moves. When `base` is greater than `cursor + 1`, the
snapshot evicted lines the client has not seen; that is the explicit gap
signal, and the client reloads the transcript. `next` also advances when a
transcript line is stored, so one event cursor covers sends and system
notices that produce no raw IRC line. The two streams have independent
counters because they have different contents and evict independently; a
shared counter would make each file non-contiguous and gap detection
ambiguous. The service persists both high-water marks in
`<network>/event.seq` in reservation blocks, so a restart skips the unused
tail of the last block instead of reusing an id. The network actor saves the
transcript for each conversation as a zlib snapshot under the user's history
directory and reloads it from a private index when the service starts. Its
limit applies to compressed bytes. Older complete lines are evicted when the
limit is reached. Outgoing message bodies are split into multiple frames at
UTF-8 boundaries when they exceed the 512-byte IRC limit. The conversation
count defaults to 256 and is read once from `o9ircmaxconversations`.
The GUI reads `networks.list` and follows `selected`. At start the selected
id must be listed; otherwise the first row is used, and `default` is only the
fallback when the list is unreadable. The GUI rebinds its base path to
`networks/<id>` when the selection changes. The left tree has one root row per
network (display name and status) with that network's channels and `@nick`
queries indented below; selection is `(network id, conversation key)`.
Scroll positions are kept per `(network id, key)` and per network status view.
The network menu offers add, edit, connect, disconnect, remove, next network,
and cancel. Add opens an empty setup form; edit prefills from the selected
network's profile. The status line shows the active network name. Selection
and scroll positions are local to each GUI, while the IRC data and commands
stay in 9P. The GUI polls `eventseq` and `statusseq` and rereads a bounded
snapshot only when its cursor moved; when the base advanced past the cursor,
it reloads the transcript rather than showing a silently truncated view.

The 9P boundary is the contract: a terminal renderer, Rio GUI, or remote
client can all consume the same views. UI event handlers only write to view
files (`input`, `network`, or a network's `connect`/`disconnect`); they do not
call `NetDialRaw` or parse IRC protocol lines.

The first Rio GUI in `gui.o9` follows mIRC's classic arrangement: a per-network
tree on the left, topic and conversation in the center, nick list on the
right, and one input line along the bottom. The arrangement is based on
[mIRC's own interface image](https://www.mirc.com/about.html) and a
[full channel screenshot](https://winfuture.de/news,57155.html). The GUI uses
o9c's libdraw functions and reads only the 9P view described above.
It opens the existing `input` file through `uiio.o9`, because command writes
must not attempt to create a new file on the live 9P tree.
The toolbar and mouse button 3 open a native libdraw menu. Menu choices either
change the GUI's local view selection or write to the view (`input`, `network`,
or a network's `connect`/`disconnect`). The mouse wheel, PgUp/PgDn, and
Home/End scroll the selected view at its per-network position.

## Blocking I/O

Since o9c 0.3.1 every actor and spawned function runs as a libthread thread of
one proc, so a blocking system call stops the whole service. Reads
(`IrcReader*` in `protocol.o9`, one reader with its own I/O proc per connection,
owned by the pump, plus the terminal reader in `irc.o9`), plain dials (`iodial`
in `IrcDialRaw` and the TCP part of `IrcDialTLSRaw`), and sleeps (`IrcSleepRaw`,
a small pool of I/O procs) go through libthread I/O procs (`ioproc(2)`), so the
calling task waits on a channel while the others run.

The TLS handshake (`tlsClient`) and certificate check still run in the service
proc, because o9c 0.4.0 cannot run arbitrary C in another proc: raw C is
confined to function bodies, so there is no function to hand to `iocall` or
`proccreate`, and `o9build` does not compile project C sources. A TLS server
that accepts the TCP connection but never answers the handshake stalls the
service until the connection drops.

Two ownership rules for contributors: `spawn` borrows its string arguments, so
keep them alive until `take()`; a `Dict` owns its string values, so `D[k] = v`
retains `v` and releases the old value, and reading `D[k]` yields a borrowed
pointer.
