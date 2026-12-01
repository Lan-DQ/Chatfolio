"""SQLite schema and short-lived, thread-local database transactions."""
from contextlib import contextmanager
import json
import sqlite3


SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
    account TEXT NOT NULL, wxid TEXT NOT NULL, title TEXT NOT NULL,
    PRIMARY KEY (account, wxid)
);
CREATE TABLE IF NOT EXISTS account_sources (
    account TEXT PRIMARY KEY, root TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS coverage (
    account TEXT NOT NULL, wxid TEXT NOT NULL, lower_bound INTEGER NOT NULL,
    upper_bound INTEGER NOT NULL, last_full INTEGER,
    PRIMARY KEY (account, wxid)
);
CREATE TABLE IF NOT EXISTS messages (
    account TEXT NOT NULL, wxid TEXT NOT NULL, id TEXT NOT NULL,
    sent_at INTEGER NOT NULL, day TEXT NOT NULL, server_id TEXT NOT NULL,
    fingerprint TEXT NOT NULL, version INTEGER NOT NULL, seq INTEGER NOT NULL,
    misses INTEGER NOT NULL DEFAULT 0, status TEXT NOT NULL DEFAULT 'present',
    PRIMARY KEY (account, id)
);
CREATE INDEX IF NOT EXISTS messages_chat_time ON messages(account, wxid, sent_at, id);
CREATE INDEX IF NOT EXISTS messages_chat_day ON messages(account, wxid, day);
CREATE INDEX IF NOT EXISTS messages_chat_seq ON messages(account, wxid, seq);
CREATE INDEX IF NOT EXISTS messages_server ON messages(account, wxid, server_id);
CREATE TABLE IF NOT EXISTS versions (
    seq INTEGER PRIMARY KEY, account TEXT NOT NULL, wxid TEXT NOT NULL, id TEXT NOT NULL,
    version INTEGER NOT NULL, sent_at INTEGER NOT NULL, observed_at INTEGER NOT NULL,
    status TEXT NOT NULL, action TEXT NOT NULL, text TEXT NOT NULL, body TEXT NOT NULL,
    UNIQUE (account, id, version)
);
CREATE INDEX IF NOT EXISTS versions_chat_seq ON versions(account, wxid, seq);
CREATE TABLE IF NOT EXISTS legacy_aliases (
    account TEXT NOT NULL, legacy_id TEXT NOT NULL, id TEXT NOT NULL, fingerprint TEXT NOT NULL,
    modern_id TEXT, PRIMARY KEY (account, legacy_id)
);
CREATE TABLE IF NOT EXISTS recall_links (
    account TEXT NOT NULL, wxid TEXT NOT NULL, target TEXT NOT NULL, notice_id TEXT NOT NULL,
    PRIMARY KEY (account, wxid, target, notice_id)
);
CREATE TABLE IF NOT EXISTS tracking (
    account TEXT NOT NULL, wxid TEXT NOT NULL, folder TEXT NOT NULL, start INTEGER NOT NULL,
    analysis_start INTEGER NOT NULL, paused INTEGER NOT NULL DEFAULT 0, cursor INTEGER,
    next_due INTEGER NOT NULL, last_sync INTEGER, analyzed_through INTEGER,
    analyzed_at INTEGER, last_error TEXT NOT NULL DEFAULT '', backfill_before INTEGER,
    PRIMARY KEY (account, wxid)
);
CREATE TABLE IF NOT EXISTS ai_batches (
    id INTEGER PRIMARY KEY, account TEXT NOT NULL, wxid TEXT NOT NULL, created_at INTEGER NOT NULL,
    through INTEGER NOT NULL, status TEXT NOT NULL DEFAULT 'pending', count INTEGER NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0, result TEXT, error TEXT,
    completed_at INTEGER, preview INTEGER NOT NULL DEFAULT 0, packed_layout INTEGER NOT NULL DEFAULT 0,
    origin TEXT
);
CREATE INDEX IF NOT EXISTS batches_status ON ai_batches(account, status, id);
CREATE TABLE IF NOT EXISTS ai_refs (
    batch INTEGER NOT NULL REFERENCES ai_batches(id), seq INTEGER NOT NULL REFERENCES versions(seq),
    sent_at INTEGER NOT NULL, PRIMARY KEY(batch, seq)
);
CREATE TABLE IF NOT EXISTS archive_ranges (
    account TEXT NOT NULL, path TEXT NOT NULL, wxid TEXT NOT NULL,
    start INTEGER NOT NULL, end INTEGER NOT NULL, cursor INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (account, path, wxid)
);
CREATE INDEX IF NOT EXISTS archive_history ON archive_ranges(account, wxid, start, end);
CREATE TABLE IF NOT EXISTS archive_attachments (
    account TEXT NOT NULL, message_id TEXT NOT NULL, version INTEGER NOT NULL,
    path TEXT NOT NULL, PRIMARY KEY(account, message_id, version, path)
);
"""

CURRENT = """SELECT v.*, s.title FROM messages m JOIN versions v ON m.seq=v.seq
JOIN sessions s ON s.account=m.account AND s.wxid=m.wxid"""
VERSIONS = """SELECT v.*, s.title FROM versions v
JOIN sessions s ON s.account=v.account AND s.wxid=v.wxid"""


def json_row(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'), default=str)


def decode(row):
    if row is None:
        return None
    fields = {key: row[key] for key in ('id', 'wxid', 'version', 'sent_at', 'observed_at',
                                       'status', 'action', 'text', 'title')}
    fields.update(json.loads(row['body']))
    return fields


class Database:
    def __init__(self, path):
        self.path = path
        with self.connect() as conn:
            conn.execute('PRAGMA journal_mode=WAL')
            conn.executescript(SCHEMA)
            fields = {row['name'] for row in conn.execute('PRAGMA table_info(ai_refs)')}
            if 'sent_at' not in fields:
                conn.execute('ALTER TABLE ai_refs ADD COLUMN sent_at INTEGER')
                conn.execute('UPDATE ai_refs SET sent_at=(SELECT sent_at FROM versions WHERE seq=ai_refs.seq)')
                conn.commit()
            conn.execute('CREATE INDEX IF NOT EXISTS ai_refs_time ON ai_refs(batch,sent_at,seq)')
            conn.execute('CREATE INDEX IF NOT EXISTS ai_refs_version ON ai_refs(seq,batch)')
            batch_fields = {row['name'] for row in conn.execute('PRAGMA table_info(ai_batches)')}
            for field in ('preview', 'packed_layout'):
                if field not in batch_fields:
                    conn.execute(f'ALTER TABLE ai_batches ADD COLUMN {field} INTEGER NOT NULL DEFAULT 0')
            if 'origin' not in batch_fields:
                conn.execute('ALTER TABLE ai_batches ADD COLUMN origin TEXT')
            try:
                conn.execute("CREATE VIRTUAL TABLE IF NOT EXISTS search_index "
                             "USING fts5(text, tokenize='trigram', content='')")
            except sqlite3.OperationalError:
                self.full_text = False
            else:
                self.full_text = True

    @contextmanager
    def connect(self, write=False):
        conn = sqlite3.connect(self.path, timeout=45)
        conn.row_factory = sqlite3.Row
        conn.execute('PRAGMA foreign_keys=ON')
        conn.execute('PRAGMA temp_store=FILE')
        try:
            if write:
                conn.execute('BEGIN IMMEDIATE')
            yield conn
            if write:
                conn.commit()
        except BaseException:
            if write:
                conn.rollback()
            raise
        finally:
            conn.close()
