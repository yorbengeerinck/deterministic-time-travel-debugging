# Deterministische Time-Travel Debugging voor Gedistribueerde Systemen

## Het probleem

Bij microservices en asynchrone event-streams is een race condition of Heisenbug
nog altijd handwerk. `rr` (record and replay) is perfect voor een lokaal Linux-proces,
maar zodra een transactie over vijf services, een message broker en een database
loopt, zie je niet meer welk bericht wanneer waar aankwam. Elke service heeft zijn
eigen klok, zijn eigen threads en zijn eigen volgorde van netwerkberichten.

## Wat dit project bouwt

Een prototype van het kernprincipe: **alle niet-determinisme loopt via een
simulator**, zodat een run met dezelfde seed en code altijd bit-voor-bit hetzelfde
verloopt. Dan kun je een crash opnemen, opnieuw afspelen en er stap voor stap
doorheen spoelen. Het prototype is pure Python (standaardbibliotheek, geen
afhankelijkheden).

Het bestaat uit drie lagen:

1. **Deterministische runtime** (`dtr.py`, klasse `Simulation`): een virtuele klok,
   een event-queue met totale volgorde, een enkele RNG voor latentie en random,
   en alle berichten als events. Geen echte threads, sockets of wandklok.
2. **Opname en replay** (`save`, `load`, `replay`): elke stap wordt een entry in de
   trace. Een opname is een JSON-bestand met seed, scenario, hash en de volledige
   trace. Bij replay wordt elke stap vergeleken met de opname. Een afwijking geeft
   een `DivergenceError` op de exacte stap, wat betekent dat de code of het scenario
   veranderd is.
3. **Time-travel** (`goto`, `back`): de simulator maakt checkpoints (snapshot van
   state, queue en RNG). `goto(n)` herstelt de dichtstbijzijnde checkpoint en speelt
   de rest opnieuw af. `back()` is `goto(n - 1)`. Een invariant stopt de run op de
   eerste stap waar de correctheid breekt.

### Waarom dit de Heisenbug oplost

Tracing en checkpoints gebruiken de RNG niet en veranderen de timing niet. Daarom
geeft een run met een checkpoint op elke stap exact dezelfde trace als een run zonder
checkpoints. De demo en de tests controleren dat. Met een gewone debugger verandert
de timing van het proces zelf en verdwijnt de race. Hier is de timing een onderdeel
van de seed.

## Bestanden

| Bestand | Inhoud |
|---|---|
| `dtr.py` | De simulator: scheduling, checkpoints, goto, opname en replay |
| `scenario.py` | Voorbeeld: orders lopen over coordinator, inventory en payments, met een bewuste race |
| `demo.py` | Zoekt falende seeds, neemt op, speelt na, spoelt terug en controleert de determinisme |
| `test_dtr.py` | Tests voor determinisme, time-travel en replay |

## Draaien

Tests:

```powershell
python -m unittest test_dtr -v
```

Demo:

```powershell
python demo.py
```

De demo schrijft `opname_seed0.json` weg in deze map.

## Voorbeelduitkomst

```
137 van 300 seeds tonen de race
  seed 0: stap 19: o2 is committed maar niet actief bij payments
...
Replay identiek: crash opnieuw op stap 19
Zelfde trace met dichte en zonder checkpoints: True
```

De race zit in de coordinator: als de timeout van een order afloopt en de late
`ok` van een deelnemer daarna binnenkomt, wordt de order van `failed` naar
`committed` gezet, terwijl de compensatie al is verstuurd. De time-travel-uitvoer
van de demo laat precies zien welk bericht op welke stap de volgorde omdraait.

## Wat het prototype niet doet

- **Geen echte processen.** Services moeten geschreven zijn tegen de simulatie-API
  (`send`, `timer`, `rng`). Dat is de FoundationDB-aanpak: alle I/O loopt via een
  interface die de simulator kan vervangen.
- **Geen faults.** Message drops, duplicaten, partities en crashes zijn makkelijk toe
  te voegen via de RNG in `send()`, maar zijn bewust nog niet gebouwd.
- **Geen opname van externe input.** Berichten van buiten de simulatie kunnen nu
  alleen via `initial` worden meegegeven.
- **Geen schaal.** De volledige state zit in het geheugen en checkpoints zijn
  deepcopies. Voor grote state is dat traag.
- **Geen UI.** Debuggen gebeurt via de Python-API of via de uitvoer van `demo.py`.

## Het productiepad: eBPF en kernelniveau

Het prototype bewijst het principe (opname, replay, time-travel, Heisenbug-vrij
loggen). De eBPF-recorder uit het oorspronkelijke idee is **niet gebouwd**. Dat kon
ik hier niet testen: Windows heeft geen Linux-kernel en er is geen `bpftrace`
beschikbaar.

Wat eBPF wel en niet kan:

- **Wel:** netwerk-I/O en syscalls observeren via tracepoints, kprobes en uprobes
  op `send`/`recv`. Zo leg je vast welke bytes wanneer over de draad gingen.
- **Niet:** de scheduling van threads of processen vastzetten. Replay van gewone,
  niet-deterministische code faalt dan op thread-interleavings.
- **Vallen:** `clock_gettime` loopt via de vDSO en maakt geen syscall. Een syscall-filter
  ziet die tijdsbronnen dus niet. Je hebt uprobes op de vDSO nodig, of een
  time-namespace of `LD_PRELOAD` in een testomgeving.
- **Waarom rr werkt:** rr legt elke instructie en elk niet-deterministisch resultaat
  op een machine vast via ptrace en performance counters. Voor meerdere machines
  bestaat die aanpak niet zomaar.

Realistische route in drie stappen:

1. **Eén proces:** gebruik rr of een vergelijkbare aanpak.
2. **Meerdere services:** neem op aan de grenzen (netwerk, klok, random) met eBPF,
   en speel de services opnieuw af met vervangen I/O, zoals in dit prototype, gevoed
   door de opname.
3. **Volledig deterministisch:** een deterministische hypervisor (zoals Antithesis)
   of een verplichte simulatie-SDK voor de services.

## Vervolgstappen

- Faults toevoegen: drops, duplicaten, partities, crash en restart.
- Een proxy die echte HTTP- of gRPC-berichten opneemt en in de simulator afspeelt.
- Een eBPF-proof-of-concept op Linux: uprobes op een echte service, opname van
  send, recv en de klok.
- Een herschrijving in Rust voor snelheid, zoals TigerBeetle die aanpakt.
