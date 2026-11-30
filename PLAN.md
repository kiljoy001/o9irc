# o9irc roadmap

This plan turns the current single-network, single-socket client into a
multi-network IRC client with correct channel state, reconnection, IRCv3
authentication, durable history, and a GUI that can carry several networks.
It is ordered by risk and user-visible value, not by the order the gaps appear
in the audit.

Each phase is independently shippable. Later phases assume the earlier ones,
so the order should not be rearranged without re-checking the dependencies in
the phase headers.

## Current shape

- One `IrcNetwork` actor owns one socket, one profile, one history index, and a
  `FileTree` registered as `o9irc.network.default` (`ircfs.o9:367`).
- `IrcViews` mounts exactly one network at `/view/networks/default`
  (`ircfs.o9:1180`).
- `IrcPump` is a blocking read loop; EOF calls `closed()` and stops
  (`ircfs.o9:704`, `ircfs.o9:1127`).
- The protocol layer knows registration, PING, PRIVMSG, TOPIC/332, NAMES/353,
  and NICK. Everything else is appended to `statuslog` as raw text
  (`ircfs.o9:815`).
- History is a zlib snapshot per server and conversation with oldest-quarter
  eviction (`history.o9`).
- The GUI reads one view subtree and keeps selection, scroll, and search-less
  state locally (`gui.o9:1557`).

## Principles

1. The 9P view is the contract. New state must be readable from 9P before the
   GUI depends on it.
2. Keep the terminal client and the service on the same wire functions in
   `protocol.o9`. A feature added to one frontend should not fork the parser.
3. Never send secrets over plain TCP. SASL and server PASS require TLS.
4. Preserve old profiles, old history files, and `/networks/default` for
   existing installs; migrate instead of breaking.
5. Every phase lands with tests. The existing QEMU harness can run a fake IRC
   server, so new protocol work gets an end-to-end test, not only a host unit
   test.

## Phase summary

| Phase | Theme | Priority | Est. | Depends on |
|---|---|---|---|---|
| 1 | Protocol state and command surface | P0 | 4-6 d | - |
| 2 | Connection lifecycle and reconnect | P0 | 2-3 d | 1 (rejoin state) |
| 3 | Multi-network service and GUI | P1 | 6-9 d | 1, 2 |
| 4 | IRCv3 CAP/tags and SASL | P1 | 4-6 d | 2 |
| 5 | Event IDs, timestamps, unread, search | P2 | 5-7 d | 1, 3, 4 |
| 6 | GUI polish | P2 | 4-6 d | 1, 3, 5 |
| 7 | DCC file transfer and chat | P3 | 5+ d | 3, 6 |
| 8 | Hypercore history and file offers | P3 (approved) | 8-10 d | 3, 5 |
| 9 | SIP peer-to-peer voice | P3 (approved) | 8-10 d | 2, proc-backed spawn |

Estimates are working days for one developer familiar with o9c and 9front, and
include tests and documentation but not review latency. Phases 8 and 9 were
approved on 2026-11-30 by Scott. Phase 8 has started with the pure history
manifest and path module; the rest of both phases is not implemented yet.

### Status

Phase 1 is implemented. `state.o9` owns the member-prefix, mode,
message-split, CTCP, known-user, rate-limit, and conversation-limit helpers.
`ircfs.o9` keeps per-conversation member, mode, topic-setter, joined, and
away state and maintains it across JOIN/PART/QUIT/KICK/NICK/MODE/TOPIC,
renders system events into the transcript, answers WHOIS/INVITE/NOTICE/AWAY,
and accepts the new commands. `nicks`, `modes`, `topicsetter`, `knownusers`,
and `queue` are exposed through 9P, and query conversations expose `user`,
`host`, `account`, and `away`. An outbound queue drained by a token-bucket
pacer enforces `o9ircratelimit`/`o9ircrateburst` without blocking command
writes. Host tests cover the helpers and the QEMU fake server exercises the
state transitions and commands.

Phase 2 is implemented: `IrcSupervise` owns dial, registration, the read loop,
the watchdog, and teardown; `status`/`lasterror`/`nextattempt` expose the
lifecycle; backoff runs from one second to one minute with jitter and an
optional attempt cap (`o9ircmaxattempts`); `connect`, `disconnect`, and
`reconnect` control it. Reaching `001` resets backoff and rejoins the live
channel set. The watchdog pings after 60 seconds of silence and drops a link
after 120 seconds without data.

Phase 3 has started with the registry decision resolved in favor of one
service. The service creates eight fixed network slots, keeps
`/view/networks/default` as a permanent alias, gives each network its own
history directory and profile, and exposes `networks.list`, `selected`, and a
`network` control file for add/remove/rename/select. The GUI follows the
selected network and adds next/add/remove/connect/disconnect actions. Still
open: true dynamic network ids, a network root per network in the left tree,
two-server and migration tests, and the FileTree concurrency spike.

Phases 8 and 9 were approved on 2026-11-30 by Scott. Phase 8 has started with
`historymeta.o9`, `historyfeed.o9`, and `historystore.o9`: the pure manifest
and path rules, the bounded month-file writer, and the optional delta-block
Hypercore copy. `ircfs.o9` reads `o9irchyper` and appends through the store's
proc-backed entry points; the switch defaults off. `fileoffer.o9` holds the
pure file-offer state, CTCP offer line, and drive manifest entry. The rest of
both phases is not implemented yet. Those sections describe how the o9c 0d80078 `stdlib`
already behaves and what o9irc has to add around it.

---

## Phase 1 - Protocol state and command surface (P0)

**Goal:** channel and user state stays correct during normal IRC use, and the
command set covers everyday actions. This is the foundation for rejoin after
reconnect and for multi-network, so it comes first.

### State model

Replace the flat `Dict<string,string>` blobs with per-conversation state:

- `IrcChannel`: name, topic, topic setter, modes, member map
  (nick -> prefix set), joined flag.
- `IrcUser`: nick, user, host, account, away, last seen; one entry per known
  nick, with channels derived from channel membership.
- `Dict<string,IrcChannel>` and `Dict<string,IrcUser>`, keyed by the existing
  casefolded hex key from `IrcViewKeyRaw`.

The 9P files stay compatible: `nicks` renders members with prefixes
(`@nick`, `+nick`), `topic` stays plain text. Add `modes` and `members` only if
a client needs them; do not replace existing files.

### Incoming handling

Handle and maintain state for:

- `JOIN`, `PART`, `QUIT`, `KICK`, `MODE` (channel and user modes), `TOPIC` and
  `333`, `NOTICE`, `INVITE`, `AWAY`/`305`/`306`.
- `353` with multi-prefix names, terminated by `366`; clear the member set at
  `366` rather than appending forever.
- `433`/`437` during and after registration, `ERROR`, `005`.
- WHOIS replies (`301`, `311`-`319`, `330`) rendered into the status or query
  conversation instead of only raw `statuslog`.

System events (joins, parts, quits, kicks, mode changes) become lines in the
conversation transcript with a distinct `*`/`--` form, not just raw server
text. Raw lines remain available in `events` and `statuslog`.

### Outgoing commands

Extend `IrcNetwork.command` and the terminal client's `/` parser with:

`part`, `topic`, `mode`, `kick`, `whois`, `away`, `notice`, `me` (CTCP
`ACTION`), and `invite`.

Rules:

- Validate targets against `IrcValidTargetRaw` and reject CR/LF (already done by
  `IrcSend`).
- Split outgoing `PRIVMSG`/`NOTICE` bodies on UTF-8 boundaries so each frame is
  at most 510 bytes including the IRC prefix; send multiple frames.
- Add a token-bucket limiter (default roughly 2 lines/s, burst 5) with a
  per-network override. Queue, do not drop, and surface queue depth in
  `status`.
- Keep command writes synchronous from the 9P caller's perspective: return
  failure if the line cannot be queued.

### 64-conversation limit

Make the limit configurable (`o9ircmaxconversations`, default 256, hard cap
1024) and reserve slots for open queries. Evict nothing implicitly; on
overflow return a clear write error and status line.

### Tests

- Extend the fake server in `test/test_ircfs_qemu.py` to send JOIN/PART/QUIT/
  KICK/MODE/NOTICE/TOPIC and assert the `nicks`, `topic`, and `transcript`
  files.
- Extend `test/host_logic.o9` with parser/state tests: prefix stripping,
  multi-prefix NAMES, mode parsing, message splitting at UTF-8 boundaries,
  rate limiter accounting.
- Keep `test/check_task_lifetime.py` green; new parsers must not leak tasks.

**Exit criteria:** a channel's nick list reflects joins, parts, quits, kicks,
and nick changes without a rejoin; `/me`, `/notice`, `/part`, `/topic`,
`/mode`, `/kick`, and `/whois` work from both frontends; oversized messages
are split; existing tests still pass.

---

## Phase 2 - Connection lifecycle and reconnect (P0)

**Goal:** a dropped connection recovers on its own and the service can start
disconnected without a restart.

### Work

- Replace the blocking `IrcPump`/`IrcStart` split with one supervisor that owns
  dial, registration, read loop, and teardown.
- Status values: `disconnected`, `connecting`, `connected`, `reconnecting`,
  `closed`; add `lasterror` and `nextattempt` files.
- Reconnect with exponential backoff from 1 s to 60 s plus jitter, capped at a
  configurable attempt count (default unlimited, `0` disables). Reset the
  delay after a successful `001`.
- On `001`, re-register and rejoin the desired channel set (from phase 1
  state). Do not replay sent messages automatically; keep the outbound queue
  only for messages not yet written to the socket.
- Ping timeout: send `PING` every 60 s when idle and treat 120 s of silence as
  a dead link. This also detects half-open TCP.
- Commands: `disconnect`, `connect`, `reconnect`, and profile `connect` while
  disconnected. A launcher without arguments boots `disconnected` and shows
  Connection setup.
- Clean shutdown must stop the supervisor and close the socket exactly once.

### Tests

- Fake server accepts, sends `001`, then closes; assert status transitions,
  backoff values, and re-registration (NICK/USER/JOIN).
- Server that never answers PING; assert timeout and reconnect.
- Manual `disconnect` during `reconnecting` stops the loop.
- Memory test still passes after several reconnect cycles.

**Exit criteria:** killing the server and restarting it recovers the session
without touching the service; no reconnect storm; no duplicate sockets.

---

## Phase 3 - Multi-network service and GUI (P1)

**Goal:** one service hosts several networks, each with its own socket,
profile, history, and view. This is the headline gap and the largest change.

### Decision to confirm

Use one service with a network registry, not one service per network. One
service keeps a single mount point, a single GUI, and a single history index
per network. The registry approach also lets the GUI add or remove networks
without remounting.

### Service

- Add `IrcNetworkRegistry` (an actor) that owns `Dict<string,IrcNetwork>` and
  allocates stable ids (slug from host, e.g. `libera`, `oftc`, with `-2` on
  collision).
- `IrcNetwork` loses the global `files.register("o9irc.network.default")`;
  each instance gets its own `FileTree` and a per-network history directory
  (`$home/lib/o9irc/networks/<id>/`).
- Profiles move to `$home/lib/o9irc/networks/<id>/connection`. Migrate the
  existing `$home/lib/o9irc/connection` into network `default` on first start.
- Views become:

  ```text
  /view/networks/
    default/                 # alias for the first network, kept for old GUIs
    <id>/
      status, lasterror, profile, events, statuslog, conversations
      channels/<key>/...
      users/<key>/...
      input
    /view/networks/<id>/...  # selection is per network
  ```

- New control files: `networks` (id<TAB>display name<TAB>address<TAB>status),
  `networks/<id>/connect`, `networks/<id>/disconnect`, and a top-level
  `network` input that accepts `add`, `remove`, `rename`, `select`.
- Removing a network closes its socket, stops its supervisor, keeps its history
  on disk, and removes it from the view after clients have seen the update.

### Concurrency risk

`FileTree` mutation while a client has the tree mounted is the main unknown.
Before writing the registry, add a small spike test: mount a view, add and
remove a `networks/<id>` subtree, and confirm that `ls`, `read`, and `walk`
behave on 9front. If live subtree removal is unsafe, the fallback is to keep
the directory entry and mark the network `removed`/`disabled` until the
service restarts.

### GUI

- Left tree gains a network root per network, with status, channels, and
  queries underneath.
- Selection is `(network id, conversation key)`; per-network scroll positions.
- Toolbar `Network` menu: Add, Edit, Connect, Disconnect, Remove.
- Connection setup is reused per network, prefilled from that network's
  profile.
- The GUI resolves its base path from `networks` instead of a hard-coded
  `networks/default` (`gui.o9:1557`).

### Tests

- Extend `test/mock_view.o9` with two networks and assert the GUI can switch
  between them.
- QEMU test with two fake servers on different ports: both connect, messages
  stay isolated, histories are separate, restart restores both.
- Migration test: old `connection` file becomes network `default`; old
  `/networks/default` paths still read.
- Concurrency spike test from above becomes a regression test.

**Exit criteria:** add two networks, chat on both, restart the service, and
resume both with history; removing one network does not disturb the other.

---

## Phase 4 - IRCv3 and SASL (P1)

**Goal:** join networks that require SASL and render modern server metadata.

### CAP and SASL

- Send `CAP LS 302` before `NICK`/`USER`; request `server-time`,
  `message-tags`, `batch`, `multi-prefix`, `userhost-in-names`,
  `away-notify`, `account-notify`, `chghost`, and `invite-notify`; send
  `CAP END` when negotiation finishes or fails.
- SASL PLAIN: `AUTHENTICATE PLAIN`, base64 `authzid\0authcid\0passwd`, handle
  `900`/`903` success and `904`-`907` failures. Add SASL EXTERNAL only if the
  TLS layer can present a client certificate.
- Profile schema gains `sasl` and `password` fields. Passwords live in a
  separate 0600 file, never in the profile line that the GUI displays, and are
  refused when transport is `tcp`.
- Optional server `PASS` follows the same rule.

### Tags and batches

- Parse the IRCv3 tag section in `IrcPayload` (already skipped) into a map:
  `time`, `msgid`, `account`, `batch`, `label`.
- Use `time` for transcript timestamps when present; fall back to local time.
- Track `BATCH +id type` / `BATCH -id` and render `netjoin`/`netsplit` groups
  as a single summary line instead of N joins/quits.
- Preserve unknown tags for `events` so raw inspection still works.

### Tests

- Fake server that advertises CAP and requires SASL: success and each failure
  code; assert no registration before `CAP END`.
- Plain server with no CAP: unchanged behavior.
- Tag escaping (`\:` -> `;`, `\s` -> space) and `server-time` ordering.
- Batch grouping and netjoin rendering.

**Exit criteria:** authenticate to a SASL-only network over TLS; transcripts
carry server timestamps and msgids; non-IRCv3 servers are unaffected.

---

## Phase 5 - Event IDs, timestamps, unread, and search (P2)

**Goal:** lossless polling, durable server timestamps, read state, and search.

### Event stream

- Give every published event a monotonic `uint64` id per service, plus an
  `epoch` value for the process lifetime.
- `events` becomes a bounded snapshot of lines prefixed with `id<TAB>`, and new
  files `events/base` and `events/next` expose the range.
- A client remembers `(epoch, last id)`. If the next id is still inside
  `[base, next)`, it reads only new lines; if it fell behind, it reloads the
  selected transcript and marks a gap. This preserves the existing snapshot
  semantics without pretending 9P has query parameters.
- Persist per-conversation lines with server time, msgid, and sender; dedupe
  by msgid on reconnect.

### Read state and selection

- Per conversation: `unread` (count), `lastread` (event id), and a writable
  `read` file that accepts an event id or `all`.
- Persist read state and the selected conversation per network under the
  network's history directory, so a GUI restart restores both.
- Unread counts exclude the selected conversation while its window is focused.

### Search

- Start with GUI-side search over the loaded transcript (no service change):
  case-insensitive substring, next/previous match, scroll to hit.
- If search must span evicted or unloaded history, add a service-side `search`
  control pair: write `term` to `search`, read newline-separated hits from
  `searchresults`. Keep this out of phase 5 unless the GUI-side version is
  insufficient.

### Tests

- Event ids strictly increase; snapshot base advances only with eviction.
- Cursor resume returns exactly the missed lines; gap detection after eviction.
- Unread counts and read marks survive restart; msgid dedupe after reconnect.
- Search finds wrapped and multi-byte text.

**Exit criteria:** a slow client can resume without missing lines; unread
badges are accurate across restarts; search works in the GUI.

---

## Phase 6 - GUI polish (P2)

**Goal:** the GUI feels like a usable daily client.

- **Tab completion:** nicknames in the active channel (prefix-aware), then
  channels, then commands. Repeated Tab cycles candidates; completion inserts
  `nick: ` at the start of a line.
- **Input history:** per-conversation, Up/Down, persisted with the GUI's local
  state or the service's selected-conversation file.
- **Nick colors:** deterministic hash into a 16-color palette with contrast
  checking; own nick distinct; mentions highlighted.
- **Notifications:** unread badges in the tree and switchbar, a window-title
  counter, and an optional bell. Investigate a Rio `wctl` notification hook;
  fall back to bell plus badge if no stable API exists.
- **Small fixes:** scroll-to-bottom marker, "new messages" divider, channel
  mode display, topic setter display.

### Tests

- Host-side completion and history tests in `test/host_logic.o9`.
- Mouse test covers badges, completion popup, and notification-free operation.
- Memory test still passes with completion state and colors.

**Exit criteria:** typing `ni<Tab>` completes a nick, Up recalls input, unread
badges track the 9P read state, and no test grows memory.

---

## Phase 7 - DCC (P3, optional)

DCC is a separate project, not a checkbox:

- `DCC SEND`/`ACCEPT`/`RESUME` with explicit user consent, a download
  directory, size limits, and no auto-accept.
- `DCC CHAT` as a second socket type in the supervisor.
- Expose transfers as 9P files (`transfers/<id>/name`, `size`, `progress`,
  `accept`, `cancel`) so the GUI and terminal can share the implementation.
- Tests need a second fake peer; keep this out of the main IRC test loop.

---

## Phase 8 - Hypercore history and file offers (P3, approved 2026-11-30)

**Status: approved 2026-11-30 by Scott.** This phase is derived from
objective-9c 0d80078 (`stdlib/hypercore.o9`, `stdlib/hyperdrive.o9`,
`o9_hypercore_lang.c`, `o9_seedlib.c`, and their e2e tests) and from
`docs/HYPERCORE.md`. The pure manifest and path rules are in
`historymeta.o9`; the bounded month-file feed/writer is in `historyfeed.o9`;
the optional delta-block feed copy is in `historystore.o9`. `ircfs.o9` reads
`o9irchyper`, opens the feed with `HistoryStoreInfoRaw`, and appends each
persisted line with `HistoryStoreAppendRaw`; the switch defaults off. Append
verifies the feed on open, so post-start corruption fails the append instead
of adding to a broken log. `fileoffer.o9` holds the pure offer state, CTCP
request, and drive manifest entry; the 9front delta guest test is staged in
`test/test_historydelta_qemu.py`. The view and transfer service and the rest
are not implemented.

**Goal:** a network's transcript can be verified after the local snapshot is
lost, and a user can offer a file or a directory to a peer over IRC signalling
without DCC. Local zlib history stays the primary store; the feed is a
write-behind copy, a backfill source, and the transport for file offers.

### What o9c 0d80078 provides

`Feed` in `stdlib/hypercore.o9` is a local append-only log with a real
Hypercore-compatible tree:

- leaf `BLAKE2b(0x00 || uint64le(len) || data)`, parent
  `BLAKE2b(0x01 || uint64le(sizeA+sizeB) || hashA || hashB)`, and a bagged
  root over the peaks.
- An Ed25519 signed head over
  `TREE_NS || treeHash || uint64le(length) || uint64le(fork)`; the key is the
  public key and the discovery key is keyed `BLAKE2b("hypercore")`.
- `create`, `createSeed`, `createManifest` (v1 multi-signer, key is the
  manifest hash), `createEncrypted`, `open`, `append`, `get`, `getBlock`,
  `length`, `blockCount`, `byteLength`, `blockLength`, `blockHash`, `key`,
  `discoveryKey`, `root`, `signature`, `verify`, `truncate` (drops a suffix
  and bumps the fork), `partialSignature`, `proof`, and `verifyProof`.
- A feed directory is `key`, `secret` (0600), `data`, `blocks`, `tree`, and
  `head.tab`; `head.tab` is Tabula text and the rest are binary internals.
- `Stream.findBlockIndex` and `Stream.readRange` walk blocks linearly. They
  are convenient for a block or a small range, not for a long transcript.

`stdlib/hyperdrive.o9` adds the drive layer:

- `Drive.add` writes a file into the feed and records it in a `.tab` manifest
  (`path`, `size`, `mode`, `mtime`, `startBlock`, `blockCount`,
  `contentHash`); `Drive.read` concatenates the range. `Archive`/`Entry`,
  `LocalDrive`, and `DriveWriter` give metadata and append surfaces.
- `Remote` reads a drive on another peer over TCP with Noise, protomux, and
  the hypercore sync protocol; `openAt` pins a metadata-feed length.
  `Swarm` does the same through the DHT and holepunching, with `refresh()` to
  make an append visible and the same `read`/`list`/`stat`/`range` surface.
  `Seed` serves a local feed (`serve`) or a published metadata/blob pair
  (`serveDrive`, `serveDriveNet`), and `FeedRemote` reads raw blocks.
- A published drive is two feeds (metadata and blobs). `openAt(version)` is a
  read-only snapshot: entries added at or after that metadata length are not
  visible and the blob feed is cut at the highest block those entries use.
- An encrypted drive splits the capability: the drive key locates and
  verifies the log, and the 32-byte encryption key decrypts blocks. The
  capability is `key || enckey` (128 hex characters); a drive key alone, or a
  wrong encryption key, cannot read the manifest.
- `DriveController` serves the manifest as a read-only 9P tree and returns
  the stored bytes. `docs/HYPERCORE.md` says binary bodies should be
  hex-encoded at the view boundary, so a binary file offer has to do that in
  the application layer; the drive itself does not.

The e2e tests in `stdlib/` are the specification of that behavior:
`e2e_drive_seed` (publish, serve, read through `Remote`), `e2e_drive_net` and
`e2e_drive_write` (DHT, live append, refresh, old version), `e2e_drive_checkout`
(version snapshots), `e2e_drive_enc` (capability split, ciphertext at rest),
`e2e_drive_big`/`e2e_drive_paged`/`e2e_drive_cache` (multi-megabyte files,
peer pool, block cache), `e2e_drive_conc` (two swarm connections at once),
`e2e_drive_pool`, `e2e_drive_pub`/`e2e_drive_repub` (a republished generation
keeps its key), `e2e_drive_idle` (keepalives), `e2e_drive_persist`
(`o9hxcachedir`), `e2e_localdrive`, and `e2e_manifest_drive` (two-of-two
multi-signer metadata and blob feeds, encrypted and not).

Two caveats when reading the o9c docs: `docs/HYPERCORE.md` still says there is
no wire protocol and that the fork is always 0, while the sources now contain
`Remote`/`Swarm`/`Seed`, `hcpublish*`, `truncate`, and the v1 manifest code.
Trust the sources and their e2e expectations, not the prose.

### Design for o9irc

- **Ownership.** One drive per network under
  `$home/lib/o9irc/networks/<id>/hyper/`, not one global feed. This mirrors
  the existing per-network history directory and keeps a removed network's
  files intact.
- **Manifest layout.** One `.tab` manifest per network with one entry per
  conversation and month: `path=<conversation-key>/<yyyy-mm>.txt`,
  `mtime=<server time of the last line>`, `startBlock` and `blockCount` for
  the month's feed blocks, and `contentHash` (BLAKE2b-256 of the
  concatenated month bytes).  The conversation key is the same casefolded
  hex key the view already uses, so the manifest does not depend on display
  names.
- **Write-behind.** The network actor already writes each transcript line to
  the zlib snapshot. After a bounded batch (say 64 lines or 5 s), the same
  lines are appended to the feed through `DriveWriter.put` on a `spawn proc`
  task. A failed append never fails the IRC write; it updates
  `historystatus` and is retried after the next batch.
- **Manifest replace.** The manifest is written through
  `manifest.tab.tmp` and renamed into place. Rename-over is atomic only on
  file servers that support it; where the old name has to be removed first,
  a failed second rename keeps the tmp, and `openManifest` adopts a lone tmp
  on open.
- **Feed block granularity (implemented).** Each store append writes only
  the new bytes as one delta block; the month manifest entry accumulates
  `startBlock` and `blockCount`. At the 1 MiB bound with 512-byte lines, a
  full month is 2048 blocks and about 1 MiB of feed data, O(n), with one
  leaf hash per delta. The whole-month `contentHash` is BLAKE2b-256 over the
  concatenated blocks because the Drive manifest carries `contentHash`,
  `startBlock`, and `blockCount` (`stdlib/hyperdrive.o9:3-20`;
  `o9_hypercore_lang.c:663-670`) and the hash is BLAKE2b-256
  (`o9_hypercore_lang.c:72-77`), not a per-month Merkle root. If the month
  bound drops old lines, the month starts a new generation: the full bounded
  month becomes one checkpoint block, `startBlock` resets to it, and the old
  blocks stay unreferenced. The earlier snapshot-per-append cost O(n²): 2048
  appends about 1 GiB, a 64-line batch about 16.5 MiB, and a 5 s batch at
  2 lines/s about 103 MiB. Those numbers are why the delta form is used.
- **View additions.** Keep `transcript` and `historypath` unchanged. Add
  read-only `hyperkey` (the feed key), `hyperversion` (the feed block count
  last appended), and `hyperstatus` (`current`, `error: ...`, `disabled`);
  these use `hyper` names because the legacy `historystatus` is the selected
  conversation's archive status. They are per network, not per conversation,
  so a client can hand out one key.
- **Backfill.** A new write-only `backfill` control accepts
  `capability<TAB>path<TAB>from-version`. It opens `Swarm`/`Remote` by key,
  reads the requested transcript range, and merges lines into the live
  transcript only when the phase-5 `msgid` or the server timestamp is new.
  A version checkout is read-only: it never changes the live transcript.
- **Privacy.** The drive key is the read capability for the whole drive, so
  hand it out per network and never per "private" path. Private networks use
  `hcpublishenc` and only the `key || enckey` capability leaves the machine.
  The signing `secret` stays mode 0600 in the feed directory and is never
  written to the profile, `events`, or `statuslog`.
- **No double-compression.** The feed stores plain transcript bytes, not the
  zlib snapshot. The zlib file remains the local fast path; the feed is the
  durable, verifiable copy.
- **Blocking calls.** Every `hc*` drive call and every `hx*`/`Swarm`/`Seed`
  call is a kernel operation. They run through `spawn proc`, one owner per
  handle, one close per handle, and never on the service proc. This is the
  same rule the TLS dial needs.
- **Verification cost.** `HistoryStoreAppendRaw` verifies the whole feed on
  every append, so post-start corruption is detected before another block is
  written. That is O(feed) per line; the write-behind should batch, or use a
  long-lived proc, before broad use.
- **Default off.** `o9irchyper` enables the write-behind; disabled,
  `hyperstatus` reports `disabled` and history behaves exactly as it does
  today. It stays off by default until the staged 9front delta and restart
  tests run.

### File offers between users (replacing DCC)

**Offer shape.** One offer is one published drive under
`$home/lib/o9irc/files/<id>/` with `meta/`, `blob/`, and the source `.tab`
manifest. This replaces phase 7's `DCC SEND`; `DCC CHAT` remains a separate
socket feature. A file offer has one manifest entry; a directory offer has one
entry per file. `hcpublish(srcdir, manifest, metadir, blobdir, "", "")` with
empty seed arguments calls `mkseed`, which fills each seed with
`randombytes` (`o9_hypercore_lang.c`), so every offer gets fresh metadata and
blob keys. The capability is `hckey(metadir)` (64 hex) or
`hccapability(metadir)` (128 hex) when the offer is encrypted with
`hcpublishenc`. `Seed.serveDrive(metadir, blobdir, address)` announces the
pair and `Seed.address()` returns the bound address; `Seed.close()` stops it.
The source `.tab` drive chunks files at 32 KiB (`o9_hc_drive_add`); a
published drive chunks the blob feed at 64 KiB (`o9_hc_drive_put`). Both APIs
take a whole file as one O9 string, so the first version caps an offer at a
size that fits memory, published paths must start with `/` and fit the
600-byte buffer in `o9_hc_drive_put`, and the `.tab` path buffer is 1 KiB in
`o9_hc_drive_add`. `hcdriveadd` refuses a duplicate path;
`DriveWriter.put` appends a new metadata entry to the published drive and
deduplicates by key with the highest sequence winning, which is how a
directory offer adds or replaces one file without changing the drive key.

**Signalling over IRC.** Use CTCP, the `\x01...\x01` PRIVMSG body, because the
client already sends CTCP ACTION through the outbound pacer and `IrcSend`
accepts a `0x01` byte while rejecting CR/LF and refusing a line over 510
bytes. Incoming CTCP is not parsed today: `IrcActionTextRaw` special-cases
only ACTION, and every other PRIVMSG body, control bytes included, goes
through `recordChat`. The service therefore needs a CTCP parser and must keep
unknown CTCP out of the transcript before an offer can be surfaced. A request
and its reply can be:

```text
PRIVMSG <nick> :\001HYPER OFFER <id> <address> <capability> <name>\001
NOTICE  <nick> :\001HYPER ACCEPT <id>\001
NOTICE  <nick> :\001HYPER DECLINE <id>\001
```

A channel offer is the same request sent to `#channel`; the first accept
wins. `name` is a short display name; the manifest path is the real one, so a
long file name does not have to fit the CTCP frame. A 64-hex key plus an
address, an id, and a short name fits one frame; a 128-hex encrypted
capability still fits. Sending a capability to a channel gives it to every
member and to the server, so a channel offer is public by definition.

**Trust and identity.** An IRC nick is only what the server asserts; CTCP has
no signature, so the server or a spoofer can substitute a different address
and capability. The feed key proves that the bytes match that key, not who
offered them. A matching capability is integrity, not identity. Consequences:

- A fresh key per offer means one leaked key does not read another offer.
- A private offer uses `hcpublishenc` and the `key || enckey` capability. The
  capability still travels over IRC, so a plaintext server sees it; encryption
  protects the blocks at rest and a peer that only has the drive key, not the
  IRC path.
- Accept and decline are local policy, and possession of the capability is
  the only reader check. There is no per-path ACL. Closing the seed and
  deleting the feed stops new readers; anyone who already has the key and a
  copy keeps them, so there is no real revocation.
- A signed offer, with a fingerprint compared out of band, is future work.
  Until then the view shows the key fingerprint and the user compares it if
  the file matters.

**View.** `/view/files/<id>/` with `name`, `peer`, `direction`
(`offer`/`download`), `state` (`offered`, `accepted`, `declined`, `seeding`,
`downloading`, `done`, `error`, `canceled`), `size`, `bytes`, `progress`,
`path` (local source or destination), `address`, `key` (the read capability),
`fingerprint`, `lasterror`, and the write controls `accept`, `decline`,
`cancel`.
`/view/files.list` has one row per offer. The offerer writes
`offer<TAB><nick or #channel><TAB><path>`; the receiver writes `accept` or
`decline`. A pending offer appears before any bytes move. `decline` sends the
CTCP reply and stops an offerer's seed; `cancel` closes the transfer.

**Transfer.** The receiver calls `Remote.open(address, key)` (or
`Swarm.open(key)` for a `serveDriveNet` offer), `Remote.stat` for size and
`Remote.list` for a directory, then `Remote.range(path, off, 32768)` in a
loop. `range` returns the requested bytes as hex, so a 32 KiB range becomes a
64 KiB string; that keeps one chunk below the service string limits.
`Remote.readAll` is simpler but holds the whole file and reports no progress.
Each chunk is written under the chosen download directory using a sanitized
relative path; absolute paths and `..` in the manifest are rejected because
the o9c reader does not sanitize them. `cancel` closes the handle. o9c has no
resume, so an interrupted transfer starts again from zero. `Seed.close()`
stops new downloads; an active download ends when its handle closes.

**Lifecycle.** On service start, offers in `offered`/`seeding` are re-served
from their persisted feed directories, and downloads in progress become
`error: interrupted` until `accept` runs again. Every seed, `Remote`/`Swarm`
handle, and download task has one owner and one close, and all run through
`spawn proc`.

### Open questions

- Whether the blob blocks should carry the zlib snapshot instead of plain
  text, and whether that is worth losing byte-for-byte verification of what
  the transcript file contains.
- Whether one feed per network is enough, or a busy network needs one feed
  per year so a version stays a useful size.
- Whether a directory offer is one drive with one entry per file or one drive
  per file. One drive is cheaper and keeps one capability, but the key is
  all-or-nothing for the whole directory.
- Whether large files need a streaming C helper, or the first version accepts
  the memory cost and caps an offer at a tested size.
- Whether a signed offer, with a fingerprint in the CTCP body, is worth the
  key management before any file service ships.
- Whether the GUI needs a "copy key" action and a backfill form, or whether
  phase 8 stays terminal-only.
- DHT announcement is out of scope until a seed can be named without leaking
  the machine's network identity; direct `Remote` and a local `Seed` are
  enough for the first tests.

### Tests

- Manifest and writer unit test on the host: encode and decode entries with
  `startBlock`/`blockCount`, append and bound a month file, upsert and
  atomically replace the manifest, adopt a lone tmp manifest, rotate on a
  month boundary, and check the BLAKE2b-256 vectors. This is in
  `test/host_logic.o9`. The 9front rename/fallback and adoption paths are
  covered by `test/test_historyfeed_qemu.py`.
- Feed unit test on the host: append three deltas to one month, rebuild the
  month from the manifest's block range, and compare byte for byte. After
  2048 x 512-byte appends the feed is about 1 MiB and `blockCount` is 2048,
  not the old 1 GiB snapshot. A bound drop starts one checkpoint block and
  still rebuilds; a restart continues the version and keeps the key; a
  corrupted feed block makes open and verify fail while the local month file
  still reads. The disabled store writes nothing and leaves today's history
  file unchanged. `test/test_historydelta_qemu.py` stages the same
  delta/rebuild check for 9front, not yet run.
- Hyper gate and seam on the host: `HistoryStoreEnabledRaw` treats empty,
  `0`, and `off` as disabled and `1`, `on`, and `true` as enabled; the
  proc-backed `HistoryStoreInfoRaw` and `HistoryStoreAppendRaw` create a
  no-seed feed, keep the same key, and return versions 1 and 2.
- Append verification: after corrupting a feed block, `HistoryStoreAppendRaw`
  returns -1 because it verifies the feed on open, and the local month file
  still reads. This is the host-testable part of the Phase 8 failure test;
  the service-level `historystatus` run still needs the guest.
- File offer data layer on the host: a fresh offer is `offered`; invalid
  transitions are refused; progress is computed; the CTCP offer line
  round-trips through `parse`; and the drive manifest entry carries
  path/size/mtime/startBlock/blockCount/contentHash while an escaping path
  is refused. This is in `test/host_logic.o9` with `fileoffer.o9`; the
  transfer, view, and CTCP service path still need the guest.
- QEMU: publish a drive, serve it on `127.0.0.1`, read it through `Swarm`,
  and compare bytes with the on-disk transcript; repeat with an old
  `openAt` version and an encrypted capability.
- Restart: kill the service mid-batch, restart, and assert the transcript is
  complete from the zlib file, `historykey` is unchanged, and the next append
  continues from the recorded version.
- Failure: corrupt a feed block and assert `historystatus` reports the error
  while `transcript` still serves the local snapshot.
- File offer: one guest publishes a small drive, serves it on loopback, and a
  second client opens it by the capability in the CTCP body, accepts, and
  compares bytes and `progress`. Repeat with an encrypted capability, a wrong
  key, a decline, and a cancel.
- Path safety: a manifest entry with `..`, an absolute path, or a name that
  escapes the download directory must be refused before any write.
- Signalling: the fake IRC server relays the CTCP offer and reply; assert the
  capability and address are not written to the transcript but are visible in
  the file view, and that a channel offer is marked public.
- Memory: the write-behind, offer, and download tasks pass
  `O9IRC_MEMORY_ONLY=1` and `test/check_task_lifetime.py`.

**Exit criteria:** a network's transcript can be rebuilt from its drive key
on a second machine, a user can offer a file or directory to a peer and have
the receiver verify and accept it without DCC, a corrupted feed does not
affect the live transcript, and turning `o9irchyper` off gives exactly
today's files.

---

## Phase 9 - SIP peer-to-peer voice (P3, approved 2026-11-30)

**Status: approved 2026-11-30 by Scott.** Derived from objective-9c 0d80078
(`stdlib/sip.o9`, `stdlib/sdp.o9`, `stdlib/rtp.o9`, `stdlib/g711.o9`,
`stdlib/audio.o9`, and `stdlib/e2e_sip*.o9`) and 9front `audio(3)`.

**Goal:** two IRC users can call each other directly, with IRC carrying the
introduction and SIP/RTP carrying the call, so neither a registrar nor a
server-side media path is required. A call is an actor and a 9P view, like a
network, so the terminal and GUI share one implementation and a call cannot
block the IRC service.

### What o9c 0d80078 provides

`stdlib/sip.o9` is the signalling half:

- `SipURI` parses `sip:`/`sips:` with user, host, port, and parameters;
  defaults are 5060 and 5061.
- `SipMessage` parses and renders a start line, ordered headers (including
  folded continuations), and a body. Header lookup is case-insensitive.
- `SipDigest` parses a `WWW-Authenticate`/`Proxy-Authenticate` challenge and
  builds a `Digest` authorization with MD5 and `qop=auth` only.
- `SipTransport` is UDP only (`NetConn` with an address such as
  `udp!host!5060`), retries a send up to four times when nothing comes back,
  and skips provisional `1xx` replies in `exchange`.
- `SipRegister` sends `REGISTER`, answers 401/407 with a digest retry, sets
  `Expires`, and reports `code`, `reason`, and `errmsg`.
- `SipInvite` sends `INVITE` with an SDP offer, ACKs the authentication
  challenge, retries with digest, parses the SDP answer for remote IP and
  port, sends the final ACK, and ends the dialog with `BYE`.
- Call-ID, From tag, and branch values are derived from the process id. Two
  calls in one service would collide; o9irc must supply unique values per
  call before using this class for more than one dialog.

`stdlib/sdp.o9` builds an audio offer and parses an answer (audio media line,
IP, port) and `stdlib/g711.o9` encodes/decodes µ-law samples. `stdlib/rtp.o9` builds and
parses the 12-byte RTP header (version 2, payload type, marker, sequence,
timestamp, SSRC) and leaves the payload opaque; it does not handle CSRCs,
extensions, padding, or SRTP. `stdlib/audio.o9` is a PCM sink
(16-bit little-endian) over TCP; a local `/dev/audio` backend is noted as
future work.

The e2e tests split cleanly:

- `e2e_sip.o9` is offline: message parse/render round trip, URI, and digest
  vectors, with no network.
- `e2e_sip_register.o9` and `e2e_sip_call.o9` are live interop tests against
  a FreeSWITCH peer from `/tmp/sip.conf` (server, user, password, optional PCM
  sink). The call test sends a 440 Hz square wave as 160-byte G.711 frames,
  one every 20 ms, to extension 9196 (echo), reads the echoed payloads in a
  detached task, decodes them to s16le, and writes them to the sink before
  BYE. Both are manual tests, not part of the default gate.

Limits visible in the sources: UDP transport only (no SIP over TCP or TLS),
no CANCEL, PRACK, re-INVITE, or forking, one dialog per object, no SRTP, no
jitter buffer or packet-loss concealment, and G.711 only. A `sips:` URI parses
but the transport does not encrypt it.

### Design for o9irc

- **Actor per call.** `IrcCall` owns one transport, one RTP socket, one sink,
  and a teardown path. Removing the call or `hangup` stops the signalling
  tasks and closes every socket exactly once. Calls are separate from
  `IrcNetwork`; a network only maps a nickname or `/call` target to a URI.
- **View.** `/view/calls/<id>/` with `status` (`idle`, `registering`,
  `dialing`, `ringing`, `incall`, `closed`, `error`), `direction`
  (`in`/`out`), `peer`, `uri`, `address`, `token`, `incoming`, `sink`,
  `rtp`, `code`, `reason`, `lasterror`, `stats` (`sent`, `received`,
  `lost`), `mute` (read/write), `volume`, and the write controls `answer`,
  `decline`, and `hangup`. `/view/calls.list` lists the live calls. The
  terminal gets `/call`, `/answer`, `/decline`, `/hangup`, and `/mute`, all
  through the same files.
- **Commands.** `call<TAB><nick>` sends the CTCP introduction and then a
  direct INVITE to the peer; `call<TAB><uri>` keeps the registrar path and
  registers first. `answer<TAB><id>` and `decline<TAB><id>` control an
  incoming dialog, and `hangup<TAB><id>` ends an active one.
- **Credential handling.** Registration credentials come from 9front
  factotum, following decision 4 for SASL; they are never written to the
  profile or a view file. A missing credential fails `registering` with a
  status line, not a crash.
- **Media.** Bind one UDP socket per call and send 20 ms G.711 frames. The
  RTP reader runs in `spawn proc` because the UDP control file has no read
  timeout; the sink task owns the PCM connection and is closed before the
  call is marked `closed`. `mute` stops sending frames without tearing down
  the dialog.
- **Identity.** Generate Call-ID, From tag, and branch per call (a random or
  serial value, not `getpid()`), so two calls in one service do not share a
  dialog.
- **Transport limits.** Ship UDP and digest only, and state in the profile
  and README that `sips:` is parsed but not encrypted until a TLS transport
  exists. The TLS dial fix in decision 5 is a prerequisite for any later
  TLS work.
- **No channel conferences.** Start with one-to-one calls. Mixing a channel's
  members is a separate design (who mixes, where the audio is written, what
  happens when a member drops) and is not assumed here.

### Peer-to-peer calls between IRC users

**Introduction over IRC.** `/call <nick>` sends a CTCP request. IRC is only
the introduction; the call itself is direct SIP and RTP:

```text
PRIVMSG <nick>   :\001CALL <id> <token> <caller-addr>\001
NOTICE  <caller> :\001CALL ACCEPT <id> <token> <callee-addr>\001
NOTICE  <caller> :\001CALL DECLINE <id>\001
```

`caller-addr` and `callee-addr` are SIP UDP addresses (`host!port` or
`udp!host!port`, whichever the view normalises to). The token is a one-time
value built from `RandomEntropyBoundedRaw` (libc `truerand`), not
`RandomNextRaw`; it expires after about a minute and is checked on the
INVITE. It correlates the CTCP exchange and stops unsolicited INVITEs from
being answered, but it is not an authenticator: the token travels in
cleartext over IRC unless the link is TLS, and UDP SIP can be spoofed.

**Direct SIP.** The caller opens `SipTransport` to the callee's address and
calls `SipInvite.invite(t, <callee-host>, <caller-nick>, "", <token>,
<offer>)`. No `REGISTER` is sent and no registrar is contacted; an empty
password is fine unless the peer challenges. `makeInvite` currently uses the
peer host (`srv`) in From, To, and the Request-URI, and the transport's local
address in Contact, so a token as `dst` produces
`sip:<token>@<callee-host>`. That works for a direct peer, but a future
`SipInvite` should take the From and To domains separately and expose a
header slot for the token. The callee matches the token, answers 100/180/200,
and waits for ACK; BYE ends the call.

**Incoming side: what o9c lacks.** `sip.o9` has no UAS class: it has
`SipTransport` (active dial), `SipRegister`, and `SipInvite` only. The
runtime does have a passive UDP path. `NetListener` uses `announce(2)` and
`accept(2)` (`NetAnnounceRaw`, `NetAcceptRaw`), and ip(3) states that after an
announce each datagram from a new remote address/port creates an incoming
connection. A minimal answering class therefore needs:

- a `NetListener` on `udp!*!5060` (or the address in the CTCP request), an
  `acceptConn` per peer, and a read loop in `spawn proc`;
- `SipMessage.parse` (exists) for INVITE, ACK, BYE, and CANCEL;
- response construction: set `request = false`, `code`, `reason`, headers,
  and `body`, then call `text()` (exists);
- an SDP answer text builder: `SdpAnswer` only parses, and `SdpOffer.audio`
  only builds an offer, so add `SdpAnswer.text()` or a shared builder;
- the token check, an ACK/BYE state machine, and UDP retransmission and
  timeout handling; `SipTransport.exchange` is a client send/receive loop, not
  a transaction layer;
- digest verification only if the peer requires authentication;
  `SipDigest` parses challenges and builds authorizations but has no verifier.

For tests, the fake UAS is a Python UDP socket: read the INVITE, send 100 and
then 200 with an SDP answer, echo RTP, and answer BYE with 200. That covers
the incoming side before the answering class exists.

**Media and the local audio path.** RTP uses one UDP socket per call, G.711
PCMU (payload type 0) in 20 ms frames of 160 samples. The caller opens a
`NetConn.bind(local, remote)` after the 200 OK. The callee can do the same
with the caller's SDP address, or accept the caller's RTP on an announced
`NetListener` port and reply on the accepted connection, which uses the
observed source address. `audio.o9` only writes PCM to a TCP sink
(`AudioSink.openTcp`, 16-bit little-endian). A 9front `/dev/audio` sink needs
to:

- open `/dev/audio` for writing; audio(3) describes playback, not capture;
- set `speed 8000` and a small `delay` through `/dev/volume`, because the
  device defaults to 44.1 kHz stereo;
- duplicate each mono sample into left and right, since `/dev/audio` is
  stereo 16-bit little-endian, and write 640 bytes per 20 ms frame (320 bytes
  of mono samples, doubled);
- handle short writes and blocking output in `spawn proc` or an I/O proc, and
  close the device on BYE or hangup.

A microphone is a separate gap. `audio.o9` is a sink and audio(3)'s
`/dev/audio` section documents playback, so the first call uses a generated
tone or a file source, as `e2e_sip_call` does. A capture device and API must
be chosen before a two-way conversation with a local microphone is possible.

**NAT.** For SIP, the o9c sources have no STUN, ICE, or TURN; all addresses
come from the local stack. `SipTransport.host()` returns the local address of
the UDP socket and `SdpOffer.audio` puts it in `o=` and `c=`. Therefore:

- Same LAN: direct SIP and RTP work with the private addresses.
- NATed caller, public callee: the INVITE reaches the callee. The reply only
  works if the callee answers on the accepted UDP connection rather than
  sending to the private Via address, and RTP caller to callee works; callee
  to caller needs the accepted RTP connection (symmetric RTP), because the
  offer advertises the private SDP address.
- Both behind NAT: no, unless one side has a port forward or both are on a
  VPN or overlay. There is no relay.
- Hyper offers have two transports. A direct-TCP offer is dialable by a NATed
  receiver when the seed is public; a NATed offerer needs its seed port
  forwarded. `serveDriveNet` instead uses the DHT and the stdlib's
  holepunch/UDX path, which may cross NAT but is not a guarantee, is not STUN
  or ICE, and is out of scope for the first tests.

The harness has two modes. Local QEMU mode uses `-netdev user` with guest
10.0.2.15 and host 10.0.2.2, so the guest can dial the host but the host
cannot open a new connection to the guest without a forward. Remote/vtfs mode
(the vm5 path) guarantees guest to `O9IRC_HOST_ADDR` HTTP and host to guest
vtfs, not arbitrary inbound IP. P2P tests therefore put both endpoints in the
guest on loopback (two services, different ports) and test only the outgoing
leg against a host fake UAS. A passing vm5 run is not evidence that a call
crosses a real NAT.

**GUI.** The left tree gets a Calls root with one row per call (direction,
peer, status) and the Files root from phase 8. The toolbar gains a Call menu
(Call, Answer, Decline, Hangup, Mute) and the status strip shows the peer and
call timer with sent/received counters. An incoming offer appears as
`status=ringing`; `answer` starts the 200 OK and media, `decline` sends a
final response, and neither starts RTP before the answer. Selection and
scroll state stay local to the GUI; the call state stays in 9P.

### Tests

- Host or QEMU offline test from `e2e_sip.o9`: parse/render, URI defaults,
  and digest output; run it without a network.
- CTCP introduction: the fake IRC server relays `CALL`, `ACCEPT`, and
  `DECLINE`; assert the token and address are not written to the transcript,
  a wrong or expired token is refused, `decline` sends no INVITE, and no RTP
  starts before `answer`.
- QEMU with a fake SIP registrar and UAS written like the fake IRC server:
  answer 401 once, assert the second REGISTER/INVITE carries the digest,
  ACK and BYE, and a SDP answer that points at a UDP echo socket. The direct
  path uses the same UAS without a registrar.
- Incoming: two services in the guest, or a fake UAS in the guest, send an
  INVITE to the announced port; assert 100/180/200, ACK, BYE, and a token
  mismatch gets a final error response. A host fake UAS cannot dial the guest
  in local QEMU mode without a forward.
- RTP check: sequence numbers and timestamps advance by one and 160 per
  20 ms frame, the echo payload decodes to the expected PCM length, and the
  sink receives exactly the number of bytes the call sends (640 bytes per
  20 ms to a stereo `/dev/audio`, 320 bytes of mono samples).
- Audio sink: a host unit checks the mono-to-stereo duplication and the
  8 kHz speed/delay control lines; a QEMU run with an audio device checks
  playback only, because the device is a sink.
- Blocking test: a UAS that accepts UDP but never answers must leave the
  service responsive (`status` still readable) and must time out with
  `lasterror`; this is the same failure mode as the TLS handshake.
- Teardown: hang up during ringing, during dialing, and during a call; no
  socket or task survives, and the next call works.
- NAT: two services in one guest on loopback complete a call. A second run
  with one endpoint on the host covers the outgoing leg. The test does not
  claim a call across two NATs, because o9c has no STUN, ICE, or TURN.
- The live FreeSWITCH test stays opt-in (`O9IRC_TEST_SIP_LIVE=1`) and is not
  part of the default suite.

**Exit criteria:** two o9irc instances introduce a call over CTCP, place it
directly over SIP, answer it on the incoming side, and hear the audio through
the configured sink (TCP PCM or 9front `/dev/audio`); a wrong token and a
stalled peer fail without freezing the service, and the documented NAT limits
match what the loopback and host tests actually prove.

---

## Cross-cutting work

- **Test harness:** factor the fake IRC server into a reusable module used by
  the client, service, and reconnect tests. Add flags for CAP/SASL, drops, and
  delayed replies.
- **Memory and lifetime:** every phase runs `O9IRC_MEMORY_ONLY=1` and
  `test/check_task_lifetime.py`. New supervisors must have one owner for each
  socket and one close per task.
- **Docs:** update `DESIGN.md` for the view layout and `README.md` for new
  commands, environment variables, and profile fields in the same commit as
  the feature.
- **Compatibility:** keep `/networks/default`, five-field profiles, and old
  history files readable until the next major version.

## Risks

| Risk | Impact | Mitigation |
|---|---|---|
| `FileTree` cannot add/remove mounted subtrees live | Blocks multi-network view | Spike first; fall back to fixed slots marked disabled |
| o9c task/string lifetime bugs under reconnect | Crashes or leaks | One supervisor owner, `check_task_lifetime`, memory test per phase |
| SASL secret handling | Credential leak | Separate 0600 file, TLS-only, never echo in profile/status |
| History migration | Lost logs | Read old paths first, write new paths, keep old files |
| GUI rewrite scope | Phase 6 stalls | Ship completion/history/colors before notifications |
| 9P polling overhead with many networks | GUI latency | Per-network event cursors, avoid full transcript rereads |

## Decisions

1. One service with a registry, not one service per network.
2. `/networks/default` stays as a permanent alias.
3. Removing a network keeps its history on disk.
4. SASL credentials come from 9front factotum, not a private file.
5. A TLS handshake still runs in the service proc on o9c 0.4.0, so a server
   that accepts TCP but never answers the handshake stalls the service (see
   `DESIGN.md`). The fix waits on objective-9c: a proc-backed `spawn`, or
   `o9build` compiling `deps.tab` `source=` files. Until then
   `O9IRC_TEST_TLS_CLI=1` fails in its replay phase.

## Immediate next step

Start phase 1 in this order:

1. Add the per-conversation state types and NAMES/JOIN/PART/QUIT/KICK/MODE
   handling with host tests.
2. Add the new commands and `/me`, with QEMU coverage.
3. Add message splitting and the rate limiter.
4. Update `README.md` and `DESIGN.md`, run the full existing suite.
