"""SQLite 连接与表结构。

设计要点：
- 一份词表（entries），多档节目（programs）共用；
- 固定稿件按句编号（sentences.sentence_no，节目内唯一）；
- 更正单（tickets）携带改动明细（ticket_changes）与提交时逐句变音快照
  （ticket_sentence_previews），确认时据此逐条比对，做乐观并发控制；
- 写事务由服务层的进程内写锁串行化，配合 WAL，保证核算期间播报端读不阻塞。
"""
from __future__ import annotations

import sqlite3

from . import config

_SCHEMA = """
PRAGMA journal_mode=WAL;

CREATE TABLE IF NOT EXISTS programs (
    id           INTEGER PRIMARY KEY,
    code         TEXT NOT NULL UNIQUE,
    name         TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS entries (
    term         TEXT PRIMARY KEY,           -- 词条（原文片段）
    reading      TEXT NOT NULL,              -- 当前生效读法
    version      INTEGER NOT NULL DEFAULT 1, -- 每次更新/删除重建后递增
    updated_at   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sentences (
    id           INTEGER PRIMARY KEY,
    program_code TEXT NOT NULL,
    sentence_no  INTEGER NOT NULL,
    text         TEXT NOT NULL,
    UNIQUE (program_code, sentence_no)
);

CREATE TABLE IF NOT EXISTS tickets (
    id          INTEGER PRIMARY KEY,
    ticket_no   TEXT NOT NULL UNIQUE,
    status      TEXT NOT NULL CHECK (status IN ('previewed', 'confirmed', 'rejected')),
    note        TEXT,
    created_at  TEXT NOT NULL,
    confirmed_at TEXT,
    reject_reason TEXT,
    reject_diff TEXT        -- 被退回时的当前差异 JSON 快照
);

CREATE TABLE IF NOT EXISTS ticket_changes (
    id             INTEGER PRIMARY KEY,
    ticket_id      INTEGER NOT NULL REFERENCES tickets(id),
    op             TEXT NOT NULL CHECK (op IN ('add', 'update', 'delete')),
    term           TEXT NOT NULL,
    old_reading    TEXT,   -- 提交时已生效读法（add 时为 NULL）
    new_reading    TEXT,   -- 目标读法（delete 时为 NULL）
    old_version    INTEGER -- 提交时词条版本（add 时为 NULL）
);

CREATE TABLE IF NOT EXISTS ticket_sentence_previews (
    id              INTEGER PRIMARY KEY,
    ticket_id       INTEGER NOT NULL REFERENCES tickets(id),
    program_code    TEXT NOT NULL,
    sentence_no     INTEGER NOT NULL,
    old_reading     TEXT NOT NULL,
    new_reading     TEXT NOT NULL,
    old_tokens      TEXT NOT NULL, -- JSON
    new_tokens      TEXT NOT NULL  -- JSON
);

CREATE INDEX IF NOT EXISTS idx_sentences_program ON sentences(program_code);
CREATE INDEX IF NOT EXISTS idx_previews_ticket ON ticket_sentence_previews(ticket_id);
"""


def get_conn(db_path: str | None = None) -> sqlite3.Connection:
    path = db_path or config.DB_PATH
    conn = sqlite3.connect(path, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=30000")
    return conn


def init_db(db_path: str | None = None) -> None:
    """建表（幂等）。"""
    conn = get_conn(db_path)
    try:
        conn.executescript(_SCHEMA)
        conn.commit()
    finally:
        conn.close()
