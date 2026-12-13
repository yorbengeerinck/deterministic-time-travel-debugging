#!/bin/bash
# PoC 2: two background goroutines with a shared list, global order through time.DtrSync.
# Runs on the test machine in /root/bgclock (app2_dtr = with overlay, app2_plain = without overlay).
cd /root/bgclock || exit 1
N=${N:-100}
TICKS=200
rm -rf rec2 && mkdir rec2

# 1. recording with pauses at the client; the order of the turns goes to rec2/order.bin
DTR_BG_DIR=$PWD/rec2 DTR_BG_MODE=rec DTR_ORDER_FILE=$PWD/rec2/order.bin BG_TICKS=$TICKS BG_SLEEP_US=1000 \
  ./app2_dtr 18091 >rec2/rec.out 2>&1 &
P=$!
python3 client.py 18091 "$N" rec2/bodies.txt 8
kill $P; wait $P 2>/dev/null

# 2. replay A: other bg speed, no pauses at the client
DTR_BG_DIR=$PWD/rec2 DTR_ORDER_FILE=$PWD/rec2/order.bin BG_TICKS=$TICKS BG_SLEEP_US=3000 \
  ./app2_dtr 18092 >rep2_a.out 2>&1 &
P=$!
python3 client.py 18092 "$N" rep2_a.txt 0
kill $P; wait $P 2>/dev/null

# 3. replay B: yet another bg speed, pauses at the client
DTR_BG_DIR=$PWD/rec2 DTR_ORDER_FILE=$PWD/rec2/order.bin BG_TICKS=$TICKS BG_SLEEP_US=50 \
  ./app2_dtr 18093 >rep2_b.out 2>&1 &
P=$!
python3 client.py 18093 "$N" rep2_b.txt 5
kill $P; wait $P 2>/dev/null

# 4. negative control: clock streams per goroutine, but no global order
DTR_BG_DIR=$PWD/rec2 BG_TICKS=$TICKS BG_SLEEP_US=1000 \
  ./app2_dtr 18094 >rep2_noorder.out 2>&1 &
P=$!
python3 client.py 18094 "$N" rep2_noorder.txt 0
kill $P; wait $P 2>/dev/null

# 5. negative control: without overlay (real clock, no order)
BG_TICKS=$TICKS BG_SLEEP_US=1000 ./app2_plain 18095 >rep2_plain.out 2>&1 &
P=$!
python3 client.py 18095 "$N" rep2_plain.txt 0
kill $P; wait $P 2>/dev/null

echo "--- recording (first 2 lines):"; head -2 rec2/bodies.txt
for r in rep2_a rep2_b rep2_noorder rep2_plain; do
  same=$(paste -d'\n' rec2/bodies.txt $r.txt | paste - - | awk -F'\t' '$1==$2{c++} END{print c+0}')
  echo "$r: $same of $N identical to recording"
done
