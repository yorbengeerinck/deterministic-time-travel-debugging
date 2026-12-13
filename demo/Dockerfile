FROM debian:trixie-slim
RUN apt-get update && apt-get install -y --no-install-recommends \
    clang llvm libbpf-dev bpftool libelf-dev zlib1g-dev make gcc libc6-dev \
    redis-server redis-tools python3 python3-redis procps && rm -rf /var/lib/apt/lists/*
# The recorder follows processes by name: symlinks give the demo processes their own names, so nothing else
# on the host named python3 or redis-server gets recorded.
RUN ln -s /usr/bin/python3 /usr/bin/demosvc && ln -s /usr/bin/redis-server /usr/bin/demoredis
WORKDIR /app
COPY recorder/ replay/recfile.py replay/replay.py replay/replay_cluster.py replay/race_analyze.py examples/race_app.py examples/race_client.py demo/demo.sh ./
CMD ["sh", "demo.sh"]
