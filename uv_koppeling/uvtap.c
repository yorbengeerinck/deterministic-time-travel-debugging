// uvtap: laadt uvtap.bpf.o en hangt de uprobes aan libuv. Print elke uitgaande schrijf als regel:
//   R <ts_ns> ... kind 1 = uv__read-start (leesbericht van een socket)
//   W <ts_ns> <pid> <tid> <kind> <out_stream> <out_fd> <cur_stream> <cur_fd> <lengte> <data (hex)>
// kind: 2 = uv_write2, 3 = uv_try_write. cur_fd = -1 als er geen leesbericht loopt op die thread.
#include <errno.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <bpf/libbpf.h>
#include <bpf/bpf.h>

#define LIB "/usr/lib/x86_64-linux-gnu/libuv.so.1.0.0"
#define OFF_READ 0x1bfb0
#define OFF_WRITE2 0x1d740
#define OFF_TRY 0x1da90
#define OFF_CLOSE 0x1dc00
#define OFF_CONNECT 0xec80
#define OFF_ACCEPT 0x1d460

struct ev {
	unsigned long long ts;
	unsigned int pid, tid, kind;
	int fd;
	unsigned long long stream, cur;
	int curfd;
	unsigned int len;
	char data[32];
};

static volatile int stop;
static void on_sig(int s) { (void)s; stop = 1; }

static int handle(void *ctx, void *data, size_t sz)
{
	const struct ev *e = data;
	(void)ctx; (void)sz;
	printf("%s %llu %u %u %u %llx %d %llx %d %u ", e->kind == 1 ? "R" : e->kind == 4 ? "C" : e->kind >= 5 ? "K" : "W", e->ts, e->pid, e->tid, e->kind, e->stream, e->fd, e->cur, e->curfd, e->len);
	for (unsigned int i = 0; i < e->len && i < 32; i++)
		printf("%02x", (unsigned char)e->data[i]);
	printf("\n");
	fflush(stdout);
	return 0;
}

static int attach(struct bpf_program *p, unsigned long off, int ret)
{
	LIBBPF_OPTS(bpf_uprobe_opts, o, .retprobe = ret);
	struct bpf_link *l = bpf_program__attach_uprobe_opts(p, -1, LIB, off, &o);
	if (!l) {
		fprintf(stderr, "uprobe 0x%lx mislukt: %s\n", off, strerror(errno));
		return -1;
	}
	return 0;
}

int main(void)
{
	struct bpf_object *obj = bpf_object__open_file("uvtap.bpf.o", NULL);
	if (!obj || bpf_object__load(obj)) {
		fprintf(stderr, "laden mislukt\n");
		return 1;
	}
	struct bpf_program *rd = bpf_object__find_program_by_name(obj, "read_enter");
	struct bpf_program *rr = bpf_object__find_program_by_name(obj, "read_ret");
	struct bpf_program *w2 = bpf_object__find_program_by_name(obj, "write2_enter");
	struct bpf_program *tw = bpf_object__find_program_by_name(obj, "try_write_enter");
	struct bpf_program *cl = bpf_object__find_program_by_name(obj, "stream_close_enter");
	struct bpf_program *cn = bpf_object__find_program_by_name(obj, "connect_enter");
	struct bpf_program *ac = bpf_object__find_program_by_name(obj, "accept_enter");
	if (attach(rd, OFF_READ, 0) || attach(rr, OFF_READ, 1) || attach(w2, OFF_WRITE2, 0) || attach(tw, OFF_TRY, 0) || attach(cl, OFF_CLOSE, 0) || attach(cn, OFF_CONNECT, 0) || attach(ac, OFF_ACCEPT, 0))
		return 1;
	struct ring_buffer *rb = ring_buffer__new(bpf_object__find_map_fd_by_name(obj, "rb"), handle, NULL, NULL);
	signal(SIGINT, on_sig);
	signal(SIGTERM, on_sig);
	fprintf(stderr, "uvtap draait\n");
	while (!stop) {
		int n = ring_buffer__poll(rb, 200);
		if (n < 0 && n != -EINTR)
			break;
	}
	ring_buffer__free(rb);
	bpf_object__close(obj);
	return 0;
}
