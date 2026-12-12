#!/bin/bash
# cs.sh: SSL-over-channel uitgaand: opname (10 verzoeken) en replay met de kernel-recorder
cd /root/javatls
JF="--add-exports java.base/jdk.internal.org.objectweb.asm=ALL-UNNAMED --add-opens java.base/java.net=ALL-UNNAMED --add-opens java.base/java.io=ALL-UNNAMED --add-opens java.base/sun.nio.ch=ALL-UNNAMED --add-opens java.base/sun.security.ssl=ALL-UNNAMED -Djava.net.preferIPv4Stack=true -javaagent:/root/javatls/agent/dtr-agent.jar -Djavax.net.ssl.trustStore=/root/javatls/ts.p12 -Djavax.net.ssl.trustStorePassword=changeit"
rm -f cs.bin cs.bin.clock
/root/replay/recorder -p java cs.bin > cs.err 2>&1 &
RC=$!
sleep 2
java -Djavax.net.ssl.keyStore=ks.p12 -Djavax.net.ssl.keyStorePassword=changeit -cp . Dep 7620 >/dev/null 2>&1 &
DP=$!
sleep 2
LD_PRELOAD=/root/replay/replay_clock.so RECORD_CLOCK_FILE=/root/javatls/cs.bin.clock DEP_PORT=7620 DTR_TAG_ADDR=127.0.0.1:9 java $JF -cp . ChanSSL 8720 >/dev/null 2>cs_svc.err &
SV=$!
sleep 3
OK=0
for i in $(seq 1 10); do
  R=$(timeout 15 bash -c "exec 3<>/dev/tcp/127.0.0.1/8720; printf 'GET /?k$i HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n' >&3; cat <&3" | tr -d '\r')
  case "$R" in *"R +OK SET k$i"*) OK=$((OK+1));; esac
done
echo "opname goed: $OK/10"
kill $SV; sleep 1; kill $DP 2>/dev/null
kill -INT $RC; while kill -0 $RC 2>/dev/null; do sleep 0.5; done
echo "svc-stderr:"; head -3 cs_svc.err
PID=$(python3 -I -c "
import sys; sys.path.insert(0, '/root/replay')
from recfile import read_bin
import collections
c = collections.Counter(e['pid'] for e in read_bin('cs.bin') if e['pid'] != 0)
print(c.most_common(1)[0][0])")
echo "pid=$PID DTRTAG=$(python3 -I -c "
import sys; sys.path.insert(0, '/root/replay')
from recfile import read_bin
print(sum(e['data'].startswith(b'DTRTAG') for e in read_bin('cs.bin')))")"
TLS_CERT=/root/tls_go_java/certs/cert.pem TLS_KEY=/root/tls_go_java/certs/key.pem timeout 300 python3 /root/replay/replay.py cs.bin --pid $PID --port 7621 --shim /root/replay/replay_clock.so \
  --env "TLS_CERT=/root/tls_go_java/certs/cert.pem" --env "TLS_KEY=/root/tls_go_java/certs/key.pem" \
  --env "DEP_PORT={stub}" --cmd "java --add-exports java.base/jdk.internal.org.objectweb.asm=ALL-UNNAMED --add-opens java.base/java.net=ALL-UNNAMED --add-opens java.base/java.io=ALL-UNNAMED --add-opens java.base/sun.nio.ch=ALL-UNNAMED --add-opens java.base/sun.security.ssl=ALL-UNNAMED -Djava.net.preferIPv4Stack=true -javaagent:/root/javatls/agent/dtr-agent.jar -Djavax.net.ssl.trustStore=/root/javatls/ts.p12 -Djavax.net.ssl.trustStorePassword=changeit -cp /root/javatls ChanSSL {port}" 2>&1 | tail -8
