/* Testdienst in C: bewijst dat de uprobes niet aan Python gebonden zijn.
 * Eén binary, twee namen: tsrv (server) en tcli (client), zodat bpftrace ze op comm kan onderscheiden.
 *   ./tsrv server PORT CONNS
 *   ./tcli client PORT THREADS MSGS
 * De client start THREADS threads; elke thread maakt een eigen verbinding (zelfde pid, andere tid).
 */
#include <arpa/inet.h>
#include <netdb.h>
#include <netinet/in.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <unistd.h>

static int port;
static int msgs;
static const char *host = "127.0.0.1";  /* client: servernaam of IP, optioneel als 5e argument */

/* send() kan minder bytes schrijven dan gevraagd; blijf sturen tot alles weg is. */
static void send_all(int s, const char *buf, size_t len) {
    while (len > 0) {
        ssize_t n = send(s, buf, len, 0);
        if (n <= 0) { perror("send"); exit(1); }
        buf += n;
        len -= (size_t)n;
    }
}

static void *client_thread(void *arg) {
    int idx = *(int *)arg;
    struct addrinfo hints = {0}, *res;
    char portstr[16];
    hints.ai_family = AF_INET;
    hints.ai_socktype = SOCK_STREAM;
    snprintf(portstr, sizeof portstr, "%d", port);
    if (getaddrinfo(host, portstr, &hints, &res) != 0) { perror("getaddrinfo"); exit(1); }
    int s = socket(AF_INET, SOCK_STREAM, 0);
    if (connect(s, res->ai_addr, res->ai_addrlen) < 0) { perror("connect"); exit(1); }
    freeaddrinfo(res);
    char buf[256];
    for (int j = 0; j < msgs; j++) {
        int n = snprintf(buf, sizeof buf, "t%d bericht %d", idx, j);
        send_all(s, buf, (size_t)n);
    }
    char longbuf[200];
    memset(longbuf, 'x', sizeof longbuf);
    send_all(s, longbuf, sizeof longbuf);
    close(s);
    return NULL;
}

static int run_server(int conns) {
    int l = socket(AF_INET, SOCK_STREAM, 0);
    int one = 1;
    setsockopt(l, SOL_SOCKET, SO_REUSEADDR, &one, sizeof one);
    struct sockaddr_in a = {0};
    a.sin_family = AF_INET;
    a.sin_port = htons((unsigned short)port);
    a.sin_addr.s_addr = htonl(INADDR_ANY);  /* ook bereikbaar vanuit een andere container */
    if (bind(l, (struct sockaddr *)&a, sizeof a) < 0) { perror("bind"); return 1; }
    listen(l, conns);
    printf("PIDS server=%d\n", getpid());
    fflush(stdout);
    for (int i = 0; i < conns; i++) {
        int c = accept(l, NULL, NULL);
        if (i == 0) {
            /* getpid() opnieuw ná accept: de tracer is dan al actief (anders ontbreekt de @gp-koppeling) */
            printf("PIDS server-accepted=%d\n", getpid());
            fflush(stdout);
        }
        char buf[1024];
        while (recv(c, buf, sizeof buf, 0) > 0) { }
        close(c);
    }
    close(l);
    return 0;
}

static int run_client(int threads) {
    pthread_t *tids = malloc(sizeof(pthread_t) * (size_t)threads);
    int *idx = malloc(sizeof(int) * (size_t)threads);
    printf("PIDS client=%d threads=%d\n", getpid(), threads);
    fflush(stdout);
    for (int i = 0; i < threads; i++) {
        idx[i] = i;
        pthread_create(&tids[i], NULL, client_thread, &idx[i]);
    }
    for (int i = 0; i < threads; i++) pthread_join(tids[i], NULL);
    free(tids);
    free(idx);
    printf("klaar: %d threads, %d berichten elk\n", threads, msgs);
    return 0;
}

int main(int argc, char **argv) {
    if (argc >= 4 && strcmp(argv[1], "server") == 0) {
        port = atoi(argv[2]);
        return run_server(atoi(argv[3]));
    }
    if (argc >= 5 && strcmp(argv[1], "client") == 0) {
        port = atoi(argv[2]);
        msgs = atoi(argv[4]);
        if (argc >= 6) host = argv[5];
        return run_client(atoi(argv[3]));
    }
    fprintf(stderr, "gebruik: %s server PORT CONNS | client PORT THREADS MSGS\n", argv[0]);
    return 2;
}
