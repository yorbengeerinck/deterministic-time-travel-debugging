---
title: Deterministic record and replay for distributed systems
---

Two services sell tickets from one stock in Redis. Both read `stock = 10`, both write back `9`. You run it again and
it behaves. You add a log line and it behaves. The bug only happens when nobody is looking.

This project records that run once, in the kernel, and replays it: same services, same requests to Redis, in the
same order, with the same answers. Then you can look as long as you want.

## The race, as recorded

From the demo (`demo/`, one `docker compose up`):

```
sold: 20, sold-out: 10, requests: 30      (there were 10 tickets)

   0.000 ms  pid 3808  GET stock
   0.171 ms  pid 3807  GET stock      both read the same value
   5.305 ms  pid 3808  SET stock 9
   5.492 ms  pid 3807  SET stock 9    one sale is lost
```

And the replay of that recording:

```
requests let through in recorded order: 54 of 54
service 4010: answers to clients (body) equal to the recording
service 4011: answers to clients (body) equal to the recording
CLUSTER-REPLAY IDENTICAL
```

Start the replay from another stock and it says `CLUSTER-REPLAY DIFFERS`. A test that cannot fail proves nothing, so
every replay test here has one that must.

## How

- An eBPF program records every byte the chosen processes send and receive. The services are not changed.
- The replay starts the services again and puts a proxy in front of Redis that only lets requests through in the
  recorded order.
- The clock, and in Go the order in which goroutines touch shared state, are recorded and fed back through small opt-in
  hooks.

The long version, with every mechanism and every limit: [how it works](how-it-works.html).

## What it does not do

Thread scheduling inside a service is not replayed; only what crosses the boundary is. The starting state of the
dependency is not in the recording. The full list is in [how it works](how-it-works.html#17-limits).

## License

Source available, noncommercial only (PolyForm Noncommercial 1.0.0). Commercial use needs written permission.
Exception: the two eBPF kernel programs are GPL-2.0-only.
[Source on GitHub](https://github.com/yorbengeerinck/deterministic-time-travel-debugging).
