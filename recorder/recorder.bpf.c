// SPDX-License-Identifier: GPL-2.0-only
// Copyright (c) 2026 Yorben Geerinck. This file is GPL-2.0, unlike the rest of the project, see LICENSE.md.
// eBPF core of the recorder: captures socket traffic in a ring buffer, with full content (up to 8 KB per event)
// and the opening and closing of connections, so that a replay can play the byte stream per connection.
// fexit probes (BPF trampolines): arguments and return value in one probe, no enter/exit pair.
// Build: see Makefile.rec. Requires BTF (/sys/kernel/btf/vmlinux) and vmlinux.h.
#include "vmlinux.h"
#include <bpf/bpf_helpers.h>
#include <bpf/bpf_tracing.h>
#include <bpf/bpf_core_read.h>

// shortcut: events larger than 8 KB are truncated (len > datalen), split into several events if ever needed
#define MAX_DATA 8192

// event kinds
#define K_SEND 1
#define K_RECV 2
#define K_ACCEPT 3 // incoming connection
#define K_SOCKET 4 // outgoing socket (client side)
#define K_CLOSE 5
// 6 = clock record (userspace)
#define K_FORK 7 // new child process: pid = child, len = parent
#define K_TLS 8  // from now on this connection is TLS: what follows is the decrypted content

// value in socks
#define S_PLAIN 1
#define S_TLS 2

char LICENSE[] SEC("license") = "GPL";

// 1 = copy content, 0 = only length and time. Set by userspace.
const volatile int capture_data = 1;

struct sock_key {
	__u32 pid;
	__s32 fd;
};

// Fixed header (40 bytes), followed by datalen bytes of content. Same layout in recorder.c and the Python readers.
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
	__uint(max_entries, 1 << 25); // 32 MB: with full content the events are larger
} rb SEC(".maps");

// Scratch buffer per CPU: an 8 KB event does not fit on the BPF stack.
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

// Which processes we follow: names as in /proc/PID/comm, set by userspace (recorder -p).
#define MAX_NAMES 32
const volatile char targets[MAX_NAMES][16];
const volatile int target_len[MAX_NAMES]; // number of bytes to compare: with the NUL = exact, without = starts with
const volatile int ntargets;

static __always_inline int is_target_task(struct task_struct *task)
{
	// the name of the process (main thread), not of the thread: Java for instance accepts in "HTTP-Dispatcher"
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

// Write an event (header + n bytes from buf) to the ring buffer. buf may be NULL when n == 0.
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

// Socket created or accepted: remember the fd for this pid (target processes only) and send an open event.
// io_uring: the socket object (struct socket *) belongs to (pid, fd); that links an io_uring request to a socket.
// shortcut: only sockets we see by fd (socket, accept); accept/connect through io_uring itself are not.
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

// io_uring: a new socket fd (accept or socket) or a socket we only see at connect time. The process is that of
// the request. The socket object (sock_owner) then gets its (pid, fd) for the later SEND/RECV.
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

// Find the fd of a socket object in the fd table of a process (for connect on a socket we do not know).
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

// A new fd installed by io_uring (accept, socket): fd_install goes through this kernel function, also for an
// ordinary accept or socket. We avoid counting those twice: only when the thread is in io_uring_enter (also the
// task_work on return from it: orig_ax is still io_uring_enter then) or when it is an io_uring thread ("iou-").
// An ordinary accept or socket has another syscall number and is seen by the syscall hooks. No hook on every
// syscall is needed (that cost a measured 0.3 us per syscall on the whole system).
// shortcut: task_work that runs on return from another syscall is not seen.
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
	// SS_CONNECTED (3): an accepted connection; otherwise a new socket
	struct socket *sk = (struct socket *)BPF_CORE_READ(file, private_data);
	int state = BPF_CORE_READ(sk, state);
	uring_fd(task, fd, file, state == 3 ? K_ACCEPT : K_SOCKET);
	return 0;
}

// Buffer groups (ring-provided buffers, io_uring_setup_buf_ring). With IOSQE_BUFFER_SELECT the kernel picks the
// buffer; its address is then no longer in the request (sr->buf is 0). We look the buffer up by bid (from the
// completion, cqe->flags >> 16) in the ring of the group (bgid, from the request). The ring lives in kernel memory
// as bl->buf_ring; the content of that buffer stays until the app offers it again, which comes after the
// completion, so at the tracepoint it is still valid.
// shortcut: only bgid < 64 (the array io_bl before 6.4, one level of the xarray io_bl_xa after that), only
// ring buffers (no legacy PROVIDE_BUFFERS).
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
	__u64 at = s->ring + (__u64)i * sizeof(struct io_uring_buf); // no separate header: the tail is in bufs[0].resv
	if (bpf_probe_read_kernel(&b, sizeof(b), (void *)at))
		return 1;
	if (b.bid != s->bid)
		return 0;
	s->addr = b.addr;
	s->len = b.len;
	s->found = 1;
	return 1;
}

// Kernels before 6.4 (e.g. 6.1) keep groups with bgid < 64 in a plain array ctx->io_bl, not in io_bl_xa.
struct io_ring_ctx___old {
	struct io_buffer_list *io_bl;
} __attribute__((preserve_access_index));

// Address of the chosen buffer, or 0 if we do not find it.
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
		if ((head & 3) != 2) { // not a node: the entry itself, at index 0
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

// Completed io_uring requests: SEND (26) and RECV (27). The bytes are in the buffer of the request (for RECV they
// have just been received). The process is that of the socket, not of the worker that handled it. CONNECT (16)
// succeeded when res is 0: then we learn the socket if we had not seen it yet. See also fd_install_hook.
// shortcut: no SENDMSG/RECVMSG through io_uring.
// Multishot RECV: the kernel posts the following completions as aux CQE, without a request in the tracepoint (req is 0).
// So we remember the request per (ring, user_data) at submission; it stays as long as the multishot runs.
// (The request is still valid then; we erase it at the last completion, without IORING_CQE_F_MORE.)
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

// The same tracepoint is called io_uring_submit_req from 6.4 on and io_uring_submit_sqe before (with one more argument).
// recorder.c only loads the version the kernel knows.
SEC("tp_btf/io_uring_submit_req")
int BPF_PROG(io_uring_sub, struct io_kiocb *req)
{ return note_recv_req(req); }

SEC("tp_btf/io_uring_submit_sqe")
int BPF_PROG(io_uring_sub_old, struct io_kiocb *req, bool force_nonblock)
{ return note_recv_req(req); }

#define IORING_CQE_F_MORE (1U << 1)

// Aux completion of a multishot RECV: res = bytes, the buffer is chosen (cflags), the request is in recv_req.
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

// From kernel 6.13 (or so) io_kiocb has tctx->task instead of task. CO-RE flavours pick the one the kernel has.
struct io_uring_task___new { struct task_struct *task; } __attribute__((preserve_access_index));
struct io_kiocb___new {
	struct task_struct *task;
	struct io_uring_task___new *tctx;
} __attribute__((preserve_access_index));

static __always_inline struct task_struct *req_task(struct io_kiocb *req)
{
	struct io_kiocb___new *r = (void *)req;
	if (bpf_core_field_exists(r->task))
		return BPF_CORE_READ(r, task);
	return BPF_CORE_READ(r, tctx, task);
}

static __always_inline int io_done(void *tp_ctx, struct io_kiocb *req, __u64 user_data, int res, __u32 cflags)
{
	if (!req) {
		multishot_recv(tp_ctx, user_data, res, cflags);
		return 0;
	}
	__u8 opcode = BPF_CORE_READ(req, opcode);
	if (opcode == 16) {
		// shortcut: connect on a socket we do not know yet looks the fd up in the fd table (bpf_loop over MAX_FD)
		struct task_struct *task = req_task(req);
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
		// SENDMSG/RECVMSG: the iovecs are in the user_msghdr; at completion the bytes are ready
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

// The completion tracepoint changed: (ctx, req, user_data, res, cflags) before, (ctx, req, cqe) on newer kernels.
// recorder.c loads only the version that matches the kernel.
SEC("tp_btf/io_uring_complete")
int BPF_PROG(io_uring_done, void *tp_ctx, struct io_kiocb *req, __u64 user_data, int res, __u32 cflags)
{
	return io_done(tp_ctx, req, user_data, res, cflags);
}

SEC("tp_btf/io_uring_complete")
int BPF_PROG(io_uring_done_cqe, void *tp_ctx, struct io_kiocb *req, struct io_uring_cqe *cqe)
{
	return io_done(tp_ctx, req, BPF_CORE_READ(cqe, user_data), BPF_CORE_READ(cqe, res), BPF_CORE_READ(cqe, flags));
}

// Forking services (prefork, or a process per request): the child inherits the followed sockets of the parent.
// shortcut: only fds below MAX_FD (16384) are inherited; raise it if a service has more open at fork time.
struct family {
	__u32 parent; // 0 = inherit nothing, only erase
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
	bpf_map_delete_elem(&socks, &to); // also leftovers of an earlier process with the same pid
	return 0;
}

SEC("tp_btf/sched_process_fork")
int BPF_PROG(handle_fork, struct task_struct *parent, struct task_struct *child)
{
	struct family f = { .parent = parent->tgid, .pid = child->tgid };
	if (f.parent == f.pid || !is_target()) // a new thread already shares the pid
		return 0;
	// before the child runs and before the parent closes its copy: report first, then take over the fds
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

// After exec it is another program: do not keep following inherited fds (most close with CLOEXEC).
SEC("tp/sched/sched_process_exec")
int handle_exec(void *ctx)
{
	struct family f = { .pid = bpf_get_current_pid_tgid() >> 32 };
	if (is_target())
		bpf_loop(MAX_FD, inherit_fd, &f, 0);
	return 0;
}

// A process that stops without close(): otherwise the table fills up with one process per request.
// shortcut: erases already when the main thread stops; a program that keeps working in other threads loses its sockets.
SEC("tp/sched/sched_process_exit")
int handle_exit(void *ctx)
{
	__u64 pt = bpf_get_current_pid_tgid();
	struct family f = { .pid = pt >> 32 };
	if (f.pid == (__u32)pt && is_target())
		bpf_loop(MAX_FD, inherit_fd, &f, 0);
	return 0;
}

// On the syscall wrappers and not on syscall tracepoints: a single such tracepoint turns on the slow syscall path for
// every process and every syscall (measured: 30 ns per syscall on the whole system). An fentry/fexit only costs here.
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

// TLS: uprobes on libssl (userspace attaches them). While a thread is inside an SSL function, what it reads or
// writes on a socket is encrypted: do not record it, but do remember which fd belongs to this SSL object. The
// content then comes from SSL_read/SSL_write itself.
// shortcut: only a libssl that reads and writes on the socket itself (Python, PHP, Ruby, Perl, C, libpq, Redis,
// PostgreSQL). Node and asyncio (memory BIO), Go and Java stay encrypted; the replay reports that.
struct ssl_call {
	__u64 ssl;
	__u64 buf;
	__u64 done; // size_t * for the _ex variants
	__u32 depth; // e.g. SSL_connect calls SSL_do_handshake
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
	__type(key, __u64); // pid_tgid of the thread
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

// kind 0 = only close (handshake, shutdown, peek)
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
		return 0; // no socket seen: memory BIO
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

// One probe per syscall: fexit has the arguments and the return value. Only sockets (fd in socks).
static __always_inline int emit(int fd, const void *buf, long ret, __u32 kind)
{
	__u64 pt = bpf_get_current_pid_tgid();
	struct sock_key key = { .pid = pt >> 32, .fd = fd };
	__u8 *v = bpf_map_lookup_elem(&socks, &key);
	if (!v)
		return 0;
	struct ssl_call *c = bpf_map_lookup_elem(&ssl_calls, &pt);
	if (c) { // encrypted bytes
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

// writev/readv: every piece of the iovec becomes its own event; the replay glues them back together.
// shortcut: at most 8 pieces per message (the rest counts as truncated); io_uring is not followed.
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
	return emit(fd, 0, ret, kind); // leftover without content (nothing if ret == 0)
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

// sendmmsg/recvmmsg: per message the msg_len (bytes) and the iovecs; the return value is the number of messages.
struct mmsg {
	struct user_msghdr hdr;
	__u32 len;
	__u32 pad;
};

// shortcut: 128 is no longer accepted by the verifier (program too large); more messages per call are cut off,
// with a marker so that the recording counts as incomplete (and the replay reports that)
#define MAX_MSGS 1024 // the kernel takes at most UIO_MAXIOV (1024) messages per sendmmsg/recvmmsg call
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
	if (ret > MAX_MSGS) // len 1 without content: the replay sees a connection that is not complete
		output(fd, kind, 1, 0, 0);
	return 0;
}

SEC("fexit/__x64_sys_sendmmsg")
int BPF_PROG(fx_sendmmsg, const struct pt_regs *regs, long ret)
{ return emit_mmsg(regs->di, (const struct mmsg *)regs->si, regs->dx, ret, K_SEND); }

SEC("fexit/__x64_sys_recvmmsg")
int BPF_PROG(fx_recvmmsg, const struct pt_regs *regs, long ret)
{ return emit_mmsg(regs->di, (const struct mmsg *)regs->si, regs->dx, ret, K_RECV); }

// read/write on a socket. Not on ksys_read/ksys_write: those run for every read and write of the whole system
// (files, pipes), and the trampoline alone cost a measured 0.1 us per syscall there. sock_*_iter only runs
// for sockets. Fd and buffer come from the syscall registers of the thread; only a real read() or write()
// counts (readv/writev, io_uring and splice have their own hooks or are not followed).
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
