#!/bin/bash
# Usage: run_exp.sh NAME SERVER_JS N [THREADED]
# One node service (own pid) on port 8601, N concurrent requests, own Redis on 6490.
# In the same run: uvtap (no instrumentation in the app) and node_tag.js as ORACLE, only to measure.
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
