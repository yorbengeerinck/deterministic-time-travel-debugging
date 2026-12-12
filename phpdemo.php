<?php
// Testdienst in PHP. Gebruik:
//   php phpdemo.php server PORT CONNS
//   php phpdemo.php client PORT MSGS HOST
$mode = $argv[1] ?? '';
$port = $argv[2] ?? '';
$a    = $argv[3] ?? '';
$host = $argv[4] ?? '';

if ($mode === 'server') {
    $conns = (int)$a;
    $srv = stream_socket_server("tcp://0.0.0.0:$port", $errno, $errstr);
    if (!$srv) { fwrite(STDERR, "listen: $errstr\n"); exit(1); }
    echo "PIDS server=" . getmypid() . "\n";
    fflush(STDOUT);
    for ($i = 0; $i < $conns; $i++) {
        $c = stream_socket_accept($srv);
        while (($chunk = fread($c, 1024)) !== false && $chunk !== '') { }
        fclose($c);
    }
    fclose($srv);
} elseif ($mode === 'client') {
    $msgs = (int)$a;
    $s = stream_socket_client("tcp://$host:$port", $errno, $errstr);
    if (!$s) { fwrite(STDERR, "connect: $errstr\n"); exit(1); }
    echo "PIDS client=" . getmypid() . "\n";
    fflush(STDOUT);
    for ($j = 0; $j < $msgs; $j++) { fwrite($s, "p bericht $j"); }
    fwrite($s, str_repeat('x', 200));
    fclose($s);
    echo "klaar: 1 client, $msgs berichten\n";
} else {
    fwrite(STDERR, "gebruik: php phpdemo.php server PORT CONNS | client PORT MSGS HOST\n");
    exit(2);
}
