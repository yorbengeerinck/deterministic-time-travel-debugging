"""Race-service in asyncio met TLS aan beide kanten: HTTPS naar de client, TLS naar Redis.
Zelfde logica als race_redis_tls.js (niet-threaded: één gedeelde Redis-verbinding, verzoeken na elkaar).
Gebruik: TLS_CERT=... TLS_KEY=... REDIS_CA=... [REDIS_PORT=6413] [DEP_PLAIN=1] python3 svc.py PORT
Enige ingreep in de service voor de opname: dtrtag.tag_request(writer) in de handler (no-op zonder TAG=1).
"""
import asyncio
import os
import ssl
import sys

import dtrtag

CA = os.environ.get("REDIS_CA")
REDIS = (os.environ.get("REDIS_HOST", "127.0.0.1"), int(os.environ.get("REDIS_PORT", "6413")))
lock = None  # asyncio.Lock, aangemaakt in main()
rr = rw = None  # de Redis-verbinding


async def cmd(*args):
    out = "*%d\r\n" % len(args) + "".join("$%d\r\n%s\r\n" % (len(str(a)), a) for a in args)
    rw.write(out.encode())
    await rw.drain()
    line = await rr.readline()
    if line[:1] == b"$":
        n = int(line[1:-2])
        if n < 0:
            return ""
        return (await rr.readexactly(n + 2))[:-2].decode()
    return line[1:-2].decode()


async def buy():
    stock = int(await cmd("GET", "stock") or 0)
    if stock <= 0:
        return "sold-out"
    await asyncio.sleep(0.005)
    await cmd("SET", "stock", stock - 1)
    return "ok"


async def handle(reader, writer):
    dtrtag.tag_request(writer)
    try:
        await reader.readuntil(b"\r\n\r\n")  # GET /, zonder body
        async with lock:
            body = (await buy()).encode()
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\nContent-Type: text/plain\r\nConnection: close\r\n\r\n"
                     % len(body) + body)
        await writer.drain()
    except (asyncio.IncompleteReadError, ConnectionError):
        pass
    finally:
        writer.close()


async def main():
    global lock, rr, rw
    lock = asyncio.Lock()
    if os.environ.get("DEP_PLAIN") == "1":  # replay: de stub spreekt klare tekst
        rr, rw = await asyncio.open_connection(*REDIS)
    else:
        ctx = ssl.create_default_context(cafile=CA)
        rr, rw = await asyncio.open_connection(*REDIS, ssl=ctx, server_hostname="localhost")
    sctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    sctx.load_cert_chain(os.environ["TLS_CERT"], os.environ["TLS_KEY"])
    server = await asyncio.start_server(handle, "0.0.0.0", int(sys.argv[1]), ssl=sctx)
    print("PIDS service=%d" % os.getpid(), flush=True)
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    asyncio.run(main())
