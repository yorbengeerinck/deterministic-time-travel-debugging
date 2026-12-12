// Controle: io_uring SENDMSG en RECVMSG (twee iovecs). Gebruik: ./uring_msg_check PORT (in de recorder met -p uring_msg_check)
#include <arpa/inet.h>
#include <liburing.h>
#include <netinet/in.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/uio.h>
#include <unistd.h>

int main(int argc, char **argv)
{
	struct io_uring ring;
	io_uring_queue_init(8, &ring, 0);
	int l = socket(AF_INET, SOCK_STREAM, 0), one = 1;
	setsockopt(l, SOL_SOCKET, SO_REUSEADDR, &one, sizeof(one));
	struct sockaddr_in a = { .sin_family = AF_INET, .sin_port = htons(atoi(argv[1])), .sin_addr.s_addr = htonl(INADDR_LOOPBACK) };
	if (bind(l, (struct sockaddr *)&a, sizeof(a)) || listen(l, 4))
		return 1;
	int c = socket(AF_INET, SOCK_STREAM, 0);
	if (connect(c, (struct sockaddr *)&a, sizeof(a)))
		return 1;
	int s = accept(l, 0, 0);
	struct iovec out[2] = { { "hel", 3 }, { "lo!", 3 } };
	struct msghdr mh = { .msg_iov = out, .msg_iovlen = 2 };
	struct io_uring_sqe *sqe = io_uring_get_sqe(&ring);
	io_uring_prep_sendmsg(sqe, c, &mh, 0);
	io_uring_submit_and_wait(&ring, 1);
	struct io_uring_cqe *cqe;
	io_uring_wait_cqe(&ring, &cqe);
	printf("sendmsg %d\n", cqe->res);
	io_uring_cqe_seen(&ring, cqe);
	char b1[4] = {0}, b2[4] = {0};
	struct iovec in[2] = { { b1, 3 }, { b2, 3 } };
	struct msghdr rh = { .msg_iov = in, .msg_iovlen = 2 };
	sqe = io_uring_get_sqe(&ring);
	io_uring_prep_recvmsg(sqe, s, &rh, 0);
	io_uring_submit_and_wait(&ring, 1);
	io_uring_wait_cqe(&ring, &cqe);
	printf("recvmsg %d %.3s%.3s\n", cqe->res, b1, b2);
	io_uring_cqe_seen(&ring, cqe);
	close(c); close(s); close(l);
	return 0;
}
