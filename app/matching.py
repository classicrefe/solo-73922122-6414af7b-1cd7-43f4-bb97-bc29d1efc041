"""逐句改音匹配引擎。

规则（题面）：每句按原文从左到右匹配，每处取最长词条，未匹配的字原样保留。

- 输入：原文 text 与当前生效词条字典 {term: reading}；
- 从位置 i 开始，在所有以 text[i] 开头、且能与原文对应位置完全匹配的词条里
  取长度最长者命中；没有任何词条命中则该字原样保留，前进 1；
- 标点/空格等单字同样原样保留（它们不会出现在词条里）。
"""
from __future__ import annotations

from typing import Dict, List, Tuple


def tokenize(text: str, entries: Dict[str, str]) -> List[Tuple[str, str]]:
    """返回 [(surface 原文片段, reading 读法), ...]，顺序与原文一致。"""
    tokens: List[Tuple[str, str]] = []
    i = 0
    n = len(text)
    # 预建首字索引，长句时避免每次扫描全量词表
    by_first: Dict[str, List[str]] = {}
    for term in entries:
        by_first.setdefault(term[0], []).append(term)
    for terms in by_first.values():
        terms.sort(key=len, reverse=True)

    while i < n:
        ch = text[i]
        best: str | None = None
        for term in by_first.get(ch, ()):
            end = i + len(term)
            if end <= n and text[i:end] == term:
                best = term  # 已按长度降序，首个命中即最长
                break
        if best is None:
            tokens.append((ch, ch))
            i += 1
        else:
            tokens.append((best, entries[best]))
            i += len(best)
    return tokens


def render_reading(text: str, entries: Dict[str, str]) -> str:
    """整句读法：各片段读法以空格连接。"""
    return " ".join(reading for _, reading in tokenize(text, entries))


def apply_changes(
    entries: Dict[str, str],
    changes: List[dict],
) -> Dict[str, str]:
    """在词条字典副本上套用 add/update/delete，返回新字典（不修改入参）。"""
    candidate = dict(entries)
    for ch in changes:
        op, term, new_reading = ch["op"], ch["term"], ch.get("new_reading")
        if op == "add":
            candidate[term] = new_reading
        elif op == "update":
            candidate[term] = new_reading
        else:  # delete
            candidate.pop(term, None)
    return candidate
