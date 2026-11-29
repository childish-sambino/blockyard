"""Read-only access to a Bedrock world folder (LevelDB + little-endian NBT), stdlib only.

Point it at a backup copy, never the live world: the server holds the database open.
"""

import struct
import zlib
from pathlib import Path


# --- LevelDB ---------------------------------------------------------------


def _varint(buf, i):
    shift = result = 0
    while True:
        b = buf[i]
        i += 1
        result |= (b & 0x7F) << shift
        if b < 0x80:
            return result, i
        shift += 7


def _decompress(raw, kind):
    if kind == 0:
        return raw
    if kind == 2:
        return zlib.decompress(raw)
    if kind == 4:
        return zlib.decompress(raw, -15)
    raise ValueError(f"unsupported LevelDB compression {kind}")


def _block_entries(block):
    restarts = struct.unpack_from("<I", block, len(block) - 4)[0]
    end = len(block) - 4 - 4 * restarts
    i, key = 0, b""
    while i < end:
        shared, i = _varint(block, i)
        unshared, i = _varint(block, i)
        vlen, i = _varint(block, i)
        key = key[:shared] + block[i : i + unshared]
        i += unshared
        yield key, block[i : i + vlen]
        i += vlen


def _read_block(data, offset, size):
    return _decompress(data[offset : offset + size], data[offset + size])


def _table(path):
    data = path.read_bytes()
    footer = data[-48:]
    _, i = _varint(footer, 0)
    _, i = _varint(footer, i)
    idx_off, i = _varint(footer, i)
    idx_size, i = _varint(footer, i)
    for _, handle in _block_entries(_read_block(data, idx_off, idx_size)):
        off, j = _varint(handle, 0)
        size, _ = _varint(handle, j)
        for ikey, value in _block_entries(_read_block(data, off, size)):
            tag = struct.unpack("<Q", ikey[-8:])[0]
            yield ikey[:-8], tag >> 8, tag & 0xFF, value


def _log(path):
    data = path.read_bytes()
    records, pending, i = [], b"", 0
    while i + 7 <= len(data):
        block_left = 32768 - (i % 32768)
        if block_left < 7:
            i += block_left
            continue
        length, kind = struct.unpack_from("<HB", data, i + 4)
        if kind == 0 and length == 0:
            i += block_left
            continue
        payload = data[i + 7 : i + 7 + length]
        i += 7 + length
        if kind == 1:
            records.append(payload)
        elif kind == 2:
            pending = payload
        elif kind == 3:
            pending += payload
        elif kind == 4:
            records.append(pending + payload)
    for batch in records:
        seq, count = struct.unpack_from("<QI", batch, 0)
        j = 12
        for n in range(count):
            kind = batch[j]
            j += 1
            klen, j = _varint(batch, j)
            key = batch[j : j + klen]
            j += klen
            value = None
            if kind == 1:
                vlen, j = _varint(batch, j)
                value = batch[j : j + vlen]
                j += vlen
            yield key, seq + n, kind, value


def read_db(world_dir):
    """Return {key: value} with the newest version of every live key."""
    db = Path(world_dir) / "db"
    newest = {}
    sources = [_table(p) for p in sorted(db.glob("*.ldb"))] + [_log(p) for p in sorted(db.glob("*.log"))]
    for source in sources:
        for key, seq, kind, value in source:
            if key not in newest or newest[key][0] < seq:
                newest[key] = (seq, kind, value)
    return {k: v for k, (_, kind, v) in newest.items() if kind == 1}


# --- NBT (little-endian) ---------------------------------------------------


def _nbt_payload(buf, i, tag):
    if tag == 1:
        return struct.unpack_from("<b", buf, i)[0], i + 1
    if tag == 2:
        return struct.unpack_from("<h", buf, i)[0], i + 2
    if tag == 3:
        return struct.unpack_from("<i", buf, i)[0], i + 4
    if tag == 4:
        return struct.unpack_from("<q", buf, i)[0], i + 8
    if tag == 5:
        return struct.unpack_from("<f", buf, i)[0], i + 4
    if tag == 6:
        return struct.unpack_from("<d", buf, i)[0], i + 8
    if tag == 7:
        n = struct.unpack_from("<i", buf, i)[0]
        return buf[i + 4 : i + 4 + n], i + 4 + n
    if tag == 8:
        n = struct.unpack_from("<H", buf, i)[0]
        return buf[i + 2 : i + 2 + n].decode("utf-8", "replace"), i + 2 + n
    if tag == 9:
        inner, n = struct.unpack_from("<bi", buf, i)
        i += 5
        items = []
        for _ in range(n):
            v, i = _nbt_payload(buf, i, inner)
            items.append(v)
        return items, i
    if tag == 10:
        out = {}
        while True:
            t = buf[i]
            i += 1
            if t == 0:
                return out, i
            name, i = _nbt_payload(buf, i, 8)
            out[name], i = _nbt_payload(buf, i, t)
    if tag == 11:
        n = struct.unpack_from("<i", buf, i)[0]
        return list(struct.unpack_from(f"<{n}i", buf, i + 4)), i + 4 + 4 * n
    if tag == 12:
        n = struct.unpack_from("<i", buf, i)[0]
        return list(struct.unpack_from(f"<{n}q", buf, i + 4)), i + 4 + 8 * n
    raise ValueError(f"bad NBT tag {tag}")


def read_nbt(buf, i=0):
    """Read one named root tag. Returns (value, next offset)."""
    tag = buf[i]
    _, i = _nbt_payload(buf, i + 1, 8)
    return _nbt_payload(buf, i, tag)


def read_nbt_all(buf):
    out, i = [], 0
    while i < len(buf):
        v, i = read_nbt(buf, i)
        out.append(v)
    return out


# --- Chunks ----------------------------------------------------------------

SUBCHUNK = 0x2F


def _palette_name(entry):
    name = entry.get("name", "?").removeprefix("minecraft:")
    return name


def decode_subchunk(value):
    """Return (sub_y, [4096 block names] for the first storage layer), index = (x*16 + z)*16 + y."""
    version = value[0]
    i = 1
    if version == 1:
        layers, sub_y = 1, None
    else:
        layers = value[i]
        i += 1
        sub_y = struct.unpack_from("<b", value, i)[0] if version >= 9 else None
        if version >= 9:
            i += 1
    header = value[i]
    i += 1
    bits = header >> 1
    if bits == 0:
        indices = [0] * 4096
    else:
        per_word = 32 // bits
        words = (4096 + per_word - 1) // per_word
        mask = (1 << bits) - 1
        packed = struct.unpack_from(f"<{words}I", value, i)
        i += 4 * words
        indices = []
        for w in packed:
            for k in range(per_word):
                indices.append((w >> (k * bits)) & mask)
        indices = indices[:4096]
    size = struct.unpack_from("<i", value, i)[0]
    i += 4
    palette = []
    for _ in range(size):
        entry, i = read_nbt(value, i)
        palette.append(_palette_name(entry))
    return sub_y, [palette[n] for n in indices]


class World:
    """Overworld blocks and players from a world folder snapshot."""

    def __init__(self, world_dir):
        self.db = read_db(world_dir)
        self._subchunks = {}
        self._columns = {}
        for key, value in self.db.items():
            if len(key) == 10 and key[8] == SUBCHUNK:
                cx, cz = struct.unpack_from("<ii", key, 0)
                sub = struct.unpack_from("<b", key, 9)[0]
                self._subchunks[(cx, sub, cz)] = value
                self._columns.setdefault((cx, cz), []).append(sub)
        self._decoded = {}

    def chunks(self):
        return sorted(self._columns)

    def subchunks_of(self, cx, cz):
        """Section heights stored for a chunk, highest first."""
        return sorted(self._columns.get((cx, cz), ()), reverse=True)

    def raw_subchunk(self, key):
        return self._subchunks.get(key)

    def subchunk(self, cx, sy, cz):
        k = (cx, sy, cz)
        if k not in self._decoded:
            raw = self._subchunks.get(k)
            self._decoded[k] = decode_subchunk(raw)[1] if raw else None
        return self._decoded[k]

    def subchunk_keys(self):
        return list(self._subchunks)

    def block(self, x, y, z):
        blocks = self.subchunk(x >> 4, y >> 4, z >> 4)
        if blocks is None:
            return "air"
        return blocks[((x & 15) * 16 + (z & 15)) * 16 + (y & 15)]

    def players(self):
        out = []
        for key, value in self.db.items():
            if key.startswith(b"player_server_") or key == b"~local_player":
                nbt, _ = read_nbt(value)
                out.append((key.decode(), nbt))
        return out
