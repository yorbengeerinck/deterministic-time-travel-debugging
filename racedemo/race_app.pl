# Zelfde race als race_app.py, in Perl en zonder extra modules (rauwe RESP). Gebruik: perl race_app.pl PORT
use strict;
use warnings;
use IO::Socket::INET;
use POSIX qw(strftime);

# THREADED=1: een thread per verzoek, elk met zijn eigen Redis-verbinding
use if $ENV{THREADED}, "threads";

# REDIS_TLS=1: TLS naar Redis; TLS_CERT=pem: zelf HTTPS spreken (alleen testcertificaten, dus niet controleren)
use if $ENV{REDIS_TLS} || $ENV{TLS_CERT}, "IO::Socket::SSL";

sub connect_redis {
    my %to = (PeerAddr => $ENV{REDIS_HOST} || "127.0.0.1", PeerPort => $ENV{REDIS_PORT} || 6379);
    return IO::Socket::SSL->new(%to, SSL_verify_mode => 0) || die "redis tls: $!" if $ENV{REDIS_TLS};
    return IO::Socket::INET->new(%to) || die "redis: $!";
}

sub cmd {
    my $redis = shift;
    my $s = "*" . @_ . "\r\n" . join("", map { "\$" . length($_) . "\r\n$_\r\n" } @_);
    syswrite($redis, $s);
    my $buf = "";
    while (1) {  # antwoord compleet? (één regel, of lengte plus waarde)
        return "" if $buf =~ /^(\+|\$-1)[^\n]*\n/;
        return $1 if $buf =~ /^\$\d+\r\n([^\r]*)\r\n/;
        sysread($redis, $buf, 4096, length $buf) or die "redis dicht";
    }
}

sub handle {
    my ($c, $redis) = @_;
    if ($ENV{TLS_CERT}) {  # pas hier, dus in de thread die het verzoek afhandelt
        IO::Socket::SSL->start_SSL($c, SSL_server => 1, SSL_cert_file => $ENV{TLS_CERT}, SSL_key_file => $ENV{TLS_CERT})
            or return close $c;
    }
    sysread($c, my $req, 4096);
    my $stock = cmd($redis, "GET", "stock") || 0;
    my $body = "sold-out";
    if ($stock > 0) {
        select(undef, undef, undef, 0.005);  # bewust venster: de andere service leest nu dezelfde waarde
        cmd($redis, "SET", "stock", $stock - 1);
        $body = "ok";
    }
    my $date = strftime("%a, %d %b %Y %H:%M:%S GMT", gmtime);
    syswrite($c, "HTTP/1.1 200 OK\r\nDate: $date\r\nContent-Length: " . length($body) . "\r\nConnection: close\r\n\r\n$body");
    close $c;
}

my $shared = $ENV{THREADED} ? undef : connect_redis();
my $server = IO::Socket::INET->new(LocalAddr => "0.0.0.0", LocalPort => $ARGV[0], Listen => 64, ReuseAddr => 1)
    or die "listen: $!";
while (1) {  # zonder THREADED: één verzoek tegelijk, de race zit tussen A en B
    my $c = $server->accept or next;
    if ($ENV{THREADED}) {
        threads->create(sub {
            my $own = connect_redis();
            handle($c, $own);
            close $own;
        })->detach;
        close $c;  # de thread heeft zijn eigen kopie
    } else {
        handle($c, $shared);
    }
}
