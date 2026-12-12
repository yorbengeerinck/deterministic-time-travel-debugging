# Cross-host run per taal: server op test2 (172.16.120.163), client op test (172.16.120.164).
# Tracer (trace_sys.bt) draait op beide hosts. Resultaten: xhost_<taal>_164.txt (client) en xhost_<taal>_163.txt (server).
$ErrorActionPreference = "Continue"
$k = "$env:USERPROFILE\.ssh\tracekey"
$proj = "C:\Users\yorbe\Desktop\Deterministische Time-Travel Debugging voor Gedistribueerde Systemen"
$srvIp = "172.16.120.163"; $cliIp = "172.16.120.164"
$o = @("-o", "StrictHostKeyChecking=no", "-i", $k)

$files = "tcpdemo.c", "trace_sys.bt", "pydemo.py", "perldemo.pl", "nodedemo.js", "rubydemo.rb", "phpdemo.php", "JavaDemo.java"
foreach ($ip in $srvIp, $cliIp) {
    foreach ($f in $files) { scp @o "$proj\$f" "root@${ip}:/root/" 2>&1 | Out-Null }
    scp @o -r "$proj\godemo" "root@${ip}:/root/" 2>&1 | Out-Null
    ssh @o "root@$ip" 'cd /root/godemo && go build -o /root/tgo . && cd /root && gcc -O0 -pthread -o tsrv tcpdemo.c && cp tsrv tcli && echo bouwen-ok' 2>&1
}

# taal, poort, server-commando, client-commando (HOST wordt ingevuld)
$langs = @(
  @{ n = "python"; p = 39801; s = "python3 pydemo.py server 39801 1"; c = "python3 pydemo.py client 39801 3 HOST" },
  @{ n = "perl";   p = 39802; s = "perl perldemo.pl server 39802 1";  c = "perl perldemo.pl client 39802 3 HOST" },
  @{ n = "node";   p = 39803; s = "node nodedemo.js server 39803 1";  c = "node nodedemo.js client 39803 3 HOST" },
  @{ n = "ruby";   p = 39804; s = "ruby rubydemo.rb server 39804 1";  c = "ruby rubydemo.rb client 39804 3 HOST" },
  @{ n = "php";    p = 39805; s = "php phpdemo.php server 39805 1";    c = "php phpdemo.php client 39805 3 HOST" },
  @{ n = "java";   p = 39806; s = "java JavaDemo.java server 39806 1"; c = "java JavaDemo.java client 39806 3 HOST" },
  @{ n = "go";     p = 39807; s = "/root/tgo server 39807 1";          c = "/root/tgo client 39807 3 HOST" },
  @{ n = "c";      p = 39808; s = "/root/tsrv server 39808 1";         c = "/root/tcli client 39808 1 3 HOST" }
)

foreach ($l in $langs) {
    $name = $l.n; $p = $l.p
    Write-Host "=== $name (poort $p) ==="
    $srvCmd = $l.s
    $cliCmd = $l.c.Replace("HOST", $srvIp)
    # tracers starten vóór de diensten
    ssh @o "root@$srvIp" "cd /root && rm -f trace.txt && (nohup timeout -s INT 90 bpftrace trace_sys.bt > trace.txt 2>&1 &); sleep 5" 2>&1 | Out-Null
    ssh @o "root@$cliIp" "cd /root && rm -f trace.txt && (nohup timeout -s INT 90 bpftrace trace_sys.bt > trace.txt 2>&1 &); sleep 5" 2>&1 | Out-Null
    # server (wacht op PIDS-regel), daarna client
    ssh @o "root@$srvIp" "cd /root && (nohup timeout 60 $srvCmd > srv_$name.txt 2>&1 &); for i in `$(seq 1 30); do grep -q PIDS srv_$name.txt 2>/dev/null && break; sleep 1; done" 2>&1 | Out-Null
    ssh @o "root@$cliIp" "cd /root && timeout 60 $cliCmd > cli_$name.txt 2>&1; echo cli-exit=`$?" 2>&1
    Start-Sleep -Seconds 3
    # tracers stoppen en resultaten ophalen
    ssh @o "root@$srvIp" "pkill -INT -x bpftrace; sleep 3; true" 2>&1 | Out-Null
    ssh @o "root@$cliIp" "pkill -INT -x bpftrace; sleep 3; true" 2>&1 | Out-Null
    scp @o "root@${cliIp}:/root/trace.txt" "$proj\xhost_${name}_164.txt" 2>&1 | Out-Null
    scp @o "root@${srvIp}:/root/trace.txt" "$proj\xhost_${name}_163.txt" 2>&1 | Out-Null
    ssh @o "root@$srvIp" "cat /root/srv_$name.txt" 2>&1 | Select-Object -First 2
}
Write-Host "klaar"
