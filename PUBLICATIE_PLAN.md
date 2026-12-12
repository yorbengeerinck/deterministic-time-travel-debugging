# Publicatieplan (notitie)

Bron: advies over publiek maken van de tool (gedistribueerde time-travel debugging).
Deze notitie staat in de projectmap. Er is niets op GitHub gezet.

## 1. Wat moet er in de repo staan vóór publiek

- **Aha-demo bovenaan de README**: een korte opname (asciinema of vhs-GIF) waarin een echte
  bug tussen twee services gebeurt, en je die lokaal terugspoelt en inspecteert.
  - Status: nog niet. We hebben wel een opname van een race in de simulator (`demo.py`), maar die
    is een simulatie, geen echte services. Een echte race tussen services ontbreekt nog.
- **Eén werkend docker-compose voorbeeld**: iemand reproduceert in 2 minuten een kleine crash en
  spoelt terug.
  - Status: nog niet. We hebben losse containers en images, geen compose-bestand.
- **Systeemvereisten en overhead-cijfers**: kernelversie, CPU/RAM-overhead, en of het kan crashen.
  - Status: kernels getest: 6.18 (WSL2) en 6.12 (Debian 13). Overhead is nog NIET gemeten.
    Crashgedrag is nog niet getest onder belasting.
- **Licentie kiezen**:
  - Apache 2.0 of MIT: maximale adoptie.
  - AGPL-3.0 of BSL: voorkomt dat cloudpartijen het 1-op-1 als SaaS aanbieden.
  - Status: nog niet gekozen. Beslissing van de eigenaar.

## 2. Hoe bereik je de juiste mensen

- **Show HN**: feitelijke titel, bijvoorbeeld
  "Show HN: [Naam] - Deterministic record-and-replay debugging for distributed systems".
  Zet de architectuurkeuzes in de eerste comment (non-determinisme in netwerk-I/O, syscalls, klokken).
- **Reddit en Lobsters**: r/programming, r/linux, r/DistributedSystems, en r/rust of r/golang
  afhankelijk van de taal. Lobsters alleen met uitnodiging.
- **Echte bug als showcase**: reproduceer een bekende race in een open-source tool (Kafka, Postgres,
  een Go-microservice) en laat zien dat de tool hem blootlegt waar logs faalden.
- **Awesome-lijsten en communities**: awesome-ebpf, awesome-distributed-systems, awesome-debugging,
  eBPF Slack, Rust Discord, distributed-systems groepen.

## 3. Wanneer publiek

- Pas publiek als één end-to-end scenario betrouwbaar opname en afspelen doet, met twee services die
  met een database praten.
- Zet in de README expliciet wat werkt en wat niet. Voorbeeld:
  "Werkt nu: TCP op Linux 6.12 en 6.18, Python/C/Perl/Node/Go/Java/Ruby/PHP.
  Niet: UDP, io_uring, meerdere hosts met gedeelde tijdlijn, faults (drops, partities)."

## Overhead (gemeten, 4 december 2026)

Testopzet: C-client op `test` (kernel 6.1.0-50) stuurt 20.000 berichten van 12 bytes naar de
C-server op `test2` (kernel 6.12.118), één verbinding, vijf runs per variant.
Tijd gemeten op de client, via `date +%s%N` rond de aanroep.

| variant | gemiddeld | spreiding |
|---|---|---|
| zonder tracer | 42,8 ms | 29 tot 64 ms |
| met `trace_sys.bt` op beide hosts | 230,8 ms | 130 tot 401 ms |

Overhead op deze worst case: ruwweg 440 procent, dat is ongeveer 9 µs extra per bericht.

Splitsing van de kost (zelfde opzet, vijf runs per variant):

| variant | zonder | met | overhead |
|---|---|---|---|
| alleen probes, geen actie (`split_attach.bt`) | 49,6 ms | 51,8 ms | 4 % |
| enter-opslag per syscall, geen events (`split_enter.bt`) | 47,2 ms | 68,6 ms | 45 % |
| lichte tracer met events (`trace_light.bt`) | 41,6 ms | 292 ms | 600 % |

Nieuwe recorder (libbpf, ring buffer, per-task opslag; `recorder.bpf.c`, `recorder.c`):

| variant | zonder | met | overhead |
|---|---|---|---|
| JSON-tekst per event in userspace, wake-up per event | 30 ms | 577 ms | 1824 % |
| binaire records, wake-up per event | 45 ms | 223 ms | 395 % |
| binaire records, geen wake-up, lezer pollt elke 10 ms | 35 ms | 86 ms | 145 % |

Met de laatste versie en `-n` (zonder inhoud): 138 %. Het kopiëren van de inhoud kost dus weinig.
De grote winst kwam van twee dingen: geen tekstopmaak in de userspace, en geen wake-up per event in de kernel.
Gemiste events: 0 in de geteste runs. Alle acht talen kloppen cross-host met de nieuwe recorder.
Ruwe data: `bench_recorder.csv`. Script: `bench_rec.ps1`.

Echte service (`svc_http.py`, HTTP-server met SHA-256 over 512 KB per verzoek, 4 KB antwoord),
2.000 verzoeken per run op nieuwe verbindingen, client op `test`, server op `test2`, vijf runs per variant:

| variant | gemiddeld | overhead |
|---|---|---|
| zonder recorder | 3758 ms | - |
| met recorder (inhoud aan) | 3820 ms | 1,7 % |

De recorder legde 6.000 records vast (ongeveer drie per verzoek) en miste er 0.
Let op: de spreiding is groot (3261 tot 4173 ms), dus 1,7 procent ligt binnen de ruis. Eerlijk: het is "geen meetbare overhead".
Script: `bench_service.ps1`, service: `svc_http.py`, client: `bench_http.py`. Ruwe data: `bench_service.csv`.

Herhaling met 15 runs per variant, om en om (baseline en recorder wisselen per run):

| variant | gemiddelde | mediaan | spreiding |
|---|---|---|---|
| zonder recorder | 3641 ms | 3655 ms | 3284 tot 3882 ms |
| met recorder | 3857 ms | 3846 ms | 3387 tot 4228 ms |

Overhead: 5,9 procent op het gemiddelde, 5,2 procent op de mediaan. De eerdere 1,7 procent (vijf runs) was te laag.

Profiel (bpf-statistieken, 2.000 verzoeken): de eBPF-programma's kostten samen ongeveer 104 ms,
de recorder in de gebruikersruimte ongeveer 60 ms. Dat is ruim 4 procent van de looptijd.
De duurste onderdelen: sendto-enter (ongeveer 3 µs per aanroep, waarschijnlijk het aanmaken van de
per-task opslag) en accept4 (ongeveer 1,7 µs). Schrijf- en leesprobes kosten ongeveer 0,2 µs per aanroep.

Optimalisatie (5 december 2026): de per-task opslag wordt niet meer bij elke exit verwijderd en bij
de volgende enter opnieuw aangemaakt. In plaats daarvan blijft de opslag bestaan en zetten we een vlag
(`active`). Dat scheelt een allocatie en vrijgave per syscall.

| meting | voor | na |
|---|---|---|
| echte service, gemiddelde (15 runs) | 5,9 % | 1,4 % |
| echte service, mediaan (15 runs) | 5,2 % | 1,8 % |
| worst case, 20.000 kleine berichten (5 runs) | 145 % | 99 % |

Alle acht talen kloppen cross-host na de wijziging (bytes, inhoud, causale volgorde). Gemiste events: 0.

Tweede optimalisatie (5 december 2026): `fexit`-probes (BPF-trampolines) op `ksys_write`, `ksys_read`,
`__sys_sendto` en `__sys_recvfrom` in plaats van acht syscall-tracepoints. Eén probe per syscall heeft de
argumenten en de returnwaarde, dus de enter-probe en de per-task opslag vallen weg.
Gemeten na een herstart van de VM's: de baseline is daardoor trager dan bij de vorige metingen, dus
vergelijk alleen binnen dezelfde run.

| meting | runs | zonder | met | overhead |
|---|---|---|---|---|
| worst case, 20.000 kleine berichten | 10 | 90,2 ms | 164,8 ms | 83 % (was 99 %) |
| worst case, zonder inhoud (`-n`) | 10 | 90,2 ms | 158,0 ms | 75 % |
| echte service, gemiddelde | 15 | 5404 ms | 5324 ms | niet meetbaar (-1,5 %) |
| echte service, mediaan | 15 | 5382 ms | 5287 ms | niet meetbaar |

Op de echte service is het verschil kleiner dan de ruis tussen runs. Alle acht talen kloppen cross-host.

Waar zit de rest van de kost (worst case, uitgesplitst met tijdelijke varianten):
- vloer: `fexit`-probes die meteen terugkeren: ongeveer 25 tot 29 %. Dat is de prijs van deze aanpak zelf.
- tot en met de socket-lookup: ongeveer 33 %.
- data kopiëren: ongeveer 8 procentpunt (verschil tussen met en zonder inhoud).

Langere meting (200.000 berichten per run, 7 rondes, om en om): de baseline zelf springt tussen
ongeveer 470 ms en ongeveer 1.050 ms. Dat is ruis van de VM-omgeving, groter dan de effecten die we meten.
Gemiddelden zijn daarom niet bruikbaar; de snelste run per variant wel:

| variant | snelste run | t.o.v. baseline |
|---|---|---|
| zonder recorder | 464 ms | - |
| recorder met inhoud | 619 ms | +33 % |
| recorder zonder inhoud | 605 ms | +30 % |

Conclusie: in de worst case zit de recorder dicht bij de vloer van deze aanpak (ongeveer 25 tot 29 %).
Verdere optimalisatie van onze eigen code kan hooguit enkele procentpunten opleveren, en dat valt op deze
VM's binnen de ruis. Sneller kan alleen met een andere aanpak (zie hieronder), elk met een prijs.
Vereist: kernel met BTF en fexit-ondersteuning (getest op 6.12; de functienamen moeten in `/proc/kallsyms` staan).

Conclusie: het aanzetten van probes is goedkoop. De kost zit in de map-schrijfacties in bpftrace.
Het kopiëren van de inhoud (`str()`) was niet de hoofdoorzaak: de lichte tracer is niet sneller dan de volledige.
Een echte verbetering vraagt een eigen recorder met een ring buffer in plaats van bpftrace-maps.
Dit is het slechtste geval: kleine berichten, geen werk per bericht, en alle syscalls worden getraceerd.
Bij echte services met meer werk per bericht ligt de relatieve overhead lager. Dat is nog niet gemeten.
Ruwe data: `bench_overhead.csv` in de projectmap. Script: `bench_overhead.ps1`.

## Race-demo (Aha-demo, gemaakt op 5 december 2026)

Scenario: twee Python-services (A en B) verkopen tickets uit één voorraad in Redis (`race_app.py`).
De fout: check-then-act zonder lock. Een venster van 5 ms (`SLEEP`) maakt de race reproduceerbaar.
Client (`race_client.py`): 30 tegelijke aanvragen, verdeeld over A en B. Voorraad was 10.

Resultaat: alle 30 aanvragen kregen "ok". De voorraad in Redis stond op 5. Er zijn dus 30 tickets
verkocht van 10, en 25 terugschrijvingen zijn verloren.

De opname (`race.bin`, recorder op de Redis-host) laat zien waar het misging: `race_analyze.py` toont
de tijdlijn van GET- en SET-commando's per service. Bijvoorbeeld: twee services lezen de voorraad 9
voordat er een van beide terugschrijft, en beide schrijven "9". Samenvatting: waarden 5 tot 9 zijn elk
door twee services teruggeschreven (lost update).

Eerlijke beperkingen van de demo:
- De 5 ms wachttijd is bewust groot gemaakt. In productie is het venster kleiner.
- De opname laat de volgorde van de berichten zien.

Replay (protocol-onafhankelijk, `replay.py`, 5 december 2026):
- De recorder legt nu de volledige inhoud vast (tot 8 KB per event) en ook het openen en sluiten van
  verbindingen (accept, socket, close). Binair formaat: kop van 40 bytes plus inhoud (`recfile.py`).
- `replay.py` speelt één service opnieuw af. Uitgaande verbindingen worden door een stub nagespeeld, inkomende
  door een client, beide als bytestroom per verbinding. Opeenvolgende stukken in dezelfde richting worden
  samengevoegd, dus het maakt niet uit hoe de service zijn bytes over aanroepen verdeelt. Het protocol maakt
  voor de replay niet uit: dezelfde code speelt HTTP (inkomend) en Redis (uitgaand) na.
- Race opnieuw opgenomen met enkelvoudige services (één verzoek tegelijk per service): 19 tickets verkocht van 10.
- Replay van service A en service B: het uitgaande verkeer naar Redis is exact gelijk aan de opname
  (27 en 26 segmenten, 0 verschillen). Bij het inkomende verkeer verschilt alleen de Date-header.
- Een gewijzigde service (voorraad min 2 in plaats van min 1) wordt direct gevonden: de replay meldt het
  eerste verschil bij `SET stock`, met de waarde uit de opname (9) en uit de replay (8).

Uitbreidingen (5 december 2026):
- Klok: de recorder schrijft bij de start het verschil tussen wandklok en TAI weg. `replay_clock.so`
  (LD_PRELOAD, `--shim`) geeft de service tijdens de replay de wandkloktijd uit de opname, telkens op het
  moment van het opgenomen antwoord. Resultaat race4, service A: 27 uitgaand en 15 inkomend, 0 verschillen
  (dus ook de Date-header klopt). Zonder shim wijkt het inkomende af. Alleen CLOCK_REALTIME wordt vervangen;
  de monotone klok blijft echt, want die dient voor timeouts.
- Koppelen op inhoud (`--match inhoud`): de stub antwoordt op basis van de bytes van het verzoek, niet op
  basis van welke verbinding het is. Inkomende verzoeken worden dan tegelijk afgevuurd, met dezelfde onderlinge
  starttijden als in de opname. Service met threads en connection pool (race5): GET en SET 34 van 34 gelijk,
  inkomend 15 van 15 gelijk. Wat nog verschilt: de pool opende in de opname 4 verbindingen en in de replay 3,
  dus de verbindings-handshake (CLIENT SETINFO) komt een keer minder voor. Hoeveel verbindingen een pool opent
  hangt af van de thread-planning en is niet deterministisch. Op volgorde koppelen geeft hier 17 en 8 verschillen.
- Cluster-replay (`replay_cluster.py`): meerdere services tegelijk, tegen de echte Redis. Een proxy laat de
  verzoeken van alle services alleen door in de volgorde van de opname. Race4 (A en B, voorraad 10):
  52 van 52 verzoeken in opnamevolgorde, antwoorden aan clients gelijk aan de opname (A 10 keer ok, B 8 keer
  ok, samen 18 tickets van 10 verkocht), eindstand Redis 0. De race wordt dus exact nagespeeld.
  Met `--shim` krijgt elke service zijn eigen klok uit de opname en worden de antwoorden aan clients byte voor
  byte vergeleken: ook met headers (Date) identiek. Tegenproef zonder werkende shim: beide services wijken af.

Andere talen en twee hosts (5 december 2026):
- De race-service is nagebouwd in Node (`race_app.js`) en Go (`goracedemo/`), op één host opgenomen en samen
  afgespeeld. Python en Node: volledig identiek, ook met headers. Go: alle verzoeken en bodies identiek, maar
  de Date-header verschilt, want Go leest de klok rechtstreeks uit de vDSO en `replay_clock.so` ziet dat niet.
- Fout gevonden en opgelost: Node antwoordt met `writev`, dat de recorder niet volgde. De replay meldde toen
  ten onrechte "identiek" (2 van 50 verzoeken, geen antwoorden vergeleken). De recorder volgt nu ook `writev`
  en `readv` (hoogstens 8 stukken per aanroep), en beide replay-scripts melden alleen nog "identiek" als alles
  afgespeeld en vergeleken is. `sendmsg` en `recvmsg` worden intussen ook gevolgd (zie hieronder); `sendmmsg` en `recvmmsg` ook, `io_uring` ook (zie hieronder).
- Twee hosts (Python-service plus Redis op host 1, Node-service op host 2, een recorder per host; geef beide
  opnames aan `replay_cluster.py`). Volgorde op de verzendtijd van elke host hangt af van NTP. In de eerste
  opname (host 1 kort na het opstarten) stond de volgorde op 6 plaatsen anders dan wat Redis ontving en liep
  de replay mis (43 van 45 verzoeken, 18 verschillen). Met `--dep-pid` (volgorde op de ontvangsttijden van
  Redis, één klok) is dezelfde opname volledig identiek: 45 van 45. Twee verse opnames daarna, met beter
  gesynchroniseerde klokken: allebei identiek, met en zonder `--dep-pid` (48 van 48 en 51 van 51).
  Advies: neem de afhankelijkheid mee op en gebruik `--dep-pid`.

Alle acht talen afgespeeld (5 december 2026):
- Race-service ook in Java, Ruby, PHP, Perl en C (`racedemo/`). Opnemen en afspelen: `sh rec_race.sh <taal>`.
- Gevonden en opgelost: (1) Java accepteert in een thread "HTTP-Dispatcher" en werd niet opgenomen; de recorder
  filtert nu op de naam van het proces. (2) Go beantwoordt verbindingen niet altijd in de volgorde van accept;
  de replay speelt inkomende verzoeken nu af in de volgorde van beantwoorden. (3) Een vaste poort bleef na een
  vorige run bezet (Java: BindException, onzichtbaar); standaard nu een vrije poort, en een gestopte service
  wordt gemeld. (4) Ook op één host kan de volgorde op verzendtijd afwijken van wat Redis las (Node, 44 van 49);
  met `--dep-pid` speelt dezelfde opname volledig identiek af.
- Daarna drie rondes over alle acht talen: 24 van 24 met alle verzoeken in volgorde en gelijke bodies. Met klok
  ook headers identiek voor zeven talen; Go niet (leest de klok uit de vDSO).
- Java kan met klok toch op de Date-header afwijken: in een eerdere ronde duurde het eerste verzoek 155 tot
  180 ms (opwarmen van de JVM), de header viel in de seconde vóór het verzenden, en de shim kent per verzoek
  maar één tijd. Kloklezingen zelf worden niet opgenomen.

Services met threads en meerdere Redis-verbindingen (5 december 2026):
- `THREADED=1 sh rec_race.sh <taal>` voor Python (connection pool), Node, Go, Java, Ruby, Perl en C (een
  Redis-verbinding per verzoek). PHP heeft in de command line geen threads en is niet getest.
- Cluster-replay uitgebreid: een service mag meerdere verbindingen openen (verzoeken worden op inhoud herkend),
  `--concurrent` vuurt inkomende verzoeken overlappend af, en `--free TEKST` (hier SETINFO) houdt de
  handshake van een pool buiten de volgorde, want een pool opent niet elke run evenveel verbindingen.
- Twee rondes over zeven talen: 14 van 14 met alle verzoeken in volgorde en gelijke antwoordbodies. Met
  klok-shim wijken de volledige antwoorden bij Go altijd af (vDSO) en soms bij Python, Java en C (5 van de 14
  runs in totaal, Go meegeteld); er is maar een klok per proces, dus bij overlappende verzoeken kan een
  Date-header in een andere seconde vallen.

Beperkingen van de replay:
- De service moet zijn afhankelijkheid op een instelbaar adres laten verbinden (hier `REDIS_PORT`).
- Events groter dan 8 KB worden afgekapt; zo'n verbinding wordt als niet-afspeelbaar gemarkeerd.
- Koppelen op inhoud werkt alleen als gelijke verzoeken (zelfde bytes) in opnamevolgorde mogen worden
  beantwoord; verzoeken met een willekeurig id of tijdstempel erin vinden geen match.
- Cluster-replay: de beginstand van de afhankelijkheid staat niet in de opname (`--init`); alle uitgaande
  verbindingen gaan naar dezelfde afhankelijkheid. Zonder opname van de afhankelijkheid is de volgorde tussen hosts maar zo goed als NTP.
- Threads binnen één service worden niet gepland zoals in de opname (daarvoor is iets als rr nodig).

## Verdere tests (5 december 2026)

- `writev`, `readv`, `sendmsg`, `recvmsg`: de laatste twee ontbraken in de recorder. Toegevoegd, `iov_check.py`
  controleert alle vier op een VM.
- memcached als afhankelijkheid (`rec_mc.sh`): zonder threads volledig identiek; met threads volgorde en bodies
  gelijk, in deze run soms een `Date` een seconde verschoven (met shim).
- PostgreSQL als afhankelijkheid (`rec_pg.sh`): identiek, mits `--mask` voor de willekeurige sessiesleutel
  (BackendKeyData). Getest met trust-authenticatie en zonder TLS; SCRAM en TLS gebruiken willekeur en zullen niet
  naspelen. Zonder `--dep-pid`, want PostgreSQL forkt per verbinding.
- 200 gelijktijdige verzoeken, 7 talen: de cluster-replay van Ruby liep vast (vrijgave van inkomende verzoeken
  wachtte op verzoeken die de afhankelijkheid in een andere volgorde had gelezen). Gefikst; daarna in 7 van 7
  talen alle verzoeken in volgorde. Zonder shim 7 van 7 identiek, met shim 3 van 7 volledig identiek (de rest:
  `Date`, en bij Node een keer een antwoord op een andere clientverbinding). Bij vastlopen stopt de replay nu
  meteen en meldt waarop hij wachtte.
- Services met threads over twee hosts (Python en Node): 3 runs met 30 en 1 met 200 verzoeken volledig identiek.
- Forkende services: de recorder volgt nu kindprocessen (`sched_process_fork`: geërfde sockets gaan mee;
  opgeruimd bij exec en exit) en de replay neemt een proces samen met zijn kinderen (`--pid` van de ouder).
  PHP met een proces per verzoek (`THREADED=1 sh rec_race.sh php`) en Python met 4 prefork-processen
  (`PREFORK=4 sh rec_race.sh py`): met 30 verzoeken volledig identiek (3 runs elk). Met 200 verzoeken alle
  verzoeken in volgorde; prefork identiek, PHP soms een `Date` of een antwoord op een andere verbinding.
  Grenzen: alleen fd's onder 1024 worden geërfd, sockets blijven niet gevolgd na exec.
- PostgreSQL met `--dep-pid` (forkt per verbinding): 3 van 3 runs identiek.
- gunicorn, 2 masters met elk 4 workers (`rec_gunicorn.sh`): 3 runs met 30 en 1 met 200 verzoeken volledig
  identiek. gunicorn hernoemt zijn processen; de recorder vergelijkt daarom alleen het begin van die naam.
  Andere servers die hun procesnaam wijzigen geef je mee met `-p` (zie hieronder).
- php-fpm met 4 workers achter nginx (`rec_fpm.sh`, de replay spreekt rechtstreeks FastCGI): 3 runs met 30
  verzoeken identiek; met 200 verzoeken alle verzoeken in volgorde, soms een `Date` of een antwoord op een
  andere verbinding.
- Forkende services over twee hosts (Python prefork en PHP met een proces per verzoek): alle verzoeken in
  volgorde; zonder shim 4 van 4 runs identiek, met shim 2 van 4 (anders een `Date` een seconde verschoven).
- Gelijke verzoeken (zelfde bytes) zijn onderling verwisselbaar: met threads kan een antwoord daardoor op een
  andere clientverbinding terechtkomen. Gezien bij Java en Node met 200 verzoeken.

- Te volgen processen zijn nu een optie: `./recorder -p NAAM -p 'begin*' uit.bin` (vervangt de standaardlijst, dus
  de afhankelijkheid meegeven). Bij het stoppen toont de recorder per procesnaam het aantal berichten, en waarschuwt
  hij als er niets is. Zo valt een gemiste service al bij de opname op, zolang je het overzicht leest.
  `names_check.py` controleert dit op een VM.
- PostgreSQL met 200 verzoeken: 3 van 3 runs identiek.
- gunicorn met `gthread` (2 workers van 8 threads): 3 runs met 30 en 1 met 200 verzoeken identiek.
- TLS: zie hieronder (intussen ingebouwd).
- Regressie met de nieuwe recorder: 8 talen, forkende PHP, prefork Python, gunicorn, php-fpm. Zonder shim alle
  cluster-replays identiek. Met shim in deze ronde 7 van 12; php-fpm bleek een `Date` een seconde verschoven, Go
  leest de klok buiten libc om, en node, forkende PHP en prefork Python waren bij herhaling wel identiek
  (de eerste afwijking daar niet nagekeken).

## Klok per thread en TLS (5 december 2026)

- Klok: de shim heeft nu een klok per client in plaats van een per service. Een thread of geforkt proces dat een
  verzoek leest, krijgt de tijd van dat verzoek (`clock_check.py`). Met 200 gelijktijdige verzoeken waren daarna
  Python, Ruby, C, Node, PHP, php-fpm en gunicorn gthread identiek met shim.
- Kloklezingen opnemen (optioneel): draai de service bij de opname met
  `LD_PRELOAD=./replay_clock.so RECORD_CLOCK_FILE=OPNAME.bin.clock` (`KLOKOP=1 sh rec_race.sh <taal>`). Elk verzoek
  krijgt bij de replay precies die waarden terug. Kosten per kloklezing: onder een halve microseconde op de VM.
  Uprobes konden dit niet: `time()` en `gettimeofday()` springen in glibc rechtstreeks naar de vDSO.
  Met 200 gelijktijdige verzoeken daarna identiek: Java, Perl, Python, C, forkende PHP, prefork Python (1 run
  elk, na de laatste aanpassing). Dit vraagt wel een ingreep bij het starten van de service; zonder valt de replay
  terug op het antwoordmoment.
- Grenzen: een event loop (Node) bedient meerdere verzoeken door elkaar, dan worden de lezingen niet toegewezen.
  Go leest de klok buiten libc om. Het klokbestand houdt ruim een miljoen lezingen; daarna worden ze niet bewaard.
- TLS: de recorder hangt uprobes aan `libssl` (`SSL_read`, `SSL_write` en varianten) en neemt de ontsleutelde
  inhoud op; de versleutelde bytes op de socket laat hij weg. `-s PAD` kiest een andere libssl.
- Replay: inkomende TLS-verbindingen speelt de client weer met TLS af (certificaat niet gecontroleerd).
  Naar de afhankelijkheid spreken stub en proxy klare tekst: zet TLS daar uit in de service voor de replay.
- Getest: HTTPS naar Python en PHP plus TLS naar Redis (`rec_tls.sh`): identiek zonder threads met 30 en 200
  verzoeken, en met threads of fork met 30; met 200 en threads of fork een keer een antwoord op een andere
  verbinding. PostgreSQL met TLS (`TLS=1 sh rec_pg.sh`): 3 runs met 30 en 1 met 200 identiek.
- Werkt niet: programma's die libssl niet zelf op de socket laten werken (Node, Python asyncio) of geen libssl
  gebruiken (Go, Java). De replay herkent dat en meldt het. Ruby en Perl met TLS zijn niet getest.
- Forkende PHP met TLS naar Redis (3 runs, 200 verzoeken, opgenomen klok): een run had alleen een `Date`-verschil;
  twee runs hadden bodies die van verbinding wisselden (8 tot 12 van 100). Dat is het eigendomsprobleem bij
  TLS-handshakes, niet de klok. Nulmeting over 8 runs (200 verzoeken, opgenomen klok, threads): Date-verschil in 1 run (PHP met TLS), bodies
  die van verbinding wisselen in 5 runs (PHP-TLS, Java). Een andere klokvolgorde (vaste laatste waarde) is daarom
  niet doorgevoerd: het Date-probleem is zeldzaam en een andere regel kan andere talen breken.
- Gelijke verzoeken blijven onderling verwisselbaar: met threads of fork en 200 verzoeken kan een antwoord op een
  andere clientverbinding komen. `sendmmsg` en `recvmmsg` worden nu ook opgenomen (`mmsg_check.py`); `io_uring` ook (zie hieronder).

## Opgenomen klok en TLS verder getest (6 december 2026)

- Opgenomen klok (`KLOKOP=1`): gunicorn (30 sync, 200 gthread) en php-fpm (30 en 200) identiek; twee hosts met
  prefork Python en forkende PHP: 3 runs met 30 en 1 met 200 identiek; HTTPS en TLS naar Redis zonder threads
  identiek (30 en 200).
- Gevonden en gefikst: OpenSSL leest zelf de klok (bij elke handshake), waardoor de opgenomen waarden opschoven.
  De shim telt lezingen uit libssl en libcrypto niet meer mee.
- Rest: forkende PHP met TLS naar Redis leest ook buiten OpenSSL om tijdens de handshake; in de replay (zonder TLS)
  zijn er minder lezingen en kan de `Date` bij een secondegrens verschillen (4 van 100 verzoeken in een run).
- TLS met Ruby en Perl (`A_SVC=... B_SVC=... sh rec_tls.sh`): identiek met 30 en 200 verzoeken, met en zonder
  threads.
- 200 verzoeken, 3 keer herhaald met opgenomen klok: Perl, Python, prefork Python identiek; C identiek op 1 enkele
  replay na (bij 4 herhalingen niet teruggezien); Java en forkende PHP soms een antwoord op een andere verbinding
  (gelijke verzoeken), geen datumverschillen in de cluster-replay.
- Vol klokbestand (1,2 miljoen lezingen, 4 threads): de eerste 1048576 blijven, de replay meldt het verlies.
  Zo'n volle opname inlezen kostte 7 s en 500 MB geheugen.
- Recorder met 32 `-p` namen en 200 verzoeken: niets gemist, replay identiek. Een 33ste naam wordt geweigerd.

## Gelijke verzoeken naar de juiste client (6 december 2026)

- De recorder bewaart het threadnummer al: daaruit leidt de replay af voor welk inkomend verzoek een service iets
  aan haar afhankelijkheid vroeg. De shim noteert bij de replay voor welke client een thread verstuurt, en de proxy
  of stub geeft bij gelijke verzoeken het antwoord dat bij die client hoort. Werkt dus alleen met `--shim`.
- Gemeten met 200 verzoeken: met shim was in de nagekeken runs (Java, TLS met Python en forkende PHP, Python, Node)
  geen enkele antwoordbody meer verwisseld. Zonder shim komt dat nog voor (bv. 2 tot 8 van 100 bodies). De
  cluster-replay meldt nu hoeveel bodies echt verschillen.
- Niet voor event loops (Node): daar is uit het threadnummer niet af te leiden voor wie een verzoek was. Dat Node
  in de run met shim geen wissels had, is dus geen garantie.
- Wat met shim overblijft zijn headerverschillen: `Date` bij Java zonder opgenomen klok, Node, en forkende PHP met
  TLS naar Redis. Go leest de klok buiten libc om.

## sendmmsg en recvmmsg (6 december 2026)

- De recorder volgt nu `sendmmsg` en `recvmmsg` (per bericht de bytes uit `msg_len` en de iovecs). Controle met
  `mmsg_check.py` op een VM: de verzonden bytes komen compleet binnen. Gelijk aan `writev`/`sendmsg`.
- Gezien: `recvmmsg` op een stroomsocket leest alles in één bericht; de test gebruikt MSG_DONTWAIT zodat hij niet
  hangt.
- Na deze wijziging: 8 talen, threads, gunicorn, php-fpm en TLS (Python/PHP met Redis-TLS) bleven identiek op
  de gebruikelijke runs; Go laat de bekende klokverschillen zien.
- Grens: per aanroep tot 64 berichten. 128 weigert de kernel-verifier (programma te groot). Bij meer berichten
  zet de recorder een markering: de opname geldt dan als onvolledig, en `mmsg_check.py` meldt dat (80 en 100
  berichten: `opname compleet: False`). Eerder werd het stil afgekapt.
- Niet gedaan: `io_uring`.
## io_uring, tweede kernel en Node (6 december 2026)

- io_uring: SEND en RECV worden opgenomen bij voltooiing (`tp_btf/io_uring_complete`). De bytes komen uit de
  buffer van het verzoek, de socket uit het socketobject (niet het fd-nummer), en het proces uit de socket. Zo
  werkt het ook als de kernel het in een worker afhandelt. Getest met `uring_echo.c` (io_uring naar een client en
  naar Redis): enkele replay en cluster-replay identiek, 12 verzoeken, 10 ok en 2 sold-out.
  Niet: SENDMSG/RECVMSG via io_uring, multishot, buffer-groepen, accept/connect via io_uring.
- Tweede kernel: een klon van de testVM draait nu kernel 6.1.0-47 (Debian 12). Recorder, checks, races (py, node,
  ruby, php, perl, c, py-threads, perl-threads, php-fork, prefork, gunicorn, php-fpm) en io_uring met Redis zijn
  identiek op 6.1 (zie de regressie). Java, Go en TLS zijn op die VM niet getest.
- Node: met één verzoek tegelijk 4 van 4 identiek met opgenomen klok. Met gelijktijdige verzoeken en threads
  geen betrouwbare koppeling: een event loop heeft geen causale link tussen een inkomend en een uitgaand verzoek.
  Gebouwd (node_tag.js): een preload met AsyncLocalStorage labelt elke schrijfactie naar een andere socket met het
  inkomende verzoek. Bij de opname komt dat als gewoon verkeer in de opname (`NODETAG=1 sh rec_race.sh node`), en
  `sessions_of` koppelt elk uitgaand verzoek aan zijn inkomende verbinding: 274 van 274 verzoeken in de threaded
  opname hebben nu een eigenaar. Replay: de labels komen live binnen (Tags), en de proxy en de stub gebruiken ze.
  Resultaat: zonder threads (200 verzoeken, met preload) cluster- en enkele replay 2 van 2 identiek; threaded met
  200 verzoeken (threads, met node_tag, na de laatste fixes): kernel 6.12 cluster 2 van 3 identiek (1 keer 140
  verschillen, 1 keer vastgelopen); enkele replay 1 van 3. Kernel 6.1: cluster 3 van 3 identiek, enkele replay 2 van 3.
  Dus: het werkt grotendeels, niet betrouwbaar genoeg om het als vast te noemen.
- Threaded Node-replay (6 december, opgelost): de klok-shim gaf bij een event loop altijd een (verkeerde) eigenaar,
  waardoor de node_tag-labels nooit gelezen werden. Nu gaan labels van node_tag.js eerst, en wordt een label
  alleen verbruikt bij een compleet verzoek. Verder: één labelkanaal per service, label vóór de data, en de
  clientpoort pas los als de verbinding dicht is (de service sluit als eerste en poorten worden snel hergebruikt).
  Gemeten: kernel 6.12 6 van 6 runs identiek (cluster en enkel); kernel 6.1 in 11 runs 1 keer 1-2 verschillen
  (niet nader onderzocht). Threaded Java had in de regressie 1 keer 1 verschil.

## Snelheid ten opzichte van wat 'standaard' is

Wat er bestaat (in grote lijnen):
- rr: record-replay voor één Linux-proces. Volwassen, al jaren in gebruik.
- Antithesis: deterministische simulatie van gedistribueerde systemen (commercieel, met een groot team).
- OpenTelemetry en tracing: standaard voor observability, maar zonder replay.
- Jepsen: testen van consistentie in gedistribueerde systemen, zonder replay.

Waar dit project nu staat: een werkende recorder die over hosts heen acht talen vastlegt, met
overhead van ruwweg 5 procent op een realistische service, en een race-demo die de volgorde laat zien.
Wat er nu bij is: replay van een hele cluster samen, met nagespeelde volgorde en klok. Wat ontbreekt om 'standaard' te worden: thread-planning binnen een service, staat van databases, en schaal.

Inschatting van de tijd (eigen ruwe schatting, geen garantie):
- Een bruikbare recorder met goede documentatie, installatie en een CLI: ongeveer een tot twee maanden
  werk, mits we de kernel-compatibiliteit en de tests uitbreiden.
- Deterministische replay van meerdere services (zoals rr of Antithesis, maar over netwerken heen):
  maanden tot jaren, en het is onzeker of deze aanpak dat ooit haalt zonder dat de apps veranderen.
  Het is onderzoekswerk.

## Eerlijke stand van het project (per 4 december 2026)

Wat getest is:
- Syscall-tracer (`trace_sys.bt`) en libc-tracer (`trace.bt`), op één host en tussen twee hosts.
- Acht talen cross-host: Python, Perl, C, Node, Go, Java, Ruby, PHP. Bytes en inhoud kloppen.
- Causale volgorde tussen hosts op TAI-tijd (NTP-gesynchroniseerd via chrony): geen recv vóór de
  bijbehorende send, voor alle acht talen. De nauwkeurigheid is die van NTP (ordegrootte milliseconden).
- Kernels: 6.18 (WSL2), 6.12.118 (Debian 13, server) en 6.1.0-50 (Debian 12-kernel op de client).
- Bytes-bug in sendto/recv (laatste byte van korte berichten verdween) is opgelost:
  `str()` reserveert een byte voor de NUL, dus we vragen `ret + 1` op.
- Containers op één host: twee containers, host-pid koppeling via `@gp`.
- Deterministische simulator (`dtr.py`): replay, goto, back, DivergenceError.

Wat niet getest is of nog ontbreekt:
- Lokale runs op de eigen pc gebruiken nog de oude tracer (zonder TAI en de bytes-fix).
- Volgorde tussen hosts is op NTP-nauwkeurigheid. Voor exacte volgorde is een logische klok of
  message-id in de applicatie nodig.
- Overhead (CPU, RAM, latency) en crashgedrag onder belasting.
- Faults: drops, partities, crashes, herstarts.
- Een echte race tussen services als demo.
- Een docker-compose voorbeeld.
- Keuze van licentie.
- Schaal: getest tot 50 threads, niet tot cluster-niveau.

## Volgende stappen (voorstel)

1. Overhead meten: latency en CPU van een echte service met en zonder tracer.
2. Een echte race tussen twee services reproduceren en opnemen (Aha-demo).
3. Een tweede kernel toevoegen (Debian 12, kernel 6.1) en de cross-host run daarop draaien.
4. Een docker-compose bestand maken dat de Aha-demo lokaal reproduceert.
5. Licentie kiezen en README schrijven met de eerlijke beperkingen.

## Stand 6 december, laatste ronde

- Meer dan 200 verzoeken: 500 verzoeken met threads (Node, Express, Python, Perl) op beide kernels. Bodies en
  volgorde kloppen in alle runs die ik heb nagekeken. Wat overblijft: soms een `Date`-header die een seconde
  verschilt. Oorzaak: Node zet de Date uit een cache die op een timer ververst; de preload zet de header nu zelf
  uit de klok van het antwoord (`writeHead`), wat dat verschil sterk terugbrengt maar niet altijd wegneemt.
- Ander framework: Express (`race_express.js`) draait identiek op beide kernels, threaded en niet-threaded.
- Node met TLS: niet mogelijk met de huidige aanpak. De Node-binary heeft geen OpenSSL-symbolen (gestript), dus
  de uprobes vinden de functies niet. Plus: Node gebruikt geheugen-BIO's, dus de socket-koppeling ontbreekt. Apart
  onderzoek nodig.
- Afwijking op kernel 6.1: in de laatste runs met de Date-fix wijkte het niet meer af (4 van 4 runs identiek). Een
  verklaring: dezelfde Date-cache-oorzaak, die op 6.1 anders getimed werd. Niet hard bewezen.
- Nog open: de zeldzame vastlopende cluster-replay bij Express met 500 verzoeken (1 keer gezien).

## Afronding 6 december, avond

- Date: de replay zet per clientpoort de opgenomen Date-seconde in een bestand (`DateSlots`), en de preload leest die
  in `writeHead`. Gemeten: node en express, 500 verzoeken met threads, 15 runs op 6.12 en 6.1: geen Date-verschil meer.
- Vastlopende cluster-replay: oorzaak was dat het label na 200 ms soms nog niet binnen was bij een zware run; de
  wachttijd is nu 2 s. Gemeten: 10 van 10 runs node 500 met threads identiek op beide kernels.
- Node met TLS: NIET af. Getest: de preload vangt ontsleutelde uitgaande data af (`writeHead`/`write`) en de
  TLS-markering komt aan, maar de ontsleutelde inkomende data (`data`-event van de TLS-socket) wordt niet onderschept
  (het HTTP-pad van Node leest anders). De uitgaande schrijfkant werkte wel. Libssl-uprobes zien het verkeer wel,
  maar Node gebruikt geheugen-BIO's, dus er is geen socket-koppeling. Niet opgelost; verder onderzoek nodig.
- Overige talen en Express: identiek in de regressie.

## Node met TLS (6 december, nacht)

- Opname werkt: de preload zet `_consumed` op de TLS-handle vóór de listeners draaien, zodat http de inhoud via
  'data' leest; die ontsleutelde inhoud gaat als DTRPLAIN-berichten naar de recorder, en sessions_of gebruikt die
  in plaats van de versleutelde kernelbytes. Het eerste ontsleutelde stuk markeert de verbinding als TLS.
- Enkele replay (sequentieel en threaded, 250 verbindingen): identiek. Cluster-replay zonder threads: identiek.
- Cluster-replay threaded met 500 verzoeken: af en toe vastlopend. Gemeten: de services ontvangen bij de replay
  maar de helft van de TLS-verbindingen (124 van 250 per service). De overige verbindingen worden wel verstuurd door
  de replay (de TLS-handshake lukt), maar de service krijgt er de data niet van. Vermoeden: het leespad van de
  TLS-socket onder hoge gelijktijdigheid met de `_consumed`-omleiding. Nog niet opgelost.
- Gewone HTTP, threaded, 500 verzoeken: 3 van 3 identiek na terugzetten van de tijdgebaseerde release.

## Node met TLS, vervolg (6 december, nacht)

- Gecorrigeerd: de telling '124 van 250' was een telfout van mij (regels, geen verbindingen). Aan de serverkant krijgen
  alle 250 verbindingen per service een TLS-handshake en data.
- Gevonden en gefikst: de eigenaar (label) werd opgezocht terwijl de lock van de stub en de proxy vastzat. Omdat een
  label tot 2 s kan wachten, blokkeerde dat alle andere verbindingen. Nu buiten het slot. TLS threaded op 6.1: 5 van 5
  identiek (na de fix); op 6.12 nog 3 van 5.
- Gevonden en gefikst: de proxy-wachtrij was 128 en de stub 64; verhoogd naar 4096.
- Gemeten en teruggedraaid: vrijgeven van inkomende verbindingen op de eigenaarvolgorde (gate) maakt het op 6.12 erger.
  De tijdgebaseerde gate blijft.
- Nog open: op 6.12 blijft bij threaded TLS met 500 verzoeken een impasse in de volgorde (sessies wachten op een gate
  die pas opengaat als een verzoek dat zelf op de gate wacht, wordt verstuurd). Dat is een ontwerpgrens van de
  tijdgebaseerde gate, niet van de TLS-ontvangst.
- Let op bij het debuggen: de replay-services krijgen hun THREADED-instelling uit de omgeving; zonder THREADED=1
  draaien ze zonder threads en misleiden de metingen.

## Volgordelogica herontwerp (6 december, slot)

- De volgordelogica kan niet meer vastlopen: wacht de volgorde 20 s op vooruitgang, dan worden de ontbrekende
  verzoeken overgeslagen en gemeld (`overgeslagen: opnamepositie ...`). Een verzoek dat later alsnog komt, gaat
  direct door (`N verzoeken kwamen pas nadat hun beurt was overgeslagen`). Een overgeslagen verzoek maakt de
  replay WIJKT AF, dus het is nooit stil.
- Eigenaar-opzoeking: alleen als er nog een antwoord klaarstaat (anders verbruikt een label zonder verzoek). Buiten
  de locks van proxy en stub.
- Gemeten na het herontwerp: TLS threaded 500 verzoeken: 6.12 6 van 6 identiek, 6.1 4 van 4 identiek (geen vastlopers).
  Gewone HTTP threaded 500: identiek. Python/Perl/PHP-fork/prefork/gunicorn/Node/Express: identiek. Java threaded:
  1 keer 1 verschil (bekend). Unit tests: 63 geslaagd.
- Grens: zonder client-gate (`time-gate`) worden SET-verzoeken overgeslagen die in de replay niet voorkomen, omdat de
  voorraad (en dus het voorwaardelijke SET) afwijkt; de gate blijft daarom aan.

## Eindstand 6 december, avond

- 1000 verzoeken: Node TLS threaded identiek op 6.12 en 6.1. Node plain threaded identiek. Java threaded identiek (1000).
- Java threaded 500: op 6.12 1-2 verwisselde antwoorden per run (van 250); op 6.1 identiek (6 van 6 runs).
  Oorzaak (vermoeden): Java leest de request in een dispatcher-thread en schrijft naar Redis in een worker-thread;
  de klok-shim koppelt een write dan aan de verkeerde client. Oplossing: een Java-agent die labels stuurt, net als
  node_tag.js. Niet gebouwd: apart project.
- Niet-Node talen en gunicorn/php-fpm: identiek in de regressie.


## Uitgaande TLS naar Redis en de open punten (6 december 2026, deel 2)

- Oorzaak van het ontbrekende `DTRPLAIN S`: `node_tag.js` stuurde bij een write vóór de handshake het S-label pas bij
  `secureConnect`. Op dat moment vond het de fd niet (die zit op de TCP-socket). Nu wordt het label bij `connect`
  verstuurd, vóór de SSL_write. Gemeten: 30 verzoeken geven 50 S-labels en 50 R-labels, gelijk aan de 50 commando's
  (eerder 15 S-labels bij 30 commando's).
- Fout "uitgaande verbinding niet teruggevonden": de service sprak TLS naar de stub, die klare tekst spreekt. In
  `race_redis_tls.js` zet `DEP_PLAIN=1` de klare-tekstverbinding aan. `rec_outtls.sh` zet dat alleen in de replay-opdracht.
- De UDP-warm-up `DTRHELLO` werd als uitgaand verkeer vergeleken. `replay.py` slaat hem nu over.
- Gemeten: Node met TLS naar Redis, 200 verzoeken met threads: 250 van 250 in opnamevolgorde, cluster-replay en
  enkele replay identiek. Zonder threads (30): identiek.
- Go met threads (`rec_race.sh go`, 200): uitgaand 152 identiek. Inkomend 100 verschillen, alleen in de `Date`-header
  (Go leest de klok uit de vDSO; bekende grens).
- Regressie na de wijzigingen: Python, Node, Node over HTTPS (200 threads) en Python/PHP met Redis-TLS (`rec_tls.sh`,
  200 threads): alles identiek.
- Ruis: `replay_cluster.py` meldt "zet TLS naar de afhankelijkheid uit" ook bij een geslaagde run. Dat is informatief.
- Niet gedaan: sendmmsg boven 1024 berichten per aanroep, io_uring multishot/buffergroepen/accept/connect, Java
  threaded handoff (apart project). Niet nagegaan: of de libssl-uprobes voor Node nog plaintext-events leveren; de
  replay gebruikt alleen de labels, dus dat speelt nu geen rol.

## Go-klok: de Date-header bij de replay (6 december 2026, sessie Go-klok)

- Uitkomst: de Go-run met threads is identiek voor headers en bodies. Drie runs van `THREADED=1 N=200`
  (`go_rec_race.sh`): elke run cluster-replay IDENTIEK, uitgaand 146 tot 151 verzoeken en inkomend 100 van 100
  zonder verschil, ook de Date-header.
- Gekozen: optie (d), de Date-header uit de opname. Die is de minst ingrijpende die werkt. Opties die zijn
  uitgesloten:
  - (a) patchen van de vDSO in het Go-proces: fragiel en onafhankelijk van de service, niet gedaan.
  - (c) LD_PRELOAD: werkt niet, de tsrv is Go zonder libc-aanroepen voor de klok (dynamisch gelinkt, maar de
    tijd gaat langs de vDSO).
  - (b) eigen Go-build met een overlay van net/http of time: haalbaar, maar vraagt een aangepaste standaardbibliotheek
    en is niet gemaakt. Dit is de weg als de klok zelf (niet alleen de header) gereplayed moet worden.
- Wat er is gebouwd (nieuwe bestanden, voorvoegsel go_):
  - `go_racedemo/main.go` (go.mod erbij): kopie van de race-service. Hij zet de Date-header zelf: zonder
    `DTR_DATE_FILE` de echte tijd (opname), mét die variabele de opgenomen seconde voor de clientpoort
    (int64 little endian op offset 8*poort, zoals replay.py die bijhoudt). Net als `node_tag.js` voor Node.
  - `go_rec_race.sh`: Go-variant van rec_race.sh met eigen poorten (8101, 8102, replay 7550), een eigen
    redis (kopie van de binary als `go_redis6390`, poort 6390) en `-p go_tsrv -p go_redis6390` bij de recorder.
    Zo haalt de recorder het verkeer van andere sessies niet binnen. Standaard volgt de recorder geen `go_tsrv`.
- Geen klok-replay voor Go: `replay_clock.so` blijft ongewijzigd. Alleen de Date-header is exact; andere
  tijdafhankelijke logica in een Go-service wordt niet gereplayed.
- Grens: dit werkt voor deze service, waar de handler de header zelf zet. Een willekeurige Go-service (net/http
  zet Date zelf) vraagt optie (b) of dezelfde eenregelige aanpassing in de service. Niet getest: andere Go-services,
  HTTPS en Go zonder threads met deze variant.
- Vervolg, zonder wijziging aan de service: een overlay van net/http (`go_overlay/`, twee bestanden) zet de Date
  uit DTR_DATE_FILE, en de ONGEWIJZIGDE `goracedemo/main.go` is daarmee gebouwd (`go_tsrv_plain`). Met
  `go_plain_rec_race.sh` (THREADED=1 N=200), drie runs: elke run cluster-replay IDENTIEK, uitgaand 146 tot 200
  verzoeken en inkomend 100 van 100 zonder verschil, ook de Date-header. Run 3 verkocht 200 stuks (stock eindigde
  op 6): de race in de service zelf, de replay reproduceert die uitkomst. Dit is dus de weg voor een Go-service
  zonder codewijziging, met de overlay van de standaardbibliotheek.
- Go zonder threads (`N=30 sh go_plain_rec_race.sh`, twee runs, ongewijzigde service met overlay): beide runs
  CLUSTER-REPLAY IDENTIEK, uitgaand 25 en inkomend 15 verzoeken zonder verschil, ook de Date-header.
- HTTPS met Go (`ListenAndServeTLS`, testcertificaat, `CLIENT_TLS=1`, threads, N=200): opname werkt, maar de
  replay weigert: de TLS-verbinding van de Go-service is niet ontsleuteld opgenomen, want de recorder leest TLS via
  libssl en Go gebruikt crypto/tls. Dit is een grens van de recorder, geen bug in de Date-logica. Oplossing buiten
  deze taak: een TLS-proxy met libssl voor de Go-service, of uprobes op crypto/tls in de Go-binary.
- Regressie (ongewijzigde service, overlay, THREADED=1 N=200, vierde run): CLUSTER-REPLAY IDENTIEK, uitgaand 147 en
  inkomend 100 zonder verschil.
- Tweede Go-HTTP-service (`go_svc2/`, net/http met ServeMux, zelfde Redis-race, ongewijzigde overlay): threaded
  N=200, één schone run: CLUSTER-REPLAY IDENTIEK, uitgaand 153 en inkomend 100 zonder verschil, ook de Date-header.
  Eerdere runs zijn afgekeurd: een eigen mutex in de testservice serialiseerde de verzoeken (replay week af), en
  twee pogingen liepen op resten van een vorige run op dezelfde poorten. Daarna schoon gedraaid.
- Niet gedaan: de klok zelf van Go reproduceren. Een overlay op time.Now kent het verzoek niet waar de waarde bij hoort
  (Go heeft geen threadlokale opslag, en de poort van het verzoek is niet bekend in time.Now). Dat vraagt een
  verzoekcontext die de service doorgeeft, of een nieuwe recorder-aanpak. Niet in deze sessie.
- Go met TLS: niet hier; de sessie `tls-go-java` werkt daar aan.

## Go-klok: eindstand (7 december 2026)

- Antwoord: ja, de Date-header is bij de replay identiek aan de opname, met threads en zonder.
- Let op: het gaat via `go_plain_rec_race.sh` (variant van `rec_race.sh` met eigen poorten en redis) en de
  service `goracedemo/main.go` ongewijzigd gebouwd met de overlay `go_overlay/` (net/http zet Date uit
  `DTR_DATE_FILE`). `rec_race.sh go` zelf gebruikt nog de gewone `goracedemo/tsrv` en geeft daardoor geen identieke
  Date. Die is niet aangepast, omdat het een gedeeld script is.
- Runs (threads, N=200): vier runs van de race-service, allemaal CLUSTER-REPLAY IDENTIEK, uitgaand 146 tot 200 en
  inkomend 100 van 100 zonder verschil. Tweede Go-HTTP-service (`go_svc2`), een schone run: identiek.
- Runs zonder threads (N=30): twee runs, identiek.
- Wijziging nodig: geen aanpassing van de service; alleen de overlay bij het bouwen. Dat is het bestand
  `go_overlay/server.go` (één regel) plus `go_overlay/go_replay_date.go`, en `go build -overlay`.
- Uitgesloten: optie (a) vDSO-patch en (c) LD_PRELOAD. Niet gedaan: de klok zelf van Go te replayen (zie hierboven).
- `rec_race.sh go` (threads, N=200, de gedeelde script-regel die nu `go_tsrv_plain` gebruikt): drie runs. Run 1 en 3
  volledig identiek. Run 2: Date identiek, maar twee antwoorden (`ok` en `sold-out`) gingen naar de andere verbinding
  bij gelijke verzoeken. Dat is het bekende eigenaarsprobleem bij threads, niet de Date-header. Met de klok-shim
  blijven de bodies wel gelijk aan de opname.
- Poging tot oplossing: `go_tag_src/` (zelfde race, met DTRTAG-labels zoals node_tag.js vóór elke Redis-write, gebouwd
  met de overlay als `go_tsrv_tag`, script `go_tag_rec_race.sh`). Drie threaded runs (N=200): run 1 en 3 volledig
  identiek, run 2 nog twee verwisselde antwoorden (`ok`/`sold-out`) en 34 verzoeken zonder eigenaar. De labels
  verbeteren het, maar lossen het nog niet op.
- Diagnose (gelogd met een kopie van replay.py, `go_dbg_patch.py`, `go_dbg_labels.log`): per run 300 tot 325
  uitgaande writes en ongeveer 300 labels, dus bijna alle labels komen aan. Gemiste eigenaren zijn gedeeltelijk
  labels die niet gekoppeld raken, en gedeeltelijk geen label binnen de wachttijd. Eén label per verbinding (in
  plaats van per write) maakte het erger: 104 gemiste eigenaren, omdat de replay per write om een eigenaar vraagt.
  De oorzaak zit dus in hoe de replay labels per write en per poort koppelt (`replay.py`, `owner_next`), niet in
  de Date-logica. Niet opgelost; dat vraagt een wijziging in het gedeelde `replay.py`.
- Verder gemeten (kopie van replay.py met logging, één run): 289 eigenaarsvragen en 289 labels, dus de aantallen
  kloppen. Van de 71 gemiste vragen kwam bij 59 het label pas ná de vraag binnen. Maar een wachttijd van 20 s in
  plaats van 2 s gaf meer gemiste vragen (81), dus de vertraging is niet de hele oorzaak. Hypothese dat de wachttijd
  te kort is, verworpen. Oorzaak van de overige gemiste vragen niet gevonden.
- Nadere meting: als de wachtrij leeg is bij de vraag, komt het label van de service binnen enkele milliseconden
  (mediaan 0,4 ms), dus de service is niet traag. De replay-kant is dat: de listen-thread loopt achter. Een
  leegtrekken van de socket bij elke vraag (`go_drain_patch.py`, kopie) verlaagt de gemiste vragen van ruwweg 35
  naar 22 tot 27, maar lost het niet op. Bij 16 vragen komt er helemaal geen label voor die poort: dat past bij
  poortergebruik of een label dat al aan een eerdere vraag is toegekend. Nog niet gevolgd.

## Java met threads: verwisselde antwoorden (6 december 2026)

Meting: `THREADED=1 N=200 sh rec_race.sh java`, drie runs, op de VM in `/root/java_handoff` met eigen poorten
(8501, 8502, replay 7551). Per run telt het aantal bodies dat op een andere verbinding terechtkomt, per service
van 100 verzoeken.

| run | met `--shim` | zonder `--shim` |
|---|---|---|
| 1 | identiek | 2 en 2 bodies verkeerd |
| 2 | identiek | 10 en 18 bodies verkeerd |
| 3 | identiek | 0 en 2 bodies verkeerd |

- Met de shim waren de antwoorden volledig gelijk aan de opname, headers (ook `Date`) inbegrepen, in alle drie de runs.
- Zonder shim is de fout er wel, maar op telkens andere verzoeken (eerste afwijking op verzoek 26/45, 43/40 en 72).
  Het gaat om `ok` en `sold-out` die van plek wisselen. De bytes van de verzoeken zijn hetzelfde (`GET stock`),
  dus de replay kan zonder thread-informatie niet zien voor welke klant een antwoord bedoeld is.

Handoff-onderzoek (`java_h_tids.py`, alleen de Java-processen): per klantverzoek gelezen, de Redis-GET verstuurd
en het antwoord geschreven door dezelfde thread.

| run | threads die lezen | threads die Redis-GET sturen | overlap |
|---|---|---|---|
| 1 | 104 | 104 | 104 van 104 |
| 2 | 143 | 143 | 143 van 143 |
| 3 | 92 | 92 | 92 van 92 |

Conclusie: in deze Java-service (HttpServer met cached thread pool) is er geen handoff tussen een dispatcher-thread
en een worker-thread. De thread die het verzoek leest, doet ook de Redis-aanroep en schrijft het antwoord. De
threadnummers uit de opname zijn dus genoeg om het antwoord naar de juiste klant te sturen, en dat doet de shim al.
In deze drie runs kwamen de verwisselingen alleen voor zonder shim, waar identieke verzoeken door de replay op volgorde worden verdeeld.

- Geen codewijziging in `replay.py` of `replay_cluster.py`: er is niets te repareren dat de shim niet al oplost.
- Aanbeveling: meet Java met threads altijd met `--shim`. De zonder-shim-regel in `rec_race.sh` laat de wisselingen zien.
- De achtergrond zei dat de klok-shim niet voor Java geldt. In deze meting (zonder TLS) werkt de shim wel: de klok en
  `Date` kloppen in alle drie de runs. Voor TLS met Java (libssl wordt niet gebruikt) is dat niet getest.

Regressie (1 run elk, `THREADED=1 N=200`): `rec_race.sh py` en `rec_race.sh node` zijn cluster-replay identiek,
met en zonder shim, uitgaand en inkomend.

Niet gedaan: Java met TLS, een Java-service met een echte dispatcher-worker-handoff (een andere implementatie),
en meer dan drie runs. Let op: de recorder neemt processen van alle sessies op de VM mee (node en python van andere
sessies stonden er tijdens deze meting tussen). De replay selecteert op pid, dus de uitkomst klopt, maar de opname
is vervuild. `rec_race.sh` zelf gebruikt vaste poorten (8001, 8002, 7450) en de gedeelde Redis op 6379, dus
parallelle runs op een VM botsen.

Scripts en logs op de VM: `/root/java_handoff/java_h_runs.sh`, `java_h_reg.sh`,
`java_h_tids.py`, `java_h_run1.log` t/m `java_h_run3.log`, `java_h_reg_py.log`, `java_h_reg_node.log`.

Aanvulling, twee extra runs (`java_h_run4.log`, `java_h_run5.log`):

| run | met `--shim` | zonder `--shim` |
|---|---|---|
| 4 | identiek | 0 bodies verkeerd |
| 5 | alle bodies goed, maar 2 `Date`-headers een seconde verschoven (bij de secondegrens) | 2 bodies verkeerd (één service) |

- Run 5 bevatte ook TLS-verbindingen van een andere sessie (de recorder neemt alle processen mee). De oorzaak van het
  `Date`-verschil is niet nagekeken; het is wel een seconde, geen verkeerde verbinding.
- Over vijf runs met de shim: 0 verkeerde bodies. Zonder shim: 0 tot 28 per 200 verzoeken.
- Conclusie blijft: geen handoff-bug. De shim is nodig tegen verwisselingen. De `Date`-afwijking van run 5 is niet
  nagekeken (wel een seconde, geen verkeerde verbinding).

## Java dispatcher-worker en Java met TLS (6 december 2026, aanvulling)

Eigen Java-service `RaceHandoff` (VM: `/root/java_handoff/hdemo/RaceHandoff.java`): de hoofdthread leest de
request en geeft de socket door aan een worker-pool. De worker doet de Redis-aanroep en schrijft het antwoord.
Dit is de handoff uit de vraag, in een bewust gebouwde service.

**Opname: de handoff is er.** Per service-proces (drie runs, zes services):

| run | klantverzoeken gelezen door | Redis-GET verstuurd door |
|---|---|---|
| 1 (2 services) | 1 thread per service | 17 tot 37 verschillende worker-threads, overlap 0 |
| 2 (2 services) | 1 thread per service | 17 threads per service, overlap 0 |
| 3 (2 services) | 1 thread per service | 19 tot 21 verschillende worker-threads, overlap 0 |

**Replay: de verwisselingen komen hier niet voor.** Met `--shim`: bodies in alle drie de runs gelijk, alleen in run 1
een `Date`-header die een seconde verschilde. Zonder `--shim`: drie van drie runs identiek, in beide services.
De hypothese dat de handoff de koppeling breekt en tot verwisselde antwoorden leidt, is dus niet bevestigd.
Waarom deze service geen wissels geeft en `RaceApp` wel, is niet onderzocht. Het verschil zit in de service
(de dispatcher leest serieel, de worker heeft geen eigen leesmoment), niet in de opname.

**Java met TLS: niet mogelijk met de huidige recorder.** Java gebruikt JSSE, niet libssl, dus de recorder kan het
ontsleutelde verkeer niet opnemen. De replay weigert dat, met de melding "verbinding met TLS die niet ontsleuteld is
opgenomen". Dat is het juiste gedrag. Test: `CLIENT_TLS=1` met een PKCS12-keystore uit `tls_cert.pem` en `tls_key.pem`,
N=200, twee runs. Let op: de opname bevat ook TLS-verbindingen van andere sessies (Python en Node), die wel via libssl
worden opgenomen. Die staan niet in de Java-services.

Scripts op de VM: `hdemo/RaceHandoff.java`, `rec_handoff.sh` (kopie van `rec_race.sh` met de Java-service),
`hand_runs.sh`, `tls_runs.sh`, `hand_tids.py`. Logs: `hand_run1.log` t/m `hand_run3.log`, `hand_tls_run1.log`,
`hand_tls_run2.log`.

## Java dispatcher-worker en Java met TLS (6 december 2026, aanvulling)

Eigen Java-service `RaceHandoff` (VM: `/root/java_handoff/hdemo/RaceHandoff.java`): de hoofdthread leest de
request en geeft de socket door aan een worker-pool. De worker doet de Redis-aanroep en schrijft het antwoord.
Dit is de handoff uit de vraag, in een bewust gebouwde service.

**Opname: de handoff is er.** Per service-proces (drie runs, twee services per run):

| run | klantverzoeken gelezen door | Redis-GET verstuurd door |
|---|---|---|
| 1 | 1 thread per service | 23 en 37 verschillende worker-threads, overlap 0 |
| 2 | 1 thread per service | 17 threads per service, overlap 0 |
| 3 | 1 thread per service | 19 en 21 verschillende worker-threads, overlap 0 |

**Replay: de verwisselingen komen hier niet voor.** Met `--shim`: bodies in alle drie de runs gelijk, alleen in run 1
een `Date`-header die een seconde verschilde. Zonder `--shim`: drie van drie runs identiek, in beide services.
De hypothese dat de handoff de koppeling breekt en tot verwisselde antwoorden leidt, is dus niet bevestigd.
Waarom deze service geen wissels geeft en `RaceApp` wel, is niet onderzocht.

**Java met TLS: niet mogelijk met de huidige recorder.** Java gebruikt JSSE, niet libssl, dus de recorder kan het
ontsleutelde verkeer niet opnemen. De replay weigert dat met de melding "verbinding met TLS die niet ontsleuteld is
opgenomen". Dat is het juiste gedrag. Test: `CLIENT_TLS=1` met een PKCS12-keystore uit `tls_cert.pem` en `tls_key.pem`,
N=200, twee runs. De opname bevat ook TLS-verbindingen van andere sessies (Python en Node), die via libssl worden
opgenomen. Die staan niet in de Java-services.

Scripts op de VM: `hdemo/RaceHandoff.java`, `rec_handoff.sh` (kopie van `rec_race.sh` met de Java-service),
`hand_runs.sh`, `tls_runs.sh`, `hand_tids.py`. Logs: `hand_run1.log` t/m `hand_run3.log`, `hand_tls_run1.log`,
`hand_tls_run2.log`.

**Vervolg: waarom de handoff-service geen wissels geeft (niet opgelost).** Eerste hypothese: als de volgorde van
de leesmomenten gelijk is aan de volgorde van de Redis-GET's, dan kan de replay zonder thread-informatie goed koppelen.
Gemeten (`hand_order.py`, 200 verzoeken per run, aantal inversies tussen lees- en GET-volgorde):

| run | RaceApp | handoff-service |
|---|---|---|
| 1 | 644 | 688 |
| 2 | 1383 | 311 |
| 3 | 696 | 320 |

Beide services laten veel inversies zien, dus de volgorde verklaart het verschil niet. Verder onderzocht is dit niet.

**Vervolg: waarom de handoff-service geen wissels geeft (niet opgelost).** Eerste hypothese: als de volgorde van
de leesmomenten gelijk is aan de volgorde van de Redis-GET's, dan kan de replay zonder thread-informatie goed koppelen.
Gemeten (`hand_order.py`, 200 verzoeken per run, aantal inversies tussen lees- en GET-volgorde):

| run | RaceApp | handoff-service |
|---|---|---|
| 1 | 644 | 688 |
| 2 | 1383 | 311 |
| 3 | 696 | 320 |

Beide services laten veel inversies zien, dus de volgorde verklaart het verschil niet. Verder onderzocht is dit niet.

**Oorzaak van de wissels zonder shim (gevonden, met een simulatie op de opnamen).** Zonder shim heeft de replay
geen thread-informatie. Een verzoek aan Redis krijgt dan het eerste nog niet gebruikte opgenomen verzoek met
dezelfde bytes (FIFO, `Claims.claim` in `replay_cluster.py`). Alle GET's zijn gelijk, dus de klant die als eerste
binnenkomt krijgt de eerste GET uit de opname, ongeacht wie die GET oorspronkelijk deed. De sequencer dwingt wel
de volgorde van Redis af, dus de antwoorden (`ok` of `sold-out`) worden in de opnamevolgorde van GET's bepaald.
Een wissel ontstaat als de aankomstvolgorde van de klanten van de GET-volgorde afwijkt op een plek waar het
antwoord verandert, dus rond de overgang van `ok` naar `sold-out`.

`hand_sim.py` voorspelt dat puur uit de opname (klanten in leesvolgorde krijgen de GET met dezelfde rang):

| run | RaceApp gemeten | RaceApp voorspeld (per service) | RaceApp voorspeld (beide samen) | handoff gemeten | handoff voorspeld |
|---|---|---|---|---|---|
| 1 | 4 | 2 | 8 | 0 | 0 |
| 2 | 28 | 26 | 28 | 0 | 0 |
| 3 | 2 | 4 | 10 | 0 | 0 |

De voorspelling zit in de grootte-orde en klopt in run 2 exact, maar niet in elke run. De simulatie negeert
de tijdsvolgorde van de sequencer over services heen en de 5 ms waarin de SET nog niet is gedaan. Het patroon klopt
wel: de handoff-service heeft in de opname geen verschuivingen die de uitkomst veranderen, RaceApp wel.
Waarom de handoff-service die verschuivingen niet heeft, is op dit niveau niet verder uitgezocht.

**Oorzaak van de wissels zonder shim (gevonden, met een simulatie op de opnamen).** Zonder shim heeft de replay
geen thread-informatie. Een verzoek aan Redis krijgt dan het eerste nog niet gebruikte opgenomen verzoek met
dezelfde bytes (FIFO, `Claims.claim` in `replay_cluster.py`). Alle GET's zijn gelijk, dus de klant die als eerste
binnenkomt krijgt de eerste GET uit de opname, ongeacht wie die GET oorspronkelijk deed. De sequencer dwingt wel
de volgorde van Redis af, dus de antwoorden (`ok` of `sold-out`) worden in de opnamevolgorde van GET's bepaald.
Een wissel ontstaat als de aankomstvolgorde van de klanten van de GET-volgorde afwijkt op een plek waar het
antwoord verandert, dus rond de overgang van `ok` naar `sold-out`.

`hand_sim.py` voorspelt dat puur uit de opname (klanten in leesvolgorde krijgen de GET met dezelfde rang):

| run | RaceApp gemeten | RaceApp voorspeld (per service) | RaceApp voorspeld (beide samen) | handoff gemeten | handoff voorspeld |
|---|---|---|---|---|---|
| 1 | 4 | 2 | 8 | 0 | 0 |
| 2 | 28 | 26 | 28 | 0 | 0 |
| 3 | 2 | 4 | 10 | 0 | 0 |

De voorspelling zit in de grootte-orde en klopt in run 2 exact, maar niet in elke run. De simulatie negeert
de tijdsvolgorde van de sequencer over services heen en de 5 ms waarin de SET nog niet is gedaan. Het patroon klopt
wel: de handoff-service heeft in de opname geen verschuivingen die de uitkomst veranderen, RaceApp wel.
Waarom de handoff-service die verschuivingen niet heeft, is op dit niveau niet verder uitgezocht.

## Koppeling bij gelijktijdige Node-verzoeken (6 december 2026, sessie node-koppeling)

Vraag: geeft de Node-koppeling (AsyncLocalStorage in `node_tag.js`, labels per uitgaande write) antwoorden aan de
verkeerde client bij gelijktijdige verzoeken? Werkomgeving: VM 172.16.120.163, kernel 6.12, kopieën in
`/root/node_koppeling`, eigen poorten 8301/8302, eigen Redis op 6381 (de Redis op 6379 van de andere sessies is niet
aangeraakt). Scripts met prefix `node_k_` staan in die map.

Meting (threaded Node, `THREADED=1 NODETAG=1 N=200`, cluster-replay met `--shim`, dan zonder):

| Run | Bestand | Uitkomst |
|-----|---------|----------|
| 1 t/m 12 (standaard code) | `node_k_baseline.log`, `node_k_run_1..5.log`, `node_k_rep_1..6.log` | cluster-replay IDENTIEK, uitgaand en inkomend 0 verschillend |
| 13 (diagnostische kopie, zie hieronder) | `node_k_diag_run.log` | met shim WIJKT AF: vastgelopen op positie 102, 7 verzoeken overgeslagen, 15 verschillen; zonder shim IDENTIEK |

- Over de 12 standaardruns: 0 wisselende antwoordbodies, bij 200 gelijktijdige verzoeken, met en zonder shim.
- Waar de afwijking zit (diagnostische run): de replay wachtte op een (service, verzoek) dat niet kwam en sloeg
  opnamepositie 132 t/m 138 over. Dat verschuift de toestand van de afhankelijkheid, waarna antwoorden verschillen. Het
  zijn geen gewisselde antwoorden tussen clients: 52 lege antwoorden en GET-waarden die verschuiven. Of een label
  verkeerd is toegekend, is niet aangetoond.
- Stap (a): writes buiten de context. In diezelfde diagnostische opname: 677 writes, 677 met context (`L`), 0 zonder
  (`U`). Met deze workload vallen er dus geen writes buiten AsyncLocalStorage.

Keuze: geen wijziging aan `node_tag.js` of `replay.py`. De opname labelt alle writes (zie hierboven), dus (a) is niet de
oorzaak. Of (b) of (c) nodig is, hangt af van de vervolgmeting hieronder: eerst moet vastgesteld worden of de wissels
samenvallen met een ontbrekend label. Met de ongewijzigde code was het niet te zien (17 van 17 identiek), dus de
conclusie "geen verwisselde bodies" geldt alleen voor die code.

Regressie (zelfde code, kopieën met eigen poorten):

- Node zonder threads, 200 verzoeken, met labels (`node_k_plain_run.log`): cluster IDENTIEK, uitgaand 110 en
  inkomend 100 zonder verschil.
- Node over HTTPS, threaded, 200 verzoeken (`node_k_rec_nodetls.sh`, `node_k_nodetls_t.log`): cluster IDENTIEK,
  uitgaand 122 en inkomend 100 zonder verschil.
- Node met TLS naar Redis, threaded, 200 verzoeken (`node_k_rec_outtls.sh`, `node_k_outtls_t.log`, eigen TLS-Redis op
  6402/6403 zonder clientcertificaat): cluster IDENTIEK, uitgaand 121 en inkomend 100 zonder verschil.

Vervolg (zelfde dag, na de eerste tabel): de wissel is wel reproduceerbaar, maar alleen met een diagnostische kopie.

| Run | Variant | Uitkomst |
|-----|---------|----------|
| `node_k_diag_run.log` | sync-logging (`node_k_tag_diag.js`) | met shim WIJKT AF (15 verschillen, vastloper) |
| `node_k_diag2_1.log` | in-memory logging (`node_k_tag_diag2.js`) | IDENTIEK |
| `node_k_diag2_2.log` | idem | WIJKT AF: 2 van 100 bodies bij dezelfde verzameling, dus twee antwoorden naar de verkeerde client |
| `node_k_diag2_3.log` | idem | WIJKT AF: vastloper op positie 64, 10 verzoeken overgeslagen, 84 van 100 bodies anders |
| `node_k_diag2_4.log` | idem | WIJKT AF: 2 van 100 bodies anders (verdeeld over clients) |
| `node_k_plain_t_1..4.log`, `node_k_orig_threaded.log` | ongewijzigde `node_tag.js`, en de originele script-kopie | 5 van 5 IDENTIEK |
| `node_k_envonly_1..3.log` | ongewijzigde `node_tag.js`, met `DTR_DIAG` gezet | 3 van 3 IDENTIEK |

- Alle opnamen zijn compleet: bij de diagnostische runs is elke write gelabeld (`L`), 0 zonder context (`U`).
- Dus de koppeling bij de opname klopt. De fout zit aan de replay-kant, waar `owner_for` bij een ontbrekend label
  terugvalt op de klok-shim. Bij een event loop is die shim een gok (de laatst gelezen klant), dus dan gaat een
  antwoord naar de verkeerde client. Dat is de waarschijnlijke oorzaak, niet bewezen.
- Niet verklaard: waarom de diagnostische kopie wel faalt en de ongewijzigde code niet (0 van 17 gefaald). De
  extra code in `write()` is klein, maar het verschil is groot (3 van 4 tegen 0 van 17). Dat kan echt zijn en zeldzaam
  bij de gewone code, of een effect van de instrumentatie. Dat is nog niet uitgesloten.
- Vervolg: in `replay.py` tellen en loggen hoe vaak `owner_next` `None` teruggeeft en hoe vaak de klok-shim wordt
  gebruikt. Dan kan gemeten worden of de wissels samenvallen met een ontbrekend label.

Niet gedaan: `rec_race.sh node` op de originele poorten in `/root/replay` (andere sessies draaien daar). De
TLS-regressie gebruikt de testcertificaten uit `/root/replay` (alleen lezen).

**Aanvulling (6 december 2026, vervolg): oorzaak en voorbehoud.**

- Oorzaak van de wissels bij de dispatcher-service: de shim koppelt een uitgaand verzoek aan een klant via de
  thread-locale waarde van de laatste klantlezing van die thread (`seen()` in `replay_clock.c`). De worker-thread van de
  handoff leest nooit van een klant, dus heeft hij geen koppeling. De replay valt dan terug op FIFO, en dan gaan
  gelijke verzoeken naar de verkeerde klant. Met `--shim` verandert er daarom niets voor die service.
- Bewijs: een variant waarin de worker de request zelf leest (`hdemo2/RaceHandoff.java`) gaf met `--shim` en
  `KLOKOP=1` 0 verkeerde bodies in twee runs, en zonder shim 2 en 8.
- Tool: in een kopie van `replay_cluster.py` (VM: `/root/java_handoff`, niet in `/root/replay`) telt de replay nu de
  verzoeken zonder eigenaar bij gelijke bytes en meldt dat als waarschuwing. Die waarschuwing verscheen bij de
  dispatcher-opname met `--shim` (260 verzoeken) en bij RaceApp zonder shim, niet bij RaceApp met shim.
- Voorbehoud: de metingen met `KLOKOP=1` op de gedeelde Redis (poort 6379) zijn mogelijk door andere sessies
  beïnvloed. Een nieuwe RaceApp-run op een eigen Redis (6480) gaf met shim identiek en zonder shim 6 en 2 verkeerde
  bodies, met de waarschuwing. De dispatcher-run op die eigen Redis is ongeldig (zie verderop) en moet opnieuw.

## io_uring uitgebreid: accept, connect, multishot en buffergroepen (6 december 2026, sessie io_uring-uitbreiding)

Werkwijze: eigen kopie in `/root/uring_uit` op de VM (kernel 6.12.118, liburing 2.9), poorten 8401 t/m 8417, en voor
de regressie een eigen Redis op 6391 met kopieën van de scripts op 8441/8442 (`/root/uring_uit/reg`). De gedeelde
`/root/replay` en de Redis op 6379 zijn niet gebruikt. `recorder.bpf.c` in de projectmap is pas bijgewerkt na een
groene regressie.

**Nulmeting (originele recorder):** `uring_ext_check.py` vond geen enkele sessie voor io_uring-accept en -connect
(`FOUT: {}` bij beide). Dat is de uitgangssituatie.

**Wat er nu gevolgd wordt (`recorder.bpf.c`):**

- Accept en socket via io_uring: een kprobe op `fd_install`. Die telt alleen als de thread in `io_uring_enter` zit (of
  net daarna, voor de task_work die de kernel bij de terugkeer draait) of als het een io-wq-worker is. Een
  geaccepteerde socket (state SS_CONNECTED) wordt K_ACCEPT, een nieuwe socket K_SOCKET. Een gewone accept of socket
  valt daarbuiten en blijft via de syscall-hooks gaan, zodat er niets dubbel geteld wordt. Gekozen en niet de
  completion: bij multishot komt de completion als aux-CQE zonder verzoek in de tracepoint.
- Connect: bij een gelukte completion (res 0) wordt de socket alsnog geregistreerd als we hem nog niet kennen. Het fd
  wordt dan opgezocht in de fd-tabel (bpf_loop).
- Buffergroepen (ring-provided, `IOSQE_BUFFER_SELECT`): het bid komt uit `cflags >> 16`, de bgid uit het verzoek. Het
  adres van de buffer zoeken we op in de ring van die groep (`io_bl_xa`). `sr->buf` is bij buffer select 0, dus dat
  kon niet.
- Multishot recv: het verzoek wordt onthouden bij indienen (`tp_btf/io_uring_submit_req`), op (ring, user_data). De
  aux-completions halen het socketobject en de buffergroep daaruit.
- Verder: `is_target` gesplitst in `is_target_task(task)` zodat de workers ook gevolgd worden.

**Resultaten (elk een eigen opname, `uring_ext_check.py`):**

| Stap | Testprogramma | Wat er gecontroleerd is | Uitkomst |
|---|---|---|---|
| 1a accept | `uring_ext_acc.c` | IORING_OP_ACCEPT, daarna recv en send via io_uring | ok: in `recv hallo`, `send ok:hallo` |
| 1b connect | `uring_ext_con.c` | IORING_OP_SOCKET en IORING_OP_CONNECT, daarna send en recv | ok: uit `send hallo`, `recv ok:hallo` |
| 2a multishot accept | `uring_ext_macc.c` | één SQE, twee gelijktijdige verbindingen en één daarna | ok: drie sessies, elk recv en send |
| 3 buffergroep | `uring_ext_buf.c` | ring-provided buffers, bid wisselt over drie verzoeken | ok: drie sessies, bytes kloppen |
| 2b multishot recv | `uring_ext_mrecv.c` | één RECV-SQE met IORING_RECV_MULTISHOT, twee berichten | ok: `recv alfa`, `send ok:alfa`, `recv bravo`, `send ok:bravo` |

Volgorde: de multishot recv is na de buffergroepen gedaan, niet ervoor. De kernel eist `IOSQE_BUFFER_SELECT` voor
multishot recv, dus die stap steunt op stap 3.

Tijdens het werk vond ik twee eigen fouten. Eerst een verkeerde ringoffset (de staart van de ring zit in `bufs[0]`,
er is geen aparte kop), en een CO-RE-fout bij het lezen van de fd-tabel in een callback. Beide zijn opgelost. Verder
bleek `io_uring_submit_req` maar één argument te hebben.

**Regressie (oude en nieuwe recorder, elk na elkaar, `rec_race.sh`):**

- py: oud en nieuw CLUSTER-REPLAY IDENTIEK; 52 van 52 verzoeken in opnamevolgorde; de enkele replay UITGAAND en
  INKOMEND IDENTIEK.
- node: oud en nieuw CLUSTER-REPLAY IDENTIEK; 50 van 50; de enkele replay UITGAAND en INKOMEND IDENTIEK.
- `mmsg_check.py`: sendmmsg/recvmmsg ok. `uring_check.py` (originele test, RECV/SEND): ok. `uring_msg_check`
  (SENDMSG/RECVMSG) draait, maar ik heb de opgenomen inhoud niet apart gecontroleerd.
- Het aantal uitgaande vergelijkingen verschilt per run (26 of 27 bij py, 25 bij node), omdat de sold-out-tak per run
  verschilt. Dat zit in het race-scenario, niet in de recorder.

**Stabiliteit:** de volledige set (`python3 uring_ext_check.py`) draaide vier keer. In de eerste volledige run na de
laatste wijziging faalde het connect-scenario met een lege sessielijst. In de drie daaropvolgende runs en in losse
herhalingen ging het goed. Niet verklaard. Mogelijke oorzaken zijn een race in de opnamestart of een andere recorder
die tegelijk op de gedeelde VM draaide. Vervolg: de set vaker herhalen en de ruwe events bewaren bij een fout.

**Voorbehoud en niet gedaan:**

- Het connect-zoekpad (fd zoeken als de socket onbekend is) is niet getest. Het komt alleen voor bij sockets die voor
  de opname al open waren.
- Task_work die buiten `io_uring_enter` draait, bijvoorbeeld na een epoll-wakeup, wordt niet gezien. Dat is een
  shortcut in de code. Het patroon van de testprogramma's (wachten in `io_uring_enter`) valt er wel binnen.
- Alleen ring-provided buffers. Legacy `IORING_OP_PROVIDE_BUFFERS` is niet gedaan. Buffergroepen met bgid 64 of hoger
  ook niet (één niveau van de xarray).
- De `tp/raw_syscalls/sys_enter`-hook draait op elke syscall van het hele systeem (één map-lookup). De overhead is niet
  gemeten. Dat is de prijs om dubbele tellingen te voorkomen en moet nog gemeten worden.
- SENDMSG en RECVMSG via io_uring zijn niet opnieuw gecontroleerd op de inhoud (zie regressie hierboven).
- De zin "Niet: ... multishot, buffer-groepen, accept/connect via io_uring" in de sectie van hierboven blijft staan als
  historisch feit. Deze sectie vervangt die stand.

Bestanden in de projectmap: `uring_ext_acc.c`, `uring_ext_con.c`, `uring_ext_macc.c`, `uring_ext_buf.c`,
`uring_ext_mrecv.c` en `uring_ext_check.py`. Uitvoeren op de VM, in een map met `recorder`, `recfile.py` en `replay.py`:
`python3 uring_ext_check.py` (of met een of meer van `acc con macc buf mrecv`).

## TLS voor Go, Python asyncio en Java (7 december 2026)

Doel: programma's die geen libssl op de socket gebruiken, toch ontsleuteld opnemen, zodat de replay identiek is.
Werkmap op de VM: /root/tls_go_java; bronnen en scripts in tls_go_java/ van de projectmap.

- Go: uprobes op de Go-runtime zijn haalbaar, maar niet gebouwd. Een bpftrace-check op `crypto/tls.(*Conn).Write`
  laat zien dat bij het binnenkomen van de functie de klare tekst in de registers staat (cx = lengte, bx = pointer).
  De fd moet via DWARF-offsets uit `tls.Conn` en `net.TCPConn` gehaald worden, en `Read` heeft zijn lengte pas bij de
  return (uretprobes zijn bij Go onbetrouwbaar, dus RET-offsets). Dat vraagt een eigen recorder-variant; de recorder
  in /root/replay is niet aangepast.
- Go gebouwd met een wrapper (tls_go_java/go/tag): zelfde protocol als node_tag.js (DTRTLS, DTRPLAIN, DTRTAG).
  Gemeten, 2 services met elk een TLS-verbinding naar dezelfde Redis (TLS), niet-threaded:
  - 30 verzoeken: cluster-replay IDENTIEK (50 uitgaande verzoeken in opnamevolgorde). Enkele replay van service A
    identiek (uitgaand en inkomend).
  - 200 verzoeken: cluster-replay IDENTIEK (219 uitgaande verzoeken in opnamevolgorde). Enkele replay identiek
    (100 inkomende verbindingen).
  - Ingreep in de service: alleen de TLS-listener en -dial vervangen door tag.Listener en tag.Client, plus een label
    per Redis-commando. Zonder TAG=1 is het een doorgeefluik.
- Python asyncio gebouwd met een sitecustomize-haak (tls_go_java/py): zonder TAG=1 verandert er niets in de service,
  met TAG=1 en PYTHONPATH wordt SSLProtocol/SSLObject gepatcht. Ingreep in de service: één regel
  `dtrtag.tag_request(writer)` in de handler, en DEP_PLAIN voor de replay.
  Gemeten met 30 verzoeken: cluster-replay IDENTIEK (48 uitgaande verzoeken), enkele replay identiek.
  Met 200 verzoeken nog niet gemeten.
- Gevonden en gefikst tijdens het werk: (1) connected UDP-sockets krijgen na een gesloten poort ECONNREFUSED bij
  elke tweede send, dus labels verdwenen; nu ongeconnecteerd met WriteTo/sendto. (2) DTRTAG moet ná het S-stuk
  komen, anders wijst de replay de uitgaande write niet aan een verzoek toe. (3) De replay-proxy moet TLS spreken
  naar de echte Redis (DTR_DEP_TLS=1, zoals rec_outtls.sh). (4) Python: de eerste app-data wordt al gelezen tijdens
  de handshake-callback, dus de DTRTLS-markering moet vóór het origineel. (5) Go weigert een certificaat zonder SAN.
- Java: niet gedaan. Plan: wrapper rond SSLSocket-streams (plaintext via getInputStream/getOutputStream) in een
  eigen testservice, zonder bytecode-instrumentatie. Een -javaagent is bytecode-werk (JDK heeft geen publieke
  bytecode-API) en is daarom uitgesteld.
- Niet gedaan: Python 200 verzoeken, Java, threaded modus (Go en Python). Bij threaded modus moet het label per
  verzoek via de context worden meegegeven; bij Go is dat via de expliciete clientAddr al zo opgezet.

## Java met threads: handoff-oorzaak en oplossing, metingen op eigen Redis (7 december 2026)

Opzet: VM opnieuw opgestart, eigen Redis op poort 6480 (geen gedeelde Redis meer), `THREADED=1 N=200 KLOKOP=1`,
drie runs per variant. Geen `TLS_CERT` gezet: de dispatcher-service kiest anders TLS en draait dan niet plaintext.
Aantal verkeerde bodies (beide services samen, van 200), met `--shim` en zonder:

| variant | run 1 shim / zonder | run 2 shim / zonder | run 3 shim / zonder |
|---|---|---|---|
| RaceApp (lezen en Redis in dezelfde thread) | 0 / 6 | 0 / 4 | 0 / 0 |
| dispatcher leest, worker doet Redis | 4 / 4 | 2 / 2 | 4 / 2 |
| worker leest zelf (`hdemo2`) | 0 / 2 | 0 / 12 | 0 / 4 |

Waar de verkeerde bodies zitten verschilt per run: de eerste afwijkingen staan op verschillende verzoeken
(bv. verzoek 74, 77, 45 en 38 bij RaceApp). Het zijn dus niet dezelfde verzoeken per run.

**Oorzaak.** De shim koppelt een uitgaand verzoek aan een klant via de thread die die klant laatst las (`seen()` in
`replay_clock.c`). Leest de dispatcher de request en doet een worker de Redis-aanroep, dan heeft de worker geen
koppeling. De replay valt terug op de volgorde (FIFO), en gelijke verzoeken komen bij de verkeerde klant. Dat is
bevestigd: de dispatcher-service heeft met `--shim` dezelfde wissels als zonder, en de tool meldt in run 1 al 277
verzoeken zonder eigenaar.

**Oplossing.** Laat de worker de request zelf lezen (de dispatcher accepteert alleen). Dan heeft de shim de koppeling
en is de replay met `--shim` identiek in alle drie de runs. Zonder shim blijft het fout, zoals bij elke variant
zonder koppeling. Dit is een wijziging in de service, niet in de tool. Het is de reden dat JDK-HttpServer wel werkt.

**Tool.** `replay_cluster.py` meldt nu hoeveel verzoeken zonder eigenaar bij gelijke bytes zijn, als
waarschuwing. Die staat alleen in de kopie op de VM (`/root/java_handoff`). Niet in `/root/replay`.

**Niet opgelost.** Een handoff-service zonder het aanpassen van de service kan de shim niet helpen. Dat vraagt om
een handoff-token die de tool door het proces kan volgen, en dat is niet gebouwd. Java met TLS blijft onmogelijk met
de huidige recorder (JSSE, geen libssl).

Scripts en logs op de VM: `priv_race.sh`, `priv_handoff.sh`, `priv_handoff2.sh`, `final_runs.sh`, `final2.sh`,
logs `f_race_run1.log` t/m `f_race_run3.log`, `f_hand_run1.log` t/m `f_hand_run3.log`, `f_hand2_run1.log` t/m
`f_hand2_run3.log`.

## Node-koppeling afgemaakt (7 december 2026, sessie node-koppeling, vervolg)

**Correctie op de vorige sectie.** De wissels bij de diagnostische runs kwamen niet door de instrumentatie. De replay
verwacht labels alleen als het commando `node_tag` bevat (`s["tags"].expect = "node_tag" in s["cmd"]`). Mijn
diagnostische preload heette `node_k_tag_diag2.js`, dus de replay negeerde de labels en gebruikte de klok-shim. Dat
is de klok-fallback, en die geeft bij een event loop een gok. Een teller per pad (`node_k_replay.py`, `OWNER_LOG`)
bevestigt dit: bij de diagnostische runs kwam de eigenaar uit `clock` (en `none`), bij de gewone runs uit `label`.

**Fix (in een kopie, `node_k_replay_cluster.py`):** labels verwachten als het commando `node_tag` bevat, of als de
opname labels heeft voor deze service:

```python
labeled = lambda s: "node_tag" in s["cmd"] or any(r[4] is not None for r in s["reqs"])
```

Effect op de gewone runs: geen, want die hadden al labels. Effect op een preload met een andere naam: de replay
gebruikt weer de labels in plaats van de klok.

**Metingen** (threaded, `N=200`, `node_k_rec_race.sh` tenzij anders vermeld; VM na herstart, Redis op 6381 opnieuw
gestart):

| Run | Bestand | Verwisselde bodies | Eigenaren uit |
|-----|---------|--------------------|---------------|
| 1 t/m 3, standaard | `node_k_own_1..3.log`, `node_k_owner_*.txt` | 0, 0, 0 | label 274, 274, 277 (klok 0) |
| 1 t/m 2, diagnostische preload met fix | `node_k_fix_diag_1..2.log` | 0, 0 | label |
| 3, diagnostische preload met fix | `node_k_fix_diag_3.log` | 0 (wel 1 van 284 dependency-verzoeken niet afgespeeld) | label 284 |

- Over alle runs met labels (de standaard runs van de eerdere secties, plus deze): 0 verwisselde bodies.
- De diagnostische runs zonder fix (`node_k_d2own_*`, `node_k_downer_*`) gebruikten de klok-fallback. Die zijn daarom
  geen bewijs tegen de label-koppeling, maar het bewijs dat de klok-fallback bij een event loop fout gaat.
- Regressie met de fix: `node_k_nodetls_fix.log` (HTTPS threaded, N=200) IDENTIEK; `node_k_reg_plain_fix.log`
  (`rec_race` node zonder threads, N=200) IDENTIEK.

**Keuze.** Optie (a) is genoeg: de opname labelt alle writes, en de label-koppeling geeft de juiste eigenaar. Optie
(b) (volgnummer per write) en (c) (melding) zijn daarom niet nodig voor deze workload. Het enige dat ik zou
overnemen is de regel hierboven, in `replay_cluster.py`.

**Open punt.** In run 3 met de fix speelde de replay 283 van 284 dependency-verzoeken af. Alle clientbodies waren
gelijk. Niet onderzocht; mogelijk het laatste verzoek vlak voor het einde van de opname.

**Gedeelde bestanden.** `node_tag.js`, `replay.py` en `replay_cluster.py` in `/root/replay` zijn niet gewijzigd. De
wijziging is alleen getest in kopieën in `/root/node_koppeling`. Overnemen van de ene regel is een kleine stap, maar
is aan de eigenaar van die bestanden.

**Regressie na de waarschuwing (7 december 2026).** Diff met de gedeelde `replay_cluster.py`: alleen het tellen van
verzoeken zonder eigenaar en de waarschuwingsregel. De koppellogica (`take`, de sequencer) is ongewijzigd.
- py, `THREADED=1 N=200`: met shim identiek, zonder shim identiek op de eigen claims, waarschuwing 296.
- node, `THREADED=1 N=200`, twee runs: run 1 met shim 2 bodies verkeerd (event loop, zie hierboven), run 2 identiek
  met en zonder shim. Het verschil zit dus in de run, niet in de wijziging. Node met shim is geen garantie.

**Regressie na de waarschuwing (7 december 2026).** Diff met de gedeelde `replay_cluster.py`: alleen het tellen van
verzoeken zonder eigenaar en de waarschuwingsregel. De koppellogica (`take`, de sequencer) is ongewijzigd.
- py, `THREADED=1 N=200`: met shim identiek, zonder shim identiek op de eigen claims, waarschuwing 296.
- node, `THREADED=1 N=200`, twee runs: run 1 met shim 2 bodies verkeerd (event loop, zie hierboven), run 2 identiek
  met en zonder shim. Het verschil zit dus in de run, niet in de wijziging. Node met shim is geen garantie.

**Eindstand (7 december 2026).**
- De waarschuwing voor verzoeken zonder eigenaar staat in de gedeelde `/root/replay/replay_cluster.py`. Vorige versie
  staat in `replay_cluster.py.bak_java_h`. De versie is identiek aan de geteste kopie.
- Handoff-token: niet gebouwd. De shim koppelt alleen via een klantleesactie in dezelfde thread (`seen()`). Een
  token vraagt dus een hook in de service: de worker moet de request lezen of peeken. Dat is de oplossing die is
  gemeten (worker leest zelf, 0 wissels met shim). Een generieke token voor elke taal is een apart ontwerp.
- Java met TLS: niet mogelijk met de huidige recorder (JSSE, geen libssl). De replay weigert het correct.

**Vervolg op het open punt (7 december, na de fix).** Drie extra runs met de diagnostische preload en de fix
(`node_k_gap_4..6.log`, eigenaren uit labels: 293, 268, 277):

- Run 4: 293 van 293 dependency-verzoeken, identiek.
- Run 5: wissel gezien. Twee bodies zitten bij de verkeerde client (zelfde verzameling, anders verdeeld). De replay
  meldde direct na het begin `vastgelopen op positie 7: wacht op (36123, 0)`, dus de volgorde was al vanaf het begin
  niet meer af te dwingen. Alle eigenaren kwamen uit labels, dus de klok-fallback is hier niet de oorzaak.
- Run 6: 277 van 277, identiek.

Eerdere run 3 (283 van 284) was daarmee geen losse uitzondering. Met labels alleen zijn dus wissels mogelijk, ook
zonder klok-fallback. Het aantal over alle label-runs met deze opzet: 1 wissel in 6 runs, plus 1 gat. Het stilvallen
van de volgorde bij het begin lijkt de start van de fout te zijn. Niet opgelost. Het verschil met de standaard runs
(0 wissels in 20 runs) is nog niet verklaard; de diagnostische preload kan daar een rol in spelen.

**Beide onderdelen (7 december 2026, vervolg): stand.**

- **Voorbeeld worker leest zelf:** `examples/workerreads/RaceHandoff.java` op de VM. Verschil met de dispatcher-versie:
  alleen de worker leest de request. Eerder gemeten met `--shim`: 0 verkeerde bodies in drie runs (met KLOKOP).
- **Handoff-token voor Java (`replay_tag`):** de shim heeft een functie `replay_tag(clientpoort)` gekregen, die de
  aanroepende thread aan een klant koppelt. De worker roept die aan via FFM (Java 21, preview) vóór de Redis-aanroep.
  Resultaat op drie runs (`t_run1.log` t/m `t_run3.log`): met `--shim` is de waarschuwing verdwenen (dus de koppeling is
  gelukt), maar er blijven 2 verkeerde bodies over in run 1 en run 2. In run 3 brak de replay af op een
  "uitgaande verbinding niet teruggevonden"-fout. Het token is dus nog niet af. Een vermoeden: de koppeling van de
  opname (welke klant bij welk Redis-verzoek hoort) wordt bij een worker die meerdere verzoeken doet, door de klok-
  lezingen afgeleid en kan dan een verzoek mis-toewijzen. Dat is niet nagekeken.
- Conclusie: de worker-leest-zelf-aanpak is de bewezen oplossing voor de Java-service. Het token is een werkende
  richting, maar nog niet bewezen identiek.

**Zoeken naar de oorzaak (7 december, vervolg).** Een kopie van `replay_cluster.py` schrijft per opgeëist verzoek de
eigenaar, de k en de wachtrij naar `DTR_CLAIM_LOG` (`node_k_claim_*.log`). Met de diagnostische preload en de fix:

- Runs 2 t/m 6 en 7 t/m 12 (`node_k_hunt_*.log`): 11 van 11 identiek. Run 4 meldde `vastgelopen op positie 184`,
  maar de bodies bleven gelijk.
- Run 1 is ongeldig: die liep tijdens het aanpassen van het bestand.
- De wissel uit `node_k_gap_5.log` is niet opnieuw gezien, dus er is geen claim-log van de fout zelf.

Totaal met de diagnostische preload en de fix: 2 fouten in 14 runs (1 wissel, 1 ontbrekend verzoek). Met de
standaard preload: 0 fouten in ongeveer 20 runs. De oorzaak is nog niet gevonden. Vervolg: het claim-log bewaren van
elke run, zodat een fout altijd bewijs oplevert.

**Oorzaak gevonden (7 december, batch van 10 met claim-logs).** Run 17 (`node_k_hunt_17.log`, `node_k_claim_17.log`)
wijkt af: 2 bodies bij de verkeerde client, met `vastgelopen op positie 95`. De andere 9 runs van deze batch zijn
identiek. Over alle runs met claim-logs komen queues met een eigenaar `None` voor in 3 van de 22 runs (runs 4, 17 en
19). Die runs horen bij de gevallen met een verzoek zonder eigenaar in de opname.

- In de claim-log van run 17 zoekt de replay bij een GET-verzoek de eigenaar `1796649590599315486`. Die staat niet in
  de wachtrij, en de wachtrij begint met `None`. `take()` pakt dan het eerste verzoek, dus het antwoord gaat naar
  de verkeerde client.
- De fout zit daarmee in de opnamekant: `sessions_of` kende aan één gelabeld GET-verzoek geen eigenaar toe. De
  replay-kant (labels lezen) doet wat hij moet, mits de opname klopt.
- Niet nagegaan: waarom `sessions_of` bij dat ene verzoek geen eigenaar vindt. Waarschijnlijk het pad met de
  `pending`-label voor een nieuwe verbinding (zie `replay.py`, `sessions_of`).
- Let op: runs 4 en 19 hebben ook `None`-eigenaren zonder wissel. Dus een `None` is nodig maar niet altijd genoeg.

**Oorzaak van de 2 verkeerde bodies bij het handoff-token (gevonden).** De opname bepaalt per uitgaand verzoek
welke inkomende verbinding het veroorzaakte: `note_owners` in `replay.py` kijkt naar de tijdvensters waarin een thread
inkomend verkeer afhandelt. Die vensters beginnen bij de eerste antwoordschrijf van de thread. Bij een worker valt het
Redis-GET vóór die schrijf-actie, dus het krijgt geen eigenaar. De replay valt dan terug op de volgorde.
Fix (in de kopie op de VM, niet in de gedeelde `replay.py`): het venster begint bij het einde van het vorige antwoord
op die thread. Het GET van een worker hoort dan bij de volgende klant op die thread.

Resultaat met het token (`replay_tag`) en de aangepaste venstertoewijzing:

| run | shim | opmerking |
|---|---|---|
| 1 | bodies 100% goed, alleen één `Date` een seconde verschoven | voor de fix: 2 verkeerde bodies |
| 2 | identiek, met headers | voor de fix: 2 verkeerde bodies |
| 3 | niet gereplayd: "uitgaande verbinding niet teruggevonden" | ook zonder fix |

Open punten:
- Run 3: de fout zit in het koppelen van de Redis-verbinding (`with_dep_times`), vóór de claims. Oorzaak niet nagekeken.
- De fix zit alleen in de kopie. Een wijziging in de gedeelde `replay.py` raakt de node- en go-tests van andere
  sessies. Die vraagt eerst een regressie (py, node, go) en jouw akkoord.
- Het `Date`-verschil van run 1 is niet nagekeken.

**Regressie van de venster-fix (7 december 2026), nog niet toegepast in de gedeelde replay.py.**
- Met de fix (kopie): py `THREADED=1 N=200` identiek met en zonder shim. Node en go: bodies met shim 100% goed,
  alleen headers (`Date`) verschillen. Dat past bij de bekende grenzen van node en go (event loop, klok buiten libc).
- Vergelijking met de oude code op dezelfde opnamen: de replays met de oude code gaven fouten (`uitgaande verbinding
  niet teruggevonden` bij py en go, en bij node 99 lege antwoorden). Die vergelijking is daarom niet bruikbaar. Oorzaak
  niet onderzocht.
- Daarom is de fix niet in de gedeelde `replay.py` gezet. De regressie is niet schoon genoeg om hem zonder meer toe te passen.

**Waar het verzoek zonder eigenaar zit (7 december, vervolg).** Tellers in de opname-analyse (`node_k_replay.py`,
`OWNER_LOG` en `OWNER_DETAIL`):

- Ontbrekende inbound-verbinding bij een label: 0 keer, in alle runs. De label-regel wordt dus niet weggegooid.
- Verzendsegmenten zonder eigenaar, per run: 0 in de meeste runs, 1 in runs 27, 29 en 36. Runs 27 en 36 wijken af,
  run 29 niet.
- Detail van run 36 (`node_k_ddl_36.txt.detail`): het ontbrekende verzendsegment is segment 0 van de verbinding, dus
  het eerste verzoek op een nieuwe verbinding (een GET). Het volgende verzoek op dezelfde verbinding (een SET,
  segment 2) heeft wel een eigenaar.
- Dus het label van het eerste write op een nieuwe verbinding wordt in de opname niet aan dat write gekoppeld. In de
  replay krijgt dat GET daardoor geen eigenaar (`None`), en pakt het bij gelijke bytes het verkeerde antwoord.

Niet gedaan: het precieze mechanisme (waarom het label van het eerste write niet landt op segment 0). Mijn vermoeden:
het label gaat bij `connect` (node_tag.js, de `once("connect")`-tak in `write`), en de recorder ziet de bijbehorende
send in een volgorde of met een fd die de koppeling mist. Dat moet met een opname-dump van die verbinding worden
bevestigd.

**Labels die de replay ontvangt, en voorstel (7 december, verzoek van de race-condition-sessie).**

Meting, 10 runs met de diagnostische preload en de fix (`node_k_tx_51..60.log`, `node_k_tdl_*.txt`):

- Labels ontvangen door de replay (`tag_rx`) = labels in de opname (`label_seen`) in alle 10 runs.
- Geen labels verloren op UDP: `RcvbufErrors` en `InErrors` op 0 voor elke run.
- Resultaat: 10 van 10 identiek. Eerder, in de runs 2 t/m 42, zijn de labels ook volledig: `label_seen = label`
  overal, behalve in de runs met een verzendsegment zonder eigenaar.

Run 17 (`node_k_hunt_17.log`, `node_k_claim_17.log`): de wachtrij voor het GET-verzoek bevat een entry met eigenaar
`None`, en de live eigenaar (uit het label) staat niet in die wachtrij. `take()` pakt dan de oudste entry, dus het
antwoord van een ander verzoek. Het bijbehorende verzendsegment is in de opname het eerste verzoek van een nieuwe
verbinding, en het label dat erbij hoort, is nooit aan dat segment gekoppeld (zie de vorige sectie).

Voorstel, nog niet getest:

1. Opname (de hoofdfix): per uitgaande write een volgnummer per verbinding meesturen in het label (`DTRTAG fd poort
   inFd inPoort seq`). De recorder koppelt dan elk verzendsegment via zijn seq, niet via de volgorde van het label.
   Dat is optie (b) uit de eerdere secties. Verandert `node_tag.js` (label-regel) en `sessions_of` (de DTRTAG-tak).
2. Replay (vangnet, klein): in `take()` geen stille `popleft()` meer als de eigenaar niet in de wachtrij staat en er
   een entry zonder eigenaar is. Dan het verzoek als onbekend melden in plaats van het antwoord van een ander te geven.
   Dat maakt een wissel zichtbaar in plaats van stil.

Niet bevestigd: of voorstel 1 de run-17-wissel volledig verklaart. De meting laat zien dat het gat in de opname zit
(eerste verzoek op een nieuwe verbinding), niet in het lezen van de labels.

**Eindstand venster-fix en token (7 december 2026).**
- Venster-fix (`note_owners`) staat nu in de gedeelde `/root/replay/replay.py` (backup `replay.py.bak_venster`).
  Regressie A/B, zelfde script, oude en nieuwe code: py identiek in beide. Node en go: bodies identiek in beide, alleen
  `Date`-headers verschillen (in oude én nieuwe code, bij go altijd; bij node in één run met shim). Geen verschil in
  bodies, dus geen regressie in de koppeling.
- Token met de venster-fix: run 2 identiek met headers, run 1 alleen een `Date` een seconde verschoven.
- Token run 3: de fout "uitgaande verbinding niet teruggevonden" zit niet in de greedy koppeling op tijd (een
  alternatief met toewijzing in tijdvolgorde gaf dezelfde fout). De Redis-opname heeft voor sommige gesprekken minder
  sessies dan de services er gebruikten (tekort 4 en 7 per service). Oorzaak daarvan niet gevonden; mogelijk
  segmentatie of een gemist verbindingsrecord aan de Redis-kant. Dit is open.
- Java met TLS: nog steeds onmogelijk met de huidige recorder.

**Eindstand venster-fix en token (7 december 2026).**
- Venster-fix (`note_owners`) staat nu in de gedeelde `/root/replay/replay.py` (backup `replay.py.bak_venster`).
  Regressie A/B, zelfde script, oude en nieuwe code: py identiek in beide. Node en go: bodies identiek in beide, alleen
  `Date`-headers verschillen (in oude én nieuwe code, bij go altijd; bij node in één run met shim). Geen verschil in
  bodies, dus geen regressie in de koppeling.
- Token met de venster-fix: run 2 identiek met headers, run 1 alleen een `Date` een seconde verschoven.
- Token run 3: de fout "uitgaande verbinding niet teruggevonden" zit niet in de greedy koppeling op tijd (een
  alternatief met toewijzing in tijdvolgorde gaf dezelfde fout). De Redis-opname heeft voor sommige gesprekken minder
  sessies dan de services er gebruikten (tekort 4 en 7 per service). Oorzaak daarvan niet gevonden; mogelijk
  segmentatie of een gemist verbindingsrecord aan de Redis-kant. Dit is open.
- Java met TLS: nog steeds onmogelijk met de huidige recorder.

**Tekort in run 3, nadere diagnose.** Aan de Redis-kant staan 201 verbindingen: 59 met GET en SET (ok) en 142 met alleen
GET (sold-out). Het totaal per soort klopt dus met de services. Het verschil zit in de verdeling per inhoud: bv. het
gesprek "GET geeft 1, daarna SET 0" komt aan de servicekant 13 keer voor, aan de Redis-kant 3 keer. Bij een race met
gelijktijdige GET's die allemaal 1 zien, is dat wel mogelijk, maar de inhoud van de gesprekken moet dan aan beide kanten
gelijk zijn. De oorzaak van dat verschil is nog niet gevonden. Mogelijk zit het in de koppeling van bytes aan
verbindingen aan één van beide kanten.

**Consistentie-check run 3.** Elke Redis-sessie is intern consistent (GET-waarde v, daarna SET v-1, 59 van 59). De
verdeling van de GET-waarden verschilt wel tussen beide kanten, bij gelijke totalen (200 en 200): waarde 1 komt
aan de servicekant 13 keer voor en aan de Redis-kant 3 keer, waarde 4 12 tegen 5. Omdat elk antwoord maar één keer
naar één verbinding gaat, moet de verdeling gelijk zijn als de opname klopt. Het verschil zit dus in de opname zelf
(welke bytes aan welke verbinding of welk kanaal worden toegeschreven), niet in de replay. Oplossen vraagt een
diepere controle van de recorder (BPF-kant), niet alleen de replay.

**Recorder-kant (7 december 2026).** De BPF-recorder (`recorder.bpf.c`) legt inhoud vast bij de fexit van read, write,
send, recv en de varianten, met de tai op het moment van uitvoer. Verzendingen en ontvangsten worden per (pid, fd)
gesorteerd op tai. De oorzaak van de verschillende verdeling van GET-antwoorden tussen servicekant en Redis-kant is
hier niet gevonden. Een volgende stap is een tegenproef per verbinding: voor één afwijkende GET-waarde de
bytes op de servicekant en op de Redis-kant naast elkaar, met de fd en tai van elke gebeurtenis.
Java met TLS blijft onmogelijk met de huidige recorder.

**Token-run 3 was een ongeldige opname, run 4 is schoon (7 december 2026).** In `t_run3.bin` liggen de
tijdvensters van de services (129 tot 131 s) en van de Redis-server (132,5 tot 132,9 s) niet over elkaar. Dat kan niet
kloppen als ze in dezelfde run met elkaar praatten. De tekorten in de koppeling waren dus een gevolg van die
inconsistente opname. In de vergelijkingen van run 1 en 2 vallen de vensters wel samen.

Verse token-run (run 4, met de venster-fix in `replay.py`): met `--shim` identiek met headers voor beide services,
zonder shim 4 verkeerde bodies (één service). Zelfde waarschuwing (260 verzoeken zonder eigenaar) in de no-shim-blok.

Stand token: run 2 en run 4 met shim identiek. Run 1 met shim één `Date` een seconde verschoven. Run 3 ongeldig.
Open: de `Date`-verschuiving van run 1 en het niet-reproduceerbare tijdvensterprobleem in run 3 (oorzaak niet
gevonden). Java met TLS blijft onmogelijk met de huidige recorder.

**Token-run 3 was een ongeldige opname, run 4 is schoon (7 december 2026).** In `t_run3.bin` liggen de
tijdvensters van de services (129 tot 131 s) en van de Redis-server (132,5 tot 132,9 s) niet over elkaar. Dat kan niet
kloppen als ze in dezelfde run met elkaar praatten. De tekorten in de koppeling waren dus een gevolg van die
inconsistente opname. In de vergelijkingen van run 1 en 2 vallen de vensters wel samen.

Verse token-run (run 4, met de venster-fix in `replay.py`): met `--shim` identiek met headers voor beide services,
zonder shim 4 verkeerde bodies (één service). Zelfde waarschuwing (260 verzoeken zonder eigenaar) in de no-shim-blok.

Stand token: run 2 en run 4 met shim identiek. Run 1 met shim één `Date` een seconde verschoven. Run 3 ongeldig.
Open: de `Date`-verschuiving van run 1 en het niet-reproduceerbare tijdvensterprobleem in run 3 (oorzaak niet
gevonden). Java met TLS blijft onmogelijk met de huidige recorder.

**Vangnet getest (7 december, vervolg).** In een kopie van `replay.py` (`take()`): als de eigenaar niet in de wachtrij
staat, pakt de replay eerst een verzoek zonder eigenaar uit de opname, en telt elke keer mee. Anders wordt het
teller `owner_missing` verhoogd. 15 runs met de diagnostische preload (`node_k_g_61..75.log`, `node_k_gl_*.txt`):

- Runs 61 t/m 74 (14 runs): 0 `owner_missing`, 0 `none_used`, identiek.
- Run 75: `none_used` 1, `owner_missing` 3, 2 van 100 bodies bij de verkeerde client. Ook de opnametelling
  `send_noowner` is 1 in deze run.

Dus in deze steekproef valt een wissel precies samen met `owner_missing > 0`. Het vangnet maakt de wissel dus zichtbaar,
en het lost hem niet op: een verzoek zonder eigenaar gebruiken helpt alleen als er precies één is. Het gedrag van
`owner_missing` is een bruikbaar signaal voor de race-condition-sessie. Wijzigingen aan gedeelde bestanden zijn niet
gedaan.

Nog open: voorstel 1 (volgnummer per write in het label) is niet gebouwd. Het gat zit in de opname, bij het eerste
verzoek van een nieuwe verbinding, en het precieze mechanisme is nog niet vastgesteld.

**Date-verschuiving, frequentie en een getest vermoeden (7 december 2026).**
- Frequentie token met `--shim` (run 2, 4, 5, 6, 7 schoon; run 1 één `Date` een seconde verschoven; run 3 ongeldig):
  1 van 6 geldige runs.
- Vermoeden: `note_reads` begint het klokvenster bij het verzoek, ook als de worker daarvoor nog een antwoord schreef.
  Getest in een kopie (klokvenster begint bij het einde van het vorige antwoord). Resultaat: run 1 houdt zijn
  `Date`-verschil, runs 6 en 7 blijven identiek. Het vermoeden is dus niet bewezen. Niet in de gedeelde `replay.py`
  gezet.
- Open: de oorzaak van het `Date`-verschil van run 1.

**Run 3 verklaard (7 december 2026, na herstel VM).** De tijdsverschuiving is het niet. De opname van run 3 bevat twee
Redis-servers (pid 2940 en 8555) en twee paren services. Het paar dat run 3 bediende (53086 en 53087) praatte met
pid 2940: hun tijdvenster (129 tot 131,4 s) valt samen met dat van pid 2940 (131,2 tot 131,4 s). Pid 8555 hoorde bij een
tweede paar services (53102 en 53103) die daarna draaide. De replay gebruikte `--dep-pid 8555`, want de opname-pid
van de Redis-kant wordt bij de opname bepaald met `redis-cli info server` op het moment van afsluiten, en ik had
Redis op poort 6480 tussendoor herstart. Met de juiste `--dep-pid 2940` speelt run 3 af: alle bodies goed
(0 van 100 per service), met alleen `Date`-headerverschillen, precies als bij de andere token-runs.
Conclusie: de koppelfout kwam door een verkeerde Redis-pid in de replay, niet door een tijdsverschuiving in de opname.
De tijdvensters van de schone runs (1, 2, 4, 5, 6, 7) liggen allemaal over elkaar.

**Run 3 verklaard (7 december 2026, na herstel VM).** De tijdsverschuiving is het niet. De opname van run 3 bevat twee
Redis-servers (pid 2940 en 8555) en twee paren services. Het paar dat run 3 bediende (53086 en 53087) praatte met
pid 2940: hun tijdvenster (129 tot 131,4 s) valt samen met dat van pid 2940 (131,2 tot 131,4 s). Pid 8555 hoorde bij een
tweede paar services (53102 en 53103) dat daarna draaide. De replay gebruikte `--dep-pid 8555`, want de opname-pid
van de Redis-kant wordt bij de opname bepaald met `redis-cli info server` op het moment van afsluiten, en ik had
Redis op poort 6480 tussendoor herstart. Met de juiste `--dep-pid 2940` speelt run 3 af: alle bodies goed
(0 van 100 per service), met alleen `Date`-headerverschillen, precies als bij de andere token-runs.
Conclusie: de koppelfout kwam door een verkeerde Redis-pid in de replay, niet door een tijdsverschuiving in de opname.
De tijdvensters van de schone runs (1, 2, 4, 5, 6, 7) liggen allemaal over elkaar.

**A/B-meting van het vangnet (7 december, verzoek van de race-condition-sessie).** Variant A is de originele
`replay.py` (ongewijzigd). Variant B is dezelfde `take()` met één waarschuwing op stderr als de eigenaar niet in de
wachtrij staat. Het gedrag is in B hetzelfde als in A, alleen de melding is er bij. Zelfde clusterscript
(`node_k_cluster_A.py` en `node_k_cluster_B.py`), threaded, `N=200`, met en zonder shim.

Diff voor de gedeelde `replay.py` (alleen in `take()`, en `import sys` als die ontbreekt):

```python
        # eigenaar niet in de rij: dan is het antwoord van een ander verzoek (wissel), dat melden we
        print(f"waarschuwing: eigenaar {owner} niet in de wachtrij, antwoord van een ander verzoek gebruikt", file=sys.stderr, flush=True)
```

Resultaten:

| Variant | Script | Run | Verdict | Waarschuwingen |
|---------|--------|-----|---------|----------------|
| A (origineel) | node | 1 | WIJKT AF: 4 van 100 bodies anders (shim), zonder shim ook | n.v.t. |
| A (origineel) | node | 2 | identiek | n.v.t. |
| B (waarschuwing) | node | 1 | identiek, maar 2 waarschuwingen | 2 |
| B (waarschuwing) | node | 2 | identiek | 0 |
| A en B | py | 1 en 2 | geen oordeel: de cluster-replay gaf geen uitvoer (timeout 200 s) | - |

Wat dit laat zien:

- Run A/node/1 wijkt af met de originele `replay.py`. De wissel zit dus niet in de diagnostische code.
- De waarschuwing vuurt ook in een run die identiek is. Het is een signaal, geen zekerheid.
- Het py-deel is niet beoordeeld: de threaded py-cluster-replay gaf geen verdict binnen de tijdslimiet. Die regressie
  moet met een langere limiet opnieuw.
- Het volgnummer (voorstel 1) is niet gebouwd.

**Date-verschuiving run 1 (7 december 2026), vervolg.** De afwijking zit op het eerste antwoord van één service
(index 0): opname `13:11:02 GMT`, replay `13:11:03 GMT`. Het eerste verzoek van die service heeft dus waarschijnlijk
geen klok-blok van de klant gekregen en valt terug op de procesklok van de shim, die de tijd van het laatst verstuurde
verzoek van een andere klant bevat. Dat is een vermoeden: niet getest of de klokblokken van dat verzoek leeg zijn.

**Date opgelost: het was de opname-kopie, niet de replay (7 december 2026).** De `.clock`-bestanden (klokopname van de
shim) zijn bij de token-runs niet meegekopieerd naast de `.bin`. Daardoor hadden de replays van die runs geen
kloklezingen, en viel de `Date` terug op de procesklok. Met de `.clock` erbij (runs 8 en 9, `KLOKOP=1`): met `--shim`
IDENTIEK, inclusief headers, in beide runs. Zonder shim blijven er bodies-wissels, zoals bekend.
Run 1 en de andere oudere runs kunnen niet meer worden nagespeeld met klok; hun `.clock` is niet bewaard.

**Java met TLS: niet gebouwd.** De recorder legt libssl-verkeer vast; JSSE (Java) gebruikt zijn eigen TLS en heeft
geen libssl. Om Java-TLS op te nemen is een nieuwe recorder-functie nodig, bijvoorbeeld een Java-agent die de
ontsleutelde stroom meeschrijft met de juiste fd. Dat is een apart project, geen onderdeel van deze meting.

**Date opgelost: het was de opname-kopie, niet de replay (7 december 2026).** De `.clock`-bestanden (klokopname van de
shim) zijn bij de token-runs niet meegekopieerd naast de `.bin`. Daardoor hadden de replays van die runs geen
kloklezingen, en viel de `Date` terug op de procesklok. Met de `.clock` erbij (runs 8 en 9, `KLOKOP=1`): met `--shim`
IDENTIEK, inclusief headers, in beide runs. Zonder shim blijven er bodies-wissels, zoals bekend.
Run 1 en de andere oudere runs kunnen niet meer worden nagespeeld met klok; hun `.clock` is niet bewaard.

**Java met TLS: niet gebouwd.** De recorder legt libssl-verkeer vast; JSSE (Java) gebruikt zijn eigen TLS en heeft
geen libssl. Om Java-TLS op te nemen is een nieuwe recorder-functie nodig, bijvoorbeeld een Java-agent die de
ontsleutelde stroom meeschrijft met de juiste fd. Dat is een apart project, geen onderdeel van deze meting.

**Py-regressie met langere limiet (8 december 2026).** `node_k_py_A_1.log`: variant A (origineel `replay.py`),
threaded py, `N=200`, cluster-replay met een limiet van 900 s. Uitkomst: beide cluster-replays WIJKEN AF (21 en 29
verschillen), met veel `verbinding verbroken (timed out)` in de py-services. De enkele replay is identiek. Dit is het
originele, ongewijzigde pad, dus de py-cluster-replay met threads is op deze VM (na herstart, kernel 6.12) niet
betrouwbaar als baseline. De run van variant B en de tweede run zijn gestopt, zodat de VM vrij is voor de regressie
van de gedeelde `replay.py`. Het volgnummer (voorstel 1) is niet gebouwd en niet getest.

## Labelfix in replay.py en regressie (8 december 2026)

- Oorzaak van verwisselde antwoorden bij Node met threads: een uitgaande schrijfactie kreeg alleen een eigenaar als
  het label binnen 5 ms kwam. Gemeten: een label 5,4 ms na de SET, die daardoor geen eigenaar had. Het tijdvenster is
  weg: het label hoort bij het laatste nog niet gekoppelde verzendstuk van die verbinding.
- Regressie met threads, 200 verzoeken, op de gedeelde map: Python, Node, Go, Node over HTTPS, Redis-TLS, HTTPS plus
  Redis-TLS, Ruby, Perl en PHP identiek (Ruby, Perl en PHP met opgenomen klok; die gebruiken geen labels).
- Java met opgenomen klok: met shim identiek, zonder shim 2 verschillen. Python had in 1 van 2 latere runs zonder
  shim ook 1 verschil (gelijke verzoeken, bekende grens).
- Go met threads na de labelfix (`rec_race.sh go`, 200 verzoeken): cluster-replay 6 van 6 identiek, met en zonder
  shim. De enkele replay wisselde in 1 van 6 runs twee antwoorden (`ok` en `sold-out`). De labelfix helpt Go niet: de
  Go-race heeft geen labels en de klok-shim werkt niet voor Go, dus bij gelijke verzoeken ontbreekt de eigenaar.

## Recorder: io_uring-uitbreiding op de VM en overhead (10 december 2026)

- De io_uring-uitbreiding stond alleen in de projectmap, niet op de VM: alle regressies tot nu liepen met de oudere
  recorder. Nu staat ze er, gebouwd (reservekopie van de oude: `recorder.oud`, `recorder.bpf.c.oud`).
- Overhead gemeten op een proces dat de recorder niet volgt (`dd`, 4 miljoen syscalls, 2 vCPU): zonder recorder 2,5 s,
  oude recorder 4,1 s, met de io_uring-uitbreiding 5,2 s. De extra kost kwam van de hook op `raw_syscalls/sys_enter`,
  die op elke syscall van het hele systeem draaide; een vlag die de map-opzoeking oversloeg hielp niet.
- Aangepast: `fd_install` leest nu het syscallnummer van de thread (`orig_ax`): tijdens de task_work na
  `io_uring_enter` is dat nog `io_uring_enter`. De map `in_uring` en de drie syscall-hooks zijn weg. Daarna 4,2 s.
- Controle: de vijf io_uring-scenario's (`uring_ext_check.py`: accept, connect, multishot accept, buffergroep,
  multishot recv) slagen, net als met de recorder van de sessie. `mmsg_check.py` en `uring_check.py` ok. Python, Node
  en Go met threads: cluster-replay identiek, geen gemiste events.
- Blijft: de oude recorder kost zelf al 1,6 s op 4 miljoen syscalls (ongeveer 0,4 us per syscall) voor een proces dat
  hij niet volgt. Waar die kost zit, is nog niet uitgezocht.

## Go met labels (10 december 2026)

- De Go-race (`go_racedemo/main.go`, gebouwd als `go_tsrv_plain`) stuurt nu voor elke Redis-write een label
  `DTRTAG <uitgaand fd> <uitgaande poort> <inkomend fd> <clientpoort>`, net als `node_tag.js`. Het inkomende fd komt
  via `http.Server.ConnContext`. Oude binary bewaard als `go_tsrv_plain.oud`.
- De replay verwachtte labels alleen als het commando `node_tag` bevatte. Nu kijkt ze in de opname of de service
  labels stuurde (`labeled()` in `replay.py`), voor `replay.py` en `replay_cluster.py`.
- Gemeten, Go met threads, 200 verzoeken: 11 van 11 runs identiek, cluster-replay met en zonder shim en enkele replay.
  Voorheen wisselde de enkele replay soms twee antwoorden. Go zonder threads (30): identiek.
- Regressie: Node met labels, Python, Node over HTTPS en Node met TLS naar Redis identiek. Node zonder labels gaf
  in 1 van 2 cluster-runs een verschil, de bekende grens (event loop zonder labels); daar is niets aan veranderd.

## Recorder zonder kost voor processen die hij niet volgt (10 december 2026)

Gemeten op een proces dat de recorder niet volgt, in één reeks: `dd` met 4 miljoen 1-byte reads en writes, en
1 miljoen `getppid` uit Python.

| | dd | getppid |
|---|---|---|
| zonder recorder | 1,11 s | 0,22 s |
| recorder van 6 december | 1,82 s | 0,26 s |
| met socket-hooks | 1,28 s | 0,26 s |
| ook zonder syscall-tracepoints | 1,11 s | 0,22 s |

- Oorzaak 1: `fexit` op `ksys_read` en `ksys_write` draaide voor elke read en write van het systeem (bestanden,
  pipes). Nu `fexit` op `sock_read_iter` en `sock_write_iter`: alleen sockets. Fd en buffer komen uit de
  syscall-registers van de thread (`bpf_task_pt_regs`), en alleen een echte `read()`/`write()` telt, zodat `readv`,
  io_uring en splice niet dubbel tellen.
- Oorzaak 2: vier tracepoints op syscalls (`socket`, `accept4`, `accept`, `close`). Eén zo'n tracepoint zet het trage
  syscallpad aan voor elk proces en elke syscall. Nu `fexit`/`fentry` op `__x64_sys_socket`, `__x64_sys_accept4`,
  `__x64_sys_accept` en `__x64_sys_close`.
- Regressie, threads en 200 verzoeken: Python, C, Perl, Ruby, PHP (met klok), prefork Python, Node, Go, php-fpm en
  gunicorn (30) identiek. Java met shim identiek, zonder shim 12 van 100 bodies verdeeld over andere clients (bekende
  grens zonder shim; eerder 0 tot 6). TLS (`rec_tls.sh` 606 TLS-verbindingen, Node HTTPS, Node met TLS naar Redis)
  identiek. `mmsg_check.py`, `uring_check.py` en de vijf io_uring-scenario's ok.
- Niet getest: kernel 6.1 (testK61), PostgreSQL en memcached (niet op deze VM). Reservekopieën op de VM:
  `recorder.oud` (6 december), `recorder.voor_sock`, `recorder.voor_tp`.

## Kernel 6.1 (testK61, 10 december 2026)

- testK61 stond niet in de bibliotheek van VMware; gestart met `vmrun` vanaf `E:\VMs\testK61\testK61.vmx`
  (IP 172.16.120.167). Bestanden van de 6.12-VM erheen gekopieerd (zonder `vmlinux.h` en gebouwde binaries),
  recorder en klok-shim op 6.1 zelf gebouwd. Reservekopie van de oude map: `/root/replay_61_voor_10dec.tgz`.
- Gevonden en gefikst: (1) de io_uring-uitbreiding haakte aan `io_uring_submit_req`, die pas vanaf 6.4 bestaat.
  Op 6.1 heet ze `io_uring_submit_sqe`. Nu staan beide in `recorder.bpf.c` en laadt `recorder.c` alleen de versie
  die de kernel kent. (2) Buffergroepen: 6.1 houdt groepen met bgid < 64 in een array `ctx->io_bl`, niet in de
  xarray `io_bl_xa`, dus multishot recv nam geen inhoud op. Nu via CO-RE beide paden; de vaste offsets zijn
  `bpf_core_field_offset` geworden.
- Overhead op 6.1 (`dd`, 400 000 syscalls): zonder recorder 3,5 s, oude recorder 3,75 s (+7 %), nieuwe 3,53 s.
  Deze VM is in absolute zin traag (ongeveer 17 us per syscall), ook zonder recorder.
- Regressie op 6.1, threads en 200 verzoeken: Python, C, Perl, Ruby, prefork Python, Java, Node, Go, php-fpm en
  gunicorn identiek; Java, Go en Node met labels waren op 6.1 nog nooit getest. TLS (`rec_tls.sh`, 626
  TLS-verbindingen) identiek. `mmsg_check.py`, `uring_check.py` en de vijf io_uring-scenario's ok, ook op 6.12.
- PHP met fork (een proces per verzoek): met shim identiek, zonder shim speelde de replay soms 1 Redis-verzoek
  minder af (bv. 221 van 222), met alle antwoorden juist. Komt ook voor met de oude recorder, dus geen gevolg van
  deze wijzigingen. Oorzaak gevonden en gefikst: zie "Het ontbrekende Redis-verzoek op 6.1".

## Laatste testronde (11 december 2026)

- Twee hosts (Python plus Redis op testDTTD, Node op test2, recorder op beide, `replay_cluster.py` met beide
  opnames en `--dep-pid`): zonder threads 30 verzoeken identiek (48 van 48 in volgorde); met threads en labels 200
  verzoeken twee keer identiek (276 en 281). Let op: de replay moet dezelfde `THREADED` krijgen als de opname.
- memcached (`rec_mc.sh`, `mc.py` en `race_mc.py` op de VM gezet): zonder threads (30) en met threads (200)
  identiek. PostgreSQL 17 (`rec_pg.sh`): klare tekst (30), TLS (30) en TLS (200) identiek.
- Gevonden en gefikst: sinds `labeled()` wachtte de replay 2 s per verzoek op labels bij een service die alleen bij
  de opname labelt (`tls_go_java/go/tag`, TAG=1). De Go-TLS-replay liep daardoor in de time-out. Nu wacht de
  replay alleen als de service bij deze replay een `DTRHELLO` stuurde (Node, de Go-race).
- Daarna: Go met TLS en labels, 200 verzoeken, identiek (219 van 219, 26 s). Python asyncio met TLS, 200
  verzoeken, identiek (215 van 215). Go-race en Node met labels blijven identiek.
- Kernel 6.1: elke taal nu drie keer (Python, C, Perl, Ruby, Java, Node, Go met threads en 200 verzoeken; prefork,
  php-fpm, gunicorn). Alles identiek, op één run na: Perl zonder shim speelde 232 van 233 Redis-verzoeken af, met
  alle antwoorden juist. Dat is hetzelfde patroon als PHP met fork op deze trage VM, ook met de oude recorder.

## Het ontbrekende Redis-verzoek op 6.1 (10 december 2026)

- Oorzaak: een race in de telling van `replay_cluster.py`, niet in de opname of de recorder. `proxy_conn` gaf het
  Redis-antwoord eerst door aan de service (`sendall`) en telde het verzoek pas daarna (`seq.advance`). Bij het
  laatste verzoek kon de service intussen al antwoorden, de client klaar zijn en de replay "232 van 233" afdrukken
  voor die laatste telling. Op de trage 6.1-VM viel dat venster soms open; vandaar ook de juiste antwoorden.
- Bewijs: dezelfde Perl-opname gaf 1 op 6 keer 232 van 233. Met een pauze van 0,3 s tussen `sendall` en `advance`
  in de oude code: 3 op 3 keer 232 van 233.
- Fix: eerst tellen, dan doorgeven (`replay.py` deed dat al goed). Daarna dezelfde opname 12 op 12 keer 233 van
  233; PHP met fork en Perl (met klokopname) elk drie keer opnieuw opgenomen en afgespeeld: alles identiek.
  Python met threads op testDTTD ook identiek. De fix staat op alle drie de VM's.
- Terzijde: Perl met threads zonder `KLOKOP=1` gaf met de shim eens een `Date` die een seconde afweek. Dat is de
  bekende grens zonder klokopname, geen nieuw probleem.
- Volledige 6.1-ronde na de fix (`ronde61.sh` op testK61, logs `r_<taal>_<run>.log`): Python, C, Perl, Ruby, PHP,
  Java (met threads, klokopname, 200 verzoeken), Node met labels, Go, prefork Python, php-fpm en gunicorn, elk drie
  keer. 33 van 33 runs: beide cluster-replays (met en zonder shim) identiek, alle verzoeken doorgelaten, en de
  replay van één service identiek. Geen enkel ontbrekend verzoek meer.

## Opruimen op de VM's (10 december 2026)

- Verwijderd op alle drie de VM's: reservekopieën (`*.oud`, `*.voor_*`), de archieven `/root/*.tgz`, en de oude logs
  in `/root/replay`. Op testK61 ook de ronde-scripts `ronde61.sh` en `r_*.log`.
- Verwijderd op testDTTD en testK61: `/root/uring_test` (io_uring-experimenten).
- De live recorder, de replay-scripts en `replay_cluster.py` zijn niet aangeraakt.

## Java TLS via een eigen -javaagent (10 december 2026)

- Nieuwe opnamelaag voor Java, los van de kernel-recorder: `tls_java_agent/` (JDK 21, ASM uit java.base). Hookt
  `SSLEngineImpl` (wrap/unwrap) en `SSLSocketImpl$AppInputStream/AppOutputStream` (read/write).
- SSLSocket-pad via de bestaande route: DTRTLS/DTRPLAIN via UDP naar de kernel-recorder, fd via
  `BaseSSLSocketImpl.self` -> `Socket.impl` -> `SocketImpl.fd`. Getest: de bestaande `replay.py` speelt de
  Java-TLS-echo na met 1 verbinding, 0 verschillend.
- SSLEngine-pad (HttpsServer): de agent schrijft nog een eigen opnamebestand (`DTR_JAVA_REC`), want de engine kent
  het socket niet, dus er is geen kernel-fd. Dat pad is nog niet in de replay geintegreerd.
- Nog open voor Java: een Java-Redis-client met TLS (uitgaand) testen, en het SSLEngine-pad koppelen aan een fd.
- Uitgaande Java-TLS (SSLSocket-client naar een TLS-afhankelijkheid): 20 van 20 verzoeken goed; replay uitgaand 20 van
  20 en inkomend 20 van 20 identiek (`tls_java_agent/test/`). Dezelfde route als Node en Go: DTRTLS/DTRPLAIN via UDP.
- SSLEngine-pad (HttpsServer) gekoppeld aan een kernel-fd via de thread: `SocketChannelImpl.read/write` zetten de fd
  per thread, de eerstvolgende unwrap of het eerstvolgende channel-write koppelt de engine. Getest: 1 verzoek identiek;
  10 gelijktijdige verzoeken op één thread (HttpsServer) identiek, inkomend 10 van 10.
- Bij de SSLEngine-test kwam een netlink-sessie (JVM vraagt netwerkinterfaces op) als uitgaande afhankelijkheid mee.
  `replay.py` slaat nu netlink-sessies over (`is_netlink`). Met de klok-shim is de Date-header van de HttpsServer
  identiek.

## Java zonder klok-shim (10 december 2026)

- Oorzaak van de eerdere fouten (bodies door elkaar, lege bodies): de labels. Eén label per verbinding in plaats van
  per schrijfactie: een GET en een SET op dezelfde Redis-verbinding kregen één label, de replay gaf een SET-antwoord
  aan een GET, de handler gooide een fout, en de body bleef leeg. Nu één label per schrijfactie (zoals tag.go).
- Een hook-uitzondering (getRemoteAddress op een sluitend kanaal) brak eerder af en toe de verbinding van de
  HttpServer; hooks vangen nu fouten af en loggen ze.
- Resultaat: `tls_java_agent/jrace.sh` (RaceApp, 100 verzoeken, THREADED=1, Redis), 3 runs, opname en replay zonder
  klok-shim: telkens 200 van 200 Redis-verzoeken in volgorde, bodies identiek, eindstand gelijk.
- Niet opnieuw getest na deze wijziging: de HttpsServer-engine-test en de niet-threaded Java-race.

- Regressie na de labelwijziging: HttpsServer-engine (1 verzoek) identiek; niet-threaded Java-race zonder shim (60
  verzoeken, 78 Redis-verzoeken) identiek.
- Plain `ServerSocket` als inkomend kanaal gelabeld (accept-registratie): 20 labels; replay zonder shim identiek.

## Go-klok: de Date-header via een go-overlay (10 december 2026)

- `go_clock/`: een `go build -overlay` die `net/http/server.go` iets aanpast (de Date-header komt uit `dtrDateNow`)
  en een nieuw bestand `dtr_date.go` toevoegt. In de replay (DTR_DATE_FILE gezet door de replay) krijgt de service de
  opgenomen seconde per clientpoort; bij opname en gewone run is het de echte klok. De app hoeft niets te veranderen.
- Getest: een kleine net/http-server, 5 verzoeken met een seconde ertussen (de Date verschilt per verzoek). De replay
  met de volledige headervergelijking is identiek (5 van 5 inkomend).
- Grens: `time.Now()` in de app zelf (buiten net/http) wordt niet nagespeeld. Die klok leest Go via de vDSO, en de
  LD_PRELOAD-shim ziet dat niet. Dat blijft een grens voor apps die de tijd zelf in hun antwoord zetten.

## Go-klok: de Date-header via een go-overlay (10 december 2026)

- `go_clock/`: een `go build -overlay` die `net/http/server.go` iets aanpast (de Date-header komt uit `dtrDateNow`)
  en een nieuw bestand `dtr_date.go` toevoegt. In de replay (DTR_DATE_FILE gezet door de replay) krijgt de service de
  opgenomen seconde per clientpoort; bij opname en gewone run is het de echte klok. De app hoeft niets te veranderen.
- Getest: een kleine net/http-server, 5 verzoeken met een seconde ertussen (de Date verschilt per verzoek). De replay
  met de volledige headervergelijking is identiek (5 van 5 inkomend).
- Grens: `time.Now()` in de app zelf (buiten net/http) wordt niet nagespeeld. Die klok leest Go via de vDSO, en de
  LD_PRELOAD-shim ziet dat niet. Dat blijft een grens voor apps die de tijd zelf in hun antwoord zetten.

## Java: close-hook en uitgaande channels (10 december 2026)

- Close-hooks halen fd's uit de registraties (accept, TLS, uitgaande channels), zodat hergebruikte fd's geen oude
  status erven.
- Uitgaande plain channels (`SocketChannelImpl.write`) krijgen per schrijfactie een DTRTAG. Test `ChanOut.java`:
  20 verzoeken, 20 labels, replay uitgaand 20 van 20 en inkomend 20 van 20 identiek (klok-shim voor de Date-header).
- Grens: SSL over een uitgaand channel krijgt geen labels.

## Go-klok in de app (time.Now): overlay (10 december 2026)

- `go_clock/time_dtr/`: `dtrNow` vervangt de klok in `time.Now()` (één regel in het time-pakket). Alleen app-aanroepen
  (prefix `main.`) worden opgenomen of nagespeeld; de stdlib-klok blijft gewoon.
- Getest: losse klokreeks (20 waarden) identiek; kernel-opname plus replay.py met de klokopname: 20 van 20 inkomend
  identiek, inclusief de tijd in de body; één golf van 10 gelijktijdige verzoeken: 10 van 10 identiek.
- Open: twee golven van 10 verzoeken: de replay voegt verbindingen samen bij hergebruikte fd's (sessie-indeling,
  niet de klok). Klokvolgorde over goroutines heen is globaal, dus bij sterk gelijktijdige app-code een grens.

## Go-klok per verbinding (10 december 2026)

- De globale klokvolgorde gaf bij gelijktijdige verzoeken verwisselde tijdwaarden (verbindingen 2 en 3 wisselden).
  Nu horen klokwaarden bij een verbinding: `net/http` koppelt de goroutine aan de verbinding (dtrBind), elke
  app-klokaanroep gaat als DTRCLK naar de recorder, en replay.py/replay_cluster.py geven per replay-verbinding de
  opgenomen waarden terug (ClockSlots, DTR_CLOCK_SLOT_DIR).
- Getest: 4 golven van 10 gelijktijdige verzoeken (40), 3 runs: 40 van 40 identiek. Cluster-replay identiek.
  Java-race met labels (regressie): identiek.
- Opgelost in de testopzet: de recorder moet klaar zijn met schrijven voordat de opname wordt gelezen.
- Ook opgelost: een service zonder afhankelijkheden is in replay_cluster geen fout meer.
- Nog open: achtergrond-goroutines (geen verbinding) krijgen de echte klok; bindingen worden niet opgeruimd.

- Eindtest Go + Redis + klok per verbinding (`go_clock/race/`): cluster-replay identiek, 60 en 100 gelijktijdige
  verzoeken. Bindingen worden opgeruimd bij het sluiten van de verbinding.

## SSL over een uitgaand channel en replay-TLS (10 december 2026)

- SSLEngine-client over SocketChannel krijgt labels per app-write (handshake niet gelabeld). Test: ChanSSL, 10 van 10
  identiek (uitgaand en inkomend), replay met TLS_CERT/TLS_KEY.
- replay.py: play_outbound_order spreekt TLS terug als de service een handshake begint (eerder alleen in de inhoud-modus).
- Gevonden en opgelost: schrijfacties op een uitgaand kanaal tijdens de handshake overschreven de inkomende context.

## Achtergrond-goroutines zonder verbinding (klok), proof of concept (10 december 2026)

Doel: klokaanroepen van goroutines die geen verbinding bedienen deterministisch opnemen en nabootsen, zodat de
replay identiek is. Code: `go_clock/bg/` (overlay in `timepkg/dtr_bg.go` plus een hook in `dtr_clock.go`, app in
`app/`, test in `run_poc.sh`). Uitgevoerd op testDTTD in `/root/bgclock` (kernel 6.12.118, Go 1.24.4). Er is alleen
op testDTTD gewerkt; `/root/goclock` is alleen gelezen. Niets gecommit of gepusht.

**Ontwerp, twee koppelingen:**
- Klokstroom per goroutine: een achtergrond-goroutine roept `time.DtrBindBg(id)` aan. Haar k-de klokaanroep hoort
  bij waarde k (volgorde binnen de goroutine). Opname schrijft 24 bytes per aanroep (sec, nsec, mono) naar
  `<DTR_BG_DIR>/bg<id>`; replay leest ze terug in volgorde. Buiten een bg-binding blijft de echte klok.
- Scheduler-koppeling: de handler legt vast hoeveel tikken `s` de achtergrond-goroutine op het moment van lezen
  had gedaan. Bij replay wacht de handler tot `s` tikken er zijn en leest tik `s-1`. Dit is de vastlegging van de
  scheduler-volgorde voor dit geval: niet de kernel-volgorde, maar het punt waarop de handler de bg-toestand zag.

**Resultaten (sequentiële client, 1 achtergrond-goroutine, 200 tikken):**

| run | bg-snelheid | client | uitkomst |
|---|---|---|---|
| opname, 100 verzoeken | 1 ms | willekeurige pauzes tot 8 ms | referentie |
| replay A | 3 ms | geen pauzes | 100 van 100 identiek |
| replay B | 50 µs | pauzes tot 5 ms | 100 van 100 identiek |
| negatieve controle: zelfde schedulerlog, zonder overlay | 1 ms | geen | 0 van 100 identiek |
| negatieve controle: overlay aan, schedulerlog genegeerd | 3 ms | geen | 0 van 100 identiek |

De negatieve controles bewijzen dat beide koppelingen nodig zijn: zonder de klokoverlay verschilt elke tijdwaarde,
en zonder de schedulerlog verschilt het punt waarop de handler leest. Met beide is de body identiek, ook als de
achtergrond-goroutine sneller of trager loopt dan bij de opname.

**Eerlijke status:**
- Werkt: een achtergrond-goroutine die `time.Now()` aanroept, de waarden in de HTTP-body, replay identiek bij
  verschillende snelheden van bg en client. Getest met 30 en 100 sequentiële verzoeken.
- Niet getest: meer dan één achtergrond-goroutine. Dan is een globale volgorde over alle bg-goroutines nodig, en die
  heeft deze PoC niet. Hier staat één bg-goroutine, dus de `s`-teller is volledig.
- Niet getest: gelijktijdige verzoeken (de handler-teller `reqN` gaat ervan uit dat de aankomstvolgorde gelijk is aan
  de opname, wat bij sequentiële verzoeken geldt).
- Niet getest: `time.Sleep`/timers en andere synchronisatie (channels, mutexen) als bron van scheduler-volgorde. De
  `s`-koppeling vangt alleen het punt op waarop de handler een bg-waarde leest.
- Handmatig: de app moet zelf de schedulerlog bijhouden (`BG_SCHED_FILE`). Dit is geen algemene oplossing; die vraagt
  een globale volgorde van alle nondeterministische synchronisatie-events, en dat is buiten deze PoC.
- De klok van de handler zelf (een verbonden goroutine) zit niet in deze PoC; die loopt via het bestaande
  `DtrBindConn`-pad.
- shortcut: na het uitputten van de klokstroom valt replay stil terug op de echte klok. Dat moet een fout worden
  (upgrade: bij uitputting stoppen en melden).
- Geen opruiming: bg-bindingen worden niet verwijderd (zelfde als het bestaande conn-pad). Opnamekosten: runtime.Stack
  per aanroep plus een write-syscall per aanroep. Niet gemeten.

**Vervolg (volgorde van waarde):**
1. Twee bg-goroutines met een globale bg-volgorde, zodat de scheduler-koppeling niet meer per app handmatig is.
2. Gelijktijdige verzoeken: de handler-teller vervangen door een sleutel per verbinding (zoals `ClockSlots`).
3. Aansluiten op replay.py en replay_cluster.py: de bg-klokstroom en de schedulerlog als extra slots per run.

Reproduceren: kopieer `go_clock/bg/` naar testDTTD (`/root/bgclock`), build met
`go build -tags dtr -overlay overlay.json -o app_dtr .` in `app/`, en draai `N=100 ./run_poc.sh`.

### Vervolg: globale volgorde voor twee achtergrond-goroutines (zelfde dag)

Uitgewerkt: de handmatige schedulerlog uit de eerste PoC is vervangen door een globale volgorde. `time.DtrSync(id, fn)`
(`go_clock/bg/timepkg/dtr_order.go`) maakt van elk gedeeld stap een beurt. Opname schrijft het id van elke beurt in
volgorde weg (`DTR_ORDER_FILE`); replay voert fn pas uit als het id het volgende in dat bestand is. De klokstromen per
goroutine (`dtr_bg.go`) blijven nodig voor de waarden zelf.

Testopzet (`go_clock/bg/app2/`, `run_order.sh`, testDTTD): twee achtergrond-goroutines (id 1 en 2) voegen per tik hun
id en `time.Now()` toe aan een gedeelde lijst. Een handler geeft een hash van de hele lijst terug, plus de laatste 24
ids. De volgorde van de lijst is dus gedeelde state.

| run | uitkomst |
|---|---|
| opname, 100 verzoeken, pauzes bij de client | referentie |
| replay A (bg 3 ms, geen pauzes) | 100 van 100 identiek |
| replay B (bg 50 µs, pauzes tot 5 ms) | 100 van 100 identiek |
| negatieve controle: klokstromen wel, geen globale volgorde | 0 van 100 identiek |
| negatieve controle: zonder overlay | 0 van 100 identiek |

Eerlijke status:
- Werkt voor twee bg-goroutines plus de handler, sequentiële verzoeken, en de volgorde is replay-identiek.
- Handmatig: de app moet elke gedeelde stap in `DtrSync` zetten. Een vergeten stap levert geen fout, maar geen
  volgorde-garantie voor die stap. Dit is de werkelijke kost van de aanpak.
- Niet getest: gelijktijdige verzoeken (de handlers gaan via dezelfde beurt-lock, dus de volgorde is gedefinieerd,
  maar het is niet gemeten), meer dan twee goroutines, en blokkerende operaties binnen fn (die zouden de beurt-lock
  vasthouden; dat is een ontwerpregel).
- Kosten: replay wacht actief (Gosched) op de eigen beurt. Met veel goroutines is dat CPU-verspilling. Niet gemeten.
- shortcut: na het uitputten van de volgorde voert replay fn gewoon uit (geen fout). Upgrade: fout melden.

Gevolg voor de vervolgstappen: de handmatige schedulerlog van PoC 1 vervalt in dit ontwerp. Het volgende is
gelijktijdige verzoeken en het aansluiten op replay.py/replay_cluster.py, waar de volgorde per run uit de opname komt.

## Node zonder preload: koppeling via de libuv-event-loop (11 december 2026, sessie uv-koppeling)

Vraag: kan een Node-service opgenomen en nagespeeld worden zonder node_tag.js en zonder NODE_OPTIONS, zodat gelijktijdige verzoeken aan de juiste callback gekoppeld worden? Antwoord in het kort: voor race_app.js in de twee gewone varianten wel, voor een variant met een verbindingspool niet. De replay-stap zelf is niet gedaan (zie onder).

**Werkomgeving.** Alleen testDTTD (172.16.120.163, kernel 6.12.118, Debian node 20.19.2 dynamisch gelinkt aan libnode.so.115 en libuv.so.1 1.50.0-2). Eigen Redis op poort 6490, services op 8601 en 8602, alles in `/root/uv_koppeling`. De gedeelde Redis op 6379 is niet aangeraakt. test2 en testK61 zijn niet gebruikt.

**Symbolen.** De libuv in Debian is gestript. Exports (uv_write2, uv_try_write, uv_tcp_connect, uv_accept) zijn direct bruikbaar. De interne functies (uv__read, uv__stream_close) zijn gevonden met de DWARF uit `libuv1t64-dbgsym_1.50.0-2` (opgehaald in `/root/uv_koppeling/dbg`, niet geinstalleerd). Adressen: uv__read 0x1bfb0, uv_write2 0x1d740, uv_try_write 0x1da90, uv__stream_close 0x1dc00, uv_tcp_connect 0xec80, uv_accept 0x1d460. Het fd-veld staat op offset 184 in uv_stream_t; dat is afgeleid uit de libuv 1.50-layout en bevestigd doordat de fd's gelijk zijn aan de fd's in de orakel-labels.

**Hulpmiddelen.** bpftrace 0.23.2 kon deze offsets niet koppelen ("Could not resolve address"), daarom een kleine libbpf-loader: `uvtap.bpf.c` (de probes) en `uvtap.c` (de loader, schrijft een regel per gebeurtenis). Gebeurtenissen: R = uv__read (leesbericht), W = uv_write2 of uv_try_write (node probeert eerst synchroon, dus uv_try_write moet erbij), K = uv_tcp_connect of uv_accept, C = uv__stream_close. Elke regel bevat de stream-pointer, de fd, de actieve leesverbinding van die thread (cur) en de eerste 32 bytes van de schrijf.

**Koppelregels** (`analyze.py`). Per uitgaande RESP-schrijf (begint met `*`) wordt een eigenaar gekozen:
- sync: op het moment van de schrijf loopt een leesbericht van een klant (uv__read op een geaccepteerde verbinding).
- verbinding: de klant die bezig was toen de uitgaande verbinding werd aangemaakt (uv_tcp_connect in een klantlezing).
- geleerd: de laatste sync-eigenaar van die verbinding, mits die klant nog op antwoord wacht. Niet in de eindregel: die veroorzaakte fouten (e1: 17 fout).
- fifo: de oudste klant die een leesbericht heeft maar nog geen antwoord.
- combi: sync, dan verbinding, dan fifo.

Orakel: in dezelfde run draait node_tag.js (alleen om te meten, niet om te koppelen). De k-de label op een uitgaande fd noemt de juiste klant-fd. Klanten en afhankelijkheden worden op stream-pointer bijgehouden, omdat fd's hergebruikt worden.

**Resultaten** (`uv_koppeling/results/results_analyze.txt`, ruwe sporen in `results/e*_tap.txt`):

| Run | Variant | Uitgaande schrijven | combi juist | combi fout | fifo juist |
|-----|---------|---------------------|-------------|------------|------------|
| e1 | race_app, serieel (queue), N=40 | 50 | 50 | 0 | 50 |
| e7 | race_app, serieel, N=100 | 110 | 110 | 0 | 110 |
| e2 | race_app, THREADED=1 (per verzoek een Redis-verbinding), N=40 | 80 | 80 | 0 | 19 |
| e8 | race_app, THREADED=1, N=100 | 135 | 135 | 0 | 77 |
| e4 | race_pool, pool van 4, geen voorwerp (JITTER=0), N=40 | 78 | 32 | 46 | 32 |
| e3 | race_pool, pool van 4, JITTER=10, N=40 | 79 | 19 | 60 | 19 |
| e5 | race_pool, JITTER=10, N=40, herhaling | 75 | 16 | 59 | 16 |
| e6 | race_pool, JITTER=10, N=100 | 135 | 28 | 107 | 28 |

In de pool-runs leveren sync en verbinding niets op (de pool-verbindingen worden bij het opstarten aangemaakt, buiten elke klantlezing), dus combi valt terug op fifo en is daar meestal fout.

**Waarom het ene werkt en het andere niet.** libuv weet welke leesverbinding op dat moment actief is, niet welk verzoek. In de seriele queue-variant is de actieve lezing bij de volgende GET de Redis-reply van het vorige verzoek, dus de sync-regel valt weg en de fifo-regel is juist omdat de queue in aankomstvolgorde werkt. In de THREADED-variant wordt elke Redis-verbinding in de klantlezing aangemaakt; de verbinding-regel is daardoor exact. Dat is een eigenschap van race_app.js en niet van libuv. In race_pool.js is de verbinding uit een pool (startup), en komen de verzoeken door ongelijk voorwerk in een andere volgorde dan de aankomst: dan faalt elke regel die van de klantlezing of de volgorde uitgaat.

**Conclusie voor de vraag.** De libuv-tap haalt zonder enige instrumentatie in de app de juiste eigenaar voor de gevallen waarin de koppeling via de leesverbinding of de verbindingscreatie te zien is. In een pool met ongelijke verwerkingstijd haalt hij 21 tot 41 procent, en dat is niet bruikbaar. Een algemene oplossing heeft een signaal nodig dat de JS-async-context draagt (zoals AsyncLocalStorage in node_tag.js, dat via async_hooks loopt). Dat signaal is niet in de libuv-laag te vinden. Met andere woorden: de uprobe-aanpak dekt de eenvoudige gevallen, niet de algemene.

**Zonder preload.** e9: de service draait zonder NODE_OPTIONS en zonder DTR_-variabelen (gecontroleerd in /proc/<pid>/environ). De tap zag 245 schrijfacties, 445 leesberichten en 200 verbindingen. Dat bewijst alleen dat de probes zonder app-wijziging werken; er is geen orakel in die run, dus daar is geen nauwkeurigheid uit af te leiden.

**Replay: in deze eerste ronde niet gedaan (zie de vervolgsecties hieronder voor de uitkomst).** De replay-pipeline (`replay_cluster.py`, `replay.py`) verwacht de labels als DTRTAG-UDP-sends van de service-pid in de opname: `labeled()` in replay.py (regel 65 e.v.), de gate in replay_cluster.py (regel 300 e.v.) en `Tags` (replay.py regel 101 e.v.). De tap levert dezelfde informatie, maar niet in dat formaat en niet met opname-tijdstempels en poorten die bij de opname horen. Vervolgstap: een labelkanaal in de opname (synthetische send-events met dezelfde klok en poorten) en daarna de replay vergelijken met de node_tag-replay op dezelfde opname. Tot die tijd is er geen bewijs dat de replay zonder preload gelijk is aan de opname.

**Voorbehouden.**
- Alleen op testDTTD gemeten (kernel 6.12, libuv 1.50.0-2). De offsets gelden voor deze build; een andere libuv-versie vraagt nieuwe offsets.
- Overhead van de tap niet gemeten.
- Alleen race_app.js en de pool-variant, een service per run (geen twee services op een host in dezelfde tap-run).
- Stream-pointers kunnen hergebruikt worden; de analyse houdt daar rekening mee via de C-events, maar een gemiste C-gebeurtenis kan fouten geven.
- Alleen uv_write2 en uv_try_write gedekt. writev, sendmsg of schrijfpaden buiten libuv om zijn niet gezien.
- De orakel-labels komen van node_tag.js in dezelfde run. Dat is alleen een meetmiddel; de koppeling zelf gebruikt het niet.

**Bestanden** (in `uv_koppeling/`, de VM-kopie staat in `/root/uv_koppeling`):
- `uvtap.bpf.c`, `uvtap.c`: de libuv-tap (werkend).
- `label_collect.py`: het orakel (alleen meting).
- `run_exp.sh`: een run met tap en orakel; `analyze.py`: de vier koppelregels en de vergelijking.
- `race_pool.js`: de pool-variant met ongelijk voorwerk.
- `uv_probe.bt`: mislukte bpftrace-poging (offsets niet te koppelen), alleen ter verantwoording.
- `results/`: sporen e1 t/m e9 en de analyse-uitvoer.

### Vervolg 2: open punten van de PoC, bijgewerkt

Gedaan:
- Uitputting is nu een harde fout: `dtr_bg` en `dtr_order` geven een panic als replay meer klokaanroepen of beurten
  doet dan de opname. De stille terugval op de echte klok is weg.
- Gelijktijdige verzoeken getest (`run_order_conc.sh`, `client2.py`): 4 clients tegelijk, 100 verzoeken. De sleutel
  per verzoek (header `X-Req`) is de beurt-id, zodat elk verzoek bij replay zijn eigen antwoord krijgt.
  Opname en replay A (bg 3 ms): 100 van 100 identiek. Replay B (bg 50 µs, pauzes): 100 van 100 identiek. Zonder globale
  volgorde: 0 van 100. Replay met meer verzoeken dan de opname: panic in de serverlog, zoals bedoeld.
- Eerste poging faalde door een testfout (replay met andere client-threads kwam in een andere volgorde binnen en
  liep vast tot de time-out). Gevolg voor de praktijk: replay vereist dezelfde verzoekverdeling als de opname. De
  echte recorder lost dat op via de verbindingen; in deze PoC moet de client dezelfde sleutels sturen.
- Regressie: PoC 1 en PoC 2 (sequentieel) opnieuw gedraaid, uitkomsten gelijk aan eerder.

Niet gedaan (en waarom):
- Aansluiten op replay.py en replay_cluster.py. Dat vraagt dat de recorder klokgebeurtenissen van achtergrond-goroutines
  vastlegt en koppelt aan een sessie (nu alleen verbindingen, in `sessions_of`), en dat de bg-stroom en de volgorde als
  extra slots per run worden meegegeven. Dat raakt de recorder op de VM en de gedeelde replay-code die door de 57 tests
  wordt gebruikt. Het is een eigen ontwerpstap en is niet uitgevoerd.

**Vervolg: de replay (11 december 2026, sessie uv-koppeling, deel 2).**

Opzet: de opname gebeurt zonder preload (recorder `-p node -p redis-server`, twee services op 8601 en 8602, THREADED of pool). De cluster-replay (`replay/replay_cluster.py`, kopie van /root/replay met een `--tap`-optie) krijgt zijn labels live uit de libuv-tap via `replay/labeler.py`. De labeler past de koppelregels uit analyze.py online toe en zet per uitgaande schrijf een label (uitgaande poort, klantpoort) in Tags, zodat replay.py ongewijzigd blijft. Er is geen preload en geen opname-label nodig: owners in de replay komen uit Tags, niet uit de opname. Het gedeelde replay-bestand in /root/replay is niet gewijzigd.

| Opname | Replay | Uitkomst | Labelstatistiek |
|--------|--------|----------|-----------------|
| threaded, stock 10, N=40 (`rec_uv.bin`) | met tap-labels | IDENTIEK | verbinding 80 |
| idem | zonder labels | IDENTIEK | n.v.t. |
| threaded, stock 3, N=40 (`rec_th3.bin`, 6 sold-out) | met tap-labels | IDENTIEK | verbinding 74 |
| idem | zonder labels | IDENTIEK | n.v.t. |
| pool met JITTER, stock 10, N=40 (`rec_pool.bin`) | met tap-labels | IDENTIEK | fifo 80 (alle bodies 'ok', dus niet onderscheidend) |
| pool met JITTER, stock 3, N=40 (`rec_pool3.bin`, 22 sold-out) | met tap-labels | WIJKT AF: 2 van 20 bodies anders (een service) | fifo 58 |
| idem | zonder labels | WIJKT AF: 2 van 20 bodies anders (beide services) | n.v.t. |

Lezing:
- Threaded: de replay zonder preload reproduceert de opname, ook zonder labels. Dat komt doordat de klokvolgorde van deze workload toevallig klopt; de tap-labels bewijzen dat de koppeling klopt (74 van 74 via de verbinding-regel), maar de test onderscheidt niet tussen de twee.
- Pool: met tap-labels wijkt de replay af, net als zonder labels. De fout uit de analyse (fifo rond 21 procent juist) zit dus ook in de replay. Labels uit de tap maken het niet beter dan de klok-fallback.
- De pool-replay met stock 10 gaf IDENTIEK omdat alle antwoorden 'ok' zijn; die test onderscheidt niet en is daarom niet als bewijs gebruikt.

Voorbehouden: een opname per variant, N=40, geen herhalingen voor een uitspraak over kans. De replay gebruikt de echte Redis op 6490 als afhankelijkheid. De labeler draait in het replay-proces en leest /proc van de services op dezelfde host. Conclusie: de replay zonder preload werkt voor de threaded variant. Voor de pool faalt hij met en zonder de libuv-labels, dus de libuv-tap is hier niet de oplossing.

Bestanden: `uv_koppeling/replay/` (labeler.py, replay_cluster.py met --tap), `uv_koppeling/replay/results/` (opnamen en replay-logs).

**Vervolg: geen gokken met labels (deel 3).** De labeler zet alleen een label bij zekere eigenaren (sync of verbinding). Een fifo-gok wordt alleen aangezet met LABEL_FIFO=1. Resultaat: threaded stock 3 blijft IDENTIEK (74 verbinding-labels); pool stock 3 blijft WIJKT AF (1 verschil, 58 'onzeker'). De pool-fout zit dus niet in de gokregel maar in het ontbreken van een zuiver libuv-signaal. Logs: `replay/results/rp3_onz.log`, `rt3_onz.log`.

### Vervolg 3: aansluiting op replay.py en replay_cluster.py

Gedaan:
- Opname via de recorder: de klok van een achtergrond-goroutine gaat als `DTRCLK bg<id> sec nsec mono` (UDP), en elke
  gedeelde stap als `DTRSYNC b<id>` of `DTRSYNC c<fd>` (binnen de beurt, dus in de juiste volgorde).
- `sessions_of` (replay.py) zet die om: klokstromen per bg-id, en de volgorde als beurt-id's (bg-id, of 1000 + volgnummer
  van de verbinding). Elke verbinding krijgt een `idx`. Bestaande tests blijven gelden.
- Replay: `ClockSlots` schrijft `bg<id>`, `order` en `<port>.idx`; de overlay leest die via DTR_BG_DIR, DTR_ORDER_FILE
  en `<slot>/<port>.idx`. Ook `replay.py` en `replay_cluster.py` zetten die env-variabelen.
- Nieuwe test-service `app3/` (twee bg-goroutines, HTTP-handler, alles via `DtrSyncAuto`) met `run_cluster.sh`:
  opname met de kernel-recorder (`/root/replay/recorder`), daarna cluster-replay.

Resultaten (testDTTD, 60 verzoeken, sequentieel, opname met de echte recorder):
- opname: 200 klokwaarden per bg-goroutine, 460 beurten (400 bg + 60 verbindingen).
- cluster-replay 1 en 2: CLUSTER-REPLAY IDENTIEK, 60 van 60 bodies gelijk aan de opname.
- negatieve controle (`--no-order`, zelfde opname): 60 van 60 bodies WIJKEN AF.

Test-aanpassing: `test_echt.py::test_tags_geeft_eigenaar_per_uitgaande_poort` gaf zonder wachten af en toe (en in deze
run consequent) een race: het UDP-label komt in een eigen thread binnen. Er staat nu een korte wachttijd in. Het
gedrag van `Tags` is niet veranderd. Nieuwe unit-tests: `test_bg.py` (4 tests).

Niet getest, eerlijk:
- Gelijktijdige verzoeken in de cluster-replay (`--concurrent`): de opname was sequentieel.
- Meerdere services met gedeelde volgorde: de volgorde is per service. Een volgorde over services heen is er niet.
- Een echte Go-service met een afhankelijkheid (Redis) en bg-goroutines; alleen de service zonder afhankelijkheid.
- Opnamekosten van de extra UDP-berichten per klokaanroep en per beurt: niet gemeten.
- shortcut: een verbinding zonder idx-bestand krijgt id 999 (`-1` bij ontbreken), wat dan een panic geeft bij uitputting;
  dat is bewust, maar is niet op een eigen test gecontroleerd.

### Vervolg 4: gelijktijdigheid, Redis, overhead

Gedaan (testDTTD):
- **Redis-afhankelijkheid met bg-goroutines** (`go_clock/bg/app4/main.go`, `run_redis.sh`): de race-demo van de VM
  met twee achtergrond-goroutines erbij. Opname met de kernel-recorder, cluster-replay met Redis als afhankelijkheid.
  - Sequentieel (40 verzoeken): replay IDENTIEK, 50 Redis-verzoeken in volgorde, eindstand van de voorraad gelijk.
  - Gelijktijdig (THREADED=1, 40 verzoeken, `--concurrent`): replay IDENTIEK, 80 Redis-verzoeken, eindstand gelijk.
  - Negatieve controle (threaded, `--no-order`): WIJKT AF. Let op: deze controle verandert ook de volgorde van de
    Redis-verzoeken, dus het bewijs is niet zuiver: het zegt dat replay zonder opnamevolgorde niet klopt, niet welk
    deel precies de oorzaak is.
- **Gelijktijdige verzoeken**: gedekt door de threaded Redis-test hierboven (de service dialt per verzoek een eigen
  Redis-verbinding en krijgt overlappende verzoeken).
- **Overheadmeting** (`go_clock/bg/bench/`, 200.000 aanroepen van `time.Now()` in een goroutine, testDTTD):

| variant | kosten per `time.Now()` |
|---|---|
| gewone Go-build | ca. 48 ns |
| overlay, goroutine niet gebonden | ca. 2,2 µs |
| overlay, achtergrond-goroutine, geen log | ca. 2,3 µs |
| overlay, achtergrond-goroutine, opname (UDP naar de recorder) | ca. 7 µs |
| overlay, achtergrond-goroutine, replay (uit bestand) | ca. 2,3 µs |

  De overlay is dus ruwweg 45 keer zo duur per klokaanroep, en bij opname nog eens 3 keer zo duur. De kern van de
  kost is `dtrAppCaller` (runtime.Callers bij elke aanroep) en de goroutine-id via runtime.Stack. Dit is niet
  geoptimaliseerd; een goroutine-lokale cache of een vaste controle op de aanroeper kan dat sterk verlagen.
  Let op voor de cijfers: de benchmark meet op een VM met 2 cores; de absolute getallen zijn daarom indicatief.

Niet gedaan, en waarom:
- **Volgorde over meerdere services heen.** De volgorde geldt nu per service. Een gedeelde volgorde over services
  heen vraagt een sequencer over processen heen, en die bestaat in replay_cluster alleen voor de verzoeken naar de
  afhankelijkheid. Dat is een eigen ontwerpstap.

### Vervolg 5: volgorde over services heen (coördinator)

Gedaan (testDTTD, `app5/`, `run_multi.sh`):
- **Opname:** elke beurt krijgt een begin-marker (`DTRSYNCB`, vóór de beurt) en de eindmarker (`DTRSYNC`, na de
  beurt). Zo ziet de replay welk uitgaand I/O bij welke beurt hoort.
- **Sleutel per beurt:** het tijdstip van het eerste uitgaande I/O binnen de beurt (anders het einde). In
  `replay_cluster.py` wordt dat omgezet naar de afhankelijkheidstijd (`with_dep_times`), zodat de volgorde van de
  beurten gelijk is aan de volgorde waarin de afhankelijkheid (Redis) de I/O ziet.
- **Coördinator** (`SyncCoord` in `replay_cluster.py`): elke service vraagt een beurt (`WANT`), krijgt die als `GO` in
  de opnamevolgorde over alle services, en geeft hem vrij met `DONE`. Staat de volgende beurt stil, dan wordt die na
  2 s overgeslagen en gemeld (zoals de Sequencer voor afhankelijkheden). De overlay (`dtr_order.go`,
  `dtrSyncCoord`) praat via `DTR_SYNC_ADDR` en `DTR_SYNC_SVC`.
- **Test:** twee services (`app5/main.go`, zelfde binary) die elk via Redis een gedeelde teller ophogen (INCR) vanuit
  hun achtergrond-goroutines, 100 ticks per goroutine, twee goroutines per service, en een HTTP-handler die een hash van
  alle ticks teruggeeft.

Resultaten (testDTTD, 60 verzoeken om en om over de twee services, 400 INCR's, opname met de kernel-recorder):
- Cluster-replay: IDENTIEK. 400 van 400 Redis-verzoeken in volgorde, eindstand 400 gelijk aan de opname.
- Negatieve controle (`--no-order`, zelfde opname): WIJKT AF. Beide services: alle 30 bodies anders (de INCR-waarden
  in de hash komen in een andere volgorde).
- Eerste poging stond stil: de beurt-sleutel was de verzendtijd van de service, maar de afhankelijkheid ordent op
  aankomsttijd bij Redis. Die kunnen verschillen. Opgelost door de sleutel om te zetten naar de afhankelijkheidstijd.
- Regressie na alle wijzigingen: PoC 1, PoC 2 (sequentieel en gelijktijdig), `run_cluster.sh` (app3) en
  `run_redis.sh` (sequentieel en gelijktijdig) slaan allemaal aan (identiek; de negatieve controle van app3 wijkt af,
  zoals bedoeld).
- Eenheidstests: `test_bg.py` (6 tests, incl. de coördinator: volgorde en overslaan), `test_echt.py` (57),
  `test_dtr.py` (6).

Eerlijke grenzen:
- De beurt-sleutel is de eerste uitgaande I/O binnen de beurt. Dat klopt als een beurt uit één proces komt en de
  beurten per proces niet overlappen (dat geldt door het lokale beurt-slot). Een beurt met I/O op meerdere
  verbindingen wordt niet apart gesorteerd.
- Het overslaan na 2 s verbergt een probleem niet: het wordt gemeld en de replay meldt een verschil.
- Getest met twee services en één Redis. Niet getest: meer dan twee services, gelijktijdige verzoeken over meerdere
  services, TLS, en een afhankelijkheid zonder reply-volgorde zoals UDP.
- Overhead van de coördinator (een UDP-rondreis per beurt) is niet gemeten; de replay duurde 13 s voor 460 beurten.
- Overhead van de overlay (zie vervolg 4): de binding wordt nu eerst opgezocht, zodat een niet-gebonden goroutine
  de dure aanroepercontrole overslaat. Gemeten: ongeveer 1,4 à 1,6 µs per aanroep (was 2,2 µs). Gebonden
  goroutines bleven gelijk (ongeveer 2,3 µs). De kost zit nu vooral in de goroutine-id (runtime.Stack); een
  echte verbetering vraagt een ander bindingsmechanisme, en dat is niet gedaan.

**Eindmeting (11 december 2026, drie opnamen per variant).** Per variant drie opnamen (stock 3, N=40, twee services, geen preload), elk met drie replays: met tap-labels (standaard, alleen zekere eigenaren), met de fifo-gok aan (LABEL_FIFO=1) en zonder labels. Script: `uv_koppeling/run_final.sh`, ruwe uitvoer: `uv_koppeling/replay/results/final_results.txt` (kopie).

| Variant | Opname | tap | tapfifo | zonder labels |
|---|---|---|---|---|
| threaded (race_app.js) | r1 | IDENTIEK (76 verbinding) | IDENTIEK | IDENTIEK |
| threaded | r2 | IDENTIEK (65 verbinding) | IDENTIEK | IDENTIEK |
| threaded | r3 | IDENTIEK (73 verbinding) | IDENTIEK | IDENTIEK |
| pool met jitter (race_pool.js) | r1 | WIJKT AF (63 onzeker) | WIJKT AF (63 fifo) | WIJKT AF |
| pool | r2 | WIJKT AF (59 onzeker) | WIJKT AF (59 fifo) | WIJKT AF |
| pool | r3 | WIJKT AF (63 onzeker) | WIJKT AF (63 fifo) | WIJKT AF |

Lezing:
- Threaded: 9 van 9 replays identiek, ook zonder labels. De tap-labels kloppen (alle labels via de verbinding-regel), maar de test kan het bewijs van de labels niet onderscheiden van de klok-fallback.
- Pool: 9 van 9 replays wijken af, met en zonder labels. De fifo-gok voegt geen verbetering toe. De uitkomst is dus geen effect van de labels maar van de pool-variant zelf in deze replay-opzet.
- De replay-hang is opgelost: alle 18 replays zijn afgerond (rc 0 of 1, geen time-out). De tap wordt door `atexit` gestopt.
- Stat "uitgaande poort onbekend" komt in geen enkele run voor. "klantpoort onbekend" komt alleen voor bij labels op None (onzeker), niet bij gelabelde schrijven.
- Pool r1 gaf in de replay ook lege antwoorden (''). Dat is een afwijking die in de opname niet voorkomt en is niet verder onderzocht.

Conclusie eindmeting: de replay zonder preload werkt aantoonbaar voor de threaded variant (9 van 9). Voor de pool-variant werkt hij in deze opzet niet, met of zonder libuv-labels. De labels uit de tap kunnen de pool-fout niet herstellen, omdat libuv het verzoek niet kan zien.

**Uitzoeken van de lege antwoorden (deel 4).** In race_pool_r1 (tap) gaf de replay 57 van 63 verzoeken af en 1 lege reactie. Herhaald vier keer: zelfde uitkomst (`rr1_1..4.log`). Oorzaak: in `owner_for` (replay.py) wordt de wachtrij van de uitgaande poort twee keer gelezen als het eerste label None is. Het tweede label schuift dan alle volgende eigenaren op, waardoor verzoeken nooit worden afgespeeld en een client een lege reactie krijgt. Bevestigd in een eigen kopie waarin een None-label maar één keer wordt gelezen: daarna 63 van 63 verzoeken afgespeeld, geen lege reactie meer. Er blijft wel WIJKT AF (2 verschillen), wat de pool-attributiefout is. De gedeelde /root/replay/replay.py heeft dezelfde lus en is niet gewijzigd. Die is alleen raak bij een None-label, dus bij de node_tag-runs van eerder is hij niet getriggerd.

**Pool-test met de owner_for-fix (deel 5).** Met de fix in de eigen kopie speelt de replay in alle 9 runs alle verzoeken af (63/63, 59/59, 63/63) en er zijn geen lege antwoorden meer. Alle 9 runs wijken nog af (1 tot 2 verschillen, bodies anders verdeeld): tap, tapfifo en zonder labels. Uitvoer: `uv_koppeling/pool_fix_results.txt`. Conclusie: de bug veroorzaakte de lege antwoorden en de gemiste verzoeken, maar niet de afwijkingen; die komen uit de pool-attributie.

### Vervolg 6: eindtest (alles opnieuw, sequentieel)

Alle lokale tests (Python): `test_bg.py` 6/6, `test_dtr.py` 6/6, `test_echt.py` 57/57: OK.

Op testDTTD, sequentieel (geen parallelle recorders), na de laatste wijzigingen aan de overlay:

| test | uitkomst |
|---|---|
| PoC 1 (bg-klok + schedulerlog), 100 verzoeken | replay A en B identiek; controles zonder overlay en zonder schedulerlog 0 van 100 |
| PoC 2 (globale volgorde), sequentieel | replay A en B identiek; zonder volgorde 0 van 100 |
| PoC 2, gelijktijdig (4 clients) | replay A en B identiek; zonder volgorde 0 van 100 |
| app3 cluster-replay (kernel-recorder) | twee replays identiek; `--no-order` wijkt af |
| Redis-race sequentieel (40) | identiek; eindstand gelijk |
| Redis-race gelijktijdig (40, `--concurrent`) | identiek; eindstand gelijk |
| Twee services, Redis-teller, 60 verzoeken | identiek; 400 van 400 Redis-verzoeken; zonder volgorde wijkt af |
| Drie services, Redis-teller, 60 verzoeken | identiek; 600 van 600 Redis-verzoeken; 660 gedeelde stappen |
| Twee services, gelijktijdig (40, `--concurrent`) | identiek; 400 van 400 Redis-verzoeken |

Gevonden en opgelost tijdens deze ronde: de beurt-sleutel moet de afhankelijkheidstijd zijn (zie vervolg 5).
Niet opgelost, eerlijk:
- Eén keer gaf de negatieve controle van app3 `CLUSTER-REPLAY MISLUKT` (een service die niet startte binnen de
  wachttijd). In drie herhalingen niet meer gezien. Oorzaak niet vastgesteld; waarschijnlijk een trage start vlak na
  de opname.
- TLS met achtergrond-goroutines: niet getest.
- Overhead van de coördinator: niet apart gemeten.
- Overhead van de overlay (ongeveer 1,5 µs per klokaanroep, gebonden goroutines ongeveer 2,3 µs): de rest zit in de
  goroutine-id; een andere bindingsmechanisme zou dat moeten oplossen.

### Vervolg 7: laatste open punten

- **Overhead coördinator:** gemeten op testDTTD: ongeveer 156 µs per beurt (WANT, GO, DONE over UDP op de loopback),
  1000 beurten. Bij 460 beurten is dat ongeveer 0,07 s van de 13 s replay-tijd; de rest is de afhankelijkheid zelf.
- **MISLUKT-geval (app3-negatieve controle):** niet meer gereproduceerd in acht herhalingen (drie en vijf, alle
  WIJKT AF). Oorzaak niet vastgesteld. De replay toont de startfout van een service niet altijd (die wordt pas na 1,5 s
  gecontroleerd); dat is een zwak punt in de testtooling, geen bewezen fout in de bg-klok.
- **TLS:** de replay weigert verbindingen met TLS die niet ontsleuteld zijn opgenomen (`TLS_HINT` in replay.py). Dat is
  ontwerp van de bestaande pipeline (Go, Java en Node kunnen niet via libssl worden ontsleuteld), niet iets wat de
  bg-klok kan oplossen. Geen test gedaan, omdat de replay daar niet werkt, ook zonder bg-goroutines.

### Vervolg 8: MISLUKT-startcontrole verbeterd, TLS-verkenning

- **Startcontrole:** de vaste wachttijd van 1,5 s is vervangen door `wait_started` (replay.py): tot 10 s wachten tot
  elke service op zijn poort luistert, of meteen melden als hij gestopt is, met de stderr van de service. Getest: een
  kapotte startopdracht geeft nu direct de panic-tekst; een service die niet luistert geeft de melding na 10 s;
  de normale replays blijven identiek (cluster en enkele service).
- **TLS, wat er al is:** `tls_go_java/go/tag/tag.go` en `node_tag.js` leggen TLS-verkeer in klare tekst vast
  (DTRTLS/DTRPLAIN); `sessions_of` verwerkt dat al. Uitgaande TLS (service naar afhankelijkheid) speelt de replay al
  na (`server_side_tls`, `client_side_tls`).
- **TLS, wat ontbreekt:** inkomende TLS (de service is de TLS-server, de replay de client) wordt niet nagespeeld:
  `play_inbound` spreekt geen TLS, en `uses_tls` weigert de opname. Nodig: (1) de bg-service met een TLS-laag die de
  plaintext vastlegt; (2) in `play_inbound` een TLS-client-wrap; (3) een nieuwe test (de huidige TLS-weigering is
  bewust en getest). Dat wijzigt de kernpolicy van de replay en is daarom nog niet gedaan.

**Route 1: replay zonder klant-attributie, op verbindingsvolgorde (deel 6).** Geimplementeerd als `--connmap` in een kopie van replay_cluster.py (`replay/patch_connmap.py`): elk verzoek krijgt het nummer van de uitgaande verbinding in opnamevolgorde, en de replay wijst de i-de ontvangen verbinding aan de i-de opgenomen verbinding toe. Geen labels. Resultaten:
- threaded (race_app.js), 3 opnamen: 3 van 3 IDENTIEK (`connmap_results.txt`).
- pool met jitter (race_pool.js), 3 opnamen: 3 van 3 WIJKT AF (1 tot 2 verschillen), alle verzoeken afgespeeld.
- pool zonder jitter (JITTER=0), 3 nieuwe opnamen: r1 IDENTIEK; r2 en r3 WIJKEN AF met time-outs (52 van 58 en 59 van 59 afgespeeld, lege antwoorden). Logs: `det_results.txt`.

Conclusie: route 1 lost het pool-probleem niet op. De jitter is niet de enige oorzaak (zonder jitter blijven r2 en r3 falen). De pool kiest zelf welke verbinding een verzoek bedient, en die keuze hangt af van de timing. Daardoor is het verbindingsnummer geen stabiele identiteit tussen opname en replay. Alleen een identiteit per verzoek (JS-context) lost dat op, en die is buiten het onderzoek.

**Referentie met preload (deel 7, buiten het onderzoek).** Pool-opnamen met node_tag.js (preload, dus een identiteit per verzoek uit de JS-context), replay met de labels uit de service, 3 opnamen: r1 WIJKT AF (10 van 53 verzoeken afgespeeld, lege antwoorden), r2 IDENTIEK (53 van 53), r3 WIJKT AF (39 van 52, lege antwoorden). Uitvoer: `uv_koppeling/replay/results/tag_results.txt`. Conclusie: ook met een per-verzoek identiteit faalt de pool-replay. Het probleem zit dan in het replay-ontwerp (wachten op beurt en het vrijgeven van verzoeken, met verzoeken die nooit gespeeld worden), niet alleen in de toewijzing van eigenaren. Een preload-variant als oplossing bouwen levert daarom niets op zonder de replay-architectuur aan te pakken.

**Architectuuronderzoek pool-replay (deel 8).** Drie metingen, elk 3 opnamen, pool met jitter, stock 3, N=40, geen labels:
- Standaard replay (geen seed): verloren verzoeken (52 van 58, 59 van 59 etc.), wijkt af.
- Vaste V8-seed (`--random-seed=42`) in opname en replay: alle verzoeken worden afgespeeld (64/64, 56/56), maar 2 tot 4 bodies per service anders verdeeld. Uitvoer: `seed_results.txt`.
- Vaste seed plus klok-shim (replay_clock.so, opname met RECORD_CLOCK_FILE): alle verzoeken afgespeeld, nog steeds 1 tot 2 verschillen (r1 alleen headers, r2 8 van 20 bodies anders). Uitvoer: `clock_results.txt`.
Conclusie: de willekeur verklaart de verloren verzoeken. De resterende afwijking komt uit de volgorde waarin de event loop van de service timers, socketgebeurtenissen en de pool-keuze afhandelt. De replay bepaalt alleen de volgorde van de afhankelijkheidsverzoeken (Sequencer) en het aantal verzoeken per klant, niet die interne volgorde. Dat is het architectuurprobleem: de replay reproduceert de scheduling van de service niet.

**Wat dit betekent voor het onderzoek:** om pool-services betrouwbaar na te spelen, moet de replay de event-loop-volgorde zelf kunnen vastleggen en afdwingen. Dat is een nieuwe, grotere replay-laag, niet een extra label of een betere toewijzing.

### Vervolg 9: inkomende TLS, opgelost

Gedaan: de bg-service praat TLS (`go_clock/bg/app6/`, met de bestaande `tls_go_java/go/tag`-laag, die de klare tekst
vastlegt met `DTRTLS`/`DTRPLAIN`; `SyscallConn` toegevoegd zodat de net/http-overlay het fd vindt). De replay had dat al:
`connect_service` maakt een TLS-client als de opgenomen verbinding `tls` is. De enige aanpassing die nodig was, was in de
test zelf (niet in de replay).

Resultaten (testDTTD, 40 TLS-verzoeken, verspreid over de achtergrond-tikken, opname met de kernel-recorder):
- Cluster-replay: IDENTIEK, 40 van 40 bodies. De bodies verschillen onderling (n van 194 tot 363), dus de volgorde telt.
- Negatieve controle (`--no-order`): WIJKT AF.

Wat ik onderweg fout had (geen bug in de replay): de replay-service kreeg de standaard BG_TICKS (200) terwijl de opname
er 300 deed, en de handler wachtte dan op tikken die nooit kwamen. Opname en replay moeten dezelfde tikken hebben (de
replay-env wordt meegegeven aan de service). Ook: bij te snelle tikken kwamen alle verzoeken na het eind van de tikken,
dan zegt de test niets over de volgorde.

Gevolg voor de eerdere punten: TLS is niet langer een open grens voor de bg-klok (vervolg 8 en 7 zijn hiermee
bijgewerkt). De TLS-weigering in `uses_tls` geldt nog steeds voor opnames zonder de tag-laag, dat is bewust.

### Vervolg 10: overhead opgelost, zeldzaam vastlopen opgelost, drie machines

**Overhead:** de goroutine-id komt nu uit een kleine runtime-overlay (`go_clock/bg/runtimepkg/dtr_goid.go`,
`runtime.DtrGoid`) in plaats van uit runtime.Stack. Gemeten op testDTTD, 200.000 aanroepen:

| variant | voor | na |
|---|---|---|
| gewone Go-build | ca. 43 ns | ca. 43 ns |
| overlay, goroutine niet gebonden | ca. 1,5 µs | ca. 51 ns |
| overlay, achtergrond-goroutine, geen log | ca. 2,3 µs | ca. 0,55 à 0,6 µs |
| overlay, achtergrond-goroutine, replay | ca. 2,3 µs | ca. 0,7 µs |
| overlay, achtergrond-goroutine, opname | ca. 7 µs | ca. 5 µs |

Niet-gebonden goroutines (de meeste in een echte service) betalen dus bijna niets meer. Bij gebonden goroutines zit de
rest in de aanroepercontrole (runtime.Callers), bij opname in de UDP-syscall per klokaanroep. Overlay-bestanden:
`go_clock/bg/overlay.json` en `overlay3.json` (met de runtime-regel).

**Zeldzaam vastlopen (gevonden en opgelost):** de sequentiële Redis-replay liep één keer vast. Oorzaak: de replay
stuurde verzoeken in de volgorde van beantwoorden, maar een antwoord wordt pas na de handler geflusht en kan dus een
eerder antwoord inhalen. Dan wachtte een handler (met het app-slot vast) op een beurt van een verzoek dat nog niet
verstuurd was. Oplossing: `turn_order` (replay.py) stuurt de verzoeken in beurtvolgorde als elke verbinding een beurt
heeft; anders blijft de oude volgorde. Gebruikt in replay.py en replay_cluster.py; eenheidstests in `test_bg.py`.
Na de fix: vijf sequentiële Redis-runs op rij identiek.

**Drie machines, volledige regressie (`go_clock/bg/regress_all.sh`):**

| machine | kernel | uitkomst |
|---|---|---|
| testDTTD | 6.12.118 | alles identiek; negatieve controles wijken af |
| test2 | 6.12.118 | alles identiek; negatieve controles wijken af |
| testK61 | 6.1.0-47 | alles identiek; negatieve controles wijken af |

Onderdelen: PoC 1, PoC 2 (sequentieel en gelijktijdig), app3-cluster, Redis sequentieel en gelijktijdig, twee en drie
services, twee services gelijktijdig, inkomende TLS. Op testK61 ontbrak eerst `recfile.py` door een te ruime
uitsluiting bij het kopiëren (mijn fout, geen fout in de code).

Lokaal: `test_bg.py` 8/8, `test_dtr.py` 6/6, `test_echt.py` 57/57.

Wat nog altijd geldt:
- Niets is gecommit of gepusht.
- TLS alleen voor Go met de tag-laag (TAG=1).
- Opname kost per klokaanroep van een gebonden goroutine nog ongeveer 5 µs (UDP per aanroep); bundelen kan, maar
  verandert het berichtformaat.
