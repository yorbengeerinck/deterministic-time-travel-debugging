# Zelfde race als race_app.py, in Ruby en zonder libraries (rauwe RESP). Gebruik: ruby race_app.rb PORT
# REDIS_TLS=1: TLS naar Redis; TLS_CERT=pem: zelf HTTPS spreken (alleen testcertificaten, dus niet controleren)
require "socket"
require "openssl" if ENV["REDIS_TLS"] || ENV["TLS_CERT"]

def tls(tcp, ctx)
  s = OpenSSL::SSL::SSLSocket.new(tcp, ctx)
  s.sync_close = true
  s
end

def connect
  redis = TCPSocket.new(ENV.fetch("REDIS_HOST", "127.0.0.1"), ENV.fetch("REDIS_PORT", "6379").to_i)
  redis.sync = true
  return redis unless ENV["REDIS_TLS"]
  ctx = OpenSSL::SSL::SSLContext.new
  ctx.verify_mode = OpenSSL::SSL::VERIFY_NONE
  s = tls(redis, ctx)
  s.connect
  s.sync = true
  s
end

def cmd(redis, *a)
  redis.write("*#{a.size}\r\n" + a.map { |x| "$#{x.to_s.bytesize}\r\n#{x}\r\n" }.join)
  head = redis.gets("\r\n")
  head.start_with?("$") && !head.start_with?("$-1") ? redis.gets("\r\n").chomp : ""
end

def handle(c, redis)
  if SERVER_TLS
    c = tls(c, SERVER_TLS)
    c.accept
    c.sync = true
  end
  c.readpartial(4096)
  stock = cmd(redis, "GET", "stock").to_i
  body = "sold-out"
  if stock > 0
    sleep 0.005 # bewust venster: de andere service leest nu dezelfde waarde
    cmd(redis, "SET", "stock", stock - 1)
    body = "ok"
  end
  date = Time.now.utc.strftime("%a, %d %b %Y %H:%M:%S GMT")
  c.write("HTTP/1.1 200 OK\r\nDate: #{date}\r\nContent-Length: #{body.bytesize}\r\nConnection: close\r\n\r\n#{body}")
  c.close
end

SERVER_TLS = ENV["TLS_CERT"] && OpenSSL::SSL::SSLContext.new.tap do |ctx|
  pem = File.read(ENV["TLS_CERT"])
  ctx.cert = OpenSSL::X509::Certificate.new(pem)
  ctx.key = OpenSSL::PKey.read(pem)
end

# THREADED=1: een thread per verzoek, elk met zijn eigen Redis-verbinding
threaded = ENV["THREADED"] == "1"
shared = threaded ? nil : connect
server = TCPServer.new("0.0.0.0", ARGV[0].to_i)
loop do # zonder THREADED: één verzoek tegelijk, de race zit tussen A en B
  c = server.accept
  if threaded
    Thread.new(c) do |client|
      own = connect
      handle(client, own)
      own.close
    end
  else
    handle(c, shared)
  end
end
