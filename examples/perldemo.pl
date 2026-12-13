#!/usr/bin/perl
# Testdienst in Perl: tweede taal naast Python en C. Gebruikt de builtins send() en recv(),
# die direct libc send()/recv() aanroepen (sysread/print zouden buffered libc-calls gebruiken).
#   perl perldemo.pl server PORT CONNS
#   perl perldemo.pl client PORT MSGS HOST
use strict;
use warnings;
use IO::Socket::INET;

my ($mode, $port, $n, $host) = @ARGV;

if ($mode eq 'server') {
    my $l = IO::Socket::INET->new(LocalPort => $port, Listen => $n, ReuseAddr => 1, Proto => 'tcp')
        or die "listen: $!";
    print "PIDS server=$$\n";
    $| = 1;
    for (1 .. $n) {
        my $c = $l->accept or die "accept: $!";
        # pid after accept: the tracer is then already active (otherwise the @gp link is missing)
        print "PIDS server-accepted=$$\n" if $_ == 1;
        my $buf;
        while (defined(recv($c, $buf, 1024, 0)) && length($buf)) { }
        close $c;
    }
    close $l;
}
elsif ($mode eq 'client') {
    my $msgs = $n;   # 3e argument = aantal messages
    my $s = IO::Socket::INET->new(PeerAddr => $host, PeerPort => $port, Proto => 'tcp')
        or die "connect: $!";
    print "PIDS client=$$\n";
    $| = 1;
    for my $j (0 .. $msgs - 1) {
        send($s, "perl bericht $j", 0);
    }
    send($s, 'x' x 200, 0);
    close $s;
    print "done: 1 client, $msgs messages\n";
}
else {
    die "usage: perldemo.pl server PORT CONNS | client PORT MSGS HOST\n";
}
