// eBPF-kern van de recorder: legt socket-verkeer vast in een ring buffer, met volledige inhoud (tot 8 KB per event)
// en het openen en sluiten van verbindingen, zodat een replay de bytestroom per verbinding kan afspelen.
// fexit-probes (BPF-trampolines): argumenten en returnwaarde in één probe, geen enter/exit-paar.
// Bouwen: zie Makefile.rec. Vereist BTF (/sys/kernel/btf/vmlinux) en vmlinux.h.
#include "vmlinux.h"
#include <bpf/bpf_helpers.h>
#include <bpf/bpf_tracing.h>
#include <bpf/bpf_core_read.h>

// shortcut: events groter dan 8 KB worden afgekapt (len > datalen), splitsen in meerdere events als dat nodig is
#define MAX_DATA 8192

// soorten events
#define K_SEND 1
#define K_RECV 2
#define K_ACCEPT 3 // binnenkomende verbinding
#define K_SOCKET 4 // uitgaande socket (client-kant)
#define K_CLOSE 5
// 6 = klokrecord (userspace)
#define K_FORK 7 // nieuw kindproces: pid = kind, len = ouder
#define K_TLS 8  // deze verbinding is vanaf nu TLS: wat volgt is de ontsleutelde inhoud

// waarde in socks
#define S_PLAIN 1
#define S_TLS 2

char LICENSE[] SEC("license") = "GPL";

// 1 = inhoud meekopiëren, 0 = alleen lengte en tijd. Wordt door userspace gezet.
const volatile int capture_data = 1;

struct sock_key {
	__u32 pid;
	__s32 fd;
};

// Vaste kop (40 bytes), gevolgd door datalen bytes inhoud. Zelfde layout in recorder.c en de Python-lezers.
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

struct event {
	struct hdr h;
	__u8 data[MAX_DATA];
};

struct {
	__uint(type, BPF_MAP_TYPE_HASH);
	__uint(max_entries, 65536);
	__type(key, struct sock_key);
	__type(value, __u8);
} socks SEC(".maps");

struct {
	__uint(type, BPF_MAP_TYPE_RINGBUF);
	__uint(max_entries, 1 << 25); // 32 MB: met volledige inhoud zijn events groter
} rb SEC(".maps");

// Werkbuffer per CPU: een event van 8 KB past niet op de BPF-stack.
struct {
	__uint(type, BPF_MAP_TYPE_PERCPU_ARRAY);
	__uint(max_entries, 1);
	__type(key, __u32);
	__type(value, struct event);
} scratch SEC(".maps");

struct {
	__uint(type, BPF_MAP_TYPE_PERCPU_ARRAY);
	__uint(max_entries, 1);
	__type(key, __u32);
	__type(value, __u64);
} drops SEC(".maps");

static __always_inline void count_drop(void)
{
	__u32 k = 0;
	__u64 *d = bpf_map_lookup_elem(&drops, &k);
	if (d)
		__sync_fetch_and_add(d, 1);
}

// Welke processen we volgen: namen zoals in /proc/PID/comm, gezet door userspace (recorder -p).
#define MAX_NAMES 32
const volatile char targets[MAX_NAMES][16];
const volatile int target_len[MAX_NAMES]; // aantal te vergelijken bytes: met de NUL = exact, zonder = begint met
const volatile int ntargets;

static __always_inline int is_target_task(struct task_struct *task)
{
	// de naam van het proces (hoofdthread), niet van de thread: Java accepteert bv. in "HTTP-Dispatcher"
	char c[16] = {};
	BPF_CORE_READ_STR_INTO(&c, task, group_leader, comm);
	for (int i = 0; i < MAX_NAMES && i < ntargets; i++) {
		int n = target_len[i], j;
		for (j = 0; j < 16; j++)
			if (j >= n || c[j] != targets[i][j])
				break;
		if (n > 0 && j >= n)
			return 1;
	}
	return 0;
}

static __always_inline int is_target(void)
{
	return is_target_task((struct task_struct *)bpf_get_current_task());
}

// Schrijf een event (kop + n bytes uit buf) naar de ring buffer. buf mag NULL zijn bij n == 0.
static __always_inline void output_as(__u32 pid, __u32 tid, int fd, __u32 kind, long len, const void *buf, __u32 n)
{
	__u32 zero = 0;
	struct event *ev = bpf_map_lookup_elem(&scratch, &zero);
	if (!ev)
		return;
	ev->h.tai = bpf_ktime_get_tai_ns();
	ev->h.pid = pid;
	ev->h.tid = tid;
	ev->h.fd = fd;
	ev->h.kind = kind;
	ev->h.len = len;
	ev->h.datalen = 0;
	ev->h.pad = 0;
	if (n > MAX_DATA)
		n = MAX_DATA;
	if (n > 0 && bpf_probe_read_user(ev->data, n, buf) == 0)
		ev->h.datalen = n;
	else
		n = 0;
	if (bpf_ringbuf_output(&rb, ev, sizeof(struct hdr) + n, BPF_RB_NO_WAKEUP))
		count_drop();
}

static __always_inline void output(int fd, __u32 kind, long len, const void *buf, __u32 n)
{
	__u64 pt = bpf_get_current_pid_tgid();
	output_as(pt >> 32, (__u32)pt, fd, kind, len, buf, n);
}

// Socket aanmaken of accepteren: fd onthouden voor deze pid (alleen doelprocessen) en een open-event sturen.
// io_uring: het socketobject (struct socket *) hoort bij (pid, fd); zo koppelt een io_uring-verzoek aan een socket.
// shortcut: alleen sockets die we via fd zien (socket, accept); accept/connect via io_uring zelf niet.
struct sock_owner {
	__u32 pid;
	__s32 fd;
};

struct {
	__uint(type, BPF_MAP_TYPE_HASH);
	__uint(max_entries, 65536);
	__type(key, __u64); // struct socket *
	__type(value, struct sock_owner);
} sock_owner SEC(".maps");

static __always_inline void remember_socket(__u32 pid, __s32 fd)
{
	struct task_struct *task = (struct task_struct *)bpf_get_current_task();
	struct file **table = BPF_CORE_READ(task, files, fdt, fd);
	struct file *file = 0;
	if (!table || bpf_probe_read_kernel(&file, sizeof(file), &table[fd]) || !file)
		return;
	__u64 sock = (__u64)BPF_CORE_READ(file, private_data);
	struct sock_owner o = { .pid = pid, .fd = fd };
	if (sock)
		bpf_map_update_elem(&sock_owner, &sock, &o, BPF_ANY);
}

static __always_inline int track_fd(long ret, __u32 kind)
{
	if (ret < 0 || !is_target())
		return 0;
	struct sock_key key = { .pid = bpf_get_current_pid_tgid() >> 32, .fd = (__s32)ret };
	__u8 one = 1;
	bpf_map_update_elem(&socks, &key, &one, BPF_ANY);
	remember_socket(key.pid, key.fd);
	output((__s32)ret, kind, 0, 0, 0);
	return 0;
}

#define MAX_FD 16384

// io_uring: een nieuw socketfd (accept of socket) of een socket die we bij connect alsnog zien. Het proces is dat
// van het verzoek. Het socketobject (sock_owner) krijgt dan zijn (pid, fd) voor de latere SEND/RECV.
static __always_inline void uring_fd(struct task_struct *task, __s32 fd, struct file *file, __u32 kind)
{
	__u64 sock = (__u64)BPF_CORE_READ(file, private_data);
	if (!sock)
		return;
	__u32 pid = BPF_CORE_READ(task, tgid);
	struct sock_key key = { .pid = pid, .fd = fd };
	__u8 one = 1;
	bpf_map_update_elem(&socks, &key, &one, BPF_ANY);
	struct sock_owner o = { .pid = pid, .fd = fd };
	bpf_map_update_elem(&sock_owner, &sock, &o, BPF_ANY);
	output_as(pid, (__u32)BPF_CORE_READ(task, pid), fd, kind, 0, 0, 0);
}

// Zoekt het fd van een socketobject in de fd-tabel van een proces (voor connect op een socket die we niet kennen).
struct find_fd {
	struct task_struct *task;
	__u64 sock;
	__s32 fd;
	struct file *file;
};

static long find_fd_cb(__u32 i, void *ctx)
{
	struct find_fd *f = ctx;
	struct task_struct *task = f->task;
	struct file **table = BPF_CORE_READ(task, files, fdt, fd);
	struct file *file = 0;
	if (!table || bpf_probe_read_kernel(&file, sizeof(file), &table[i]) || !file)
		return 0;
	if ((__u64)BPF_CORE_READ(file, private_data) != f->sock)
		return 0;
	f->fd = i;
	f->file = file;
	return 1;
}

#define NR_IO_URING_ENTER 426 // x86-64

#define S_IFMT 0170000
#define S_IFSOCK 0140000

// Een nieuw fd dat io_uring installeert (accept, socket): fd_install gaat langs de kernel-functie, ook bij een
// gewone accept of socket. Dat dubbel tellen voorkomen we zo: alleen als de thread in io_uring_enter zit (ook de
// task_work bij de terugkeer daarvan: orig_ax is dan nog io_uring_enter) of als het een io_uring-thread is ("iou-").
// Een gewone accept of socket heeft een ander syscallnummer en wordt door de syscall-hooks gezien. Geen hook op
// elke syscall nodig (die kostte gemeten 0,3 us per syscall op het hele systeem).
// shortcut: task_work die bij de terugkeer van een andere syscall draait, wordt niet gezien.
SEC("kprobe/fd_install")
int BPF_KPROBE(fd_install_hook, unsigned int fd, struct file *file)
{
	char comm[8] = {};
	bpf_get_current_comm(comm, sizeof(comm));
	int worker = comm[0] == 'i' && comm[1] == 'o' && comm[2] == 'u' && comm[3] == '-';
	if (!worker) {
		struct pt_regs *regs = (struct pt_regs *)bpf_task_pt_regs(bpf_get_current_task_btf());
		if (BPF_CORE_READ(regs, orig_ax) != NR_IO_URING_ENTER)
			return 0;
	}
	if ((BPF_CORE_READ(file, f_inode, i_mode) & S_IFMT) != S_IFSOCK)
		return 0;
	struct task_struct *task = (struct task_struct *)bpf_get_current_task();
	if (!is_target_task(task))
		return 0;
	// SS_CONNECTED (3): een geaccepteerde verbinding; anders een nieuwe socket
	struct socket *sk = (struct socket *)BPF_CORE_READ(file, private_data);
	int state = BPF_CORE_READ(sk, state);
	uring_fd(task, fd, file, state == 3 ? K_ACCEPT : K_SOCKET);
	return 0;
}

// Buffergroepen (ring-provided buffers, io_uring_setup_buf_ring). Bij IOSQE_BUFFER_SELECT kiest de kernel de buffer;
// de bijbehorende adres staat dan niet meer in het verzoek (sr->buf is 0). We zoeken de buffer op via bid (uit de
// completion, cqe->flags >> 16) in de ring van de groep (bgid, uit het verzoek). De ring staat in het kernelgeheugen
// als bl->buf_ring; de inhoud van die buffer blijft staan tot de app hem opnieuw aanbiedt, en die komt na de
// completion, dus bij de tracepoint is hij nog geldig.
// shortcut: alleen bgid < 64 (de array io_bl voor 6.4, één niveau van de xarray io_bl_xa daarna), alleen
// ring-buffers (geen legacy PROVIDE_BUFFERS).
#define IORING_CQE_F_BUFFER (1U << 0)
#define IORING_CQE_BUFFER_SHIFT 16

struct buf_search {
	__u16 bid;
	__u32 nr;
	__u64 ring;
	__u64 addr;
	__u32 len;
	int found;
};

static long find_buf_cb(__u32 i, void *ctx)
{
	struct buf_search *s = ctx;
	struct io_uring_buf b;
	__u64 at = s->ring + (__u64)i * sizeof(struct io_uring_buf); // geen aparte kop: de staart zit in bufs[0].resv
	if (bpf_probe_read_kernel(&b, sizeof(b), (void *)at))
		return 1;
	if (b.bid != s->bid)
		return 0;
	s->addr = b.addr;
	s->len = b.len;
	s->found = 1;
	return 1;
}

// Kernels voor 6.4 (bv. 6.1) houden groepen met bgid < 64 in een gewone array ctx->io_bl, niet in io_bl_xa.
struct io_ring_ctx___old {
	struct io_buffer_list *io_bl;
} __attribute__((preserve_access_index));

// Adres van de gekozen buffer, of 0 als we hem niet vinden.
static __always_inline __u64 selected_buf(struct io_ring_ctx *ctx, __u32 bgid, __u16 bid)
{
	if (bgid >= 64)
		return 0;
	__u64 bl = 0;
	struct io_ring_ctx___old *old = (void *)ctx;
	if (bpf_core_field_exists(old->io_bl)) {
		__u64 arr = (__u64)BPF_CORE_READ(old, io_bl);
		if (!arr)
			return 0;
		bl = arr + (__u64)bgid * bpf_core_type_size(struct io_buffer_list);
	} else {
		__u64 head = 0; // ctx->io_bl_xa.xa_head
		if (bpf_probe_read_kernel(&head, sizeof(head), (void *)((__u64)ctx + bpf_core_field_offset(struct io_ring_ctx, io_bl_xa) + bpf_core_field_offset(struct xarray, xa_head))))
			return 0;
		if (!head)
			return 0;
		if ((head & 3) != 2) { // geen knoop: de ingang zelf, op index 0
			if (bgid == 0)
				bl = head;
		} else {
			__u64 slot = head - 2 + bpf_core_field_offset(struct xa_node, slots) + (__u64)bgid * 8;
			if (bpf_probe_read_kernel(&bl, sizeof(bl), (void *)slot))
				return 0;
		}
	}
	if (!bl)
		return 0;
	struct io_buffer_list *list = (struct io_buffer_list *)bl;
	struct buf_search s = { .bid = bid, .ring = (__u64)BPF_CORE_READ(list, buf_ring), .nr = BPF_CORE_READ(list, nr_entries) };
	if (!s.ring || s.nr > 4096)
		return 0;
	bpf_loop(s.nr, find_buf_cb, &s, 0);
	return s.found ? s.addr : 0;
}

// Voltooide io_uring-verzoeken: SEND (26) en RECV (27). De bytes staan in de buffer van het verzoek (bij RECV zijn
// ze net ontvangen). Het proces is dat van de socket, niet van de worker die het afhandelde. CONNECT (16) is gelukt
// bij res 0: dan kennen we de socket als we hem nog niet zagen. Zie ook fd_install_hook.
// shortcut: geen SENDMSG/RECVMSG via io_uring.
// Multishot RECV: de kernel posteert de volgende completions als aux-CQE, zonder verzoek in de tracepoint (req is 0).
// Daarom onthouden we bij het indienen het verzoek per (ring, user_data); het blijft zolang de multishot loopt.
// (Het verzoek is dan nog geldig; we wissen het bij de laatste completion, zonder IORING_CQE_F_MORE.)
struct recv_key {
	__u64 ctx;
	__u64 ud;
};

struct {
	__uint(type, BPF_MAP_TYPE_LRU_HASH);
	__uint(max_entries, 4096);
	__type(key, struct recv_key);
	__type(value, __u64); // struct io_kiocb *
} recv_req SEC(".maps");

static __always_inline int note_recv_req(struct io_kiocb *req)
{
	if (BPF_CORE_READ(req, opcode) != 27)
		return 0;
	struct recv_key k = { .ctx = (__u64)BPF_CORE_READ(req, ctx), .ud = BPF_CORE_READ(req, cqe.user_data) };
	__u64 r = (__u64)req;
	bpf_map_update_elem(&recv_req, &k, &r, BPF_ANY);
	return 0;
}

// Dezelfde tracepoint heet io_uring_submit_req vanaf 6.4 en io_uring_submit_sqe ervoor (met een extra argument).
// recorder.c laadt alleen de versie die de kernel kent.
SEC("tp_btf/io_uring_submit_req")
int BPF_PROG(io_uring_sub, struct io_kiocb *req)
{ return note_recv_req(req); }

SEC("tp_btf/io_uring_submit_sqe")
int BPF_PROG(io_uring_sub_old, struct io_kiocb *req, bool force_nonblock)
{ return note_recv_req(req); }

#define IORING_CQE_F_MORE (1U << 1)

// Aux-completion van een multishot RECV: res = bytes, de buffer is gekozen (cflags), het verzoek zit in recv_req.
static __always_inline void multishot_recv(void *tp_ctx, __u64 user_data, int res, __u32 cflags)
{
	struct recv_key k = { .ctx = (__u64)tp_ctx, .ud = user_data };
	__u64 *rp = bpf_map_lookup_elem(&recv_req, &k);
	if (!rp)
		return;
	if (!(cflags & IORING_CQE_F_MORE))
		bpf_map_delete_elem(&recv_req, &k);
	if (res <= 0)
		return;
	struct io_kiocb *r = (struct io_kiocb *)*rp;
	struct file *file = BPF_CORE_READ(r, file);
	__u64 sock = (__u64)BPF_CORE_READ(file, private_data);
	struct sock_owner *o = bpf_map_lookup_elem(&sock_owner, &sock);
	if (!o)
		return;
	struct io_sr_msg *sr = (struct io_sr_msg *)((void *)r + __builtin_offsetof(struct io_kiocb, cmd));
	void *buf = 0;
	if (cflags & IORING_CQE_F_BUFFER)
		buf = (void *)selected_buf(tp_ctx, BPF_CORE_READ(sr, buf_group), cflags >> IORING_CQE_BUFFER_SHIFT);
	__u32 n = res < MAX_DATA ? res : MAX_DATA;
	output_as(o->pid, o->pid, o->fd, K_RECV, res, buf, capture_data && buf ? n : 0);
}

SEC("tp_btf/io_uring_complete")
int BPF_PROG(io_uring_done, void *tp_ctx, struct io_kiocb *req, __u64 user_data, int res, __u32 cflags)
{
	if (!req) {
		multishot_recv(tp_ctx, user_data, res, cflags);
		return 0;
	}
	__u8 opcode = BPF_CORE_READ(req, opcode);
	if (opcode == 16) {
		// shortcut: connect op een socket die we nog niet kennen zoekt het fd in de fd-tabel (bpf_loop over MAX_FD)
		struct task_struct *task = BPF_CORE_READ(req, task);
		struct file *file = BPF_CORE_READ(req, file);
		__u64 sock = (__u64)BPF_CORE_READ(file, private_data);
		if (res != 0 || !task || !sock || !is_target_task(task) || bpf_map_lookup_elem(&sock_owner, &sock))
			return 0;
		struct find_fd f = { .task = task, .sock = sock, .fd = -1 };
		bpf_loop(MAX_FD, find_fd_cb, &f, 0);
		if (f.fd >= 0)
			uring_fd(task, f.fd, f.file, K_SOCKET);
		return 0;
	}
	if (res <= 0)
		return 0;
	if (opcode != 26 && opcode != 27 && opcode != 9 && opcode != 10)
		return 0;
	struct file *file = BPF_CORE_READ(req, file);
	__u64 sock = (__u64)BPF_CORE_READ(file, private_data);
	struct sock_owner *o = bpf_map_lookup_elem(&sock_owner, &sock);
	if (!o)
		return 0;
	struct io_sr_msg *sr = (struct io_sr_msg *)((void *)req + __builtin_offsetof(struct io_kiocb, cmd));
	if (opcode == 9 || opcode == 10) {
		// SENDMSG/RECVMSG: de iovecs staan in het user_msghdr; bij voltooiing zijn de bytes klaar
		struct user_msghdr m;
		void *umsg = BPF_CORE_READ(sr, umsg);
		if (!umsg || bpf_probe_read_user(&m, sizeof(m), umsg))
			return 0;
		long left = res;
		for (int i = 0; i < 8 && i < m.msg_iovlen && left > 0; i++) {
			struct iovec v;
			if (bpf_probe_read_user(&v, sizeof(v), (char *)m.msg_iov + i * sizeof(struct iovec)))
				break;
			long n = v.iov_len < left ? v.iov_len : left;
			output_as(o->pid, o->pid, o->fd, opcode == 9 ? K_SEND : K_RECV, n, v.iov_base,
				  capture_data ? (__u32)(n < MAX_DATA ? n : MAX_DATA) : 0);
			left -= n;
		}
		return 0;
	}
	void *buf = BPF_CORE_READ(sr, buf);
	if (!buf && (cflags & IORING_CQE_F_BUFFER))
		buf = (void *)selected_buf(tp_ctx, BPF_CORE_READ(sr, buf_group), cflags >> IORING_CQE_BUFFER_SHIFT);
	__u32 n = res < MAX_DATA ? res : MAX_DATA;
	output_as(o->pid, o->pid, o->fd, opcode == 26 ? K_SEND : K_RECV, res, buf, capture_data ? n : 0);
	return 0;
}

// Forkende services (prefork, of een proces per verzoek): het kind erft de gevolgde sockets van de ouder.
// shortcut: alleen fd's onder MAX_FD (16384) gaan mee; verhogen als een service er meer open heeft op het moment van fork.
struct family {
	__u32 parent; // 0 = niets overnemen, alleen wissen
	__u32 pid;
};

static long inherit_fd(__u32 fd, void *ctx)
{
	struct family *f = ctx;
	struct sock_key to = { .pid = f->pid, .fd = fd };
	if (f->parent) {
		struct sock_key from = { .pid = f->parent, .fd = fd };
		__u8 *v = bpf_map_lookup_elem(&socks, &from);
		if (v) {
			__u8 state = *v;
			bpf_map_update_elem(&socks, &to, &state, BPF_ANY);
			return 0;
		}
	}
	bpf_map_delete_elem(&socks, &to); // ook restanten van een vorig proces met dezelfde pid
	return 0;
}

SEC("tp_btf/sched_process_fork")
int BPF_PROG(handle_fork, struct task_struct *parent, struct task_struct *child)
{
	struct family f = { .parent = parent->tgid, .pid = child->tgid };
	if (f.parent == f.pid || !is_target()) // een nieuwe thread deelt de pid al
		return 0;
	// vóór het kind loopt en vóór de ouder zijn kopie sluit: eerst melden, dan de fd's overnemen
	__u32 zero = 0;
	struct event *ev = bpf_map_lookup_elem(&scratch, &zero);
	if (!ev)
		return 0;
	__builtin_memset(&ev->h, 0, sizeof(ev->h));
	ev->h.tai = bpf_ktime_get_tai_ns();
	ev->h.pid = f.pid;
	ev->h.tid = f.pid;
	ev->h.fd = -1;
	ev->h.kind = K_FORK;
	ev->h.len = f.parent;
	if (bpf_ringbuf_output(&rb, ev, sizeof(struct hdr), BPF_RB_NO_WAKEUP))
		count_drop();
	bpf_loop(MAX_FD, inherit_fd, &f, 0);
	return 0;
}

// Na exec is het een ander programma: geërfde fd's niet blijven volgen (de meeste sluiten met CLOEXEC).
SEC("tp/sched/sched_process_exec")
int handle_exec(void *ctx)
{
	struct family f = { .pid = bpf_get_current_pid_tgid() >> 32 };
	if (is_target())
		bpf_loop(MAX_FD, inherit_fd, &f, 0);
	return 0;
}

// Een proces dat stopt zonder close(): anders loopt de tabel vol bij een proces per verzoek.
// shortcut: wist al als de hoofdthread stopt; een programma dat daarna in andere threads doorwerkt verliest zijn sockets.
SEC("tp/sched/sched_process_exit")
int handle_exit(void *ctx)
{
	__u64 pt = bpf_get_current_pid_tgid();
	struct family f = { .pid = pt >> 32 };
	if (f.pid == (__u32)pt && is_target())
		bpf_loop(MAX_FD, inherit_fd, &f, 0);
	return 0;
}

// Op de syscall-wrappers en niet op tracepoints van syscalls: één zo'n tracepoint zet het trage syscallpad aan voor
// elk proces en elke syscall (gemeten: 30 ns per syscall op het hele systeem). Een fentry/fexit kost alleen hier.
SEC("fexit/__x64_sys_socket")
int BPF_PROG(fx_socket, const struct pt_regs *regs, long ret)
{
	return track_fd(ret, K_SOCKET);
}

SEC("fexit/__x64_sys_accept4")
int BPF_PROG(fx_accept4, const struct pt_regs *regs, long ret)
{
	return track_fd(ret, K_ACCEPT);
}

SEC("fexit/__x64_sys_accept")
int BPF_PROG(fx_accept, const struct pt_regs *regs, long ret)
{
	return track_fd(ret, K_ACCEPT);
}

SEC("fentry/__x64_sys_close")
int BPF_PROG(fe_close, const struct pt_regs *regs)
{
	struct sock_key key = { .pid = bpf_get_current_pid_tgid() >> 32, .fd = (__s32)BPF_CORE_READ(regs, di) };
	if (!bpf_map_lookup_elem(&socks, &key))
		return 0;
	output(key.fd, K_CLOSE, 0, 0, 0);
	bpf_map_delete_elem(&socks, &key);
	return 0;
}

// TLS: uprobes op libssl (userspace hangt ze eraan). Zolang een thread in een SSL-functie zit, is wat hij op een
// socket leest of schrijft versleuteld: niet opnemen, wel onthouden welke fd bij dit SSL-object hoort. De inhoud
// komt daarna uit SSL_read/SSL_write zelf.
// shortcut: alleen libssl die zelf op de socket leest en schrijft (Python, PHP, Ruby, Perl, C, libpq, Redis,
// PostgreSQL). Node en asyncio (geheugen-BIO), Go en Java blijven versleuteld; de replay meldt dat.
struct ssl_call {
	__u64 ssl;
	__u64 buf;
	__u64 done; // size_t * bij de _ex-varianten
	__u32 depth; // bv. SSL_connect roept SSL_do_handshake aan
	__u32 pad;
};

struct ssl_key {
	__u32 pid;
	__u32 pad;
	__u64 ssl;
};

struct {
	__uint(type, BPF_MAP_TYPE_LRU_HASH);
	__uint(max_entries, 16384);
	__type(key, __u64); // pid_tgid van de thread
	__type(value, struct ssl_call);
} ssl_calls SEC(".maps");

struct {
	__uint(type, BPF_MAP_TYPE_LRU_HASH);
	__uint(max_entries, 65536);
	__type(key, struct ssl_key);
	__type(value, __s32);
} ssl_fds SEC(".maps");

static __always_inline int ssl_enter(void *ssl, const void *buf, const void *done)
{
	if (!is_target())
		return 0;
	__u64 pt = bpf_get_current_pid_tgid();
	struct ssl_call *c = bpf_map_lookup_elem(&ssl_calls, &pt);
	if (c) {
		c->depth++;
		return 0;
	}
	struct ssl_call n = { .ssl = (__u64)ssl, .buf = (__u64)buf, .done = (__u64)done, .depth = 1 };
	bpf_map_update_elem(&ssl_calls, &pt, &n, BPF_ANY);
	return 0;
}

// kind 0 = alleen afsluiten (handshake, shutdown, peek)
static __always_inline int ssl_leave(long ret, __u32 kind, int ex)
{
	__u64 pt = bpf_get_current_pid_tgid();
	struct ssl_call *c = bpf_map_lookup_elem(&ssl_calls, &pt);
	if (!c)
		return 0;
	if (c->depth > 1) {
		c->depth--;
		return 0;
	}
	struct ssl_call call = *c;
	bpf_map_delete_elem(&ssl_calls, &pt);
	if (!kind)
		return 0;
	long n = (int)ret;
	if (ex) {
		size_t done = 0;
		if (n != 1 || bpf_probe_read_user(&done, sizeof(done), (void *)call.done))
			return 0;
		n = done;
	}
	if (n <= 0)
		return 0;
	struct ssl_key k = { .pid = pt >> 32, .ssl = call.ssl };
	__s32 *fd = bpf_map_lookup_elem(&ssl_fds, &k);
	if (!fd)
		return 0; // geen socket gezien: geheugen-BIO
	struct sock_key s = { .pid = pt >> 32, .fd = *fd };
	__u8 *v = bpf_map_lookup_elem(&socks, &s);
	if (!v || *v != S_TLS)
		return 0;
	output(s.fd, kind, n, (const void *)call.buf, capture_data ? (__u32)(n < MAX_DATA ? n : MAX_DATA) : 0);
	return 0;
}

SEC("uprobe")
int BPF_UPROBE(ssl_io_enter, void *ssl, void *buf, long num, size_t *done)
{ return ssl_enter(ssl, buf, done); }

SEC("uprobe")
int BPF_UPROBE(ssl_other_enter, void *ssl)
{ return ssl_enter(ssl, 0, 0); }

SEC("uretprobe")
int BPF_URETPROBE(ssl_read_exit, long ret)
{ return ssl_leave(ret, K_RECV, 0); }

SEC("uretprobe")
int BPF_URETPROBE(ssl_write_exit, long ret)
{ return ssl_leave(ret, K_SEND, 0); }

SEC("uretprobe")
int BPF_URETPROBE(ssl_read_ex_exit, long ret)
{ return ssl_leave(ret, K_RECV, 1); }

SEC("uretprobe")
int BPF_URETPROBE(ssl_write_ex_exit, long ret)
{ return ssl_leave(ret, K_SEND, 1); }

SEC("uretprobe")
int BPF_URETPROBE(ssl_other_exit, long ret)
{ return ssl_leave(ret, 0, 0); }

// Eén probe per syscall: fexit heeft de argumenten én de returnwaarde. Alleen sockets (fd in socks).
static __always_inline int emit(int fd, const void *buf, long ret, __u32 kind)
{
	__u64 pt = bpf_get_current_pid_tgid();
	struct sock_key key = { .pid = pt >> 32, .fd = fd };
	__u8 *v = bpf_map_lookup_elem(&socks, &key);
	if (!v)
		return 0;
	struct ssl_call *c = bpf_map_lookup_elem(&ssl_calls, &pt);
	if (c) { // versleutelde bytes
		if (*v != S_TLS) {
			__u8 tls = S_TLS;
			bpf_map_update_elem(&socks, &key, &tls, BPF_ANY);
			output(fd, K_TLS, 0, 0, 0);
		}
		struct ssl_key k = { .pid = pt >> 32, .ssl = c->ssl };
		bpf_map_update_elem(&ssl_fds, &k, &key.fd, BPF_ANY);
		return 0;
	}
	if (ret <= 0)
		return 0;
	output(fd, kind, ret, buf, capture_data ? (__u32)(ret < MAX_DATA ? ret : MAX_DATA) : 0);
	return 0;
}

// writev/readv: elk stuk van de iovec wordt een eigen event; de replay plakt ze weer aan elkaar.
// shortcut: hoogstens 8 stukken per bericht (de rest telt als afgekapt); io_uring wordt niet gevolgd.
static __always_inline int emit_iov(int fd, const struct iovec *iov, unsigned long cnt, long ret, __u32 kind)
{
	for (int i = 0; i < 8 && i < cnt && ret > 0; i++) {
		struct iovec v;
		if (bpf_probe_read_user(&v, sizeof(v), &iov[i]))
			break;
		long n = v.iov_len < ret ? v.iov_len : ret;
		emit(fd, v.iov_base, n, kind);
		ret -= n;
	}
	return emit(fd, 0, ret, kind); // restant zonder inhoud (niets als ret == 0)
}

SEC("fexit/__x64_sys_writev")
int BPF_PROG(fx_writev, const struct pt_regs *regs, long ret)
{ return emit_iov(regs->di, (const struct iovec *)regs->si, regs->dx, ret, K_SEND); }

SEC("fexit/__x64_sys_readv")
int BPF_PROG(fx_readv, const struct pt_regs *regs, long ret)
{ return emit_iov(regs->di, (const struct iovec *)regs->si, regs->dx, ret, K_RECV); }

SEC("fexit/__x64_sys_sendmsg")
int BPF_PROG(fx_sendmsg, const struct pt_regs *regs, long ret)
{
	struct user_msghdr m;
	if (bpf_probe_read_user(&m, sizeof(m), (void *)regs->si))
		return 0;
	return emit_iov(regs->di, m.msg_iov, m.msg_iovlen, ret, K_SEND);
}

SEC("fexit/__x64_sys_recvmsg")
int BPF_PROG(fx_recvmsg, const struct pt_regs *regs, long ret)
{
	struct user_msghdr m;
	if (bpf_probe_read_user(&m, sizeof(m), (void *)regs->si))
		return 0;
	return emit_iov(regs->di, m.msg_iov, m.msg_iovlen, ret, K_RECV);
}

// sendmmsg/recvmmsg: per bericht de msg_len (bytes) en de iovecs; de returnwaarde is het aantal berichten.
struct mmsg {
	struct user_msghdr hdr;
	__u32 len;
	__u32 pad;
};

// shortcut: 128 laat de verifier niet meer toe (programma te groot); meer berichten per aanroep worden afgekapt,
// met een markering zodat de opname als onvolledig geldt (en de replay dat meldt)
#define MAX_MSGS 1024 // de kernel neemt per sendmmsg/recvmmsg-aanroep maximaal UIO_MAXIOV (1024) berichten aan
struct mmsg_ctx {
	int fd;
	const struct mmsg *m;
	__u32 kind;
	__u32 n;
};

static long mmsg_one(__u32 i, void *arg)
{
	struct mmsg_ctx *c = arg;
	struct mmsg v;
	if (i >= c->n || bpf_probe_read_user(&v, sizeof(v), &c->m[i]))
		return 1;
	emit_iov(c->fd, v.hdr.msg_iov, v.hdr.msg_iovlen, v.len, c->kind);
	return 0;
}
static __always_inline int emit_mmsg(int fd, const struct mmsg *m, unsigned long cnt, long ret, __u32 kind)
{
	struct mmsg_ctx c = { .fd = fd, .m = m, .kind = kind, .n = cnt < (unsigned long)ret ? cnt : ret };
	if (c.n > MAX_MSGS)
		c.n = MAX_MSGS;
	bpf_loop(MAX_MSGS, mmsg_one, &c, 0);
	if (ret > MAX_MSGS) // len 1 zonder inhoud: de replay ziet een verbinding die niet compleet is
		output(fd, kind, 1, 0, 0);
	return 0;
}

SEC("fexit/__x64_sys_sendmmsg")
int BPF_PROG(fx_sendmmsg, const struct pt_regs *regs, long ret)
{ return emit_mmsg(regs->di, (const struct mmsg *)regs->si, regs->dx, ret, K_SEND); }

SEC("fexit/__x64_sys_recvmmsg")
int BPF_PROG(fx_recvmmsg, const struct pt_regs *regs, long ret)
{ return emit_mmsg(regs->di, (const struct mmsg *)regs->si, regs->dx, ret, K_RECV); }

// read/write op een socket. Niet op ksys_read/ksys_write: die draaien voor elke read en write van het hele systeem
// (bestanden, pipes), en de trampoline alleen kostte daar gemeten 0,1 us per syscall. sock_*_iter draait alleen
// voor sockets. Fd en buffer komen uit de syscall-registers van de thread; alleen een echte read() of write()
// telt (readv/writev, io_uring en splice hebben hun eigen hooks of worden niet gevolgd).
#define NR_READ 0  // x86-64
#define NR_WRITE 1
static __always_inline int emit_sock_rw(long ret, __u32 kind, long nr)
{
	struct pt_regs *regs = (struct pt_regs *)bpf_task_pt_regs(bpf_get_current_task_btf());
	if (BPF_CORE_READ(regs, orig_ax) != nr)
		return 0;
	return emit(BPF_CORE_READ(regs, di), (const void *)BPF_CORE_READ(regs, si), ret, kind);
}

SEC("fexit/sock_write_iter")
int BPF_PROG(fx_write, struct kiocb *iocb, struct iov_iter *from, long ret)
{ return emit_sock_rw(ret, K_SEND, NR_WRITE); }

SEC("fexit/sock_read_iter")
int BPF_PROG(fx_read, struct kiocb *iocb, struct iov_iter *to, long ret)
{ return emit_sock_rw(ret, K_RECV, NR_READ); }

SEC("fexit/__sys_sendto")
int BPF_PROG(fx_sendto, int fd, void *buff, size_t len, unsigned int flags, void *addr, int addr_len, int ret)
{ return emit(fd, buff, ret, K_SEND); }

SEC("fexit/__sys_recvfrom")
int BPF_PROG(fx_recvfrom, int fd, void *ubuf, size_t size, unsigned int flags, void *addr, int *addr_len, int ret)
{ return emit(fd, ubuf, ret, K_RECV); }
