#!/bin/bash
# Gebruik: run_exp.sh NAAM SERVER_JS N [THREADED]
# Eén node-service (eigen pid) op poort 8601, N gelijktijdige verzoeken, eigen Redis op 6490.
# In dezelfde run: uvtap (geen instrumentatie in de app) en node_tag.js als ORAKEL, alleen om te meten.
cd /root/uv_koppeling || exit 1
NAME=$1; JS=$2; N=$3; TH=${4:-0}
redis-cli -p 6490 set stock 10 >/dev/null
redis-cli -p 6490 del stock_pool >/dev/null
python3 label_collect.py 9999 "${NAME}_labels.txt" &
LC=$!
sleep 1
./uvtap > "${NAME}_tap.txt" 2> "${NAME}_tap.err" &
TP=$!
sleep 2
DTR_TAG_ADDR=127.0.0.1:9999 DTR_NOPLAIN=1 THREADED=$TH REDIS_PORT=6490 node --require ./node_tag.js "$JS" 8601 > "${NAME}_node.log" 2>&1 &
A=$!
sleep 1
python3 race_client.py "$N" 127.0.0.1:8601 127.0.0.1:8601
echo "stock na run: $(redis-cli -p 6490 get stock)"
sleep 1
kill $A; sleep 1
kill -INT $TP; sleep 1
kill $LC 2>/dev/null
wc -l "${NAME}_tap.txt" "${NAME}_labels.txt"
