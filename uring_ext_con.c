// Stap 1 connect: de client maakt de socket en verbindt via io_uring (IORING_OP_SOCKET en IORING_OP_CONNECT),
// sends and reads through io_uring. Usage: ./uring_ext_con PORT
// (bouwen: gcc -O2 -Wall -o uring_ext_con uring_ext_con.c -luring)
#include <arpa/inet.h>
#include <liburing.h>
#include <netinet/in.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <unistd.h>

static struct io_uring ring;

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
	io_uring_prep_socket(io_uring_get_sqe(&ring), AF_INET, SOCK_STREAM, 0, 0);
	int fd = wait_res();
	if (fd < 0)
		return 1;
	struct sockaddr_in a = { .sin_family = AF_INET, .sin_port = htons(atoi(argv[1])), .sin_addr.s_addr = htonl(INADDR_LOOPBACK) };
	io_uring_prep_connect(io_uring_get_sqe(&ring), fd, (struct sockaddr *)&a, sizeof(a));
	int r = wait_res();
	printf("connect %d\n", r);
	if (r)
		return 1;
	io_uring_prep_send(io_uring_get_sqe(&ring), fd, "hallo", 5, 0);
	wait_res();
	char buf[100] = {0};
	io_uring_prep_recv(io_uring_get_sqe(&ring), fd, buf, sizeof(buf) - 1, 0);
	int n = wait_res();
	printf("antwoord %.*s\n", n > 0 ? n : 0, buf);
	close(fd);
	return 0;
}
