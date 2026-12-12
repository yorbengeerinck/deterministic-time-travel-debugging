# Overhead-meting: 20.000 berichten van test (client, 172.16.120.164) naar test2 (server, 172.16.120.163).
# Baseline (zonder tracer) versus met trace_sys.bt op beide hosts. Elke variant 5 keer.
$ErrorActionPreference = "Continue"
$k = "$env:USERPROFILE\.ssh\tracekey"
$o = @("-o", "StrictHostKeyChecking=no", "-i", $k)
$srv = "172.16.120.163"; $cli = "172.16.120.164"
$msgs = 20000
$tracer = if ($env:TRACER) { $env:TRACER } else { "trace_light.bt" }
$runs = 5
$results = @()

function Run-Once([string]$mode, [int]$port) {
    $traced = $mode -eq "traced"
    if ($traced) {
        ssh @o "root@$srv" "cd /root && (nohup timeout -s INT 200 bpftrace $tracer > /dev/null 2>&1 &); sleep 4" 2>&1 | Out-Null
        ssh @o "root@$cli" "cd /root && (nohup timeout -s INT 200 bpftrace $tracer > /dev/null 2>&1 &); sleep 4" 2>&1 | Out-Null
    }
    ssh @o "root@$srv" "cd /root && (nohup ./tsrv server $port 1 > bsrv.txt 2>&1 &); for i in `$(seq 1 30); do grep -q PIDS bsrv.txt 2>/dev/null && break; sleep 1; done" 2>&1 | Out-Null
    $ms = ssh @o "root@$cli" "cd /root && s=`$(date +%s%N); ./tcli client $port 1 $msgs $srv > bcli.txt 2>&1; e=`$(date +%s%N); echo `$(( (e - s) / 1000000 ))" 2>&1
    ssh @o "root@$srv" "sleep 2; pkill -x tsrv 2>/dev/null; true" 2>&1 | Out-Null
    if ($traced) {
        ssh @o "root@$srv" "pkill -INT -x bpftrace; sleep 3; true" 2>&1 | Out-Null
        ssh @o "root@$cli" "pkill -INT -x bpftrace; sleep 3; true" 2>&1 | Out-Null
    }
    return [int]($ms | Select-Object -Last 1)
}

$port = 39900
foreach ($mode in "baseline", "traced") {
    for ($i = 1; $i -le $runs; $i++) {
        $port++
        $ms = Run-Once $mode $port
        $results += [pscustomobject]@{ mode = $mode; run = $i; ms = $ms }
        "$mode run $i : $ms ms"
    }
}

$base = ($results | Where-Object mode -eq "baseline" | Measure-Object ms -Average).Average
$tr = ($results | Where-Object mode -eq "traced" | Measure-Object ms -Average).Average
"gemiddelde baseline: $([math]::Round($base,1)) ms"
"gemiddelde traced:   $([math]::Round($tr,1)) ms"
"overhead: $([math]::Round(($tr / $base - 1) * 100, 1)) %"
$csv = "C:\Users\yorbe\Desktop\Deterministische Time-Travel Debugging voor Gedistribueerde Systemen\bench_overhead_" + ($tracer -replace ".bt$","") + ".csv"
$results | Export-Csv -Path $csv -NoTypeInformation
