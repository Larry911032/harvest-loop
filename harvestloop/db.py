"""SQLite 資料庫。一個檔案就是全部資料，備份只要複製檔案。

金額一律用整數（新台幣元），不用小數，避免對帳差一塊錢。
"""

from __future__ import annotations

import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS shops (
  id INTEGER PRIMARY KEY, slug TEXT NOT NULL UNIQUE, name TEXT NOT NULL,
  email TEXT NOT NULL UNIQUE, password_hash TEXT NOT NULL, is_admin INTEGER NOT NULL DEFAULT 0,
  bank_name TEXT NOT NULL DEFAULT '', bank_account TEXT NOT NULL DEFAULT '',
  shipping_fee INTEGER NOT NULL DEFAULT 0, free_over INTEGER NOT NULL DEFAULT 0,
  line_secret TEXT NOT NULL DEFAULT '', next_no INTEGER NOT NULL DEFAULT 1001,
  plan TEXT NOT NULL DEFAULT 'free', plan_until TEXT, referral_code TEXT NOT NULL UNIQUE,
  referred_by INTEGER REFERENCES shops(id), created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS sessions (
  token_hash TEXT PRIMARY KEY, shop_id INTEGER NOT NULL REFERENCES shops(id), expires_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS products (
  id INTEGER PRIMARY KEY, shop_id INTEGER NOT NULL REFERENCES shops(id), name TEXT NOT NULL,
  aliases TEXT NOT NULL DEFAULT '', price INTEGER NOT NULL CHECK (price >= 0), unit TEXT NOT NULL DEFAULT '盒',
  stock INTEGER CHECK (stock IS NULL OR stock >= 0), max_qty INTEGER NOT NULL DEFAULT 20,
  active INTEGER NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS customers (
  id INTEGER PRIMARY KEY, shop_id INTEGER NOT NULL REFERENCES shops(id), name TEXT NOT NULL,
  phone TEXT, address TEXT NOT NULL DEFAULT '', token TEXT NOT NULL UNIQUE,
  opt_out INTEGER NOT NULL DEFAULT 0, invited_at TEXT, created_at TEXT NOT NULL, UNIQUE (shop_id, phone));
CREATE TABLE IF NOT EXISTS messages (
  id INTEGER PRIMARY KEY, shop_id INTEGER NOT NULL REFERENCES shops(id), external_id TEXT NOT NULL,
  source TEXT NOT NULL, sender TEXT NOT NULL DEFAULT '', body TEXT NOT NULL, intent TEXT NOT NULL,
  last5 TEXT NOT NULL DEFAULT '', status TEXT NOT NULL, created_at TEXT NOT NULL, UNIQUE (shop_id, external_id));
CREATE TABLE IF NOT EXISTS orders (
  id INTEGER PRIMARY KEY, shop_id INTEGER NOT NULL REFERENCES shops(id),
  customer_id INTEGER REFERENCES customers(id), message_id INTEGER REFERENCES messages(id),
  code TEXT, token TEXT NOT NULL UNIQUE, status TEXT NOT NULL DEFAULT 'draft'
    CHECK (status IN ('draft','awaiting','paid','shipped','cancelled','refunded')),
  source TEXT NOT NULL, sender TEXT NOT NULL DEFAULT '', name TEXT NOT NULL DEFAULT '',
  phone TEXT NOT NULL DEFAULT '', address TEXT NOT NULL DEFAULT '',
  delivery TEXT NOT NULL DEFAULT 'home' CHECK (delivery IN ('home','pickup')),
  last5 TEXT NOT NULL DEFAULT '', ship_date TEXT NOT NULL DEFAULT '', note TEXT NOT NULL DEFAULT '',
  flags TEXT NOT NULL DEFAULT '[]', parser TEXT NOT NULL DEFAULT '',
  subtotal INTEGER NOT NULL DEFAULT 0, shipping INTEGER NOT NULL DEFAULT 0, total INTEGER NOT NULL DEFAULT 0,
  reminders INTEGER NOT NULL DEFAULT 0, reminded_at TEXT, tracking TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL, confirmed_at TEXT, paid_at TEXT, shipped_at TEXT, closed_at TEXT);
CREATE UNIQUE INDEX IF NOT EXISTS order_code ON orders (shop_id, code) WHERE code IS NOT NULL;
CREATE INDEX IF NOT EXISTS order_status ON orders (shop_id, status);
CREATE TABLE IF NOT EXISTS order_items (
  order_id INTEGER NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
  product_id INTEGER NOT NULL REFERENCES products(id), name TEXT NOT NULL, price INTEGER NOT NULL,
  qty INTEGER NOT NULL, PRIMARY KEY (order_id, product_id));
CREATE TABLE IF NOT EXISTS invoices (
  id INTEGER PRIMARY KEY, shop_id INTEGER NOT NULL REFERENCES shops(id), code TEXT NOT NULL UNIQUE,
  plan TEXT NOT NULL, days INTEGER NOT NULL, amount INTEGER NOT NULL, last5 TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open','paid','void')), created_at TEXT NOT NULL, paid_at TEXT);
CREATE TABLE IF NOT EXISTS deposits (
  id INTEGER PRIMARY KEY, ledger TEXT NOT NULL, fingerprint TEXT NOT NULL, day TEXT NOT NULL,
  amount INTEGER NOT NULL CHECK (amount > 0), last5 TEXT NOT NULL DEFAULT '', memo TEXT NOT NULL DEFAULT '',
  source TEXT NOT NULL DEFAULT 'bank', state TEXT NOT NULL DEFAULT 'open' CHECK (state IN ('open','matched','ignored')),
  hold INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL, UNIQUE (ledger, fingerprint));
CREATE TABLE IF NOT EXISTS allocations (
  id INTEGER PRIMARY KEY, deposit_id INTEGER NOT NULL REFERENCES deposits(id),
  order_id INTEGER REFERENCES orders(id), invoice_id INTEGER REFERENCES invoices(id),
  amount INTEGER NOT NULL CHECK (amount > 0), mode TEXT NOT NULL,
  CHECK ((order_id IS NULL) <> (invoice_id IS NULL)));
CREATE TABLE IF NOT EXISTS images (
  id INTEGER PRIMARY KEY, shop_id INTEGER NOT NULL REFERENCES shops(id), fingerprint TEXT NOT NULL,
  jpeg BLOB NOT NULL, created_at TEXT NOT NULL, UNIQUE (shop_id, fingerprint));
CREATE TABLE IF NOT EXISTS claims (
  id INTEGER PRIMARY KEY, shop_id INTEGER NOT NULL REFERENCES shops(id), image_id INTEGER, fingerprint TEXT NOT NULL,
  order_id INTEGER REFERENCES orders(id), amount INTEGER NOT NULL, last5 TEXT NOT NULL, to_last5 TEXT NOT NULL,
  day TEXT NOT NULL, serial TEXT NOT NULL, failed INTEGER NOT NULL DEFAULT 0,
  state TEXT NOT NULL DEFAULT 'open' CHECK (state IN ('open','closed')), created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS lessons (
  shop_id INTEGER NOT NULL REFERENCES shops(id), word TEXT NOT NULL, product_id INTEGER NOT NULL REFERENCES products(id),
  times INTEGER NOT NULL DEFAULT 1, state TEXT NOT NULL DEFAULT 'new' CHECK (state IN ('new','accepted','rejected')),
  PRIMARY KEY (shop_id, word, product_id));
CREATE TABLE IF NOT EXISTS articles (
  id INTEGER PRIMARY KEY, title TEXT NOT NULL, body TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS tickets (
  id INTEGER PRIMARY KEY, shop_id INTEGER NOT NULL REFERENCES shops(id), question TEXT NOT NULL,
  state TEXT NOT NULL CHECK (state IN ('bot','open','replied','fixing','done')), article TEXT NOT NULL DEFAULT '',
  context TEXT NOT NULL DEFAULT '', draft TEXT NOT NULL DEFAULT '', issue_no INTEGER, unread INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS ticket_notes (
  id INTEGER PRIMARY KEY, ticket_id INTEGER NOT NULL REFERENCES tickets(id), who TEXT NOT NULL, body TEXT NOT NULL,
  at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS invites (
  token_hash TEXT PRIMARY KEY, shop_id INTEGER NOT NULL REFERENCES shops(id), expires_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS api_tokens (
  token_hash TEXT PRIMARY KEY, shop_id INTEGER NOT NULL REFERENCES shops(id), kind TEXT NOT NULL, created_at TEXT NOT NULL,
  used_at TEXT);
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY, shop_id INTEGER NOT NULL, order_id INTEGER, kind TEXT NOT NULL,
  detail TEXT NOT NULL DEFAULT '', at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS event_order ON events (order_id);
"""


# 舊版資料庫升級時補上的欄位：(表, 欄位, 型別)
NEW_COLUMNS = [("messages", "image_id", "INTEGER"), ("shops", "last_import_at", "TEXT"),
               ("orders", "unknown", "TEXT NOT NULL DEFAULT '[]'"),
               ("orders", "unclear", "TEXT NOT NULL DEFAULT '[]'"), ("orders", "needs_help", "INTEGER NOT NULL DEFAULT 0"),
               ("orders", "keep", "TEXT NOT NULL DEFAULT ''"), ("orders", "date_is", "TEXT NOT NULL DEFAULT ''"),
               ("sessions", "easy", "INTEGER NOT NULL DEFAULT 0")]


def default_path() -> str:
    return os.getenv("HARVEST_DB", "harvestloop.db")


def connect(path: str | None = None) -> sqlite3.Connection:
    path = path or default_path()
    if path != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, isolation_level=None, check_same_thread=False, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init(conn: sqlite3.Connection) -> None:
    conn.execute("PRAGMA journal_mode = WAL")
    conn.executescript(SCHEMA)
    for table, column, kind in NEW_COLUMNS:
        if column not in {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {kind}")


@contextmanager
def tx(conn: sqlite3.Connection):
    """一整組動作要嘛全部成功，要嘛全部不算。BEGIN IMMEDIATE 讓兩個人同時按也不會重複扣庫存。"""
    if conn.in_transaction:
        yield conn
        return
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")


def one(conn: sqlite3.Connection, sql: str, *args):
    return conn.execute(sql, args).fetchone()


def rows(conn: sqlite3.Connection, sql: str, *args) -> list[sqlite3.Row]:
    return conn.execute(sql, args).fetchall()


def scalar(conn: sqlite3.Connection, sql: str, *args):
    row = conn.execute(sql, args).fetchone()
    return row[0] if row else None
