// Test-service met io_uring: ontvangt een verzoek (RECV), leest en verlaagt een voorraad in Redis (SEND/RECV),
// en antwoordt aan de client (SEND). Zonder REDIS_PORT antwoordt hij alleen "ok:<verzoek>".
// Gebruik: ./uring_echo PORT   (bouwen: gcc -O2 -Wall -o uring_echo uring_echo.c -luring)
#include <arpa/inet.h>
#include <liburing.h>
#include <netinet/in.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <unistd.h>

static struct io_uring ring;

// Eén io_uring-operatie uitvoeren en wachten op het resultaat.
static int run(struct io_uring_sqe *sqe)
{
	struct io_uring_cqe *cqe;
	io_uring_submit_and_wait(&ring, 1);
	io_uring_wait_cqe(&ring, &cqe);
	int res = cqe->res;
	io_uring_cqe_seen(&ring, cqe);
	(void)sqe;
	return res;
}

static int send_all(int fd, const char *buf, int len)
{
	io_uring_prep_send(io_uring_get_sqe(&ring), fd, buf, len, 0);
	return run(NULL);
}

static int recv_some(int fd, char *buf, int len)
{
	io_uring_prep_recv(io_uring_get_sqe(&ring), fd, buf, len, 0);
	return run(NULL);
}

// Voorraad: GET stock, dan SET stock (n-1). Geeft het antwoord voor de client.
static int redis_fd = -1;

static const char *sell(char *out, size_t outlen)
{
	char buf[128];
	const char *get = "*2\r\n$3\r\nGET\r\n$5\r\nstock\r\n";
	send_all(redis_fd, get, strlen(get));
	int n = recv_some(redis_fd, buf, sizeof(buf) - 1);
	if (n <= 0)
		return "fout";
	buf[n] = 0;
	int stock = atoi(strchr(buf, '\n') ? strchr(buf, '\n') + 1 : buf); // $1\r\n5\r\n -> 5
	if (stock <= 0) {
		snprintf(out, outlen, "sold-out");
		return out;
	}
	char set[64];
	int len = snprintf(set, sizeof(set), "*3\r\n$3\r\nSET\r\n$5\r\nstock\r\n$%d\r\n%d\r\n",
			   snprintf(NULL, 0, "%d", stock - 1), stock - 1);
	send_all(redis_fd, set, len);
	recv_some(redis_fd, buf, sizeof(buf) - 1);
	snprintf(out, outlen, "ok");
	return out;
}

static void serve(int c)
{
	char req[256], reply[256], body[32];
	int n = recv_some(c, req, sizeof(req));
	if (n <= 0)
		return;
	const char *answer = redis_fd >= 0 ? sell(body, sizeof(body)) : (snprintf(body, sizeof(body), "ok:%.*s", n, req), body);
	int len = snprintf(reply, sizeof(reply), "%s", answer);
	send_all(c, reply, len);
}

int main(int argc, char **argv)
{
	if (argc < 2)
		return 2;
	if (io_uring_queue_init(8, &ring, 0))
		return 1;
	if (getenv("REDIS_PORT")) {
		redis_fd = socket(AF_INET, SOCK_STREAM, 0);
		struct sockaddr_in r = { .sin_family = AF_INET, .sin_port = htons(atoi(getenv("REDIS_PORT"))),
					 .sin_addr.s_addr = htonl(INADDR_LOOPBACK) };
		if (connect(redis_fd, (struct sockaddr *)&r, sizeof(r)))
			return 1;
	}
	int s = socket(AF_INET, SOCK_STREAM, 0), one = 1;
	setsockopt(s, SOL_SOCKET, SO_REUSEADDR, &one, sizeof(one));
	struct sockaddr_in a = { .sin_family = AF_INET, .sin_port = htons(atoi(argv[1])), .sin_addr.s_addr = htonl(INADDR_LOOPBACK) };
	if (bind(s, (struct sockaddr *)&a, sizeof(a)) || listen(s, 64))
		return 1;
	for (;;) {
		int c = accept(s, 0, 0);
		if (c < 0)
			continue;
		serve(c);
		close(c);
	}
}
