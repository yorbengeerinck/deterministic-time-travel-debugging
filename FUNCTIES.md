# Functies

Overzicht van alles wat het project kan, met de bestanden en opties erbij. Stand van 6 december 2026.
Details over metingen en testrondes staan in `PUBLICATIE_PLAN.md`.

## 1. Opnemen: de recorder (`recorder`, `recorder.c`, `recorder.bpf.c`)

eBPF-programma dat netwerkverkeer van gekozen processen opneemt, met volledige inhoud, zonder de services aan te
passen. Bouwen: `make -f Makefile.rec` (vraagt clang, bpftool, libbpf, BTF op de kernel).

Gebruik: `./recorder [-n] [-p NAAM]... [-s LIBSSL] uitvoer.bin`, stoppen met Ctrl+C.

| Optie | Wat |
|---|---|
| `-n` | alleen lengte en tijd, geen inhoud |
| `-p NAAM` | volg processen met deze naam (`/proc/PID/comm`); `NAAM*` = naam begint zo. Herhaalbaar, tot 32 namen. Vervangt de standaardlijst |
| `-s PAD` | libssl waaruit de ontsleutelde TLS-inhoud komt (standaard die van het systeem, `""` = uit) |

Wat wordt opgenomen:
- **Verbindingen:** `socket`, `accept`, `accept4`, `close`.
- **Data, met inhoud (tot 8 KB per stuk):** `read`/`write`, `sendto`/`recvfrom`, `readv`/`writev`,
  `sendmsg`/`recvmsg`, `sendmmsg`/`recvmmsg` (tot 64 berichten per aanroep, daarboven wordt de opname als
  onvolledig gemarkeerd).
- **io_uring:** SEND en RECV, bij voltooiing; ook als een kernel-worker het afhandelt.
- **TLS:** ontsleutelde inhoud via uprobes op `SSL_read`/`SSL_write` (en `_ex`-varianten) van libssl; de
  versleutelde bytes op de socket worden weggelaten. Werkt voor programma's die libssl zelf op de socket laten
  werken (Python, PHP, Ruby, Perl, C, libpq, Redis, PostgreSQL).
- **Forkende services:** kindprocessen erven de gevolgde sockets (prefork, een proces per verzoek). Opgeruimd bij
  `exec` en bij stoppen.
- **Threads:** procesnaam van de hoofdthread telt, dus ook threads met een andere naam (bv. Java's
  `HTTP-Dispatcher`).
- **Klokrecord:** verschil tussen wandklok en TAI, zodat de replay opnametijden naar wandkloktijd omzet.
- **Tijdstempels:** TAI-tijd van de kernel per gebeurtenis, met pid en thread-id.

Bij het stoppen toont de recorder per procesnaam hoeveel berichten zijn opgenomen, waarschuwt hij als er niets is,
en meldt hij gemiste gebeurtenissen (ring buffer vol). Overhead op een echte service: rond 1,5 procent, binnen de
ruis van de meting.

## 2. Klok-shim (`replay_clock.c`, gebouwd als `replay_clock.so`)

`LD_PRELOAD`-bibliotheek voor de wandklok (`clock_gettime` REALTIME, `gettimeofday`, `time`).
- **Opnemen (optioneel):** met `RECORD_CLOCK_FILE=OPNAME.bin.clock` bewaart hij elke kloklezing van de service
  (waarde, pid, thread, tijdstip). Kost minder dan een halve microseconde per lezing. Lezingen die OpenSSL zelf
  doet, tellen niet mee. Tot ruim een miljoen lezingen; een vol bestand wordt bij het inlezen gemeld.
- **Afspelen:** met `REPLAY_CLOCK_FILE` krijgt de service de tijd uit de opname. Elke thread of elk kindproces
  krijgt de klok van het verzoek dat het las, en als de lezingen zijn opgenomen, exact die waarden in volgorde.
- **Koppeling:** noteert bij de replay voor welke client een thread naar een afhankelijkheid verstuurt, zodat
  gelijke verzoeken het antwoord van de juiste client krijgen.
- De monotone klok blijft echt (voor timeouts).

## 3. Eén service naspelen (`replay.py`)

De service draait opnieuw; de buitenwereld komt uit de opname, protocol-onafhankelijk (bytes per verbinding).
Clients worden nagespeeld, afhankelijkheden door een stub.

`python3 replay.py OPNAME.bin --pid PID --cmd "commando {port}" [opties]`

| Optie | Wat |
|---|---|
| `--pid` | de service in de opname (met haar kindprocessen) |
| `--cmd` | startcommando; `{port}` en `{stub}` worden ingevuld |
| `--env NAAM=waarde` | omgevingsvariabele, bv. `REDIS_PORT={stub}` |
| `--port` | poort van de service (0 = vrije poort) |
| `--match volgorde` | standaard: k-de uitgaande verbinding = k-de in de opname, streng |
| `--match inhoud` | elk verzoek krijgt het opgenomen antwoord op datzelfde verzoek (threads, pools) |
| `--free TEKST` | verzoeken met deze tekst (bv. pool-handshake `SETINFO`) tellen niet mee |
| `--shim PAD` | klok-shim gebruiken |

Uitvoer: per richting hoeveel berichten vergeleken zijn en welke verschillen, met de eerste afwijkende bytes;
eindoordeel `UITGAAND IDENTIEK/WIJKT AF, INKOMEND IDENTIEK/WIJKT AF`. "Identiek" alleen als echt alles vergeleken is.
Meldt ook: gestopte service (met foutuitvoer), afgekapte opnames, TLS die niet ontsleuteld is opgenomen.
Inkomende TLS-verbindingen worden met TLS nagespeeld.

## 4. Meerdere services samen naspelen (`replay_cluster.py`)

Alle services draaien opnieuw tegen hun echte, gedeelde afhankelijkheid (Redis, memcached, PostgreSQL). Een proxy
laat de verzoeken alleen door in de volgorde van de opname, zodat de race tussen services opnieuw gebeurt.

`python3 replay_cluster.py OPNAME.bin [OPNAME2.bin ...] --service "PID=commando {port}" ... --dep host:poort --dep-env NAAM [opties]`

| Optie | Wat |
|---|---|
| `opname ...` | één opname per host (meerdere hosts) |
| `--service "PID=cmd"` | per service, herhaalbaar |
| `--dep`, `--dep-env` | echte afhankelijkheid, en de variabele waarmee de service de proxy-poort krijgt |
| `--dep-pid` | afhankelijkheid zit in de opname: volgorde op haar ontvangstklok (nodig over hosts) |
| `--concurrent` | services met threads: inkomende verzoeken overlappend afvuren, zoals in de opname |
| `--free TEKST` | verbindings-handshakes buiten de volgorde |
| `--mask REGEX` | bytes die elke run anders zijn negeren (bv. sessiesleutel van PostgreSQL) |
| `--init`, `--check` | beginstand zetten, eindstand tonen |
| `--port`, `--shim` | eerste poort, klok-shim |

Kan ook: meerdere verbindingen per service (verzoeken op inhoud opgeëist), gelijke verzoeken naar hun eigen client
(met shim), vastlopen meteen melden met waarop gewacht werd, aantal echt verschillende bodies tonen, dode services
melden. Eindoordeel: `CLUSTER-REPLAY IDENTIEK` of `WIJKT AF (n verschillen)`.

## 5. Deterministische simulator met time-travel (`dtr.py`)

Het oorspronkelijke idee: alle niet-determinisme (virtuele klok, randomness, netwerklatentie) via een simulator.
Zelfde seed en code geven exact dezelfde trace.
- `send`, `timer`: berichten en timers tussen nodes.
- `forward`, `run(invariant)`: stap voor stap of tot een invariant breekt.
- `goto(stap)`, `back()`: vooruit en achteruit door de tijdlijn.
- `save`, `load`, `replay`: opname bewaren en controleren dat de replay exact dezelfde trace geeft.
- Demo: `scenario.py` (orders met een bewuste race tussen timeout en late "ok"), `demo.py` (zoekt de seeds met de
  bug, legt vast, speelt na).
- `bpf_to_trace.py` en `trace_player.py`: echte bpftrace-opnames in de simulator afspelen, met `goto` en `back`.

## 6. Analyse en hulpmiddelen

| Bestand | Wat |
|---|---|
| `recfile.py` | leest opnames (en het klokbestand ernaast), maakt records voor tests |
| `race_analyze.py` | toont welke GET/SET van welke service elkaar overlappen (de race zichtbaar maken) |
| `rec_check.py` | vergelijkt client- en serveropname per verbinding |
| `xhost_check.py`, `xhost_order_check.py` | koppelen over twee hosts op inhoud; volgorde op verzendtijd tegenover de volgorde bij Redis |

## 7. Controles

| Bestand | Controleert |
|---|---|
| `iov_check.py` | `writev`/`readv`/`sendmsg`/`recvmsg` met de juiste bytes |
| `mmsg_check.py N` | `sendmmsg`/`recvmmsg` met N berichten, en de markering boven 64 |
| `uring_check.py` | io_uring RECV/SEND met de juiste bytes en socket |
| `names_check.py` | `-p` (exact en met `*`), standaardlijst, te lange naam geweigerd |
| `clock_check.py` | klok per thread en per kindproces, opnemen en afspelen van lezingen, OpenSSL buiten beeld |
| `test_echt.py`, `test_dtr.py` | 61 unit tests (`python -m unittest test_echt test_dtr`) |

## 8. Testservices en testscripts

- Race-demo (ticketverkoop met een check-then-act-bug op een Redis-voorraad) in acht talen: `race_app.py`,
  `race_app.js`, `goracedemo/`, `racedemo/` (Java, Ruby, PHP, Perl, C). Opties: `THREADED=1` (threads, of een
  proces per verzoek in PHP), `PREFORK=N` (Python), `TLS_CERT` (HTTPS), `REDIS_TLS=1`.
- Andere afhankelijkheden: `race_mc.py` (memcached), `race_pg.py` (PostgreSQL), `race_wsgi.py` (gunicorn),
  `racedemo/race_fpm.php` (php-fpm), `uring_echo.c` (io_uring, met of zonder Redis).
- Scripts die opnemen en meteen naspelen: `rec_race.sh <taal>`, `rec_mc.sh`, `rec_pg.sh` (`TLS=1`),
  `rec_gunicorn.sh` (`W=` voor workers), `rec_fpm.sh`, `rec_tls.sh` (`A_SVC`/`B_SVC`). Gemeenschappelijk: `N=` aantal
  verzoeken, `KLOKOP=1` kloklezingen opnemen, `RECFLAGS=` extra recorderopties.
- Twee hosts: `xhost_race_start.sh a|b REDIS_HOST`.
- Overheadmetingen: `bench_*.ps1`, `bench_http.py`, `svc_http.py`.

## 9. Getest op

- **Kernels:** Debian 13 met 6.12.118, en een kloon met 6.1.0-47 (Debian 12-kernel); alle talen, TLS en io_uring op beide.
- **Talen:** Python, Node, Go, Java, Ruby, PHP, Perl, C; met en zonder threads; forken (PHP, prefork Python,
  gunicorn, php-fpm).
- **Afhankelijkheden:** Redis (ook met TLS), memcached, PostgreSQL (ook met TLS en `--dep-pid`). Node naar Redis met
  TLS: 200 verzoeken met threads en 30 zonder, cluster- en enkele replay identiek (`rec_outtls.sh`).
- **Opstellingen:** één host, twee hosts, tot 200 gelijktijdige verzoeken.

## 10. Wat niet kan (nog)

- Go: de klok zelf bij de replay sturen (Go leest de tijd buiten libc). De `Date`-header en de koppeling van gelijke
  verzoeken lukken wel, als de service het meedoet (`go_racedemo/main.go`: Date uit `DTR_DATE_FILE`, labels per
  Redis-write).
- TLS bij Java (JSSE, geen libssl). Go en Python asyncio werken alleen met een kleine ingreep in de service
  (`tls_go_java/`, gemeten door die sessie: Go niet-threaded met 30 en 200 verzoeken, Python met 30). Node werkt via
  `node_tag.js`, ook uitgaand TLS naar Redis.
- Gelijktijdige verzoeken zonder labels (Node of Go zonder preload of labels): geen betrouwbare koppeling tussen
  inkomend en uitgaand verzoek bij gelijke verzoeken.
- io_uring: task_work die bij de terugkeer van een andere syscall dan `io_uring_enter` draait, legacy
  `PROVIDE_BUFFERS` en buffergroepen met bgid 64 of hoger. Accept, connect, multishot en ring-buffergroepen wel.
- Meer dan 1024 berichten per `sendmmsg`/`recvmmsg` (grens van de kernel), stukken boven 8 KB, fd's boven 16384 bij
  fork.
- De beginstand van de afhankelijkheid zit niet in de opname (`--init`); alle uitgaande verbindingen van een
  service gaan naar dezelfde afhankelijkheid.
- Opnames van TLS-verkeer bevatten de inhoud in klare tekst: behandel ze als geheim.
