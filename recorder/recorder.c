// Userspace of the recorder: loads recorder.bpf.c, reads the ring buffer and writes raw records (header + content).
// Usage: ./recorder [-n] [-p NAME]... [output.bin]
//   -n       no content, only length and time
//   -p NAME  follow processes with this name (/proc/PID/comm, at most 15 characters); NAME* = name starts with.
//            Repeatable; replaces the default list, so also pass the dependency (e.g. redis-server).
//   -s PATH  libssl the decrypted TLS content is taken from (default: the system one; "" = none)
// Stop with Ctrl+C; stderr shows per process name what was recorded, and the number of missed events (ring buffer full).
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

// Header of each record (40 bytes), followed by datalen bytes of content. Same layout as in recorder.bpf.c.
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

// Uprobes on libssl. If a function is missing (other version), the rest still works.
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
		fprintf(stderr, "libssl not found (%s): TLS is not decrypted\n", path);
		return;
	}
	for (size_t i = 0; i < sizeof(hooks) / sizeof(hooks[0]); i++) {
		LIBBPF_OPTS(bpf_uprobe_opts, enter, .func_name = hooks[i].func);
		LIBBPF_OPTS(bpf_uprobe_opts, leave, .func_name = hooks[i].func, .retprobe = true);
		// the exit first: otherwise a call could be entered and never closed
		// the links stay open until the process stops
		if (!bpf_program__attach_uprobe_opts(hooks[i].leave, -1, path, 0, &leave) ||
		    !bpf_program__attach_uprobe_opts(hooks[i].enter, -1, path, 0, &enter))
			fprintf(stderr, "uprobe on %s failed: %s\n", hooks[i].func, strerror(errno));
	}
}

static const char *default_names[] = { "tgo", "tgoc", "tsrv", "tcli", "node", "java", "ruby", "php", "perl",
	"python3", "redis-server", "memcached", "postgres", "php-fpm8.4", "gunicorn*" };

// Overview per process name, so that a missed service is noticed at recording time and not only at replay.
#define MAX_PID (1 << 22)
#define MAX_SEEN 64 // shortcut: further names are merged into the last line
static unsigned char name_of[MAX_PID], parent_name[MAX_PID]; // index + 1 in seen, 0 = unknown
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
	if (!comm[0]) { // already stopped: a child is named after its parent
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
	} else if (h->kind == 7) { // fork: len = parent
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
			fprintf(stderr, "recorded: %s: %llu messages, processes: %u\n", seen[i].comm, seen[i].msgs,
				seen[i].procs);
	}
	if (tls_conns)
		fprintf(stderr, "TLS: %llu connections, content from libssl\n", tls_conns);
	if (!total)
		fprintf(stderr, "nothing recorded: no followed process had network traffic. Is the name from "
				"/proc/PID/comm in -p?\n");
}

// Put the names to follow into the rodata of the BPF program. Returns -1 on an invalid name.
static int set_targets(struct recorder_bpf *skel, const char **names, int n)
{
	for (int i = 0; i < n; i++) {
		size_t len = strlen(names[i]);
		int prefix = len && names[i][len - 1] == '*';
		len -= prefix;
		if (!len || len > 15) {
			fprintf(stderr, "invalid process name '%s' (1 to 15 characters, optionally followed by *)\n", names[i]);
			return -1;
		}
		memcpy((char *)skel->rodata->targets[i], names[i], len);
		skel->rodata->target_len[i] = len + !prefix;
	}
	skel->rodata->ntargets = n;
	return 0;
}

// Write only the raw struct per event: no text formatting in userspace (that cost too much CPU).
// Turning it into readable lines happens later in Python (rec_check.py).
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
		fprintf(stderr, "open failed\n");
		return 1;
	}
	skel->rodata->capture_data = capture;
	// io_uring_submit_req (from 6.4) or io_uring_submit_sqe (6.1): only load the tracepoint that exists
	struct btf *kbtf = btf__load_vmlinux_btf();
	int has_new = kbtf && btf__find_by_name_kind(kbtf, "btf_trace_io_uring_submit_req", BTF_KIND_TYPEDEF) > 0;
	// io_uring_complete: newer kernels pass a cqe instead of user_data/res/cflags (4 typedef parameters instead of 6)
	int id = kbtf ? btf__find_by_name_kind(kbtf, "btf_trace_io_uring_complete", BTF_KIND_TYPEDEF) : -1;
	const struct btf_type *t = id > 0 ? btf__type_by_id(kbtf, btf__type_by_id(kbtf, id)->type) : NULL;
	const struct btf_type *proto = t ? btf__type_by_id(kbtf, t->type) : NULL; // typedef -> pointer -> prototype
	int cqe_args = proto && btf_vlen(proto) == 4;
	btf__free(kbtf);
	bpf_program__set_autoload(cqe_args ? skel->progs.io_uring_done : skel->progs.io_uring_done_cqe, false);
	bpf_program__set_autoload(has_new ? skel->progs.io_uring_sub_old : skel->progs.io_uring_sub, false);
	if (n ? set_targets(skel, names, n)
	      : set_targets(skel, default_names, sizeof(default_names) / sizeof(default_names[0]))) {
		err = -1;
		goto cleanup;
	}
	err = recorder_bpf__load(skel);
	if (err) {
		fprintf(stderr, "load failed: %d\n", err);
		goto cleanup;
	}
	err = recorder_bpf__attach(skel);
	if (err) {
		fprintf(stderr, "attach failed: %d\n", err);
		goto cleanup;
	}
	if (*libssl)
		attach_tls(skel, libssl);
	rb = ring_buffer__new(bpf_map__fd(skel->maps.rb), handle_event, NULL, NULL);
	if (!rb) {
		fprintf(stderr, "ring buffer failed\n");
		err = 1;
		goto cleanup;
	}

	// Clock record (kind 6): len = wall clock - TAI in ns, so a replay can convert TAI times to wall clock time.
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
	// No wake-up per event in the kernel: we drain the buffer every 10 ms.
	while (!stop) {
		err = ring_buffer__consume(rb);
		if (err < 0 && err != -EINTR)
			break;
		usleep(10000);
	}
	// last events still in the buffer
	ring_buffer__consume(rb);
	print_summary();
	fprintf(stderr, "missed events (ring buffer full): %llu\n", (unsigned long long)read_drops(skel));

cleanup:
	ring_buffer__free(rb);
	recorder_bpf__destroy(skel);
	if (out != stdout)
		fclose(out);
	return err < 0 ? 1 : 0;
}
