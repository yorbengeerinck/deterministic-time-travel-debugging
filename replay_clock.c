// Klokshim (LD_PRELOAD), voor de opname en voor de replay.
//
// Opname ($RECORD_CLOCK_FILE=OPNAME.bin.clock): elke wandklok die de service leest, wordt bewaard (waarde, pid, tid,
// tijdstip). recfile.read_bin voegt dat bestand automatisch bij OPNAME.bin. Wegschrijven gaat via een
// gedeelde mmap met een atomaire teller, zonder extra syscalls of kloklezingen (behalve bij time()).
//
// Replay ($REPLAY_CLOCK_FILE): de service krijgt de wandkloktijd uit de opname. Het bestand is een tabel van int64's:
// vak 0 is de klok van het hele proces; daarna per clientpoort P een blok [teller, n, waarde 0 .. waarde n-1]. Een
// thread die van die client leest, krijgt bij elke kloklezing de volgende waarde (de laatste blijft gelden), zodat
// overlappende verzoeken in threads of geforkte processen elk hun eigen tijden zien.
// Na de blokken staat per lokale poort voor welke clientpoort de service daarop verstuurt: zo weet de proxy van de
// replay welk van twee gelijke verzoeken aan een afhankelijkheid bij welke client hoort.
//
// Wat OpenSSL zelf aan tijd leest (certificaten, sessies) telt niet mee: dat blijft de echte klok en wordt niet
// bewaard. Anders schuiven de waarden op zodra TLS in de replay anders loopt (bv. uit naar de afhankelijkheid).
//
// Alleen de wandklok (CLOCK_REALTIME en varianten) wordt vervangen; de monotone klok blijft echt, want die gebruiken
// programma's voor timeouts. Go leest de klok buiten libc om en merkt hier niets van.
// Bouwen: gcc -shared -fPIC -O2 -o replay_clock.so replay_clock.c -ldl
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

#define PER_PORT 34 // teller, n, 32 waarden (zelfde als Clock in replay.py)
#define SLOTS (1 + 65536 * PER_PORT)
#define OWNERS SLOTS // daarachter: per lokale poort de clientpoort waarvoor verstuurd wordt (0 = onbekend)
#define FILE_SLOTS (SLOTS + 65536)
#define RECORDS (1 << 20) // shortcut: ruim een miljoen kloklezingen per opname, de rest wordt niet bewaard

struct rec { // zelfde layout als struct hdr in recorder.bpf.c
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
static __thread volatile int64_t *mine; // blok van de client waarvan deze thread het laatst las
static __thread int64_t generation, cursor;
static __thread uint32_t my_pid, my_tid; // bewaard: pid en tid opvragen is telkens een syscall
static int64_t tai_offset; // TAI - wandklok: de kernel houdt dat op hele seconden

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

// Komt deze aanroep uit libssl of libcrypto? De laatste aanroepplaatsen worden onthouden: dladdr is niet gratis.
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

// De tijd die de service nu moet zien, of 0 voor de echte klok.
static int64_t fake(void)
{
	attach();
	if (mine && mine[1] > 0) {
		if (mine[0] != generation) { // nieuw verzoek op deze poort
			generation = mine[0];
			cursor = 0;
		}
		int64_t i = cursor < mine[1] ? cursor++ : mine[1] - 1;
		return mine[2 + i];
	}
	return fake_ns ? *fake_ns : 0;
}

// Opname: bewaar wat de service las (value), op wandkloktijd now.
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

// Na een geslaagde leesactie: hoort de andere kant bij een client van de replay, neem dan zijn blok.
// shortcut: een programma dat in een thread leest en in een andere antwoordt, krijgt de klok van het proces; en een
// event loop (Node) houdt het blok van het laatst gelezen verzoek.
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

// met _FORTIFY_SOURCE roept gecompileerde code deze varianten aan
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

// Voor het versturen: gaat dit niet naar een client van de replay, noteer dan voor welke client deze thread werkt.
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
	if (record_log && !ssl) { // time() geeft alleen seconden: voor de volgorde is het exacte moment nodig
		struct timespec ts;
		real_gettime(CLOCK_REALTIME, &ts);
		record(s * 1000000000LL, ts.tv_sec * 1000000000LL + ts.tv_nsec);
	}
	return s;
}
