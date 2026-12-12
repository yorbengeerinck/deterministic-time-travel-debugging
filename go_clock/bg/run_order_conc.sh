#!/bin/bash
# PoC 2 met gelijktijdige verzoeken (4 clients tegelijk). Draait op testDTTD in /root/bgclock.
cd /root/bgclock || exit 1
N=${N:-100}
C=${C:-4}
TICKS=200
rm -rf rec3 && mkdir rec3

# 1. opname
DTR_BG_DIR=$PWD/rec3 DTR_BG_MODE=rec DTR_ORDER_FILE=$PWD/rec3/order.bin BG_TICKS=$TICKS BG_SLEEP_US=1000 \
  ./app2_dtr 18101 >rec3/rec.out 2>&1 &
P=$!
python3 client2.py 18101 "$N" rec3/bodies.txt "$C" 8
kill $P; wait $P 2>/dev/null

# 2. replay A: andere bg-snelheid, geen pauzes
DTR_BG_DIR=$PWD/rec3 DTR_ORDER_FILE=$PWD/rec3/order.bin BG_TICKS=$TICKS BG_SLEEP_US=3000 \
  ./app2_dtr 18102 >rep3_a.out 2>&1 &
P=$!
python3 client2.py 18102 "$N" rep3_a.txt "$C" 0
kill $P; wait $P 2>/dev/null

# 3. replay B: nog een bg-snelheid, pauzes. Zelfde aantal client-threads als de opname: de sleutel-naar-thread-
#    verdeling bepaalt in welke volgorde verzoeken binnenkomen, en die moet bij replay gelijk zijn.
DTR_BG_DIR=$PWD/rec3 DTR_ORDER_FILE=$PWD/rec3/order.bin BG_TICKS=$TICKS BG_SLEEP_US=50 \
  ./app2_dtr 18103 >rep3_b.out 2>&1 &
P=$!
python3 client2.py 18103 "$N" rep3_b.txt "$C" 5
kill $P; wait $P 2>/dev/null

# 4. negatieve controle: geen globale volgorde
DTR_BG_DIR=$PWD/rec3 BG_TICKS=$TICKS BG_SLEEP_US=1000 \
  ./app2_dtr 18104 >rep3_noorder.out 2>&1 &
P=$!
python3 client2.py 18104 "$N" rep3_noorder.txt "$C" 0
kill $P; wait $P 2>/dev/null

echo "--- opname (eerste 2 regels):"; head -2 rec3/bodies.txt
for r in rep3_a rep3_b rep3_noorder; do
  same=$(paste -d'\n' rec3/bodies.txt $r.txt | paste - - | awk -F'\t' '$1==$2{c++} END{print c+0}')
  echo "$r: $same van $N identiek aan opname"
done
echo "--- replay-uitgeput-controle (replay met meer verzoeken dan de opname):"
DTR_BG_DIR=$PWD/rec3 DTR_ORDER_FILE=$PWD/rec3/order.bin BG_TICKS=$TICKS BG_SLEEP_US=1000 \
  ./app2_dtr 18105 >rep3_extra.out 2>&1 &
P=$!
python3 client2.py 18105 "$N" /dev/null "$C" 0 2>/dev/null
python3 client2.py 18105 1 /dev/null 1 0 2>/dev/null
sleep 1
grep -c "panic" rep3_extra.out | sed 's/^/panics in serverlog: /'
kill $P; wait $P 2>/dev/null
