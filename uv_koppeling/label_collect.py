"""Oracle: collects the DTRTAG labels of node_tag.js (for the measurement only, not for the linking itself).
Usage: python3 label_collect.py PORT OUTPUT. Writes every received line, in order."""
import socket
import sys

port, out = int(sys.argv[1]), sys.argv[2]
s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
s.bind(("127.0.0.1", port))
with open(out, "w") as f:
    while True:
        data, _ = s.recvfrom(65535)
        line = data.decode(errors="replace").rstrip("\n")
        f.write(line + "\n")
        f.flush()
