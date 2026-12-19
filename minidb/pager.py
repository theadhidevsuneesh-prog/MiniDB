"""Fixed-size pages with atomic commits through a redo journal."""
import os
import struct
import zlib

PAGE_SIZE = 4096
MAGIC = b"MDBW"


class Pager:
    def __init__(self, path):
        self.path = path
        self.wal_path = path + ".wal"
        self._recover()
        self.file = open(path, "r+b" if os.path.exists(path) else "w+b")
        self.file.seek(0, os.SEEK_END)
        self.committed_pages = self.file.tell() // PAGE_SIZE
        self.page_count = self.committed_pages
        self.dirty = {}

    def read(self, number):
        if number in self.dirty:
            return self.dirty[number]
        self.file.seek(number * PAGE_SIZE)
        return self.file.read(PAGE_SIZE)

    def write(self, number, data):
        if len(data) > PAGE_SIZE:
            raise ValueError("page overflow")
        self.dirty[number] = data.ljust(PAGE_SIZE, b"\0")

    def allocate(self):
        self.page_count += 1
        return self.page_count - 1

    def snapshot(self):
        return dict(self.dirty), self.page_count

    def restore(self, snapshot):
        self.dirty, self.page_count = dict(snapshot[0]), snapshot[1]

    def rollback(self):
        self.restore(({}, self.committed_pages))

    def commit(self):
        if not self.dirty:
            return
        body = b"".join(struct.pack("<I", n) + d for n, d in sorted(self.dirty.items()))
        # 1. Make the journal durable. From this point the commit survives a crash.
        with open(self.wal_path, "wb") as wal:
            wal.write(MAGIC + struct.pack("<II", len(self.dirty), zlib.crc32(body)) + body)
            wal.flush()
            os.fsync(wal.fileno())
        # 2. Apply it to the database file, then drop the journal.
        self._apply(self.file, self.dirty)
        os.remove(self.wal_path)
        self.committed_pages = self.page_count
        self.dirty = {}

    @staticmethod
    def _apply(file, pages):
        for number, data in sorted(pages.items()):
            file.seek(number * PAGE_SIZE)
            file.write(data)
        file.flush()
        os.fsync(file.fileno())

    def _recover(self):
        """Replay a complete journal; throw away a half-written one."""
        if not os.path.exists(self.wal_path):
            return
        with open(self.wal_path, "rb") as wal:
            raw = wal.read()
        if len(raw) >= 12 and raw[:4] == MAGIC:
            count, crc = struct.unpack_from("<II", raw, 4)
            body = raw[12:]
            size = 4 + PAGE_SIZE
            if len(body) == count * size and zlib.crc32(body) == crc:
                pages = {struct.unpack_from("<I", body, i)[0]: body[i + 4:i + size]
                         for i in range(0, len(body), size)}
                with open(self.path, "r+b" if os.path.exists(self.path) else "w+b") as db:
                    self._apply(db, pages)
        os.remove(self.wal_path)

    def close(self):
        self.file.close()
