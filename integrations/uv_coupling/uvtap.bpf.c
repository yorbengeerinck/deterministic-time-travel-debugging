// SPDX-License-Identifier: GPL-2.0-only
// Copyright (c) 2026 Yorben Geerinck. This file is GPL-2.0, unlike the rest of the project, see LICENSE.md.
// uvtap.bpf.c: libuv tap on the node binary, without changing anything in the app.
// Offsets for libuv 1.50.0-2 (Debian trixie), from the dbgsym DWARF. fd is at offset 184 in uv_stream_t.
//   uv__read(stream)        0x1bfb0  enter zet de actieve leesverbinding van deze thread; return wist die.
//   uv_write2(req,stream,bufs,n,cb)  0x1d740
//   uv_try_write(stream,bufs,n)      0x1da90  (node tries synchronously first, that does not go through uv_write2)
#include "vmlinux.h"
#include <bpf/bpf_helpers.h>
#include <bpf/bpf_tracing.h>

#define FD_OFF 184

struct ev {
	__u64 ts;
	__u32 pid;
	__u32 tid;
	__u32 kind;      // 1 = uv__read (leesbericht start), 2 = uv_write2, 3 = uv_try_write, 4 = uv__stream_close, 5 = uv_tcp_connect, 6 = uv_accept
	__s32 fd;        // fd van de uitgaande socket
	__u64 stream;    // uv_stream_t* van de uitgaande socket
	__u64 cur;       // uv_stream_t* of the read connection that is in uv__read right now (0 = none)
	__s32 curfd;
	__u32 len;
	char data[32];
};

struct {
	__uint(type, BPF_MAP_TYPE_RINGBUF);
	__uint(max_entries, 1 << 24);
} rb SEC(".maps");

struct {
	__uint(type, BPF_MAP_TYPE_HASH);
	__uint(max_entries, 65536);
	__type(key, __u32);
	__type(value, __u64);
} cur SEC(".maps");

static __always_inline int is_node(void)
{
	char c[8] = {};
	bpf_get_current_comm(c, sizeof(c));
	return c[0] == 'n' && c[1] == 'o' && c[2] == 'd' && c[3] == 'e' && c[4] == 0;
}

static __always_inline int emit(struct pt_regs *ctx, __u32 kind, __u64 stream, __u64 bufs)
{
	__u64 pt = bpf_get_current_pid_tgid();
	__u32 tid = (__u32)pt, pid = pt >> 32;
	if (!is_node())
		return 0;
	struct ev *e = bpf_ringbuf_reserve(&rb, sizeof(*e), 0);
	if (!e)
		return 0;
	e->ts = bpf_ktime_get_ns();
	e->pid = pid;
	e->tid = tid;
	e->kind = kind;
	e->stream = stream;
	e->fd = -1;
	bpf_probe_read_user(&e->fd, sizeof(e->fd), (void *)(stream + FD_OFF));
	__u64 *c = bpf_map_lookup_elem(&cur, &tid);
	e->cur = c ? *c : 0;
	e->curfd = -1;
	if (e->cur)
		bpf_probe_read_user(&e->curfd, sizeof(e->curfd), (void *)(e->cur + FD_OFF));
	__u64 base = 0;
	e->len = 0;
	if (bufs && bpf_probe_read_user(&base, sizeof(base), (void *)bufs) == 0 && base) {
		__u64 len = 0;
		bpf_probe_read_user(&len, sizeof(len), (void *)(bufs + 8));
		e->len = len > 32 ? 32 : (__u32)len;
		bpf_probe_read_user(e->data, sizeof(e->data), (void *)base);
	}
	bpf_ringbuf_submit(e, 0);
	return 0;
}

SEC("uprobe")
int BPF_UPROBE(read_enter, __u64 stream)
{
	__u32 tid = (__u32)bpf_get_current_pid_tgid();
	if (!is_node())
		return 0;
	bpf_map_update_elem(&cur, &tid, &stream, BPF_ANY);
	return emit(ctx, 1, stream, 0);
}

SEC("uretprobe")
int BPF_URETPROBE(read_ret)
{
	__u32 tid = (__u32)bpf_get_current_pid_tgid();
	bpf_map_delete_elem(&cur, &tid);
	return 0;
}

// uv_write2(req, stream, bufs, nbufs, cb)
SEC("uprobe")
int BPF_UPROBE(write2_enter, void *req, __u64 stream, __u64 bufs)
{
	return emit(ctx, 2, stream, bufs);
}

// uv_try_write(stream, bufs, nbufs)
SEC("uprobe")
int BPF_UPROBE(try_write_enter, __u64 stream, __u64 bufs)
{
	return emit(ctx, 3, stream, bufs);
}

// uv__stream_close(stream): the connection is closed, the memory may be reused (libuv 1.50 offset 0x1dc00)
SEC("uprobe")
int BPF_UPROBE(stream_close_enter, __u64 stream)
{
	return emit(ctx, 4, stream, 0);
}

// uv_tcp_connect(req, handle, addr, cb): an outgoing connection starts. If this happens in a read of a
// client (cur), the connection belongs to that client. Kind 5.
SEC("uprobe")
int BPF_UPROBE(connect_enter, void *req, __u64 stream)
{
	return emit(ctx, 5, stream, 0);
}

// uv_accept(server, client): an incoming client connection. Kind 6.
SEC("uprobe")
int BPF_UPROBE(accept_enter, __u64 server, __u64 stream)
{
	return emit(ctx, 6, stream, 0);
}

char LICENSE[] SEC("license") = "GPL";
