// Step 3 buffer groups: the server receives through io_uring with a ring buffer group (IOSQE_BUFFER_SELECT). The kernel
// picks the buffer; the app reads the bid from the completion (cqe->flags >> 16). Usage: ./uring_ext_buf PORT
// (bouwen: gcc -O2 -Wall -o uring_ext_buf uring_ext_buf.c -luring)
#include <arpa/inet.h>
#include <liburing.h>
#include <netinet/in.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <unistd.h>

#define BGID 7
#define NBUF 4
#define BUFSZ 256

static struct io_uring ring;
static struct io_uring_buf_ring *br;
static char pool[NBUF][BUFSZ];

static int wait_res(unsigned *flags)
{
	struct io_uring_cqe *cqe;
	io_uring_submit_and_wait(&ring, 1);
	io_uring_wait_cqe(&ring, &cqe);
	int res = cqe->res;
	if (flags)
		*flags = cqe->flags;
	io_uring_cqe_seen(&ring, cqe);
	return res;
}

static void provide(int bid)
{
	io_uring_buf_ring_add(br, pool[bid], BUFSZ, bid, io_uring_buf_ring_mask(NBUF), 0);  // op de volgende plek (tail)
	io_uring_buf_ring_advance(br, 1);
}

int main(int argc, char **argv)
{
	if (argc < 2)
		return 2;
	if (io_uring_queue_init(8, &ring, 0))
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
		struct io_uring_sqe *sqe = io_uring_get_sqe(&ring);
		io_uring_prep_recv(sqe, c, NULL, BUFSZ, 0);
		sqe->flags |= IOSQE_BUFFER_SELECT;
		sqe->buf_group = BGID;
		unsigned flags = 0;
		int n = wait_res(&flags);
		if (n > 0 && (flags & IORING_CQE_F_BUFFER)) {
			int bid = flags >> IORING_CQE_BUFFER_SHIFT;
			char reply[300];
			int len = snprintf(reply, sizeof(reply), "ok:%.*s", n, pool[bid]);
			provide(bid);  // de buffer weer beschikbaar maken
			sqe = io_uring_get_sqe(&ring);
			io_uring_prep_send(sqe, c, reply, len, 0);
			wait_res(NULL);
		}
		close(c);
	}
}
