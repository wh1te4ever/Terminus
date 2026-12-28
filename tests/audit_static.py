#!/usr/bin/env python3

import hashlib
import re
import struct
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
KRW = ROOT / "sources" / "krw"
RESOURCES = ROOT / "resources"

TEMPLATES = {
    "read_template.hwx": "40105d616b233d7cc629b5ab58f213d419ae00c2840d3d5771ce337b08cb1e24",
    "read_h12_template.hwx": "d877368e572f5f2fb95f4a4597ad199b2cae84e4f7d574418e3272fc045bd20b",
    "write_max_template.hwx": "e42142a4703dc6f575eda8ce3b3044a77a4b35b51b22a731455c3585d188e280",
    "write_exact6_template.hwx": "8c176a4379c7c7ad30558ba5452c3f1f573f7b3bb430ddff48ae14a08cc8b636",
    "zero_template.hwx": "2b75edc7f48c90260ede274c2934d835d4e3f9b918fd11e82a9aca9c5af44d63",
    "zero_h12_template.hwx": "f2bd0dbb4838a10763c8ba381cbedc551528b7c7dc40f285e0e1fd6e2fad16dc",
    "zero_h18_template.hwx": "c12e9328a4a7a0c16a402ad9a9706ba77c3a480853ebaab8f4db116c8747b83d",
}


def read(path: Path) -> str:
    return path.read_text(errors="strict")


def main() -> None:
    for name, digest in TEMPLATES.items():
        assert hashlib.sha256((RESOURCES / name).read_bytes()).hexdigest() == digest

    # Every procedure block in a carrier declares BOTH its own record count,
    # at block-header+0x08, and its own byte span, as the header's tag word in
    # words.  Verified exact on all 16 blocks of the seven shipped carriers and
    # of the device's own native h12 product.  A graft that inserts a record
    # without bumping these leaves a stream neither kext checks: the only
    # count guard 10.102.4 adds over 10.19.6 is an upper bound at
    # 0xfffffff008943e5c (ldr w8,[x1,#0x48] / cmp w8,#0x100 / b.ls, rejecting
    # more than 256 procedures), confirmed absent from 10.19.6 by a byte scan
    # for 0xb9404828,0x7104011f over both ANE __TEXT_EXEC ranges.  No carrier
    # here declares more than 26, so that guard never fires and is NOT what
    # separates the builds.
    unbalanced: dict = {}
    for name in TEMPLATES:
        blob = (RESOURCES / name).read_bytes()
        rt = None
        off = 0x20
        for _ in range(struct.unpack_from("<I", blob, 0x10)[0]):
            cmd, size = struct.unpack_from("<II", blob, off)
            if cmd == 0x19:
                sect = off + 72
                for _ in range(struct.unpack_from("<I", blob, off + 64)[0]):
                    if blob[sect:sect + 16].rstrip(b"\0") == b"__runtime":
                        rt = (struct.unpack_from("<I", blob, sect + 48)[0],
                              struct.unpack_from("<Q", blob, sect + 40)[0])
                    sect += 80
            off += size
        assert rt is not None, name
        base, span = rt
        records = []
        cursor = 0
        while cursor < span:
            words = struct.unpack_from("<I", blob, base + cursor + 4)[0]
            nbytes = words * 4
            assert words and nbytes <= span - cursor, (
                "%s record at rt+0x%04x runs past the declared __runtime size"
                % (name, cursor))
            records.append((
                cursor, nbytes,
                struct.unpack_from("<I", blob, base + cursor + 8)[0],
                struct.unpack_from("<I", blob, base + cursor + 0x24)[0] if nbytes >= 0x28 else -1,
                struct.unpack_from("<I", blob, base + cursor + 0x34)[0] if nbytes >= 0x38 else -1,
            ))
            cursor += nbytes
        # The walk must consume the section EXACTLY.  Stopping early is the
        # hole a length-preserving graft slips through: splice a record in and
        # trim the tail, and the record count still matches while the stream
        # now ends mid-record.
        assert cursor == span, (
            "%s __runtime walk ended at rt+0x%04x but the section declares 0x%x"
            % (name, cursor, span))
        heads = [i for i, r in enumerate(records) if r[3] == 1 and r[4] == 1]
        assert heads, name
        for n, i in enumerate(heads):
            nxt = heads[n + 1] if n + 1 < len(heads) else len(records)
            actual = nxt - i - 1
            assert records[i][2] == actual, (
                "%s block at rt+0x%04x declares 0x%x records but holds 0x%x"
                % (name, records[i][0], records[i][2], actual))
            end = records[nxt][0] if nxt < len(records) else span
            tag = struct.unpack_from("<I", blob, base + records[i][0])[0]
            assert tag * 4 == end - records[i][0], (
                "%s block at rt+0x%04x declares 0x%x bytes but spans 0x%x"
                % (name, records[i][0], tag * 4, end - records[i][0]))
            # A block's records strictly alternate node, operand, node,
            # operand, ... and close with one extra operand, so a block that
            # holds N node-class records holds N+1 operand-class ones and
            # declares 2N+1 in total.  An operand is recognised by packed key
            # 0x403, which carries its partner node's address.  A node with no
            # operand behind it leaves a NULL in the node array the kernel
            # walks, and 10.19.6 dereferences that entry at +0x68 without a
            # NULL check -- the iPhone12,3/24A446 panic at
            # 0xfffffff008951044, far 0x68.  write_max_template and
            # write_exact6_template violate this: their standalone value
            # record (keys 0x674/0x675/0x676/0x677/0x66c) occupies a node slot
            # with no partner.  They are listed below rather than fixed here,
            # so that a NEW carrier cannot be shipped with the same defect
            # unnoticed.
            # An empty container head wraps the procedures that follow and
            # holds no graph of its own, so the balance does not apply to it.
            nodes = operands = 0
            for cursor_r, nbytes_r, _, _, _ in records[i + 1:nxt]:
                keyed = False
                for w in range(0, nbytes_r, 4):
                    word = struct.unpack_from("<I", blob, base + cursor_r + w)[0]
                    if word & 0xFFFF == 0x403:
                        keyed = True
                        break
                if keyed:
                    operands += 1
                else:
                    nodes += 1
            if actual and operands != nodes + 1:
                unbalanced.setdefault(name, []).append(
                    (records[i][0], nodes, operands))

    # Exactly the two carriers the ANE compiler emitted for target h16g are
    # unbalanced, and only in their procedure blocks.  Every body that is KNOWN
    # to load -- zero_h12, read_h12, zero_h18's procedure blocks and the
    # device's own compiler product -- carries one more 0x403-keyed record than
    # unkeyed one; write_max and write_exact6 carry exactly as many of each.
    #
    # This is a structural FINGERPRINT, not a proven cause.  It separates the
    # h16g write carriers from every body observed to load, which is why a new
    # entry here is worth a human look, but the kernel mechanism behind the
    # 10.19.6 panic is not settled: see the note on the A13-on-24A446 rows in
    # target_profile.m.  In particular, do not read "unbalanced" as "will
    # NULL-deref" -- the records a block's last record points AT are not
    # counted here, and in write_max that last record is a root list carrying
    # eleven 0x403 pointers, one of which is the value record itself.
    assert set(unbalanced) == {
        "write_max_template.hwx",
        "write_exact6_template.hwx",
    }, "node/operand balance changed: %r" % (
        {k: v for k, v in sorted(unbalanced.items())},)

    profiles = read(KRW / "target_profile.m")
    for machine, build in (
        ("iPad16,1", "24B156"),
        ("iPhone12,1", "24B156"),
        ("iPhone12,3", "24B156"),
        ("iPhone12,3", "24A446"),
        ("iPhone12,8", "24B156"),
        ("iPhone12,8", "24A446"),
        ("iPhone19,2", "24A446"),
        ("iPhone19,4", "24A94425"),
        ("iPhone19,4", "24C65"),
    ):
        assert f'"{machine}"' in profiles
        assert f'"{build}"' in profiles
        # The pair, not just the two strings: an identifier is always the
        # lower-cased machine joined to its build.
        assert f'"{machine.lower()}-{build}"' in profiles

    # Model admission is keyed per device and build, and a row that is in the
    # runtime table but missing from the clone-transport list takes the direct
    # precompiled route, where the carrier is rejected at program create with
    # the same error as the pinned post-store rejection. Every A13 row needs
    # the clone route, so the two lists have to agree.
    transport = read(KRW / "transport.m")
    def body(name):
        after = transport.split(name + "(void) {", 1)[1]
        return after.split("\n}", 1)[0]

    clone = body("KRWNeedsH12CloneTransport")
    for machine, build in (
        ("iPhone12,1", "24B156"),
        ("iPhone12,3", "24A446"),
        ("iPhone12,3", "24B156"),
        ("iPhone12,8", "24A446"),
        ("iPhone12,8", "24B156"),
    ):
        assert f'{{"{machine}", "{build}"}}' in clone, (machine, build)
    # 24A446's ANE compiler ships the older MPS dialect, so both A13 rows on
    # that build pin the legacy version.
    dialect = body("KRWNeedsLegacyMPSDialectVersion")
    assert '{"iPhone12,3", "24A446"}' in dialect
    assert '{"iPhone12,8", "24A446"}' in dialect

    # A row that claims kernel I/O must carry the validated-carriers bit, or
    # krw_init refuses it before any carrier reaches the ANE. iphone12,3-24A446
    # is deliberately without it: its inherited carriers panicked the kernel on
    # 2026-12-26. iphone19,4-24C65 is the patched build and has no carriers.
    rows = profiles.split('        .identifier = "')[1:]
    ungated = set()
    for row in rows:
        ident = row.split('"')[0]
        caps = row.split(".staticKernelBase")[0]
        if "KRWCapabilityValidatedHWXCarriers" not in caps:
            ungated.add(ident)
    # iphone12,3-24A446 EARNED its carriers on hardware on 2026-12-27:
    # `KRW PROOF PASS total_ms=849133`. Until the bit was granted the row
    # refused to issue any carrier without krw-bringup.plist in the app's
    # Documents (krw.m:1540), which is why it now runs from a tap.
    assert ungated == {"iphone19,4-24C65"}, ungated
    profile_header = read(KRW / "target_profile.h")
    assert "uint32_t cleanLoadIsPinnedOutcome;" in profile_header
    assert profile_header.count("cleanLoadIsPinnedOutcome") == 1, (
        "declare the field exactly once")
    assert "pinned post-store refusal" in profile_header, (
        "the field must say what disposition it overrides")
    # A validated row whose kext ACCEPTS the carrier must not refuse its own
    # writes: without the recorded disposition every max load on ANE 10.19.6
    # falls through to code 22, "did not reach the pinned post-store failure".
    for ident in ("iphone12,3-24A446", "iphone12,8-24A446"):
        row = profiles.split('.identifier = "%s"' % ident, 1)[1].split(
            ".identifier =", 1)[0]
        assert ".cleanLoadIsPinnedOutcome = 1," in row, ident
        assert "285 of 285" in row, (
            "%s must keep the measurement behind the claim" % ident)
    engine_src = read(KRW / "krw.m")
    assert ("if (cleanLoad && _profile->cleanLoadIsPinnedOutcome != 0) {"
            in engine_src)
    assert "CLEAN LOAD IS THIS ROW'S PINNED OUTCOME" in engine_src
    # The bit is the confirmation, so nothing downstream may see the row as
    # unconfirmed -- krw.m:2697's failure branch cites a real NULL-deref panic.
    assert "} else if (writeCapable && !_writeStoreConfirmed) {" in engine_src
    assert "WRITE VERIFY verdict=PROFILE-VALIDATED" in engine_src
    # The conformance suite is not re-earned on every launch.
    app = read(ROOT / "src" / "main.m")
    assert ("if (stableSocket || (!proofDuringInit && !rowValidated)) {" in app)
    assert "A ROW WITH VALIDATED CARRIERS DOES NOT RE-EARN ITS PROOF" in app
    # readableBase is the ACCEPTED-address range's lower bound, not a readable
    # address: reading it panicked aned twice on 2026-12-27 with a level-0
    # translation fault at 0xfffffff00894fc74 (ldr w9,[x8,#0x40] where
    # x8 = *(context+0x2718) = 0xffff800000000000 - 0x40).
    assert "krw_kreadbuf(info.kernelBase" in app, (
        "a validated launch must still end on an observed kernel value")
    assert "krw_kreadbuf(info.readableBase" not in app, (
        "readableBase is a range descriptor; reading it panics the kernel")
    assert "0xfeedfacfu" in app, (
        "the liveness read must check the header, not just print a qword")
    assert "READ THE KERNEL MACH-O HEADER, NOT info.readableBase" in app
    # A launch that only reads says nothing about the write primitive, and the
    # 2026-12-27 fast-path run did exactly that: 0 kwritebuf, 0 CLEAN_WRITE.
    assert "krw_kwritebuf(slot, &marker, sizeof(marker))" in app, (
        "a launch must exercise the write primitive, not only the read")
    assert "AND A WRITE, because a launch that only reads" in app
    assert "info.reversibleScratchBase" in app, (
        "write into the span the engine reserves for it, nowhere else")
    # kwritebuf already reads every qword it stores back and compares it, so a
    # second read in the app confirmed nothing and cost another ~21 s.
    assert "NO SEPARATE READ-BACK, AND NO PRE-READ" in app
    assert "verified by read-back" in app
    assert "krw_kreadbuf(slot," not in app, (
        "kwritebuf's own per-qword verify is the confirmation")
    assert '0x5445524d494e5553ULL' in app
    # Clearing first is what makes a max store exact.
    assert "clearing first guarantees that" in app
    assert "Scratch restored to" in app, "the borrowed span must be given back"
    assert "readableBase itself is NOT mapped" in read(KRW / "krw.h"), (
        "the warning belongs where the next caller reads the field")
    engine_init = read(KRW / "krw.m")
    assert "KRWCapabilityValidatedHWXCarriers) == 0 &&" in engine_init
    assert "refusing to issue them" in engine_init

    # Bring-up is opt-in from a file the operator places on the device, and
    # nothing else may open the carrier gate. Pin both halves: the gate still
    # consults the plan, and the shipped plan file only carries the switch, so
    # copying it in cannot pre-seed a bound and skip the search.
    assert "![self loadBringUpPlan]" in engine_init
    assert "krw-bringup.plist" in engine_init
    bringup = read(ROOT / "tools" / "krw-bringup.plist")
    assert "<key>enabled</key>" in bringup
    # The shipped plan does not ask for the plane sweep: that axis is not
    # established, and two of its slots are ones the read carrier's own check
    # refuses to let reach a device.
    assert "<key>mode</key>" not in bringup
    # What the shipped plan asks for beyond the switch is deliberately open:
    # "harvest" collects the on-device compiler's products and stops before the
    # carrier, while the switch alone runs whatever the row's plane pair
    # implies -- the benign loadability probe where that pair is unpinned, the
    # real carrier where it is pinned.  Both are legitimate, so pin only that
    # the file carries the switch and at most one other knob, and that the knob
    # is one of those two.
    keys = re.findall(r"<key>([^<]+)</key>", bringup)
    assert keys and keys[0] == "enabled", keys
    assert len(keys) <= 2, keys
    assert set(keys) <= {"enabled", "harvest", "probeWritePlanes",
                         "verifyWrites"}, keys
    for key in ("cursor", "trial", "low", "high", "total", "outcome",
                "plane_index", "plane_low", "plane_high"):
        assert f"<key>{key}</key>" not in bringup, key
    plan = engine_init.split("- (BOOL)loadBringUpPlan {", 1)[1].split("\n}", 1)[0]
    assert 'if (![plan[@"enabled"] boolValue]) return NO;' in plan
    # A plan left by another row must not bound this row's search.
    assert '[plan[@"profile"] isEqual:profile]' in plan
    # The cursor is written before the field it names is issued, or a panic
    # would leave a record of a field that had already returned.
    builder = engine_init.split("- (BOOL)prepareExactWriteScratchFromIndex:")[-1]
    cursor_store = builder.index("cursor:@(i)")
    first_write = builder.index("bootstrapWrite64AtAddress:")
    assert cursor_store < first_write, "cursor must be stored before the write"
    # A converged plan issues nothing and keeps the record that identified the
    # field, so re-launching cannot overwrite the verdict or panic again.
    converged = builder.split("if (_bringUpActive && _bringUpConverged) {", 1)[1]
    converged = converged.split("if (_bringUpActive) {", 1)[0]
    assert "BRINGUP VERDICT" in converged
    assert "code:94" in converged
    assert "storeBringUpTrial" not in converged
    # The write plane pair is NOT a knob: in both kexts the plane is read from
    # the in-memory map record at +0x84, shifted left 2 and used as an
    # unchecked index into a 21-entry stack array, with no magnitude check in
    # either build, so no sweep over plane values can distinguish anything.
    assert "kBringUpWritePlaneCandidates" not in engine_init
    assert "Write32(model, lowPlaneOffset, issuedLowPlane);" in engine_init
    assert "Write32(model, highPlaneOffset, issuedHighPlane);" in engine_init
    # The loadability probe must stay incapable of writing kernel memory and
    # incapable of reporting success.  It may only substitute the READ sink
    # planes, which are in range for the plane table on every row that has
    # them, and it must leave write64MaxAtAddress through a failure.
    # The probe is the DEFAULT for a row with no pinned plane pair, and is off
    # for every row that has one, so a working row cannot be downgraded to a
    # probe by accident and an unpinned row cannot panic by default.
    assert ('NSNumber *probeKey = plan[@"probeWritePlanes"];' in engine_init)
    assert ("""    _bringUpProbePlanes = probeKey != nil ? probeKey.boolValue :
        (_profile->writeLowPlane == 0 || _profile->writeHighPlane == 0);"""
            in engine_init)
    assert ("const uint32_t probeLowPlane = _profile->readSinkLowPlane;"
            in engine_init)
    assert ("const uint32_t probeHighPlane = _profile->readSinkHighPlane;"
            in engine_init)
    assert ("_bringUpProbePlanes && probeLowPlane != 0 && probeHighPlane != 0"
            in engine_init)
    assert ("planeProbe ? probeLowPlane : _profile->writeLowPlane"
            in engine_init)
    assert ("planeProbe ? probeHighPlane : _profile->writeHighPlane"
            in engine_init)
    # Every exit from the probe is a failure; none falls through to "return YES".
    probe_tail = engine_init.split("const BOOL planeProbe")[1]
    probe_tail = probe_tail.split("- (BOOL)bootstrapWrite64AtAddress")[0]
    assert probe_tail.count("if (planeProbe)") == 3, probe_tail.count(
        "if (planeProbe)")
    assert probe_tail.count("code:96 error:error]") == 2
    # ...and the sentinel still blocks an unpinned row whenever it is NOT a probe.
    sentinel = (
        "    if (!planeProbe &&\n"
        "        (_profile->writeLowPlane == 0 || "
        "_profile->writeHighPlane == 0)) {\n"
    )
    assert sentinel in engine_init, "plane-0 sentinel no longer gates "\
        "the non-probe path"
    # The field offsets are per row, because a row whose carrier is not the
    # stock three-procedure write_max_template holds the same fields at a
    # different base. Zero keeps write_max_template's offsets, so a row built
    # against that carrier sets none of them.
    for field, fallback in (
        ("writeLowPlaneOffset", "0x6600"),
        ("writeAddressLowOffset", "0x6638"),
        ("writeHighPlaneOffset", "0x6734"),
        ("writeAddressHighOffset", "0x676c"),
        ("writeGuardOffset", "0x512c"),
        ("writeClearOffset", "0x5158"),
    ):
        assert "_profile->%s : %s;" % (field, fallback) in engine_init, field
    assert ("_profile->writeValueLowOffset : kMaxWriteValueLowOffsets[0];"
            in engine_init)
    # The clone route must keep the compiler's own h12 output: it is the only
    # native h12 body on the device, and a native h12 write carrier is what the
    # panic at 0xfffffff008951044 ultimately needs. Copying a file loads nothing.
    assert "CLONE_KEEP" in transport
    keep_block = transport.split('isEqualToString:@"hwx"', 1)[1].split("\n        }", 1)[0]
    assert "copyItemAtPath" in keep_block
    assert "loadModelData" not in keep_block, "harvesting must not load a carrier"
    assert "clone-products" in transport
    # ANECompilerService writes OutputFileName/OutputFilePath into the compiler
    # request itself and never reads them from compiler_options.plist, so the
    # only way for this app to name the output directory is to call the
    # compiler in process. The daemon's own clone cache is sandbox-denied.
    assert "KRWANECCompile" in transport
    assert 'dlsym(RTLD_DEFAULT, "ANECCompile")' in transport
    direct = transport.split("DIRECT_COMPILE", 1)[0].rsplit(
        "NSString *outputDirectory", 1)[-1]
    assert "NSDocumentDirectory" in transport.split(
        "NSString *outputDirectory", 1)[1][:400], (
        "the product must land in Documents, which the app can read")
    assert '@"OutputFileName": @"model.hwx"' in transport, (
        "both h12 carriers record -o .../model.hwx; .tmp is the service's own "
        "two-phase rename")
    options = transport.split("NSDictionary *directOptions = @{", 1)[1].split(
        "};", 1)[0]
    assert "BSSLimit" not in options, (
        "both h12 carriers record --bss-limit=-1, i.e. unset")
    assert '@"TargetArchitecture": @"h12"' in options
    # Compiling must not load anything: that is what keeps this unable to panic.
    compile_block = transport.split("NSString *outputDirectory", 1)[1].split(
        "SEL modelSelector", 1)[0]
    assert "loadModelData" not in compile_block
    assert "modelAtURL" not in compile_block
    assert "DIRECT_PRODUCT" in compile_block
    # And its findings must reach the probe log, not only the load journal.
    assert compile_block.count("recordCloneProductSummary") == 2
    assert "KRWFullSync(producedFD)" in compile_block
    assert "CC_SHA256" in compile_block, (
        "a product pulled off the device must be checkable against what the "
        "device produced")
    assert "sha256=%@" in transport
    # The old verdict claimed the compiler left no h12 body. The in-process
    # compile produces one, so that line must not fire when it did.
    assert "native++" in engine_init
    assert 'hasPrefix:@"DIRECT_PRODUCT"' in engine_init
    assert "the compiler left no h12 body" not in engine_init, (
        "stale verdict: the device's own compiler does produce an h12 body now")
    assert "native=%lu" in engine_init
    # The plane index picks which of the PlanarMap parser's saved callee-saved
    # registers the target address overwrites; the parser's epilogue restores it
    # into the consumer, which uses it as the store base. ANE 10.19.6 stores
    # through x24 (plane 93), 10.102.4 through x25 (plane 91). A 24A446 row must
    # therefore never carry the 24B156 pair -- that is how both A13 rows were
    # wrong, cloned from their 24B156 siblings.
    rows = re.findall(
        r'\.identifier = "([^"]+)".*?\.writeLowPlane = (\d+),\s*'
        r'\.writeHighPlane = (\d+),', profiles, re.S)
    assert len(rows) >= 8, rows
    for ident, lo, hi in rows:
        if lo == "0":
            continue
        legacy = "24B156" in ident
        if legacy:
            assert (lo, hi) == ("91", "92"), (
                "%s is a 10.102.4 row and must store through x25" % ident)
        else:
            assert (lo, hi) == ("93", "94"), (
                "%s is a 10.19.6-generation row and must store through x24, "
                "not the 24B156 pair" % ident)
    # and the zero path's +0x80 bias is the self-check that fixes the model:
    # plane 105 lands on saved x29, consumed by stur xzr,[x29,#-0x80].
    assert "__builtin_add_overflow(address, 0x80ULL" in engine_init
    zero_body = engine_init.split("- (BOOL)zero64AtAddress:")[-1]
    assert "0x80ULL" in zero_body.split("\n}", 1)[0], (
        "the 0x80 bias belongs to the zero path, which stores via x29")
    # The A13-on-24A446 rows take plane 93/94, not the 91/92 they were first
    # given.  The pair picks which saved register of the parser frame the
    # out-of-bounds plane id lands on, and the two kexts restore their max-store
    # pointer from different registers -- 10.102.4 stores through x25
    # (0xfffffff008943a68), 10.19.6 through x24 (0xfffffff00895253c) -- so
    # 91 -> F+0x18 = saved x25 is right for 24B156 and wrong here, while
    # 93 -> F+0x20 = saved x24 is right here.  Keep both addresses in the row so
    # the derivation cannot be lost, and keep the pair from drifting back.
    for ident in ("iphone12,3-24A446", "iphone12,8-24A446"):
        row = profiles.split('.identifier = "%s"' % ident, 1)[1].split(
            ".identifier =", 1)[0]
        assert ".writeLowPlane = 93," in row and ".writeHighPlane = 94," in row, (
            "%s must aim the plane pair at saved x24, which is the register "
            "ANE 10.19.6's max store reads" % ident)
        for addr in ("0xfffffff00895253c", "0xfffffff008943a68"):
            assert addr in row, (
                "%s must record %s, half of the register derivation"
                % (ident, addr))
        # And it must record that the body itself was cleared on hardware,
        # because that is what retired the earlier no-write sentinel.
        assert "Num root nodes 13" in row, (
            "%s must record the device probe that cleared the carrier body"
            % ident)
        # And it must wire the forged read context's post-object link. ANE
        # 10.19.6 dereferences +0x2710 and 10.102.4 does not have the field:
        # 42 loads of +0x2710 in 24A446's ANE __TEXT_EXEC against ZERO in
        # 24B156's. A row derived from the 24B156 layout inherits 0 here and
        # the kext walks a NULL -- the 2026-12-27 panic at 0xfffffff00894fc2c,
        # reached only after WRITE VERIFY said STORES and both EXACT_SCRATCH
        # and READ_SETUP reached READY.
        assert ".readPostObjectLinkOffset = 0x2710," in row, (
            "%s is a 24A-era row and must carry the post-object link" % ident)
        assert "0x2710" in row and "0xfffffff00894fc2c" in row, (
            "%s must record the panic the link exists to prevent" % ident)
    # The field really is build-keyed, not device-keyed: it is set on every
    # 24A-era row in the table and on none of the others.
    for ident in ("iphone12,1-24B156", "iphone12,3-24B156",
                  "iphone12,8-24B156", "ipad16,1-24B156",
                  "iphone19,4-24C65"):
        row = profiles.split('.identifier = "%s"' % ident, 1)[1].split(
            ".identifier =", 1)[0]
        assert ".readPostObjectLinkOffset = 0," in row, (
            "%s is not a 24A-era row; its ANE kext has no +0x2710 field"
            % ident)
    for ident in ("iphone19,2-24A446", "iphone19,4-24A94425"):
        row = profiles.split('.identifier = "%s"' % ident, 1)[1].split(
            ".identifier =", 1)[0]
        assert ".readPostObjectLinkOffset = 0x2710," in row, ident
    # The READ sink pair is per-kext for the same reason the write plane pair
    # is: it picks which saved register of the consumer's frame the
    # out-of-bounds plane id overwrites, and the two kexts store the returned
    # halves through different registers --
    #     10.102.4 / 24B156  str w9,[x27,#0x48]  0xfffffff0089414dc
    #     10.19.6  / 24A446  str w9,[x26,#0x48]  0xfffffff00894fc78
    # -- out of thirteen paired +0x48/+0x90 result stores that are otherwise
    # register-identical in both. Both consumer prologues put saved x27 at
    # frame+0x198 and saved x26 at frame+0x1a0, two plane ids apart, so
    # 235 -> x27 and 237 -> x26; saved x19 at frame+0x1d8 is plane 251, the
    # value readContextLowPlane has always had, which checks the arithmetic
    # against a known-good pair. With 235/236 the carrier took the pinned
    # post-store refusal and left the relay untouched.
    for ident in ("iphone12,3-24A446", "iphone12,8-24A446"):
        row = profiles.split('.identifier = "%s"' % ident, 1)[1].split(
            ".identifier =", 1)[0]
        assert ".readSinkLowPlane = 237," in row, (
            "%s must aim the read sink at saved x26" % ident)
        assert ".readSinkHighPlane = 238," in row, ident
        for addr in ("0xfffffff00894fc78", "0xfffffff0089414dc"):
            assert addr in row, (
                "%s must record %s, half of the sink derivation" % (ident, addr))
        # The claim that put 235/236 here must not come back.
        assert "same legacy pair as iPhone12,1" not in row, (
            "%s is not interchangeable with a 24B156 row" % ident)
    for ident in ("iphone12,1-24B156", "iphone12,3-24B156",
                  "iphone12,8-24B156"):
        row = profiles.split('.identifier = "%s"' % ident, 1)[1].split(
            ".identifier =", 1)[0]
        assert ".readSinkLowPlane = 235," in row, (
            "%s is a 10.102.4 row and must store through saved x27" % ident)
    # Retargeting is only possible because the body's own quartet, not the
    # profile's, identifies read_h12_template.hwx. The layout resolver finds
    # the four maps BY their baked plane values, so resolving against the
    # profile made the body unretargetable; the patcher rewrites map+0x64 from
    # the profile afterwards.
    assert ("static const uint32_t "
            "kH12NativeReadTemplatePlanes[KRWHWXNativeReadMapCount] = {\n"
            "    235, 251, 236, 252,\n};") in engine_init
    assert "const uint32_t *expectedPlanes = kH12NativeReadTemplatePlanes;" in (
        engine_init)
    assert ("_readTemplate, kH12NativeReadTemplatePlanes,") in engine_init
    assert "_profile->readSinkLowPlane, 251," not in engine_init, (
        "the body must not be located by the profile's sink pair")
    # A BUILD WHOSE NATIVE ZERO CARRIER DOES NOT STORE clears through the read
    # carrier's own `str xzr,[sink,#0xa0]` -- already one of the six qwords that
    # carrier is known to touch -- by biasing the forged sink down. The plane
    # pair is the one already proven on hardware; no new plane, register or
    # template is involved. Repairing the native carrier is not possible from an
    # HWX: plane 105/106 lands on the parser's saved x29 in BOTH kexts (the
    # out-of-bounds `str w16,[x1]`, `x1 = parser_sp + 0xfc + plane*4`, and the
    # parser prologue are byte-identical), and all seven `stur xzr,[xN,#-0x80]`
    # in each pair 1:1 through x29. What differs is that 10.102.4 gates that
    # store with an extra `and w11,w11,w12` carrying a per-kind override, so it
    # is reached for kind-1 records regardless of the gate byte. The max store
    # sits outside that loop, which is why every raise works here and every
    # lowering fails.
    assert "uint32_t zeroViaReadSinkBias;" in read(
        KRW / "target_profile.h")
    for ident in ("iphone12,3-24A446", "iphone12,8-24A446"):
        row = profiles.split('.identifier = "%s"' % ident, 1)[1].split(
            ".identifier =", 1)[0]
        assert ".zeroViaReadSinkBias = 0xa0," in row, ident
        assert "DOES NOT STORE ON ANE 10.19.6" in row, (
            "%s must say why the native carrier is bypassed" % ident)
        # A READ-SINK ROW CANNOT PROMISE NEIGHBOUR PRESERVATION.  Withdrawn
        # 2026-12-28.  Its requested zero is `str xzr,[x26,#0xa0]`, and the
        # same function's `str w0,[x26,#0xa8]` / `str w9,[x26,#0xac]` land on
        # T+0x08.  cleanWriteAtAddress reserves that qword and repairs it --
        # except where the guard held zero BEFORE the store, which the skip at
        # krw.m:7443 takes on purpose to save a store and an 18 s verify read.
        # There the collateral stays and the neighbour is not preserved; the
        # engine reports neighbors_restored=0 while the bit claimed otherwise.
        # Failing the call instead was rejected: it regresses a passing proof
        # to report dirt the code 83 gate already confines to this row's own
        # scratch window.
        assert "KRWCapabilityNeighborPreserving |" not in row, (
            "%s sets zeroViaReadSinkBias and must not advertise "
            "KRWCapabilityNeighborPreserving -- its zero displaces T+0x08 and "
            "the guard-skip path does not repair it" % ident)
        assert "KRWCapabilityNeighborPreserving IS NOT ADVERTISED HERE." in row, (
            "%s must record WHY the bit is absent, or the next port will "
            "copy it back in" % ident)
        assert "THE SKIP IS CORRECT; THE ADVERTISEMENT WAS NOT." in row, ident
    for ident in ("iphone12,1-24B156", "iphone12,3-24B156", "iphone12,8-24B156",
                  "ipad16,1-24B156", "iphone19,4-24C65"):
        row = profiles.split('.identifier = "%s"' % ident, 1)[1].split(
            ".identifier =", 1)[0]
        assert ".zeroViaReadSinkBias" not in row, (
            "%s has a working native zero carrier and must keep it" % ident)
    # The two-row list above is hardcoded, so prove it is still exhaustive:
    # any NEW row with a sink bias must be added to it, not silently skipped.
    sink_rows = [m.group(1) for m in re.finditer(
        r'\.identifier\s*=\s*"([^"]+)"((?:(?!\.identifier\s*=).)*)', profiles,
        re.S) if re.search(r'\.zeroViaReadSinkBias\s*=\s*(?!0\s*[,;])', m.group(2))]
    assert sink_rows == ["iphone12,3-24A446", "iphone12,8-24A446"], (
        "the read-sink row set changed to %r -- extend the loop above (and "
        "decide the NeighborPreserving question for the new row) rather than "
        "editing this list" % (sink_rows,))
    assert profiles.count("KRWCapabilityNeighborPreserving |") == 6
    assert ("forgedReadSink = _zeroViaSinkTarget - _profile->zeroViaReadSinkBias;"
            ) in engine_init
    assert "ZERO_VIA_SINK issued target=%@ sink=%@ bias=0x%x" in engine_init
    # The guard that is NOT ours is satisfied by a RAISE, never by a lowering.
    assert ("write64MaxAtAddress:address - bias + 0x08\n"
            "                             value:kZeroProbeMagic") in engine_init
    # IT IS NOT A DROP-IN FOR zero64AtAddress. A transient clear routed here
    # recurses (the read path forges its context with ordinary writes) and aims
    # the collateral wherever the clear points -- a device run on 2026-12-27 put
    # it on the HOST_VM_INFO64 control record and the next prime returned
    # count=0. Exactly one call site, the requested zero.
    assert engine_init.count("- (BOOL)zero64ViaReadSinkAtAddress:") == 1
    assert engine_init.count("[self zero64ViaReadSinkAtAddress:") == 2, (
        "expected the requested-zero call site and the probe -- nothing else "
        "may call the lowering carrier")
    assert ("if (value == 0 && _profile->zeroViaReadSinkBias != 0) {\n"
            "            // The ONLY call site of the lowering carrier") in engine_init
    assert "zeroViaReadSinkBias" not in engine_init.split(
        "- (BOOL)zero64AtAddress:(uint64_t)address\n             loadResult:", 1)[1].split(
        "\n- (", 1)[0], (
        "zero64AtAddress is the transient clear and must stay on the native carrier")
    # ...and it refuses anything whose collateral is not ours.
    assert "spanEnd > base + _profile->scratchSize" in engine_init
    assert "is not inside the scratch " in engine_init
    assert "__builtin_add_overflow(address, 0x28ULL, &spanEnd)" in engine_init
    # A COMPOSED WRITE OF ZERO IS A NO-OP HERE, so restoring a relay slot that
    # held zero cannot move it and neither can retrying. One device run spent 50
    # RESTORE_RETRY rounds on +0xa0/+0xa8/+0xc0 and every one reported
    # verified=0. What actually restores the relay is the control rearm, which
    # is the read's own restore_mode=refresh-verified.
    assert "const BOOL zeroRestoreIsNoop = _profile->zeroViaReadSinkBias != 0;" in engine_init
    assert "A COMPOSED WRITE OF ZERO DOES NOT DURABLY RESTORE A ZERO" in engine_init
    # The same flag must not be read as "the clear never lands" -- it does, and
    # a max store cannot lower without it.
    assert "which DOES land and is required" in engine_init
    # A requested zero must never reach the native carrier on a row whose
    # native zero is transient: it returned KRWStatusOK for a zero that does
    # not stay. A refusal is the honest answer there.
    api = read(KRW / "krw_api.m")
    assert "bulkRoute ? 1 : (int)gContext.lastWriteRestoredNeighbors," in api
    assert ("@property(nonatomic, readonly) BOOL lastWriteRestoredNeighbors;"
            in read(KRW / "krw_internal.h"))
    assert "if (gContext.zeroNeedsExactRoute) {" in api
    assert "CANNOT DELIVER A LASTING ZERO" in api
    assert "@property(nonatomic, readonly) BOOL zeroNeedsExactRoute;" in read(
        KRW / "krw_internal.h")

    # Timing. A read batches its durable transcript instead of fsyncing every
    # line, a requested zero does not freeze a cache it cannot observe, and the
    # fourth settle is reported rather than silent.
    assert "- (BOOL)bootstrapRead64Unbatched:" in engine_src
    assert "const BOOL batchThisRead = !_bootstrapBufferedLogging &&" in engine_src
    assert "if (!_readPrimeOnly && _zeroViaSinkTarget == 0) {" in engine_src
    assert "final_unfreeze_ms=%llu" in engine_src
    assert "finalUnfreezeMs = 0;" in engine_src
    assert "usleep(900 * 1000);\n            }" not in engine_src
    assert "PRICED, THEN REMOVED." in engine_src
    assert "Revert on skipped_zero_restores=0." in engine_src
    assert "rearmed_low=0x%08x rearmed_high=0x%08x " in engine_src
    assert "forged_low=0x%08x forged_high=0x%08x" in engine_src
    assert "WHAT THEY DO NOT PROVE." in engine_src
    assert "before_saved_ms=%llu profiled_sink=1" in engine_src
    assert "uint64_t beforeSavedMs = ElapsedMilliseconds(beforeSaveStart);" in engine_src
    assert '(h12NativeReadCarrier ? @"refresh-verified" : @"exact"),' in engine_src
    assert '_readPrimeOnly ? @"natural-refresh" : @"exact",' not in engine_src
    # B1: the clear may only be elided where the caller PROVED the zero, and
    # the read-back that catches a stale proof must stay.
    assert "(value != UINT64_MAX) && !(knownCurrentValid && knownCurrent == 0);" in engine_src
    assert "knownCurrent:originalWords[index]" in engine_src
    assert "knownCurrentValid:YES" in engine_src
    assert "knownCurrent:0 knownCurrentValid:NO error:error]" in engine_src
    assert "DO NOT EXTEND THIS TO THE RETARGET." in engine_src
    # B1 has to SAY it fired, not leave it to an absent zero64 line.
    assert "clear_elided=%d known_current_valid=%d" in engine_src
    assert ("!(value == 0 && _profile->zeroViaReadSinkBias != 0) &&\n"
            "            (value != UINT64_MAX) && knownCurrentValid && "
            "knownCurrent == 0;") in engine_src, (
        "clear_elided must exclude the requested-zero sink branch, which is "
        "taken before transientTargetZero is consulted and elides nothing"
    )
    assert "A stale snapshot fails SAFE" in engine_src
    assert "code:74 userInfo:@{NSLocalizedDescriptionKey:" in engine_src, (
        "the read-back that makes a stale zero loud instead of silent"
    )

    # --- the derived iphone12,3-24A446 socket row, and its safety gate ------
    # The four values. Pinned literally: a silent edit to any one of them is a
    # kernel write at a wrong address, and the first three reads that would
    # catch it are all bounds checks that garbage can pass.
    assert '{"iphone12,3-24A446", 0xfffffff00ad62f88ULL,' in engine_src
    assert "0xfffffff007c77070ULL, 0xfffffff007c77078ULL," in engine_src
    assert "0xfffffff00ad23f78ULL}," in engine_src
    # The structural invariant both known rows obey, recomputed from the source
    # rather than restated, so it cannot drift: the table pointer is exactly one
    # qword above the count pointer.
    socket_table = engine_src.split("static const KRWSocketTarget kSocketTargets[]", 1)[1]
    socket_table = socket_table.split("};", 1)[0]
    rows = re.findall(
        r'\{"([^"]+)",\s*(0x[0-9a-fA-F]+)ULL,\s*'
        r'(0x[0-9a-fA-F]+)ULL,\s*(0x[0-9a-fA-F]+)ULL,\s*(0x[0-9a-fA-F]+)ULL\}',
        socket_table)
    assert len(rows) == 3, "kSocketTargets should hold three rows, found %d" % len(rows)
    for ident, pid_hash, ap_count, ap_table, sock_debug in rows:
        assert int(ap_table, 16) - int(ap_count, 16) == 8, (
            "%s: apertureTablePointer must be apertureCountPointer + 8" % ident)
        assert int(pid_hash, 16) > int(sock_debug, 16), (
            "%s: the hash descriptor sits above the debug flag on both known "
            "rows; a swap of the two is the easy mistake" % ident)
    # The derivation record. These rows had none until 2026-12-28, which is why
    # nobody could tell whether they had ever been right.
    assert "THE ONLY ROW IN THIS TABLE WITH A DERIVATION RECORD." in engine_src
    assert "5d69eb50843f581d395f6f944c2628b04da2f10bbb62e28fc06467d674c06d17" in engine_src, (
        "the 24B156 kernelcache the method was validated against"
    )
    assert "0xfffffff00a6c69c8 (24B156: 0xfffffff00a665d84)" in engine_src
    assert "0xfffffff00a74e310" in engine_src
    assert "the 24-byte" in engine_src and "stride this file assumes" in engine_src
    # The gate. A row alone must never switch the seven call sites: krw_init
    # opens the carrier and stops the ANE, and kreadbuf then refuses to fall
    # back, so a row that silently activates turns a 126 s run into a ~300 s one
    # and removes the only working path if a constant is wrong.
    assert "A ROW IN kSocketTargets IS NOT PERMISSION TO USE IT." in engine_src
    assert ("return SocketCarrierOptedIn() && "
            "SocketTargetForProfile(_profile) != NULL;") in engine_src, (
        "supportsStableSocketCarrier must require the opt-in as well as a row"
    )
    assert "KRW_SOCKET_CARRIER" in engine_src
    assert "static BOOL gSocketCarrierOptIn = NO;" in engine_src, (
        "the default has to stay off"
    )
    assert "socket carrier requires an exact 24B156 target" not in engine_src, (
        "that refusal text predates the 24A446 row and is no longer true"
    )

    # --- the dry run: the whole probe minus one instruction ----------------
    # THE PIN THAT MATTERS IS POSITIONAL. The dry run is only safe because it
    # stops BEFORE the single irreversible act. If an edit ever moves the check
    # below the store -- or deletes it -- the mode silently becomes destructive
    # while still calling itself a dry run, which is the worst possible failure
    # here. So this asserts the order in the file, not just the presence.
    dry_stop = engine_src.index("dryRunStopped = YES;")
    the_store = engine_src.index("write64MaxAtAddress:socketAddress + 0x90")
    assert dry_stop < the_store, (
        "the dry-run break must come BEFORE the irreversible max store to "
        "socketAddress + 0x90; it is at %d and the store is at %d"
        % (dry_stop, the_store)
    )
    # And the dry-run path must not be able to fall through into the store:
    # setupWrites == 0 at the break is what lets the cleanup path close up with
    # no repair to do, and that only holds if the break really leaves the block.
    # (setupWrites |= 1U << 4 does sit between the two in file order -- that is
    # the store's own bookkeeping, reached only when dryRun is NO.)
    assert "break;" in engine_src[dry_stop:the_store], (
        "the dry-run path must break out before reaching the store, not fall "
        "through into it"
    )
    assert engine_src[dry_stop:the_store].count("setupWrites") == 1, (
        "exactly one setup-write statement belongs between the dry-run break "
        "and the store; more means something else was inserted"
    )
    assert "THE DRY RUN IS THE WHOLE PROBE MINUS ONE INSTRUCTION." in engine_src
    assert "SOCKET_MBUF_DRYRUN REACHED_STORE" in engine_src
    assert "irreversible_writes=0 setup_writes=%u carrier_installed=0" in engine_src
    assert "would_store_to=%@ would_store_value=%@" in engine_src, (
        "the dry run has to say where the store WOULD have gone"
    )
    assert "return gSocketCarrierDryRun && !gSocketCarrierOptIn;" in engine_src, (
        "install and dry run must never both be in force"
    )
    # The dry run reports every one of the nine offsets' results, so a wrong
    # one is visible in the log instead of as a panic.
    for field in ("proc_ro=%@", "task=%@", "map=%@", "pmap=%@", "root_va=%@",
                  "root_pa=%@", "file_table=%@", "fileproc=%@", "fileglob=%@",
                  "socket=%@", "sb_flags=0x%08x"):
        assert field in engine_src, (
            "the dry run must report %s, or it cannot clear that offset" % field)

    # --- the mode picker in the app ----------------------------------------
    assert 'krw_set_socket_carrier(socketMode);' in app, (
        "the mode has to be applied before krw_init"
    )
    assert '@"ANE", @"DRY RUN", @"SOCKET"' in app
    assert app.index("krw_set_socket_carrier(socketMode);") < app.index("krw_init(logger)"), (
        "krw_set_socket_carrier must run before krw_init: everything "
        "downstream keys off that one answer"
    )
    assert "self.modeControl.selectedSegmentIndex" in app
    assert "selectedSegmentIndex = 0;" in app, (
        "the picker has to default to the ANE path"
    )
    # The no-go list has to survive in the prose, or it gets re-tried.
    readme_prose = read(ROOT / "readme.md")
    assert "What not to touch, with reasons" in readme_prose
    assert "neighbouring qword as the\n  answer" in readme_prose
    assert "There are four of those, not three" in readme_prose
    # The 40CB findings, or they get re-derived from scratch next session.
    assert "The settle-adjacency law, proven 6/6" in readme_prose
    assert "one\nintervening load destroys the whole discount" in readme_prose
    assert "use 1,190 and not 843 when" in readme_prose
    assert "priced and removed, and it is three again" in readme_prose
    assert "Revert on\n`skipped_zero_restores=0`." in readme_prose
    assert "Held, not shipped: eliding the clear in front of a proven zero" in readme_prose
    assert "Do not extend it to the retarget." in readme_prose
    assert "is not a stage, it is the freeze pair" in readme_prose
    assert "38.1% of all\nmax time" in readme_prose
    assert "a reason to KEEP it, not a" in readme_prose
    assert "Three ways to misread the log" in readme_prose
    assert "50 RESTORE_RETRY rounds" in engine_init, (
        "the reason this work is dead must stay recorded with its evidence")
    assert engine_init.count(
        "if (zeroRestoreIsNoop &&\n                        Read64(relayBefore, offset) == 0) continue;") == 1
    assert "if (zeroRestoreIsNoop && Read64(relayBefore, offset) == 0) {" in engine_init
    assert "KREAD RESTORE_RETRY_SKIPPED attempt=%lu " in engine_init
    assert "skipped_zero_restores=%lu" in engine_init, (
        "a run must be able to show how much was skipped")

    # A LOWERING CLOBBERS EXACTLY ONE QWORD ABOVE ITS TARGET. Every store
    # through the forged sink P, from end-to-end disassembly of the carrier's
    # own function: P+0, P+0x48, P+0x90/P+0x94, P+0xa0 (the zero) and
    # P+0xa8/P+0xac. Against T = P+0xa0 that is T-0xa0, T-0x58, T-0x10 below and
    # T+0x08 above. The clean-write pass writes ascending, so a clobber inside
    # the envelope is repaired by the next qword's store; the trailing guard
    # absorbs the one that escapes the top.
    assert "A LOWERING THROUGH THE READ SINK CLOBBERS ONE QWORD" in engine_init
    assert "BOOL lowersThroughReadSink = UsesComposedExactWrite(_profile) &&" in engine_init
    assert "shadowLast = guardWord;" in engine_init
    # ...but never off the end of the page an 8-byte store cannot cross.
    assert "(guardWord & ~0x3fffULL) == (shadowLast & ~0x3fffULL)" in engine_init
    # ...and only when a lowering actually fired.
    # A non-contiguous change would otherwise leave index i+1 clobbered with
    # nothing to repair it -- the trailing guard covers only wordCount-1.
    assert "THE ASCENDING PASS ONLY REPAIRS A CLOBBER IF THE NEXT QWORD" in engine_init
    assert "if (unchanged && !previousLowered) continue;" in engine_init
    assert "BOOL previousLowered = NO;" in engine_init
    # A max store has no collateral; only a lowering clobbers the next qword.
    assert "ONLY after a store that actually clobbered it" in engine_init
    # The guard is snapshotted with the span, so reserving it on an all-raise
    # write buys a ~21 s kernel read for collateral that is never produced.
    assert "ONLY WHERE A LOWERING WILL ACTUALLY HAPPEN" in engine_init
    assert "BOOL anyQwordGoesToZero = NO;" in engine_init
    assert "lowersThroughReadSink = anyQwordGoesToZero;" in engine_init
    # ...and the repair must not redo what the pass already stored.
    assert ("if (guardWord != 0 && _sinkZeroIssued && !guardAlreadyStored) {"
            in engine_init)
    assert "guardAlreadyStored = YES;" in engine_init
    # ...and when the guard itself held zero, the repair is a second lowering
    # whose collateral lands one qword further out: the dirt moves, it does not
    # go away, and moving it cost 21,140 ms on the 45E1 run.  Stop at the guard
    # -- but only there, and only for a zero original.
    assert "CHASING A GUARD THAT HELD ZERO CANNOT WIN" in engine_init
    assert ("thisWord == guardWord && originalWords[index] == 0) {"
            in engine_init)
    assert "phase=guard-skipped pointer=%@ " in engine_init
    assert "reason=guard-held-zero elapsed_ms=%llu" in engine_init
    # The skip MUST latch guardAlreadyStored, or the tail block reissues the
    # very sink zero and verify read it exists to avoid.
    assert "            guardAlreadyStored = YES;\n" in engine_init
    # Skipping the repair means something above the span is NOT restored, so
    # the PASS line has to measure it instead of asserting it.
    assert "BOOL neighborsRestored = YES;" in engine_init
    assert "neighbors_restored=%d route=%@" in engine_init
    assert "_lastWriteRestoredNeighbors = neighborsRestored;" in engine_init
    assert "changed=%lu neighbors_restored=1" not in engine_init
    # Free, and the only way this codebase can date the kernel's republish.
    assert "int relayRepublishedAtDisarm = -1;" in engine_init
    assert "republished_at_disarm=%d" in engine_init
    # The transient clear is the clear in front of max, not a no-op: skipping it
    # left the read-context retarget unable to lower, so every verify read after
    # an ascending snapshot was served the wrong qword.
    assert "DO NOT SKIP THE TRANSIENT CLEAR" in engine_init
    assert "clearCannotStore" not in engine_init, (
        "the transient clear must not be skipped again")
    assert "skipped_clears" not in engine_init
    assert "_sinkZeroIssued = YES;" in engine_init
    assert "_sinkZeroIssued = NO;" in engine_init
    assert "phase=guard pointer=%@ value=%@" in engine_init
    assert "could not repair the lowering's guard qword at " in engine_init

    # The probe must exercise the carrier the row actually uses.
    assert "ZERO_PROBE verdict=%@ route=%@ target=%@" in engine_init
    assert '@"read_sink" : @"native"' in engine_init

    # THE ZERO CARRIER IS PROBED BEFORE THE PROOF SPENDS SIX MINUTES ON IT.
    # Every write is composed -- zero64 clears, the max carrier raises -- so a
    # zero64 that does not store makes every lowering write a silent no-op.
    # The forward half of the proof still passes (its targets start at zero, so
    # max alone produces the value) and only the restore fails, eight minutes
    # in.  One raise and two reads settle it up front.
    assert "kZeroProbeMagic = 0x5a45524f50524f42ULL" in engine_init
    assert "const uint64_t probeTarget = envelopeAddress + 0x10;" in engine_init, (
        "the probe must use the envelope qword the proof reads but never writes")
    assert 'ZERO_PROBE verdict=%@' in engine_init
    assert '"NO-LOWER"' in engine_init.replace("@", '"')
    assert "probeBefore >= kZeroProbeMagic" in engine_init, (
        "a target already at the magic makes the raise a no-op: say INCONCLUSIVE")
    assert "_zeroCarrierConfirmed = lowers;" in engine_init
    assert ("plane pair 105/106 is correct on both kexts and " in engine_init
            ), "the failure must say why the native carrier cannot be repaired"
    assert "str xzr,[sink,#0xa0] is the route that can lower here" in engine_init
    # Fail closed: a build whose zero carrier does not store must not go on to
    # report a passing write.
    assert "code:82 error:error" in engine_init

    # A REQUESTED ZERO never goes to the bounded direct graph.  That graph is a
    # six-plane immediate-frame carrier (97/98/103/104/165/166) and on ANE
    # 10.19.6 it accepts the body and stores nothing, which failed the
    # clean-write restore in a run whose kreadbuf and kwritebuf had already
    # passed.  For value 0 the composed route IS the zero carrier, which is
    # proven to land on this row.
    assert "if (UsesComposedExactWrite(_profile)) {" in engine_init
    assert "UsesComposedExactWrite(_profile) && !h12DirectZero" not in engine_init, (
        "a requested zero must not be diverted to the direct exact graph")
    assert "zero_carrier_only=%d" in engine_init, (
        "the exact-write PASS line must say when only the zero carrier ran")

    # ...and the profile is held to the two slots the frame geometry supports,
    # on both routes, so neither body nor aim can become a diagnostic quartet.
    assert ("    if (readSinkHighPlane != readSinkLowPlane + 1 ||\n"
            "        (readSinkLowPlane != 235 && readSinkLowPlane != 237)) {"
            ) in engine_init
    # And krw.m refuses to issue a read on a 24A-era row that lacks it, rather
    # than handing the kext a NULL to walk.
    assert 'strncmp(_profile->build, "24A", 3) == 0' in engine_init
    assert "readPostObjectLinkOffset = 0x2710 or the first read " in engine_init
    # A kext that accepts the carrier instead of refusing it after the store
    # says nothing about whether the store landed, so that outcome is allowed
    # through on a row with no validated carriers -- and only there -- and is
    # then settled by reading the target back rather than by the load result.
    assert ("(_profile->capabilities & KRWCapabilityValidatedHWXCarriers) == 0"
            in engine_init)
    assert "UNPINNED OUTCOME" in engine_init
    assert "_lastMaxOutcomeUnpinned = YES;" in engine_init
    # ...and it is said a few times, not ninety, or it buries the lines that
    # decide something.
    assert "UNPINNED OUTCOME further occurrences " in engine_init
    assert "static NSUInteger unpinnedEmitted;" in engine_init
    # Nothing may be built on a store nothing has confirmed. A bring-up run
    # forges a read context out of earlier writes and has the kernel walk it,
    # so carrying on from an unconfirmed store is what NULL-dereferenced the
    # kernel at 0xfffffff00894fc2c. The run halts instead.
    assert "if (!_writeStoreConfirmed && !_inWriteVerification) {" in engine_init
    assert "code:97 error:error]" in engine_init
    assert "0xfffffff00894fc2c" in engine_init, (
        "keep the panic this halt exists to prevent")
    # THE CARRIER'S STORE IS MONOTONIC -- its consumer does *p = max(*p, v) --
    # so a verification leg that asks it to LOWER a value cannot land whatever
    # the kext does, and measures nothing. The first version of this check got
    # that wrong: it repointed the HOST_VM_INFO64 backing-store pointer from
    # __DATA down to the Mach-O header and to kernel text, both BELOW it, and
    # read NO-STORE off two guaranteed no-ops on a device whose freeze had just
    # landed. Keep the arithmetic in the tree so it cannot come back.
    assert "*p = max(*p, v)" in engine_init
    assert "0xfffffff00895253c" in engine_init and (
        "0xfffffff008943a68" in engine_init)
    for dead in ("headerTarget", "restorePtr", "expected_text="):
        assert dead not in engine_init, (
            "%s belongs to the lowering leg that could never land" % dead)
    # Every leg raises, and the one that decides the verdict is guarded so an
    # unsatisfiable leg reports itself instead of passing for a failed store.
    assert "kWriteVerifyMagic = 0x5445524d494e5553ULL" in engine_init
    assert "original < kWriteVerifyMagic" in engine_init
    assert "INCONCLUSIVE" in engine_init
    # A landed freeze only means something against a negative control: the
    # unfrozen statistics have to move on their own first.
    assert "const NSUInteger liveDiffs = QwordDiffCount(liveA, liveB);" in (
        engine_init)
    assert ("const BOOL freezeLanded = frozen && frozenDiffs == 0 && "
            "controlMoved;") in engine_init
    # The gate itself rests on the direct observation alone.
    assert "_writeStoreConfirmed = storeLanded;" in engine_init
    assert "WRITE VERIFY verdict=" in engine_init
    assert 'verdict = storeLanded ? @"STORES"' in engine_init
    # The check writes, so it must be exempt from the halt it feeds.
    assert "_inWriteVerification = YES;" in engine_init
    assert "_inWriteVerification = NO;" in engine_init
    # A run on an unvalidated row proves the store for ITSELF, before anything
    # depends on it -- the operator should not have to remember a plist key for
    # the machine to refuse to build on an unmeasured primitive.
    assert ("if (writeCapable && !_writeStoreConfirmed &&\n"
            "        (_profile->capabilities & "
            "KRWCapabilityValidatedHWXCarriers) == 0) {") in engine_init
    selfcheck = engine_init.index("if (writeCapable && !_writeStoreConfirmed")
    for later in ("[self prepareExactWriteScratchFromIndex:",
                  "READ_SETUP PLAN"):
        assert engine_init.index(later) > selfcheck, (
            "the self-check must run before %s" % later)
    # ...and the operator can still reach it on its own without a command line.
    assert '_bringUpVerifyWrites = [plan[@"verifyWrites"] boolValue];' in engine_init
    assert ('if ([arguments containsObject:@"--hoststats-read-probe"] ||\n'
            "        _bringUpVerifyWrites) {") in engine_init
    # The sibling scan had the same defect: it looked for a landed store by
    # writing zero, which max(*p, 0) can never do.
    assert "value:0 error:&oneError" not in engine_init
    assert "value:kWriteVerifyMagic error:&oneError" in engine_init
    # krw.m's sentinel has to fire before any carrier is issued.
    gate = engine_init.split("write carrier is not pinned for this build", 1)
    assert len(gate) == 2, "the plane-0 sentinel is gone from krw.m"
    before = gate[0]
    assert "_profile->writeLowPlane == 0" in before[-400:]
    # And the value keys really are absent from every body these rows can load.
    import struct as _struct
    for name in ("zero_h12_template.hwx", "read_h12_template.hwx"):
        body = (ROOT / "resources" / name).read_bytes()
        for off in range(0, len(body) - 8, 4):
            key = _struct.unpack_from("<I", body, off)[0] & 0xFFFF
            assert key not in (0x674, 0x675, 0x676), (
                "%s unexpectedly carries max-value key %#x at %#x -- the "
                "refutation that P->0x1f0 is zero would need redoing"
                % (name, key, off))
    # The write carrier panics an unproven row moments later, so the harvested
    # copy and its journal line must be on disk before that, not in the cache.
    assert "KRWFullSync" in keep_block
    assert "[self checkpointBatchedJournal]" in keep_block
    # A harvest run must stop before the carrier that panics this row.
    assert "_bringUpHarvest" in engine_init
    assert "BRINGUP HARVEST" in engine_init
    # A harvest run is read from the probe log, so its findings must be emitted
    # there, not only appended to the load journal.
    assert "cloneProductSummaries" in engine_init
    assert "BRINGUP HARVEST product " in engine_init
    assert "cloneProductSummaries" in read(KRW / "transport.h")
    assert "hwx=yes" in transport
    maxw = engine_init.split("- (BOOL)write64MaxAtAddress:")[-1]
    gate = maxw.index("_bringUpHarvest")
    assert gate < maxw.index("loadModelData"), (
        "the harvest gate must precede the carrier load")
    assert not (ROOT / "tools" / "krw-harvest.plist").exists(), (
        "one plan file only: a second one invited copying it over the first")

    # The composed write must drain pending unloads before the max carrier,
    # outside the monitor the clone route's retries hold.
    assert '[tag hasPrefix:@"max-"]' in transport
    assert "WRITE_ADMISSION_DRAIN" in transport
    drain = transport.split('if ([tag hasPrefix:@"max-"]', 1)[1].split("}", 1)[0]
    assert "drainPendingUnloadsWithTimeout" in drain
    assert "acknowledgeObservedLoadResult" not in drain, (
        "tearing the zero program down would close the mapped-store window")
    # The drain has to precede the monitor, or the unload it waits for cannot run.
    dispatch = transport.index("[self loadH12ClonedModelData:")
    monitor = transport.rindex("@synchronized (self) {", 0, dispatch)
    assert transport.index("WRITE_ADMISSION_DRAIN") < monitor, (
        "the drain must precede the monitor the clone route's retries hold, "
        "or the unload it waits for can never run")

    public = read(KRW / "krw.h")
    private = read(KRW / "krw_internal.h")
    app = read(SRC / "main.m")
    api = read(KRW / "krw_api.m")
    assert "@interface KRWContext" not in public
    assert "@interface KRWContext" in private
    assert 'setTitle:@"RUN TESTS"' in app
    assert "status = krw_run_probe();" in app
    assert "static int RunProofLocked(void)" in api
    proof_api = api[
        api.index("static int RunProofLocked(void)") : api.index("int krw_init(")
    ]
    assert "BOOL proofPassed = bulkProof ?" in proof_api
    assert "[gContext runBulkProbeWithError:&proofError]" in proof_api
    assert "[gContext runProofWithError:&proofError]" in proof_api
    assert "beginBulkReadSessionWithError" not in proof_api
    assert "endBulkReadSessionWithError" not in proof_api

    project = read(ROOT / "Terminus.xcodeproj" / "project.pbxproj")
    # The bundle identifier belongs to whoever signs the build, so pin only the
    # product suffix. Pinning the vendor prefix made this fail the moment the
    # repo's owner set their own signing identity.
    bundle_ids = set(re.findall(
        r'PRODUCT_BUNDLE_IDENTIFIER = "?([^;"]+)"?;', project))
    assert bundle_ids, "no PRODUCT_BUNDLE_IDENTIFIER in the project"
    assert all(b.endswith(".Terminus") for b in bundle_ids), bundle_ids
    assert "name = Terminus;" in project
    assert "/Users/" not in project
    # DEVELOPMENT_TEAM is whoever signs it, same as the bundle id above: the
    # upstream project carries none, a device build needs one. Only assert it
    # is not a path or an email, which would leak who built it.
    for team in re.findall(r"DEVELOPMENT_TEAM = \"?([^;\"]*)\"?;", project):
        assert "@" not in team and "/" not in team, team
    assert "preflight.m in Sources" not in project
    assert "kaslr_slide.c in Sources" in project
    assert "leak.c in Sources" in project
    assert "grabkernel.m in Sources" in project

    engine = read(KRW / "krw.m")
    readme = read(ROOT / "readme.md")
    assert "- (BOOL)prefersBulkProof" in engine
    # The bulk probe is the conformance run only where the acknowledged
    # session was exercised on that exact device and build.
    assert "return UsesH12NativeReadCarrier(_profile) &&" in engine
    assert "KRWCapabilityAcknowledgedBulkSession) != 0;" in engine
    profile_table = read(KRW / "target_profile.m")
    assert profile_table.count("KRWCapabilityAcknowledgedBulkSession") == 1
    assert '#import "kaslr_slide.h"' in engine
    assert "kslide_resolve(" in engine
    assert "https://x.com/ecc521" in readme
    assert "ecdsa521" not in readme
    assert "https://github.com/alfiecg24/libgrabkernel2" in readme
    assert "Alfie CG" in readme
    assert "for developing the ANE kernel exploit" in readme
    assert "research that helped exploit the" in readme
    assert "helped me exploit" not in readme
    assert readme.index("[Alfie CG]") > readme.index("### Additional credits")

    print("PASS")


if __name__ == "__main__":
    main()
