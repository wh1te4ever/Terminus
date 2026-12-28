# Terminus

Terminus is an Apple Neural Engine kernel read/write primitive supporting iOS
27.0 through 27.2.1. It uses exact machine/build profiles to resolve KASLR,
prepare the required ANE models and expose serialized kernel buffer I/O, and
has been tested on the device/build pairs listed below. iOS 26.x and iOS 18.x
are not susceptible to this bug.

The repository also includes a demo that uses Terminus to demonstrate
RemoteCall access to and interaction with SpringBoard.

## ANE parser bug

ANE models describe their inputs and outputs as numbered planes. As of iOS
27.2.1, the HWX parser trusted the plane ID supplied by each `PlanarMap`
through property `0x581`, even though only values 0 through 3 were valid. It
then used that number as an index into temporary stack and heap tables. A much
larger ID could therefore make the parser read or overwrite 32-bit values
outside those tables.

Terminus arranges otherwise valid HWX graphs so those misplaced writes become
useful zero and unsigned-max kernel stores. It combines them with a normal
kernel copyout path to provide the read/write primitive below.

Apple fixed the issue in iOS 27.3 beta 1 (`24C5037i`) by rejecting plane IDs
above 3 before they reach the vulnerable code.

## Primitive

Terminus uses ANE operations to redirect a `host_statistics64` cache for
kernel reads and to compose kernel writes. It restores the affected cache
state before returning to the caller. H12 targets can keep an acknowledged
bulk session open for repeated operations. The public API is in
[krw.h](sources/krw/krw.h).

On iPad mini (A17 Pro), `iPad16,1`, and iPhone SE (2nd generation),
`iPhone12,8`, with build `24B156`, `krw_init` uses ANE to set up one Unix
socket. The kernel manages its receive queue. Terminus then waits for ANE
work to finish. Later `krw_kreadbuf` and `krw_kwritebuf`
calls use the socket without loading an ANE model. Each socket call accesses
at most eight bytes within one 16 KiB kernel page. Writes check the copied
bytes. If a step fails, they try to restore the original bytes. One public
write is limited to 1 MiB. The caller must supply a mapped kernel address.

For these targets, build with `ARCHS=arm64e`. `RUN TESTS` or `--auto` checks
a kernel read and an eight-byte write and restore, makes 128 more reads after
ANE stops, and calls `krw_deinit`. Deinitialization restores the socket queue
and releases both file descriptors and the locked app page. Five earlier
physical-device runs passed 50,000 reads and 2,500 write-and-restore cycles
in total, with no reported operation or cleanup failure. These five runs do
not measure long-term reliability. The iPhone SE socket route uses addresses
verified in its exact kernelcache.

### How the stable carrier works

During `krw_init`, ANE finds the app's socket and the kernel address that
maps the same physical memory as one locked 16 KiB app page. The app puts a
synthetic `mbuf` header, the metadata for a socket message, on that page.
One ANE write points the kernel-owned receive queue's tail at this header.
Terminus then stops ANE.

For each chunk, the app sets the header's data address to a mapped kernel
address supplied by the caller. `recv(MSG_PEEK)` copies up to eight bytes
from that address; `send` copies up to eight bytes to it. Writes are read
back, with a restore attempt on failure. `krw_deinit` restores the queue,
closes the sockets, and unlocks and unmaps the page.

## Demo

`Demo` contains a SpringBoard remote-call demonstration built on
Terminus. It installs an animated overlay that remains active after Demo exits.
Reboot before retrying if `Documents/bulk_session.open` survives a run.

## KASLR slide recovery

Terminus now recovers the slide from freed kernel-stack pages. A truncated
LZFSE `bvxn` stream makes a sandboxed compressed-file read return pages that
the decompressor did not initialize. The resolver grooms freed kernel stacks,
recognizes frame chains, and votes their saved return addresses against the
exact kernelcache. It publishes a slide only when the leading vote has at
least 12 distinct return addresses and twice the runner-up's support.

This is the repository's sole KASLR resolver. On a cold run, Terminus uses the
vendored `libgrabkernel2` path to download the current machine/build
kernelcache from Apple's firmware CDN and caches it under the app's Caches
directory. A bundled `kernelcache.<profile>` or `kernelcache` resource can be
used for offline runs. In either case the resolver checks the kernel UUID (or
the running `kern.version` when UUID access is restricted) and then checks the
static kernel base against the exact Terminus target profile.

The LZFSE disclosure is fixed in iOS 27.3. Terminus's supported 27.0 through
27.2.1 builds remain in range; a fixed build fails closed after the trigger
stops returning pages.

## Device support

Support is tied to an exact device and OS build, not an iOS version alone.
Terminus has been tested on these device/build pairs:

| Device | iOS version | Build |
| --- | --- | --- |
| iPad mini (A17 Pro, `iPad16,1`) | 27.2.1 | `24B156` |
| iPhone 11 (`iPhone12,1`) | 27.2.1 | `24B156` |
| iPhone 11 Pro (`iPhone12,3`) | 27.2.1 | `24B156` |
| iPhone SE (2nd generation, `iPhone12,8`) | 27.0.1 | `24A446` |
| iPhone SE (2nd generation, `iPhone12,8`) | 27.2.1 | `24B156` |
| iPhone 18 Pro (`iPhone19,2`) | 27.0.1 | `24A446` |
| iPhone Duo (`iPhone19,4`) | 27.1 | `24A94425` |

These profiles are in the runtime table and every address was derived from the
exact kernelcache, but no hardware run exists for them yet:

| Device | iOS version | Build | Status |
| --- | --- | --- | --- |
| iPhone 11 Pro (`iPhone12,3`) | 27.0.1 | `24A446` | offsets-verified, carriers refused |

A row that claims kernel I/O must also carry
`KRWCapabilityValidatedHWXCarriers`, meaning its HWX carriers and sink planes

### Bisecting an unproven row's carriers

A row refused by that gate can still be brought up deliberately, because the
refusal is there to stop an accidental run rather than a deliberate one. Copy
`tools/krw-bringup.plist` into the app's Documents directory over file sharing
and launch the app. Nothing else turns this on: no profile row, argument or
environment variable does, and the file applies only to a row the gate would
otherwise refuse.

Each exact-scratch field is issued as its own HWX carrier, so a field whose
carrier the ANE parser mishandles ends the launch and reboots the device. The
app therefore records the field it is about to issue into that same plist and
syncs it with `F_FULLFSYNC` before issuing it, so the record outlives the
panic. The next launch reads it back, prints

```
BRINGUP VERDICT field=<n> phase=<stage> pointer=<address> offset=<scratch offset> value=<value>
```

and issues nothing at all, so the device is left alone once the field is known.
Two launches are enough: one to reach the field, one to name it. If the launch
ends somewhere that leaves no field cursor behind, the app falls back to
halving the write count per launch, which takes at most nine. If every field is
issued without a panic, it says so instead, which places the fault after the
scratch is built rather than in it.

Pull the plist back off the device and read it with

```
python3 tools/read_bringup.py <path to the plist>
```

The write carrier's plane pair is not a knob to search. In both kexts the plane
is read from the in-memory map record at `+0x84`, shifted left 2 and used as an
unchecked index into a 21-entry stack array, with no magnitude comparison in
either build, so every plane value is equally acceptable to the driver and no
sweep over them can distinguish anything.

Copying `tools/krw-bringup.plist` over the device's copy starts a fresh search.

### Harvesting the device's own native h12 carrier

The panic this row hits cannot be fixed by editing `write_max_template.hwx`. The
quantity that faults is a runtime root count set by `MakeOperationGraphRoots`,
which reads no bytes of the model, and the faulting window is byte-identical
across the two kext builds. A native h12 write carrier is what is needed, and the
offline builders in `tools/model_building` cannot produce one: they are
arch-locked byte patchers over pinned seeds, and there is no compiler here.

The only ANE compiler that can is the one on the device. `transport.m`'s clone
route already drives it with `TargetArchitecture = h12`, so its output is the one
native h12 body that exists anywhere on the phone. Copy `tools/krw-bringup.plist`
into the app's Documents directory under that same name and launch once. As
shipped it asks for a harvest run: the app loads the zero carrier, which is what
drives the compile, records and keeps whatever the compiler wrote in
`Documents/clone-products/`, fsyncs it, and then stops before issuing the write
carrier, so the run cannot panic the device.

The daemon's own output cannot be harvested: `ANECompilerService` writes the
`OutputFileName` / `OutputFilePath` keys into the compiler request itself and
never reads them from `compiler_options.plist`, and its clone directory lives in
`/var/mobile/Library/Caches/com.apple.aned/clones/`, which a third-party app is
refused (`deny(1) file-read-metadata`). So the app calls the compiler in process
instead, through `ANECCompile` in `ANECompiler.framework` — already mapped,
because `AppleNeuralEngine`, which this code dlopens anyway, hard-links it — and
names the output directory itself: `Documents/h12-anec-<seq>/model.hwx`, the same
shape the repository's own h12 carriers record in their `LC_IDENT`. That call
compiles and writes files only; it loads nothing into the kernel.

### Which plane a row's write carrier must use

The plane index is not a tunable and must never be searched: it selects which of
the `PlanarMap` parser's saved callee-saved registers the target address
overwrites. The parser's epilogue then restores that register into its caller,
and the caller uses it as a store base. With the parser prologue at
`0xfffffff0089669a0` (`stp x24,x23,[sp,#0x20]` … `sub sp,sp,#0x250`) the
destination is `parser_sp + 0xfc + plane*4`, so against the save base
`F = parser_sp + 0x250`:

| plane | lands on | the store that consumes it |
| --- | --- | --- |
| 93 / 94 | `F+0x20` = saved `x24` | ANE 10.19.6 max: `str x8, [x24]` at `0xfffffff00895254c` |
| 91 / 92 | `F+0x18` = saved `x25` | ANE 10.102.4 max: `str x8, [x25]` at `0xfffffff008943a78` |
| 105 / 106 | `F+0x50` = saved `x29` | zero: `stur xzr, [x29, #-0x80]` at `0xfffffff008952494` |
| 103 | `F+0x48` = saved `x19` | the H18 zero redirect |

So the pair is fixed by the kext generation, not by the device. A 10.19.6 row
that carries the 10.102.4 pair cannot write at all: 10.19.6 defines `x25` once,
`mov w25, #1` at `0xfffffff008950b00`, and never uses it as a store base. Both
A13-on-24A446 rows carried `91/92` over from their 24B156 siblings and were
corrected to `93/94`; `tests/audit_static.py` now pins the invariant for every
row. The model is not fitted — plane 105 landing on saved `x29` is exactly why
the zero path biases its target by `0x80` (`krw.m`, `-zero64AtAddress:`) to feed
`stur xzr, [x29, #-0x80]`, a constant that was already in the code.

The zero carrier can never be made to store a nonzero value: its store sources
register 31, encoded in the instruction word itself, so no byte of any HWX can
change it. Every route to a real value has to reach the max store at
`0xfffffff00895254c`.

### Where the written value comes from

The max store is `*x24 = max(*x24, P->0x1f0)`, not an assignment. `P->0x1f0` has a
single writer, `0xfffffff008965414` inside `0xfffffff0089649b0` (called from the
consumer at `0xfffffff008950ee8`), which sums `rec->0x50` over records whose
`(u16)rec->0x42 == 5`. Both fields come from **packed** RT-graph TLV keys: header
`0x00010674` (key `0x674`, payload `0x00050000`) sets the kind, and `0x675` /
`0x676` carry the value halves. The key is packed with a count in its high half,
so a scan for the bare key word finds nothing — a trap worth knowing.
`kMaxWriteValueLowOffsets` (`{0x6aa8, 0x5cc8, 0x4ca0}`) is one word past each
`0x675` header in `write_max_template.hwx`.

`zero_h12_template.hwx`, `read_h12_template.hwx` and the device's own native h12
product carry **none** of those keys at any 4-byte offset. For any body those rows
can load, `P->0x1f0` is therefore 0 and the store writes `*addr` back onto itself.
Repointing the working zero body's planes at the max store's register buys nothing,
and it is unsafe besides: it forfeits plane 105/106 on saved `x29`, and the poisoned
`x24` is then passed to `0xfffffff00896644c` and `0xfffffff00896a590`, which treat it
as a live container with `b.hs`/`b.ls` edges into `0xfffffff008966938 brk #0x800`.

So a write carrier for a 10.19.6 row needs a single-procedure h12 body that carries
keys `0x674` / `0x675` / `0x676`. Until one exists, the two A13-on-24A446 rows carry
`writeLowPlane`/`writeHighPlane` `0` — the sentinel `krw.m` checks before any carrier
is issued — so they still read and still zero, and no plan file can reboot the device.

### Planes also reach the caller's registers

The destination `parser_sp + 0xfc + plane*4` is not confined to the parser's own
save area. The consumer's prologue at `0xfffffff008950ab4` ends in `sub sp, sp,
#0x1f0` and the parser's in `sub sp, sp, #0x250`, both after a `stp [sp,#-0x60]!`,
so `parser_sp = S - 0x500` where `S` is the consumer's entry `sp`. Planes 233–256
therefore land in the **consumer's** save area, i.e. the live callee-saved registers
of its caller `0xfffffff00894f760`:

| plane | caller's register | plane | caller's register |
| --- | --- | --- | --- |
| 233/234 | `x28` | 245/246 | `x22` |
| 235/236 | `x27` | 247/248 | `x21` |
| 237/238 | `x26` (its result struct) | 249/250 | `x20` |
| 239/240 | `x25` | 251/252 | `x19` (the driver object) |
| 241/242 | `x24` | 253/254 | `x29` |
| 243/244 | `x23` | 255/256 | `x30` (signed return address) |

The repository's own working read carrier confirms this arithmetic: `read_h12_template.hwx`
carries planes 235/236 and 251/252 (at record `+0x64`: `0x52bc`=235, `0x54dc`=236,
`0x53cc`=251, `0x55ec`=252), `target_profile.m` sets `.readSinkLowPlane = 235`, and
`krw.m` names the 251/252 payload "context" — which is what `x19` is, the object the
caller dereferences at `0xfffffff00894fc28`. Plane 237/238 hits the caller's result
struct, the base of nine stores once the consumer returns 1, with one deref hazard at
`0xfffffff00894fdb8` that a prior `zero64` of `target+8` defuses. Those values are
driver-supplied rather than chosen, so that route is a scatter write, not an
arbitrary-value write.

### Why the write carrier panicked an h12 row, and what fixed it

**The plane pair was wrong for the kext, and the carrier body was never the
problem.** These rows were first given plane 91/92, copied from the 24B156 rows.
The pair selects *which saved register of the HWX parser's frame* the
out-of-bounds plane id overwrites, and the two kexts restore their max-store
pointer from different registers:

| kext | max store | register |
| --- | --- | --- |
| 10.102.4 (24B156) | `0xfffffff008943a68` `ldr x8,[x25]` … `str x8,[x25]` | `x25` |
| 10.19.6 (24A446) | `0xfffffff00895253c` `ldr x8,[x24]` … `str x8,[x24]` | `x24` |

The plane lands at `parser_sp + 0xfc + plane*4`, and the parser prologue
(`stp x26,x25,[sp,#0x10]` / `stp x24,x23,[sp,#0x20]` after
`stp x28,x27,[sp,#-0x60]!`, `F = parser_sp + 0x250`) puts saved `x25` at `F+0x18`
and saved `x24` at `F+0x20`. So plane 91 → `F+0x18` = saved `x25`, correct for
10.102.4; plane 93 → `F+0x20` = saved `x24`, correct for 10.19.6. On 24A446 the
91/92 carrier was aiming the target address at a register that build's max store
never reads, while corrupting one it uses live. The rows now carry **93/94**,
which is already what the iPhone19,x rows on this kext family ship.

**The body was cleared on hardware.** A probe on 2026-12-27 issued this exact
`write_max_template` with the read carrier's in-range sink planes 235/236
substituted for the write pair, so the kext parsed and walked the real body with
no out-of-bounds store anywhere. It did not panic, and `colorOperationGraph`
logged `Num root nodes 13` five times for it, against 11 for the zero carrier.
The 13 roots that appear in the panic register set as `x22 == x23 == 0xd` are a
walk this kext completes normally. The carrier was then rejected after its store,
which is the designed outcome on a `zeroMapCount == 1` row — `krw.m` calls
`expectedFailResult` for exactly that — so `loaded=0` in the probe log is a pass.

Earlier revisions of this file explained the panic as a node-vector seed/capacity
overrun in that walk. **That is withdrawn**; the probe refutes it. Withdrawn with
it: the reading of `x22` as a root count (the kernel's own format string at
`0xfffffff00748752f` names it `ready_node_idx`), and the claim that the walk
precedes any plane write (the parse call sits *inside* an outer loop over
procedure variants, so an earlier procedure's plane write can land before a later
procedure's walk).

The store is still a MAX, not an assignment, so a value only lands where the
target holds something smaller:

```
0xfffffff00895253c  ldr  x8, [x24]         ; *target
0xfffffff008952540  ldr  x9, [x19, #0x1f0] ; the carried value
0xfffffff008952548  csel x8, x8, x9, hi
0xfffffff00895254c  str  x8, [x24]
```

`krw.m` composes around that by zeroing first: `bootstrapWrite64AtAddress` runs
`zero64AtAddress` (plane 105/106 → saved `x29`, hence the `0x80` bias from
`0xfffffff008952494 stur xzr,[x29,#-0x80]`) and only then `write64MaxAtAddress`.
`procObj+0x1f0` is the last member the procedure constructor zero-initialises
(`0xfffffff00895ed84`), so the value has to come from the carrier;
`write_max_template` supplies it with one `op=1` host-only value record per
procedure, at `rt+0x0c64`, `rt+0x1c8c` and `rt+0x2a6c`.

**What 93/94 changed on hardware.** With 91/92 the run panicked the kernel. With
93/94 it does not panic, and the kext *accepts* the carrier
(`loaded=1 handle=279 error=none`) rather than refusing it after the store. That
refusal — load error 53 or 59, underlying status 1, stage 4 — is the carrier's
signature on the devices it was built against, which `expectedFailResult` pins;
it is not a condition the store has to meet, and a kext that takes the body has
not thereby failed to store. So on a row without
`KRWCapabilityValidatedHWXCarriers` that outcome is now allowed through once,
reported as `UNPINNED OUTCOME` — and nothing is built on it until a store has
actually been observed somewhere.

**Nothing is built on an unconfirmed store.** `READ_SETUP` forges a read context
out of earlier writes and then has the kernel walk it, so carrying on from a
store nothing has observed is how this row NULL-dereferenced the kernel at
`0xfffffff00894fc2c` (`ldr x0,[x19,#0x2710]` returning 0, then
`ldr w8,[x0,#0x48]`) — the context had never been written. A row without
`KRWCapabilityValidatedHWXCarriers` now proves the store for itself, once,
before anything depends on it; the code-97 halt in `expectedFailResult` remains
only as a backstop for a run that skipped that check.

**The carrier's store is monotonic, and that invalidated the first attempt to
confirm it.** The consumer does

```
ldr  x8, [x24]          ; 0xfffffff00895253c on 10.19.6 (x25 at
ldr  x9, [x3, #0x1e68]  ;  0xfffffff008943a68 on 10.102.4)
cmp  x8, x9
csel x8, x8, x9, hi
str  x8, [x24]
```

which is `*p = max(*p, v)` unsigned. A write asking it to **lower** a value is a
no-op by construction, whatever the kext does — which is why the composed
`bootstrapWrite64AtAddress` zeroes a target with the zero carrier before raising
it. The first version of the confirmation ignored that. It froze the
HOST_VM_INFO64 cache and then repointed the cache's backing-store pointer at the
kernel Mach-O header (`0xfffffff03ce20000` at the observed slide) and at kernel
text (`0xfffffff03ff88400`), both of which sit **below** the live pointer
(`0xfffffff040b3d650` — `hostVMInfo64DataBase` lives in `__DATA`, above
`__TEXT_EXEC`). Those two legs could not land on any device. A run on
2026-12-27 duly read `NO-STORE` off them, a false negative produced entirely by
the probe. The sibling `--relay-db-probe` scan carried the same defect: it
looked for a landed store by writing `0`, which `max(*p, 0)` cannot do.

**What that run did establish.** Its frozen copyout's first qword was
`0x0000000000000000` — `free_count` and `active_count` both zero, which no
running device reports — while the same run read `0x00008aa40001505c` from the
same offset after unfreezing. The kernel was therefore serving a cached buffer
rather than recomputing, so the two *raising* writes into the cache control
record (`timestamp` to `~0`, `count` to `0x100`) landed. The max carrier does
store on 10.19.6 at planes 93/94. What the run did not establish is a store at
an address of our choosing.

**What confirms a store** now raises in every leg, and the leg that decides it
touches statistics only — never a pointer — so no half-applied write can leave
behind an address the kernel will follow:

- a negative control first, unfrozen: two reads 1.6 s apart must *differ*, or a
  quiet device would make the freeze leg meaningless;
- the freeze, after which two reads 1.6 s apart must *agree*;
- the deciding leg: raise `vm_statistics64.hits` — the snapshot's `+0x48`, a
  counter that only climbs, and the lane the read path already returns its low
  half through — to `0x5445524d494e5553` and read it back out of the copyout.
  Guarded, so a lane already at or above that value reports `INCONCLUSIVE`
  rather than passing for a failed store;
- then unfreeze, and check that the kernel recomputed the lane instead of
  assuming it did.

It prints `WRITE VERIFY verdict=STORES`, `NO-STORE`, `FREEZE-ONLY` or
`INCONCLUSIVE`, and writes `write-verify.txt` beside the probe log.

**Proven on hardware, 2026-12-27.** An iPhone12,3 on 27.0.1 reported

```
WRITE_VERIFY_PROBE ... live_diffs=27 frozen=1 frozen_diffs=0
  lane=0xfffffff055381698 original=0x000000000001fc24
  observed=0x5445524d494e5553 expected=0x5445524d494e5553
  refresh=0x0000000000020326 lane_recovered=1 kr=0x0
WRITE VERIFY verdict=STORES store_landed=1 freeze_landed=1 live_moved=1
```

The negative control moved (27 qwords), the freeze held it still, the chosen
lane took a value of our choosing and gave it back, and the kernel recomputed it
afterwards. **The max carrier stores at an address of our choosing on
AppleH11ANEInterface 10.19.6 with planes 93/94.** The same run then built all 82
exact-scratch fields to `EXACT_SCRATCH READY` and all 8 read links to
`READ_SETUP READY`.

### The forged read context needs a 24A-era field the 24B156 rows do not have

That run panicked on its *first* `kread64`, at static `0xfffffff00894fc2c`:

```
ldr x0, [x19, #0x2710]   ; x19 = forged context -> x0 = 0
ldr w8, [x0,  #0x48]     ; far=0x48, esr=0x96000006
str w8, [x26, #0x94]
cmp w8, #0x101           ; admission count, taken when lower
```

`+0x2710` is the forged context's **post-object link**, and it was never
written, because the A13 rows carried `readPostObjectLinkOffset = 0` —
inherited from the 24B156 rows they were derived from. Scanning each ANE kext's
`__TEXT_EXEC` for `ldr x?,[x?,#0x2710]` settles whose field it is:

| build | ANE kext | loads of `+0x2710` |
|---|---|---|
| 24A446 | AppleH11ANEInterface 10.19.6 | **42** |
| 24B156 | AppleH11ANEInterface 10.102.4 | **0** |

So it is an era of the kext, not a device: every 24A row in the table already
carried `0x2710` (`iphone19,2-24A446`, `iphone19,4-24A94425`) and the 24B156 and
24C65 rows carry none. The comment in `krw.m` calling it "the Duo read relay's
post-object link" was a misattribution; 24A446's A13 kext dereferences it too.

`READ_SETUP` writes `aux` there and the envelope at `+0x2718`. On the H12 route
`aux` is `relay + 0x28`, so the kext's `ldr w8,[x0,#0x48]` lands on
`relay + 0x70` — the admission count already reported as `H12_COUNT … count=`,
accepted when it is at most `0x100`, which is the same bound the kext's
`cmp w8, #0x101` applies. The scratch layout had reserved the slot all along:
`kZeroRedirectDescriptorOffset + 0x78 <= 0x2710` is asserted when the zero
redirect graph is built.

Both A13-on-24A446 rows now set it, and `krw.m` refuses to issue a read on a
24A-era row that does not (code 31) rather than handing the kext a NULL to walk.

With that field set, a run on 2026-12-27 reached `READ_SETUP PROGRESS
phase=post-pair`, then `READ_SETUP READY … loads=12`, and issued its first
`kread64` **without panicking**.

### The read sink pair is per-kext too, for the same reason the write pair is

That `kread64` failed, cleanly:

```
kread64 copyout observed=0x0001107300020a25 low=0x00020a25 high=0x00011073
kread64 rejected: loaded=0 handle=0 ... com.apple.appleneuralengine:53
  Program load failed — no memory ... (underlying=0x1)
```

`observed` equals the run's own `baseline_low`/`baseline_high`, so the relay was
never written. The carrier took the **pinned post-store refusal** — ANE error 53,
underlying 1, stage 4, the very signature that means a landed store on the write
side — and stored nothing, so `relayTouched` was false. (ANE 53's text,
"Program load failed — no memory", is Apple's own string and not a resource
problem; the code cannot distinguish the two, which is exactly why it gates on
`relayTouched` instead of on the error.)

The cause is the sink pair, and the measurement is the same one that fixed the
write planes. Scanning each ANE `__TEXT_EXEC` for a `str ?,[xN,#0x48]` paired
with a `str ?,[xN,#0x90]` on the same `xN` finds **thirteen** pairs in each kext,
in the same order. Twelve use the identical register in both. One does not:

| kext | result store | register | plane pair |
|---|---|---|---|
| 10.102.4 / 24B156 | `str w9,[x27,#0x48]` @ `0xfffffff0089414dc` | x27 | 235/236 |
| 10.19.6 / 24A446 | `str w9,[x26,#0x48]` @ `0xfffffff00894fc78` | x26 | **237/238** |

Both consumer prologues are byte-identical — `stp x28,x27,[sp,#-0x60]!`, pairs
down to x20/x19, `sub sp,sp,#0x1f0` — so saved x27 is at `frame+0x198`, saved x26
at `frame+0x1a0` and saved x19 at `frame+0x1d8`. At two plane ids per eight
bytes that is `235 -> x27`, `237 -> x26` and `251 -> x19`, and 251 is what
`readContextLowPlane` has always been: the arithmetic checks out against a pair
already known good.

The rows carried a comment saying H12 "uses the same legacy pair as iPhone12,1" —
but iPhone12,1 is a 24B156 row. That claim is what put 235/236 here, and it has
been replaced with the correction in both rows.

**Retargeting needed one more change.** `read_h12_template.hwx` bakes
235/251/236/252 into its four planar maps, and `KRWHWXResolveNativeReadLayout`
locates those maps *by their plane values* — so resolving the layout against the
profile made the body unretargetable: any other pair found nothing and the row
was rejected before it could be tried. The body quartet is now a constant that
identifies the body, the profile says where to aim it, and
`PatchH12NativeReadCarrier` rewrites `map+0x64` as it always did. That also
tightens the check it replaced: a diagnostic body carrying the immediate-frame
87/88/103/104 quartet is refused outright rather than accepted whenever a profile
happened to name it.

Everything 24A-era in the table now agrees: `iphone19,2-24A446` and
`iphone19,4-24A94425` already used 237/238 with `readPostObjectLinkOffset =
0x2710`, and the 24B156 and 24C65 rows use 235/236 with 0. The two A13-on-24A446
rows were the only 24A-era rows still carrying the 24B156 values for either.

With 237/238 the read primitive works. A run on 2026-12-27 returned

```
kread64 PASS target=0xfffffff038058400 value=0xd503201f14000a2d
CLEAN_READ PASS address=0xfffffff038058400 size=0x8 target_mutation=0 relay_restored=1
KRW_API kreadbuf PASS address=0xfffffff038058400 size=0x8 route=sealed-read
```

`0xd503201f14000a2d` disassembles to `b #0x28b4` / `nop` — kernel text, read
through the relay, with the relay restored exactly afterwards. The same run then
passed `KRW_API kwritebuf` on a thirteen-byte span, writing `ABCDEFGHIJKLM` into
the scratch and reading every byte back.

### A requested zero does not go through the bounded direct graph

That run still failed, on its last step. The proof writes its thirteen bytes,
verifies them, then restores them to zero — and the restore reported

```
write64_exact begin  target=0xfffffff038c4f810 value=0x0 planes=97/98/103/104/165/166
write64_exact transport loaded=1 exception=0 handle=3871 inputs=16 outputs=2 error=none
kread64 PASS target=0xfffffff038c4f810 value=0x4544434241000000
FAIL clean write failed (exact qword verification mismatch); rollback=PASS
```

A requested zero took a different route from every other write. `write64Exact`
diverted `value == 0` on the H12 route away from the composed zero+max carrier
and into the **bounded direct graph** — a six-plane immediate-frame carrier
(97/98/103/104/165/166). ANE 10.19.6 *accepted* that body outright and stored
nothing. Its frame is a third one, distinct from the max store's and the read
sink's, so aiming it would need its own derivation.

It does not need one. For `value == 0` the composed route **is** the zero
carrier — `bootstrapWrite64AtAddress` zeroes and returns before any max store —
and that carrier is proven to land on this row twice over: the write
verification's unfreeze zeroes the cache timestamp and the statistics come back
live every time, and the composed route already issues it as the transient zero
of *every* non-zero exact write to these same addresses, whose results verified
byte for byte. A zero it could not deliver would have broken those too. So the
diversion is gone and a requested zero is issued by the carrier that works.

That change took effect — the restore now issues `zero_carrier_only=1` in
464 ms instead of fifteen seconds on the direct graph — and the restore still
failed, with the target holding its old value. The zero carrier does not store
either.

### The zero carrier does not store on 10.19.6

The same run proves it a second time, independently of the proof. After every
read the engine puts the relay back, which means *lowering* it: the relay holds
the kernel value just read, and the baseline is small statistics. That restore
is verified by reading the relay back and comparing it byte for byte, and it
reports

```
KREAD RESTORE_RETRY attempt=2 pointer=0xfffffff045821710 expected=0x0
KREAD RESTORE_RETRY_RESULT attempt=2 fields=3 verified=0
```

Three relay fields could not be restored, after two attempts. (`restore_verified=1`
on the `kread64` line refers to the control-record refresh, which only raises.)

So the picture is consistent and complete: **everything that works on this build
is a raise, and everything that needs a lowering fails.** The freeze raises a
timestamp and a count; the magic lane is a raise; the forward half of the proof
writes into scratch that starts at zero, so the max carrier alone produces the
value; the read result is stored by the kext itself. The relay restore and the
proof restore are the only two operations that have to lower, and both fail.

`zero64AtAddress` plants `address + 0x80` into a planar map whose plane ids are
**105/106** — and unlike the max carrier's pair, those are not profile fields.
They are asserted constants baked into `zero_h12_template.hwx`, inherited from
the 10.102.4 work, so no row has ever been able to retarget them.

**What is ruled out.** The zero store is not hard to find — the plane table
above already names it, and that table checks out against the bytes: the 10.19.6
parser prologue at `0xfffffff0089669a0` is exactly as described, `sub sp,sp,#0x250`
with `stp x29,x30,[sp,#0x50]`, so plane 105/106 lands on saved `x29` and
`stur xzr,[x29,#-0x80]` at `0xfffffff008952494` is the store. (The `x29` there is
the poisoned value the parser's epilogue hands back, not a live frame pointer.)

What that store is *not* is a per-kext register split. Both images hold exactly
seven `stur xzr,[xN,#-0x80]` instructions, they pair 1:1 in order, and **all
fourteen use `x29`**:

| | 10.19.6 / 24A446 | 10.102.4 / 24B156 |
| --- | --- | --- |
| the zero store | `0xfffffff008952494` x29 | `0xfffffff008965e0c` x29 |
| six others | x29 | x29 |

So the fix that worked for the max store (x24 vs x25) and for the read sink
(x26 vs x27) does not apply here. Whatever stops the store is upstream of it:
either plane 105/106 does not reach saved `x29` on 10.19.6 — which would need
the parser's bias or frame to differ — or the store is not reached, or `x29` is
re-established before it.

Both kexts are now extractable: see the pzb recipe in the notes. The 10.102.4
`__TEXT_EXEC` for iPhone12 sits at vmaddr `0xfffffff008937e80`, size `0x154c94`
— and the images are not a uniform shift of each other, so every address has to
be found in its own image. Pairing the read sink in this fresh extraction
reproduces the earlier result exactly: of the four `+0x48`/`+0x90` paired stores
in each, the two that belong to the read path are the two that change register.

**The probe.** Discovering this cost eleven minutes of device time, because the
forward half of the proof passes without a working zero. The engine now settles
it up front, right after the first `kread64` and before the proof's write
phase: it raises the one envelope qword the proof reads but never writes
(`envelope + 0x10`) to `kZeroProbeMagic`, confirms the raise, issues a `zero64`,
and reads back.

```
ZERO_PROBE verdict=LOWERS|NO-LOWER target=... before=... raised=... cleared=...
```

`NO-LOWER` fails the run at once with code 82, naming the plane pair and where
it came from, rather than reporting a passing write eight minutes later. A probe
that passes leaves the qword zero again and the proof continues unchanged.

### Why the native zero carrier cannot be repaired from an HWX

Pairing the two kexts settles it, and the answer is not a plane.

**The plane is right on both.** The out-of-bounds store is not in the parser at
all — the parser hands a buffer to a callee as its third argument,
`x2 = parser_sp + 0xd0`, and the callee does

```
mov  x12, x20            ; x20 = parser_sp + 0xd0
str  xzr, [x12, #44]!    ; x12 = parser_sp + 0xfc
...
ldr  w16, [x2, #0x84]    ; the plane id, from the record
lsl  x3,  x16, #2
add  x1,  x12, w3, sxtw  ; parser_sp + 0xfc + plane*4
str  w16, [x1]           ; THE STORE
```

Those ten words are byte-identical in both kexts, as is the parser prologue
(9/9 words) and epilogue (10/10). There is **no bounds check on the plane id** in
either — only the arm64e 32-bit index-overflow poison, which never trips below
`0x20000000`. So plane 105/106 lands on the parser's saved `x29` in both, and
`stur xzr,[x29,#-0x80]` is the store in both.

This also turns the plane table above from a fitted model into a computed one.
Because the parser is called straight from the consumer, `parser_entry_sp ==
consumer_sp`, which fixes both save areas against `parser_sp`:

| frame | base | formula | gives |
| --- | --- | --- | --- |
| parser | `F = parser_sp + 0x250` | `plane = F_off/4 + 85` | x25 91/92, x24 93/94, x19 103/104, **x29 105/106** |
| consumer | `C = parser_sp + 0x4a0` | `plane = C_off/4 + 233` | x27 235/236, **x26 237/238**, x19 251/252 |

Every mapping already proven on hardware falls out of that, the read sink's
237/238 included — derived from geometry alone, having been found the hard way.

**What differs is whether the store is reached.** It sits *inside* the per-record
loop, behind a predicate. 10.102.4 gates it with

```
ldrb w12,[x12]
and  w11,w11,w12     <-- no counterpart in 10.19.6
tbz  w11,#0, ...
```

where that extra `and` carries a per-kind override: `w11` is 0 exactly when the
record kind at `+0x32` is 1, which forces the branch regardless of the gate byte.
10.19.6 has no such instruction — it reuses `w11` as the record pointer, so the
switch result cannot survive into the predicate. **The max store, by contrast,
sits *outside* that loop and is reached even when the record list is empty.**
That is the whole shape of this build in one sentence: every raise works because
it needs nothing from the record list, and every lowering fails because it does.

No byte of any HWX can supply a missing instruction. The native zero carrier is
not repairable here.

### The zero goes through the read carrier instead

The read carrier already touches six qwords relative to its forged sink —
`+0`, `+0x48`, `+0x90`, **`+0xa0`**, `+0xa8`, `+0xc0` — a set this code has
snapshotted and restored around the relay since before any of this. The one at
`+0xa0` is `str xzr,[x26,#0xa0]` at `0xfffffff00894ff50`: an exact eight-byte
zero, to a pointer aimed by **the plane pair already proven on hardware**, in the
same function and the same invocation as the read sink, with `x26` not redefined
in between.

So a requested zero biases the forged sink down by `0xa0` and clears the target
instead of the relay. `.zeroViaReadSinkBias = 0xa0` on the two A13-on-24A446
rows; every other row keeps its working native carrier.

One guard on the path reads back `*(u64*)(sink+0x08)` and needs it nonzero. That
qword is not ours, so it is **raised** with the max carrier first — a larger
value survives, a smaller one becomes the sentinel, and either way nothing is
lowered. Two further guards read back the halves the carrier has just stored,
which is why the value *read* must have both halves nonzero; every lowering this
engine needs reads the target itself, which supplies them.

**The collateral is real and is the open question.** Relative to the cleared
qword `T`, an invocation touches `T-0xa0`, `T-0x98`, `T-0x58`, `T-0x10`, `T`,
`T+0x08` and `T+0x20`. `T+0x08` means **zeroing a qword scribbles four bytes of
the next one**, so adjacent qwords cannot be cleared independently — the
clean-write path happens to write ascending, so a later store repairs an earlier
scribble, but that is an ordering property to rely on deliberately, not a
coincidence to leave unremarked.

### It is not a drop-in for `zero64`, and the device said so immediately

The first build routed it from inside `zero64AtAddress`, which was wrong, and the
run showed exactly why before it reached the probe:

```
ZERO_VIA_SINK issued target=0xfffffff04e3dc0f8 sink=0xfffffff04e3dc058 bias=0xa0 loaded=1
ZERO_VIA_SINK issued target=0xfffffff04e3dc0f0 sink=0xfffffff04e3dc050 bias=0xa0 loaded=1
WRITE VERIFY verdict=STORES ...
FAIL HOST_VM_INFO64 prime failed kr=0x0 count=0
```

Those two targets are `control+8` and `control+0`: the write verification's own
unfreeze. `zero64` is not only the lowering primitive, it is also the **transient
clear of every composed write**, so routing it here aimed a `0xc8`-byte
scribble straight through the HOST_VM_INFO64 control record, and the next prime
returned no entries. It would also have recursed — the read path forges its
context with ordinary writes, and each of those would have spawned another read.

So the lowering carrier is now its own primitive, `zero64ViaReadSinkAtAddress:`,
with **exactly one call site**: the requested zero in `write64ExactAtAddress:`,
where zero is the final value rather than a transient clear. Everything else
keeps the native carrier, whose no-op behaviour costs nothing on a raise. And it
refuses outright unless `[T-bias, T+0x28)` lies inside the scratch window —
outside it this is not a zero, it is a scribble through someone else's data. The
audit pins the call-site count, so a future caller cannot quietly be added.

### The lowering works, and clobbers exactly one qword above its target

```
ZERO_PROBE verdict=LOWERS route=read_sink target=0xfffffff045cdf820
           before=0x0 raised=0x5a45524f50524f42 cleared=0x0
```

Raised to the magic, then cleared. **The read sink lowers.** The proof then got
further than it ever had — both envelope qwords stored and verified, the restore
accepted — and failed on the comparison instead:

```
ZERO_VIA_SINK issued target=0xfffffff045cdf818 sink=0xfffffff045cdf778 bias=0xa0
kread64 PASS target=0xfffffff045cdf820 value=0x000000e800000004
FAIL scratch restore failed: mismatch
```

`0x...820` is `T+0x08`. That is the collateral, and disassembling the carrier's
function end to end gives the complete set. Every store through the forged sink
`P`, in program order:

| site | store | offset | vs `T = P+0xa0` |
| --- | --- | --- | --- |
| `0xfffffff00894fc30` | `str w8,[x26,#0x94]` | P+0x94 | T-0x0c |
| `0xfffffff00894fc78` | `str w9,[x26,#0x48]` | P+0x48 | T-0x58 |
| `0xfffffff00894fc80` | `str w9,[x26,#0x90]` | P+0x90 | T-0x10 |
| `0xfffffff00894ff20` | `str x8,[x26]` | P+0 | T-0xa0 |
| `0xfffffff00894ff34` | `str w0,[x26,#0xa8]` | P+0xa8 | **T+0x08** |
| `0xfffffff00894ff40` | `str w9,[x26,#0xac]` | P+0xac | **T+0x0c** |
| `0xfffffff00894ff50` | `str xzr,[x26,#0xa0]` | P+0xa0 | **T** |

`w0:w9` is exactly the `0x000000e800000004` that landed on the proof's third
qword. In qwords there are four touched slots, three below `T` and **exactly one
above: `T+0x08`**. (The `stp q0,q0,[x26]` memset and the `str wzr` pair at
`0xfffffff00894f964` are earlier than the call at `0xfffffff00894fa74` whose
return installs the poisoned x26, so they are not ours and do not count.)

The repo's own `restoreOffsets[] = {0, 0xa0, 0xa8, 0xc0, 0x48, 0x90}` turns out
to be right after all: it is qword-granular, so `+0x90` covers `+0x94` and
`+0xa8` covers `+0xac`. Only `+0xc0` is surplus — no store in 10.19.6 reaches it.

**The fix is ordering plus one guard qword.** The clean-write pass writes
ascending, so a clobber inside the envelope is repaired by the next qword's own
store. Only the one that escapes the top needs help, so the pass now reserves a
trailing guard qword, snapshots it with the rest, and writes it back afterwards
— but only when a lowering actually fired, so an ordinary raise stays
blast-free, and only when the guard stays on the same 16 KiB page, since an
eight-byte store cannot cross one.

### What was ruled out, with the reason

**A surgical zero does not exist in this function.** Only two eight-byte zeroes
run through the sink register, `+0xe0` and `+0xa0`, and the first is in the
pre-call memset.

**`str xzr,[x24]` at `0xfffffff008950af4` is refuted.** It looked ideal — two
exact zeroes needing no plane write at all — and `x24` really is ours:
`x24 = x1` at entry, and its only caller, `0xfffffff00894fa74` inside the read
function, passes `ldr x1,[x19,#0x2718]`, a field this code already forges
alongside `+0x2710`. But the engine sets it to `envelope = address - 0x40`, so
`str xzr,[x24,#0x40]` would clear `*(address)` — the read target — on every
read. **Reads of kernel text succeed and do not panic**, which they could not if
that store fired on a read-only page. The stores are gated by the call at
`0xfffffff008950aec` and that gate is closed on this path. No device probe was
needed to settle it.

### It passes

```
KRW PROOF PASS total_ms=849133
CLEAN_WRITE PROGRESS phase=guard pointer=0xfffffff050ee3820 value=0x0
CLEAN_WRITE PASS address=0xfffffff050ee3813 size=0xd envelope=...+0x18 qwords=3
```

iPhone12,3 on 27.0.1 / 24A446, end to end: read, write, lowering, surgical
restore. The guard qword did exactly what it was added for.

### Where the fourteen minutes went

Of 849 s, **801 s is inside 25 `kread64` calls**, and of each read:

| leg | share | avg |
| --- | --- | --- |
| relay restore | **70.6%** | 22.6 s |
| setup | 13.5% | 4.3 s |
| preflight | 12.1% | 3.9 s |
| carrier | 3.4% | 1.1 s |

The carrier itself is 3%. One read issues 22 `zero64` and 13 `write64_max`
loads, and most of them restore the relay.

**Half of that work could never have done anything.** The restore writes six
relay qwords back and then retries the ones that still differ, twice. On 24A446
three of the six — `+0xa0`, `+0xa8`, `+0xc0` — hold **zero** before a read, and
a composed write of zero is `zero64` then `max`: with the clear a no-op on this
build and `max(0)` unable to lower, the qword keeps whatever it had, whatever
happens. The device had been saying so all along: **50 `RESTORE_RETRY` rounds in
one run, every one `verified=0`, not one success.**

What actually puts the relay back is the control rearm — the
`restore_mode=refresh-verified` every read reports — which makes the owning
subsystem recompute the whole snapshot. So those writes and their retries are
now skipped, with `skipped_zero_restores` on the refresh line and
`RESTORE_RETRY_SKIPPED` where a round used to be. **No stored byte changes**;
what goes away is a carrier load and a 900 ms settle for each of them.

Still on the table, in order of size: amortising one relay restore across a
multi-qword `kreadbuf` instead of one per qword (the three 0x18 reads cost
~100 s each), and the fixed settles. *There are four of those, not three.*
Alongside the 900 ms before the restore, the 900 ms after and the 900 ms after
the rearm, `krw.m` sleeps a fourth 900 ms at the final unfreeze, and that one
emits nothing — so every accounting here, this paragraph included, was one
sleep per read short until a census of the carrier loads caught it. It is now
reported as `final_unfreeze_ms` on the `KREAD RESTORE_REFRESH` line. Four
settles are 3.6 s of every read.

**That fourth settle has now been priced and removed, and it is three again.**
The 40CB run put it at 900 ms x 6 reads = 5,400 ms and showed it waits for
nothing: between it and the function's return there is no `HostVMInfo64Copy`,
no `loadModelData`, no `read64`, no `write64`, no `zero64` and no other
`usleep` — only emits, the code 38-43 gates and comparisons over `NSData`
already in hand, and the last kernel sample (`relayRearmedCheck`) is taken
*before* the final disarm. **It is not a clean 5,400.** Twice in that run the
idle gap discounted the next max store — read 3's control freeze cost 570 ms
and read 5's ZEROPROB raise 1,190, against ~1,724 cold — so 1,688 ms goes back
to the carrier and the real saving is **3,712 ms**. `final_unfreeze_ms=0` only
proves the removal shipped; **`skipped_zero_restores` holding at 3 on all six
reads is what proves it was safe**, because the next read's `relayBefore` is
sampled *before* that read's pre-restore settle, so nothing absorbs late
parser bookkeeping landing in `+0xa0`/`+0xa8`/`+0xc0`. Revert on
`skipped_zero_restores=0`.

**The settle-adjacency law, proven 6/6.** A `write64_max` issued immediately
after a >=900 ms idle gap **with no model load in between** costs 843 ms mean
(902, 842, 886, 837, 770, 822). The same store after another model load costs
1,724 (1731, 1705, 1812, 1676, 1680, 1741). After a gap but with **one**
`zero64` in between it costs 1,769 (1758, 1753, 1766, 1790, 1758, 1790) — one
intervening load destroys the whole discount. **Adding a sleep to earn it is a
net loss** (pay 900, save ~860); only an already-paid gap can be spent. All six
843 ms samples are the one address `0xfffffff03857c0f0 <- UINT64_MAX`; the only
non-control bare max in the run cost 1,190, so use 1,190 and not 843 when
projecting anything outside the control record.

**Held, not shipped: eliding the clear in front of a proven zero.** In
`cleanWrite`'s store the target's current value is already in
`originalWords[index]`, from a verified `read64AtAddress`. Where it is zero,
`max(0, v) == v` and the destructive clear buys nothing: 551 ms of `zero64` on
the 40CB TERMINUS store, plus up to ~1,004 ms of discount on the max that
follows. This is **not** what the `DO NOT SKIP THE TRANSIENT CLEAR` banner
forbids — that was the *retarget* path, an unconditional skip, in front of a
*lowering*, with no read-back, and it served `0x...3818` for a read of
`0x...3810` on 2026-12-27. Here the zero is proven, the per-qword code 74
read-back is kept, and a stale snapshot fails safe (the only writer that can
diverge `originalWords` is the read-sink collateral, which writes zeros).
**Do not extend it to the retarget.** Ship it in its own build: it and the
fourth-settle removal compete for the same 900 ms gap before that store, so
together they are 4,263 ms, not 5,267, and neither can be attributed.

Measuring the rest of the hot path moved most of the weight somewhere else
again. A `write64_max` carrier load costs ~1822 ms against a `zero64` load's
~423 ms, and the gap is not the carrier: `loadH12ClonedModelData` drains every
pending unload before admitting any `max-`/`maxq` tag, unconditionally, and an
unload ticket lives `KRWUnloadDelayNS` = 1500 ms. Seven max loads per read —
two to freeze the cache, three to restore relay slots, two to rearm — put ten
seconds of that drain in every read. The drain is load-bearing: it exists to
stop a livelock between the retry budget and `performUnloadTicket`, which take
the same monitor. Narrowing it to the max-after-max case is the single largest
remaining win and also the one most likely to deadlock the transport, so it
belongs in a run of its own.

**What not to touch, with reasons.** Each of these looks like dead weight and
is not:

- *The relay+0 restore.* Dropping it saves ~2.4 s and trips the retry gate,
  which then adds a composed pair and a 900 ms settle twice. Net loss.
- *The retarget's composed clear.* 1185 ms, and the envelope slots are never
  read back by anything — a wrong one returns a **neighbouring qword as the
  answer** on a bare `kreadbuf` rather than failing. Exactly the wrong failure
  mode for a read-heavy workload.
- *The pre-restore and rearm settles.* The first protects the relay bytes the
  carrier still writes; the second, brought forward, makes
  `RelayBytesEqual(relayRearmed, relayRearmedCheck)` two reads of the same
  static cache, so the code 39 gate becomes a tautology. Neither can poll
  `host_statistics64` instead: the cache is unfrozen there and the request is
  capped.
- *Per-qword verification read-backs.* Three separate reviews have confirmed
  these load-bearing. `write64_exact PASS` fires when the carrier is accepted,
  not when memory changes.
- *A "cache is already frozen" flag.* The same control record is frozen and
  disarmed from six other places; a stale flag that skips a required freeze
  lets the unfrozen cache recompute and the read copies out live statistics
  instead of the carrier's store.
- *Moving the pre-restore settle, not only deleting it.* It is there to wait
  **before any restore**, and the first restore store is the composed clear's
  own `zero64` on the relay. Sliding the settle past that zero puts the first
  store inside the very window the settle exists to drain, and the thing left
  changed is a live `host_statistics64` backing store, not one failed read.
- *The code 39 gate.* `RelayBytesEqual(relayRearmed, relayRearmedCheck)` does
  not prove the relay was restored — `restoreVerified` is recomputed there and
  `relayRestored` is overwritten with the refreeze sample. It proves the
  refreeze held across the comparison window, which is a different and still
  useful fact. Document the reassignment; do not delete the gate. And do not
  "fix" a mismatch by resampling `relayRearmedCheck` alone: it is compared
  against a snapshot taken before the refreeze, so the retry cannot converge.
  The only correct retry is the whole disarm → settle → resample → refreeze
  cycle, and the one-second window it assumes has never been observed.
- *Reading `originalWords` lazily in the rollback path.* Every index the
  rollback visits is in `attempted`, which means its store was already issued,
  which means it is already clobbered. Reading the "original" then yields the
  damage, writes it back, verifies it against itself and prints
  `rollback=PASS` having restored nothing.

**Three ways to misread the log.** `cache_mode=frozen` is an ivar, not an
observation: it renders `_readPrimeOnly ? "prime-only" : "frozen"`, so the
zero-via-sink legs print `frozen` next to `preflight_ms=22` on a leg that
skipped the freeze entirely. And `kread64 begin` is not `kread64 PASS` — the
45E1 run has nine of the first and seven of the second. Third: on this row
`relay_restore_mode=` and `restore_mode=` **disagree by construction**. The
copyout line resolves `h12NativeReadCarrier` and prints `refresh-verified`;
the `kread64 PASS` line one emit later tested only `_readPrimeOnly` and printed
`exact` for the same read, six times out of six in the 40CB run. Fixed, but a
log from before that fix shows both. And `republished_at_disarm` could never
have said anything: it is a whole-record `RelayBytesEqual` over 0x1a0 bytes
between the frozen pre-read snapshot and an **unfrozen** live sample, so `0` is
the only value it can take. The slot-level `rearmed_low`/`rearmed_high`/
`forged_low`/`forged_high` fields replace it, and they are still only
necessary, never sufficient — they are measured with the restore loop running.

**`preflight_ms` is not a stage, it is the freeze pair.** Across the 40CB run
the six `preflight_ms` values sum to 18,945 ms and the two `write64_max` to the
control record that immediately precede each read sum to 18,787 — **99.17%**,
residual 22 to 43 ms per read. Negative control: the `ZERO_VIA_SINK` leg has no
freeze pair and reports `preflight_ms=23`. So "shorten preflight" and "lower the
`write64_max` mean" are the same milliseconds, and so is any plan to stop
re-freezing: control-record traffic is 24 stores and 34,191 ms, **38.1% of all
max time**, split freeze 18,787 / refreeze 15,404. Count it once.

**Do not add a carrier saving to a read saving.** Of the 66 `write64_max` in
that run, 49 (76,059 ms, 72.9% of all max time) and all 28 fixed settles are
*inside* the 133,862 ms the seven reads report. Summing the two accountings
produces a plan that removes 230 s from a 151 s run.

**What a durable zero leaves above the span.** `kwritebuf` of a zero stops at
the guard qword when that guard already held zero, because repairing it is
itself a lowering whose collateral lands one qword further out: the dirt moves
rather than clearing, and moving it costs a ZEROPROB raise, a four-load
retarget, a sink zero and a full verify read — 21,140 ms on the 45E1 run. The
caller's own bytes are exact and verified; **one qword past the printed
envelope holds the carrier's collateral**, always inside the engine's scratch
window because the code 83 check demands it. `neighbors_restored` is now
measured rather than asserted, on both the engine's `CLEAN_WRITE PASS` line and
the API's `kwritebuf PASS` line, so a harness that reads past the envelope can
tell. A guard whose original is nonzero is still repaired: that restore is a
raise, it has no collateral, and it is the case the guard was added for.

**Still not proven on hardware:** nothing, for the primitive itself. What these
rows still lack is `KRWCapabilityValidatedHWXCarriers`, pending a repeat of the
pass on the faster path.

A bring-up plan whose only key is `enabled` verifies the write store first on
an unvalidated row, then runs whatever the row's plane pair
implies — the benign loadability probe where that pair is unpinned, the real
carrier where it is pinned. Adding `harvest` collects the on-device compiler's
products and stops before the carrier; setting `probeWritePlanes` forces either
behaviour explicitly.

The probe log reports what it found, so there is no need to pull the load
journal first: `DIRECT_COMPILE seq=… sym=1 rc=… status=… out=… errors=…`, then a
`DIRECT_PRODUCT name=model.hwx bytes=… magic=0xbeefface cpusubtype=3 hwx=yes`
line per file the compiler wrote, then `BRINGUP HARVEST product …` for the clone
directory and a `products=N hwx_bodies=N kept=N` summary.
A kept file with magic `0xbeefface`, cputype `0x80` and cpusubtype `3` is the
seed a native h12 write carrier can be built from. `hwx_bodies=0` means the
compiler left no body of its own and the carrier has to come from a write-graph
MLIR fed through this same compile path instead.


Deleting it closes the gate again.

were exercised on that exact device and build. `krw_init` refuses a row
without it rather than hand the ANE parser a model the build was never shown,
because that failure mode is kernel state corruption rather than a returned
error. `iPhone12,3` / `24A446` is currently such a row.

Bringing up a target means deriving its kernel addresses, scratch and copyout
layout, ANE subtype and plane geometry, then adapting native HWX carriers and
validating their reads, writes and cleanup on hardware. Derivation records are
kept in [device_profiles](device_profiles/), with the supporting profile and
model-building helpers in [tools](tools/).

Those details can differ between devices on the same release and between
builds for the same device. Model admission varies as well: some targets load
precompiled carriers directly, while others require a compiler-created clone.
Profiles and models are never assumed portable, and unknown combinations fail
before ANE initialization.

The `iPhone19,2` / `24A446` profile is runtime-validated on iPhone 18 Pro. Its
`arm64e.x1` kernel layout, H18 carrier planes, scratch window, standard kernel
I/O proof and acknowledged bulk session were all verified on the exact build.

The `iPhone12,3` / `24A446` profile was derived offline from the exact
`kernelcache.release.iphone12` fileset in the 27.0.1 restore image. Its ANE
carriers and sink planes are carried from `iPhone12,8` / `24A446`, whose
`AppleH11ANEInterface` is the same 10.19.6 binary: the two `__TEXT_EXEC`
segments are the same size and compare equal word for word once PC-relative
page immediates are normalized. Nothing about this row has been run on an
iPhone 11 Pro yet, so treat a first run as bring-up rather than a known-good
target. Its first device run resolved KASLR on the first attempt and
reported a ready scratch window, then failed in the acknowledged bulk probe
before any verified read.

An acknowledged bulk session is only the conformance run for a profile
carrying `KRWCapabilityAcknowledgedBulkSession`, which means the session was
exercised on that exact device and build. `iPhone12,8` / `24B156` is the only
row with a recorded `KRW_API BULK_PROBE PASS`, so it is the only row that
carries the bit; the other H12 rows, whose derivation records state their
bulk slots were never exercised, run the standard proof that validated them.

## Credits

- [0xjohnny](https://x.com/0xjohnny) for developing the ANE kernel exploit.
- [@ecc521](https://x.com/ecc521) for the freed-page KASLR slide resolver.
- [forcequit](https://x.com/forcequitOS) for the RemoteCall work.
- [htrowii](https://x.com/htrowii) for ANE research that helped exploit the
  bug.
- [weezerOSINT](https://x.com/weezerOSINT) for facilitating the team effort
  and creating [Zword](https://github.com/sai2fast/zword), used for high-speed
  reverse engineering.

### Additional credits

- [libgrabkernel2](https://github.com/alfiecg24/libgrabkernel2) by
  [Alfie CG](https://github.com/alfiecg24) for exact-build kernelcache
  downloading.
- [XPF](https://github.com/opa334/XPF) by opa334.
- [darksword-kexploit-fun](https://github.com/wh1te4ever/darksword-kexploit-fun)
  by wh1te4ever.
- [Dopamine](https://github.com/opa334/Dopamine) by opa334.
- [libkrw](https://github.com/Siguza/libkrw) by Siguza.

## License

Terminus is licensed under the GNU General Public License 3.0, with exceptions to [Dopamine](https://github.com/opa334/Dopamine) and any **open-source, MIT licensed** forks derived from Dopamine.

## Removing the conformance tests

A reader pointed at a post saying Terminus is "actually very fast" with the
conformance tests removed. On iPhone12,3 / 27.0.1 that is true, and the reason
is duller than it sounds: on this row most of the suite was not testing
anything. Three separate things were going on.

### The suite was the run

`src/main.m` labels what it runs `kernel I/O conformance`, and a tap launched
it unconditionally — `krw_run_probe()` ran whenever no `--krw-proof` flag was
present, which from the Home screen is always. That is the 849 133 ms figure.
It is not a cost on top of getting kernel r/w; it *is* the thing that was
running, and the primitive it exercises was already up 125 s in.

What the suite demonstrates — a kernel read, an exact write, the lowering, a
byte-for-byte restore — is exactly what the profile's
`KRWCapabilityValidatedHWXCarriers` bit records. The bit is checked into the
table because the run happened, once, on hardware. Doing it again on every
launch proves nothing that is not already written down. So a validated row now
performs one kernel read and reports the value; `--krw-proof` still demands the
whole suite, and a row *without* the bit still runs it, because such a row has
nothing else to stand on.

The same bit is what removed the plist. `krw.m` refuses to issue any carrier on
a row that claims kernel I/O without validated carriers unless
`krw-bringup.plist` is in the app's Documents — which is why bring-up needed a
file placed by hand. Granting the bit to a row that has passed the proof is the
whole fix: it launches from a tap, with nothing on the device.

Granting it needed one real change. The carriers were built against kexts that
answer a write with a pinned post-store *refusal*, and the validated path treats
anything else as "did not reach the pinned post-store failure" (code 22). ANE
10.19.6 accepts every max load instead — 285 of 285 in the passing run — and the
store lands anyway. Validating the row without recording that would have made
it refuse its own writes. `cleanLoadIsPinnedOutcome` records the measured
disposition, so the table says what this kext actually answers rather than what
the others do.

### 109 of the 125 seconds of init built something unreachable

`EXACT_SCRATCH` forges 82 qwords of a bounded direct exact-write graph. Those
qwords have exactly one reader, and it cannot be reached: `write64Exact`
returns inside its composed branch for every profile carrying
`TransientZeroWrite`, which this row has.

The comment above the branch explains why H12 was carved out to build it
anyway — "so requested zeroes have an exact final store rather than the native
zero graph's parser residue". That reason stopped being true when requested
zeroes were routed through the read sink earlier in this work. The graph outlived
its only purpose by one change, and kept costing 109.4 s a launch.

Checked before removing: `reversibleScratchBase` uses the same `kExact*`
constants only as a compile-time layout bound, and the read context forges its
own `+0x2710/+0x2718` pair rather than reading them out of the graph.

### Half of every write was waiting for a store that cannot exist

`write64_max` averaged 1864 ms against `zero64`'s 426 ms, bimodally: 37 calls
under 1.25 s, 248 between 1.75 s and 2.25 s, nothing in between. The gap is a
queue, not a workload.

Every `max-` load blocks in `WRITE_ADMISSION_DRAIN` until the previous model's
unload completes, and that unload is scheduled `KRWUnloadDelayNS` = 1500 ms out.
The drain's own comment says it waits deliberately, to keep "the mapped-store
window the composition needs" open. On this build the composition's zero leg
stores nothing, so the window it protects contains no store.

Subtracting `max(0, 1500 − idle)` from each max load leaves a residue of mean
530 ms, median 530 — the same as `zero64`'s own load. So the max carrier's real
ANE cost is about half a second and the rest was queueing: 380 s across the run.
158 of those loads followed a transient clear inside a nonzero composed write,
which on this row is a no-op; dropping the clear drops its load and the wait the
next load inherits from it, about 277 s, without changing a stored byte. Max
never lowers, so a composed write only ever produced its exact value where the
target was already at or below it — with the clear or without it.

### Two things this leaves standing

**The clear is still needed for a *requested* zero, and the probe that finds
that out is load-bearing.** `cleanWrite`'s rollback re-issues each original
value, which for an already-raised qword is a lowering. Skipping the zero probe
does not remove that failure, it moves it from `scratch+0x2820` onto the
caller's own target, where a failed rollback returns code 75 with the caller's
qwords left raised. The probe stays.

**A requested zero is the only value the span can refuse.** *(This paragraph
first said a nonzero lowering cannot land. That was wrong, and the correction
matters, so it is recorded rather than quietly edited away.)* The max carrier
alone only raises, but `write64Exact` does not use it alone: the composed route
clears with the native zero carrier and then raises, and that clear lands and
has no address bound — the transcript runs it at the `HOST_VM_INFO64` relay and
control records, far outside scratch. The passing run brings the read envelope
from `0xfffffff050ee37e0` **down** to `0xfffffff050ee37d0` through exactly this
route, and the read that follows returns the new target's content.

So any **nonzero** value is exact at any canonical 8-aligned kernel address,
inside or outside the scratch window, verified qword by qword by `kwritebuf`.
The one gap is a **durable zero outside the span the lowering carrier admits**,
which comes back as a refusal (code 83), not a silent no-op — and is sidestepped
by storing any nonzero value instead.

Two sharp edges remain on the composed route. The target passes **transiently
through zero** between the clear and the raise, which a concurrent kernel reader
can observe; and `krw_kwrite64_exact` and `krw_kmax64` skip the read-back that
`krw_kwritebuf` performs, so they report PASS without checking. `krw_kzero64`
used to be worse — it called the native carrier directly, so on a row whose
native zero is transient it returned `KRWStatusOK` for a zero that does not
stay. It now takes the same route a requested zero takes everywhere else, so the
caller either gets a durable zero or is told it cannot have one.

**A sink lowering is not contained by `kKernelDataProofSpan`.** The read carrier
writes its whole forged sink, `[T-0xa0, T+0x10)` around the target, so a clear at
`0x2820` touches `0x2780` upward. The zero probe's guard raise lands at
`0x2788`, below the 0x40-byte reserved window, and since max never lowers nothing
puts it back. It stays inside the declared scratch window, so it is residue in
borrowable scratch rather than a write outside it — but the reserved span is not
the whole story on such a row.

### What a tap costs now

| | before | after |
|---|---|---|
| init | 125.5 s | ~16 s |
| what runs after init | 849 s conformance suite | one kernel read |
| file on the device | `krw-bringup.plist` required | none |

### One more hole, found while removing the rest

The adversarial pass over the write path caught a gap in the guard design
above. Each store through the read sink clobbers `T+0x08`, and the repair is the
*next* index's own store overwriting it — which holds only while the stored
indices are contiguous. `cleanWrite` skips a qword whose desired value already
matches, so a change at indices 0 and 2 with 1 identical leaves index 1
clobbered inside the caller's envelope, with nothing to put it back: the
trailing guard covers only `wordCount-1`.

An unchanged qword that follows a stored one is now stored anyway, writing its
own unchanged value back over the collateral. Where that cannot land — the
repair is itself a lowering, and only zero lowers here — the per-store verify
reports it rather than leaving it silent. That read-back is the only detector
this row has: `write64Exact` reports PASS as soon as the carrier is accepted,
and a max store of `0 < v < *addr` changes nothing at all.

### A correction to the restore-skip claim

The relay-restore skip added earlier removes a retry round only when every
differing slot has a zero baseline. Where the read's own value raised
`relay+0x48` or `relay+0x90` above their baselines, max cannot lower them back,
`relayRestored` still differs, and both 900 ms settles run as before. In the
passing run that was rare only by accident — 23 of the 25 reads returned
`value=0x0`. A read of real kernel text (`0xd503201f14000a2d` against baselines
`0x21cb0` and `0x10c9a`) takes the full two retry rounds and leaves the
`HOST_VM_INFO64` relay perturbed afterwards. The skip is still correct; it just
saves less than "50 rounds, all unverified" suggests on its own.

**Half of that paragraph is now refuted, and the half that survives matters.**
The baselines `0x21cb0`/`0x10c9a` above are the 45E1 run's, 25 reads. On the
40CB run the composed restore put the raised halves back exactly — read 1 took
`relay+0x48`/`+0x90` from `0xfeedfacf`/`0x0100000c` down to `0x23da7`/`0x14bac`,
reads 3 and 4 did the same from `0x494e5553`/`0x5445524d` — and the whole run
contains **zero** `RESTORE_RETRY` and **zero** `RESTORE_RETRY_RESULT` lines.
So *"max cannot lower them back"* and *"takes the full two retry rounds"* are
both wrong: the composed restore is a clear plus a max, and the clear lowers.
What is still true is *"`relayRestored` still differs"* — reads 1, 3 and 4 do
open the gate at `krw.m:4610`, then break immediately on `retryCount == 0` and
print `RESTORE_RETRY_SKIPPED`. **Read the sign of this correctly:** the restore
loop working better than this section claimed is a reason to KEEP it, not a
reason to drop it. Nothing here unblocks removing the loop.

Also corrected: `READ_SETUP RETARGET loads=` was the constant 2 per composed
write. With the dead clear skipped a composed write is one load, so the line
overstated the retarget by half on this row. It now counts what was issued.

### The liveness read panicked twice, and it was the address

Replacing the suite with a single kernel read panicked `aned` on both launches,
identically:

```
panic(cpu 4): Kernel data abort. at pc 0xfffffff04b9cfc74
  x8: 0xffff7fffffffffc0   far: 0xffff800000000000   esr: 0x96000004
  Panicked task ... pid 301: aned
```

De-slid, both panics sit at static `0xfffffff00894fc74`, two instructions into
the read carrier's context walk:

```
0xfffffff00894fc70  ldr x8, [x19, #0x2718]   ; the forged post-object link
0xfffffff00894fc74  ldr w9, [x8, #0x40]      ; level-0 translation fault
0xfffffff00894fc78  str w9, [x26, #0x48]
```

`x19` de-slides to `0xfffffff00ad69000`, which is this row's `scratchBase`
exactly — so the context was forged where it should be, and `+0x2718` held
`0xffff7fffffffffc0`. The engine computes `envelope = address - 0x40`, so the
address it was asked to read was `0xffff800000000000`.

That is `info.readableBase`. It is not a readable address: `readableBase` and
`readableSize` describe the range the primitive *accepts* — the whole canonical
kernel half, `0xffff800000000000` through `0xffffffffffffffff` — and the lower
bound of that range is not mapped. The liveness check read the descriptor
instead of a target, the engine faithfully forged a pointer 0x40 below it, and
`aned` dereferenced it in kernel context.

The read now targets `info.kernelBase`, the `com.apple.kernel` fileset entry's
`mach_header_64`, and checks the result begins `0xfeedfacf` rather than printing
whatever comes back. A liveness check that cannot fail is not one.

Two things this clears up. The engine was never at fault: init, context forging
and carrier load all worked, which is also the first end-to-end evidence that
the skipped scratch graph, the skipped transient clear and the profile-validated
store confirmation are sound on hardware. And `IsCanonicalKernelAddress` is
right to accept `0xffff800000000000` — it checks address *form*, and narrowing
it to the BootKC image would break reading heap and zalloc addresses, which is
the point of an arbitrary read.

**The hazard is inherent, and it matters for anything exposed.** The kext
dereferences the forged pointer in kernel context with no fault handling, so
*any* read of an unmapped canonical address panics the device. A harness that
takes an address from outside must bound it itself; the primitive will not.

### The clear was not dead work, and removing it broke the verify read

The write demonstration failed on the first run that exercised it:

```
264  CLEAN_WRITE PROGRESS phase=store  pointer=…963810 value=0x5445524d494e5553
266  write64_max issued  transport=accepted-unpinned elapsed_ms=894
267  bootstrap_write64 max-only  skipped_clears=27
284  KREAD RAW observed=0x0000000000000000
367  FAIL clean write failed (exact qword verification mismatch); rollback=PASS
```

The marker almost certainly landed. What failed was the read that checked it.

`prepareReadContextForTarget` writes `envelope = address - 0x40` into the forged
context through `bootstrapWrite64AtAddress`, and then assigns
`_readContextEnvelope` unconditionally. With the transient clear skipped that
write is max-only, so it cannot lower the envelope — while the engine still
believes it retargeted. `cleanWrite` snapshots ascending and then stores from
index 0, which is a descent by construction:

```
218  snapshot index 1 : envelope …37d0 -> …37d8   a raise, lands
271  verify   index 0 : envelope …37d8 -> …37d0   a lowering, does not land
277  READ_SETUP RETARGET loads=2                  the engine thinks it worked
284  kread64 target=…3810 -> observed=0           it read …3818
```

So the premise was wrong. The native zero carrier on ANE 10.19.6 does **not**
store nothing — it stores, and is then republished with parser residue. That is
exactly what `KRWCapabilityTransientZeroWrite` names, and it is why the two uses
pull apart: useless as a *final* zero, which is why a requested zero goes through
the read sink; indispensable as the *clear* in front of a monotonic max store,
which cannot lower on its own.

The evidence was already in the repo. The passing run issued the same retarget
as `bootstrap_write64 composed` — `zero64` then `write64_max` — and the read that
followed returned the right qword. A lowering retarget landed there. The
conclusion that the carrier "stores nothing" came from a requested zero not
persisting plus a static read of the kext, and neither distinguishes a dead store
from a transient one.

The clear is restored. The ~277 s it appeared to cost is the price of a write
that can lower at all.

### And the repair rule was keyed on the wrong thing

The same review found the non-contiguous fix above firing too widely. It stored
an unchanged qword whenever the *previous index was stored* — but a max store
has no collateral at all; only the sink lowering writes its whole forged sink.
On an all-raise write the rule therefore forced a store of an unchanged qword,
and that forced store is itself a lowering, so it issued a sink zero whose own
collateral landed back on the qword just verified, and still returned PASS. It
now fires only after a store that actually lowered.

Both of these were mine, and both were caught by reading the engine against its
own recorded transcript rather than by another device run.

### It reads and writes, and where the five minutes went

`text-4219` is the first run that exercises both ends:

```
Kernel read OK:  [0xfffffff032820000] = 0x100000cfeedfacf (MH_MAGIC_64)
Kernel write OK: [0xfffffff03657f810] = 0x5445524d494e5553, read back exactly
Scratch restored to 0.
== PASS ==
```

306 s in total, and the shape of it is the point:

| | ms | share |
|---|---|---|
| 11 × `kread64` | 268 498 | 88% |
| — of which relay restore | 178 537 | 66% of a read |
| — of which preflight | 38 829 | 14% |
| — of which context setup | 37 188 | 14% |
| — **of which the ANE carrier** | **12 310** | **5%** |
| init | 6 620 | 2% |

The primitive costs about a second. Everything else is the machinery that proves
it worked, and the dominant term is that the run performed **eleven** kernel
reads for what is logically two.

Three of them were duplicates and are gone. `krw_kwritebuf` already reads every
qword it stores back and compares it — that is what `CLEAN_WRITE PASS` means —
so the launch's own read-back confirmed nothing, and its pre-read only paid to
learn what a reserved, zero-at-rest span already held. The third is subtler: the
trailing guard qword is snapshotted with the span, so reserving it cost one
extra read on *every* write, including an all-raise one that issues no sink zero
and therefore produces no collateral to absorb. The caller's own buffer says
whether any qword is going to zero, and checking it is free. A fourth went with
the guard repair, which re-issued a sink zero at an address the ascending pass
had already stored.

That is 306 s down to about 200 s. What remains is not waste of the same kind:
every `max-` load still blocks in `WRITE_ADMISSION_DRAIN` for the 1500 ms unload
delay, about 9 s per read, and that delay is what keeps the composed write's
store window open — the thing whose removal broke the engine two runs ago.
Shortening it is a hardware-timing experiment, not an analysis, and it should be
run as one.


### The fourth settle, measured on hardware

Priced and removed, then run: 131,392 ms -> 125,817 ms. Of that, **4,177 ms is
attributable** to the removal, against a 3,712 ms projection; the other 1,398 ms
was KASLR converging on the first try instead of the third, which is luck and
not a change. The safety line held on every read: `skipped_zero_restores=3`
six times out of six, zero `RESTORE_RETRY` rounds in the whole run.

**The 1,688 ms it gives back showed up exactly where the model said it would.**
Removing the settle means the next kernel touch pays the cold cost instead:
read 3's control freeze went 570 -> 1,496 ms and read 5's `ZEROPROB` store went
1,190 -> 2,007 ms. Two predictions, two hits, which is the only reason to trust
the rest of the settle model.

**What the new slot-level fields proved, and what they still cannot.** Read 1's
restore put `0xde04` at `relay+0x90`; the rearmed sample holds `0xd437`. Nothing
in Terminus wrote that, so the disarm provably makes the kernel reassign over
the relay rather than leave it. The forged halves (`0xfeedfacf`/`0x0100000c`)
are gone from the rearmed sample even though `0xfeedfacf` is far above
`0x3c905`, which neither a monotonic nor a retaining relay could produce. It is
still measured with the restore loop running, so it says nothing about what
happens when that loop does not run -- the case for keeping the loop rests on
`restoreIssued` being initialised `YES` at krw.m:4499, which makes code 38
structurally unfirable, and not on this.

**`before_saved_ms` answered its own question with "leave it alone".** The fsync
barrier costs 20-41 ms and the whole preflight residual is 22-43 ms, so the
barrier is essentially all of it. Ceiling for removing it: 158 ms, or 0.12% of
the run. That is a measurement whose result is "do not bother", which is why it
was worth taking.

### Where the run actually goes, at the API level

The four `KRW_API` lines are per-call durations, and they sum to the run:

| call | ms | share |
|---|---|---|
| `INIT` | 2,732 | 2.2% |
| `kreadbuf` | 28,289 | 22.5% |
| `kwritebuf` (TERMINUS) | 38,218 | 30.4% |
| `kwritebuf` (zero) | 56,578 | 45.0% |
| | **125,817** | |

Six ANE reads carry all of it. `restore_ms` is ~11,350 on every single one --
68,158 ms, **54% of the run** -- and the restore loop is the one thing already
adjudicated unremovable. The zero write costs 18 s more than the raise because
its envelope is two qwords, not one: the read-sink lowering clobbers exactly
T+0x08, so the guard qword has to be snapshotted. That guard is already
conditional on a zero actually being written, and there is no 16-byte bulk
window to fold the two snapshots into, because capability bit 12 is clear in
`0x29ff`. **The ANE path is at its floor.**

### The guard skip, and a capability bit this row should never have claimed

Found 2026-12-28 while pricing the guard snapshot as a latency candidate. It is
not a latency result.

`cleanWriteAtAddress` reserves the qword at T+0x08 as a guard because a lowering
through the read sink clobbers exactly that address. It then repairs it --
**except** on one path. krw.m:7443:

```objc
if (unchanged && previousLowered && guardWord != 0 &&
    thisWord == guardWord && originalWords[index] == 0) {
```

`originalWords[index]` is the **pre-store snapshot**, not a post-store
re-read, so the condition reads "the guard held zero before we started". Where
it holds, the repair is skipped -- saving one store and one ~18 s verify read --
and the sink collateral is left where it landed. On iPhone12,3 / 24A446,
2026-12-28:

```
CLEAN_WRITE PROGRESS phase=guard-skipped pointer=0xfffffff03c483818 reason=guard-held-zero
KRW_API kwritebuf PASS address=0xfffffff03c483810 size=0x8 route=sealed-exact transient_zero=1 neighbors_restored=0
```

**The skip is correct.** It is the cheap half of a trade the code already
argues for in its own banner ("The dirt moves, it does not go away"). What was
wrong is that the same row advertised `KRWCapabilityNeighborPreserving`.

**What is observed and what is inferred.** Observed: the guard held zero before
the store (`kread64 PASS target=0xfffffff03c483818 value=0x0`), the sink fired
(`ZERO_VIA_SINK issued ... loaded=1`), the repair was skipped, and the API
returned PASS. Inferred: that the guard is now dirty. This run never reads
0xfffffff03c483818 again -- confirming it would cost another 18 s read, which is
a spend, not a saving. The inference rests on program order (the collateral
stores precede the sink store in the same function) and on a direct hardware
observation from the same build recorded earlier in this file,
`kread64 PASS target=0xfffffff045cdf820 value=0x000000e800000004`.

**The damage is sealed, which is why this is a contract defect and not a
corruption bug.** The code 83 gate at krw.m:2985 refuses a durable zero unless
the whole of `[T-bias, T+0x28)` lies inside the scratch window, so T+0x08 is
always inside the span this row owns. No arbitrary kernel qword is at risk
today.

**The fix, and the one that was rejected.** Failing the call instead --
`_sinkZeroIssued && !neighborsRestored` raising a code 76 -- was the obvious
move and is wrong: it turns that same run's third `kwritebuf` into a FAIL and
regresses a passing liveness proof, in order to report dirt the code 83 gate
already confines. So the bit is withdrawn from the two rows that set
`zeroViaReadSinkBias` instead, and `capabilities` for iphone12,3-24A446 goes
`0x2bff -> 0x29ff`. Nothing in the tree reads the bit (krw.h:29 is its only
other mention), so this corrects a header promise rather than a live caller.
`tests/audit_static.py` now enforces it structurally, and also proves the
two-row list is still exhaustive, so a row added later cannot acquire a sink
bias and slip past the check.

### Three latency candidates, all refused

Priced on run 4644 (125,909 ms) and each put to an adversarial refutation.

| | nominal | verdict |
|---|---|---|
| Elide the clear inside the restore loop | 705 ms | **held** -- break-even needs ~96% accuracy |
| Reuse the just-verified read (reads 3 and 4 are identical) | 16,735 ms | **refused** -- can return a wrong answer |
| Avoid the guard snapshot | 22,328 ms | **refused** -- no safe form exists |

The middle one is the instructive failure. Reads 3 and 4 really are the same
address, the same value, with no Terminus write between them, so the redundancy
is real. But krw.m:7421 short-circuits a store whose target already holds the
desired value, so a stale cache entry would make the store vanish entirely --
no kernel read, no code 74 read-back -- and `CLEAN_WRITE PASS` would print with
`changed=0`. Worse, rollback's oracle would be the cache itself, so it cannot
detect its own staleness and would print `rollback=PASS`. B1 is safe because a
monotonic max cannot lower a changed target and the read-back therefore fails
loudly; this inverts that property.

The third one corrected its own premise upward: the guard snapshot costs
22,328 ms, not 18,612, because read 5 moves the read context to the guard's
envelope and the following sink leg pays a 4-load retarget to move it back
(`loads=4 elapsed_ms=3716`, against `loads=0` where the target is unchanged).
Reversing the snapshot order does not help -- 0+4+4 and 4+4+0 are the same
eight loads.

The first is held rather than refused, and the reason is a cost asymmetry worth
recording: eliding the clear in front of the relay+0x48 / relay+0x90 restores
saves ~705 ms when the slots really were zero, but a wrong guess costs one full
retry round -- a 900 ms settle plus a composed pair, ~2,760 ms. Break-even sits
near 96% accuracy, and the slots are live monotonic counters that the restore
window itself republishes. Revisit only behind a self-watching field, the way
B2 shipped behind `skipped_zero_restores`.

### The socket carrier: derived, validated, and deliberately inert

The four `kSocketTargets` constants for `iphone12,3-24A446` are now derived:
`0xfffffff00ad62f88`, `0xfffffff007c77070`, `0xfffffff007c77078`,
`0xfffffff00ad23f78`. The derivation is in `tools/derive_socket_targets.py` and
needs no symbols and no IDA, which matters because these kernelcaches are
stripped.

**The validation is the point, not the derivation.** The two 24B156 rows shipped
with no derivation record anywhere in the repo, so nothing could say whether
they had ever been right. Running the same method against the 24B156
kernelcache -- the one whose SHA-256 `device_profiles/iphone12,8-24b156.json`
already records -- reproduces **all four of its hardcoded values exactly**, each
as the *unique* match in `__TEXT_EXEC`, and independently lands on the three
code addresses that row's own comment names. Named, not branch-guessed:
`pidHashDescriptor` is XNU `smr_hash pid_hash`; the aperture pair is the PA->VA
range table and its live count; `socketDebug` is XNU `socket_debug`, the global
guarding `SBLASTMBUFCHK(sb, __func__)`.

**A row alone must never switch it on, so it does not.**
`supportsStableSocketCarrier` is read at seven places, and a YES rewires all of
them: `krw_init` opens the carrier and then stops the ANE, after which
`kreadbuf` and `kwritebuf` answer `KRWStatusNotReady` instead of falling back.
Opening it costs about **twenty sequential ANE reads** -- the pid-hash walk and
the `proc -> task -> map -> pmap` chain are pointer chases, and there is no bulk
session to batch them into -- so roughly 300 s.

**So it is a throughput win and not a latency win, and the break-even is about
twenty operations.** It covers 97.8% of this run and would still make this run
slower, because the run issues three buffer operations and then exits. For a
long-lived server it is the whole game: pay once, then every read and write is
a syscall. That is the same trade the ANE-vs-socket discussion elsewhere
describes as "instant RW, but not stable RW". The row therefore ships behind
`krw_set_socket_carrier(1)` or `KRW_SOCKET_CARRIER=1`, default off.

**Still open before it is production.** The nine XNU struct offsets the probe
walks are still 24B156-derived and unvalidated on 24A446; the fd branch has no
end-to-end check like the pmap branch's marker read-back, only a weak
`(flags & 0x104) == 0x104`; and the irreversible max store lands right after
it. `keepCarrier:NO` probe mode still has exactly one caller, krw.m:5617,
passing `YES`.


### The socket carrier, on hardware

Run of 2026-12-28, iPhone12,3 / 24A446, carrier INSTALLED:

    SOCKET_MBUF_CARRIER ACTIVE profile=iphone12,3-24A446 socket=0xffffffdf80734040
      alias=0xfffffff0a97c8000 reads_setup=23 ane_setup_writes=1 mutex_poisoned=0
    KRW_API SOCKET_REGRESSION PASS profile=iphone12,3-24A446 read=1 write_restore=1
      repeated_reads=128 ane_per_operation=0 mutex_poisoned=0
    SOCKET_MBUF_CARRIER DEINIT PASS queue_restored=1 mutex_poisoned=0 fds_closed=2
      page_released=1 retained=0 reads=135 writes=2

**The four derived constants are right, and so are all fourteen struct offsets.**
The probe walked every one of them, the physical-alias marker read-back passed,
128 repeated socket reads ran at `ane_per_operation=0`, and the carrier tore
down clean -- queue restored, no mutex poisoning, nothing retained. No panic.

**Two independent confirmations, from opposite directions.** The device result
above, and a static comparison of all fourteen offsets across both kernelcaches:
every one `same`, every one `proven`, every one re-verified by an adversarial
refuter that re-ran the disassembly rather than trusting the quote. Zero
corrections. The strongest single piece of static evidence is
`stp xzr, xzr, [x19, #0x90]` inside soreceive's SB_EMPTY_FIXUP, present in both
builds, which pins `sb_mbtail` and `sb_lastrecord` to adjacent slots at 0x90/0x98
in one instruction -- and 0x90 is the irreversible store's target.

**The cost model was right in shape and low on magnitude.** Projected about
twenty sequential ANE reads; measured twenty-three, at a mean of 22,412 ms each
(min 20,581, max 29,779). Those reads are **515,490 of the 526,221 ms install,
or 98.0%** -- the install *is* the reads, as predicted. The projection of ~300 s
assumed ~15 s a read and was therefore 43% low; the shape of the claim held and
the constant did not.

| | ANE path | socket carrier |
|---|---|---|
| install | 2,732 ms | 526,221 ms |
| per buffer op | ~28,289 ms | **~0 ms** (syscall) |
| break-even | | **18.6 reads** |
| this run's 131 reads + 2 writes | 63.3 min | **8.8 min** |

**So the earlier judgement stands and is now measured: a throughput win, not a
latency win.** The four-call conformance proof would still be slower with the
carrier on. This run did 133 operations and was 7.2x faster. For a CTF server
the question is not close.

**What the run does NOT show.** B1 is still untested: the socket route never
calls `write64ExactAtAddress:`, so no `write64_exact PASS` line appeared and the
clear-elision has still never executed on hardware. The dry run also never
executed -- the SOCKET segment was selected, not DRY RUN -- so the mode that
exists to make a wrong offset survivable has itself not been exercised. It stays
in for the next port, where the offsets will not already be known good.

**One thing it shows better than before.** B2's safety line held across
**twenty-three** reads this time instead of six: `skipped_zero_restores=3` and
`final_unfreeze_ms=0` on every one, and zero real restore retries -- the 22
`RESTORE_RETRY` hits in the log are all `RESTORE_RETRY_SKIPPED`, which is the
gate declining to retry, not a retry.

**Residuals, neither of them an offset.** The `0x100` bit of the
`(sb_flags & 0x104) == 0x104` gate is still unidentified, so the gate's
discriminating power against a wrong `socketAddress` is weaker than the mask
suggests -- `SB_RECV` (0x4) and `SB_NOCOMPRESS` (0x1000) are proven, 0x100 is
not. And `pmap + 0x08` being the *physical* root is inferred from what the SPTM
install path consumes rather than proven by a self-labeling string; krw.m:5989
tests `(rootVA & pageMask) != (rootPA & pageMask)`, so a swap of the two fails
safe at runtime.
