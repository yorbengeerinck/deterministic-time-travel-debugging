# Cross-host run per taal met de nieuwe recorder: server op test2 (163), client op test (164).
# Resultaten: rec_<taal>_164.bin (client) en rec_<taal>_163.bin (server).
$ErrorActionPreference = "Continue"
$k = "$env:USERPROFILE\.ssh\tracekey"
$proj = "C:\Users\yorbe\Desktop\Deterministische Time-Travel Debugging voor Gedistribueerde Systemen"
$srvIp = "172.16.120.163"; $cliIp = "172.16.120.164"
$o = @("-o", "StrictHostKeyChecking=no", "-i", $k)

$langs = @(
  @{ n = "python"; p = 40601; s = "python3 pydemo.py server 40601 1"; c = "python3 pydemo.py client 40601 3 HOST" },
  @{ n = "perl";   p = 40602; s = "perl perldemo.pl server 40602 1";  c = "perl perldemo.pl client 40602 3 HOST" },
  @{ n = "node";   p = 40603; s = "node nodedemo.js server 40603 1";  c = "node nodedemo.js client 40603 3 HOST" },
  @{ n = "ruby";   p = 40604; s = "ruby rubydemo.rb server 40604 1";  c = "ruby rubydemo.rb client 40604 3 HOST" },
  @{ n = "php";    p = 40605; s = "php phpdemo.php server 40605 1";    c = "php phpdemo.php client 40605 3 HOST" },
  @{ n = "java";   p = 40606; s = "java JavaDemo.java server 40606 1"; c = "java JavaDemo.java client 40606 3 HOST" },
  @{ n = "go";     p = 40607; s = "/root/tgo server 40607 1";          c = "/root/tgo client 40607 3 HOST" },
  @{ n = "c";      p = 40608; s = "/root/tsrv server 40608 1";         c = "/root/tcli client 40608 1 3 HOST" }
)

foreach ($l in $langs) {
    $name = $l.n
    Write-Host "=== $name (poort $($l.p)) ==="
    $srvCmd = $l.s
    $cliCmd = $l.c.Replace("HOST", $srvIp)
    ssh @o "root@$srvIp" "cd /root/rec && rm -f rec_s_$name.bin && (nohup ./recorder rec_s_$name.bin > /dev/null 2>&1 &); sleep 3" 2>&1 | Out-Null
    ssh @o "root@$cliIp" "cd /root/rec && rm -f rec_c_$name.bin && (nohup ./recorder rec_c_$name.bin > /dev/null 2>&1 &); sleep 3" 2>&1 | Out-Null
    ssh @o "root@$srvIp" "cd /root && (nohup timeout 60 $srvCmd > srv_$name.txt 2>&1 &); for i in `$(seq 1 30); do grep -q PIDS srv_$name.txt 2>/dev/null && break; sleep 1; done" 2>&1 | Out-Null
    ssh @o "root@$cliIp" "cd /root && timeout 60 $cliCmd > cli_$name.txt 2>&1; echo cli-exit=`$?" 2>&1
    Start-Sleep -Seconds 2
    ssh @o "root@$srvIp" "pkill -INT -x recorder; sleep 2; true" 2>&1 | Out-Null
    ssh @o "root@$cliIp" "pkill -INT -x recorder; sleep 2; true" 2>&1 | Out-Null
    scp @o "root@${cliIp}:/root/rec/rec_c_$name.bin" "$proj\rec_${name}_164.bin" 2>&1 | Out-Null
    scp @o "root@${srvIp}:/root/rec/rec_s_$name.bin" "$proj\rec_${name}_163.bin" 2>&1 | Out-Null
}
Write-Host "klaar"
