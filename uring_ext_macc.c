// Stap 2a multishot accept: één SQE (IORING_ACCEPT_MULTISHOT) levert meerdere verbindingen. Recv en send gaan
// ook via io_uring. Gebruik: ./uring_ext_macc PORT   (bouwen: gcc -O2 -Wall -o uring_ext_macc uring_ext_macc.c -luring)
// user_data: onderste byte = soort (1 accept, 2 recv, 3 send), de rest het fd.
#include <arpa/inet.h>
#include <liburing.h>
#include <netinet/in.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <unistd.h>

#define T_ACCEPT 1
#define T_RECV 2
#define T_SEND 3

static struct io_uring ring;
static char bufs[64][256], reply[64][300];  // per fd (mod 64)

static void arm_accept(int l)
{
	struct io_uring_sqe *sqe = io_uring_get_sqe(&ring);
	io_uring_prep_multishot_accept(sqe, l, NULL, NULL, 0);
	io_uring_sqe_set_data64(sqe, T_ACCEPT);
}

int main(int argc, char **argv)
{
	if (argc < 2)
		return 2;
	if (io_uring_queue_init(16, &ring, 0))
		return 1;
	int l = socket(AF_INET, SOCK_STREAM, 0), one = 1;
	setsockopt(l, SOL_SOCKET, SO_REUSEADDR, &one, sizeof(one));
	struct sockaddr_in a = { .sin_family = AF_INET, .sin_port = htons(atoi(argv[1])), .sin_addr.s_addr = htonl(INADDR_LOOPBACK) };
	if (bind(l, (struct sockaddr *)&a, sizeof(a)) || listen(l, 64))
		return 1;
	arm_accept(l);
	for (;;) {
		io_uring_submit_and_wait(&ring, 1);
		struct io_uring_cqe *cqe;
		while (io_uring_peek_cqe(&ring, &cqe) == 0) {
			__u64 ud = cqe->user_data;
			int res = cqe->res, more = cqe->flags & IORING_CQE_F_MORE;
			io_uring_cqe_seen(&ring, cqe);
			int kind = ud & 0xff, fd = (int)(ud >> 8);
			if (kind == T_ACCEPT) {
				if (!more)
					arm_accept(l);
				if (res >= 0) {
					struct io_uring_sqe *sqe = io_uring_get_sqe(&ring);
					io_uring_prep_recv(sqe, res, bufs[res % 64], 256, 0);
					io_uring_sqe_set_data64(sqe, ((__u64)res << 8) | T_RECV);
				}
			} else if (kind == T_RECV) {
				if (res > 0) {
					int len = snprintf(reply[fd % 64], 300, "ok:%.*s", res, bufs[fd % 64]);
					struct io_uring_sqe *sqe = io_uring_get_sqe(&ring);
					io_uring_prep_send(sqe, fd, reply[fd % 64], len, 0);
					io_uring_sqe_set_data64(sqe, ((__u64)fd << 8) | T_SEND);
				} else {
					close(fd);
				}
			} else if (kind == T_SEND) {
				close(fd);
			}
		}
	}
}
