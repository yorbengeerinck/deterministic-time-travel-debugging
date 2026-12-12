<?php
// Zelfde race als race_app.py, onder php-fpm: elk verzoek in een worker, met een eigen Redis-verbinding.
$redis = stream_socket_client("tcp://" . (getenv("REDIS_HOST") ?: "127.0.0.1") . ":" . (getenv("REDIS_PORT") ?: "6379"));
function cmd(...$a) {
    global $redis;
    $s = "*" . count($a) . "\r\n";
    foreach ($a as $x) $s .= "$" . strlen((string)$x) . "\r\n" . $x . "\r\n";
    fwrite($redis, $s);
    $head = fgets($redis);
    return ($head[0] === "$" && substr($head, 0, 3) !== "$-1") ? rtrim(fgets($redis)) : "";
}

$stock = (int)cmd("GET", "stock");
$body = "sold-out";
if ($stock > 0) {
    usleep(5000); // bewust venster: een andere worker leest nu dezelfde waarde
    cmd("SET", "stock", $stock - 1);
    $body = "ok";
}
header("X-Date: " . gmdate("D, d M Y H:i:s") . " GMT");
header("Content-Length: " . strlen($body));
echo $body;
