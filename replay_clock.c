// Clock shim (LD_PRELOAD), for recording and for replay.
//
// Recording ($RECORD_CLOCK_FILE=RECORDING.bin.clock): every wall clock the service reads is stored (value, pid, tid,
// time). recfile.read_bin adds that file to RECORDING.bin automatically. Writing goes through a shared mmap with an
// atomic counter, without extra syscalls or clock reads (except with time()).
//
// Replay ($REPLAY_CLOCK_FILE): the service gets the wall clock time of the recording. The file is a table of int64:
// slot 0 is the clock of the whole process; after that per client port P a block [counter, n, value 0 .. value n-1].
// A thread that reads from that client gets the next value on every clock read (the last one stays valid), so that
// overlapping requests in threads or forked processes each see their own times.
// After the blocks, per local port, for which client port the service sends on it: that is how the replay proxy knows
// which of two identical requests to a dependency belongs to which client.
//
// What OpenSSL reads itself (certificates, sessions) does not count: that stays the real clock and is not stored.
// Otherwise the values shift as soon as TLS behaves differently in the replay (e.g. off towards the dependency).
//
// Only the wall clock (CLOCK_REALTIME and variants) is replaced; the monotonic clock stays real, because programs use
// it for timeouts. Go reads the clock without libc and is not affected.
// Build: gcc -shared -fPIC -O2 -o replay_clock.so replay_clock.c -ldl
#define _GNU_SOURCE
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <netinet/in.h>
#include <pthread.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/socket.h>
#include <sys/syscall.h>
#include <sys/time.h>
#include <sys/uio.h>
#include <time.h>
#include <unistd.h>

#define PER_PORT 34 // counter, n, 32 values (same as Clock in replay.py)
#define SLOTS (1 + 65536 * PER_PORT)
#define OWNERS SLOTS // after those: per local port the client port it is sending for (0 = unknown)
#define FILE_SLOTS (SLOTS + 65536)
#define RECORDS (1 << 20) // shortcut: about a million clock reads per recording, the rest is not stored

struct rec { // same layout as struct hdr in recorder.bpf.c
	uint64_t tai;
	uint32_t pid, tid;
	int32_t fd;
	uint32_t kind;
	int64_t len;
	uint32_t datalen, pad;
};
struct log {
	int64_t n;
	struct rec r[RECORDS];
};

static volatile int64_t *fake_ns;
static struct log *record_log;
static __thread volatile int64_t *mine; // block of the client this thread last read from
static __thread int64_t generation, cursor;
static __thread uint32_t my_pid, my_tid; // cached: asking pid and tid is a syscall every time
static int64_t tai_offset; // TAI - wall clock: the kernel keeps that in whole seconds

static void forget_ids(void) { my_tid = 0; }

static int real_gettime(clockid_t id, struct timespec *ts)
{
	static int (*real)(clockid_t, struct timespec *);
	if (!real)
		real = dlsym(RTLD_NEXT, "clock_gettime");
	return real(id, ts);
}

static void *map_file(const char *env, size_t size, int writable)
{
	const char *p = getenv(env);
	if (!p)
		return 0;
	int fd = open(p, writable ? O_RDWR | O_CREAT : O_RDONLY, 0600);
	if (fd < 0)
		return 0;
	if (writable && ftruncate(fd, size)) {
		close(fd);
		return 0;
	}
	void *m = mmap(NULL, size, writable ? PROT_READ | PROT_WRITE : PROT_READ, MAP_SHARED, fd, 0);
	close(fd);
	return m == MAP_FAILED ? 0 : m;
}

__attribute__((constructor)) static void attach(void)
{
	static int tried;
	if (tried)
		return;
	int saved = errno;
	fake_ns = map_file("REPLAY_CLOCK_FILE", FILE_SLOTS * sizeof(int64_t), 1);
	record_log = map_file("RECORD_CLOCK_FILE", sizeof(struct log), 1);
	if (record_log) {
		struct timespec rt, tai;
		real_gettime(CLOCK_REALTIME, &rt);
		real_gettime(CLOCK_TAI, &tai);
		tai_offset = (tai.tv_sec - rt.tv_sec + (tai.tv_nsec - rt.tv_nsec > 500000000)
			      - (tai.tv_nsec - rt.tv_nsec < -500000000)) * 1000000000LL;
		pthread_atfork(0, 0, forget_ids);
	}
	tried = 1;
	errno = saved;
}

// Does this call come from libssl or libcrypto? The last call sites are remembered: dladdr is not free.
static int from_openssl(void *caller)
{
	static __thread void *where[8];
	static __thread char answer[8];
	static __thread unsigned next;
	for (int i = 0; i < 8; i++)
		if (where[i] == caller)
			return answer[i];
	Dl_info info;
	int yes = dladdr(caller, &info) && info.dli_fname &&
		  (strstr(info.dli_fname, "/libcrypto.") || strstr(info.dli_fname, "/libssl."));
	unsigned slot = next++ % 8;
	where[slot] = caller;
	answer[slot] = yes;
	return yes;
}

// The time the service should see now, or 0 for the real clock.
static int64_t fake(void)
{
	attach();
	if (mine && mine[1] > 0) {
		if (mine[0] != generation) { // new request on this port
			generation = mine[0];
			cursor = 0;
		}
		int64_t i = cursor < mine[1] ? cursor++ : mine[1] - 1;
		return mine[2 + i];
	}
	return fake_ns ? *fake_ns : 0;
}

// Recording: store what the service read (value), at wall clock time now.
static void record(int64_t value, int64_t now)
{
	attach();
	if (!record_log)
		return;
	int64_t i = __atomic_fetch_add(&record_log->n, 1, __ATOMIC_RELAXED);
	if (i >= RECORDS)
		return;
	if (!my_tid) {
		my_pid = getpid();
		my_tid = syscall(SYS_gettid);
	}
	struct rec *r = &record_log->r[i];
	r->pid = my_pid;
	r->tid = my_tid;
	r->fd = -1;
	r->kind = 9;
	r->len = value;
	__atomic_store_n(&r->tai, (uint64_t)(now + tai_offset), __ATOMIC_RELEASE);
}

// After a successful read: if the other side is a client of the replay, take its block.
// shortcut: a program that reads in one thread and answers in another gets the clock of the process; and an
// event loop (Node) keeps the block of the request it read last.
static ssize_t seen(int fd, ssize_t n)
{
	if (n <= 0)
		return n;
	attach();
	if (!fake_ns)
		return n;
	int saved = errno;
	struct sockaddr_storage a;
	socklen_t len = sizeof(a);
	if (getpeername(fd, (struct sockaddr *)&a, &len) == 0) {
		int port = a.ss_family == AF_INET ? ntohs(((struct sockaddr_in *)&a)->sin_port)
			 : a.ss_family == AF_INET6 ? ntohs(((struct sockaddr_in6 *)&a)->sin6_port) : 0;
		if (port && fake_ns[1 + port * PER_PORT + 1] > 0)
			mine = fake_ns + 1 + port * PER_PORT;
	}
	errno = saved;
	return n;
}

#define REAL(name) \
	static __typeof__(&name) real; \
	if (!real) \
		real = (__typeof__(&name))dlsym(RTLD_NEXT, #name)

ssize_t read(int fd, void *buf, size_t n)
{
	REAL(read);
	return seen(fd, real(fd, buf, n));
}

ssize_t readv(int fd, const struct iovec *iov, int cnt)
{
	REAL(readv);
	return seen(fd, real(fd, iov, cnt));
}

ssize_t recv(int fd, void *buf, size_t n, int flags)
{
	REAL(recv);
	return seen(fd, real(fd, buf, n, flags));
}

ssize_t recvfrom(int fd, void *buf, size_t n, int flags, struct sockaddr *addr, socklen_t *alen)
{
	static ssize_t (*real)(int, void *, size_t, int, struct sockaddr *, socklen_t *);
	if (!real)
		real = dlsym(RTLD_NEXT, "recvfrom");
	return seen(fd, real(fd, buf, n, flags, addr, alen));
}

ssize_t recvmsg(int fd, struct msghdr *msg, int flags)
{
	REAL(recvmsg);
	return seen(fd, real(fd, msg, flags));
}

// with _FORTIFY_SOURCE compiled code calls these variants
ssize_t __read_chk(int fd, void *buf, size_t n, size_t buflen)
{
	static ssize_t (*real)(int, void *, size_t, size_t);
	if (!real)
		real = dlsym(RTLD_NEXT, "__read_chk");
	return seen(fd, real(fd, buf, n, buflen));
}

ssize_t __recv_chk(int fd, void *buf, size_t n, size_t buflen, int flags)
{
	static ssize_t (*real)(int, void *, size_t, size_t, int);
	if (!real)
		real = dlsym(RTLD_NEXT, "__recv_chk");
	return seen(fd, real(fd, buf, n, buflen, flags));
}

static int port_of(const struct sockaddr_storage *a)
{
	return a->ss_family == AF_INET ? ntohs(((const struct sockaddr_in *)a)->sin_port)
	     : a->ss_family == AF_INET6 ? ntohs(((const struct sockaddr_in6 *)a)->sin6_port) : 0;
}

// Before sending: if this does not go to a replay client, note for which client this thread works.
static void sending(int fd)
{
	attach();
	if (!fake_ns)
		return;
	int saved = errno;
	struct sockaddr_storage a;
	socklen_t len = sizeof(a);
	if (getpeername(fd, (struct sockaddr *)&a, &len) == 0) {
		int peer = port_of(&a);
		len = sizeof(a);
		if (peer && fake_ns[1 + peer * PER_PORT + 1] <= 0 && getsockname(fd, (struct sockaddr *)&a, &len) == 0)
			fake_ns[OWNERS + port_of(&a)] = mine ? (mine - fake_ns - 1) / PER_PORT : 0;
	}
	errno = saved;
}

ssize_t write(int fd, const void *buf, size_t n)
{
	REAL(write);
	sending(fd);
	return real(fd, buf, n);
}

ssize_t writev(int fd, const struct iovec *iov, int cnt)
{
	REAL(writev);
	sending(fd);
	return real(fd, iov, cnt);
}

ssize_t send(int fd, const void *buf, size_t n, int flags)
{
	REAL(send);
	sending(fd);
	return real(fd, buf, n, flags);
}

ssize_t sendto(int fd, const void *buf, size_t n, int flags, const struct sockaddr *addr, socklen_t alen)
{
	static ssize_t (*real)(int, const void *, size_t, int, const struct sockaddr *, socklen_t);
	if (!real)
		real = dlsym(RTLD_NEXT, "sendto");
	sending(fd);
	return real(fd, buf, n, flags, addr, alen);
}

ssize_t sendmsg(int fd, const struct msghdr *msg, int flags)
{
	REAL(sendmsg);
	sending(fd);
	return real(fd, msg, flags);
}

int clock_gettime(clockid_t id, struct timespec *ts)
{
	int wall = (id == CLOCK_REALTIME || id == CLOCK_REALTIME_COARSE) && !from_openssl(__builtin_return_address(0));
	int64_t ns = wall ? fake() : 0;
	if (ns > 0) {
		ts->tv_sec = ns / 1000000000LL;
		ts->tv_nsec = ns % 1000000000LL;
		return 0;
	}
	int r = real_gettime(id, ts);
	if (wall && !r) {
		int64_t now = ts->tv_sec * 1000000000LL + ts->tv_nsec;
		record(now, now);
	}
	return r;
}

int gettimeofday(struct timeval *tv, void *tz)
{
	static int (*real)(struct timeval *, void *);
	if (!real)
		real = dlsym(RTLD_NEXT, "gettimeofday");
	int ssl = from_openssl(__builtin_return_address(0));
	int64_t ns = ssl ? 0 : fake();
	if (ns > 0) {
		tv->tv_sec = ns / 1000000000LL;
		tv->tv_usec = (ns % 1000000000LL) / 1000;
		return 0;
	}
	int r = real(tv, tz);
	if (!r && !ssl) {
		int64_t now = tv->tv_sec * 1000000000LL + tv->tv_usec * 1000LL;
		record(now, now);
	}
	return r;
}

time_t time(time_t *t)
{
	static time_t (*real)(time_t *);
	if (!real)
		real = dlsym(RTLD_NEXT, "time");
	int ssl = from_openssl(__builtin_return_address(0));
	int64_t ns = ssl ? 0 : fake();
	if (ns > 0) {
		time_t s = ns / 1000000000LL;
		if (t)
			*t = s;
		return s;
	}
	time_t s = real(t);
	if (record_log && !ssl) { // time() only gives seconds: for the order the exact moment is needed
		struct timespec ts;
		real_gettime(CLOCK_REALTIME, &ts);
		record(s * 1000000000LL, ts.tv_sec * 1000000000LL + ts.tv_nsec);
	}
	return s;
}
