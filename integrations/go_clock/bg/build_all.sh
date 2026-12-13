#!/bin/bash
export HOME=/root GOCACHE=/root/bgclock/.cache GOPATH=/root/bgclock/gopath
GO=/usr/lib/go-1.24/bin/go
set -e
cd /root/bgclock/app  && $GO build -tags dtr -overlay /root/bgclock/overlay.json -o /root/bgclock/app_dtr .
cd /root/bgclock/app2 && $GO build -tags dtr -overlay /root/bgclock/overlay.json -o /root/bgclock/app2_dtr .
cd /root/bgclock/app3 && $GO build -overlay /root/bgclock/overlay3.json -o /root/bgclock/bgsvc .
cd /root/bgclock/app4 && $GO build -overlay /root/bgclock/overlay3.json -o /root/bgclock/app4/bgracesvc .
cd /root/bgclock/app5 && $GO build -overlay /root/bgclock/overlay3.json -o bgmulti .
cd /root/bgclock/app6 && $GO build -overlay /root/bgclock/overlay3.json -o bgtls .
echo BUILD_ALL_OK
