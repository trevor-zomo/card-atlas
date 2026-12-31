"""A fresh, bounded directory fingerprint for large regular Mac libraries.

Darwin's getattrlistbulk(2) returns file identities and nanosecond timestamps in
one directory read. Never retain a descriptor or assume that a previous read
is current. Unsupported layouts fall back to the usual per-path checks.
"""

from __future__ import annotations

import ctypes
import hashlib
import os
import struct
import sys
from pathlib import Path

# sys/attr.h, 64-bit Darwin. The first two attributes are the entry length
# and returned attribute sets. An entry with ATTR_CMN_ERROR has a different
# layout, so accept only the exact successful sets below.
_COMMON = (0x80000000 | 0x01 | 0x02 | 0x08  # returned attributes, name, device, vnode type
           | 0x400 | 0x800 | 0x20000 | 0x02000000)  # mtime, ctime, mode, file ID
_FILE = 0x01 | 0x200  # link count and data length
_REQUEST = struct.pack("=HH5I", 5, 0, _COMMON | 0x20000000, 0, 0, _FILE, 0)
_ENTRY = struct.Struct("=II8xI4xiIII44x")
_LINKS = struct.Struct("=I")
_NAME = 24  # offset of attrreference_t within the entry
_BULK = None
if sys.platform == "darwin" and struct.calcsize("P") == 8:
    _BULK = getattr(ctypes.CDLL(None), "getattrlistbulk", None)
    if _BULK is not None:
        _BULK.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_uint64]
        _BULK.restype = ctypes.c_int


def tree(root: Path, limit: int) -> bytes | None:
    """Include every name, regular file and subdirectory under both media roots."""
    if _BULK is None:
        return None
    digest = hashlib.sha256(b"Mac media v1\0")
    pending = [os.fsencode(root / name) for name in ("images", "originals")]
    buf = ctypes.create_string_buffer(128 * 1024)
    try:
        while pending:
            path = pending.pop()
            fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                folder = os.fstat(fd)
                digest.update(path + b"\0")
                digest.update(repr((folder.st_dev, folder.st_ino, folder.st_mode, folder.st_ctime_ns)).encode())
                while count := _BULK(fd, _REQUEST, buf, len(buf), 0):
                    if count < 0 or count > limit:
                        return None
                    limit -= count
                    pos = 0
                    for _ in range(count):
                        size, common, files, offset, length, device, kind = _ENTRY.unpack_from(buf, pos)
                        if common != _COMMON or device != folder.st_dev or kind not in (1, 2):
                            return None
                        if kind == 1:  # VREG
                            if files != _FILE or _LINKS.unpack_from(buf, pos + _ENTRY.size)[0] != 1:
                                return None
                        elif files:  # VDIR
                            return None
                        start = _NAME + offset
                        end = start + length
                        fixed = _ENTRY.size + (12 if kind == 1 else 0)
                        if (pos + size > len(buf) or not fixed <= start <= fixed + 7
                                or length < 2 or end > size or buf[pos + end - 1] != b"\0"):
                            return None
                        # Bind each name to its metadata, ignoring alignment padding.
                        if kind == 2:
                            name = buf[pos + start:pos + end - 1]
                            if name in (b".", b"..") or b"/" in name or b"\0" in name:
                                return None
                            pending.append(os.path.join(path, name))
                            digest.update(buf[pos:pos + fixed])
                            digest.update(name)
                        elif start == fixed:
                            digest.update(buf[pos:pos + end])
                        else:
                            digest.update(buf[pos:pos + fixed])
                            digest.update(buf[pos + start:pos + end])
                        pos += size
                if os.fstat(fd).st_ctime_ns != folder.st_ctime_ns:
                    return None
            finally:
                os.close(fd)
    except (OSError, ValueError, struct.error):
        return None
    return digest.digest()
