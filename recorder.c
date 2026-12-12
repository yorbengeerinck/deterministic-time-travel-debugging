// Userspace van de recorder: laadt recorder.bpf.c, leest de ring buffer en schrijft ruwe records (kop + inhoud).
// Gebruik: ./recorder [-n] [-p NAAM]... [uitvoer.bin]
//   -n       geen inhoud, alleen lengte en tijd
//   -p NAAM  volg processen met deze naam (/proc/PID/comm, hoogstens 15 tekens); NAAM* = naam begint zo.
//            Herhaalbaar; vervangt de standaardlijst, dus geef ook de afhankelijkheid (bv. redis-server) mee.
//   -s PAD   libssl waaruit de ontsleutelde TLS-inhoud komt (standaard die van het systeem; "" = niet)
// Stop met Ctrl+C; op stderr komt per procesnaam wat opgenomen is, en het aantal gemiste events (ring buffer vol).
#include <errno.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>
#include <bpf/libbpf.h>
#include <bpf/bpf.h>
#include <bpf/btf.h>
#include "recorder.skel.h"

// Kop van elk record (40 bytes), gevolgd door datalen bytes inhoud. Zelfde layout als in recorder.bpf.c.
struct hdr {
	__u64 tai;
	__u32 pid;
	__u32 tid;
	__s32 fd;
	__u32 kind;
	__s64 len;
	__u32 datalen;
	__u32 pad;
};

static volatile sig_atomic_t stop;
static FILE *out;

static void on_sig(int sig) { (void)sig; stop = 1; }

#define LIBSSL "/usr/lib/x86_64-linux-gnu/libssl.so.3"
static unsigned long long tls_conns;

// Uprobes op libssl. Ontbreekt een functie (andere versie), dan gaat de rest gewoon door.
static void attach_tls(struct recorder_bpf *skel, const char *path)
{
	struct {
		const char *func;
		struct bpf_program *enter, *leave;
	} hooks[] = {
#define IO(f, kind) { f, skel->progs.ssl_io_enter, skel->progs.ssl_##kind##_exit }
#define OTHER(f) { f, skel->progs.ssl_other_enter, skel->progs.ssl_other_exit }
		IO("SSL_read", read), IO("SSL_write", write), IO("SSL_read_ex", read_ex), IO("SSL_write_ex", write_ex),
		OTHER("SSL_do_handshake"), OTHER("SSL_connect"), OTHER("SSL_accept"), OTHER("SSL_shutdown"),
		OTHER("SSL_peek"), OTHER("SSL_peek_ex"),
	};
	if (access(path, R_OK)) {
		fprintf(stderr, "libssl niet gevonden (%s): TLS wordt niet ontsleuteld\n", path);
		return;
	}
	for (size_t i = 0; i < sizeof(hooks) / sizeof(hooks[0]); i++) {
		LIBBPF_OPTS(bpf_uprobe_opts, enter, .func_name = hooks[i].func);
		LIBBPF_OPTS(bpf_uprobe_opts, leave, .func_name = hooks[i].func, .retprobe = true);
		// eerst de uitgang: anders kan een aanroep wel binnenkomen en nooit afgesloten worden
		// de links blijven open tot het proces stopt
		if (!bpf_program__attach_uprobe_opts(hooks[i].leave, -1, path, 0, &leave) ||
		    !bpf_program__attach_uprobe_opts(hooks[i].enter, -1, path, 0, &enter))
			fprintf(stderr, "uprobe op %s mislukt: %s\n", hooks[i].func, strerror(errno));
	}
}

static const char *default_names[] = { "tgo", "tgoc", "tsrv", "tcli", "node", "java", "ruby", "php", "perl",
	"python3", "redis-server", "memcached", "postgres", "php-fpm8.4", "gunicorn*" };

// Overzicht per procesnaam, zodat een gemiste service al bij de opname opvalt en niet pas bij de replay.
#define MAX_PID (1 << 22)
#define MAX_SEEN 64 // shortcut: verdere namen komen samen in de laatste regel
static unsigned char name_of[MAX_PID], parent_name[MAX_PID]; // index + 1 in seen, 0 = onbekend
static struct { char comm[16]; unsigned long long msgs; unsigned procs; } seen[MAX_SEEN];
static int nseen;

static int name_index(__u32 pid)
{
	char path[32], comm[16] = "";
	snprintf(path, sizeof(path), "/proc/%u/comm", pid);
	FILE *f = fopen(path, "r");
	if (f) {
		if (fgets(comm, sizeof(comm), f))
			comm[strcspn(comm, "\n")] = 0;
		fclose(f);
	}
	if (!comm[0]) { // al gestopt: een kind heet zoals zijn ouder
		if (parent_name[pid])
			return parent_name[pid] - 1;
		strcpy(comm, "?");
	}
	for (int i = 0; i < nseen; i++)
		if (strcmp(seen[i].comm, comm) == 0)
			return i;
	if (nseen == MAX_SEEN)
		return MAX_SEEN - 1;
	strcpy(seen[nseen].comm, comm);
	return nseen++;
}

static void count_event(const struct hdr *h)
{
	__u32 pid = h->pid % MAX_PID;
	if (h->kind == 8) {
		tls_conns++;
	} else if (h->kind == 7) { // fork: len = ouder
		__u32 parent = (__u64)h->len % MAX_PID;
		name_of[pid] = 0;
		parent_name[pid] = name_of[parent] ? name_of[parent] : parent_name[parent];
		if (!parent_name[pid])
			parent_name[pid] = name_index(parent) + 1;
	} else if (h->kind == 1 || h->kind == 2) {
		if (!name_of[pid]) {
			name_of[pid] = name_index(pid) + 1;
			seen[name_of[pid] - 1].procs++;
		}
		seen[name_of[pid] - 1].msgs++;
	}
}

static void print_summary(void)
{
	unsigned long long total = 0;
	for (int i = 0; i < nseen; i++) {
		total += seen[i].msgs;
		if (seen[i].msgs)
			fprintf(stderr, "opgenomen: %s: %llu berichten, processen: %u\n", seen[i].comm, seen[i].msgs,
				seen[i].procs);
	}
	if (tls_conns)
		fprintf(stderr, "TLS: %llu verbindingen, inhoud uit libssl\n", tls_conns);
	if (!total)
		fprintf(stderr, "niets opgenomen: geen gevolgd proces had netwerkverkeer. Staat de naam uit "
				"/proc/PID/comm bij -p?\n");
}

// Zet de te volgen namen in de rodata van het BPF-programma. Geeft -1 bij een ongeldige naam.
static int set_targets(struct recorder_bpf *skel, const char **names, int n)
{
	for (int i = 0; i < n; i++) {
		size_t len = strlen(names[i]);
		int prefix = len && names[i][len - 1] == '*';
		len -= prefix;
		if (!len || len > 15) {
			fprintf(stderr, "ongeldige procesnaam '%s' (1 tot 15 tekens, eventueel met * erachter)\n", names[i]);
			return -1;
		}
		memcpy((char *)skel->rodata->targets[i], names[i], len);
		skel->rodata->target_len[i] = len + !prefix;
	}
	skel->rodata->ntargets = n;
	return 0;
}

// Per event alleen de ruwe struct wegschrijven: geen tekstopmaak in de userspace (die kostte te veel CPU).
// Omzetten naar leesbare regels gebeurt later in Python (rec_check.py).
static int handle_event(void *ctx, void *data, size_t size)
{
	(void)ctx;
	if (size < sizeof(struct hdr))
		return 0;
	fwrite(data, size, 1, out);
	count_event(data);
	return 0;
}

static __u64 read_drops(struct recorder_bpf *skel)
{
	int fd = bpf_map__fd(skel->maps.drops);
	int ncpu = libbpf_num_possible_cpus();
	__u64 *vals = calloc(ncpu, sizeof(__u64));
	__u32 k = 0;
	__u64 total = 0;
	if (!vals)
		return 0;
	if (bpf_map_lookup_elem(fd, &k, vals) == 0)
		for (int i = 0; i < ncpu; i++)
			total += vals[i];
	free(vals);
	return total;
}

int main(int argc, char **argv)
{
	struct recorder_bpf *skel = NULL;
	struct ring_buffer *rb = NULL;
	int capture = 1, err = 0, opt, n = 0;
	const char *names[32], *libssl = LIBSSL;

	while ((opt = getopt(argc, argv, "np:s:")) != -1) {
		if (opt == 'n') {
			capture = 0;
		} else if (opt == 's') {
			libssl = optarg;
		} else if (opt == 'p' && n < 32) {
			names[n++] = optarg;
		} else {
			fprintf(stderr, "gebruik: %s [-n] [-p NAAM]... [-s LIBSSL] [uitvoer.bin] (hoogstens 32 namen)\n", argv[0]);
			return 2;
		}
	}
	out = (argc > optind) ? fopen(argv[optind], "w") : stdout;
	if (!out) {
		perror("uitvoer");
		return 1;
	}

	libbpf_set_strict_mode(LIBBPF_STRICT_ALL);
	skel = recorder_bpf__open();
	if (!skel) {
		fprintf(stderr, "open mislukt\n");
		return 1;
	}
	skel->rodata->capture_data = capture;
	// io_uring_submit_req (vanaf 6.4) of io_uring_submit_sqe (6.1): alleen de tracepoint laden die bestaat
	struct btf *kbtf = btf__load_vmlinux_btf();
	int has_new = kbtf && btf__find_by_name_kind(kbtf, "btf_trace_io_uring_submit_req", BTF_KIND_TYPEDEF) > 0;
	btf__free(kbtf);
	bpf_program__set_autoload(has_new ? skel->progs.io_uring_sub_old : skel->progs.io_uring_sub, false);
	if (n ? set_targets(skel, names, n)
	      : set_targets(skel, default_names, sizeof(default_names) / sizeof(default_names[0]))) {
		err = -1;
		goto cleanup;
	}
	err = recorder_bpf__load(skel);
	if (err) {
		fprintf(stderr, "load mislukt: %d\n", err);
		goto cleanup;
	}
	err = recorder_bpf__attach(skel);
	if (err) {
		fprintf(stderr, "attach mislukt: %d\n", err);
		goto cleanup;
	}
	if (*libssl)
		attach_tls(skel, libssl);
	rb = ring_buffer__new(bpf_map__fd(skel->maps.rb), handle_event, NULL, NULL);
	if (!rb) {
		fprintf(stderr, "ring buffer mislukt\n");
		err = 1;
		goto cleanup;
	}

	// Klokrecord (soort 6): len = wandklok - TAI in ns, zodat een replay TAI-tijden naar wandkloktijd omzet.
	{
		struct timespec rt, tai;
		clock_gettime(CLOCK_REALTIME, &rt);
		clock_gettime(CLOCK_TAI, &tai);
		struct hdr h = { 0 };
		h.tai = (__u64)tai.tv_sec * 1000000000ULL + tai.tv_nsec;
		h.pid = getpid();
		h.kind = 6;
		h.len = ((__s64)rt.tv_sec - tai.tv_sec) * 1000000000LL + ((__s64)rt.tv_nsec - tai.tv_nsec);
		fwrite(&h, sizeof(h), 1, out);
	}

	signal(SIGINT, on_sig);
	signal(SIGTERM, on_sig);
	// Geen wake-up per event in de kernel: we lezen de buffer elke 10 ms leeg.
	while (!stop) {
		err = ring_buffer__consume(rb);
		if (err < 0 && err != -EINTR)
			break;
		usleep(10000);
	}
	// laatste events die nog in de buffer zitten
	ring_buffer__consume(rb);
	print_summary();
	fprintf(stderr, "gemiste events (ring buffer vol): %llu\n", (unsigned long long)read_drops(skel));

cleanup:
	ring_buffer__free(rb);
	recorder_bpf__destroy(skel);
	if (out != stdout)
		fclose(out);
	return err < 0 ? 1 : 0;
}
