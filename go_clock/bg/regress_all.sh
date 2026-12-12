#!/bin/bash
cd /root/bgclock
./build_all.sh || exit 1
echo "== PoC1";             N=100 ./run_poc.sh 2>&1 | grep identiek
echo "== PoC2";             N=100 ./run_order.sh 2>&1 | grep identiek
echo "== PoC2 concurrent";  N=100 C=4 ./run_order_conc.sh 2>&1 | grep "identiek\|panics"
echo "== app3 cluster";     N=60 ./run_cluster.sh 2>&1 | grep "CLUSTER-REPLAY"
echo "== redis seq";        (cd app4 && N=40 ./run_redis.sh 2>&1 | grep "CLUSTER-REPLAY\|stand van")
echo "== redis threaded";   (cd app4 && THREADED=1 N=40 ./run_redis.sh 2>&1 | grep "CLUSTER-REPLAY\|stand van")
echo "== 2 services";       (cd app5 && N=60 TICKS=100 ./run_multi.sh 2>&1 | grep "CLUSTER-REPLAY\|stand van")
echo "== 3 services";       (cd app5 && SVCS=3 N=60 TICKS=100 ./run_multi_n.sh 2>&1 | grep "CLUSTER-REPLAY\|stand van")
echo "== 2 services conc";  (cd app5 && SVCS=2 N=40 TICKS=100 CONC=1 ./run_multi_n.sh 2>&1 | grep "CLUSTER-REPLAY\|stand van")
echo "== TLS";              (cd app6 && N=40 ./run_tls.sh 2>&1 | grep "CLUSTER-REPLAY")
echo REGRESS_DONE
