#!/bin/sh
# Race met PostgreSQL als afhankelijkheid, in een tijdelijke cluster op poort 5499 (trust, alleen localhost).
# Gebruik als root (in /root/replay): sh rec_pg.sh   (N=200 voor meer verzoeken; TLS=1: de services praten bij de opname TLS met PostgreSQL)
BIN=$(ls -d /usr/lib/postgresql/*/bin | tail -1)
DATA=/tmp/pg_race
Q="psql -h 127.0.0.1 -p 5499 -U postgres -qtAc"
[ -d $DATA ] || su postgres -c "$BIN/initdb -A trust -D $DATA" >/dev/null
SSL=""
if [ -n "$TLS" ]; then # eigen testcertificaat, alleen voor deze tijdelijke cluster
  [ -f $DATA/server.key ] || su postgres -c "openssl req -x509 -newkey rsa:2048 -nodes -days 7 -subj /CN=localhost -keyout $DATA/server.key -out $DATA/server.crt" 2>/dev/null
  SSL="-c ssl=on"
  export DEP_SSL=require
else
  SSL="-c ssl=off"
fi
su postgres -c "$BIN/pg_ctl -D $DATA -o '-p 5499 $SSL -c listen_addresses=127.0.0.1 -c unix_socket_directories=/tmp' -l /tmp/pg_race.log -w start" >/dev/null
$Q "CREATE TABLE IF NOT EXISTS stock (n int)"
$Q "TRUNCATE stock" && $Q "INSERT INTO stock VALUES (10)"
./recorder race_pg.bin 2>rec_pg.err & REC=$!
sleep 2
python3 race_pg.py 8001 >/dev/null 2>&1 & A=$!
python3 race_pg.py 8002 >/dev/null 2>&1 & B=$!
sleep 2
python3 race_client.py "${N:-30}" 127.0.0.1:8001 127.0.0.1:8002
echo "stand na opname: $($Q 'SELECT n FROM stock')"
kill $A $B
unset DEP_SSL # replay: de services praten in klare tekst met de proxy of de stub
sleep 1
kill -INT $REC
wait $REC
cat rec_pg.err
echo "--- cluster-replay postgres"
timeout 200 python3 replay_cluster.py race_pg.bin --service "$A=python3 race_pg.py {port}" --service "$B=python3 race_pg.py {port}" \
  --dep-pid "$(head -1 $DATA/postmaster.pid)" --dep 127.0.0.1:5499 --dep-env DEP_PORT --mask 'K\x00\x00\x00\x0c.{8}' --init "$Q 'UPDATE stock SET n = 10'" --check "$Q 'SELECT n FROM stock'" --shim ./replay_clock.so
echo "--- replay van service A alleen"
timeout 200 python3 replay.py race_pg.bin --pid $A --cmd "python3 race_pg.py {port}" --env "DEP_PORT={stub}" --shim ./replay_clock.so
su postgres -c "$BIN/pg_ctl -D $DATA -w stop" >/dev/null
