// Zelfde race als race_app.py, in C (rauwe RESP). Bouwen: gcc -O2 -o tcli race_app.c ; gebruik: ./tcli PORT
#include <arpa/inet.h>
#include <netinet/in.h>
#include <pthread.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <time.h>
#include <unistd.h>

static void die(const char *what) { perror(what); exit(1); }

static struct sockaddr_in addr(const char *host, int port)
{
	struct sockaddr_in a = { .sin_family = AF_INET, .sin_port = htons(port) };
	if (inet_pton(AF_INET, host, &a.sin_addr) != 1)
		die("adres");
	return a;
}

// Stuur een commando en geef het antwoord terug als getal (0 bij +OK of $-1).
static int cmd(int redis, const char *request)
{
	char buf[256];
	size_t n = 0;
	if (write(redis, request, strlen(request)) < 0)
		die("redis write");
	for (;;) {
		ssize_t r = read(redis, buf + n, sizeof(buf) - 1 - n);
		if (r <= 0)
			die("redis read");
		n += r;
		buf[n] = 0;
		char *nl = strchr(buf, '\n');
		if (!nl)
			continue;
		if (buf[0] != '$' || buf[1] == '-')
			return 0;
		if (strchr(nl + 1, '\n'))
			return atoi(nl + 1);
	}
}

static int connect_redis(void)
{
	const char *host = getenv("REDIS_HOST"), *port = getenv("REDIS_PORT");
	struct sockaddr_in r = addr(host ? host : "127.0.0.1", port ? atoi(port) : 6379);
	int fd = socket(AF_INET, SOCK_STREAM, 0);
	if (connect(fd, (struct sockaddr *)&r, sizeof(r)))
		die("redis connect");
	return fd;
}

static void handle(int c, int redis)
{
	char req[4096], set[128], num[16], date[64], reply[256];
	if (read(c, req, sizeof(req)) <= 0) {
		close(c);
		return;
	}
	int stock = cmd(redis, "*2\r\n$3\r\nGET\r\n$5\r\nstock\r\n");
	const char *body = "sold-out";
	if (stock > 0) {
		usleep(5000); // bewust venster: de andere service leest nu dezelfde waarde
		int len = snprintf(num, sizeof(num), "%d", stock - 1);
		snprintf(set, sizeof(set), "*3\r\n$3\r\nSET\r\n$5\r\nstock\r\n$%d\r\n%s\r\n", len, num);
		cmd(redis, set);
		body = "ok";
	}
	time_t now = time(NULL);
	struct tm tm;
	strftime(date, sizeof(date), "%a, %d %b %Y %H:%M:%S GMT", gmtime_r(&now, &tm));
	int len = snprintf(reply, sizeof(reply),
			   "HTTP/1.1 200 OK\r\nDate: %s\r\nContent-Length: %zu\r\nConnection: close\r\n\r\n%s",
			   date, strlen(body), body);
	if (write(c, reply, len) < 0)
		perror("client write");
	close(c);
}

// THREADED: een thread per verzoek, elk met zijn eigen Redis-verbinding
static void *worker(void *arg)
{
	int redis = connect_redis();
	handle((int)(intptr_t)arg, redis);
	close(redis);
	return NULL;
}

int main(int argc, char **argv)
{
	if (argc < 2)
		return 2;
	int threaded = getenv("THREADED") != NULL;
	int shared = threaded ? -1 : connect_redis();
	struct sockaddr_in me = addr("0.0.0.0", atoi(argv[1]));
	int s = socket(AF_INET, SOCK_STREAM, 0), one = 1;
	setsockopt(s, SOL_SOCKET, SO_REUSEADDR, &one, sizeof(one));
	if (bind(s, (struct sockaddr *)&me, sizeof(me)) || listen(s, 64))
		die("listen");
	for (;;) { // zonder THREADED: één verzoek tegelijk, de race zit tussen A en B
		int c = accept(s, 0, 0);
		if (c < 0)
			continue;
		if (!threaded) {
			handle(c, shared);
			continue;
		}
		pthread_t t;
		if (pthread_create(&t, NULL, worker, (void *)(intptr_t)c))
			die("thread");
		pthread_detach(t);
	}
}
