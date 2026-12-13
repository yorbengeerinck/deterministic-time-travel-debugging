# Overhead of the new recorder: 20,000 messages from test (client) to test2 (server).
# Variants: baseline (no recorder), recorder with content, recorder without content (-n).
# Every variant 5 times. Time measured on the client.
$ErrorActionPreference = "Continue"
$k = "$env:USERPROFILE\.ssh\tracekey"
$o = @("-o", "StrictHostKeyChecking=no", "-i", $k)
$srv = "172.16.120.163"; $cli = "172.16.120.164"
$msgs = 200000
$runs = 7
$results = @()

function Run-Once([string]$mode, [int]$port) {
    $rec = $mode -ne "baseline"
    $flag = if ($mode -eq "recorder-n") { "-n " } else { "" }
    if ($rec) {
        ssh @o "root@$srv" "cd /root/rec && (nohup ./recorder $flag/root/rec/bsrv.bin > /dev/null 2>&1 &); sleep 3" 2>&1 | Out-Null
        ssh @o "root@$cli" "cd /root/rec && (nohup ./recorder $flag/root/rec/bcli.bin > /dev/null 2>&1 &); sleep 3" 2>&1 | Out-Null
    }
    ssh @o "root@$srv" "cd /root && (nohup ./tsrv server $port 1 > bsrv.txt 2>&1 &); for i in `$(seq 1 30); do grep -q PIDS bsrv.txt 2>/dev/null && break; sleep 1; done" 2>&1 | Out-Null
    $ms = ssh @o "root@$cli" "cd /root && s=`$(date +%s%N); ./tcli client $port 1 $msgs $srv > bcli.txt 2>&1; e=`$(date +%s%N); echo `$(( (e - s) / 1000000 ))" 2>&1
    ssh @o "root@$srv" "sleep 2; pkill -x tsrv 2>/dev/null; true" 2>&1 | Out-Null
    if ($rec) {
        ssh @o "root@$srv" "pkill -INT -x recorder; sleep 3; true" 2>&1 | Out-Null
        ssh @o "root@$cli" "pkill -INT -x recorder; sleep 3; true" 2>&1 | Out-Null
    }
    return [int]($ms | Select-Object -Last 1)
}

$port = 40200
# alternating: every round runs all variants, so that system drift hits them equally
for ($i = 1; $i -le $runs; $i++) {
    foreach ($mode in "baseline", "recorder", "recorder-n") {
        $port++
        $ms = Run-Once $mode $port
        $results += [pscustomobject]@{ mode = $mode; run = $i; ms = $ms }
        "$mode run $i : $ms ms"
    }
}

foreach ($mode in "baseline", "recorder", "recorder-n") {
    $avg = ($results | Where-Object mode -eq $mode | Measure-Object ms -Average).Average
    "gemiddeld $mode : $([math]::Round($avg,1)) ms"
}
$base = ($results | Where-Object mode -eq "baseline" | Measure-Object ms -Average).Average
foreach ($mode in "recorder", "recorder-n") {
    $avg = ($results | Where-Object mode -eq $mode | Measure-Object ms -Average).Average
    "overhead $mode : $([math]::Round(($avg / $base - 1) * 100, 1)) %"
}
$csv = "$PSScriptRoot\bench_recorder.csv"
$results | Export-Csv -Path $csv -NoTypeInformation
