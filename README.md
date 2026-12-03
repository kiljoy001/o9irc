# o9irc

An IRC client written in o9c for 9front. The project has a terminal client,
a 9P service, and a Rio GUI fed by that service. The terminal client and
service share IRC wire functions in `protocol.o9`.

Build on 9front with an installed o9c toolchain:

```rc
o9build irc.o9
o9build ircfs.o9
o9build gui.o9
```

Connect to a server:

```rc
./irc irc tcp!irc.example.net!6667 nickname '#channel'
```

The first `irc` argument is the o9c service name. The address uses Plan 9's
`dial` syntax. This initial version uses plain TCP; do not send a server
password or other secrets through it. The client handles IRC registration,
server PING/PONG, automatic channel join after welcome, and terminal input.
If the server rejects the chosen nickname during registration, it tries a
short fallback such as `nickname_`, then numbered variants through `_9`.

Type a message to send to the current channel, or use `/join #channel`,
`/part [#channel] [reason]`, `/msg target text`, `/notice target text`,
`/me action`, `/topic [#channel] [text]`, `/mode target modes`,
`/kick #channel nick [reason]`, `/whois nick`, `/away [message]`,
`/invite nick [#channel]`, `/nick newname`, `/help`, and `/quit`. Server
messages are shown as raw IRC lines so protocol errors remain visible.
`nicks` reflects live JOIN, PART, QUIT, KICK, NICK, and MODE changes, and
`modes` shows the channel mode letters currently in force. Message bodies are
split into multiple IRC frames at UTF-8 boundaries instead of being rejected
when they exceed one line.

The 9P service exposes an actor owned network view. To set up a connection in
Rio, start the launcher without arguments:

```rc
o9irc-start
```

The Connection setup window opens when the service is disconnected. Enter the
server, port, nickname, optional channel, and optional full name, then select
**Connect**. **Save** keeps the profile for later without connecting. The
profile is stored as a private file under
`$home/lib/o9irc/networks/default/connection` and is reloaded on the next
start; an old `$home/lib/o9irc/connection` is copied there on first start.
Choose **Connection setup** from the toolbar menu
or the button 3 menu to edit it later. Select **Use TLS** for an encrypted
connection, then enter an absolute path to a 9front trusted-keys file. TLS
requires a matching server certificate and TLS 1.2 or newer; an absent or
mismatched file closes the connection. The service then stays disconnected
until the next connect. The file contains a verified certificate
thumbprint:

```text
x509 sha256=<64 hexadecimal digits>
```

Verify the thumbprint through a trusted channel before adding it. For example,
on a machine where the server certificate already validates, derive its
fingerprint with `openssl s_client -connect host:6697 -servername host` piped
through `openssl x509 -outform DER` and `sha256sum`. A certificate pin may need
updating when the server changes its certificate. Plain TCP remains available
for servers without TLS; do not send secrets over it. The default network
keeps one server's history at a time; add another network for a second server.

The command line launch remains available. Start the service with a distinct
service name and mount it in another terminal:

```rc
./ircfs ircfs tcp!irc.example.net!6667 nickname '#channel'
mkdir /mnt/o9irc
mount /srv/ircfs /mnt/o9irc
cat /mnt/o9irc/view/networks/default/status
cat /mnt/o9irc/view/networks/default/events
echo 'say hello' >> /mnt/o9irc/view/networks/default/input
./gui gui /mnt/o9irc
```

For a command line TLS connection, give a `tls!host!port` address and pass the
trusted-keys file after the optional history directory and byte limit:

```rc
./ircfs ircfs tls!irc.example.net!6697 nickname '#channel' $home/lib/o9irc 262144 $home/lib/o9irc/irc.example.net.keys
```

The view also accepts `join #channel`, `part [#channel] [reason]`,
`msg target text`, `notice target text`, `me action`,
`topic [#channel] [text]`, `mode target modes`,
`kick #channel nick [reason]`, `whois nick`, `away [message]`,
`invite nick [#channel]`, `nick newname`, `connect`, `disconnect`,
`reconnect`, and `quit` in `input`.
`profile<TAB>host<TAB>port<TAB>nick<TAB>channel<TAB>full name<TAB>tls<TAB>/absolute/path/to/trustedkeys`
saves a TLS profile; use `tcp` and an empty final field for plain TCP.
`connect<TAB>...` saves it and starts the connection. Existing five-field
profiles remain valid and use plain TCP. The Rio
GUI reads the conversation index and selected
conversation's topic, transcript, nick names, and modes from this mount, and
writes commands to `input`; it does not own a socket. Type plain messages in
its input line, or use the same slash commands as the terminal client
(`/join`, `/part`, `/msg`, `/notice`, `/me`, `/topic`, `/mode`, `/kick`,
`/whois`, `/away`, `/invite`, `/nick`, and `/quit`). Press Esc to close the
GUI. `events` remains a bounded snapshot of raw IRC lines, now with a stable
sequence prefix on each line; `eventseq` reports its retained range and lets a
client resume without silent loss. The GUI has a
per-network tree, switchbar, conversation, and nick list. Each network is a
root row showing its display name and status; its channels and `@nick` queries
are indented below. Click a root to show that network's status view, or a
conversation to switch network and conversation. A plain message goes to the
selected channel or person. Click the Menu label or press mouse button 3 to
open a native Rio menu. Its Join, Nick, and Message options fill the command
line; clicking a nick also starts a private message. The **network...** submenu
offers Add, Edit, Connect, Disconnect, Remove, Next network, and Cancel; Add
opens an empty setup form and Edit prefills from the selected network's
profile. Status, channel, and query scroll positions are kept per network.
Drag over chat text with mouse button 1 to select it. Mouse button 2 copies the
selection to Rio's `/dev/snarf`; the native menu also has Copy selection.
Use the mouse wheel, PgUp/PgDn, or Home/End over the conversation to read older
messages. Each 9P `transcript` remains plain text, while the service saves a
compressed archive for each server and conversation under
`$home/lib/o9irc/networks/<id>`.
The transcript wraps at pixel measured word boundaries; selecting across a
wrapped line still copies the original plain text. Long channel labels and
topics scroll within their bars while the GUI is open.
The archive has a default limit of 262144 bytes **after compression**. On
overflow, the service removes the oldest complete lines until the compressed
archive fits. Each conversation's `historypath` and `historystatus` files show
the archive location and whether saving succeeded. A private index lets the
service reload channel and private message archives after a restart.

`events` and `statuslog` lines are published as `seq<TAB>line`, where `seq` is
a per-network number that only increases. `eventseq` and `statusseq` contain
`base<TAB>next`: `base` is the oldest line still retained and `next` is the
newest number handed out. A client polls that small file, remembers its last
`seq` as a cursor, and rereads the snapshot only when `next` moves. If `base`
has advanced past the cursor, the client has missed lines and must reload the
transcript; the transcript is the durable history. The two streams have
independent counters because they hold different lines and evict separately.
The service persists both high-water marks in `<network>/event.seq`, reserving
numbers in blocks, so a restart never reuses an id even though the in-memory
snapshots start empty. A client that outlives a restart therefore sees a gap
and reloads, rather than receiving old numbers with new content. The GUI polls
the two cursors and strips the `seq<TAB>` prefix before display.

Set `o9irchistorydir` and `o9irchistorybytes` before starting `o9irc-start`
to change the directory and compressed byte limit. The byte limit accepts
4096 through 1048576; set it to `0` to disable disk history. For example:

```rc
o9irchistorybytes=131072
o9irc-start 'tcp!irc.example.net!6667' nickname '#channel'
```

These settings take effect when a new service starts; an already running
service keeps its current settings. History files are private to the 9front
user and the GUI never reads the compressed format directly.
The service hosts up to eight networks: the permanent `default` network and up
to seven added networks. An added network gets a stable id from the server host
(`irc.libera.chat` becomes `libera`, `irc.oftc.net` becomes `oftc`, an address
becomes `192-168-1-182`), with `-2`, `-3`, and so on on collision. Write
`add<TAB>host<TAB>port<TAB>nick<TAB>channel<TAB>name<TAB>transport<TAB>trust`
to `/view/network` to add one, `remove<TAB>id` to stop and remove it,
`rename<TAB>id<TAB>name`, or `select<TAB>id`. `/view/selected` is readable and
writable, so a client can follow another client's selection. Removal keeps the
network's profile and history on disk; adding the same id again reuses them.
Each network lives in `$home/lib/o9irc/networks/<id>/`; the first start copies
the old flat `$home/lib/o9irc/connection` and history files into
`networks/default/` and leaves the originals alone. An interrupted copy is
retried on the next start. Added networks remember
whether to reconnect in `autoconnect`; the default network never auto-connects
from that file, so the idle launcher and command-line behaviour stay unchanged.
In the GUI, the native menu's **network...** entry offers add, edit, connect,
disconnect, remove, next network, and cancel; the status line shows the active
network name.

The number of channels and private
conversations defaults to 256 and can be set with
`o9ircmaxconversations` (1 through 1024) before starting the service.
The outbound pacer sends two lines per second with a burst of five by default;
`o9ircratelimit` (1 through 20) and `o9ircrateburst` (1 through 50) override
that. `queue` shows how many frames are waiting. The top-level `knownusers`
file lists every nick seen with its user, host, account, and away state.

The service reconnects on its own. `status` moves through `disconnected`,
`connecting`, `connected`, `reconnecting`, and `closed`; `lasterror` shows the
last failure and `nextattempt` is the Unix time of the next dial. Backoff
starts at one second, doubles to one minute, and includes a little jitter.
`o9ircmaxattempts` caps consecutive failures (`0`, the default, means retry
forever). A successful `001` resets the backoff and rejoins channels that are
still marked joined. The service sends `PING` after 60 seconds of silence and
treats 120 seconds without any server line as a dead link. Write `connect`,
`disconnect`, or `reconnect` to `input` to control the supervisor by hand. See
[DESIGN.md](DESIGN.md) for the view layout and next steps.

Next steps: unread counts and persisted read marks.

To run the protocol test from Linux, use a local 9front disk image with o9c
installed:

```sh
python3 test/test_irc_qemu.py /path/to/9front.img
python3 test/test_ircfs_qemu.py /path/to/9front.img
O9IRC_TEST_CURSORS=1 python3 test/test_ircfs_qemu.py /path/to/9front-with-current-o9c.img
O9IRC_TEST_SETUP=1 O9IRC_VM_ARCH=amd64 python3 test/test_ircfs_qemu.py /path/to/9front-with-current-o9c.img
O9IRC_TEST_SETUP=1 O9IRC_TEST_TLS=1 O9IRC_VM_ARCH=amd64 python3 test/test_ircfs_qemu.py /path/to/9front-with-current-o9c.img
O9IRC_TEST_TLS_CLI=1 O9IRC_VM_ARCH=amd64 python3 test/test_ircfs_qemu.py /path/to/9front-with-current-o9c.img
O9IRC_TEST_NICK_CONFLICT=1 python3 test/test_irc_qemu.py /path/to/9front.img
O9IRC_TEST_NICK_CONFLICT=1 O9IRC_NO_HISTORY=1 python3 test/test_ircfs_qemu.py /path/to/9front.img
python3 test/test_gui_mock_qemu.py /path/to/9front-with-current-o9c.img
python3 test/test_gui_mouse_qemu.py /path/to/graphical-9front-with-current-o9c.img
O9IRC_SETUP_ONLY=1 O9IRC_VM_ARCH=amd64 python3 test/test_gui_mouse_qemu.py /path/to/graphical-9front-with-current-o9c.img
O9IRC_SETUP_ONLY=1 O9IRC_SETUP_TLS=1 O9IRC_VM_ARCH=amd64 python3 test/test_gui_mouse_qemu.py /path/to/graphical-9front-with-current-o9c.img
O9IRC_MEMORY_ONLY=1 python3 test/test_gui_mouse_qemu.py /path/to/graphical-9front-with-current-o9c.img
O9IRC_STRESS_COUNT=200 python3 test/test_ircfs_qemu.py /path/to/9front-with-current-o9c.img
```

### Tests on an existing VM

`test/test_irc_qemu.py`, `test/test_ircfs_qemu.py`,
`test/test_filetree_spike_qemu.py`, `test/test_networks_qemu.py`,
`test/test_migration_qemu.py`, and `test/test_gui_mock_qemu.py` can run
against an already-running 9front VM that serves vtfs. Set `O9IRC_VM_VTFS` to
its host
and port, and `O9IRC_HOST_ADDR` to this host's address that the guest can
dial. The fake IRC server binds there, and the guest fetches files from a
short-lived HTTP server on it with `hget`, so `webfs` must run in the guest.
The attach token comes from `O9IRC_VM_VTFS_TOKEN` or
`O9IRC_VM_VTFS_TOKEN_FILE`, else p9client's defaults. No image argument is
needed.

```sh
O9IRC_VM_VTFS=192.168.1.116:15645 O9IRC_HOST_ADDR=192.168.1.182 O9IRC_VM_VTFS_TOKEN_FILE=$HOME/.config/vtfs/tokens/vm5 python3 test/vm_guest.py setup
O9IRC_VM_VTFS=192.168.1.116:15645 O9IRC_HOST_ADDR=192.168.1.182 O9IRC_VM_VTFS_TOKEN_FILE=$HOME/.config/vtfs/tokens/vm5 python3 test/test_irc_qemu.py
O9IRC_VM_VTFS=192.168.1.116:15645 O9IRC_HOST_ADDR=192.168.1.182 O9IRC_VM_VTFS_TOKEN_FILE=$HOME/.config/vtfs/tokens/vm5 python3 test/test_ircfs_qemu.py
O9IRC_TEST_CURSORS=1 O9IRC_VM_VTFS=192.168.1.116:15645 O9IRC_HOST_ADDR=192.168.1.182 O9IRC_VM_VTFS_TOKEN_FILE=$HOME/.config/vtfs/tokens/vm5 python3 test/test_ircfs_qemu.py
O9IRC_VM_VTFS=192.168.1.116:15645 O9IRC_HOST_ADDR=192.168.1.182 O9IRC_VM_VTFS_TOKEN_FILE=$HOME/.config/vtfs/tokens/vm5 python3 test/test_filetree_spike_qemu.py
O9IRC_VM_VTFS=192.168.1.116:15645 O9IRC_HOST_ADDR=192.168.1.182 O9IRC_VM_VTFS_TOKEN_FILE=$HOME/.config/vtfs/tokens/vm5 python3 test/test_networks_qemu.py
O9IRC_VM_VTFS=192.168.1.116:15645 O9IRC_HOST_ADDR=192.168.1.182 O9IRC_VM_VTFS_TOKEN_FILE=$HOME/.config/vtfs/tokens/vm5 python3 test/test_migration_qemu.py
O9IRC_VM_VTFS=192.168.1.116:15645 O9IRC_HOST_ADDR=192.168.1.182 O9IRC_VM_VTFS_TOKEN_FILE=$HOME/.config/vtfs/tokens/vm5 python3 test/test_gui_mock_qemu.py
O9IRC_VM_VTFS=192.168.1.116:15645 O9IRC_HOST_ADDR=192.168.1.182 O9IRC_VM_VTFS_TOKEN_FILE=$HOME/.config/vtfs/tokens/vm5 python3 test/vm_guest.py cleanup
```

Setup builds a private o9c toolchain in the guest under
`/tmp/o9irc/toolchain/<objective-9c commit>-<libtab commit>` from
objective-9c's committed tree. `O9IRC_TOOLCHAIN_REF` selects the revision
(default `objective-9c-v0.4.0`, the released compiler the project targets);
`OBJECTIVE_9C_REPO` and `VTFS_REPO` locate the repositories (default next to
this one). An installed toolchain is reused, and the tests run setup
themselves. On a live-CD guest it is lost on reboot and rebuilt by the next
run. Since o9c 0.3.1 spawned tasks share one proc; blocking reads, dials, and
sleeps therefore run in libthread I/O procs (`ioproc(2)`).

Each run uses its own vtfs session with a private namespace. Files written
under `/tmp` land in `/tmp/o9irc/run`, `$home` is `/tmp/o9irc-home`, and
services are posted as `/srv/o9irct-<name>`. Afterwards the harness kills the
processes started in that namespace and their note groups, removes
`/tmp/o9irc/run` and `/srv/o9irct-*`, and frees the session.
`vm_guest.py cleanup` does the same after an interrupted run. Only one run at
a time per VM. The toolchains are kept.

Remote mode does not configure the guest network and does not support
`O9IRCFS_EXPORT_BINARIES`. The GUI tests still need a local graphical image,
except `test_gui_mock_qemu.py`, which can draw into a drawrec display on the
remote VM as described next.

#### GUI mock test with a drawrec display

On a remote VM with no graphics adapter, `test/test_gui_mock_qemu.py` can
draw into drawrec instead of skipping its draw probes. Set `O9IRC_DRAWREC`
to a drawrec checkout (it must contain `harness/drawrec.py` and
`devsrv/drawsrv`), optionally `O9IRC_DRAWREC_PORT` (default `17010`), and
`O9IRC_HOST_ADDR` to this host's address that the guest can dial, as in the
remote commands above. The test starts `drawsrv` on that address and port,
mounts it in the guest under the run's own `/tmp` root, and runs each probe
with `bind -b` so the recording devices come first in `/dev` while the
session's own `/dev` stays untouched.

```sh
O9IRC_DRAWREC=$HOME/Repo/drawrec O9IRC_VM_VTFS=192.168.1.116:15645 O9IRC_HOST_ADDR=192.168.1.182 O9IRC_VM_VTFS_TOKEN_FILE=$HOME/.config/vtfs/tokens/vm5 python3 test/test_gui_mock_qemu.py
```

The run keeps stills, the recording log, a replay check that every still is
byte-identical to its replay, and MP4/GIF videos in `O9IRC_DRAWREC_OUT` (default: a new directory under
the drawrec checkout's `.scratch/o9irc/`), and prints their paths on the `O9IRC UI MOCK drawrec:` line.
`drawsrv` listens only while the test runs and serves no host files: it
carries only draw, mouse, console, cursor, snarf, and label messages over
9P. Without `O9IRC_DRAWREC` the test behaves as before and skips its draw
probes on the remote VM.

`test/test_drawrec_display.py` checks the adapter's rc lines locally, without
a VM or drawsrv:

```sh
python3 -I test/test_drawrec_display.py
```

Host-side logic checks run without QEMU. They need plan9port and a host build
of objective-9c's runtime:

```sh
O9_HOST_BUILD=/tmp/o9host sh ../objective-9c/tools/host_test.sh
O9_HOST_BUILD=/tmp/o9host python3 test/host_logic.py
```

The second command transpiles the real GUI, protocol, and history modules with
`o9c --no-facade`, links objective-9c's host runtime, and checks input/profile
helpers, the zlib history roundtrip, and transcript wrapping and hit testing.
It also runs `test/check_task_lifetime.py`, which rejects a `Task.await()` left
without a matching close in long-running code.

The formal specs under `spec/` are checked by a small runner:

```sh
python3 test/check_specs.py
```

It needs z3, Java, and tla2tools.jar. z3 comes from `$Z3`, `PATH`, or
`~/.local/bin/z3`; the jar comes from `$TLA2TOOLS` or
`~/.cache/z3-tla-mcp/tla2tools.jar`. The runner checks `spec/*.smt2` with z3
and `spec/*.cfg` with SANY and TLC (deadlock checking on), using the expect
lines in each file. See [spec/README.md](spec/README.md) for the models,
properties, assumptions, and findings.

Spec changes also need retrieval evidence. `test/check_proof_gate.py` accepts
every spec whose hash matches `spec/evidence/baseline.json` and requires a
record under `spec/evidence/` for every new or edited `*.smt2`, `*.tla`, or
`*.cfg`:

```sh
python3 test/check_proof_gate.py            # audit and replay
python3 test/check_proof_gate.py --no-run   # evidence only
```

A record names the spec files, at least three distinct rag9p queries in
`proof_textbooks` or `z3_tla_docs`, and at least one hit (book and part) or an
explicit `{"none": "reason"}`. It must be added or updated with the spec
change, then the gate runs `test/check_specs.py`. The gate uses no network
access. Editing a grandfathered spec makes it need a record. See
[spec/README.md](spec/README.md) for the record format.

The IRC tests boot a temporary copy of the image, build the client inside
9front, and talk to a small IRC server on the host. They leave the source
image alone.
The mock UI test uses no IRC server. It compiles the GUI, mounts a fixed 9P
view with two networks (`default` and `libera`), and checks both networks'
status, conversations, transcripts, isolated input routing, connect/disconnect
writes, and selection. It runs locally or on an existing VM.
The setup mode checks typing into the Rio form and confirms its
Connect button writes the expected command. The mouse test uses a disposable graphical VM to check conversation switching,
scrollback, text selection, and copying into `/dev/snarf`. It removes its disk
and screenshots when it exits.
The memory mode samples GUI process size in the guest for 55 seconds and fails
if it grows by more than 1 MiB, catching timer loop leaks.

To inspect the GUI itself in a Rio terminal with synthetic data:

```rc
o9build test/mock_view.o9
o9build gui.o9
test/mock_view o9irc-mock </dev/null >/tmp/o9irc-mock.log >[2=1] &
mkdir /mnt/o9irc-mock
mount -c /srv/o9irc-mock /mnt/o9irc-mock
window -m gui gui /mnt/o9irc-mock
cat /mnt/o9irc-mock/view/networks/default/sent
```

The mock displays two networks: `default` has two channels and a private
conversation; `libera` has `#libera` and the `erin` query. Each network records
its input writes in its own `sent` file, and the root view records network
commands in `networksent`, so menu and keyboard behavior can be checked without
opening an IRC connection.

## dev9p install

The amd64 client, service, and GUI are installed under `/usr/scott/bin/amd64`
on dev9p. In a Rio terminal there, start the GUI and fill in Connection setup:

```rc
o9irc-start
```

The command line connection form is also available:

```rc
o9irc-start 'tcp!irc.example.net!6667' nickname '#channel'
```

The launcher posts `/srv/o9irc`, mounts it at `/mnt/o9irc` for the GUI, and
leaves the service running when the GUI closes. Running the launcher again
reopens the existing service. Replace the example address, nickname, and
channel with your IRC server details. The currently installed system `o9c`
on dev9p predates this app's 9P views; the app was built with a private current
toolchain. Its versioned compiler can be queried with `o9c-0.2.0-dev --version`.

Use `o9irc-start` for the normal session. It reopens the GUI for an existing
`/srv/o9irc` connection, so closing the window does not disconnect IRC.
An existing service keeps running its previous binary until it is restarted.
The connection setup form requires a service that exposes
`/mnt/o9irc/view/networks/default/profile`; if that file is absent, restart
the service when you are ready to drop the current IRC connection. Reopening
the GUI alone does not replace the service.
