"""Testservice: één server en meerdere clients als aparte processen.

Gebruik: python3 testservice.py [aantal_clients] [berichten_per_client]
Elke client stuurt korte berichten plus een lang bericht (200 bytes), zodat de
truncatie in de trace zichtbaar wordt. Schrijft 'PIDS server=<pid> clients=<p1,p2,..>'.
"""
import os
import socket
import sys
import time

CLIENTS = int(sys.argv[1]) if len(sys.argv) > 1 else 3
MSGS = int(sys.argv[2]) if len(sys.argv) > 2 else 3
LONG = b"x" * 200


def nspid():
    """Alle pid-nummers van dit proces, van buitenste tot binnenste namespace."""
    os.getpid()  # libc getpid(): gespiegeld in de trace (@gp)
    with open("/proc/self/status") as f:
        line = next(line for line in f if line.startswith("NSpid:"))
    return line.split(":", 1)[1].split()


def server(listener):
    print(f"NSPID server {nspid()}", flush=True)
    for _ in range(CLIENTS):
        conn, _ = listener.accept()
        with conn:
            while conn.recv(1024):      # libc recv(), gespiegeld in de trace
                time.monotonic()        # clock_gettime(), gespiegeld in de trace
    os._exit(0)


def client(port, i):
    print(f"NSPID client{i} {nspid()}", flush=True)
    s = socket.create_connection(("127.0.0.1", port))
    for j in range(MSGS):
        time.monotonic()
        s.send(f"c{i} bericht {j}".encode())  # libc send(), gespiegeld in de trace
    s.send(LONG)
    s.close()
    os._exit(0)


def main():
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    listener.listen(CLIENTS)
    port = listener.getsockname()[1]

    server_pid = os.fork()
    if server_pid == 0:
        server(listener)

    client_pids = []
    for i in range(CLIENTS):
        pid = os.fork()
        if pid == 0:
            client(port, i)
        client_pids.append(pid)

    print(f"PIDS server={server_pid} clients={','.join(map(str, client_pids))}", flush=True)
    print(f"NSPID parent {nspid()}", flush=True)
    for pid in client_pids + [server_pid]:
        os.waitpid(pid, 0)
    print(f"klaar: {CLIENTS} clients, {MSGS} berichten elk", flush=True)


if __name__ == "__main__":
    main()
