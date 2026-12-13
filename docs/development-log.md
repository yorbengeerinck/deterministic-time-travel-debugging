# Development log

What was built, in what order, what broke and what the measurements said. The design itself is in
[how-it-works.md](how-it-works.md).

## Simulator first

The project started as a deterministic simulator (`simulator/dtr.py`): all non-determinism goes through it, so the same seed
gives the same trace, with `goto` and `back` over checkpoints. It proved the idea but required services to be written
against its API.

## Recording with eBPF

- A first bpftrace tracer on libc functions, then on syscalls. Java, Go and Node need the syscall level.
- A libbpf recorder with a binary format and a ring buffer replaced bpftrace. Text formatting and a wake-up per event
  were the two big costs: worst case overhead went from 1824 % to 145 %, and with `fexit` trampolines to about 30 %.
- Processes that are not followed ended up paying nothing, by hooking only socket functions instead of
  `ksys_read`/`ksys_write` and syscall tracepoints.
- Later additions, each found by a replay that wrongly said "identical" or missed data: `writev`, `sendmsg`,
  `sendmmsg`, io_uring (including multishot and buffer groups), forked children, TLS through libssl uprobes.
- Kernel differences handled with CO-RE: the io_uring submit tracepoint (6.1 versus 6.4+), buffer groups before 6.4,
  and on 6.13+ the task of a request and the arguments of the completion tracepoint.

## Replay

- Single-service replay against a stub, then cluster replay against the real dependency through an ordering proxy.
- A missing request on a slow machine turned out to be a counting race in the proxy: it forwarded the answer before
  counting the request.
- A rare stall came from replaying clients in answering order; an HTTP answer is flushed after the handler and can
  overtake another. Turn order fixed it.
- Across hosts, order by send time is only as good as NTP; recording the dependency and ordering on its receive time
  solved it.

## Who asked what

Equal requests made answers land at the wrong client. Solved per runtime: thread ids for threaded services, an
`AsyncLocalStorage` preload for Node, labels in Go, a `-javaagent` for Java. A label-time window of 5 ms lost labels
that arrived after 5.4 ms; the window is gone. An experiment with libuv uprobes (no preload) works for simple services
and fails with connection pools: libuv knows the connection, not the request.

## Time

`LD_PRELOAD` shim for the wall clock, optionally recording every read; OpenSSL's own reads are excluded. Go reads the
clock without libc, so a `go build -overlay` patches `time.Now()` and the `Date` header. Clock values belong to
connections, not to a global order, after concurrent requests swapped values.

## Background goroutines

Per-goroutine clock streams and recorded order of shared steps ("turns"), within a service through a file and across
services through a small UDP coordinator. A cheap goroutine id from the runtime overlay brought an unbound
`time.Now()` from 1.5 µs to 51 ns.

## Test coverage

Python, Node, Go, Java, Ruby, PHP, Perl and C; threaded and forking servers; Redis, memcached and PostgreSQL, also with
TLS; one and two hosts; kernels 6.1, 6.12 and 6.18. Every end-to-end test has a negative control that must fail.
