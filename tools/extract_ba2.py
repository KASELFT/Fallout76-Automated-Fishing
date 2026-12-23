import struct, sys, os, zlib

def read_ba2(path):
    with open(path, 'rb') as f:
        data = f.read()
    magic = data[:4]
    ver, = struct.unpack_from('<I', data, 4)
    typ = data[8:12]
    n, = struct.unpack_from('<I', data, 12)
    name_off, = struct.unpack_from('<Q', data, 16)
    print('magic', magic, 'ver', ver, 'type', typ, 'files', n, 'nameOff', name_off, 'size', len(data))
    files = []
    rec_start = 24
    rec_size = 36
    for i in range(n):
        o = rec_start + i * rec_size
        name_hash, = struct.unpack_from('<I', data, o)
        ext = data[o+4:o+8].split(b'\0')[0].decode('ascii', 'replace')
        dir_hash, = struct.unpack_from('<I', data, o+8)
        usize, = struct.unpack_from('<I', data, o+12)
        off, = struct.unpack_from('<Q', data, o+16)
        unk, = struct.unpack_from('<I', data, o+24)
        csize, = struct.unpack_from('<I', data, o+28)
        align, = struct.unpack_from('<I', data, o+32)
        files.append((name_hash, ext, dir_hash, usize, off, unk, csize, align))
    # names: uint16 length + bytes + NUL, repeated n times
    p = name_off
    names = []
    for i in range(n):
        ln, = struct.unpack_from('<H', data, p); p += 2
        names.append(data[p:p+ln].decode('utf-8', 'replace'))
        p += ln
    return data, files, names

if __name__ == '__main__':
    path = sys.argv[1]
    data, files, names = read_ba2(path)
    targets = [t.lower() for t in sys.argv[2:]]
    outdir = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'vanilla')
    os.makedirs(outdir, exist_ok=True)
    found = 0
    for i, name in enumerate(names[:len(files)]):
        if any(t in name.lower() for t in targets):
            nh, ext, dh, usize, off, unk, csize, align = files[i]
            print(i, name, 'usize', usize, 'off', off, 'csize', csize, 'unk', unk, 'magic', data[off:off+4])
            raw = data[off:off + (csize if csize else usize)]
            if raw[:2] == b'\x78\x9c' or raw[:2] == b'\x78\xda':
                try:
                    raw = zlib.decompress(raw)
                except Exception as ex:
                    print('  zlib fail', ex)
            out = os.path.join(outdir, os.path.basename(name))
            with open(out, 'wb') as f:
                f.write(raw)
            print('  extracted', out, len(raw), raw[:4])
            found += 1
    print('found', found)
