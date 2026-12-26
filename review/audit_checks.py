"""Reproduce the AutoControl snapshot and arithmetic checks. Stdlib, no OS automation.
Run python review/audit_checks.py [optional path to the original docs directory].
Only reads files and writes its report to standard output.
"""
from pathlib import Path
import hashlib
import math
import json
import re
import sys

here = Path(__file__).resolve().parent
docs = Path(sys.argv[1]).resolve() if len(sys.argv)>1 else here.parent / "docs"
hashes = json.loads((here/"snapshot.json").read_text(encoding="utf8"))
names = sorted(p.name for p in docs.glob("*.md"))
if names != sorted(hashes):
    raise SystemExit("Snapshot file list differs, check source references.")
lines = {}
paper_ids = set()
refs = 0
for name in names:
    data = (docs/name).read_bytes()
    if hashlib.sha256(data).hexdigest() != hashes[name]:
        raise SystemExit(f"Snapshot changed: {name}")
    doc = data.decode("utf-8-sig")
    lines[name[:2]] = doc.splitlines()
    paper_ids.update(re.findall(r"\b(\d{4}\.\d{5})(?:v\d+)?\b",doc))
    for link in re.findall(r"\]\((\./[^)#]+)", doc):
        if not (docs/link).is_file():
            raise SystemExit(f"Broken relative path: {name} / {link}")
        refs += 1
papers = json.loads((here/"paper_metadata.json").read_text(encoding="utf8"))
assert len(papers)==len(paper_ids)==33
assert {p["id"].split("v")[0] for p in papers}==paper_ids
print("Snapshot OK:", len(names), "documents,", sum(map(len,lines.values())), "lines,", refs, "relative file references,", len(papers), "unique arXiv IDs")
for name in names:
    print(f'{name:54} {len(lines[name[:2]]):4} lines')
print("Unescaped table pipe candidates (heuristic, including code spans)")
for key,doc in lines.items():
    table_columns=None
    for n,row in enumerate(doc,1):
        if not row.startswith("|"):
            table_columns=None
            continue
        count=len(re.findall(r"(?<!\\)\|", row))-1
        if table_columns is None:
            table_columns=count
        if count!=table_columns:
            print(f"  {key}:{n} header {table_columns}, row {count}")

states=set()
transitions=set()
for line in lines['10'][122:154]:
    m=re.match(r"\s*(\w+) --> (\w+)",line)
    if m:
        transitions.add(m.groups())
        states.update(m.groups())
declared={m.group(1) for line in lines["11"][156:169] if (m:=re.search(r'^\s+([A-Z_0-9]+) = ',line))}
print("Mermaid edges",len(transitions),"diagram states",len(states),"enum states",len(declared))
print("SUSPENDED_GAME in enum:",'SUSPENDED_GAME' in declared)
for dest in ["LISTENING","HALTED"]:
    missing={s for s in states if s not in ('IDLE','LISTENING','HALTED') and (s,dest) not in transitions}
    print("Active states without an explicit edge to",dest,sorted(missing))
print("Halt and PTT may be intended as global transitions. No runtime behavior is inferred.")
print("Original pure arithmetic and example predicates:")
def mcnemar(b,c):
    n=b+c
    return min(1.0,2*sum(math.comb(n,i) for i in range(min(b,c)+1))/2**n)
for b,c in [(2,0),(3,1),(4,2),(10,0),(20,10)]:
    print(f"Exact two-sided McNemar ({b},{c}) p={mcnemar(b,c):.6g}")
for n in [10,50,100,200,299,2995]:
    print(f"n={n} independent trials, zero observed failures: one-sided 95% upper {100*(1-.05**(1/n)):.4f}%, chance of at least one >population P99 {100*(1-.99**n):.2f}%")
print("All-success 12 independent actions at .85 each",round(.85**12,5))
print("At least one slow event among 6 independent steps at 5% per step",round(1-.95**6,5))
print("2B file budget at 2.2 decimal GB, indicative MB left",2200-1280-671)
for layers,heads,context in [(8,4,8192),(6,2,4096)]:
    # 1 byte per element, ignoring quantization block overhead and recurrent memory
    print("Full-attention-only K+V at ideal 1 byte per element in MiB",2*layers*heads*256*context/2**20)
print("Input grids at 32-px effective stride, excluding delimiters, illustrative dimensions")
for width,height in [(1280,704),(1280,736),(384,384),(544,1216)]:
    print(width,height,width//32*(height//32))
for w,h in [(1920,1080),(3840,2160)]:
    print(f"{w}x{h} BGRA x30 frames/s, payload {w*h*4*30/2**20:.2f} MiB/s")
print("AC, illustrative MiB free after resident 4B, before other changes",5550-4200)
print("OCR + Brave UIA if serialized",round(156+26.3,1),"ms")
print("Observed OCR words reported above the DSL cap",115-100)
print("18 tokens at 110 ms required tok/s",round(18/.110,2))
print("Nominal full 256-token recovery budget in 2.5s, decode-only tok/s",256/2.5)
print("AEP 8 x 26 ms observation cost",8*26,"ms")
print("3 x maximum legal wait, ms",3*2000)
print("4ms inter-character delays, 400 codepoints",399*4,"ms")
print("Reported Malva silent wrong behavior subset per confirmed failure",round(119/335,4))
print("These are count checks, bounds or hypothetical scenarios, not runtime benchmarks.")
