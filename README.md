# Deterministic Time-Travel Debugging for Distributed Systems

Record a race between services once, then replay it as often as you want, byte for byte, in the same order.

An eBPF recorder captures every byte that chosen processes send and receive, with kernel timestamps, without
changing the services. A replay tool starts the services again, plays their clients from the recording, and puts a
proxy in front of their real dependency (Redis, PostgreSQL, memcached) that only lets requests through in the
recorded order. The interleaving that caused the bug happens again, and every answer is compared with the recording.

A race between two services, recorded and replayed (from the Docker Compose demo in `demo/`):

```
sold: 20, sold-out: 10, requests: 30      (there were 10 tickets)

   0.000 ms  pid 3808  GET stock
   0.171 ms  pid 3807  GET stock      both read the same value
   5.305 ms  pid 3808  SET stock 9
   5.492 ms  pid 3807  SET stock 9    one sale is lost
```

The replay of that recording is identical: `CLUSTER-REPLAY IDENTICAL`.

Full explanation of every mechanism: [docs/how-it-works.md](docs/how-it-works.md). Website:
https://yorbengeerinck.github.io/deterministic-time-travel-debugging/ (built from `docs/` by GitHub Actions).

## What it does

- **Records** socket traffic of chosen processes (any language), including `writev`, `sendmmsg`, io_uring, forking
  servers and decrypted TLS, with nanosecond kernel time, pid and thread id.
- **Replays one service** against a stub that answers from the recording, or **a whole cluster** against the real
  dependency through an ordering proxy.
- **Replays time**: the wall clock through an `LD_PRELOAD` shim, and for Go (which bypasses libc) through
  `go build -overlay` patches of `net/http` and `time`.
- **Replays the order of shared steps** inside Go services, including background goroutines, and across services
  through a small coordinator.
- **Knows who asked what**: which incoming request caused each outgoing request, through thread ids, a Node preload,
  Go labels or a Java agent, so equal requests get the right answers.
- **Tells the truth**: "identical" only when everything was replayed and compared; every test has a negative control
  that must fail.

## Try it

The demo reproduces a lost-update race between two Go services that sell tickets from one Redis stock. It needs
Linux with kernel 6.1 or newer and BTF (`/sys/kernel/btf/vmlinux`), Docker and Docker Compose.

```sh
cd demo
docker compose up --build
```

See [demo/README.md](demo/README.md) for what you will see and what it proves.

## What was tested

| | |
|---|---|
| Languages | Python, Node, Go, Java, Ruby, PHP, Perl, C |
| Servers | threaded, forking (PHP per request, prefork Python, gunicorn, php-fpm), event loops |
| Dependencies | Redis (also TLS), memcached, PostgreSQL (also TLS) |
| Setups | one host, two hosts, up to 1000 concurrent requests, up to three services |
| Kernels | 6.12.118 (Debian 13), 6.1.0-47 (Debian 12), 6.18 (WSL2, earlier version) |

## Overhead

On a realistic HTTP service the recorder's overhead is within measurement noise. In the worst case (tiny messages
on one connection) it is about 30 percent, close to the floor of the approach. Processes that are not recorded pay
nothing. Numbers and method: [docs/how-it-works.md#16-performance](docs/how-it-works.md#16-performance).

## Limits

Thread scheduling inside a service is not replayed; only what crosses the boundary (bytes, time, marked shared
steps). The initial state of the dependency is not recorded. Across hosts without recording the dependency, ordering
is as good as NTP. The full list is in [docs/how-it-works.md#17-limits](docs/how-it-works.md#17-limits).

Recordings contain decrypted traffic. Treat them as secrets.

## Repository layout

| Path | Contents |
|---|---|
| `recorder/` | The eBPF recorder (`recorder.bpf.c`, `recorder.c`, `Makefile.rec`) |
| `replay/` | Recording reader, replay of one service or a cluster, clock shim, Node preload, race analysis |
| `integrations/` | Go overlays, ownership labels and TLS plaintext for Go, Python and Java, libuv experiment |
| `simulator/` | Deterministic simulator with time travel |
| `tests/` | Unit tests |
| `examples/` | Services with the race, in eight languages, and other test services |
| `experiments/` | Record and replay scripts, checks and measurements used during development |
| `tracers/` | Earlier bpftrace tracers |
| `data/` | Recordings and measurement results |
| `demo/` | Docker Compose demo |
| `docs/` | How it works, features, development log, website source |

The unit tests run from the repository root (`tests/__init__.py` puts the module folders on the path):

```sh
python3 -m unittest discover -s tests -t .
```

## License

Copyright (c) 2026 Yorben Geerinck. All rights reserved, except as granted by the
[PolyForm Noncommercial License 1.0.0](LICENSE.md).

You may read, use, study and improve this code for noncommercial purposes, and share your improvements under the same
license. **Commercial use of any kind requires prior written permission from the copyright holder.** This is a
source-available license, not an OSI open source license. See [LICENSE.md](LICENSE.md).

Exception: the eBPF kernel programs (`recorder/recorder.bpf.c`, `integrations/uv_coupling/uvtap.bpf.c`) are
[GPL-2.0-only](LICENSES/GPL-2.0.txt).
