"""Zet of lees de voorraad in memcached: python3 mc.py set 10 | get"""
import socket
import sys

f = socket.create_connection(("127.0.0.1", 11211)).makefile("rwb")
if sys.argv[1] == "set":
    f.write(b"set stock 0 0 %d\r\n%s\r\n" % (len(sys.argv[2]), sys.argv[2].encode()))
    f.flush()
    f.readline()
else:
    f.write(b"get stock\r\n")
    f.flush()
    f.readline()
    print(f.readline().decode().strip())
