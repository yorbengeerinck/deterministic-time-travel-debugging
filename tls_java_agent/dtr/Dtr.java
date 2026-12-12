package dtr;

import java.io.FileDescriptor;
import java.io.FileOutputStream;
import java.io.IOException;
import java.lang.reflect.Field;
import java.net.DatagramPacket;
import java.net.DatagramSocket;
import java.net.InetAddress;
import java.nio.ByteBuffer;
import java.nio.ByteOrder;
import java.util.ArrayDeque;
import java.util.Arrays;
import java.util.Map;
import java.util.WeakHashMap;

/**
 * Plaintext-opname voor JSSE. Wordt door de agent aangeroepen.
 *
 * Uitvoer:
 *  - DTR_TAG_ADDR=host:poort: DTRTLS en DTRPLAIN-datagrammen naar de kernel-recorder, zoals node_tag.js en
 *    tls_go_java. De fd is de kernel-fd van de verbinding; sessions_of koppelt de plaintext daarmee aan de TLS-sessie.
 *  - DTR_JAVA_REC=pad: eigen opnamebestand in het recfile-formaat (zonder fd-koppeling, alleen voor tests).
 *
 * Koppeling van SSLEngine aan een fd (de engine kent het socket niet):
 *  - Een SocketChannel-read zet per thread de fd van dat kanaal. De eerstvolgende unwrap op die thread hoort bij die
 *    verbinding, dus die engine krijgt die fd.
 *  - Een wrap waarvan de engine nog geen fd heeft, wacht als pending. De eerstvolgende SocketChannel-write op die
 *    thread is het ciphertext van die wrap; daar krijgt de engine de fd en gaat de plaintext de opname in.
 */
public final class Dtr {
    static final int SEND = 1, RECV = 2; // zelfde kindcodes als recfile.py
    private static final String TAG = System.getenv("DTR_TAG_ADDR");
    private static final int CHUNK = 60000; // ruim onder de UDP-grens
    private static final ThreadLocal<ArrayDeque<Object[]>> STACK = ThreadLocal.withInitial(ArrayDeque::new);
    private static final ThreadLocal<ArrayDeque<Object[]>> RSTACK = ThreadLocal.withInitial(ArrayDeque::new);
    private static final ThreadLocal<ArrayDeque<Object[]>> PENDING = ThreadLocal.withInitial(ArrayDeque::new);
    private static final ThreadLocal<Integer> LAST_READ = new ThreadLocal<>();
    private static final ThreadLocal<Boolean> WRAPPED = ThreadLocal.withInitial(() -> false); // SSL-engine heeft gewrapt
    private static final ThreadLocal<int[]> CUR_IN = new ThreadLocal<>(); // {inkomende fd, clientpoort}
    private static final Map<Object, Integer> IDS = new WeakHashMap<>();
    private static final Map<Object, Integer> ENGINE_FD = new WeakHashMap<>();
    private static final Map<Object, Boolean> TLS_SENT = new WeakHashMap<>();
    private static final Object LOCK = new Object();
    private static int nextId = 1;
    private static FileOutputStream out;
    private static DatagramSocket udp;
    private static InetAddress tagHost;
    private static int tagPort;
    private static Field sslSelf, sockImpl, sslFd, fdInt, delegate, chanFd;

    static {
        String path = System.getenv("DTR_JAVA_REC");
        try {
            if (path != null) out = new FileOutputStream(path, true);
            if (TAG != null) {
                String[] hp = TAG.split(":");
                tagHost = InetAddress.getByName(hp[0]);
                tagPort = Integer.parseInt(hp[1]);
                udp = new DatagramSocket();
            }
        } catch (IOException e) {
            throw new IllegalStateException("dtr-opname: " + e, e);
        }
    }

    private static boolean enabled() {
        return TAG != null || out != null;
    }

    // ---- SSLSocket: verzenden en ontvangen -----------------------------------------------------------------------

    /** SSLSocket verzenden: de hele write is plaintext. */
    public static void send(Object sock, byte[] b, int off, int len) {
        if (!enabled() || len <= 0) return;
        if (TAG != null) {
            try {
                int fd = kernelFd(sock);
                synchronized (TLS_FDS) {
                    TLS_FDS.add(fd);
                }
                labelOut(fd, ((java.net.Socket) sock).getLocalPort());
            } catch (ReflectiveOperationException | RuntimeException e) {
                report(e);
            }
        }
        emitSocket(sock, SEND, Arrays.copyOfRange(b, off, off + len));
    }

    /** SSLSocket ontvangen: de buffer onthouden tot de read klaar is. */
    public static void rEnter(Object sock, byte[] b, int off) {
        if (!enabled()) return;
        RSTACK.get().push(new Object[] {sock, b, off});
    }

    /** SSLSocket ontvangen klaar: de n gelezen bytes zijn plaintext (n = -1 bij EOF). */
    public static void rExit(int n) {
        if (!enabled()) return;
        Object[] e = RSTACK.get().pop();
        if (n > 0) emitSocket(e[0], RECV, Arrays.copyOfRange((byte[]) e[1], (Integer) e[2], (Integer) e[2] + n));
    }

    private static void emitSocket(Object sock, int kind, byte[] data) {
        if (TAG == null) {
            record(sock, kind, data);
            return;
        }
        try {
            emitFd(sock, kernelFd(sock), kind, data);
        } catch (ReflectiveOperationException e) {
            throw new IllegalStateException("kernel-fd van SSL-socket niet te vinden (--add-opens nodig): " + e, e);
        }
    }

    // ---- SocketChannel: de fd per thread bijhouden --------------------------------------------------------------

    /** SocketChannelImpl.read: het kanaal van deze thread is nu dit kanaal (inkomend verzoek voor de labels). */
    public static void chanRead(Object chan) {
        if (TAG == null) return;
        int fd = channelFd(chan);
        LAST_READ.set(fd);
        synchronized (OUT_FDS) {
            if (OUT_FDS.contains(fd)) return; // antwoord van een uitgaand kanaal: niet de inkomende context
        }
        try {
            int port = ((java.net.InetSocketAddress) ((java.nio.channels.SocketChannel) chan).getRemoteAddress()).getPort();
            CUR_IN.set(new int[] {fd, port});
        } catch (IOException | RuntimeException e) {
            report(e); // geen remote-adres of gesloten kanaal: deze read krijgt geen label
        }
    }

    private static final java.util.Set<Integer> ACCEPTED = new java.util.HashSet<>();

    /** NioSocketImpl.accept na afloop: deze fd is een inkomende verbinding (java.net.ServerSocket). */
    public static void accepted(Object si) {
        if (TAG == null) return;
        try {
            FileDescriptor fd = (FileDescriptor) sslFdField().get(si);
            if (fd == null) return;
            synchronized (ACCEPTED) {
                ACCEPTED.add(fdInt(fd));
            }
        } catch (ReflectiveOperationException | RuntimeException e) {
            report(e);
        }
    }

    /** NioSocketImpl.close: de fd is weer vrij; haal hem uit de registraties, want de kernel kan hem hergebruiken. */
    public static void sockClose(Object impl) {
        if (TAG == null) return;
        try {
            FileDescriptor fd = (FileDescriptor) sslFdField().get(impl);
            if (fd == null) return;
            int f = fdInt(fd);
            synchronized (ACCEPTED) {
                ACCEPTED.remove(f);
            }
            synchronized (TLS_FDS) {
                TLS_FDS.remove(f);
            }
        } catch (ReflectiveOperationException | RuntimeException e) {
            report(e);
        }
    }

    /** NioSocketImpl.read: een read op een geaccepteerde verbinding is het inkomende verzoek voor de labels. */
    public static void sockRead(Object impl) {
        if (TAG == null) return;
        try {
            FileDescriptor fd = (FileDescriptor) sslFdField().get(impl);
            if (fd == null) return;
            int f = fdInt(fd);
            synchronized (ACCEPTED) {
                if (!ACCEPTED.contains(f)) return;
            }
            Field port = java.net.SocketImpl.class.getDeclaredField("port");
            port.setAccessible(true);
            LAST_READ.set(f);
            CUR_IN.set(new int[] {f, port.getInt(impl)});
        } catch (ReflectiveOperationException | RuntimeException e) {
            report(e);
        }
    }

    private static Field socketFd;

    private static Field sslFdField() throws ReflectiveOperationException {
        if (socketFd == null) {
            socketFd = java.net.SocketImpl.class.getDeclaredField("fd");
            socketFd.setAccessible(true);
        }
        return socketFd;
    }

    /** NioSocketImpl.write (java.net.Socket, ook de TLS-socket eronder): een uitgaande schrijfactie. */
    public static void sockWrite(Object impl) {
        if (TAG == null) return;
        try {
            Field f = java.net.SocketImpl.class.getDeclaredField("fd");
            f.setAccessible(true);
            Field lp = java.net.SocketImpl.class.getDeclaredField("localport");
            lp.setAccessible(true);
            FileDescriptor fd = (FileDescriptor) f.get(impl);
            if (fd == null) return;
            int outFd = fdInt(fd);
            synchronized (TLS_FDS) {
                if (TLS_FDS.contains(outFd)) return; // TLS-socket: die schrijfactie is al gelabeld in send()
            }
            labelOut(outFd, lp.getInt(impl));
        } catch (ReflectiveOperationException | RuntimeException e) {
            report(e);
        }
    }

    /**
     * Eén DTRTAG per schrijfactie naar een andere verbinding (zoals tag.go per Redis-write). De replay verbruikt per
     * uitgaande poort één label per verzoek, dus een GET en een SET op dezelfde verbinding krijgen elk een label.
     */
    private static void labelOut(int outFd, int outPort) {
        int[] in = CUR_IN.get();
        if (in == null || in[0] == outFd) return;
        tag(("DTRTAG " + outFd + " " + outPort + " " + in[0] + " " + in[1] + "\n").getBytes());
    }

    private static final java.util.Set<Integer> TLS_FDS = new java.util.HashSet<>();

    /** Eerste bericht van de agent: de service labelt (de replay wacht dan op labels, zie replay.py Tags). */
    public static void hello() {
        if (TAG != null) tag("DTRHELLO\n".getBytes());
    }

    private static boolean reported;

    /** Een hook mag de app nooit breken: de eerste fout wordt gemeld, de rest genegeerd. */
    private static synchronized void report(Throwable e) {
        String log = System.getenv("DTR_LOG"); // alle fouten naar een bestand, ook als stderr van de service weg is
        if (log != null) {
            try (java.io.PrintWriter w = new java.io.PrintWriter(new java.io.FileWriter(log, true))) {
                e.printStackTrace(w);
            } catch (IOException ignored) {
            }
        }
        if (!reported) {
            reported = true;
            System.err.println("dtr: hook-fout genegeerd (verdere fouten stil): " + e);
            e.printStackTrace();
        }
    }

    private static int fdInt(FileDescriptor fd) throws ReflectiveOperationException {
        if (fdInt == null) {
            fdInt = FileDescriptor.class.getDeclaredField("fd");
            fdInt.setAccessible(true);
        }
        return fdInt.getInt(fd);
    }

    /** SocketChannelImpl.write: de pending plaintext van deze thread hoort bij dit kanaal. */
    public static void chanWrite(Object chan) {
        if (TAG == null) return;
        ArrayDeque<Object[]> q = PENDING.get();
        try {
            int fd = channelFd(chan);
            int[] in = CUR_IN.get();
            // plain uitgaand kanaal (geen SSL-engine, geen pending plaintext): één label per schrijfactie
            boolean wrapped = WRAPPED.get();
            WRAPPED.set(false);
            if (in != null && in[0] != fd) {
                // een schrijfactie op een ander kanaal dan de inkomende verbinding: dat kanaal is uitgaand (ook de
                // SSL-handshake, die anders de inkomende context zou overschrijven bij de volgende read)
                synchronized (OUT_FDS) {
                    OUT_FDS.add(fd);
                }
            }
            if (q.isEmpty() && !wrapped && in != null && in[0] != fd && !engineBound(fd)) {
                synchronized (OUT_FDS) {
                    OUT_FDS.add(fd);
                }
                labelOut(fd, ((java.net.InetSocketAddress) ((java.nio.channels.SocketChannel) chan).getLocalAddress()).getPort());
            }
        } catch (IOException | RuntimeException e) {
            report(e);
        }
        if (q.isEmpty()) return;
        int fd = channelFd(chan);
        while (!q.isEmpty()) {
            Object[] p = q.poll();
            int bound;
            synchronized (LOCK) {
                ENGINE_FD.putIfAbsent(p[0], fd);
                bound = ENGINE_FD.get(p[0]);
            }
            if ((Integer) p[1] == SEND && CUR_IN.get() != null && CUR_IN.get()[0] != bound) {
                labelOut(bound, channelLocalPort(chan)); // SSL over een uitgaand channel: één label per app-write
            }
            emitFd(p[0], bound, (Integer) p[1], (byte[]) p[2]);
        }
    }

    private static final java.util.Set<Integer> OUT_FDS = new java.util.HashSet<>();

    /** SocketChannelImpl sluit: de fd is weer vrij. */
    public static void chanClose(Object chan) {
        if (TAG == null) return;
        try {
            int fd = channelFd(chan);
            synchronized (OUT_FDS) {
                OUT_FDS.remove(fd);
            }
            synchronized (ACCEPTED) {
                ACCEPTED.remove(fd);
            }
        } catch (RuntimeException e) {
            report(e);
        }
    }

    private static int channelLocalPort(Object chan) {
        try {
            return ((java.net.InetSocketAddress) ((java.nio.channels.SocketChannel) chan).getLocalAddress()).getPort();
        } catch (IOException | RuntimeException e) {
            report(e);
            return 0;
        }
    }

    private static boolean engineBound(int fd) {
        synchronized (LOCK) {
            return ENGINE_FD.containsValue(fd);
        }
    }

    private static int channelFd(Object chan) {
        try {
            if (chanFd == null) {
                chanFd = Class.forName("sun.nio.ch.SocketChannelImpl").getDeclaredField("fdVal");
                chanFd.setAccessible(true);
            }
            return chanFd.getInt(chan);
        } catch (ReflectiveOperationException e) {
            throw new IllegalStateException("fdVal van SocketChannelImpl (--add-opens java.base/sun.nio.ch nodig): " + e, e);
        }
    }

    // ---- uitvoer naar de kernel-recorder ------------------------------------------------------------------------

    private static void emitFd(Object key, int fd, int kind, byte[] data) {
        boolean first;
        synchronized (LOCK) {
            first = TLS_SENT.put(key, Boolean.TRUE) == null;
        }
        if (first) tag(("DTRTLS " + fd + "\n").getBytes());
        char dir = kind == SEND ? 'S' : 'R';
        for (int off = 0; off < data.length; off += CHUNK) {
            int n = Math.min(CHUNK, data.length - off);
            byte[] head = ("DTRPLAIN " + dir + " " + fd + " " + n + "\n").getBytes();
            byte[] msg = Arrays.copyOf(head, head.length + n);
            System.arraycopy(data, off, msg, head.length, n);
            tag(msg);
        }
    }

    /**
     * Kernel-fd van een SSLSocket: de keten van BaseSSLSocketImpl.self, Socket.impl, SocketImpl.fd. Bij createSocket
     * (host, poort) zit de echte socket een laag dieper, achter DelegatingSocketImpl.delegate.
     */
    static int kernelFd(Object sock) throws ReflectiveOperationException {
        if (sslFd == null) {
            sslSelf = Class.forName("sun.security.ssl.BaseSSLSocketImpl").getDeclaredField("self");
            sslSelf.setAccessible(true);
            sockImpl = java.net.Socket.class.getDeclaredField("impl");
            sockImpl.setAccessible(true);
            sslFd = java.net.SocketImpl.class.getDeclaredField("fd");
            sslFd.setAccessible(true);
            fdInt = FileDescriptor.class.getDeclaredField("fd");
            fdInt.setAccessible(true);
        }
        Object cur = sock;
        for (int step = 0; step < 6 && cur != null; step++) {
            if (cur instanceof java.net.SocketImpl) {
                FileDescriptor fd = (FileDescriptor) sslFd.get(cur);
                if (fd != null) return fdInt.getInt(fd);
                if (delegate == null) {
                    delegate = Class.forName("java.net.DelegatingSocketImpl").getDeclaredField("delegate");
                    delegate.setAccessible(true);
                }
                if (!delegate.getDeclaringClass().isInstance(cur)) break;
                cur = delegate.get(cur); // SocksSocketImpl (legacy) wikkelt de echte NioSocketImpl
                continue;
            }
            if (cur instanceof java.net.Socket && !(cur instanceof javax.net.ssl.SSLSocket)) {
                cur = sockImpl.get(cur);
            } else if (sslSelf.getDeclaringClass().isInstance(cur)) {
                Object self = sslSelf.get(cur);
                cur = self == cur ? sockImpl.get(cur) : self;
            } else {
                cur = sockImpl.get(cur);
            }
        }
        throw new ReflectiveOperationException("geen FileDescriptor op dit SSL-socket");
    }

    private static void tag(byte[] msg) {
        try {
            udp.send(new DatagramPacket(msg, msg.length, tagHost, tagPort));
        } catch (IOException e) {
            throw new IllegalStateException("tag naar " + TAG + ": " + e, e);
        }
    }

    // ---- SSLEngine: wrap/unwrap ---------------------------------------------------------------------------------

    /** Vóór wrap/unwrap: de posities van de buffers onthouden. */
    public static void before(Object engine, ByteBuffer[] bufs, int off, int len, int kind) {
        if (!enabled()) return;
        int[] pos = new int[len];
        for (int i = 0; i < len; i++) pos[i] = bufs[off + i].position();
        STACK.get().push(new Object[] {engine, bufs, off, len, kind, pos});
    }

    /** Na wrap/unwrap (vóór ARETURN): wat er tussen de posities zit, is de plaintext van deze aanroep. */
    public static void after(Object result) {
        if (!enabled()) return;
        Object[] e = STACK.get().pop();
        if ((Integer) e[4] == SEND) WRAPPED.set(true);
        Object engine = e[0];
        ByteBuffer[] bufs = (ByteBuffer[]) e[1];
        int off = (Integer) e[2], len = (Integer) e[3], kind = (Integer) e[4];
        int[] pos = (int[]) e[5];
        java.io.ByteArrayOutputStream data = new java.io.ByteArrayOutputStream();
        for (int i = 0; i < len; i++) {
            ByteBuffer b = bufs[off + i];
            for (int p = pos[i]; p < b.position(); p++) data.write(b.get(p));
        }
        if (data.size() == 0) return;
        if (TAG == null) {
            record(engine, kind, data.toByteArray());
            return;
        }
        Integer fd;
        synchronized (LOCK) {
            fd = ENGINE_FD.get(engine);
        }
        if (fd == null && kind == RECV && LAST_READ.get() != null) {
            fd = LAST_READ.get();
            LAST_READ.remove(); // één unwrap per read: een latere unwrap op een andere verbinding krijgt niets mee
            synchronized (LOCK) {
                ENGINE_FD.putIfAbsent(engine, fd);
                fd = ENGINE_FD.get(engine);
            }
        }
        if (fd != null) emitFd(engine, fd, kind, data.toByteArray());
        else PENDING.get().add(new Object[] {engine, kind, data.toByteArray()});
    }

    // ---- opnamebestand (DTR_JAVA_REC, zonder fd-koppeling) -------------------------------------------------------

    private static void record(Object id, int kind, byte[] data) {
        int fd;
        synchronized (LOCK) {
            fd = IDS.computeIfAbsent(id, k -> nextId++);
        }
        // kop van 40 bytes: u64 tai, u32 pid, u32 tid, s32 fd, u32 kind, s64 len, u32 datalen, u32 pad
        ByteBuffer h = ByteBuffer.allocate(40 + data.length).order(ByteOrder.LITTLE_ENDIAN);
        h.putLong(System.nanoTime()).putInt((int) ProcessHandle.current().pid())
         .putInt((int) Thread.currentThread().threadId()).putInt(fd).putInt(kind)
         .putLong(data.length).putInt(data.length).putInt(0).put(data);
        synchronized (LOCK) {
            try {
                out.write(h.array());
            } catch (IOException e) {
                throw new IllegalStateException("opname schrijven: " + e, e);
            }
        }
    }
}
