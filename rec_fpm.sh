#!/bin/sh
# Race met twee php-fpm-services achter een tijdelijke nginx (8001 -> 9001, 8002 -> 9002). De scripts moeten in
# /root/replay staan. Gebruik (als root): sh rec_fpm.sh
OUT=race_fpm.bin
cat > /tmp/nginx_race.conf <<END
daemon off;
user root;
pid /tmp/nginx_race.pid;
error_log /tmp/nginx_race.log;
events {}
http {
  access_log off;
$(for n in 1 2; do echo "  server { listen 800$n; location / { include /etc/nginx/fastcgi_params;
    fastcgi_param SCRIPT_FILENAME /root/replay/racedemo/race_fpm.php; fastcgi_pass 127.0.0.1:900$n; } }"; done)
}
END
# KLOKOP=1: de services draaien ook bij de opname met de shim, die elke kloklezing bewaart in $OUT.clock
rm -f "$OUT.clock"
if [ -n "$KLOKOP" ]; then PRE="env LD_PRELOAD=$PWD/replay_clock.so RECORD_CLOCK_FILE=$PWD/$OUT.clock"; fi
redis-cli set stock 10 >/dev/null
./recorder $OUT 2>rec_fpm.err & REC=$!
sleep 2
$PRE sh fpm.sh 9001 & A=$!
$PRE sh fpm.sh 9002 & B=$!
nginx -c /tmp/nginx_race.conf & N_=$!
sleep 3
python3 race_client.py "${N:-30}" 127.0.0.1:8001 127.0.0.1:8002
echo "stand na opname: $(redis-cli get stock)"
kill $A $B $N_
sleep 2
kill -INT $REC
wait $REC
cat rec_fpm.err
RPID=$(redis-cli info server | sed -n 's/^process_id:\([0-9]*\).*/\1/p')
for SHIM in "--shim ./replay_clock.so" ""; do
  echo "--- cluster-replay php-fpm $SHIM"
  timeout 200 python3 replay_cluster.py $OUT --concurrent --dep-pid "$RPID" --service "$A=sh fpm.sh {port}" --service "$B=sh fpm.sh {port}" \
    --dep 127.0.0.1:6379 --dep-env REDIS_PORT --init "redis-cli set stock 10" --check "redis-cli get stock" $SHIM
done
echo "--- replay van service A alleen"
timeout 200 python3 replay.py $OUT --match inhoud --pid $A --cmd "sh fpm.sh {port}" --env "REDIS_PORT={stub}" --shim ./replay_clock.so
