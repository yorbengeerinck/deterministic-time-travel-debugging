package dtr;

import java.lang.instrument.ClassFileTransformer;
import java.lang.instrument.Instrumentation;
import java.security.ProtectionDomain;
import jdk.internal.org.objectweb.asm.ClassReader;
import jdk.internal.org.objectweb.asm.ClassVisitor;
import jdk.internal.org.objectweb.asm.ClassWriter;
import jdk.internal.org.objectweb.asm.MethodVisitor;
import static jdk.internal.org.objectweb.asm.Opcodes.*;

/**
 * -javaagent: hookt de plaintext-punten van JSSE.
 *  - SSLEngineImpl (SSLEngine-API, o.a. HttpsServer, Netty): wrap/unwrap, 6-argumentversie.
 *  - SSLSocketImpl$AppOutputStream.write / $AppInputStream.read (SSLSocket-API, o.a. Java-Redis met TLS).
 */
public final class Agent {
    private static final String ENGINE = "sun/security/ssl/SSLEngineImpl";
    private static final String OUT = "sun/security/ssl/SSLSocketImpl$AppOutputStream";
    private static final String IN = "sun/security/ssl/SSLSocketImpl$AppInputStream";
    private static final String CHAN = "sun/nio/ch/SocketChannelImpl";
    private static final String NIO_SOCK = "sun/nio/ch/NioSocketImpl";
    private static final String SIG_ENGINE6 = "([Ljava/nio/ByteBuffer;II[Ljava/nio/ByteBuffer;II)Ljavax/net/ssl/SSLEngineResult;";
    private static final String SOCK_OWNER_DESC = "Lsun/security/ssl/SSLSocketImpl;";

    public static void premain(String args, Instrumentation inst) {
        inst.addTransformer(new Transformer(), true);
        Dtr.hello(); // de replay wacht dan op labels van deze service
    }

    static final class Transformer implements ClassFileTransformer {
        @Override
        public byte[] transform(ClassLoader loader, String name, Class<?> cls, ProtectionDomain pd, byte[] bytes) {
            if (!ENGINE.equals(name) && !OUT.equals(name) && !IN.equals(name) && !CHAN.equals(name) && !NIO_SOCK.equals(name)) return null;
            try {
                ClassReader cr = new ClassReader(bytes);
                ClassWriter cw = new ClassWriter(cr, ClassWriter.COMPUTE_MAXS);
                cr.accept(new ClassVisitor(ASM9, cw) {
                    @Override
                    public MethodVisitor visitMethod(int acc, String mname, String desc, String sig, String[] ex) {
                        MethodVisitor mv = super.visitMethod(acc, mname, desc, sig, ex);
                        if (ENGINE.equals(name) && SIG_ENGINE6.equals(desc)) {
                            if (mname.equals("wrap")) return new EngineHook(mv, 1, 2, 3, ICONST_1); // srcs = plaintext die de app stuurt
                            if (mname.equals("unwrap")) return new EngineHook(mv, 4, 5, 6, ICONST_2); // dsts = plaintext die de app leest
                        }
                        if (OUT.equals(name) && mname.equals("write") && desc.equals("([BII)V")) return new WriteHook(mv);
                        if (IN.equals(name) && mname.equals("read") && desc.equals("([BII)I")) return new ReadHook(mv);
                        if (NIO_SOCK.equals(name) && mname.equals("write") && desc.equals("([BII)V")) return new SockWriteHook(mv);
                        if (NIO_SOCK.equals(name) && mname.equals("read") && desc.equals("([BII)I")) return new SockReadHook(mv);
                        if (NIO_SOCK.equals(name) && mname.equals("close") && desc.equals("()V")) return new SockCloseHook(mv);
                        if (NIO_SOCK.equals(name) && mname.equals("accept") && desc.equals("(Ljava/net/SocketImpl;)V")) return new AcceptHook(mv);
                        if (CHAN.equals(name) && mname.equals("implCloseSelectableChannel") && desc.equals("()V")) {
                            return new ChanCloseHook(mv);
                        }
                        if (CHAN.equals(name)) {
                            if (mname.equals("read") && (desc.equals("(Ljava/nio/ByteBuffer;)I") || desc.equals("([Ljava/nio/ByteBuffer;II)J")))
                                return new ChanHook(mv, "chanRead");
                            if (mname.equals("write") && (desc.equals("(Ljava/nio/ByteBuffer;)I") || desc.equals("([Ljava/nio/ByteBuffer;II)J")))
                                return new ChanHook(mv, "chanWrite");
                        }
                        return mv;
                    }
                }, 0);
                return cw.toByteArray();
            } catch (Throwable t) {
                t.printStackTrace(); // de JVM slikt transformerfouten anders stil in
                return null;
            }
        }
    }

    /** SSLEngine: lokale variabelen bufs, off, len = de plaintext-array; kind = send of recv. */
    static final class EngineHook extends MethodVisitor {
        private final int bufs, off, len, kind;

        EngineHook(MethodVisitor mv, int bufs, int off, int len, int kind) {
            super(ASM9, mv);
            this.bufs = bufs;
            this.off = off;
            this.len = len;
            this.kind = kind;
        }

        @Override
        public void visitCode() {
            super.visitCode();
            mv.visitVarInsn(ALOAD, 0);
            mv.visitVarInsn(ALOAD, bufs);
            mv.visitVarInsn(ILOAD, off);
            mv.visitVarInsn(ILOAD, len);
            mv.visitInsn(kind);
            mv.visitMethodInsn(INVOKESTATIC, "dtr/Dtr", "before", "(Ljava/lang/Object;[Ljava/nio/ByteBuffer;III)V", false);
        }

        @Override
        public void visitInsn(int op) {
            if (op == ARETURN) {
                mv.visitInsn(DUP);
                mv.visitMethodInsn(INVOKESTATIC, "dtr/Dtr", "after", "(Ljava/lang/Object;)V", false);
            }
            super.visitInsn(op);
        }
    }

    /** NioSocketImpl.close: bij binnenkomst (this = de impl) de fd uit de registraties halen. */
    static final class SockCloseHook extends MethodVisitor {
        SockCloseHook(MethodVisitor mv) {
            super(ASM9, mv);
        }

        @Override
        public void visitCode() {
            super.visitCode();
            mv.visitVarInsn(ALOAD, 0);
            mv.visitMethodInsn(INVOKESTATIC, "dtr/Dtr", "sockClose", "(Ljava/lang/Object;)V", false);
        }
    }

    /** NioSocketImpl.read: bij binnenkomst (this = de impl) de inkomende context zetten. */
    static final class SockReadHook extends MethodVisitor {
        SockReadHook(MethodVisitor mv) {
            super(ASM9, mv);
        }

        @Override
        public void visitCode() {
            super.visitCode();
            mv.visitVarInsn(ALOAD, 0);
            mv.visitMethodInsn(INVOKESTATIC, "dtr/Dtr", "sockRead", "(Ljava/lang/Object;)V", false);
        }
    }

    /** NioSocketImpl.accept: bij afloop (RETURN) de geaccepteerde impl (argument 1) registreren. */
    static final class AcceptHook extends MethodVisitor {
        AcceptHook(MethodVisitor mv) {
            super(ASM9, mv);
        }

        @Override
        public void visitInsn(int op) {
            if (op == RETURN) {
                mv.visitVarInsn(ALOAD, 1);
                mv.visitMethodInsn(INVOKESTATIC, "dtr/Dtr", "accepted", "(Ljava/lang/Object;)V", false);
            }
            super.visitInsn(op);
        }
    }

    /** NioSocketImpl.write: bij binnenkomst (this = de impl) een uitgaand label zetten, vóór de schrijfactie. */
    static final class SockWriteHook extends MethodVisitor {
        SockWriteHook(MethodVisitor mv) {
            super(ASM9, mv);
        }

        @Override
        public void visitCode() {
            super.visitCode();
            mv.visitVarInsn(ALOAD, 0);
            mv.visitMethodInsn(INVOKESTATIC, "dtr/Dtr", "sockWrite", "(Ljava/lang/Object;)V", false);
        }
    }

    /** SocketChannelImpl sluiten: bij binnenkomst (this = het kanaal) de fd uit de registraties halen. */
    static final class ChanCloseHook extends MethodVisitor {
        ChanCloseHook(MethodVisitor mv) {
            super(ASM9, mv);
        }

        @Override
        public void visitCode() {
            super.visitCode();
            mv.visitVarInsn(ALOAD, 0);
            mv.visitMethodInsn(INVOKESTATIC, "dtr/Dtr", "chanClose", "(Ljava/lang/Object;)V", false);
        }
    }

    /** SocketChannelImpl read/write: bij binnenkomst het kanaal (this) aan de Dtr-thread-koppeling geven. */
    static final class ChanHook extends MethodVisitor {
        private final String target;

        ChanHook(MethodVisitor mv, String target) {
            super(ASM9, mv);
            this.target = target;
        }

        @Override
        public void visitCode() {
            super.visitCode();
            mv.visitVarInsn(ALOAD, 0);
            mv.visitMethodInsn(INVOKESTATIC, "dtr/Dtr", target, "(Ljava/lang/Object;)V", false);
        }
    }

    /** SSLSocket verzenden: de hele write is plaintext; het socket is this$0 van de stream. */
    static final class WriteHook extends MethodVisitor {
        WriteHook(MethodVisitor mv) {
            super(ASM9, mv);
        }

        @Override
        public void visitCode() {
            super.visitCode();
            mv.visitVarInsn(ALOAD, 0);
            mv.visitFieldInsn(GETFIELD, OUT, "this$0", SOCK_OWNER_DESC);
            mv.visitVarInsn(ALOAD, 1);
            mv.visitVarInsn(ILOAD, 2);
            mv.visitVarInsn(ILOAD, 3);
            mv.visitMethodInsn(INVOKESTATIC, "dtr/Dtr", "send", "(Ljava/lang/Object;[BII)V", false);
        }
    }

    /** SSLSocket ontvangen: bij binnenkomst de buffer onthouden, bij het teruggeven de n gelezen bytes vastleggen. */
    static final class ReadHook extends MethodVisitor {
        ReadHook(MethodVisitor mv) {
            super(ASM9, mv);
        }

        @Override
        public void visitCode() {
            super.visitCode();
            mv.visitVarInsn(ALOAD, 0);
            mv.visitFieldInsn(GETFIELD, IN, "this$0", SOCK_OWNER_DESC);
            mv.visitVarInsn(ALOAD, 1);
            mv.visitVarInsn(ILOAD, 2);
            mv.visitMethodInsn(INVOKESTATIC, "dtr/Dtr", "rEnter", "(Ljava/lang/Object;[BI)V", false);
        }

        @Override
        public void visitInsn(int op) {
            if (op == IRETURN) {
                mv.visitInsn(DUP);
                mv.visitMethodInsn(INVOKESTATIC, "dtr/Dtr", "rExit", "(I)V", false);
            }
            super.visitInsn(op);
        }
    }
}
