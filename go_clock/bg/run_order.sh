#!/bin/bash
# PoC 2: twee achtergrond-goroutines met gedeelde lijst, globale volgorde via time.DtrSync.
# Draait op testDTTD in /root/bgclock (app2_dtr = met overlay, app2_plain = zonder overlay).
cd /root/bgclock || exit 1
N=${N:-100}
TICKS=200
rm -rf rec2 && mkdir rec2

# 1. opname met pauzes bij de client; de volgorde van de beurten gaat naar rec2/order.bin
DTR_BG_DIR=$PWD/rec2 DTR_BG_MODE=rec DTR_ORDER_FILE=$PWD/rec2/order.bin BG_TICKS=$TICKS BG_SLEEP_US=1000 \
  ./app2_dtr 18091 >rec2/rec.out 2>&1 &
P=$!
python3 client.py 18091 "$N" rec2/bodies.txt 8
kill $P; wait $P 2>/dev/null

# 2. replay A: andere bg-snelheid, geen pauzes bij de client
DTR_BG_DIR=$PWD/rec2 DTR_ORDER_FILE=$PWD/rec2/order.bin BG_TICKS=$TICKS BG_SLEEP_US=3000 \
  ./app2_dtr 18092 >rep2_a.out 2>&1 &
P=$!
python3 client.py 18092 "$N" rep2_a.txt 0
kill $P; wait $P 2>/dev/null

# 3. replay B: nog een bg-snelheid, pauzes bij de client
DTR_BG_DIR=$PWD/rec2 DTR_ORDER_FILE=$PWD/rec2/order.bin BG_TICKS=$TICKS BG_SLEEP_US=50 \
  ./app2_dtr 18093 >rep2_b.out 2>&1 &
P=$!
python3 client.py 18093 "$N" rep2_b.txt 5
kill $P; wait $P 2>/dev/null

# 4. negatieve controle: klokstromen per goroutine wel, maar geen globale volgorde
DTR_BG_DIR=$PWD/rec2 BG_TICKS=$TICKS BG_SLEEP_US=1000 \
  ./app2_dtr 18094 >rep2_noorder.out 2>&1 &
P=$!
python3 client.py 18094 "$N" rep2_noorder.txt 0
kill $P; wait $P 2>/dev/null

# 5. negatieve controle: zonder overlay (echte klok, geen volgorde)
BG_TICKS=$TICKS BG_SLEEP_US=1000 ./app2_plain 18095 >rep2_plain.out 2>&1 &
P=$!
python3 client.py 18095 "$N" rep2_plain.txt 0
kill $P; wait $P 2>/dev/null

echo "--- opname (eerste 2 regels):"; head -2 rec2/bodies.txt
for r in rep2_a rep2_b rep2_noorder rep2_plain; do
  same=$(paste -d'\n' rec2/bodies.txt $r.txt | paste - - | awk -F'\t' '$1==$2{c++} END{print c+0}')
  echo "$r: $same van $N identiek aan opname"
done
