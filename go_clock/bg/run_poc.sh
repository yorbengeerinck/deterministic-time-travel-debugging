#!/bin/bash
# PoC bg-klok: opname en replay van een achtergrond-goroutine die time.Now() aanroept.
# Draait op testDTTD in /root/bgclock (app_dtr = met overlay, app_plain = zonder overlay, als negatieve controle).
cd /root/bgclock || exit 1
N=${N:-30}
TICKS=200
rm -rf rec && mkdir rec

# 1. opname: verzoeken met willekeurige pauzes, zodat de handler op verschillende tikken leest
BG_MODE=rec BG_SCHED_FILE=$PWD/rec/sched.txt BG_TICKS=$TICKS BG_SLEEP_US=1000 \
  DTR_BG_DIR=$PWD/rec DTR_BG_MODE=rec ./app_dtr 18081 >rec/rec.out 2>&1 &
P=$!
python3 client.py 18081 "$N" rec/bodies.txt 8
kill $P; wait $P 2>/dev/null

# 2. replay A: andere bg-snelheid en andere pauzes bij de client
BG_MODE=replay BG_SCHED_FILE=$PWD/rec/sched.txt BG_TICKS=$TICKS BG_SLEEP_US=3000 \
  DTR_BG_DIR=$PWD/rec ./app_dtr 18082 >rep_a.out 2>&1 &
P=$!
python3 client.py 18082 "$N" rep_a.txt 0
kill $P; wait $P 2>/dev/null

# 3. replay B: nog een andere bg-snelheid, nu met pauzes bij de client
BG_MODE=replay BG_SCHED_FILE=$PWD/rec/sched.txt BG_TICKS=$TICKS BG_SLEEP_US=50 \
  DTR_BG_DIR=$PWD/rec ./app_dtr 18083 >rep_b.out 2>&1 &
P=$!
python3 client.py 18083 "$N" rep_b.txt 5
kill $P; wait $P 2>/dev/null

# 4. negatieve controle: zelfde schedulerlog, maar zonder overlay (echte klok voor de bg-goroutine)
BG_MODE=replay BG_SCHED_FILE=$PWD/rec/sched.txt BG_TICKS=$TICKS BG_SLEEP_US=1000 \
  ./app_plain 18084 >rep_plain.out 2>&1 &
P=$!
python3 client.py 18084 "$N" rep_plain.txt 0
kill $P; wait $P 2>/dev/null

# 5. negatieve controle: overlay aan, maar de schedulerlog genegeerd (handler leest de tik van dat moment)
BG_MODE=replay BG_NOSCHED=1 BG_SCHED_FILE=$PWD/rec/sched.txt BG_TICKS=$TICKS BG_SLEEP_US=3000 \
  DTR_BG_DIR=$PWD/rec ./app_dtr 18085 >rep_nosched.out 2>&1 &
P=$!
python3 client.py 18085 "$N" rep_nosched.txt 0
kill $P; wait $P 2>/dev/null

echo "--- opname (eerste 3 regels):"; head -3 rec/bodies.txt
for r in rep_a rep_b rep_plain rep_nosched; do
  same=$(paste -d'\n' rec/bodies.txt $r.txt | paste - - | awk -F'\t' '$1==$2{c++} END{print c+0}')
  echo "$r: $same van $N identiek aan opname"
done
echo "--- tikken per verzoek (opname): $(awk '{split($2,a,"="); printf "%s ", a[2]}' rec/bodies.txt)"
