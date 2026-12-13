# Demo: a lost-update race, recorded once and replayed exactly

Two services sell tickets from one stock in Redis. Both read the stock, wait a moment and write `stock - 1` back,
without a lock. With 30 concurrent buyers they sell more than the 10 tickets that exist.

```sh
docker compose up --build
```

Needs Linux with BTF (`/sys/kernel/btf/vmlinux`, kernel 6.1 or newer) or Docker Desktop on Windows/macOS. The
container runs privileged with the host pid namespace, because it loads an eBPF program. Use it on a test machine.

What you see:

1. The recorder is compiled against your kernel.
2. The race happens live: more tickets sold than exist.
3. `replay/race_analyze.py` shows which service read and wrote the stock, in order.
4. The cluster replay starts both services again and lets their Redis requests through in the recorded order:
   `CLUSTER-REPLAY IDENTICAL`, the same answers and the same final stock.
5. A negative control starts from another stock, so the replay must report `CLUSTER-REPLAY DIFFERS`.
