"""Zelfde race als race_app.py, als WSGI-app voor gunicorn (prefork, echte server).

Gebruik: REDIS_PORT=6379 gunicorn -w 4 -b 0.0.0.0:PORT race_wsgi:app
"""
import os
import time

import redis

r = redis.Redis(host=os.environ.get("REDIS_HOST", "127.0.0.1"), port=int(os.environ.get("REDIS_PORT", "6379")))


def app(environ, start_response):
    stock = int(r.get("stock") or 0)
    body = b"sold-out"
    if stock > 0:
        time.sleep(0.005)  # bewust venster: een ander proces leest nu dezelfde waarde
        r.set("stock", stock - 1)
        body = b"ok"
    start_response("200 OK", [("Content-Type", "text/plain"), ("Content-Length", str(len(body)))])
    return [body]
