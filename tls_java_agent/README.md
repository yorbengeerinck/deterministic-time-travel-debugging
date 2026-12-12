# Java TLS-opname: plaintext via een eigen -javaagent

Eigen opnamelaag, los van de kernel-recorder. Hookt `sun.security.ssl.SSLEngineImpl` (6-argument wrap en unwrap)
en schrijft de plaintext weg in het recordformaat van `recfile.py` (zelfde kop van 40 bytes, kind 1 = send, 2 = recv,
fd = id van de SSL-engine). Daardoor leest de bestaande replay-tooling dezelfde bestanden.

## Bouwen (op de VM, JDK 21)

    javac --add-exports java.base/jdk.internal.org.objectweb.asm=ALL-UNNAMED -d out dtr/*.java
    jar --create --file dtr-agent.jar --manifest MANIFEST.MF -C out .

## Draaien

    DTR_JAVA_REC=/root/javatls/rec.bin java --add-exports java.base/jdk.internal.org.objectweb.asm=ALL-UNNAMED \
        -javaagent:dtr-agent.jar -cp ... MijnApp

`--add-exports` moet op de commandoregel: het `Add-Exports`-attribuut in het manifest werkt niet voor `-javaagent`.
Zonder die vlag faalt de transformer met `IllegalAccessError` (de JVM slikt dat stil in, nu wordt het afgedrukt).

## Getest

- `HttpsServer` (com.sun.net.httpserver, gebruikt SSLEngine): `GET / HTTP/1.1` komt als `recv` binnen, de respons
  (`HTTP/1.1 200 OK` en body `ECHO-JAVA`) als twee `send`-records. Gelezen met `recfile.read_bin`.

- `SSLServerSocket`/`SSLSocket` (`SSLSocketImpl$AppOutputStream.write`, `$AppInputStream.read`): een Echo met
  `SSLServerSocket` geeft `recv` `hallo socket` en `send` `ECHO hallo socket`. Het socket-object (via `this$0`) is de
  id, dus beide richtingen krijgen dezelfde fd. Het SSLEngine-pad werkte ook na deze wijziging (regressie).

## Integratie met de replay (SSLSocket): werkt

Met `DTR_TAG_ADDR=127.0.0.1:9` stuurt de agent geen eigen opnamebestand maar `DTRTLS <fd>` en
`DTRPLAIN R|S <fd> <lengte>\n<bytes>` via UDP, precies zoals node_tag.js en tls_go_java. De kernel-recorder legt die
datagrammen vast als sends van het proces, en de bestaande `sessions_of` koppelt de plaintext aan de TLS-verbinding.
De fd komt van `BaseSSLSocketImpl.self` -> `Socket.impl` -> `SocketImpl.fd`.

Getest (10 december 2026, testDTTD):
- `recorder -p java`, Echo-service met de agent, `openssl s_client` stuurt `hallo recorder`. De opname bevat
  `DTRTLS 10`, `DTRPLAIN R 10 15` en `DTRPLAIN S 10 20` op fd 10 (de TLS-verbinding).
- `replay.py tls_rec.bin --pid <java> --port 7450 --cmd "java ... Echo {port}"`: 1 inkomende verbinding vergeleken,
  0 verschillend. De replay praat zelf TLS naar de Java-service en de antwoorden kloppen.

Starten: `java --add-exports java.base/jdk.internal.org.objectweb.asm=ALL-UNNAMED --add-opens java.base/sun.security.ssl=ALL-UNNAMED --add-opens java.base/java.net=ALL-UNNAMED --add-opens java.base/java.io=ALL-UNNAMED -javaagent:dtr-agent.jar ...`

## Nog niet gedekt

- De Java-Redis-client met TLS in de race-demo is nog niet met deze agent getest (alleen de Echo).
- `AppOutputStream.write(int)` en `AppInputStream.read()` (één byte) worden niet geraakt: die lopen niet via de
  array-variant die gehookt is. Bij een `read()` met één byte in een lus ontbreekt dan data. Te fixen als dat in een
  echte app voorkomt.
- Het SSLEngine-pad (HttpsServer) schrijft nog een eigen bestand (`DTR_JAVA_REC`). De engine kent het socket niet, dus
  er is geen kernel-fd en het is niet in de replay geintegreerd. SSLSocket-pad (inkomend en uitgaand) is wel
  geintegreerd, zie hieronder.
- Exceptions tijdens wrap/unwrap of read laten de stapel van `Dtr` achter (geen try/finally). Gevolg: een latere
  aanroep op dezelfde thread kan verkeerd gekoppeld worden.

## Uitgaande TLS (Java-client naar een TLS-afhankelijkheid): werkt

`test/Client.java` (port 8700, praat via SSLSocket met een TLS-afhankelijkheid op DEP_PORT) en `test/Dep.java`
(TLS-echo die `+OK <regel>` antwoordt). Dezelfde opnamemethode als bij inkomend: `DTR_TAG_ADDR`, en de kernel-recorder
met `-p java`.

Getest (10 december 2026): 20 van 20 verzoeken goed. De opname bevat per verzoek `DTRTLS <fd>`, `DTRPLAIN S <fd>`
(het verzoek) en `DTRPLAIN R <fd>` (het antwoord) op de uitgaande TLS-verbinding. Replay met
`--env DEP_PORT={stub} --env DEP_PLAIN=1`: uitgaand 20 van 20 identiek, inkomend 20 van 20 identiek.

De fd van een SSLSocket gemaakt met `createSocket(host, poort)` zit twee lagen dieper dan bij `createSocket(socket, ...)`:
SSLSocketImpl -> SocksSocketImpl (DelegatingSocketImpl) -> delegate (NioSocketImpl) met de fd. `Dtr.kernelFd` loopt die
keten af.

## SSLEngine-pad gekoppeld aan de kernel-fd

`SocketChannelImpl.read/write` (sun.nio.ch) zetten per thread de fd van het kanaal. Een unwrap krijgt de fd van de
laatste read op die thread; een wrap zonder fd wacht als pending tot de eerstvolgende channel-write op die thread (dat
is het ciphertext van die wrap). Zo krijgt de engine een fd en gaat de plaintext als DTRTLS/DTRPLAIN naar de recorder.

Getest (10 december 2026): HttpsServer (`test/Https.java`), 1 verzoek identiek in de replay; 10 gelijktijdige verzoeken
op één thread identiek (inkomend 10 van 10). Replay met de klok-shim (`--shim replay_clock.so`) en
`-Djava.net.preferIPv4Stack=true`.

Opnemen: `LD_PRELOAD=replay_clock.so RECORD_CLOCK_FILE=<opname>.clock` voor de klok, `DTR_TAG_ADDR`, en `-p java` op de
recorder.

Grens: als één thread meerdere verbindingen door elkaar verwerkt (bv. read A, read B, unwrap A), koppelt de
eerstvolgende read de unwrap aan de verkeerde fd. In de test met 10 verzoeken op één thread kwam dat niet voor, maar
het is niet gegarandeerd uitgesloten.

## Java zonder klok-shim: labels (DTRTAG)

De agent stuurt ook `DTRTAG <uitgaande fd> <uitgaande lokale poort> <inkomende fd> <clientpoort>` per schrijfactie
naar een afhankelijkheid, en bij het opstarten `DTRHELLO`. Die volgen het formaat van node_tag.js en tag.go, zodat de
replay de eigenaar van elk verzoek kent zonder klok-shim.

- Inkomend verzoek: `SocketChannelImpl.read` zet per thread de inkomende fd en clientpoort (HttpServer, Netty).
- Uitgaand: `NioSocketImpl.write` (java.net.Socket, bv. Redis) labelt elke schrijfactie. Een TLS-socket labelt per
  app-write in `Dtr.send`, niet per TLS-record.
- Eén label per schrijfactie, niet per verbinding: een GET en een SET op dezelfde verbinding krijgen elk een label.
  (Met één label per verbinding gaf de replay een SET-antwoord aan een GET en werd de body leeg.)
- Hooks gooien nooit door: een fout wordt gemeld op stderr en in `DTR_LOG` (als dat gezet is), en de app loopt door.

Getest (10 december 2026): `jrace.sh 100` (RaceApp, 2 services, THREADED=1, Redis), 3 keer: opname en replay zonder
klok-shim. Telkens 200 van 200 Redis-verzoeken in volgorde, bodies identiek en de eindstand gelijk.

Plain `java.net.ServerSocket` als inkomend kanaal: de agent registreert de fd's die `NioSocketImpl.accept` oplevert, en
een read op zo'n fd zet de inkomende context. Getest met `test/Client.java` (20 verzoeken): 20 DTRTAG-labels, en de
replay zonder klok-shim is identiek (uitgaand 20 van 20, inkomend 20 van 20).

Uitgaande channels: `SocketChannelImpl.write` labelt een plain uitgaand kanaal per schrijfactie (test/ChanOut.java,
20 verzoeken: 20 labels, replay uitgaand 20 van 20 en inkomend 20 van 20 identiek, met klok-shim voor de Date-header).
Een read op zo'n uitgaand kanaal verandert de inkomende context niet.

Sluiten: `NioSocketImpl.close` en `SocketChannelImpl.implCloseSelectableChannel` halen de fd uit de registraties, zodat
een hergebruikte fd geen oude status erft.

SSL over een uitgaand channel (SSLEngine-client, test/ChanSSL.java): één label per app-write. De handshake-writes
krijgen geen label, omdat de engine heeft gewrapt (thread-vlag WRAPPED) en er geen pending plaintext is. Een
schrijfactie op een ander kanaal dan de inkomende verbinding markeert dat kanaal als uitgaand, ook tijdens de
handshake. Getest: 10 verzoeken, 10 labels; replay uitgaand 10 van 10 en inkomend 10 van 10 identiek. De replay
gebruikt TLS_CERT/TLS_KEY uit de omgeving van replay.py (de stub spreekt TLS terug); play_outbound_order doet dat nu ook.
