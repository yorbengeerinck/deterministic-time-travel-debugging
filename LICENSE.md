# License

Required Notice: Copyright (c) 2026 Yorben Geerinck (https://github.com/yorbengeerinck)

This project is licensed under the **PolyForm Noncommercial License 1.0.0**. The full terms, which are incorporated
here by reference, are at:

<https://polyformproject.org/licenses/noncommercial/1.0.0>

In short (the linked terms are what binds, not this summary):

- You may read, use, study, change and share this code for noncommercial purposes.
- Commercial use of any kind needs prior written permission from the copyright holder.
- No warranty, no liability.

## Commercial use

Ask the copyright holder first, through the GitHub profile above. Without written permission there is no commercial
license.

## Parts that are not covered by this license

The two eBPF kernel programs, `recorder/recorder.bpf.c` and `integrations/uv_coupling/uvtap.bpf.c`, are licensed under the **GNU General
Public License, version 2 only** (GPL-2.0-only), see [LICENSES/GPL-2.0.txt](LICENSES/GPL-2.0.txt). The kernel only
gives the helpers they need to GPL-compatible programs. The GPL allows commercial use of these two files.

`integrations/go_clock/server.go`, `integrations/go_overlay/server.go` and `integrations/go_clock/time_dtr/time.go.patched` are modified copies of files from
the Go standard library. They stay under the Go license (BSD-3-Clause) of the Go Authors, see
[third_party/go/LICENSE](third_party/go/LICENSE). The changes made to them are marked with `dtr`.
