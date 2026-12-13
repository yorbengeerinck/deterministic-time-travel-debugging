#!/bin/bash
# PoC bg clock: recording and replay of a background goroutine that calls time.Now().
# Runs on the test machine in /root/bgclock (app_dtr = with overlay, app_plain = without overlay, as negative control).
cd /root/bgclock || exit 1
N=${N:-30}
TICKS=200
rm -rf rec && mkdir rec

# 1. recording: requests with random pauses, so that the handler reads at different ticks
BG_MODE=rec BG_SCHED_FILE=$PWD/rec/sched.txt BG_TICKS=$TICKS BG_SLEEP_US=1000 \
  DTR_BG_DIR=$PWD/rec DTR_BG_MODE=rec ./app_dtr 18081 >rec/rec.out 2>&1 &
P=$!
python3 client.py 18081 "$N" rec/bodies.txt 8
kill $P; wait $P 2>/dev/null

# 2. replay A: other bg speed and other pauses at the client
BG_MODE=replay BG_SCHED_FILE=$PWD/rec/sched.txt BG_TICKS=$TICKS BG_SLEEP_US=3000 \
  DTR_BG_DIR=$PWD/rec ./app_dtr 18082 >rep_a.out 2>&1 &
P=$!
python3 client.py 18082 "$N" rep_a.txt 0
kill $P; wait $P 2>/dev/null

# 3. replay B: yet another bg speed, now with pauses at the client
BG_MODE=replay BG_SCHED_FILE=$PWD/rec/sched.txt BG_TICKS=$TICKS BG_SLEEP_US=50 \
  DTR_BG_DIR=$PWD/rec ./app_dtr 18083 >rep_b.out 2>&1 &
P=$!
python3 client.py 18083 "$N" rep_b.txt 5
kill $P; wait $P 2>/dev/null

# 4. negative control: same scheduler log, but without overlay (real clock for the bg goroutine)
BG_MODE=replay BG_SCHED_FILE=$PWD/rec/sched.txt BG_TICKS=$TICKS BG_SLEEP_US=1000 \
  ./app_plain 18084 >rep_plain.out 2>&1 &
P=$!
python3 client.py 18084 "$N" rep_plain.txt 0
kill $P; wait $P 2>/dev/null

# 5. negative control: overlay on, but the scheduler log ignored (handler reads the tick of that moment)
BG_MODE=replay BG_NOSCHED=1 BG_SCHED_FILE=$PWD/rec/sched.txt BG_TICKS=$TICKS BG_SLEEP_US=3000 \
  DTR_BG_DIR=$PWD/rec ./app_dtr 18085 >rep_nosched.out 2>&1 &
P=$!
python3 client.py 18085 "$N" rep_nosched.txt 0
kill $P; wait $P 2>/dev/null

echo "--- recording (first 3 lines):"; head -3 rec/bodies.txt
for r in rep_a rep_b rep_plain rep_nosched; do
  same=$(paste -d'\n' rec/bodies.txt $r.txt | paste - - | awk -F'\t' '$1==$2{c++} END{print c+0}')
  echo "$r: $same of $N identical to recording"
done
echo "--- ticks per request (recording): $(awk '{split($2,a,"="); printf "%s ", a[2]}' rec/bodies.txt)"
