#!/usr/bin/env python3
"""Derive the four kSocketTargets constants from a decompressed kernelcache.

    python3 -I tools/derive_socket_targets.py <kernelcache.decompressed> [--check A B C D]

Why this exists: the two 24B156 rows in krw.m shipped with no derivation record,
so nothing in the repo could say whether they had ever been right. This script
reproduces all four of the iphone12,8-24B156 values exactly, each as the UNIQUE
match in __TEXT_EXEC, which is what licenses using it on a new build.

It needs no symbols (these kernelcaches are stripped) and no IDA. Everything is
a static ADRP/ADD+LDR resolve plus three instruction-pattern matches:

  pidHashDescriptor     XNU `smr_hash pid_hash`, via the proc_find idiom
                        lsr #48 / orr #0xff<<48 / add w,uxtw #3 / ldur [-0x40]
  apertureCountPointer  the PA->VA range walk: ldr x,[x,#c] ; ldr w,[x]
  apertureTablePointer  ... then add #0x10 (length) and add #0x18 (24-byte stride)
  socketDebug           XNU `socket_debug`, the SBLASTMBUFCHK guard:
                        ldr w,[x,#off] ; cbz w ; add x1,x1,#<"sbappendstream">

All four are zero in the static image -- they are filled in at boot -- so none
of them can be found by searching for a value. That is why this is all xrefs.

Validated 2026-12-28 against
  iphone12,8-24B156  sha256 5d69eb50843f581d395f6f944c2628b04da2f10bbb62e28fc06467d674c06d17
reproducing 0xfffffff00acff058 / 0xfffffff007c631b8 / 0xfffffff007c631c0 /
0xfffffff00acc0038 and independently hitting the three code addresses the
kSocketTargets comment already named.
"""
import argparse, hashlib, re, struct, sys, os

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from arm64xref import Image, scan, sx


def adrp_page(w, v):
    return (v & ~0xFFF) + (sx((((w >> 5) & 0x7FFFF) << 2) | ((w >> 29) & 3), 21) << 12)


def text_exec_words(img):
    seg = img.seg('__TEXT_EXEC')
    assert seg, 'no __TEXT_EXEC'
    n = (seg[2] - seg[1]) // 4
    return seg, struct.unpack_from('<%dI' % n, img.data, seg[3]), n


def find_func_string(img, name=b'sbappendstream'):
    """The bare __func__ string, not one of the 'sbappendstream 1' variants."""
    out = []
    start = 0
    while True:
        i = img.data.find(name + b'\0', start)
        if i < 0:
            break
        seg = img.seg_of(0)  # placeholder; resolve via offset below
        out.append(i)
        start = i + 1
    hits = []
    for off in out:
        for nm, a, b, fo in img.segs:
            if fo <= off < fo + (b - a):
                hits.append(a + (off - fo))
                break
    return hits


def derive_socket_debug(img, refs, seg, words, n):
    da = img.seg('__DATA')
    va0 = seg[1]
    idx = lambda v: (v - va0) // 4
    found = {}
    for strva in find_func_string(img):
        for site, kind, _ in refs.get(strva, []):
            if kind != 'ADD':
                continue
            i = idx(site)
            for b in range(1, 9):
                w = words[i - b]
                if (w & 0xFFC00000) != 0xB9400000:      # LDR 32-bit unsigned
                    continue
                rn = (w >> 5) & 0x1F
                imm = ((w >> 10) & 0xFFF) << 2
                for c in range(1, 6):
                    aw = words[i - b - c]
                    if (aw & 0x9F000000) == 0x90000000 and (aw & 0x1F) == rn:
                        t = adrp_page(aw, va0 + (i - b - c) * 4) + imm
                        if da[1] <= t < da[2]:
                            found.setdefault(t, []).append(va0 + (i - b) * 4)
                        break
                break
    return found


def derive_aperture(img, seg, words, n):
    dc = img.seg('__DATA_CONST')
    va0 = seg[1]
    found = {}
    for i in range(8, n - 8):
        if (words[i] & 0xFFFFFC00) != 0x91006000:        # add xd, xn, #0x18
            continue
        lo = None
        for b in range(1, 14):
            if (words[i - b] & 0xFFFFFC00) == 0x91004000:   # add xd, xn, #0x10
                lo = i - b
                break
        if lo is None:
            continue
        loads = []
        for b in range(1, 16):
            v = words[lo - b]
            if (v & 0xFFC00000) != 0xF9400000:            # LDR 64-bit unsigned
                continue
            rn = (v >> 5) & 0x1F
            imm = ((v >> 10) & 0xFFF) << 3
            for c in range(1, 6):
                aw = words[lo - b - c]
                if (aw & 0x9F000000) == 0x90000000 and (aw & 0x1F) == rn:
                    t = adrp_page(aw, va0 + (lo - b - c) * 4) + imm
                    if dc[1] <= t < dc[2]:
                        loads.append(t)
                    break
        ts = sorted(set(loads))
        for a in ts:
            if a + 8 in ts:
                found.setdefault((a, a + 8), []).append(va0 + i * 4)
    return found


def derive_pid_hash(img, seg, words, n):
    da = img.seg('__DATA')
    va0 = seg[1]
    LSR48 = 0xD3400000 | (1 << 22) | (48 << 16) | (63 << 10)
    found = {}
    for i in range(6, n - 14):
        if (words[i] & 0xFFFFFC00) != LSR48:
            continue
        w2 = words[i + 1]
        if (w2 & 0xFFC00000) != 0xB2400000:
            continue
        if ((w2 >> 16) & 0x3F) != 16 or ((w2 >> 10) & 0x3F) != 7:
            continue                                   # exactly 0xff << 48
        if not any((words[i + k] & 0xFFE0FC00) == (0x8B204000 | (3 << 10))
                   for k in range(2, 9)):
            continue                                   # add x,x,w,uxtw #3
        if not any((words[i + k] & 0xFFFFFC00) == (0xB8400000 | ((-0x40 & 0x1FF) << 12))
                   for k in range(2, 14)):
            continue                                   # ldur w,[x,#-0x40]
        rd = (words[i] >> 5) & 0x1F
        for b in range(1, 6):
            v = words[i - b]
            if (v & 0xFFC00000) == 0xF9400000 and (v & 0x1F) == rd:
                base = (v >> 5) & 0x1F
                imm = ((v >> 10) & 0xFFF) << 3
                for c in range(1, 10):
                    aw = words[i - b - c]
                    if (aw & 0x9F000000) == 0x90000000 and (aw & 0x1F) == base:
                        t = adrp_page(aw, va0 + (i - b - c) * 4) + imm
                        if da[1] <= t < da[2]:
                            found.setdefault(t, []).append(va0 + (i - b) * 4)
                        break
                break
    return found


def one(found, what):
    if len(found) != 1:
        print('  !! %s: %d candidates -- REFUSING to guess' % (what, len(found)))
        for k in list(found)[:8]:
            print('       %s' % (k if isinstance(k, tuple) else hex(k)))
        return None
    return list(found)[0]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('kernelcache')
    ap.add_argument('--check', nargs=4, metavar=('PIDHASH', 'APCOUNT', 'APTABLE', 'SOCKDEBUG'),
                    help='expected values, to validate the method on a known row')
    a = ap.parse_args()

    blob = open(a.kernelcache, 'rb').read()
    print('image  %s' % a.kernelcache)
    print('sha256 %s' % hashlib.sha256(blob).hexdigest())
    img = Image(a.kernelcache)
    seg, words, n = text_exec_words(img)
    refs = scan(img)
    print('__TEXT_EXEC %#x-%#x, %d distinct addresses referenced\n'
          % (seg[1], seg[2], len(refs)))

    pid = one(derive_pid_hash(img, seg, words, n), 'pidHashDescriptor')
    apr = one(derive_aperture(img, seg, words, n), 'aperture pair')
    dbg = one(derive_socket_debug(img, refs, seg, words, n), 'socketDebug')

    if not (pid and apr and dbg):
        print('\nINCOMPLETE -- do not write a partial row. krw.m matches the whole '
              'profile identifier, so three good constants and one guess is a row '
              'that panics.')
        return 2

    vals = (pid, apr[0], apr[1], dbg)
    seg_of = lambda v: (img.seg_of(v) or ('?',))[0]
    print('  pidHashDescriptor    %#x  [%s]' % (pid, seg_of(pid)))
    print('  apertureCountPointer %#x  [%s]' % (apr[0], seg_of(apr[0])))
    print('  apertureTablePointer %#x  [%s]' % (apr[1], seg_of(apr[1])))
    print('  socketDebug          %#x  [%s]' % (dbg, seg_of(dbg)))

    ok = True
    if seg_of(apr[0]) != '__DATA_CONST' or seg_of(apr[1]) != '__DATA_CONST':
        print('  !! the aperture pair must live in __DATA_CONST'); ok = False
    if seg_of(pid) != '__DATA' or seg_of(dbg) != '__DATA':
        print('  !! the hash descriptor and debug flag must live in __DATA'); ok = False
    if apr[1] - apr[0] != 8:
        print('  !! apertureTablePointer must be apertureCountPointer + 8'); ok = False
    for nm, v in (('pidHashDescriptor', pid), ('apertureCountPointer', apr[0]),
                  ('apertureTablePointer', apr[1]), ('socketDebug', dbg)):
        if img.read_u64(v) != 0:
            print('  !! %s is nonzero in the static image; all four are filled in '
                  'at boot, so a nonzero one means the wrong global' % nm)
            ok = False
    print('  pidHash - socketDebug = %#x  (0x3fe70 ipad16,1 / 0x3f020 iphone12,8 '
          '/ 0x3f010 iphone12,3 -- a family signal, never a formula)' % (pid - dbg))

    if a.check:
        want = tuple(int(x, 16) for x in a.check)
        if want == vals:
            print('\nCHECK PASS -- all four reproduced exactly.')
        else:
            print('\nCHECK FAIL')
            for nm, g, w in zip(('pidHashDescriptor', 'apertureCountPointer',
                                 'apertureTablePointer', 'socketDebug'), vals, want):
                print('   %-22s got %#x  want %#x  %s'
                      % (nm, g, w, 'ok' if g == w else '<-- MISMATCH'))
            return 1

    if not ok:
        print('\nSANITY CHECKS FAILED -- do not ship this row.')
        return 1
    print('\n    {"<device>-<build>", %#xULL,\n     %#xULL, %#xULL,\n     %#xULL},'
          % vals)
    return 0


if __name__ == '__main__':
    sys.exit(main())
