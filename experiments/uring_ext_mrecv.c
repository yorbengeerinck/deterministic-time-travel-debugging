// Step 2b multishot RECV: one RECV SQE with IORING_RECV_MULTISHOT and a buffer group delivers all messages of
// a connection. Accept goes through the ordinary syscall; answers through io_uring SEND.
// Usage: ./uring_ext_mrecv PORT   (build: gcc -O2 -Wall -o uring_ext_mrecv uring_ext_mrecv.c -luring)
#include <arpa/inet.h>
#include <liburing.h>
#include <netinet/in.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <unistd.h>

#define BGID 9
#define NBUF 8
#define BUFSZ 256
#define T_RECV 1
#define T_SEND 2

static struct io_uring ring;
static struct io_uring_buf_ring *br;
static char pool[NBUF][BUFSZ];
static char rep[16][300];
static unsigned rep_next;

static void provide(int bid)
{
	io_uring_buf_ring_add(br, pool[bid], BUFSZ, bid, io_uring_buf_ring_mask(NBUF), 0);
	io_uring_buf_ring_advance(br, 1);
}

static void arm_recv(int c)
{
	struct io_uring_sqe *sqe = io_uring_get_sqe(&ring);
	io_uring_prep_recv_multishot(sqe, c, NULL, 0, 0);
	sqe->flags |= IOSQE_BUFFER_SELECT;
	sqe->buf_group = BGID;
	io_uring_sqe_set_data64(sqe, ((__u64)c << 8) | T_RECV);
}

int main(int argc, char **argv)
{
	if (argc < 2)
		return 2;
	if (io_uring_queue_init(16, &ring, 0))
		return 1;
	int err = 0;
	br = io_uring_setup_buf_ring(&ring, NBUF, BGID, 0, &err);
	if (!br)
		return 1;
	for (int i = 0; i < NBUF; i++)
		provide(i);
	int l = socket(AF_INET, SOCK_STREAM, 0), one = 1;
	setsockopt(l, SOL_SOCKET, SO_REUSEADDR, &one, sizeof(one));
	struct sockaddr_in a = { .sin_family = AF_INET, .sin_port = htons(atoi(argv[1])), .sin_addr.s_addr = htonl(INADDR_LOOPBACK) };
	if (bind(l, (struct sockaddr *)&a, sizeof(a)) || listen(l, 64))
		return 1;
	for (;;) {
		int c = accept(l, 0, 0);
		if (c < 0)
			continue;
		arm_recv(c);
		int klaar = 0;
		while (!klaar) {
			io_uring_submit_and_wait(&ring, 1);
			struct io_uring_cqe *cqe;
			while (io_uring_peek_cqe(&ring, &cqe) == 0) {
				__u64 ud = cqe->user_data;
				int res = cqe->res;
				unsigned flags = cqe->flags;
				io_uring_cqe_seen(&ring, cqe);
				if ((ud & 0xff) != T_RECV)
					continue;
				if (res > 0 && (flags & IORING_CQE_F_BUFFER)) {
					int bid = flags >> IORING_CQE_BUFFER_SHIFT;
					char *r = rep[rep_next++ % 16];
					int len = snprintf(r, 300, "ok:%.*s", res, pool[bid]);
					provide(bid);
					struct io_uring_sqe *sqe = io_uring_get_sqe(&ring);
					io_uring_prep_send(sqe, c, r, len, 0);
					io_uring_sqe_set_data64(sqe, ((__u64)c << 8) | T_SEND);
				}
				if (res <= 0)
					klaar = 1;
				else if (!(flags & IORING_CQE_F_MORE) && !klaar)
					arm_recv(c);  // multishot gestopt: opnieuw aanzetten
			}
		}
		close(c);
	}
}
