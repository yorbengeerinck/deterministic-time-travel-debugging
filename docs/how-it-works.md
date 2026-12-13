# How it works

This document explains the whole system, from the kernel hooks that capture traffic to the coordinator that
replays the order of goroutines across services. It is long on purpose. Every mechanism is described together with
the reason it exists and the limit it has. Numbers come from measurements on the test machines (Debian 13 with
kernel 6.12.118 and Debian 12 with kernel 6.1.0-47); the development log in [development-log.md](development-log.md) summarises the history.

Contents

1. [The problem](#1-the-problem)
2. [The idea in one paragraph](#2-the-idea-in-one-paragraph)
3. [Architecture](#3-architecture)
4. [Recording: the eBPF recorder](#4-recording-the-ebpf-recorder)
5. [The side channel: messages from inside a service](#5-the-side-channel-messages-from-inside-a-service)
6. [From events to conversations: sessions_of](#6-from-events-to-conversations-sessions_of)
7. [Replaying one service](#7-replaying-one-service)
8. [Replaying a whole cluster](#8-replaying-a-whole-cluster)
9. [Who asked what: ownership of requests](#9-who-asked-what-ownership-of-requests)
10. [Time](#10-time)
11. [Go: clocks without libc](#11-go-clocks-without-libc)
12. [Background goroutines and the order of shared steps](#12-background-goroutines-and-the-order-of-shared-steps)
13. [TLS](#13-tls)
14. [The deterministic simulator and time travel](#14-the-deterministic-simulator-and-time-travel)
15. [What "identical" means and how it is tested](#15-what-identical-means-and-how-it-is-tested)
16. [Performance](#16-performance)
17. [Limits](#17-limits)
18. [Security](#18-security)
19. [Glossary](#19-glossary)

---

## 1. The problem

A race between two services is hard to debug because nothing about it is local. Service A reads a value from Redis,
service B reads the same value, both write back, and one update is lost. The bug depends on the interleaving of
messages from different processes, often on different machines, each with its own clock and its own threads. A
debugger or extra logging changes the timing and the race disappears.

For a single Linux process this problem is solved: `rr` records every non-deterministic input of the process and
replays it exactly. That approach does not stretch across a network. You cannot single-step five services, a broker
and a database together.

This project records the boundaries of each service (the bytes on its sockets, the time it reads, the order of
shared steps inside it) and replays every service again against that recording. If the replay sends the same bytes
in the same order and gets the same answers, the race happened again, and you can inspect it.

## 2. The idea in one paragraph

An eBPF program in the kernel records every byte that chosen processes send and receive on sockets, with a kernel
timestamp, without changing the services. A replay tool rebuilds the conversations per connection, starts the
services again, plays the clients from the recording, and puts a proxy between the services and their real
dependency (for example Redis). The proxy only lets requests through in the order of the recording, so the
dependency executes them in the same interleaving and the race happens again. The remaining sources of
non-determinism (the wall clock, which incoming request caused which outgoing request, and the order of goroutines
that share state) are recorded through small, opt-in hooks and fed back during replay. The result is compared byte
for byte with the recording, and every replay is checked with a negative control that must fail.

## 3. Architecture

```
                 recording                                        replay

  client ──► service A ──┐                         recorded    ┌──► service A (same binary) ──┐
  client ──► service B ──┼──► Redis               clients ────┤                               ├──► proxy ──► real Redis
                         │                                     └──► service B (same binary) ──┘    (order of
   eBPF recorder: every socket byte,                                                                the recording)
   accept/socket/close, fork, TLS plaintext,          stub (single-service mode) answers outgoing requests
   kernel TAI time, pid and thread id                 from the recording instead of a real dependency
        │
        ▼
   recording.bin  ──►  sessions_of()  ──►  conversations per connection  ──►  replay/replay.py / replay/replay_cluster.py
```

Components and files:

| Component | Files | Role |
|---|---|---|
| Recorder | `recorder/recorder.bpf.c`, `recorder/recorder.c`, `recorder/Makefile.rec` | eBPF program and loader; writes `.bin` recordings |
| Record reader | `replay/recfile.py` | Parses the binary format, merges the clock file |
| Conversation builder | `replay/replay.py: sessions_of` | Turns events into connections with ordered segments |
| Single-service replay | `replay/replay.py` | Replays one service against a stub and recorded clients |
| Cluster replay | `replay/replay_cluster.py` | Replays several services against a real dependency through an ordering proxy |
| Clock shim | `replay/replay_clock.c` | `LD_PRELOAD` library for the wall clock (record and replay) |
| Go overlays | `integrations/go_clock/`, `integrations/go_clock/bg/` | `go build -overlay` patches for `net/http` and `time` |
| Plaintext tags | `replay/node_tag.js`, `integrations/tls_go_java/`, `integrations/tls_java_agent/` | Report TLS plaintext and request ownership from inside a service |
| Simulator | `simulator/dtr.py`, `simulator/scenario.py`, `simulator/demo.py`, `simulator/trace_player.py` | Fully deterministic simulation with time travel |

## 4. Recording: the eBPF recorder

### 4.1 Usage

```
./recorder [-n] [-p NAME]... [-s LIBSSL] output.bin
```

| Option | Meaning |
|---|---|
| `-n` | Record only lengths and times, no content |
| `-p NAME` | Follow processes with this name (`/proc/PID/comm`, at most 15 characters). `NAME*` matches a prefix. Repeatable up to 32 names. Replaces the default list, so include the dependency too (for example `-p redis-server`) |
| `-s PATH` | The libssl to attach TLS uprobes to (default: the system libssl; `""` disables TLS capture) |

Stop with Ctrl+C. On exit the recorder prints, per process name, how many messages it recorded, warns when a name
recorded nothing, and reports how many events were dropped because the ring buffer was full. A forgotten `-p` is
therefore visible at recording time.

Build requirements: clang, bpftool, libbpf and a kernel with BTF (`/sys/kernel/btf/vmlinux`). `make -C recorder -f Makefile.rec`
generates `vmlinux.h`, compiles the eBPF object, generates the skeleton and links `recorder`.

### 4.2 Which processes are followed

The recorder compares the process name of the **main thread** (the thread group leader) against the list given with
`-p`. Using the leader's name matters: Java accepts connections in a thread called `HTTP-Dispatcher`, and gunicorn
renames its worker processes. Matching on the leader catches all threads of a process, and the prefix form (`NAME*`)
catches processes that rewrite their name.

### 4.3 The record format

Every record is a fixed 40-byte header followed by `datalen` bytes of content:

```
offset  type  field     meaning
0       u64   tai       kernel TAI time in nanoseconds (one clock for every process on the host)
8       u32   pid       process id (host namespace)
12      u32   tid       thread id
16      s32   fd        file descriptor of the socket
20      u32   kind      event kind, see below
24      s64   len       length of the operation (bytes, or a kind-specific value)
32      u32   datalen   number of content bytes that follow (at most 8192)
36      u32   pad
```

Event kinds:

| kind | name | meaning |
|---|---|---|
| 1 | send | bytes written to a socket |
| 2 | recv | bytes read from a socket |
| 3 | accept | a new incoming connection (the server side) |
| 4 | socket | a new outgoing socket (the client side) |
| 5 | close | the socket was closed |
| 6 | clock | written once by userspace: the offset between the wall clock and TAI |
| 7 | fork | a new child process: `pid` is the child, `len` is the parent |
| 8 | tls | from now on this connection carries TLS; what follows is decrypted content |
| 9 | time | a wall clock read recorded by the clock shim (`len` = the value) |

`len` larger than `datalen` means the content was truncated. The replay marks such a connection as incomplete and
never reports it as identical. `recfile.read_bin()` reads a recording, appends the records of `recording.bin.clock`
when that file exists (the clock shim, section 10), and sorts everything by TAI time.

TAI is used instead of the wall clock because it does not jump with NTP corrections or leap seconds, and it is the
same clock for every process on the host. Across hosts it is only as good as the clock synchronisation (section
8.6).

### 4.4 The hooks and why each one was chosen

The recorder uses `fexit`/`fentry` programs (BPF trampolines) wherever it can. A trampoline sees the arguments and
the return value in one probe, so there is no enter/exit pair and no per-task storage. More importantly, a
trampoline only costs something when its function runs. A syscall tracepoint, by contrast, switches every process on
the system onto the slow syscall path (measured: about 30 ns extra per syscall for the whole machine, even for
processes that are not recorded).

| Hook | Captures | Why this hook |
|---|---|---|
| `fexit/__x64_sys_socket`, `__x64_sys_accept4`, `__x64_sys_accept` | New sockets | Remembers `(pid, fd)` in the `socks` map, only for followed processes |
| `fentry/__x64_sys_close` | Closing | Forgets the socket and emits a close event |
| `fexit/sock_write_iter`, `fexit/sock_read_iter` | `read()` and `write()` on sockets | Runs only for sockets. `ksys_read`/`ksys_write` ran for every file and pipe on the system and cost about 0.1 µs per syscall even with an immediate return. The fd and buffer come from the syscall registers of the thread (`bpf_task_pt_regs`); only a real `read`/`write` counts so `readv`, io_uring and splice are not double counted |
| `fexit/__sys_sendto`, `fexit/__sys_recvfrom` | `send`, `recv`, `sendto`, `recvfrom` | One probe has the arguments and the result |
| `fexit/__x64_sys_writev`, `readv`, `sendmsg`, `recvmsg` | Scatter/gather I/O | Each iovec element becomes its own event; the replay glues them back together. Node answers HTTP with `writev`; before this hook existed the replay wrongly reported "identical" with nothing compared, which is why the verdict now requires that everything was compared |
| `fexit/__x64_sys_sendmmsg`, `recvmmsg` | Multi-message I/O | Per message the bytes from `msg_len` and its iovecs, up to 64 messages per call |
| `tp_btf/io_uring_submit_req` (6.4+) or `io_uring_submit_sqe` (older) | io_uring submissions | The loader attaches only the variant the kernel has |
| `tp_btf/io_uring_complete` | io_uring SEND and RECV completions | The bytes come from the buffer of the request, the socket from the socket object (not the fd number), and the process from the socket, so it also works when a kernel worker completes the request |
| `kprobe/fd_install` | New fds created by io_uring (accept, socket) | Fires for every new fd, so it only counts when the thread is inside `io_uring_enter` (checked through `orig_ax`, which still holds the syscall number during task_work) or is an `iou-` worker. A hook on every syscall would have cost 0.3 µs per syscall system-wide |
| `tp_btf/sched_process_fork` | Forking services | The child inherits the followed sockets of the parent |
| `tp/sched/sched_process_exec` | exec | After exec it is another program; inherited sockets are no longer followed |
| `tp/sched/sched_process_exit` | Exit without close | Prevents the socket table from filling up with one process per request |
| uprobes and uretprobes on libssl | TLS plaintext | See section 13 |

Data path: an event is built in a per-CPU scratch buffer (an 8 KB event does not fit on the 512-byte BPF stack) and
copied into a 32 MB ring buffer. Userspace polls the ring buffer every 10 ms instead of being woken up per event.
Two changes made the recorder fast enough to use: writing binary records instead of formatting text in userspace,
and not waking userspace for every event (from 1824 percent overhead in the worst case down to 145 percent, then to
about 30 percent with the trampolines; see section 16).

### 4.5 Limits of what is captured

- At most 8192 bytes of content per event. Larger writes are truncated (`len > datalen`) and the connection is marked
  incomplete.
- At most 8 iovec elements per `writev`/`sendmsg`; more counts as truncated.
- At most 64 messages per `sendmmsg`/`recvmmsg`. 128 makes the program too large for the verifier. Beyond 64 the
  recorder writes a marker so the recording counts as incomplete instead of being silently cut.
- io_uring: SEND, RECV, accept, connect, multishot accept and recv, and ring-provided buffer groups with `bgid < 64`
  are covered. Not covered: SENDMSG/RECVMSG through io_uring, legacy `PROVIDE_BUFFERS`, buffer groups with
  `bgid >= 64`, and task_work that runs on the return of a syscall other than `io_uring_enter`.
- On fork only fds below 16384 are inherited.
- The process name list holds at most 32 names.

### 4.6 Kernel compatibility

The program uses CO-RE (compile once, run everywhere): structure offsets are resolved against the kernel's BTF at
load time (`bpf_core_field_offset`). Two differences between 6.1 and newer kernels needed explicit handling: the
io_uring submit tracepoint was renamed in 6.4, and before 6.4 buffer groups with `bgid < 64` live in a plain array
`ctx->io_bl` instead of the xarray `io_bl_xa`. Both paths exist in the program and the loader picks the one the kernel
has. Tested on 6.12.118, 6.1.0-47 and (in an earlier version) 6.18 under WSL2.

## 5. The side channel: messages from inside a service

Some information cannot be seen at the socket level: the plaintext of TLS in programs that do not use libssl on the
socket, which incoming request caused an outgoing write in an event loop, and the time a Go program reads. For these,
small opt-in hooks inside the service send short UDP datagrams to `127.0.0.1:9` (the discard port) during recording.
Nobody listens there; the point is that the recorder sees the `sendto` like any other traffic of the process and
stores it with the same TAI clock, the same pid and the same thread id. During replay the same hooks send to
`DTR_TAG_ADDR`, where the replay tool listens live.

| Message | Sent by | Meaning |
|---|---|---|
| `DTRHELLO` | node_tag.js, Go labels | Warm-up; also tells the replay that this service labels during replay |
| `DTRTAG <out fd> <out port> <in fd> <client port>` | node_tag.js, Go tag, Java agent | The next write on the outgoing socket is done for the incoming request of that client |
| `DTRTLS <fd>` | TLS tags | This connection is TLS; the encrypted handshake before it is discarded |
| `DTRPLAIN R\|S <fd> <len>\n<bytes>` | TLS tags | Decrypted bytes received (R) or sent (S) on that connection, in chunks of at most 7000 bytes |
| `DTRCLK <fd> <sec> <nsec> <mono>` | Go `time` overlay | A clock value read by application code while serving that connection |
| `DTRCLK bg<id> <sec> <nsec> <mono>` | Go `time` overlay | A clock value read by background goroutine `id` |
| `DTRSYNCB b<id>` or `DTRSYNCB c<fd>` | Go `time` overlay | Begin of a shared step (a "turn") by a background goroutine or a connection |
| `DTRSYNC b<id>` or `DTRSYNC c<fd>` | Go `time` overlay | End of that turn |

Practical details that each cost a bug before they were right:

- The UDP socket is **unconnected** and uses `sendto`. A connected UDP socket receives ICMP port unreachable from the
  discard port and then returns `ECONNREFUSED` on every second send, so labels silently disappeared.
- The very first send of an unbound UDP socket was not recorded, hence the `DTRHELLO` warm-up.
- `DTRTAG` must come after the bytes it labels have been sent (the S chunk for TLS), otherwise the replay cannot
  attach the label to a write.
- A lost datagram must never stop the service: every send ignores errors.

## 6. From events to conversations: sessions_of

`replay.sessions_of(events, pid, extra=None)` turns the flat, time-sorted list of events into the conversations of
one process and its children. A conversation (a "session") is a dictionary:

```
{
  "dir": "in" | "out",          # accepted by the service, or opened by it
  "segs": [(kind, bytes, tai)], # alternating send/recv segments
  "complete": bool,             # False if any event was truncated
  "start": tai,                 # time of accept/socket
  "tls": bool, "plain": bool,   # TLS, and whether the content is decrypted plaintext
  "owner": {segment: start},    # for outgoing requests: which incoming request caused it
  "reads": {...}, "clock": [...], "idx": n
}
```

How it is built:

- **Family.** The pid and every child forked from it (fork events) form the family. A pid that is reused by an
  unrelated process leaves the family. Inherited sockets are the same connection on both sides: what the parent and
  the child do on it is merged.
- **Segments.** Consecutive events in the same direction are concatenated into one segment. It therefore does not
  matter how a service splits its bytes over write calls: one `write` of 100 bytes and ten writes of 10 bytes give the
  same segment. This is what makes the replay protocol independent. HTTP, the Redis protocol, PostgreSQL and FastCGI
  are all just alternating byte segments.
- **Close.** A close event removes the fd from the open table, so a reused fd number starts a new conversation.
- **TLS.** A `tls` event or a `DTRTLS` message clears the segments recorded so far on that connection (the encrypted
  handshake) and marks it as TLS. `DTRPLAIN` content replaces the encrypted kernel bytes.
- **Netlink.** An outgoing netlink conversation (the JVM asking for network interfaces) is not a dependency and is
  dropped: its first message starts with a netlink header whose length field equals the message length.
- **Ownership.** Section 9.
- **Go clock values.** `DTRCLK <fd>` values are attached to the connection with that fd. `DTRCLK bg<id>` values are
  collected per background goroutine.
- **Turns.** `DTRSYNCB`/`DTRSYNC` markers produce the recorded order of shared steps (section 12).
- **Index.** The resulting list is sorted by start time and every session gets `idx`, its position in that list. The
  replay and the Go overlay use this index to identify a connection, because port numbers differ between recording
  and replay.

## 7. Replaying one service

```
python3 replay/replay.py recording.bin --pid PID --cmd "command {port}" [--env NAME=value] [--match order|content] \
    [--free TEXT] [--shim ./replay_clock.so] [--port N]
```

The service runs again for real. Everything around it comes from the recording:

- **Incoming connections** (the service accepted them): the replay acts as the client. It connects, sends what the
  service received, reads what the service sends and compares it with the recording.
- **Outgoing connections** (the service opened them): a stub listens on a port that the service is told to use
  (`--env REDIS_PORT={stub}`). It compares what the service sends with the recording and answers with what the
  service received in the recording. No real dependency is needed.

### 7.1 Matching outgoing connections

- `--match order` (default): the k-th outgoing connection of the replay is the k-th of the recording. Strict, and
  every difference shows, but a connection pool that opens connections in a different order breaks it.
- `--match content`: every request gets the recorded answer to the same request bytes, whichever connection it
  arrives on. Incoming connections are then fired concurrently with the same relative start times as in the
  recording, so the service sees the same concurrency (and opens as many pool connections). Equal requests are
  served in recording order, or to their owner when ownership is known.
- `--free TEXT`: requests containing TEXT (for example the `CLIENT SETINFO` handshake of a Redis pool) may occur more
  or fewer times than in the recording. How many connections a pool opens depends on thread scheduling and is not
  reproducible.

### 7.2 Order of incoming connections

Incoming connections are replayed one by one in the order in which the service **answered** them
(`served_order`), not the order in which it accepted them: Go does not always answer in accept order. When the service
has recorded turns for every connection (section 12) they are replayed in **turn order** instead (`turn_order`). The
reason is subtle: an HTTP response is flushed after the handler returns, so a later handler can overtake an earlier
one at the socket. In answer order a request could then wait for a turn that belongs to a request that has not been
sent yet. This was found as a rare hang (one in many runs) and fixed by ordering on turns.

### 7.3 Startup

The service is started with the replay's environment and the replay waits until it listens on its port
(`wait_started`, up to 10 s). If it exits first, the replay prints its stderr and stops. This replaced a fixed 1.5 s
sleep that occasionally reported a failure without the reason.

### 7.4 The verdict

The replay prints, per direction, how many segments were compared and how many differ, with the first differing bytes
of each difference. The final line is `OUTGOING IDENTICAL/DIFFERS, INCOMING IDENTICAL/DIFFERS`. "Identical" requires
that everything was replayed and compared: a recording with no answers, or a replay that stopped early, is never
identical. A stopped service, a truncated recording and undecrypted TLS are reported explicitly.

## 8. Replaying a whole cluster

```
python3 replay/replay_cluster.py rec_host1.bin [rec_host2.bin ...] \
    --service "PID=command {port}" --service "PID2=command {port}" \
    --dep 127.0.0.1:6379 --dep-env REDIS_PORT [--dep-pid PID] \
    [--concurrent] [--free TEXT] [--mask REGEX] [--init CMD] [--check CMD] [--shim PATH]
```

All services run again at the same time against their **real** shared dependency. Between each service and the
dependency sits a proxy. The proxy

1. checks that the service sends the request it sent in the recording (bytes, protocol independent);
2. lets the requests of all services through only in the order of the recording, so the dependency executes them in
   the same interleaving: the race between services happens again;
3. compares the answers of the real dependency with the recording, so diverging state becomes visible.

`--init` sets the initial state of the dependency (the recording does not contain it), `--check` prints the final
state. The final line is `CLUSTER-REPLAY IDENTICAL` or `CLUSTER-REPLAY DIFFERS (n differences)`.

### 8.1 The Sequencer

All outgoing requests of all services are sorted by time into one global list of `(service, sequence number)`. The
`Sequencer` knows which entry is next. A proxy thread that receives request k of service S waits until `(S, k)` is
next, forwards it, and only then advances the Sequencer. The order of these two steps matters: a version that forwarded
the answer before counting could let the service answer its client before the count, and print "232 of 233" on a slow
machine although every answer was right.

The Sequencer can never hang silently. If there is no progress for 20 seconds, the missing requests are skipped and
reported (`skipped: recording position ...`). A request that arrives after its turn was skipped is let through
immediately and counted as late. A skip always makes the verdict DIFFERS.

### 8.2 Claims: requests on any connection

A service may open several connections to the dependency (a pool, or one connection per request). The proxy does not
assume which connection carries which request. `Claims` holds all recorded requests of a service, and every incoming
buffer is matched against them by content: when the bytes are exactly a request that is not yet claimed, it is claimed
and gets its recorded position. When more bytes are needed the proxy keeps reading. Equal requests (the same bytes)
go to their owner when ownership is known (section 9), otherwise to the oldest unclaimed one.

### 8.3 Concurrency

Without `--concurrent`, incoming client requests of a service are replayed one after another. With `--concurrent`
(services with threads) they are fired overlapping, as in the recording. A request is only released when the service
has made as many dependency requests as it had made when that request arrived in the recording (`release_points`).
This time-based gate keeps the replay from sending a request too early, for example a conditional `SET` that only
happens if an earlier `GET` returned a certain value.

### 8.4 Comparing answers to clients

Without the clock shim only the bodies of the answers are compared, because headers like `Date` depend on the wall
clock. With `--shim` the full answers including headers are compared byte for byte. When answers differ, the replay
also reports how many bodies really differ and whether the same bodies were only distributed over different
connections (the symptom of a missing owner).

### 8.5 Masks

`--mask REGEX` removes bytes that are random in every run before comparing answers from the dependency, for example the
session key PostgreSQL sends in BackendKeyData: `--mask 'K\x00\x00\x00\x0c.{8}'`.

### 8.6 Several hosts

Give one recording per host. The global order then comes from TAI times of different machines and is only as good as
NTP (milliseconds). In a test right after a reboot the order was wrong in 6 places and the replay failed. The fix is
to record the dependency too and pass `--dep-pid`: `with_dep_times` replaces every send time by the time the
dependency **received** it, matched by conversation content, so the order comes from one clock. With `--dep-pid` the
same recording replayed identically.

## 9. Who asked what: ownership of requests

When two clients send the same request at the same time, the service sends two identical requests to Redis and gets
two different answers. During replay the proxy must give each answer to the right one, otherwise client 1 gets the
answer meant for client 2. This is the hardest part of the problem, and the solution depends on how the service is
built.

**Threads that serve one client at a time.** The recorder stores the thread id of every event. `note_owners` looks at
which incoming connection a thread was reading just before it wrote to the dependency, and records that connection as
the owner of the request. During replay the clock shim notes for which client a thread is sending, and the proxy uses
it (`owner_for`). This works for Python, Ruby, PHP, Perl, C and Java services where the thread that reads the request
also talks to the dependency.

**Hand-off between threads.** A Java server where a dispatcher thread reads the request and a worker thread talks to
Redis breaks the thread rule: the worker never read anything. Measured: 2 to 4 wrong bodies out of 200 with the shim.
Two fixes exist: let the worker read the request itself, or use the Java agent below, which labels every write.

**Event loops.** Node serves all requests in one thread, so the thread id says nothing. `replay/node_tag.js` (loaded with
`node --require ./replay/node_tag.js`) runs every HTTP request in an `AsyncLocalStorage` context. Promises, timers and socket
callbacks started by the handler inherit that context. When the service writes to another socket inside such a
context, the preload first sends a `DTRTAG` label. In the recording, `sessions_of` attaches every label to the last
not yet labelled send on that connection (an earlier version required the label within 5 ms and lost labels that came
5.4 ms later). During replay the labels arrive live in `Tags`, one queue per outgoing port, and every request consumes
the next label of its port. The replay only waits for labels (up to 2 s) when the service sent `DTRHELLO` in this
replay.

**Go.** The Go race demo sends a `DTRTAG` before every Redis write; the incoming fd comes from
`http.Server.ConnContext`. The TLS tag package (`integrations/tls_go_java/go/tag`) does the same for TLS services.

**Java.** `integrations/tls_java_agent/` is a `-javaagent` (JDK 21, using the ASM copy inside `java.base`) that hooks the TLS engine
and socket streams and sends one label per write on outgoing channels. One label per connection was not enough: a
`GET` and a `SET` on the same Redis connection got one label and the replay gave the `SET` answer to the `GET`.

**Node without any preload.** An experiment (`integrations/uv_coupling/`) attached uprobes to libuv inside the Node binary to infer
ownership without touching the service. It works for simple services where the outgoing connection is created inside
the client's read callback, and fails for a connection pool with uneven processing time (21 to 41 percent correct).
libuv knows which connection is being read, not which request is being served; the JavaScript async context does not
exist at that level. Conclusion: a general solution needs a signal that carries the async context, like
`AsyncLocalStorage`.

## 10. Time

A service that puts the time in its answer (a `Date` header, a timestamp in the body) answers differently in every
run. Two clocks matter:

- The **wall clock** (`CLOCK_REALTIME`, `gettimeofday`, `time`) is replaced during replay.
- The **monotonic clock** stays real. Programs use it for timeouts and sleeps, and replaying it would make them hang or
  spin.

### 10.1 The clock record

When the recorder starts it writes one `clock` record with the offset between the wall clock and TAI. The replay uses
it to convert recorded TAI times back to wall clock times.

### 10.2 The LD_PRELOAD shim (`replay/replay_clock.c`)

Built as `replay_clock.so` and loaded with `LD_PRELOAD`. It wraps `clock_gettime` (realtime variants),
`gettimeofday` and `time`.

**Replay** (`REPLAY_CLOCK_FILE`, set by the replay through `--shim`). The file is a table of int64 values that the
replay writes and the service maps with `mmap`:

```
slot 0                         the clock of the whole process
then per client port P         [counter, n, value 0 .. value 31]   (34 slots per port)
after the 65536 port blocks    per local port: the client port the service is sending for (0 = unknown)
```

A thread that reads from client port P gets the next recorded value of that client on every clock read; the last
value stays valid when they run out. Threads and forked children that serve different clients therefore each see
their own recorded times. When no clock reads were recorded, the replay sets the clock to the moment the service sent
its recorded answer.

**Recording clock reads** (optional, `RECORD_CLOCK_FILE=recording.bin.clock`). Every wall clock read of the service is
stored with value, pid, thread id and time, through a shared `mmap` with an atomic counter (no extra syscalls). It
costs less than half a microsecond per read and holds about one million reads; a full file is reported when it is
read. With recorded reads every request gets exactly the values it read, in order. Uprobes could not do this:
`time()` and `gettimeofday()` jump from glibc straight into the vDSO.

**OpenSSL.** OpenSSL reads the clock itself on every handshake. Those reads are excluded (by return address in libssl
and libcrypto) in both recording and replay. Otherwise the recorded values shift as soon as TLS behaves differently in
the replay, for example when TLS to the dependency is switched off.

**Owners.** The table after the port blocks records, for each local port, which client a thread is sending for. This
is how the proxy knows the owner of equal requests for threaded services (section 9).

### 10.3 Node's Date cache

Node caches the `Date` header and refreshes it on a timer, so even with the right clock a header can fall in the
neighbouring second. The replay writes the recorded `Date` second per client port into a file (`DateSlots`,
`DTR_DATE_FILE`) and `replay/node_tag.js` sets the header from it in `writeHead`. Measured afterwards: 500 threaded requests,
15 runs on two kernels, no `Date` difference.

## 11. Go: clocks without libc

Go reads the time through the vDSO directly, without libc, so the `LD_PRELOAD` shim never sees it. The solution is
`go build -overlay`: a JSON file that replaces or adds files of the standard library at build time, without changing
the application or the installed Go toolchain.

### 11.1 The Date header

`integrations/go_clock/server.go` and `integrations/go_clock/dtr_date.go` replace the `Date` header logic in `net/http`. During replay
(`DTR_DATE_FILE` set) the header comes from the recorded second per client port; otherwise it is the real clock.

### 11.2 time.Now() in application code

`integrations/go_clock/time_dtr/time.go.patched` changes one line in `time.Now()`: `runtimeNow()` becomes `dtrNow()`, defined in
the added file `dtr_clock.go`. The rules:

- Only reads made by application code count. `dtrAppCaller` walks the call stack and checks that the first caller
  outside package `time` is in package `main` (configurable with `DTR_CLOCK_PKG`). Clock reads inside the standard
  library (deadlines in `net`, for example) keep the real clock and do not consume recorded values.
- Clock values belong to a **connection**, not to a global order. `net/http` (patched `server.go`) binds the goroutine
  that serves a connection to it (`DtrBindConn`, with the fd and the client port) and unbinds it when the connection
  closes. An earlier version used one global order and swapped time values between concurrent requests.
- **Recording** (`DTR_TAG_ADDR` set): every read is sent as `DTRCLK <fd> <sec> <nsec> <mono>`.
- **Replay** (`DTR_CLOCK_SLOT_DIR` set by the replay): the replay writes the recorded values of each connection into
  `<dir>/<client port>` (`ClockSlots`), and the service returns them in order.

### 11.3 The goroutine id

The overlay maps goroutines to bindings by goroutine id. Go does not expose it. The first version parsed it from
`runtime.Stack`, which costs about 1 µs per call. The current version adds one file to the runtime through the
overlay, `runtime.DtrGoid()`, which returns `getg().goid` directly. A clock read in a goroutine that is not bound now
costs about 51 ns instead of 1.5 µs (a plain Go build: 43 ns).

## 12. Background goroutines and the order of shared steps

A goroutine that does not serve a connection (a ticker, a cache refresher, a batch writer) also reads the clock, and it
changes shared state that handlers read. Two things must be replayed: the values it reads, and the order in which it
and the handlers touch shared state.

### 12.1 A clock stream per goroutine

A background goroutine calls `time.DtrBindBg(id)` once. Its k-th clock read is value k of its own stream, independent
of other goroutines. Recording sends `DTRCLK bg<id>`; replay reads `<DTR_BG_DIR>/bg<id>`. If the replay reads more
values than were recorded, the overlay panics with a clear message instead of silently falling back to the real clock,
because that would hide a divergence.

### 12.2 Turns

Shared steps are wrapped in a turn:

```go
time.DtrSyncAuto(func() {
    t := time.Now()
    mu.Lock()
    ticks = append(ticks, tick{id, t})
    mu.Unlock()
})
```

The turn id follows from the goroutine: a background goroutine uses its bg id, a goroutine bound to a connection uses
`1000 + idx` of that connection. Inside a process, turns run one at a time under a local spin lock.

- **Recording:** the overlay sends `DTRSYNCB` before the step and `DTRSYNC` after it, inside the turn.
- **Replay, one service:** the replay writes the recorded sequence of turn ids into `DTR_ORDER_FILE`. A turn may only
  run when its id is the next one in the file; other goroutines yield (`runtime.Gosched`) until it is theirs. More turns
  than recorded is a panic, not a silent pass.

### 12.3 Why the turn key is the first outgoing I/O

Across services the recorded turns have to be merged into one order. Ordering by the end of each turn looks natural
but is wrong: turns of different processes overlap in the recording (each process only serialises its own turns), so
the end order can differ from the order in which their requests reached Redis. Ordering by the begin is wrong for the
same reason. The order that is actually authoritative is the order of the I/O. Each turn therefore gets as its key the
time of the **first outgoing send inside the turn** (found between its `DTRSYNCB` and `DTRSYNC` markers; within one
process turns do not overlap, so every send in that window belongs to the turn). `replay/replay_cluster.py` then converts that
send time to the time the dependency **received** the request (`with_dep_times`), because the dependency's Sequencer
orders on the dependency's clock. The first attempt used the service's send time and hung: two requests can arrive at
Redis in the opposite order of their send times.

### 12.4 The coordinator

With several services there is no shared memory to put a turn lock in. `SyncCoord` in `replay/replay_cluster.py` is a small UDP
server:

```
service ── WANT <svc> <id> ──►  coordinator
service ◄── GO <svc> <id>  ───  (only when (svc, id) is the next entry of the merged order)
service ── DONE <svc> <id> ──►  (the next entry may go)
```

The overlay (`dtrSyncCoord`) sends `WANT`, polls a non-blocking socket for `GO` (buffering a `GO` meant for another
goroutine of the same process), runs the step, and sends `DONE`. A process may have several goroutines waiting; the
coordinator hands out one turn at a time. If the next entry is not requested for 2 seconds it is skipped and reported,
like the Sequencer. Measured cost: about 156 µs per turn over the loopback.

### 12.5 Tested

Three services that increment a shared Redis counter from two background goroutines each (100 ticks per goroutine),
60 requests: 600 of 600 Redis requests in order, final value equal, all bodies identical. Without the order
(`--no-order`): all bodies differ. Two services with concurrent requests (`--concurrent`): identical.

## 13. TLS

### 13.1 libssl on the socket

For programs whose libssl reads and writes the socket itself (Python, PHP, Ruby, Perl, C, libpq, Redis, PostgreSQL),
the recorder attaches uprobes to `SSL_read`, `SSL_write`, `SSL_read_ex`, `SSL_write_ex`, and to the handshake and
shutdown functions. While a thread is inside an SSL function, what it reads or writes on a socket is encrypted: it is
not recorded, but the recorder remembers which fd belongs to that SSL object. The plaintext comes from the return of
`SSL_read`/`SSL_write`. The exit probe is attached before the entry probe, so a call can never enter without being
closed.

### 13.2 Programs without libssl on the socket

Node and Python asyncio use memory BIOs (the SSL object never touches the socket), Node's binary has no OpenSSL
symbols, Go has its own TLS implementation and Java uses JSSE. For these, a tag layer inside the process reports the
plaintext through the side channel (`DTRTLS`, `DTRPLAIN`):

| Runtime | How | Change to the service |
|---|---|---|
| Node | `replay/node_tag.js` preload; marks `_consumed` on the TLS handle so http reads through `data` | Start with `--require` |
| Go | `integrations/tls_go_java/go/tag`: `tag.Listener` and `tag.Client` wrap `tls.Conn` | Replace the listener and dial |
| Python asyncio | `sitecustomize` hook that patches `SSLProtocol`/`SSLObject` | One line in the handler |
| Java | `integrations/tls_java_agent`: `-javaagent` hooking `SSLEngineImpl` and `SSLSocketImpl` streams | Start with `-javaagent` |

All of them are pass-through unless enabled (`TAG=1` or the preload), so production behaviour does not change.

### 13.3 Replaying TLS

Incoming TLS connections are replayed with TLS: `connect_service` wraps the client socket with an SSL context that
does not verify the service's test certificate. Outgoing TLS: when the service starts a TLS handshake towards the stub,
the stub answers with TLS (`server_side_tls`, `TLS_CERT`/`TLS_KEY`), and the proxy can speak TLS to the real dependency
(`DTR_DEP_TLS=1`). A recording that contains TLS without decrypted plaintext is refused with an explanation
(`uses_tls`).

## 14. The deterministic simulator and time travel

Before the recorder existed the project started from the opposite direction: make the whole system deterministic. The
simulator in `simulator/dtr.py` is still part of the project and still useful.

- **One source of non-determinism.** A virtual clock, an event queue with a total order, and one seeded random number
  generator for latencies and randomness. Services are written against `send`, `timer` and `rng`. No threads, sockets
  or wall clock.
- **Trace.** Every executed event is appended to a trace. A recording is a JSON file with the seed, the scenario, a hash
  and the full trace.
- **Replay.** `replay()` runs the simulation again and compares every step with the recording. The first difference
  raises `DivergenceError` at that exact step, which means the code or the scenario changed.
- **Time travel.** The simulator takes checkpoints (a deep copy of state, queue and RNG state). `goto(n)` restores the
  nearest checkpoint before step n and replays forward. `back()` is `goto(n - 1)`. `run(invariant)` stops at the first
  step where an invariant breaks.
- **Why it is Heisenbug-free.** Tracing and checkpoints never touch the RNG and never change timing, so a run with a
  checkpoint on every step produces exactly the same trace as a run without checkpoints. The tests check that.

`simulator/scenario.py` contains a deliberate race: a coordinator times out an order and compensates it, a late `ok` arrives and
the order is committed anyway. `simulator/demo.py` searches for failing seeds (137 of 300 show the race), records one, replays it
and steps back to the message that flipped the order. `simulator/bpf_to_trace.py` and `simulator/trace_player.py` load real recordings into
the simulator, so `goto` and `back` work over a real timeline.

## 15. What "identical" means and how it is tested

**Identical** means: every recorded request was replayed in the recorded order, every compared byte matched, and
nothing was skipped. Every replay test is paired with a **negative control** that must fail, so a test that always
passes is impossible to miss:

| Control | Expected |
|---|---|
| Replay without the Go clock overlay | time values differ |
| Replay without the recorded order (`--no-order`) | the interleaving differs |
| Replay with more requests than recorded | the overlay panics |
| A modified service (stock minus 2 instead of minus 1) | the first difference is shown at `SET stock` |

Unit tests (after `sh flatten.sh`, in `_flat`: `python -m unittest test_replay test_dtr test_bg`): the record parser, conversation building, labels,
ownership, clock slots, the Sequencer, the coordinator, turn ordering and the simulator.

End-to-end regression (`integrations/go_clock/bg/regress_all.sh`, on a test machine with the recorder): proofs of concept for the
background clock, the cluster replay of a Go service, a Redis race sequentially and concurrently, two and three services
with a shared counter, concurrent requests over two services, and incoming TLS. Last run green on Debian 13 (kernel
6.12.118, two machines) and Debian 12 (kernel 6.1.0-47).

Coverage of the earlier language matrix (cluster replay identical with threads and 200 concurrent requests): Python,
Node, Go, Java, Ruby, PHP, Perl and C; forking servers (PHP per request, prefork Python, gunicorn, php-fpm); Redis
(also with TLS), memcached, PostgreSQL (also with TLS); one host and two hosts; up to 1000 requests.

## 16. Performance

Recorder, worst case (20,000 messages of 12 bytes on one connection, client and server on two machines):

| Version | Overhead |
|---|---|
| bpftrace, events as text | about 440 % |
| libbpf, JSON in userspace, wake-up per event | 1824 % |
| binary records, wake-up per event | 395 % |
| binary records, polling every 10 ms | 145 % |
| plus per-task storage kept instead of reallocated | 99 % |
| plus fexit trampolines | 83 % |
| fastest runs over 200,000 messages | about +30 % |

The floor of this approach (trampolines that return immediately) is about 25 to 29 percent in this worst case.

Realistic service (HTTP, SHA-256 over 512 KB per request, 2000 requests): the difference with and without the recorder
was within the noise of the measurement (1.4 to 1.8 percent over 15 alternating runs, and not measurable after the
trampoline change).

Processes that are not recorded pay nothing: `dd` with 4 million one-byte reads and writes took 1.11 s without and 1.11 s
with the recorder after moving from syscall tracepoints and `ksys_read`/`ksys_write` to socket-only trampolines.

Go clock overlay, per `time.Now()`:

| Case | Cost |
|---|---|
| plain Go | about 43 ns |
| overlay, goroutine not bound | about 51 ns |
| background goroutine | about 0.6 µs |
| background goroutine during recording | about 5 µs (one UDP datagram per read) |

## 17. Limits

- **Thread scheduling inside a service is not replayed.** Only what crosses the boundary (bytes, time, the order of
  explicitly marked shared steps) is controlled. A race between two threads on shared memory that never shows at a
  boundary needs `rr`-like recording.
- **Shared steps must be marked** with `DtrSyncAuto` in Go. A forgotten step gives no error but no order guarantee.
- **The initial state of the dependency** is not recorded (`--init`), and all outgoing connections of a service go to
  the same dependency.
- **Equal requests without an owner** can be swapped between clients with threads (no shim, event loops without
  labels).
- **Content matching** needs equal requests to be answerable in recording order; requests with a random id or a
  timestamp inside find no match (use `--mask` for random bytes in answers).
- **Across hosts without `--dep-pid`** the order is only as good as NTP.
- **Size limits** from section 4.5.
- **The Go overlays** are tied to the Go version they patch (tested with 1.24.4).
- **TLS** needs either libssl on the socket or a tag layer; Java's `SSLEngine` path is covered by the agent, Node and
  Python asyncio by their hooks.
- **The recorder** needs root, BTF and x86-64 syscall wrappers (`__x64_sys_*`).

## 18. Security

- Recordings contain the full content of every followed connection, including **decrypted TLS**. Treat them as
  secrets.
- The recorder runs as root and loads eBPF programs. Run it on test and staging machines.
- Test certificates and keys used by the TLS tests are never committed to the repository (`.gitignore`).

## 19. Glossary

| Term | Meaning |
|---|---|
| TAI | International Atomic Time; the kernel's clock without leap seconds, the same for every process on a host |
| Session / conversation | All segments of one connection, as rebuilt by `sessions_of` |
| Segment | Consecutive bytes in one direction on one connection |
| Stub | The fake dependency in single-service replay, answering from the recording |
| Proxy | The ordering gate between services and the real dependency in cluster replay |
| Owner | The incoming request on whose behalf an outgoing request was made |
| Label | A `DTRTAG` message that names the owner of the next write |
| Turn | A shared step marked with `DtrSync`/`DtrSyncAuto`; turns are replayed in recorded order |
| Shim | `replay_clock.so`, the `LD_PRELOAD` wall clock replacement |
| Overlay | A `go build -overlay` file that patches the Go standard library at build time |
| Negative control | A replay that must fail, proving the test can detect a difference |
