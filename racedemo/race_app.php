<?php
// Zelfde race als race_app.py, in PHP en zonder libraries (rauwe RESP). Gebruik: php race_app.php PORT
// THREADED: PHP-CLI heeft geen threads, dus een proces per verzoek (pcntl_fork), elk met zijn eigen Redis-verbinding
// REDIS_TLS=1: TLS naar Redis; TLS_CERT=pem: zelf HTTPS spreken (alleen testcertificaten, dus niet controleren)
function connect() {
    $scheme = getenv("REDIS_TLS") ? "tls" : "tcp";
    $ctx = stream_context_create(["ssl" => ["verify_peer" => false, "verify_peer_name" => false]]);
    return stream_socket_client("$scheme://" . (getenv("REDIS_HOST") ?: "127.0.0.1") . ":" . (getenv("REDIS_PORT") ?: "6379"),
                                $errno, $errstr, 10, STREAM_CLIENT_CONNECT, $ctx);
}
$forked = getenv("THREADED") !== false;
$redis = $forked ? null : connect();
if ($forked) pcntl_signal(SIGCHLD, SIG_IGN);
function cmd(...$a) {
    global $redis;
    $s = "*" . count($a) . "\r\n";
    foreach ($a as $x) $s .= "$" . strlen((string)$x) . "\r\n" . $x . "\r\n";
    fwrite($redis, $s);
    $head = fgets($redis);
    return ($head[0] === "$" && substr($head, 0, 3) !== "$-1") ? rtrim(fgets($redis)) : "";
}

$cert = getenv("TLS_CERT");
$server = stream_socket_server("tcp://0.0.0.0:" . $argv[1], $errno, $errstr,
                               STREAM_SERVER_BIND | STREAM_SERVER_LISTEN,
                               stream_context_create($cert ? ["ssl" => ["local_cert" => $cert]] : []));
while (true) { // één verzoek tegelijk, de race zit tussen A en B
    $c = @stream_socket_accept($server, -1);
    if (!$c) continue;
    if ($forked) {
        if (pcntl_fork() > 0) { fclose($c); continue; }
        $redis = connect();
    }
    // TLS pas na de fork: anders stuurt de fclose() van de ouder de TLS-afsluiting voor het kind
    if ($cert && !stream_socket_enable_crypto($c, true, STREAM_CRYPTO_METHOD_TLS_SERVER)) {
        if ($forked) exit(1);
        continue;
    }
    fread($c, 4096);
    $stock = (int)cmd("GET", "stock");
    $body = "sold-out";
    if ($stock > 0) {
        usleep(5000); // bewust venster: de andere service leest nu dezelfde waarde
        cmd("SET", "stock", $stock - 1);
        $body = "ok";
    }
    $date = gmdate("D, d M Y H:i:s") . " GMT";
    fwrite($c, "HTTP/1.1 200 OK\r\nDate: $date\r\nContent-Length: " . strlen($body) . "\r\nConnection: close\r\n\r\n$body");
    fclose($c);
    if ($forked) exit(0);
}
