#!/bin/bash
# Diagnose pid-offset: draai als root (sudo). Controleert of sudo-processen in een eigen pid-namespace draaien.
# Verwacht bij de oorzaak: de namespace van het python-proces verschilt van die van init, en bpftrace's
# pid (init-namespace) is dan groter dan het getpid() dat het proces zelf ziet.
set -u
KSRC=$(ls -d /usr/src/linux-headers-*-generic 2>/dev/null | head -1)
export BPFTRACE_KERNEL_SOURCE="$KSRC" BPFTRACE_KERNEL_BUILD="$KSRC"
echo "root-shell pid-ns:  $(readlink /proc/self/ns/pid)"
echo "init pid-ns:        $(readlink /proc/1/ns/pid)"

python3 -c '
import os
st = open("/proc/self/status").read()
print("python getpid:", os.getpid(), "| NSpid:", st.split("NSpid:")[1].split("\n")[0].strip())
print("python pid-ns:", os.readlink("/proc/self/ns/pid"))
' &
PY=$!
sleep 1
echo "python-proces (init-view): $PY"
timeout 8 bpftrace -e 'tracepoint:syscalls:sys_exit_getpid /comm == "python3"/ { printf("bpftrace pid=%d tid=%d curtask-tgid=%d getpid-ret=%d\n", pid, tid, curtask->tgid, args->ret); }' &
BT=$!
sleep 2
python3 -c '
import os
os.getpid()
st = open("/proc/self/status").read()
print("foreground getpid:", os.getpid(), "| NSpid:", st.split("NSpid:")[1].split("\n")[0].strip(), "| pid-ns:", os.readlink("/proc/self/ns/pid"))
'
sleep 1
wait "$BT" 2>/dev/null
wait "$PY" 2>/dev/null
