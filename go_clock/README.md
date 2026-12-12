
## Klok in de app (time.Now) via een overlay

`time_dtr/dtr_clock.go` (nieuw bestand in het time-pakket) en `time_dtr/time.go.patched` (één regel veranderd in
`Now()`: `runtimeNow()` wordt `dtrNow()`). Klokwaarden horen bij een verbinding, niet bij de volgorde over goroutines heen:
- `net/http` (server.go, `dtrBind` in `conn.serve`) koppelt de goroutine die een verbinding bedient aan die verbinding
  (`time.DtrBindConn`, met de ruwe fd en de clientpoort).
- Opname (`DTR_TAG_ADDR` gezet): elke klokaanroep van de app (functies met prefix `main.`) gaat als UDP-bericht
  `DTRCLK <fd> <sec> <nsec> <mono>` naar de recorder. `sessions_of` in replay.py hangt het aan de verbinding.
- Replay (`DTR_CLOCK_SLOT_DIR` gezet, door replay.py en replay_cluster.py): per replay-clientpoort staan de opgenomen
  waarden in een bestand (`ClockSlots`); de service leest die bij het binden en geeft ze in volgorde terug.
Buiten een verbinding en voor de stdlib blijft de echte klok.

Bouwen: `go build -overlay overlay2.json -o gotime timepkg/main.go` (overlay2.json verwijst naar de VM-paden).

Getest (10 december 2026), met de kernel-recorder en replay (headers en tijd in de body worden vergeleken):
- 20 verzoeken sequentieel: 20 van 20 identiek.
- 4 golven van 10 gelijktijdige verzoeken (40 verzoeken), 3 runs: telkens 40 van 40 identiek.
- Cluster-replay (replay_cluster.py), 2 golven: identiek. Een service zonder afhankelijkheden is geen fout meer.
- Regressie: Java-race met labels (40 verzoeken, 80 Redis-verzoeken): identiek.

Eerdere fout (opgelost): de klokvolgorde was globaal over goroutines heen, waardoor twee gelijktijdige verzoeken hun
tijdwaarden wisselden. Eerdere "10 van 20"-meting kwam door een recorder die nog niet klaar was met schrijven, niet
door de sessie-indeling.

Grenzen: goroutines die geen verbinding bedienen (achtergrondtaken) krijgen de echte klok; die worden niet
nagespeeld. Het goroutine-id komt uit runtime.Stack (langzaam, maar genoeg voor de test). Bindingen worden niet
opgeruimd na het sluiten van de verbinding (klein geheugenlek in de test).

## Eindtest: Go-race met klok en Redis

`race/main.go` (go_racedemo + `time.Now()` in de body) gebouwd met de overlay, en `race/go_clk_rec_race.sh` (opname
via de kernel-recorder, cluster-replay met Redis als afhankelijkheid, twee services, THREADED=1).
- 60 verzoeken: uitgaand 60 van 60 identiek, inkomend 30 van 30 identiek (cluster-replay identiek).
- 100 verzoeken: 200 van 200 Redis-verzoeken in volgorde, cluster-replay identiek.
Achtergrond-goroutines zonder verbinding krijgen de echte klok (niet nagespeeld). Bindingen worden opgeruimd bij het
sluiten van de verbinding (DtrUnbindConn, aangeroepen met defer in conn.serve).

## Achtergrond-goroutines (proof of concept, map `bg/`)

Achtergrond-goroutines die geen verbinding bedienen krijgen via `time.DtrBindBg(id)` een eigen klokstroom (`timepkg/dtr_bg.go`).
Gedeelde stappen gaan via `time.DtrSync(id, fn)` (`timepkg/dtr_order.go`): opname legt de volgorde vast, replay herhaalt die.
Uitputting van een klokstroom of volgorde geeft een panic, geen stille terugval op de echte klok.
Getest op testDTTD: twee achtergrond-goroutines, sequentiële en gelijktijdige verzoeken, replay identiek (zie PUBLICATIE_PLAN.md).
Aangesloten op replay.py en replay_cluster.py (zie PUBLICATIE_PLAN.md, vervolg 3): de klokstromen en de volgorde komen uit de opname.

Volgorde over meerdere services (replay_cluster.py, `SyncCoord`): gedeelde stappen (`DtrSyncAuto`) krijgen via een coördinator
de opnamevolgorde over alle services heen. Getest met twee services en Redis (zie PUBLICATIE_PLAN.md, vervolg 5).

Inkomende TLS (app6, run_tls.sh): de service praat TLS, de tag-laag legt de klare tekst vast (TAG=1). Getest, zie PUBLICATIE_PLAN.md vervolg 9.

### Bouwen en testen (bg-overlay)

`bg/timepkg/dtr_clock.go` is een uitbreiding van `time_dtr/dtr_clock.go` (zelfde verbindingspad, plus achtergrond-goroutines,
volgorde en een goedkope goroutine-id). Hij heeft de runtime-overlay `bg/runtimepkg/dtr_goid.go` nodig: zonder die regel in de
overlay-json compileert hij niet. De overlay-bestanden staan in `bg/overlay.json` (time + runtime) en `bg/overlay3.json` (ook
net/http); de paden wijzen naar `/root/bgclock` op de VM.

Op de VM (kopie van `bg/` naar `/root/bgclock`): `./build_all.sh` bouwt alle testservices, `./regress_all.sh` draait alles
(PoC 1 en 2, app3-cluster, Redis sequentieel en gelijktijdig, twee en drie services, inkomende TLS) met negatieve controles.
Laatst groen op testDTTD en test2 (kernel 6.12) en testK61 (kernel 6.1), zie PUBLICATIE_PLAN.md vervolg 10.

Kosten per `time.Now()`: niet-gebonden goroutine ongeveer 51 ns (gewone Go: 43 ns), achtergrond-goroutine ongeveer 0,6 µs,
bij opname ongeveer 5 µs (één UDP-bericht per aanroep).
