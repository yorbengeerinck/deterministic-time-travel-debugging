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
 * Plaintext recording for JSSE. Called by the agent.
 *
 * Output:
 *  - DTR_TAG_ADDR=host:port: DTRTLS and DTRPLAIN datagrams to the kernel recorder, like node_tag.js and
 *    tls_go_java. The fd is the kernel fd of the connection; sessions_of links the plaintext to the TLS session with it.
 *  - DTR_JAVA_REC=path: own recording file in the recfile format (without fd link, tests only).
 *
 * Linking SSLEngine to an fd (the engine does not know the socket):
 *  - A SocketChannel read sets the fd of that channel per thread. The next unwrap on that thread belongs to that
 *    connection, so that engine gets that fd.
 *  - A wrap whose engine has no fd yet waits as pending. The next SocketChannel write on that
 *    thread is the ciphertext of that wrap; there the engine gets the fd and the plaintext goes into the recording.
 */
public final class Dtr {
    static final int SEND = 1, RECV = 2; // same kind codes as recfile.py
    private static final String TAG = System.getenv("DTR_TAG_ADDR");
    private static final int CHUNK = 60000; // well below the UDP limit
    private static final ThreadLocal<ArrayDeque<Object[]>> STACK = ThreadLocal.withInitial(ArrayDeque::new);
    private static final ThreadLocal<ArrayDeque<Object[]>> RSTACK = ThreadLocal.withInitial(ArrayDeque::new);
    private static final ThreadLocal<ArrayDeque<Object[]>> PENDING = ThreadLocal.withInitial(ArrayDeque::new);
    private static final ThreadLocal<Integer> LAST_READ = new ThreadLocal<>();
    private static final ThreadLocal<Boolean> WRAPPED = ThreadLocal.withInitial(() -> false); // SSL engine has wrapped
    private static final ThreadLocal<int[]> CUR_IN = new ThreadLocal<>(); // {incoming fd, client port}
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

    // ---- SSLSocket: send and receive -----------------------------------------------------------------------------

    /** SSLSocket send: the whole write is plaintext. */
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

    /** SSLSocket receive: remember the buffer until the read is done. */
    public static void rEnter(Object sock, byte[] b, int off) {
        if (!enabled()) return;
        RSTACK.get().push(new Object[] {sock, b, off});
    }

    /** SSLSocket receive done: the n bytes read are plaintext (n = -1 at EOF). */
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
            throw new IllegalStateException("kernel fd of SSL socket not found (--add-opens needed):" + e, e);
        }
    }

    // ---- SocketChannel: keep the fd per thread ------------------------------------------------------------------

    /** SocketChannelImpl.read: the channel of this thread is now this channel (incoming request for the labels). */
    public static void chanRead(Object chan) {
        if (TAG == null) return;
        int fd = channelFd(chan);
        LAST_READ.set(fd);
        synchronized (OUT_FDS) {
            if (OUT_FDS.contains(fd)) return; // answer of an outgoing channel: not the incoming context
        }
        try {
            int port = ((java.net.InetSocketAddress) ((java.nio.channels.SocketChannel) chan).getRemoteAddress()).getPort();
            CUR_IN.set(new int[] {fd, port});
        } catch (IOException | RuntimeException e) {
            report(e); // no remote address or closed channel: this read gets no label
        }
    }

    private static final java.util.Set<Integer> ACCEPTED = new java.util.HashSet<>();

    /** NioSocketImpl.accept afterwards: this fd is an incoming connection (java.net.ServerSocket). */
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

    /** NioSocketImpl.close: the fd is free again; take it out of the registrations, the kernel may reuse it. */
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

    /** NioSocketImpl.read: a read on an accepted connection is the incoming request for the labels. */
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

    /** NioSocketImpl.write (java.net.Socket, also the TLS socket under it): an outgoing write. */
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
                if (TLS_FDS.contains(outFd)) return; // TLS socket: that write is already labelled in send()
            }
            labelOut(outFd, lp.getInt(impl));
        } catch (ReflectiveOperationException | RuntimeException e) {
            report(e);
        }
    }

    /**
     * One DTRTAG per write to another connection (as tag.go does per Redis write). The replay consumes one label per
     * request per outgoing port, so a GET and a SET on the same connection each get a label.
     */
    private static void labelOut(int outFd, int outPort) {
        int[] in = CUR_IN.get();
        if (in == null || in[0] == outFd) return;
        tag(("DTRTAG " + outFd + " " + outPort + " " + in[0] + " " + in[1] + "\n").getBytes());
    }

    private static final java.util.Set<Integer> TLS_FDS = new java.util.HashSet<>();

    /** First message of the agent: the service labels (the replay then waits for labels, see replay.py Tags). */
    public static void hello() {
        if (TAG != null) tag("DTRHELLO\n".getBytes());
    }

    private static boolean reported;

    /** A hook must never break the application: the first error is reported, the rest ignored. */
    private static synchronized void report(Throwable e) {
        String log = System.getenv("DTR_LOG"); // all errors to a file, also if the service's stderr is gone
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

    /** SocketChannelImpl.write: the pending plaintext of this thread belongs to this channel. */
    public static void chanWrite(Object chan) {
        if (TAG == null) return;
        ArrayDeque<Object[]> q = PENDING.get();
        try {
            int fd = channelFd(chan);
            int[] in = CUR_IN.get();
            // plain outgoing channel (no SSL engine, no pending plaintext): one label per write
            boolean wrapped = WRAPPED.get();
            WRAPPED.set(false);
            if (in != null && in[0] != fd) {
                // a write on another channel than the incoming connection: that channel is outgoing (also the
                // SSL handshake, which would otherwise overwrite the incoming context at the next read)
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
                labelOut(bound, channelLocalPort(chan)); // SSL over an outgoing channel: one label per application write
            }
            emitFd(p[0], bound, (Integer) p[1], (byte[]) p[2]);
        }
    }

    private static final java.util.Set<Integer> OUT_FDS = new java.util.HashSet<>();

    /** SocketChannelImpl closes: the fd is free again. */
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

    // ---- output to the kernel recorder --------------------------------------------------------------------------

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
     * Kernel fd of an SSLSocket: the chain BaseSSLSocketImpl.self, Socket.impl, SocketImpl.fd. With createSocket
     * (host, port) the real socket is one layer deeper, behind DelegatingSocketImpl.delegate.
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
                cur = delegate.get(cur); // SocksSocketImpl (legacy) wraps the real NioSocketImpl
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
        throw new ReflectiveOperationException("no FileDescriptor on this SSL socket");
    }

    private static void tag(byte[] msg) {
        try {
            udp.send(new DatagramPacket(msg, msg.length, tagHost, tagPort));
        } catch (IOException e) {
            throw new IllegalStateException("tag to " + TAG + ": " + e, e);
        }
    }

    // ---- SSLEngine: wrap/unwrap ---------------------------------------------------------------------------------

    /** Before wrap/unwrap: remember the positions of the buffers. */
    public static void before(Object engine, ByteBuffer[] bufs, int off, int len, int kind) {
        if (!enabled()) return;
        int[] pos = new int[len];
        for (int i = 0; i < len; i++) pos[i] = bufs[off + i].position();
        STACK.get().push(new Object[] {engine, bufs, off, len, kind, pos});
    }

    /** After wrap/unwrap (before ARETURN): what is between the positions is the plaintext of this call. */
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
            LAST_READ.remove(); // one unwrap per read: a later unwrap on another connection gets nothing
            synchronized (LOCK) {
                ENGINE_FD.putIfAbsent(engine, fd);
                fd = ENGINE_FD.get(engine);
            }
        }
        if (fd != null) emitFd(engine, fd, kind, data.toByteArray());
        else PENDING.get().add(new Object[] {engine, kind, data.toByteArray()});
    }

    // ---- recording file (DTR_JAVA_REC, without fd link) ---------------------------------------------------------

    private static void record(Object id, int kind, byte[] data) {
        int fd;
        synchronized (LOCK) {
            fd = IDS.computeIfAbsent(id, k -> nextId++);
        }
        // header of 40 bytes: u64 tai, u32 pid, u32 tid, s32 fd, u32 kind, s64 len, u32 datalen, u32 pad
        ByteBuffer h = ByteBuffer.allocate(40 + data.length).order(ByteOrder.LITTLE_ENDIAN);
        h.putLong(System.nanoTime()).putInt((int) ProcessHandle.current().pid())
         .putInt((int) Thread.currentThread().threadId()).putInt(fd).putInt(kind)
         .putLong(data.length).putInt(data.length).putInt(0).put(data);
        synchronized (LOCK) {
            try {
                out.write(h.array());
            } catch (IOException e) {
                throw new IllegalStateException("writing recording: " + e, e);
            }
        }
    }
}
