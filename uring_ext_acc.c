// Stap 1 accept: de server accepteert via io_uring (IORING_OP_ACCEPT), leest en antwoordt via io_uring.
// Gebruik: ./uring_ext_acc PORT   (bouwen: gcc -O2 -Wall -o uring_ext_acc uring_ext_acc.c -luring)
#include <arpa/inet.h>
#include <liburing.h>
#include <netinet/in.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <unistd.h>

static struct io_uring ring;

// Eén operatie indienen en op het resultaat wachten.
static int wait_res(void)
{
	struct io_uring_cqe *cqe;
	io_uring_submit_and_wait(&ring, 1);
	io_uring_wait_cqe(&ring, &cqe);
	int res = cqe->res;
	io_uring_cqe_seen(&ring, cqe);
	return res;
}

int main(int argc, char **argv)
{
	if (argc < 2)
		return 2;
	if (io_uring_queue_init(8, &ring, 0))
		return 1;
	int l = socket(AF_INET, SOCK_STREAM, 0), one = 1;
	setsockopt(l, SOL_SOCKET, SO_REUSEADDR, &one, sizeof(one));
	struct sockaddr_in a = { .sin_family = AF_INET, .sin_port = htons(atoi(argv[1])), .sin_addr.s_addr = htonl(INADDR_LOOPBACK) };
	if (bind(l, (struct sockaddr *)&a, sizeof(a)) || listen(l, 64))
		return 1;
	for (;;) {
		io_uring_prep_accept(io_uring_get_sqe(&ring), l, NULL, NULL, 0);
		int c = wait_res();
		if (c < 0)
			continue;
		char req[256], reply[300];
		io_uring_prep_recv(io_uring_get_sqe(&ring), c, req, sizeof(req), 0);
		int n = wait_res();
		if (n > 0) {
			int len = snprintf(reply, sizeof(reply), "ok:%.*s", n, req);
			io_uring_prep_send(io_uring_get_sqe(&ring), c, reply, len, 0);
			wait_res();
		}
		close(c);
	}
}
