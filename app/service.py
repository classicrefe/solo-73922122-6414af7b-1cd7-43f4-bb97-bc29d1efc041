"""业务服务层：词表维护、更正单提交/确认（乐观并发）、播报读句。

并发模型
--------
SQLite 单文件多连接，所有"写"操作（提交更正单、确认更正单）由进程内
``_write_lock`` 串行化，并各自在一个事务内完成；播报端走只读连接，WAL 模式下
不会被写事务阻塞——核算期间播报端始终读到同一份已生效词表。

确认语义（题面）
----------------
确认一张更正单时重新校验：
1. 改到的词条当前值仍与预览时相同（add：词条仍不存在；update/delete：当前
   生效读法 == 预览时的 old_reading）；
2. 变音明细逐句对得上（每句的 old/new 读法与当前重算结果一致，且没有漏掉
   新出现的变音句）。
两项都通过才在同一事务内落库生效；任何一项不通过则整单退回（status=
rejected 并保存当前差异），词表原样不动。互不冲突的其他更正单先办，本单
仍可确认（因为比对基于当前生效值，而不是基于提交先后）。
"""
from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timezone
from typing import Dict, List, Optional

from . import matching
from .db import get_conn

_write_lock = threading.RLock()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# ---------------------------------------------------------------- 种子数据

SEED_PROGRAMS = [
    ("news", "新闻早高峰"),
    ("traffic", "路况直播间"),
    ("life", "生活伴你行"),
    ("music", "音乐漫游"),
]

SEED_ENTRIES = {
    "长": "zhǎng",
    "银行": "yín háng",
}

SEED_SENTENCES = [
    ("news", 1, "长安街早高峰车流量大，请注意绕行。"),
    ("news", 2, "央行行长在金融街会见外宾。"),
    ("news", 3, "市民热线关注老旧小区改造进展。"),
    ("traffic", 1, "长安街与王府井路口临时管制。"),
    ("traffic", 2, "建国门桥至复兴门桥双向畅通。"),
    ("life", 1, "工商银行长安支行周末照常营业。"),
]


def seed_if_empty(db_path: Optional[str] = None) -> None:
    """首次启动幂等灌入演示数据；已有数据则不动。"""
    conn = get_conn(db_path)
    try:
        with _write_lock, conn:
            if conn.execute("SELECT COUNT(*) FROM programs").fetchone()[0] > 0:
                return
            conn.executemany(
                "INSERT INTO programs(code, name) VALUES (?, ?)", SEED_PROGRAMS
            )
            now = _now()
            conn.executemany(
                "INSERT INTO entries(term, reading, version, updated_at)"
                " VALUES (?, ?, 1, ?)",
                [(t, r, now) for t, r in SEED_ENTRIES.items()],
            )
            conn.executemany(
                "INSERT INTO sentences(program_code, sentence_no, text)"
                " VALUES (?, ?, ?)",
                SEED_SENTENCES,
            )
    finally:
        conn.close()


# ---------------------------------------------------------------- 内部工具

def _entries_map(conn: sqlite3.Connection) -> Dict[str, str]:
    return {
        r["term"]: r["reading"]
        for r in conn.execute("SELECT term, reading FROM entries")
    }


def _entry_row(conn: sqlite3.Connection, term: str) -> Optional[sqlite3.Row]:
    return conn.execute(
        "SELECT term, reading, version FROM entries WHERE term = ?", (term,)
    ).fetchone()


def _all_sentences(conn: sqlite3.Connection) -> List[sqlite3.Row]:
    return conn.execute(
        "SELECT program_code, sentence_no, text FROM sentences"
        " ORDER BY program_code, sentence_no"
    ).fetchall()


def _ticket_no(conn: sqlite3.Connection) -> str:
    n = conn.execute("SELECT COUNT(*) FROM tickets").fetchone()[0] + 1
    return f"TCK-{n:04d}"


def _tokens_dicts(text: str, entries: Dict[str, str]) -> List[dict]:
    return [
        {"surface": s, "reading": r} for s, r in matching.tokenize(text, entries)
    ]


def _preview_rows(
    conn: sqlite3.Connection, candidate: Dict[str, str]
) -> List[dict]:
    """对比当前生效词表与候选词表，返回所有读法发生变化的句子明细。"""
    current = _entries_map(conn)
    out: List[dict] = []
    for s in _all_sentences(conn):
        old_tokens = _tokens_dicts(s["text"], current)
        new_tokens = _tokens_dicts(s["text"], candidate)
        old_reading = " ".join(t["reading"] for t in old_tokens)
        new_reading = " ".join(t["reading"] for t in new_tokens)
        if old_reading != new_reading:
            out.append(
                {
                    "program_code": s["program_code"],
                    "sentence_no": s["sentence_no"],
                    "text": s["text"],
                    "old_reading": old_reading,
                    "new_reading": new_reading,
                    "old_tokens": old_tokens,
                    "new_tokens": new_tokens,
                }
            )
    return out


# ---------------------------------------------------------------- 提交更正单

class TicketError(Exception):
    def __init__(self, status_code: int, message: str):
        super().__init__(message)
        self.status_code = status_code
        self.message = message


def submit_ticket(changes: List[dict], note: Optional[str],
                  db_path: Optional[str] = None) -> dict:
    """编辑提交一批词条增删改，返回单号与所有变音句的新旧读法（预览快照）。"""
    # 1. 请求自身合法性
    seen: set[str] = set()
    for c in changes:
        term = c["term"].strip()
        if not term:
            raise TicketError(422, "词条不能为空")
        if term in seen:
            raise TicketError(422, f"同一单内词条重复：{term}")
        seen.add(term)
        if c["op"] in ("add", "update") and not (c.get("new_reading") or "").strip():
            raise TicketError(422, f"{term} 的 new_reading 不能为空")
        c["term"] = term

    conn = get_conn(db_path)
    try:
        with _write_lock, conn:
            current = _entries_map(conn)
            # 2. 与当前生效词表的一致性前置校验
            normalized: List[dict] = []
            for c in changes:
                op, term = c["op"], c["term"]
                row = _entry_row(conn, term)
                if op == "add":
                    if row is not None:
                        raise TicketError(
                            422, f"词条 {term} 已存在（当前读法：{row['reading']}），"
                                 "请改用 update"
                        )
                    normalized.append(
                        {"op": op, "term": term, "old_reading": None,
                         "new_reading": c["new_reading"].strip(),
                         "old_version": None}
                    )
                elif op == "update":
                    if row is None:
                        raise TicketError(422, f"词条 {term} 不存在，无法更新")
                    normalized.append(
                        {"op": op, "term": term, "old_reading": row["reading"],
                         "new_reading": c["new_reading"].strip(),
                         "old_version": row["version"]}
                    )
                else:  # delete
                    if row is None:
                        raise TicketError(422, f"词条 {term} 不存在，无法删除")
                    normalized.append(
                        {"op": op, "term": term, "old_reading": row["reading"],
                         "new_reading": None, "old_version": row["version"]}
                    )

            # 3. 在副本上套用改动，计算逐句变音预览
            candidate = matching.apply_changes(current, normalized)
            previews = _preview_rows(conn, candidate)

            # 4. 落库为 previewed 状态（快照：改动明细 + 逐句新旧读法）
            ticket_no = _ticket_no(conn)
            cur = conn.execute(
                "INSERT INTO tickets(ticket_no, status, note, created_at)"
                " VALUES (?, 'previewed', ?, ?)",
                (ticket_no, note, _now()),
            )
            ticket_id = cur.lastrowid
            conn.executemany(
                "INSERT INTO ticket_changes(ticket_id, op, term, old_reading,"
                " new_reading, old_version) VALUES (?, ?, ?, ?, ?, ?)",
                [(ticket_id, c["op"], c["term"], c["old_reading"],
                  c["new_reading"], c["old_version"]) for c in normalized],
            )
            conn.executemany(
                "INSERT INTO ticket_sentence_previews(ticket_id, program_code,"
                " sentence_no, old_reading, new_reading, old_tokens, new_tokens)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                [(ticket_id, p["program_code"], p["sentence_no"],
                  p["old_reading"], p["new_reading"],
                  json.dumps(p["old_tokens"], ensure_ascii=False),
                  json.dumps(p["new_tokens"], ensure_ascii=False))
                 for p in previews],
            )
            return _load_ticket(conn, ticket_id)
    finally:
        conn.close()


# ---------------------------------------------------------------- 确认更正单

def confirm_ticket(ticket_no: str, db_path: Optional[str] = None) -> dict:
    """确认更正单：词条值与逐句变音明细都对得上才生效，否则整单退回。"""
    conn = get_conn(db_path)
    try:
        with _write_lock:
            ticket = conn.execute(
                "SELECT * FROM tickets WHERE ticket_no = ?", (ticket_no,)
            ).fetchone()
            if ticket is None:
                raise TicketError(404, f"更正单不存在：{ticket_no}")
            if ticket["status"] != "previewed":
                raise TicketError(
                    409, f"更正单 {ticket_no} 当前状态为 {ticket['status']}，"
                         "只有待确认（previewed）的单子可以确认"
                )
            ticket_id = ticket["id"]
            changes = conn.execute(
                "SELECT * FROM ticket_changes WHERE ticket_id = ? ORDER BY id",
                (ticket_id,),
            ).fetchall()
            previews = conn.execute(
                "SELECT * FROM ticket_sentence_previews WHERE ticket_id = ?"
                " ORDER BY id",
                (ticket_id,),
            ).fetchall()

            current = _entries_map(conn)
            candidate = matching.apply_changes(current, [dict(c) for c in changes])

            # ---- 校验 1：改到的词条值是否仍与预览时相同 ----
            entry_diffs: List[dict] = []
            for c in changes:
                op, term = c["op"], c["term"]
                row = _entry_row(conn, term)
                if op == "add":
                    if row is not None:
                        entry_diffs.append({
                            "term": term, "op": op, "kind": "term_already_exists",
                            "expected": None,
                            "actual": row["reading"],
                        })
                else:
                    if row is None:
                        entry_diffs.append({
                            "term": term, "op": op, "kind": "term_missing",
                            "expected": c["old_reading"], "actual": None,
                        })
                    elif row["reading"] != c["old_reading"]:
                        entry_diffs.append({
                            "term": term, "op": op,
                            "kind": "value_changed",
                            "expected": c["old_reading"],
                            "actual": row["reading"],
                        })

            # ---- 校验 2：变音明细是否逐句对得上 ----
            sentence_diffs: List[dict] = []
            preview_index = {
                (p["program_code"], p["sentence_no"]): p for p in previews
            }
            # 2a. 快照里的每一句：old 必须等于当前生效读法，
            #     new 必须等于用候选词表重算的读法
            for p in previews:
                srow = conn.execute(
                    "SELECT text FROM sentences WHERE program_code = ?"
                    " AND sentence_no = ?",
                    (p["program_code"], p["sentence_no"]),
                ).fetchone()
                if srow is None:
                    sentence_diffs.append({
                        "program_code": p["program_code"],
                        "sentence_no": p["sentence_no"], "text": None,
                        "preview_old_reading": p["old_reading"],
                        "preview_new_reading": p["new_reading"],
                        "current_old_reading": None,
                        "current_new_reading": None,
                        "kind": "missing",
                    })
                    continue
                cur_old = matching.render_reading(srow["text"], current)
                cur_new = matching.render_reading(srow["text"], candidate)
                if cur_old != p["old_reading"]:
                    sentence_diffs.append({
                        "program_code": p["program_code"],
                        "sentence_no": p["sentence_no"], "text": srow["text"],
                        "preview_old_reading": p["old_reading"],
                        "preview_new_reading": p["new_reading"],
                        "current_old_reading": cur_old,
                        "current_new_reading": cur_new,
                        "kind": "old_changed",
                    })
                elif cur_new != p["new_reading"]:
                    sentence_diffs.append({
                        "program_code": p["program_code"],
                        "sentence_no": p["sentence_no"], "text": srow["text"],
                        "preview_old_reading": p["old_reading"],
                        "preview_new_reading": p["new_reading"],
                        "current_old_reading": cur_old,
                        "current_new_reading": cur_new,
                        "kind": "new_changed",
                    })
            # 2b. 不能漏掉当前重算出来、但快照里没有的变音句
            for s in _all_sentences(conn):
                key = (s["program_code"], s["sentence_no"])
                if key in preview_index:
                    continue
                cur_old = matching.render_reading(s["text"], current)
                cur_new = matching.render_reading(s["text"], candidate)
                if cur_old != cur_new:
                    sentence_diffs.append({
                        "program_code": s["program_code"],
                        "sentence_no": s["sentence_no"], "text": s["text"],
                        "preview_old_reading": None,
                        "preview_new_reading": None,
                        "current_old_reading": cur_old,
                        "current_new_reading": cur_new,
                        "kind": "newly_affected",
                    })

            diff = {"entry_diffs": entry_diffs,
                    "sentence_diffs": sentence_diffs}

            if entry_diffs or sentence_diffs:
                # 整单退回：只更新更正单状态与差异快照，词表一个字都不动
                conn.execute(
                    "UPDATE tickets SET status='rejected', reject_reason=?,"
                    " reject_diff=? WHERE id=?",
                    ("确认时校验未通过，词表未变更",
                     json.dumps(diff, ensure_ascii=False), ticket_id),
                )
                conn.commit()
                raise TicketError(409, json.dumps(
                    {"message": "确认校验未通过，更正单已退回，词表未变更",
                     "ticket_no": ticket_no, "diff": diff},
                    ensure_ascii=False,
                ))

            # ---- 两项都对得上：同一事务内生效 ----
            now = _now()
            for c in changes:
                op, term = c["op"], c["term"]
                if op == "add":
                    conn.execute(
                        "INSERT INTO entries(term, reading, version, updated_at)"
                        " VALUES (?, ?, 1, ?)", (term, c["new_reading"], now)
                    )
                elif op == "update":
                    conn.execute(
                        "UPDATE entries SET reading = ?, version = version + 1,"
                        " updated_at = ? WHERE term = ?",
                        (c["new_reading"], now, term),
                    )
                else:
                    conn.execute("DELETE FROM entries WHERE term = ?", (term,))
            conn.execute(
                "UPDATE tickets SET status='confirmed', confirmed_at=?"
                " WHERE id=?",
                (now, ticket_id),
            )
            conn.commit()
            return _load_ticket(conn, ticket_id)
    finally:
        conn.close()


# ---------------------------------------------------------------- 查询

def _load_ticket(conn: sqlite3.Connection, ticket_id: int) -> dict:
    ticket = conn.execute(
        "SELECT * FROM tickets WHERE id = ?", (ticket_id,)
    ).fetchone()
    changes = [
        dict(r) for r in conn.execute(
            "SELECT op, term, old_reading, new_reading, old_version"
            " FROM ticket_changes WHERE ticket_id = ? ORDER BY id", (ticket_id,)
        )
    ]
    previews = []
    for r in conn.execute(
        "SELECT * FROM ticket_sentence_previews WHERE ticket_id = ? ORDER BY id",
        (ticket_id,),
    ):
        previews.append({
            "program_code": r["program_code"],
            "sentence_no": r["sentence_no"],
            "text": _sentence_text(conn, r["program_code"], r["sentence_no"]),
            "old_reading": r["old_reading"],
            "new_reading": r["new_reading"],
            "old_tokens": json.loads(r["old_tokens"]),
            "new_tokens": json.loads(r["new_tokens"]),
        })
    diff = json.loads(ticket["reject_diff"]) if ticket["reject_diff"] else None
    return {
        "ticket_no": ticket["ticket_no"],
        "status": ticket["status"],
        "note": ticket["note"],
        "created_at": ticket["created_at"],
        "confirmed_at": ticket["confirmed_at"],
        "reject_reason": ticket["reject_reason"],
        "changes": changes,
        "affected_sentences": previews,
        "diff": diff,
    }


def _sentence_text(conn: sqlite3.Connection, program_code: str,
                   sentence_no: int) -> Optional[str]:
    row = conn.execute(
        "SELECT text FROM sentences WHERE program_code = ? AND sentence_no = ?",
        (program_code, sentence_no),
    ).fetchone()
    return row["text"] if row else None


def get_ticket(ticket_no: str, db_path: Optional[str] = None) -> dict:
    conn = get_conn(db_path)
    try:
        ticket = conn.execute(
            "SELECT * FROM tickets WHERE ticket_no = ?", (ticket_no,)
        ).fetchone()
        if ticket is None:
            raise TicketError(404, f"更正单不存在：{ticket_no}")
        return _load_ticket(conn, ticket["id"])
    finally:
        conn.close()


def list_entries(db_path: Optional[str] = None) -> List[dict]:
    conn = get_conn(db_path)
    try:
        return [
            dict(r)
            for r in conn.execute(
                "SELECT term, reading, version, updated_at FROM entries"
                " ORDER BY LENGTH(term) DESC, term"
            )
        ]
    finally:
        conn.close()


def list_programs(db_path: Optional[str] = None) -> List[dict]:
    conn = get_conn(db_path)
    try:
        return [dict(r) for r in conn.execute(
            "SELECT code, name FROM programs ORDER BY code")]
    finally:
        conn.close()


def _reading_payload(conn: sqlite3.Connection, row: sqlite3.Row) -> dict:
    entries = _entries_map(conn)
    tokens = _tokens_dicts(row["text"], entries)
    return {
        "program_code": row["program_code"],
        "sentence_no": row["sentence_no"],
        "text": row["text"],
        "reading": " ".join(t["reading"] for t in tokens),
        "tokens": tokens,
    }


def get_sentence_reading(program_code: str, sentence_no: int,
                         db_path: Optional[str] = None) -> dict:
    conn = get_conn(db_path)
    try:
        row = conn.execute(
            "SELECT program_code, sentence_no, text FROM sentences"
            " WHERE program_code = ? AND sentence_no = ?",
            (program_code, sentence_no),
        ).fetchone()
        if row is None:
            raise TicketError(
                404, f"稿件不存在：{program_code} 第 {sentence_no} 句"
            )
        return _reading_payload(conn, row)
    finally:
        conn.close()


def list_program_readings(program_code: str,
                          db_path: Optional[str] = None) -> List[dict]:
    conn = get_conn(db_path)
    try:
        prog = conn.execute(
            "SELECT code FROM programs WHERE code = ?", (program_code,)
        ).fetchone()
        if prog is None:
            raise TicketError(404, f"节目不存在：{program_code}")
        rows = conn.execute(
            "SELECT program_code, sentence_no, text FROM sentences"
            " WHERE program_code = ? ORDER BY sentence_no",
            (program_code,),
        ).fetchall()
        return [_reading_payload(conn, r) for r in rows]
    finally:
        conn.close()
