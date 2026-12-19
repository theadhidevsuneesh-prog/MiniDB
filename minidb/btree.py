"""A B+tree stored in pages. Keys are lists and compare element by element."""
import json
from bisect import bisect_left, bisect_right

from .pager import PAGE_SIZE

MAX_ENTRY = PAGE_SIZE // 4  # guarantees both halves of a split fit in a page


class BTree:
    def __init__(self, pager, root=None):
        self.pager = pager
        if root is None:
            root = pager.allocate()
            self._save(root, {"leaf": True, "k": [], "v": [], "next": None})
        self.root = root

    def _load(self, number):
        return json.loads(self.pager.read(number).rstrip(b"\0"))

    @staticmethod
    def _encode(node):
        return json.dumps(node, separators=(",", ":")).encode()

    def _save(self, number, node):
        self.pager.write(number, self._encode(node))

    def _leaf_for(self, key):
        number = self.root
        node = self._load(number)
        while not node["leaf"]:
            number = node["c"][bisect_right(node["k"], key)]
            node = self._load(number)
        return number, node

    def get(self, key):
        _, leaf = self._leaf_for(key)
        i = bisect_left(leaf["k"], key)
        return leaf["v"][i] if i < len(leaf["k"]) and leaf["k"][i] == key else None

    def scan(self, start=None):
        """Yield (key, value) pairs in order, from the first key >= start."""
        start = start or []
        _, leaf = self._leaf_for(start)
        i = bisect_left(leaf["k"], start)
        while True:
            yield from zip(leaf["k"][i:], leaf["v"][i:])
            if leaf["next"] is None:
                return
            leaf, i = self._load(leaf["next"]), 0

    def put(self, key, value):
        if len(self._encode([key, value])) > MAX_ENTRY:
            raise ValueError("row too large")
        split = self._insert(self.root, key, value)
        if split:  # keep the root page number stable: move the old root down
            separator, right = split
            left = self.pager.allocate()
            self.pager.write(left, self.pager.read(self.root))
            self._save(self.root, {"leaf": False, "k": [separator], "c": [left, right]})

    def _insert(self, number, key, value):
        node = self._load(number)
        if node["leaf"]:
            i = bisect_left(node["k"], key)
            if i < len(node["k"]) and node["k"][i] == key:
                node["v"][i] = value
            else:
                node["k"].insert(i, key)
                node["v"].insert(i, value)
        else:
            i = bisect_right(node["k"], key)
            split = self._insert(node["c"][i], key, value)
            if not split:
                return None
            node["k"].insert(i, split[0])
            node["c"].insert(i + 1, split[1])
        if len(self._encode(node)) <= PAGE_SIZE:
            self._save(number, node)
            return None
        return self._split(number, node)

    def _split(self, number, node):
        # Split by encoded size, not by count, since entries vary in length.
        sizes = [len(self._encode([k, node["v"][i] if node["leaf"] else 0]))
                 for i, k in enumerate(node["k"])]
        running, mid = 0, 0
        while running < sum(sizes) / 2:
            running += sizes[mid]
            mid += 1
        mid = min(max(mid, 1), len(sizes) - 1)
        right = self.pager.allocate()
        if node["leaf"]:
            separator = node["k"][mid]
            self._save(right, {"leaf": True, "k": node["k"][mid:], "v": node["v"][mid:], "next": node["next"]})
            node.update(k=node["k"][:mid], v=node["v"][:mid], next=right)
        else:
            separator = node["k"][mid]
            self._save(right, {"leaf": False, "k": node["k"][mid + 1:], "c": node["c"][mid + 1:]})
            node.update(k=node["k"][:mid], c=node["c"][:mid + 1])
        self._save(number, node)
        return separator, right

    def delete(self, key):
        """Remove a key. Underfull pages are left as they are."""
        number, leaf = self._leaf_for(key)
        i = bisect_left(leaf["k"], key)
        if i < len(leaf["k"]) and leaf["k"][i] == key:
            del leaf["k"][i], leaf["v"][i]
            self._save(number, leaf)
