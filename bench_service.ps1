# Overhead van de recorder op een echte service: HTTP-server met werk per verzoek.
# Server: test2 (172.16.120.163). Client: test (172.16.120.164). N = 2000 verzoeken, elk nieuwe verbinding.
# Varianten: baseline (geen recorder) en recorder (inhoud aan) op de server. 5 runs per variant.
$ErrorActionPreference = "Continue"
$k = "$env:USERPROFILE\.ssh\tracekey"
$o = @("-o", "StrictHostKeyChecking=no", "-i", $k)
$srv = "172.16.120.163"; $cli = "172.16.120.164"
$n = 2000
$runs = 15
$results = @()

function Run-Once([string]$mode, [int]$port) {
    $rec = $mode -eq "recorder"
    if ($rec) {
        ssh @o "root@$srv" "cd /root/rec && rm -f svc.bin && (nohup ./recorder svc.bin > /dev/null 2>&1 &); sleep 3" 2>&1 | Out-Null
    }
    ssh @o "root@$srv" "cd /root && (nohup python3 svc_http.py $port > svc_$port.txt 2>&1 &); for i in `$(seq 1 30); do grep -q PIDS svc_$port.txt 2>/dev/null && break; sleep 1; done" 2>&1 | Out-Null
    $ms = ssh @o "root@$cli" "cd /root && python3 bench_http.py $srv $port $n" 2>&1
    ssh @o "root@$srv" "pkill -f '[s]vc_http.py $port'; sleep 1; true" 2>&1 | Out-Null
    if ($rec) {
        ssh @o "root@$srv" "pkill -INT -x recorder; sleep 3; true" 2>&1 | Out-Null
    }
    return [double]($ms | Select-Object -Last 1)
}

$port = 41000
# om en om: baseline en recorder wisselen per run, zodat systeemdrift beide groepen gelijk raakt
for ($i = 1; $i -le $runs; $i++) {
    foreach ($mode in "baseline", "recorder") {
        $port++
        $ms = Run-Once $mode $port
        $results += [pscustomobject]@{ mode = $mode; run = $i; ms = $ms }
        "$mode run $i : $ms ms"
    }
}

$base = ($results | Where-Object mode -eq "baseline" | Measure-Object ms -Average).Average
$rec = ($results | Where-Object mode -eq "recorder" | Measure-Object ms -Average).Average
"gemiddeld baseline: $([math]::Round($base,1)) ms"
"gemiddeld recorder: $([math]::Round($rec,1)) ms"
"overhead: $([math]::Round(($rec / $base - 1) * 100, 1)) %"
$csv = "C:\Users\yorbe\Desktop\Deterministische Time-Travel Debugging voor Gedistribueerde Systemen\bench_service.csv"
$results | Export-Csv -Path $csv -NoTypeInformation
