# Features and options

A reference of everything the project can do, with the files and options involved. For the reasoning behind each
mechanism see [how-it-works.md](how-it-works.md); for the measurements see [development-log.md](development-log.md).

## 1. Recording: the recorder (`recorder`, `recorder/recorder.c`, `recorder/recorder.bpf.c`)

An eBPF program that records the network traffic of chosen processes with full content, without changing the
services. Build: `make -C recorder -f Makefile.rec` (needs clang, bpftool, libbpf and a kernel with BTF).

Usage: `./recorder [-n] [-p NAME]... [-s LIBSSL] output.bin`, stop with Ctrl+C.

| Option | Meaning |
|---|---|
| `-n` | Only length and time, no content |
| `-p NAME` | Follow processes with this name (`/proc/PID/comm`); `NAME*` = name starts with. Repeatable, up to 32 names. Replaces the default list |
| `-s PATH` | libssl to take decrypted TLS content from (default: the system one; `""` = off) |

What is recorded:

- **Connections:** `socket`, `accept`, `accept4`, `close`.
- **Data with content (up to 8 KB per event):** `read`/`write`, `sendto`/`recvfrom`, `readv`/`writev`,
  `sendmsg`/`recvmsg`, `sendmmsg`/`recvmmsg` (up to 64 messages per call; above that the recording is marked
  incomplete).
- **io_uring:** SEND and RECV on completion, also when a kernel worker handles them; accept, connect, multishot accept
  and recv, ring-provided buffer groups (`bgid < 64`).
- **TLS:** decrypted content through uprobes on `SSL_read`/`SSL_write` (and the `_ex` variants) of libssl; the encrypted
  bytes on the socket are left out. Works for programs whose libssl works on the socket itself (Python, PHP, Ruby,
  Perl, C, libpq, Redis, PostgreSQL). Node, Go, Python asyncio and Java report plaintext through their tag layers.
- **Forking services:** child processes inherit followed sockets (prefork, a process per request). Cleaned up on
  `exec` and on exit.
- **Threads:** the name of the main thread counts, so threads with another name (Java's `HTTP-Dispatcher`) are
  included.
- **Clock record:** the offset between wall clock and TAI, so the replay can convert recorded times to wall clock time.
- **Timestamps:** kernel TAI time per event, with pid and thread id.

On exit the recorder prints per process name how many messages were recorded, warns when there were none, and
reports missed events (ring buffer full).

## 2. Clock shim (`replay/replay_clock.c`, built as `replay_clock.so`)

`LD_PRELOAD` library for the wall clock (`clock_gettime` REALTIME, `gettimeofday`, `time`).

- **Recording (optional):** with `RECORD_CLOCK_FILE=RECORDING.bin.clock` every wall clock read of the service is stored
  (value, pid, thread, time). Costs less than half a microsecond per read. Reads made by OpenSSL itself are excluded.
  Up to about one million reads; a full file is reported when it is read.
- **Replay:** with `REPLAY_CLOCK_FILE` the service gets the time from the recording. Every thread or child process gets
  the clock of the request it read, and when reads were recorded, exactly those values in order.
- **Ownership:** during replay it notes for which client a thread sends to a dependency, so equal requests get the
  answer of the right client.
- The monotonic clock stays real (for timeouts).

## 3. Replaying one service (`replay/replay.py`)

The service runs again; the outside world comes from the recording, protocol independent (bytes per connection).
Clients are replayed, dependencies are answered by a stub.

`python3 replay/replay.py RECORDING.bin --pid PID --cmd "command {port}" [options]`

| Option | Meaning |
|---|---|
| `--pid` | The service in the recording (with its child processes) |
| `--cmd` | Start command; `{port}` and `{stub}` are filled in |
| `--env NAME=value` | Environment variable, for example `REDIS_PORT={stub}` |
| `--port` | Port of the service (0 = a free port) |
| `--match order` | Default: the k-th outgoing connection is the k-th in the recording, strict |
| `--match content` | Every request gets the recorded answer to that same request (threads, pools) |
| `--free TEXT` | Requests containing this text (for example a pool handshake `SETINFO`) do not count |
| `--shim PATH` | Use the clock shim |

Output: per direction how many messages were compared and which differ, with the first differing bytes; final verdict
`OUTGOING IDENTICAL/DIFFERS, INCOMING IDENTICAL/DIFFERS`. "Identical" only when everything was compared. Also reports a
stopped service (with its error output), truncated recordings and TLS that was not recorded decrypted. Incoming TLS
connections are replayed with TLS.

## 4. Replaying several services together (`replay/replay_cluster.py`)

All services run again against their real, shared dependency (Redis, memcached, PostgreSQL). A proxy lets requests
through only in the order of the recording, so the race between services happens again.

`python3 replay/replay_cluster.py RECORDING.bin [RECORDING2.bin ...] --service "PID=command {port}" ... --dep host:port --dep-env NAME [options]`

| Option | Meaning |
|---|---|
| `recording ...` | One recording per host (several hosts) |
| `--service "PID=cmd"` | Per service, repeatable |
| `--dep`, `--dep-env` | The real dependency, and the variable through which the service gets the proxy port |
| `--dep-pid` | The dependency is in the recording: order on its receive clock (needed across hosts) |
| `--concurrent` | Services with threads: fire incoming requests overlapping, as in the recording |
| `--free TEXT` | Connection handshakes outside the order |
| `--mask REGEX` | Ignore bytes that differ in every run (for example PostgreSQL's session key) |
| `--init`, `--check` | Set the initial state, show the final state |
| `--port`, `--shim` | First port, clock shim |
| `--no-order` | Negative control: do not enforce the recorded order of shared steps |

Also: several connections per service (requests claimed by content), equal requests to their own client, stalls
reported immediately with what was being waited for, the number of really different bodies, dead services reported.
Shared steps across services are ordered by a coordinator (`SyncCoord`). Final verdict: `CLUSTER-REPLAY IDENTICAL` or
`DIFFERS (n differences)`.

## 5. Go overlays (`integrations/go_clock/`, `integrations/go_clock/bg/`)

Built with `go build -overlay overlay.json`; the application and the Go installation are not changed.

| Overlay | Effect |
|---|---|
| `integrations/go_clock/server.go`, `dtr_date.go` | The `Date` header comes from the recording during replay |
| `integrations/go_clock/time_dtr/` | `time.Now()` in application code is recorded and replayed per connection |
| `integrations/go_clock/bg/timepkg/` | Plus background goroutines (`time.DtrBindBg`), turns (`time.DtrSync`, `time.DtrSyncAuto`), the coordinator client |
| `integrations/go_clock/bg/runtimepkg/` | `runtime.DtrGoid()`, a cheap goroutine id (required by `bg/timepkg`) |

## 6. Ownership and TLS from inside services

| Path | Runtime | What |
|---|---|---|
| `replay/node_tag.js` | Node | Labels per request through `AsyncLocalStorage`, TLS plaintext, `Date` from the recording |
| `integrations/tls_go_java/go/tag/` | Go | TLS listener and client that report plaintext and labels |
| `integrations/tls_go_java/py/` | Python asyncio | `sitecustomize` hook for TLS plaintext and labels |
| `integrations/tls_java_agent/` | Java | `-javaagent` for TLS plaintext (SSLSocket and SSLEngine) and labels |
| `integrations/uv_coupling/` | Node | Experiment: ownership from libuv uprobes without any preload |

## 7. Deterministic simulator with time travel (`simulator/dtr.py`)

The original idea: all non-determinism (virtual clock, randomness, network latency) goes through a simulator. The same
seed and code give exactly the same trace.

- `send`, `timer`: messages and timers between nodes.
- `forward`, `run(invariant)`: step by step, or until an invariant breaks.
- `goto(step)`, `back()`: forward and backward through the timeline.
- `save`, `load`, `replay`: store a recording and check that replay gives exactly the same trace.
- Demo: `simulator/scenario.py` (orders with a deliberate race between a timeout and a late "ok"), `simulator/demo.py` (finds the seeds with
  the bug, records, replays).
- `simulator/bpf_to_trace.py` and `simulator/trace_player.py`: play real bpftrace recordings in the simulator, with `goto` and `back`.

## 8. Analysis and tools

| File | Purpose |
|---|---|
| `replay/recfile.py` | Reads recordings (and the clock file next to them), builds records for tests |
| `replay/race_analyze.py` | Shows which GET/SET of which service overlap (makes the race visible) |
| `experiments/rec_check.py` | Compares client and server recording per connection |
| `experiments/xhost_check.py`, `experiments/xhost_order_check.py` | Match across two hosts by content; order by send time versus the order at Redis |

## 9. Checks

| File | Checks |
|---|---|
| `experiments/iov_check.py` | `writev`/`readv`/`sendmsg`/`recvmsg` with the right bytes |
| `experiments/mmsg_check.py N` | `sendmmsg`/`recvmmsg` with N messages, and the marker above 64 |
| `experiments/uring_check.py`, `experiments/uring_ext_check.py` | io_uring RECV/SEND, accept, connect, multishot, buffer groups |
| `experiments/names_check.py` | `-p` (exact and with `*`), default list, too long a name refused |
| `experiments/clock_check.py` | Clock per thread and per child process, recording and replaying reads, OpenSSL left out |
| `tests/test_replay.py`, `tests/test_dtr.py`, `tests/test_bg.py` | Unit tests (`sh flatten.sh && cd _flat && python -m unittest test_replay test_dtr test_bg`) |
| `integrations/go_clock/bg/regress_all.sh` | End-to-end regression with the recorder (on a Linux test machine) |

## 10. Test services and scripts

- Race demo (ticket sale with a check-then-act bug on a Redis stock) in eight languages: `examples/race_app.py`, `examples/race_app.js`,
  `examples/goracedemo/`, `examples/go_racedemo/`, `examples/racedemo/` (Java, Ruby, PHP, Perl, C). Options: `THREADED=1` (threads, or a process
  per request in PHP), `PREFORK=N` (Python), `TLS_CERT` (HTTPS), `REDIS_TLS=1`.
- Other dependencies: `examples/race_mc.py` (memcached), `examples/race_pg.py` (PostgreSQL), `examples/race_wsgi.py` (gunicorn),
  `examples/racedemo/race_fpm.php` (php-fpm), `examples/uring_echo.c` (io_uring, with or without Redis).
- Scripts that record and replay right away: `experiments/rec_race.sh <language>`, `experiments/rec_mc.sh`, `experiments/rec_pg.sh` (`TLS=1`),
  `experiments/rec_gunicorn.sh` (`W=` for workers), `experiments/rec_fpm.sh`, `experiments/rec_tls.sh` (`A_SVC`/`B_SVC`). Common: `N=` number of requests,
  `KLOKOP=1` to record clock reads, `RECFLAGS=` extra recorder options.
- Two hosts: `experiments/xhost_race_start.sh a|b REDIS_HOST`.
- Overhead measurements: `experiments/bench_*.ps1`, `experiments/bench_http.py`, `examples/svc_http.py`, `integrations/go_clock/bg/bench/`.
