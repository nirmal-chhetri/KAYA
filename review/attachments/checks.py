"""Offline attachment review. Run with -I and paths to Blueprint, then Audit.
Only the four reviewed blocks of the exact known Blueprint are evaluated.
No OCR, input, capture, native UI calls, third-party packages or network.
"""
import ast
import ctypes
import hashlib
import itertools
import json
from pathlib import Path
import re
import sys
from urllib.parse import urlparse

EXPECTED = (
    "1710f014b6a0ba34eae3629919498ebba286abeb808daf580fc59992db28db30",
    "cc8a0b73201b84b064c72a38224057d42f5d758640cdb6c37ad5e7d6d24324a8",
)
if len(sys.argv) != 3 or not sys.flags.isolated:
    raise SystemExit("Use python -I -X utf8 checks.py BLUEPRINT_PATH AUDIT_PATH")
print("Python", sys.version.split()[0], sys.platform, ctypes.sizeof(ctypes.c_void_p) * 8, "bit")
docs = []
for name, file, digest in zip(("Blueprint", "Audit"), sys.argv[1:], EXPECTED, strict=True):
    data = Path(file).read_bytes()
    if hashlib.sha256(data).hexdigest() != digest:
        raise SystemExit("Unrecognized input. Stopping before evaluation.")
    lines = data.decode("utf-8-sig").splitlines()
    docs.append(lines)
    print(name, len(lines), "lines", digest)
review = Path(__file__).resolve().parents[1]
manifest = json.loads((review / "snapshot.json").read_text("utf-8-sig"))
matching = sum(hashlib.sha256((review.parent / "docs" / k).read_bytes()).hexdigest() == v
               for k, v in manifest.items())
print("Original docs matching earlier snapshot", matching, "/", len(manifest))
if matching != len(manifest):
    raise SystemExit("Check the changed references.")
b, a = docs
blocks = {}
for i, line in enumerate(b):
    if line == chr(96) * 3 + "python":
        end = b.index(chr(96) * 3, i + 1)
        blocks[i + 2] = ast.parse("\n".join(b[i + 1:end]))
print("Python fences parsed", len(blocks), "at", sorted(blocks))

def evaluate(line):
    if line not in {209, 308, 452, 631}:
        raise ValueError("outside reviewed subset")
    ns = {}
    exec(compile(blocks[line], f"Blueprint-L{line}", "exec"), ns)
    return ns

print("\n01   Grammar checks. Presence counts use 0 or 1.")
grammar = evaluate(308)["compile_gbnf"]
def sample(mode="SMART_ASSIST", platform="win32", vision=False, n=3, e=1, s=1, m=0, fs=False):
    return grammar(mode=mode, platform=platform, vision_enabled=vision, n_uia=n,
                   n_editable=e, n_scrollable=s, m_ocr=m, fs_enabled=fs)

def graph(src):
    rules = dict(line.split(" ::= ", 1) for line in src.splitlines())
    seen, stack = set(), ["root"]
    while stack:
        key = stack.pop()
        if key in seen:
            continue
        seen.add(key)
        if key not in rules:
            continue
        bare = re.sub(r'"(?:\\.|[^"\\])*"|\[(?:\\.|[^\]\\])*\]', "", rules[key])
        stack.extend(re.findall(r"[a-z][a-z0-9-]*", bare))
    return rules, seen - rules.keys(), rules.keys() - seen

for uia, ocr in [(1, 1), (80, 100)]:
    counts = [(0, 0, 0)] + [(uia, e, s) for e, s in itertools.product((0, uia), repeat=2)]
    sizes, bad, leaks = [], 0, 0
    for mode, platform, v, (n, e, s), m, f in itertools.product(
        ("GUIDE", "SMART_ASSIST", "SCOPED_AUTO"), ("win32", "android"),
        (False, True), counts, (0, ocr), (False, True)
    ):
        src = sample(mode, platform, v, n, e, s, m, f)
        rules, missing, unused = graph(src)
        sizes.append(len(src.encode()))
        bad += int(bool(missing or unused))
        leaks += int((not v and "coord" in rules) or
                     (platform == "win32" and "swipe-cmd" in rules) or
                     (mode == "GUIDE" and bool({"fill-cmd", "type-cmd", "click-cmd", "fs-cmd"} & rules.keys())))
    print(f"N={uia}, M={ocr} | {len(sizes)} graphs | bad references/reachability {bad}"
          f" | mode/platform checks failed {leaks} | max bytes {max(sizes)}")
r = graph(sample())[0]
print("Fixture #1 button, #2 editor, #3 scroll region. Actual generated rules")
for key in ("uia-editable", "uia-scroll", "fill-cmd", "target"):
    print(" ", key, "=>", r[key])
print("Unknown mode 'guide' permits click grammar", "click-cmd" in graph(sample(mode="guide"))[0])
print("Windows lists recents", '"recents"' in r["key-name"])
print("Android with fs flag lists fs", "fs-cmd" in graph(sample(platform="android", fs=True))[0])

print("\n02   Voice. Text normalization only.")
voice = evaluate(209)
examples = ("Stop.", "STOP!", "Please, stop!", "ＳＴＯＰ！", "stop\u200b.", "stop the video",
            "click cancel", "don't stop", "pause", "stop\nnow", "please\tstop", "wait stop", "halt")
for word in examples:
    print(ascii(word), "=>", ascii(voice["normalize_voice_stop"](word)), voice["is_standalone_stop"](word))
print("\n03   Omnibox observations. No navigation.")
parse = evaluate(452)["parse_omnibox_url"]
for url in (None, "about:blank", "about:logins", "brave://wallet", "localhost:3000/login",
            "[::1]:8080", "example.org:99999", "view-source:https://accounts.example.org/signin",
            "https://portal.example/#/login", "https://portal.example/author", "https://bücher.example/",
            "https://xn--bcher-kva.example/", "https://guest@example.org/"):
    print(ascii(url), "=>", ascii(parse(url)))
p = urlparse("https://about:blank")
print("v11 prefixed about:blank, hostname", p.hostname)
try:
    print(p.port)
except ValueError:
    print("Only the port read here raises ValueError.")

print("\n04   ctypes layout only. No OS calls.")
structs = evaluate(631)
for k in ("RAWINPUTHEADER", "RAWMOUSE", "RAWKEYBOARD", "RAWINPUT"):
    print(k, ctypes.sizeof(structs[k]))
print("RAWMOUSE.usButtonFlags offset", structs["RAWMOUSE"].usButtonFlags.offset)
print("One-pixel window at norm 1000, old/new offsets", max(1, 1 - 1), max(0, 1 - 1))
for divisor in (65535, 65536):
    errors = sum(((x + 1920) * 65536 + 32768) // 3840 * 3840 // divisor - 1920 != x
                 for x in range(-1920, 1920))
    print("Ideal floor inverse", divisor, "errors of 3840", errors)
print("Distinct positions from 0..1000 across 3840 pixels", len({round(x / 1000 * 3839) for x in range(1001)}))

print("\n05   Budget arithmetic. Estimates are not measurements.")
for col, label in enumerate(("Unoptimized", "Qt", "Native"), 2):
    pairs = [tuple(map(int, line.split("|")[col].strip().split("–"))) for line in b[16:26]]
    def total(values):
        return tuple(map(sum, zip(*values)))
    print(label, "MB, all published intervals", total(pairs), "without OCR", total(pairs[:6] + pairs[7:]))
mib = 1024**2
for w, h, copies in [(1920, 1080, 2), (1920, 1080, 4), (3840, 2160, 2), (1080, 2400, 1), (540, 1200, 1)]:
    print(f"{copies} x {w}x{h} BGRA or ARGB {w*h*4*copies/mib:.3f} MiB")
print(f"15s to 1.5s 16kHz mono float32 payload difference {13.5 * 16000 * 4 / mib:.3f} MiB")
print("4B analytical state MiB", 24 * (32 * 128**2 + 3 * 8192) * 4 / mib)
print("4B analytical q8_0 KV MiB", 2 * 8 * 8192 * 4 * 256 * (34/32) / mib)
base = 2806 + 696 + 136 + 910
print("B132 component subtotal MiB", base, "plus 1 state", base + 50.25, "plus 8 alone", base + 8 * 50.25,
      "plus 32 alone", base + 32 * 50.25)
for w, h in [(384, 384), (540, 1200), (1280, 720), (1920, 1080)]:
    print(w, h, "32px visual grid, ties even vs up",
          round(w/32)*round(h/32), (w+16)//32 * ((h+16)//32))
for patches in (3520, 3680):
    print(patches, f"one 16-head fp16 square tensor {16 * patches**2 * 2 / mib:.3f} MiB")
for speed in (64, 82):
    print(speed, "tokens/s, 96 generated tokens alone ms", round(96000 / speed))
for n in (10, 29, 100):
    print(n, f"independent trials with zero failures, 95% one-sided upper bound {1-0.05**(1/n):.4%}")
print("B778 vs B846 with an immediate callback, retry shortfall in ms",
      int(re.search(r"= (\d+)L", b[777])[1]) - int(re.search(r"delay\((\d+)L", b[845])[1]))
print("Q8_0 K + F16 V analytical KV MiB", 8 * 8192 * 4 * 256 * (34/32 + 2) / mib)
print("F16 K + F16 V analytical KV MiB", 8 * 8192 * 4 * 256 * 4 / mib)
print("Audit unresolved citation markers", sum(len(re.findall(r"\[cite:[^\]]+\]", line)) for line in a))
