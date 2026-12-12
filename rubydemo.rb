# Testdienst in Ruby. Gebruik:
#   ruby rubydemo.rb server PORT CONNS
#   ruby rubydemo.rb client PORT MSGS HOST
require 'socket'

mode, port, a, host = ARGV

if mode == 'server'
  conns = a.to_i
  srv = TCPServer.new('0.0.0.0', port.to_i)
  puts "PIDS server=#{Process.pid}"
  $stdout.flush
  conns.times do
    c = srv.accept
    while (chunk = c.recv(1024)) && !chunk.empty?
    end
    c.close
  end
  srv.close
elsif mode == 'client'
  msgs = a.to_i
  s = TCPSocket.new(host, port.to_i)
  puts "PIDS client=#{Process.pid}"
  $stdout.flush
  msgs.times { |j| s.write("r bericht #{j}") }
  s.write('x' * 200)
  s.close
  puts "klaar: 1 client, #{msgs} berichten"
else
  warn 'gebruik: ruby rubydemo.rb server PORT CONNS | client PORT MSGS HOST'
  exit 2
end
