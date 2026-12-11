import subprocess, os, shutil, sys, re, glob
W='/home/claude/zeptoforth-usb-ncm'; S='/home/claude/zeptoforth-usb-staging'
TRAILER="\n\nCo-Authored-By: Claude Fable 5.2 <noreply@anthropic.com>\nClaude-Session: https://claude.ai/code/session_012GZbkuVrzFwnWQmE6Y6mLa\n"
def g(*a, cwd=S, inp=None, check=True):
    r=subprocess.run(['git',*a],cwd=cwd,input=inp,capture_output=True,text=True)
    if check and r.returncode: raise SystemExit('git %s failed:\n%s%s'%(' '.join(a),r.stdout,r.stderr))
    return r.stdout
def copy(*paths):
    for p in paths:
        os.makedirs(os.path.dirname(os.path.join(S,p)) or S,exist_ok=True)
        shutil.copy2(os.path.join(W,p),os.path.join(S,p)); g('add','--',p)
def hunks(path):
    d=g('diff','-U2','upstream/master','--',path,cwd=W)
    parts=re.split(r'(?m)^(?=@@ )',d)
    return parts[0],parts[1:]
def apply(path, idxs):
    head,hs=hunks(path)
    patch=head+''.join(hs[i-1] for i in idxs)
    g('apply','--index','-',inp=patch)
def sub(path, old, new, count=1):
    fp=os.path.join(S,path); s=open(fp).read()
    assert s.count(old)==count,(path,old[:50],s.count(old))
    open(fp,'w').write(s.replace(old,new)); g('add','--',path)
def commit(title, body):
    g('commit','-q','-m',title+"\n\n"+body.strip()+TRAILER)
def wfiles(pattern):
    return sorted(os.path.relpath(p,W) for p in glob.glob(os.path.join(W,pattern),recursive=True) if os.path.isfile(p))

g('checkout','-q','-B','main','upstream/master')
g('checkout','-q','-B','usb-ncm','main')

LOCK='src/common/forth/lock.fs'; V4='extra/rp_common/net/net_ipv4.fs'; V6='extra/rp_common/net/net_ipv6.fs'
MISC='extra/rp_common/net/net_misc.fs'; HS='extra/rp_common/net_tools/http_server.fs'
HF='extra/rp_common/net_tools/http_server_files.fs'; FP='extra/rp_common/net/frame_process.fs'
NC='extra/rp_common/net/net_config.fs'

apply(LOCK,[2]); copy('test/common/lock_timeout_test.fs')
commit("lock: fix ownership corruption in claim-lock's timeout path","""
A waiter whose with-timeout deadline passed while blocked in claim-lock
took one of two arms, both wrong. Still queued, it ran next-lock-hold
on itself before raising x-timed-out, writing itself into
lock-holder-task while another task held the lock, so the real
holder's release-lock failed x-not-currently-owned. Already granted by
release-lock in the same window, it handed the lock to the next waiter
and returned normally, so its caller ran its critical section unlocked
and its own release-lock failed the same way.

The still-queued arm now removes the wait, restores only the waiter's
own priority and raises. The granted arm keeps the lock and returns
success; a blocking word inside the critical section still sees the
expired timeout.

Status: found by inspection. Has run on an RP2350 under HTTP load
without incident; the failing interleaving was not shown to occur.""")

copy('src/common/forth/exception.fs')
commit("exception: store the two saved flush hooks","""
prepare-faulted-state, added in b704e661, reads

    flush-console-hook @ saved-flush-console-hook
    error-flush-console-hook @ saved-error-flush-console-hook

with no store. Each fault left four cells on the stack and
restore-hooks then loaded the flush hooks from variables never
written.

Status: by inspection.""")

apply(V4,[4,6,10,11])
commit("zeptoIPv4: fix four data stack imbalances in TCP handling","""
These run on the frame-process task, whose loop never recovers depth,
so what they leave accumulates until the data stack overwrites the
task's own task structure. With an HTTP server answering a browser
that took a few page loads, and ended in a panic from the guard check
in switch-tasks, a scheduler fault or a hang.

- time-wait! had `true self time-wait-active?` with no store: two
  cells left for each connection entered in the time-wait list, and
  the record never marked active. net_ipv6.fs has the store.
- process-ipv4-syn-packet passed five cells to send-ipv4-syn-ack,
  which takes six: one cell consumed for each accepted SYN.
  net_ipv6.fs passes both addresses. The method's declared effect is
  corrected to match.
- process-ipv4-syn-packet did not drop the 0 find-listen-ipv4-endpoint
  returns when nothing listens: one cell left for each refused SYN. A
  browser opens more connections at once than a small server has
  listening endpoints, so it reaches this on every page load.
  net_ipv6.fs drops it.
- process-ipv4-ack-packet's default branch was `drop 2drop 2drop`
  before endcase, which drops one cell more. The FIN+ACK dispatcher's
  `>r 2drop 2drop r>` is balanced.

Status: exercised on an RP2350 over USB NCM. Measured with a depth
probe in the frame-process loop: +2 at the FIN+ACK and -1 at the SYN
of each connection, +1 for each refused SYN, and no change once fixed.
The ACK default branch is by inspection.""")

apply(V4,[1,2,5,7,8,9,14,15,16,17]); copy(MISC)
commit("zeptoIPv4: fix further data stack imbalances","""
Found by reading every word the frame-process task can reach, and the
DNS and DHCP words beside them. None is on the path an HTTP exchange
takes; those on the receive path can be provoked from the link.

net_ipv4.fs, frame-process task:
- process-ipv4-packet, default branch: drops five of six operands for
  a protocol other than ICMP, TCP or UDP.
- process-fragment: `fragment-collect clear-fragment` without `self`,
  so the accessor took a cell from below when a datagram reassembled.
- apply-fragment: leaves a cell when the total length differs.
- process-ipv4-dhcpack: `drop` for the two cells find-var-dhcp-opt
  returns when there is no DNS option.
- process-ipv4-mdns-request: leaves a cell when the name does not
  parse.

net_misc.fs:
- tcp-mss@: three early exits in the default branch leave the option
  kind, which the callers then take as the MSS.
- find-fixed-dhcp-opt, find-var-dhcp-opt: the loop had no branch for
  running out of options without DHCP_END, and a truncated option
  pushed its result without leaving the branch.

net_ipv4.fs, other tasks:
- constructor: `lock-size self mdns-hostname-lock init-lock`, where
  init-lock takes the address only.
- resolve-dns-ipv4-addr: leaves a cell for a cached error.
- allocate-dns-name-heap: `2drop 0 false 0` after a two-operand try;
  save-dns-name did not drop the 0 returned, and added the next index
  to the current one where it should replace it.
- attempt-ipv4-dhcp-arp: stores the timeout the following line
  expects on the stack. The word has no caller.

Status: by inspection; not exercised.""")

apply(V4,[3])
commit("zeptoIPv4: match a retransmitted SYN to its half-open endpoint","""
try-ipv4-accept-endpoint compared the remote address and port with

    self endpoint-ipv4-remote@ src-port = src-ipv4-addr = and

which compares the port's flag with the address. match-ipv4-connect?
has the swap. A retransmitted SYN therefore never matched its
TCP_SYN_RECEIVED endpoint, and a second listening endpoint accepted it
or it was refused.

Status: by inspection; not exercised.""")

apply(V4,[12,13])
commit("zeptoIPv4: comment the wake of a sender on ACK","""
Notes why the ACK handlers for TCP_ESTABLISHED and TCP_CLOSE_WAIT wake
the endpoint: a task blocked in send-tcp-endpoint otherwise sleeps out
send-check-interval each time it fills the send window.

Comments only.""")

copy(V6)
commit("zeptoIPv6: fix data stack imbalances","""
The IPv6 counterparts of the IPv4 defects, and others met reading the
same paths.

Frame-process task:
- process-ipv6-ack-packet, default branch: `drop 2drop 2drop` before
  endcase.
- process-icmpv6-router-advertise-packet: `dup 0= if exit then`
  leaves the lifetime.
- process-ipv6-mdns-request: leaves a cell when the name does not
  parse.
- ipv6-multicast-addr-listen?, ipv6-addr-listen?: a stray `and` after
  ipv6= in the deprecated-address loops.
- refresh-valid: `false intf-dhcpv6-set? !` without `self`.

Other tasks:
- age-out-mac-addrs: `2@ -1. <>` compares one cell of each double;
  now d<>. The ageing has not run before.
- resolve-dns-ipv6-addr: leaves four cells for a cached error.
- allocate-dns-name-heap, save-dns-name: as in IPv4.
- constructor: `lock-size` before init-lock.

Not changed, for upstream to judge: process-dhcpv6-decline is declared
and called but not defined; validate-icmpv6-opt loops on an option of
length 0; a debug block near the DHCPv6 transaction ID check has an
unterminated string.

Status: by inspection; not exercised.""")

apply(HS,[4])
commit("http_server: drop parse-unsigned's value on an invalid percent escape","""
parse-byte left the value parse-unsigned returns alongside its failure
flag: one cell on the HTTP task's data stack for each URI matcher that
reached a `%` not followed by two hex digits.

Status: by inspection; not exercised.""")

apply(HS,[5])
sub(HS,"""                  nip
                  \\ DIAG http-abandoned
                  http-abandoned-exception !
                  1 http-abandoned-count +!
""","""                  2drop
""")
commit("http_server: keep the task when handling a request raises","""
Each HTTP task is spawned on http-main, and only wait-ready-endpoint
ran under try in its loop. recv-data and handle-input ran unprotected
under the request's deadline, so an exception there ended the task and
nothing restarted it.

Such an exception now retires any unread data, closes the connection
and returns the task to listening.

Status: has run on an RP2350 under browser load; the recovery path was
not seen to be taken. The endpoint-done step is by inspection.""")

sub(HF,'      ." Connection: close" cr cr\n      exit\n    then\n    s" text/html" http-ok.',
       '      ." Connection: close" cr cr\n      drop exit\n    then\n    s" text/html" http-ok.')
commit("http_server_files: drop the directory when redirecting","""
serve-dir's redirect branch, taken for a directory named without its
trailing slash, exited with its directory still on the stack: one cell
on the HTTP task's data stack for each such request.

Status: by inspection; not exercised.""")

copy('src/common/forth/fat32.fs','docs/words/fat32.md')
commit("fat32: read long file names","""
A long name is held in the entries before the one it belongs to, in
reverse order. read-dir now collects those entries as it skips them
and settles the chain against the short entry that ends it, checking
the sequence and the checksum. dir-long-name@ returns the name for the
entry the last read-dir returned, or zero bytes where there is none.
file-name@, open-file and path resolution are unchanged.

Status: exercised on an RP2350, serving a tree of long-named files
written by a Linux host.""")

copy('src/common/forth/block.fs')
commit("block: try recently used sectors first when finding a block","""
Consecutive block ids were written together and usually share a
sector, so the sectors that satisfied recent lookups are tried before
the full scan. Several are kept because a filesystem read alternates
between file data, the FAT and a directory.

Status: exercised on an RP2350; opening a file went from 23 ms to
7 ms where the sector was remembered.""")

copy(HF)
commit("http_server_files: content types, long names, index file, caching","""
- The Content-Type follows the file's extension; it was text/text for
  everything, and a browser does not apply a stylesheet served as
  that.
- A request naming a file by its long name is resolved against the
  directory's long names and opened by its 8.3 alias. Listings show
  the long name. Only the leaf is resolved: directory names on the
  way must fit 8.3.
- A directory named with its trailing slash is answered with its
  index.html where it has one, and its listing otherwise.
- Files are served with Cache-Control: max-age from
  file-cache-seconds (600; zero sends no header).
- A query string is ignored when finding the file.
- The file buffer is 4096 bytes.

Status: exercised on an RP2350 with a browser, except that index.html
was then served for the root directory only; serving it for every
directory is by inspection.""")

apply(HS,[1,3])
wf=open(os.path.join(W,FP)).read()
i=wf.index("      \\ Data stack 1024 rather than upstream's 256."); j=wf.index("spawn-on-core",i)+len("spawn-on-core")
sub(FP,"      ;] 1024 256 1536 1 spawn-on-core",wf[i:j])
commit("http_server, frame_process: larger task stacks and output buffer","""
The frame-process task's data stack goes from 256 to 1024 bytes and
its return stack from 1536 to 2048; the HTTP tasks' from 512 and 1024
to 1024 and 2048; the HTTP output buffer from 512 to 4096 bytes, which
cuts the round trips a response costs.

The old stack sizes were not shown to be too small on a balanced
stack: the depths seen included cells leaked by the defects fixed
earlier in this series.

Status: exercised on an RP2350.""")

usb=['src/rp_common/forth/'+f for f in ('usb.fs','usb_constants.fs','usb_core.fs','usb_class_cdc.fs','usb_class_msc.fs','usb_class_ncm.fs','usb_device.fs')]
copy(*usb)
g('rm','-q','src/rp_common/forth/usb_core_and_cdc.fs')
old_setups=[p for p in wfiles('src/*/forth/setup_full_usb.fs')+wfiles('src/*/forth/setup_full_msc_only.fs')]
copy(*old_setups)
commit("usb: split the stack into a core and class drivers; add CDC-NCM","""
usb_core_and_cdc.fs becomes usb_core.fs, the device core, and one file
for each class: usb_class_cdc.fs, usb_class_msc.fs and the new
usb_class_ncm.fs. usb_device.fs registers the classes and builds the
configuration descriptor.

Core:
- Double-buffered transfers on the bulk endpoints, with the guards the
  RP2040 and RP2350 controller needs: a buffer-status event can stand
  for two completions, and can arrive after a transfer is over.
- The classes offered are chosen at boot. The build constants
  usb-cdc?, usb-msc? and usb-ncm? are the defaults; a later
  `true constant use-usb-ncm?` (likewise -cdc?, -msc?) compiled to
  flash overrides them at the next boot. The configuration descriptor
  is written at boot to match.
- usb-orderly-detach and usb-detach-reboot run each class's detach
  hook, remove the device and wait, so the host sees it go. The reboot
  hook does the same.
- The USB interrupt is given priority $80, below SysTick.
- A device qualifier request is stalled, as a full-speed-only device
  must.

CDC-NCM class: Ethernet frames over the board's own USB port, as NTB16
blocks, with link state notifications and a frame interface for a
network stack.

Mass storage class: staged status and residue for every data phase,
write protect (msc-write-protect!), a flush on START STOP UNIT and on
detach, range checks, and containment of block device exceptions.

The existing setup files include the new files.

Status: exercised at length on an RP2350, CDC, MSC and NCM together
and apart. Not exercised: running the detach hooks before clearing the
connection flags, the no-medium answers to READ CAPACITY, READ(10) and
WRITE(10), the try around the flushes, and reading USB_SIE_STATUS in
usb-handle-device-connect, which tested the register's address before.
RP2040 builds have not been run.""")

new_setups=[p for p in wfiles('src/*/forth/setup_full_*.fs') if p not in old_setups and g('ls-tree','upstream/master','--',p).strip()=='' ]
copy(*new_setups)
commit("usb: setup files for the class combinations","""
For each RP2040 and RP2350 platform: setup_full_usb_all.fs (CDC, MSC
and NCM, selected at boot), setup_full_usb_ncm.fs,
setup_full_usb_ncm_msc.fs and setup_full_ncm_only.fs (UART console).

Status: the rp2350_16mib files have been used; the others differ from
them as each platform's setup_full_usb.fs does.""")

ncm=wfiles('extra/rp_common/usb_ncm/*')+['extra/rp_common/simple_usb_ncm_net_ipv4.fs','extra/rp_common/usb_ncm_net_ipv4_all.fs','extra/rp_common/usb_ncm_http_ipv4_all.fs','extra/rp_common/usb_ncm_files_ipv4_all.fs','extra/rp_common/net_tools/usb_ncm_ipv4_base.fs','extra/rp_common/net_tools/usb_ncm_http_ipv4.fs','extra/rp_common/net_tools/usb_ncm_files_ipv4.fs']
copy(*ncm)
commit("zeptoIP over the USB CDC-NCM link","""
usb_ncm_frame.fs presents the NCM class as a zeptoIP frame interface.
The loaders bring up zeptoIPv4 over it, alone, with the HTTP server,
or with the HTTP file server over the mass storage class's block
device, which the board can format itself (format-site-medium).

A USB device does not serve DHCP here; addresses are static or come
from a DHCP server on the host.

Status: exercised on an RP2350 against a Linux host: DHCP, HTTP, and
a documentation tree served to a browser from a FAT32 volume the host
wrote over mass storage.""")

copy(LOCK,FP,HS); apply(NC,[1])
commit("diagnostics: inline measurement points","""
Each is marked `\\ DIAG <name>` where it sits.

- lock-release (lock.fs): the lock, its holder and the releasing task
  when release-lock's ownership check fails. Stored, not printed,
  because the check runs inside the lock's slock.
- frame-depth, frame-leak (frame_process.fs): the frame-process
  task's data stack depth at the top of its loop, what frame handling
  and refresh leave behind, and the latest frame that left anything.
  On a hot path, so compiled only when
  net-config::frame-process-probe? is true; it is false here.
- http-abandoned (http_server.fs): requests ended by an exception,
  and the latest exception.

Records are zeroed at boot. The words that display them follow in the
next commit.

Status: the probes located the TCP imbalances fixed earlier in this
series on an RP2350. Their present form, under the constant and with
an initializer, is by inspection.""")

copy(*wfiles('extra/rp_common/diagnostics/*'))
commit("diagnostics: display words and stand-alone tools","""
extra/rp_common/diagnostics/, with a README indexing every DIAG point.

- lock_diag.fs, frame_process_diag.fs, http_diag.fs: display the
  inline records.
- ipv4_endpoints.fs: the state of every endpoint of an IPv4
  interface, read without taking a lock.
- usb_ncm_endpoint_probe.fs: endpoint states by handle, a count of
  free endpoints, and a listen with no server behind it.
- usb_ncm_frame_echo.fs: echoes frames of ethertype $88B5 below any
  IP stack, for frame-path timing from a host.
- usb_ncm_files_timing.fs: times read-file apart from the send path.
- diagnostics_all.fs loads the display words and the endpoint lister.

Status: the three usb_ncm tools and earlier forms of the display words
have been used on an RP2350; the files as arranged here have not been
loaded.""")

copy('extra/rp_common/net_tools/iperf_v02.fs','extra/rp_common/net_tools/README_IPERF.md','extra/rp_common/usb_ncm_iperf_all.fs')
sub('extra/rp_common/usb_ncm_iperf_all.fs',"#include extra/rp_common/net_tools/iperf.fs\n","")
sub('extra/rp_common/usb_ncm_iperf_all.fs',"\\ iperf.fs is included here","\\ iperf_v02.fs is included here")
sub('extra/rp_common/net_tools/iperf_v02.fs',"""\\ The device half of an iperf2 TCP test.  Second version of this file:
\\ iperf.fs remains alongside it, under the module name iperf, so the two
\\ can be loaded together and compared.  Both speak iperf2; the V02 is the
\\ file's, not the protocol's.""","""\\ The device half of an iperf2 TCP test.  The V02 in the name is this
\\ file's version, not the protocol's: it speaks iperf2.""")
s=open(os.path.join(S,'extra/rp_common/net_tools/README_IPERF.md')).read()
a=s.index("- `iperf.fs` — the first version"); b=s.index("- `../usb_ncm_iperf_all.fs`")
s=s[:a]+s[b:]
s=s.replace("zeptoIP and both iperf modules and nothing else","zeptoIP and the iperf module and nothing else")
open(os.path.join(S,'extra/rp_common/net_tools/README_IPERF.md'),'w').write(s)
g('add','-A','extra/rp_common')
commit("net_tools: the device half of an iperf2 TCP test","""
iperf_v02.fs receives or sends an iperf2 TCP stream so that a host's
iperf can measure throughput over zeptoIP. usb_ncm_iperf_all.fs loads
it over the NCM link with nothing else alongside.

Status: exercised on an RP2350 in both directions.""")

copy('docs/words/usb_device.md','docs/words/usb_ncm.md','docs/index.rst','docs/words/console.md','BUILDING_AND_USING_ZEPTOIP.md','README.md','QUICK_START_USB_NCM.md')
commit("docs: the USB device, the NCM class, and zeptoIP over NCM","""
docs/words/usb_device.md covers choosing classes at boot, detaching,
the interrupt priority and the mass storage words;
docs/words/usb_ncm.md the NCM class and its frame interface.
BUILDING_AND_USING_ZEPTOIP.md gains a section on bringing up the link.
console.md names usb-special-enabled? as the word is spelled.""")

apply(NC,[2,3])
commit("net_config: eight endpoints and a 6000 byte receive buffer","""
Offered apart from the rest, to take or leave: it raises RAM use on
every zeptoIP platform, not only over NCM.

max-endpoints goes from 4 to 8, so the HTTP server runs seven tasks. A
browser opens up to six connections to one host as soon as it has a
page's HTML, and does not retry a stylesheet or script whose
connection was refused; with three server tasks pages rendered
without them. max-endpoint-in-size goes from 3000 to 6000, doubling
the advertised receive window.

Status: exercised on an RP2350, which has the RAM for it.""")
print(g('log','--oneline','main..usb-ncm'))
