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

**Still not proven on hardware:** the full restore comparison. Read is proven —
`kreadbuf` on kernel text — every raise is proven, and now the lowering is
proven too; what is left is the surgical envelope. These rows still do not carry
`KRWCapabilityValidatedHWXCarriers`.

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
