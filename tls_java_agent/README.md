# Java TLS recording: plaintext through a -javaagent

A recording layer for Java, separate from the kernel recorder. It hooks `sun.security.ssl.SSLEngineImpl` (the
6-argument `wrap` and `unwrap`) and `SSLSocketImpl$AppInputStream`/`$AppOutputStream`, and reports the plaintext to the
kernel recorder through the side channel (`DTRTLS`/`DTRPLAIN`), or writes it in the record format of `recfile.py` (the
same 40-byte header, kind 1 = send, 2 = recv). Either way the existing replay tools read it.

## Build (JDK 21)

    javac --add-exports java.base/jdk.internal.org.objectweb.asm=ALL-UNNAMED -d out dtr/*.java
    jar --create --file dtr-agent.jar --manifest MANIFEST.MF -C out .

## Run

    DTR_TAG_ADDR=127.0.0.1:9 java --add-exports java.base/jdk.internal.org.objectweb.asm=ALL-UNNAMED \
        --add-opens java.base/sun.security.ssl=ALL-UNNAMED --add-opens java.base/java.net=ALL-UNNAMED \
        --add-opens java.base/java.io=ALL-UNNAMED -javaagent:dtr-agent.jar -cp ... MyApp

`--add-exports` must be on the command line: the `Add-Exports` attribute in the manifest does not work for
`-javaagent`. Without the flag the transformer fails with `IllegalAccessError`, which the JVM swallows silently (the
agent now prints it).

Without `DTR_TAG_ADDR` the agent writes its own recording file (`DTR_JAVA_REC=path`) instead of using the side channel.

## Incoming TLS (SSLSocket)

With `DTR_TAG_ADDR=127.0.0.1:9` the agent sends `DTRTLS <fd>` and `DTRPLAIN R|S <fd> <length>\n<bytes>` over UDP, exactly
like `node_tag.js` and the Go tag. The kernel recorder stores those datagrams as sends of the process, and
`sessions_of` attaches the plaintext to the TLS connection. The fd comes from `BaseSSLSocketImpl.self` ->
`Socket.impl` -> `SocketImpl.fd`. For a socket created with `createSocket(host, port)` the fd is two levels deeper
(SSLSocketImpl -> SocksSocketImpl -> NioSocketImpl); `Dtr.kernelFd` walks that chain.

Tested: an echo service with the agent, `openssl s_client` sends `hello recorder`. The recording contains `DTRTLS 10`,
`DTRPLAIN R 10 15` and `DTRPLAIN S 10 20` on fd 10, and `replay.py` (speaking TLS to the Java service) compares one
incoming connection with zero differences.

## Outgoing TLS (Java client to a TLS dependency)

`test/Client.java` (port 8700, talks through an SSLSocket to a TLS dependency on `DEP_PORT`) and `test/Dep.java` (a TLS
echo that answers `+OK <line>`). Tested: 20 of 20 requests; replay with `--env DEP_PORT={stub} --env DEP_PLAIN=1`:
outgoing 20 of 20 and incoming 20 of 20 identical.

## The SSLEngine path linked to the kernel fd

`SocketChannelImpl.read/write` (sun.nio.ch) set the fd of the channel per thread. An `unwrap` gets the fd of the last
read on that thread; a `wrap` without an fd waits as pending until the next channel write on that thread (the
ciphertext of that wrap). That way the engine gets an fd and its plaintext goes to the recorder.

Tested: `HttpsServer` (`test/Https.java`), one request identical in replay; 10 concurrent requests on one thread
identical (incoming 10 of 10), with the clock shim and `-Djava.net.preferIPv4Stack=true`.

Limit: when one thread processes several connections interleaved (read A, read B, unwrap A), the next read links the
unwrap to the wrong fd. It did not happen in the test with 10 requests on one thread, but it is not excluded.

## Labels without the clock shim (DTRTAG)

The agent also sends `DTRTAG <outgoing fd> <outgoing local port> <incoming fd> <client port>` for every write to a
dependency, and `DTRHELLO` on start-up, in the format of `node_tag.js` and the Go tag, so the replay knows the owner of
every request without the clock shim.

- Incoming request: `SocketChannelImpl.read` sets the incoming fd and client port per thread (HttpServer, Netty). Plain
  `java.net.ServerSocket` is covered by registering the fds returned by `NioSocketImpl.accept`.
- Outgoing: `NioSocketImpl.write` (java.net.Socket, for example Redis) labels every write. A TLS socket labels per
  application write in `Dtr.send`, not per TLS record. Plain outgoing channels are labelled in
  `SocketChannelImpl.write`.
- One label per write, not per connection: a `GET` and a `SET` on the same connection each get a label. With one label
  per connection the replay gave a `SET` answer to a `GET` and the body came back empty.
- Closing: `NioSocketImpl.close` and `SocketChannelImpl.implCloseSelectableChannel` remove the fd from the
  registrations, so a reused fd does not inherit old state.
- SSL over an outgoing channel (SSLEngine client, `test/ChanSSL.java`): one label per application write; handshake
  writes get no label.
- Hooks never throw: an error is reported on stderr and in `DTR_LOG` (when set), and the application continues.

Tested: `jrace.sh 100` (RaceApp, two services, `THREADED=1`, Redis), three times, recording and replay without the clock
shim: every time 200 of 200 Redis requests in order, bodies identical, final state equal.

## Not covered

- `AppOutputStream.write(int)` and `AppInputStream.read()` (single byte) are not hooked; a byte-by-byte read loop would
  miss data.
- Exceptions during `wrap`/`unwrap` or `read` can leave the agent's per-thread stack behind (no try/finally), so a later
  call on the same thread could be linked wrongly.
