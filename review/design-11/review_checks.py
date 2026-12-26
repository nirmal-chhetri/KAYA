"""Offline checks for the AutoControl design review. No capture, input or external packages.
Python 3.12+. Accepts an optional path to the reviewed Markdown snapshot.
These are specification checks and illustrations. No AutoControl runtime is called.
"""
import ctypes as c
import hashlib
import itertools
import json
import re
import sys
from pathlib import Path
from urllib.parse import urlparse

source = Path(sys.argv[1] if len(sys.argv) > 1 else
              r"D:\PP\AutoControl\docs\11-system-and-subsystem-design.md")
data = source.read_bytes()
digest = hashlib.sha256(data).hexdigest()
print("Document SHA-256", digest)
if digest != "f1c297bfdeb14c30ddc734ff4029c18f30e6915d31f6fc1962b00fc48a9fe673":
    print("WARNING: document changed. Check all references before interpreting output.")
doc = data.decode("utf-8-sig")
rows = re.findall(r"^\| `(\d+)` \| `(\w+)` \| `(uint32|uint64|int64)` \|", doc, re.M)
types = {"uint32": c.c_uint32, "uint64": c.c_uint64, "int64": c.c_int64}


class Shm(c.Structure):
    _fields_ = [(name, types[kind]) for offset, name, kind in rows]


assert len(rows) == 19 and c.sizeof(Shm) == 128
assert all(getattr(Shm, name).offset == int(offset) for offset, name, kind in rows)
print("Shared memory", len(rows), "fields, all offsets match, bytes", c.sizeof(Shm))
print("Magic in little-endian byte order", (0x41435348).to_bytes(4, "little"))

# Assume the nearest normalized integer on the inverse, and Python rounding.
for w in (1, 384, 1080, 1920, 3840):
    def project(norm):
        return round(norm / 1000 * max(1, w - 1))

    err = [abs(x - project(round(x * 1000 / (w - 1)))) for x in range(w)] if w > 1 else [0]
    print("Width", w, "endpoint", project(1000), "pixels with round-trip loss",
          sum(d > 0 for d in err), "max error", max(err))

# Arithmetic only, no claim about the actual OS input pipeline.
for width in (1920, 3840, 5760):
    assert all(((x * 65536 + 32768) // width) * width // 65536 == x for x in range(width))
print("Physical to absolute and assumed floor inverse passed for 1920, 3840 and 5760")

cases = list(itertools.product((0, 1), (0, 1), (0, 1), (0, 1), (0, 1),
                               ("guide", "smart", "scoped")))
valid = [v for v in cases if v[1] <= v[0]]
print("Presence combinations", len(cases), "reachable", len(valid),
      "merged non-Guide modes", len({(*v[:-1], v[-1] == "guide") for v in valid}))
# A lower bound independent of vocabulary size, assuming lossless tokenization.
print("400 lowercase characters need", round(400 * 4.700439718, 1),
      "bits of information in the worst case, vs 18 tokens at 20 bits each =", 18 * 20)
print("400 codepoints, 399 inter-character gaps at 4 ms =", 399 * 4, "ms")
print("BGRA 1080p double buffer MiB", round(1920*1080*4*2 / 2**20, 2))
print("400 ms provider deadline minus 250 ms caller deadline =", 400-250, "ms")
print("Example drift begins at +1 ms, last suppressed tick +40, first allowed +50, delay", 50-1)
print("Illustrative zero misses in 200 independent trials, one-sided 95% upper rate",
      round(1 - 0.05**(1 / 200), 5))
print("Duplicate JSON field count", len(json.loads('{"path":"A","path":"B"}', object_pairs_hook=list)),
      "default decoded field count", len(json.loads('{"path":"A","path":"B"}')))
print("Normalized '#' hostname", urlparse("https://#").hostname)
print("Counterexample predicates, not live OS tests")
fg_pid, hit_pid, obs_pid = 23, 23, 23
obs_hwnd, fg_hwnd = 101, 102
print("PID checks pass", fg_pid == hit_pid == obs_pid, "same foreground HWND", fg_hwnd == obs_hwnd)
# L475, compare two different modal records against a single hardware timestamp.
print("Timestamp predicate results for different presses on two same-epoch modals",
      [press > 900 + 50 and abs(press - 1000) <= 100 for press in (1001, 1070)])
# L275: a second halt arrives before w_ep is read.
handled_epoch, w_ep, current_epoch = 4, 5, 5
print("New halt since last handled", handled_epoch != current_epoch,
      "re-signal predicate", w_ep != current_epoch)

