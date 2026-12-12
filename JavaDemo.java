// Testdienst in Java (klassieke java.net.Socket, die libc send()/recv() gebruikt). Gebruik:
//   java JavaDemo.java server PORT CONNS
//   java JavaDemo.java client PORT MSGS HOST
import java.io.*;
import java.net.*;

public class JavaDemo {
    public static void main(String[] args) throws IOException {
        String mode = args[0];
        int port = Integer.parseInt(args[1]);
        if (mode.equals("server")) {
            int conns = Integer.parseInt(args[2]);
            try (ServerSocket srv = new ServerSocket(port, 50, InetAddress.getByName("0.0.0.0"))) {
                System.out.println("PIDS server=" + ProcessHandle.current().pid());
                System.out.flush();
                for (int i = 0; i < conns; i++) {
                    try (Socket c = srv.accept()) {
                        InputStream in = c.getInputStream();
                        byte[] buf = new byte[1024];
                        while (in.read(buf) > 0) { }
                    }
                }
            }
        } else {
            int msgs = Integer.parseInt(args[2]);
            String host = args[3];
            try (Socket s = new Socket(host, port)) {
                System.out.println("PIDS client=" + ProcessHandle.current().pid());
                System.out.flush();
                OutputStream out = s.getOutputStream();
                for (int j = 0; j < msgs; j++) out.write(("j bericht " + j).getBytes());
                out.write(("x".repeat(200)).getBytes());
                out.flush();
            }
            System.out.println("klaar: 1 client, " + msgs + " berichten");
        }
    }
}
