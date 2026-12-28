"""Static ADRP-pair resolver over a kernelcache's __TEXT_EXEC.

Finds every instruction pair that materialises an absolute address:
  ADRP Xn, #page   +   ADD  Xn, Xn, #off      -> &global
  ADRP Xn, #page   +   LDR  Xt, [Xn, #off]    -> load of *global
  ADRP Xn, #page   +   LDRB/LDRH/LDR(32)      -> narrower loads
Register page bases are tracked in a sliding window; a register is
invalidated when it is redefined. Coarse but complete: it never misses a
pair whose ADD/LDR is within `window` instructions of its ADRP.
"""
import struct, sys, bisect, json

class Image:
    def __init__(self, path):
        self.data = open(path, 'rb').read()
        self.segs = []          # (name, va_start, va_end, file_off)
        self._parse()
    def _parse(self):
        d = self.data
        ncmds, = struct.unpack_from('<I', d, 16)
        off = 32
        for _ in range(ncmds):
            cmd, sz = struct.unpack_from('<II', d, off)
            if cmd == 0x19:     # LC_SEGMENT_64
                name = d[off+8:off+24].rstrip(b'\0').decode()
                vmaddr, vmsize, fileoff, filesize = struct.unpack_from('<4Q', d, off+24)
                if vmsize:
                    self.segs.append((name, vmaddr, vmaddr+vmsize, fileoff))
            off += sz
        self.segs.sort(key=lambda s: s[1])
        self._starts = [s[1] for s in self.segs]
    def seg_of(self, va):
        i = bisect.bisect_right(self._starts, va) - 1
        if i < 0: return None
        n, a, b, fo = self.segs[i]
        return self.segs[i] if a <= va < b else None
    def off_of(self, va):
        s = self.seg_of(va)
        if not s: return None
        return s[3] + (va - s[1])
    def seg(self, name):
        for s in self.segs:
            if s[0] == name: return s
        return None
    def read_u64(self, va):
        o = self.off_of(va)
        return None if o is None or o+8 > len(self.data) else struct.unpack_from('<Q', self.data, o)[0]
    def read_u32(self, va):
        o = self.off_of(va)
        return None if o is None or o+4 > len(self.data) else struct.unpack_from('<I', self.data, o)[0]

def sx(v, bits):
    m = 1 << (bits-1)
    return (v ^ m) - m

def scan(img, seg_name='__TEXT_EXEC', window=24):
    """Return {absolute_address: [(insn_va, kind, extra), ...]}."""
    s = img.seg(seg_name)
    assert s, seg_name
    _, va0, va1, fo = s
    n = (va1 - va0) // 4
    buf = img.data[fo:fo + (va1-va0)]
    words = struct.unpack_from('<%dI' % n, buf, 0)
    refs = {}
    pages = {}              # reg -> (page_base, adrp_va, age_index)
    for i in range(n):
        w = words[i]
        va = va0 + i*4
        # ADRP: 1 immlo(2) 10000 immhi(19) Rd(5)
        if (w & 0x9F000000) == 0x90000000:
            rd = w & 0x1f
            immlo = (w >> 29) & 3
            immhi = (w >> 5) & 0x7FFFF
            imm = sx((immhi << 2) | immlo, 21) << 12
            pages[rd] = ((va & ~0xFFF) + imm, va, i)
            continue
        # ADD (immediate, 64-bit): sf=1 op=0 S=0 100010 sh imm12 Rn Rd
        if (w & 0xFFC00000) == 0x91000000:
            rn = (w >> 5) & 0x1f; rd = w & 0x1f
            imm12 = (w >> 10) & 0xFFF
            sh = (w >> 22) & 1
            p = pages.get(rn)
            if p and i - p[2] <= window:
                tgt = p[0] + (imm12 << (12 if sh else 0))
                refs.setdefault(tgt, []).append((va, 'ADD', p[1]))
            if rd != rn: pages.pop(rd, None)
            continue
        # LDR/STR (unsigned immediate), any size: size(2) 111 0 01 opc(2) imm12 Rn Rt
        if (w & 0x3B000000) == 0x39000000:
            size = (w >> 30) & 3
            opc  = (w >> 22) & 3
            rn = (w >> 5) & 0x1f; rt = w & 0x1f
            imm12 = (w >> 10) & 0xFFF
            p = pages.get(rn)
            if p and i - p[2] <= window:
                tgt = p[0] + (imm12 << size)
                kind = ('LDR','STR')[opc == 0] if opc in (0,1) else 'LDRS'
                refs.setdefault(tgt, []).append((va, '%s%d' % (kind, 8 << size), p[1]))
            if opc == 1 and rt == rn: pages.pop(rt, None)
            continue
        # anything writing a register invalidates its page base (coarse)
        if (w & 0x1F000000) in (0x0A000000, 0x0B000000, 0x1A000000, 0x1B000000) or \
           (w & 0x7F800000) == 0x52800000 or (w & 0x7F800000) == 0x72800000:
            pages.pop(w & 0x1f, None)
    return refs

if __name__ == '__main__':
    img = Image(sys.argv[1])
    refs = scan(img)
    print('segments:', ', '.join('%s@%#x' % (s[0], s[1]) for s in img.segs), file=sys.stderr)
    print('distinct addresses referenced: %d' % len(refs), file=sys.stderr)
    for t in sys.argv[2:]:
        tgt = int(t, 16)
        hits = refs.get(tgt, [])
        s = img.seg_of(tgt)
        print('%#x  [%s]  %d refs' % (tgt, s[0] if s else '?', len(hits)))
        for va, kind, adrp in hits[:12]:
            print('    %-8s at %#x   (adrp %#x)' % (kind, va, adrp))
