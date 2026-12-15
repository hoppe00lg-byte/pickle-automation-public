#!/usr/bin/env python3
"""GitHub Actions 러너(Python 3.11)에서 죽는 문법을 미리 잡는다.

  python3 tests/test_py311_compat.py

3.12 부터 f-string 식 안에 역슬래시를 쓸 수 있지만(PEP 701), 러너는 3.11 이라
식 안에 역슬래시가 들어간 f-string 한 줄이 SyntaxError 로 워크플로를 통째로 세운다
(2026-12-11 실패: run 48770976422). 로컬이 3.12 라 compile 로는 안 잡혀서 여기서 검사한다.
"""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# f"..." / f'...' 안의 { ... } 에 역슬래시가 있는 줄
PAT = re.compile(r"""f(["'])(?:(?!\1).)*?(?<!\\)\{(?:(?!\}).)*?\\(?:(?!\}).)*?\}""")

bad = []
for path in sorted(list((ROOT / "scripts").glob("*.py")) + list((ROOT / "tests").glob("*.py"))):
    for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if PAT.search(line):
            bad.append(f"{path.relative_to(ROOT)}:{n}: {line.strip()[:110]}")

for b in bad:
    print("  ✗ 3.11 에서 SyntaxError:", b)
print("검사:", "OK" if not bad else f"FAIL ({len(bad)}줄)")
raise SystemExit(0 if not bad else 1)
