import asyncio
import json
import os
import sqlite3
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

load_dotenv()
BASE = os.getenv("BINANCE_FUTURES_BASE", "https://fapi.binance.com").rstrip("/")
DB_PATH = os.getenv("DATABASE_PATH", "data/crypto_guardian.db")
MAX_SYMBOLS = int(os.getenv("MAX_SYMBOLS", "40"))
SCAN_INTERVAL = int(os.getenv("SCAN_INTERVAL_SECONDS", "60"))
STATIC = Path(__file__).parent / "static"
Path(DB_PATH).parent.mkdir(parents=True, exist_ok=True)

def now_ms() -> int:
    return int(time.time() * 1000)

def conn():
    c = sqlite3.connect(DB_PATH, timeout=20)
    c.row_factory = sqlite3.Row
    return c

def init_db():
    with conn() as c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS market_snapshots(
          id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER NOT NULL, symbol TEXT NOT NULL,
          price REAL, change_pct REAL, quote_volume REAL, high REAL, low REAL,
          open_interest REAL, funding_rate REAL, buy_1h REAL, sell_1h REAL,
          source TEXT DEFAULT 'Binance USD-M public API'
        );
        CREATE INDEX IF NOT EXISTS idx_snap_symbol_ts ON market_snapshots(symbol, ts);
        CREATE TABLE IF NOT EXISTS predictions(
          id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER NOT NULL, symbol TEXT NOT NULL,
          horizon TEXT NOT NULL, up_prob REAL, down_prob REAL, flat_prob REAL,
          confidence REAL, expected_low REAL, expected_high REAL, rationale TEXT
        );
        CREATE TABLE IF NOT EXISTS positions(
          id INTEGER PRIMARY KEY AUTOINCREMENT, symbol TEXT NOT NULL, side TEXT NOT NULL,
          entry REAL NOT NULL, quantity REAL NOT NULL, leverage REAL DEFAULT 1,
          stop_loss REAL, take_profit REAL, notes TEXT DEFAULT '', created_at INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS alerts(
          id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER NOT NULL, symbol TEXT,
          level TEXT NOT NULL, title TEXT NOT NULL, detail TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS hourly_flow(
          id INTEGER PRIMARY KEY AUTOINCREMENT, hour_ts INTEGER NOT NULL, symbol TEXT NOT NULL,
          buy_usd REAL DEFAULT 0, sell_usd REAL DEFAULT 0, trade_count INTEGER DEFAULT 0,
          UNIQUE(hour_ts, symbol)
        );
        """)
        c.commit()

async def get_json(client: httpx.AsyncClient, path: str, params: dict | None = None):
    r = await client.get(f"{BASE}{path}", params=params, timeout=12)
    r.raise_for_status()
    return r.json()

async def collect_once():
    async with httpx.AsyncClient(headers={"User-Agent": "CryptoGuardianV3/1.0"}) as client:
        try:
            tickers = await get_json(client, "/fapi/v1/ticker/24hr")
            valid = [x for x in tickers if x.get("symbol", "").endswith("USDT")]
            valid.sort(key=lambda x: float(x.get("quoteVolume", 0)), reverse=True)
            chosen = valid[:MAX_SYMBOLS]
            ts = now_ms()
            rows = []
            for t in chosen:
                symbol = t["symbol"]
                oi = funding = buy = sell = None
                try:
                    oi_data = await get_json(client, "/fapi/v1/openInterest", {"symbol": symbol})
                    oi = float(oi_data.get("openInterest", 0))
                except Exception:
                    pass
                try:
                    premium = await get_json(client, "/fapi/v1/premiumIndex", {"symbol": symbol})
                    funding = float(premium.get("lastFundingRate", 0))
                except Exception:
                    pass
                # Aggregate trades: m=true means buyer is maker, hence aggressor was seller.
                # This is a recent sample, not a guaranteed complete hourly tape.
                try:
                    trades = await get_json(client, "/fapi/v1/aggTrades",
                                            {"symbol": symbol, "limit": 1000})
                    b = s = 0.0
                    for tr in trades:
                        usd = float(tr.get("p", 0)) * float(tr.get("q", 0))
                        if tr.get("m", False):
                            s += usd
                        else:
                            b += usd
                    buy, sell = b, s
                except Exception:
                    pass
                rows.append((ts, symbol, float(t.get("lastPrice", 0)),
                             float(t.get("priceChangePercent", 0)),
                             float(t.get("quoteVolume", 0)), float(t.get("highPrice", 0)),
                             float(t.get("lowPrice", 0)), oi, funding, buy, sell))
            with conn() as c:
                c.executemany("""INSERT INTO market_snapshots
                  (ts,symbol,price,change_pct,quote_volume,high,low,open_interest,funding_rate,buy_1h,sell_1h)
                  VALUES(?,?,?,?,?,?,?,?,?,?,?)""", rows)
                c.commit()
            await make_predictions(chosen)
            return len(rows)
        except Exception as e:
            with conn() as c:
                c.execute("INSERT INTO alerts(ts,symbol,level,title,detail) VALUES(?,?,?,?,?)",
                          (now_ms(), None, "warning", "行情采集异常", str(e)[:500]))
                c.commit()
            return 0

async def make_predictions(tickers):
    # Transparent baseline heuristic, NOT a trained AI model or investment signal.
    ts = now_ms()
    records = []
    for t in tickers:
        symbol = t["symbol"]
        change = float(t.get("priceChangePercent", 0))
        price = float(t.get("lastPrice", 0))
        high = float(t.get("highPrice", price))
        low = float(t.get("lowPrice", price))
        span = max(high - low, price * 0.0001)
        location = (price - low) / span
        momentum = max(-1.0, min(1.0, change / 8.0))
        score = 0.55 * momentum + 0.45 * (location - 0.5) * 2
        up = max(0.15, min(0.70, 0.34 + score * 0.22))
        down = max(0.15, min(0.70, 0.34 - score * 0.22))
        flat = max(0.05, 1 - up - down)
        total = up + down + flat
        up, down, flat = up/total, down/total, flat/total
        confidence = min(0.65, 0.35 + abs(score) * 0.2)
        records.append((ts, symbol, "24h", up*100, down*100, flat*100,
                        confidence*100, low, high,
                        f"演示基线：24h涨跌幅={change:.2f}%，日内区间位置={location:.2f}；需更多历史数据训练和校准。"))
    with conn() as c:
        c.executemany("""INSERT INTO predictions
          (ts,symbol,horizon,up_prob,down_prob,flat_prob,confidence,expected_low,expected_high,rationale)
          VALUES(?,?,?,?,?,?,?,?,?,?)""", records)
        c.commit()

async def collector_loop():
    while True:
        await collect_once()
        await asyncio.sleep(max(15, SCAN_INTERVAL))

@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    task = asyncio.create_task(collector_loop())
    yield
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass

app = FastAPI(title="Crypto Guardian V3.0 API", version="3.0.0", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=STATIC), name="static")

@app.get("/")
def home():
    return FileResponse(STATIC / "index.html")

@app.get("/api/health")
def health():
    with conn() as c:
        row = c.execute("SELECT MAX(ts) AS ts, COUNT(*) AS n FROM market_snapshots").fetchone()
    return {"ok": True, "latest_snapshot_ms": row["ts"], "snapshot_rows": row["n"],
            "database": "SQLite", "mode": "monitor-only"}

@app.post("/api/collect")
async def manual_collect():
    n = await collect_once()
    return {"collected_symbols": n, "timestamp": now_ms()}

@app.get("/api/market")
def market(limit: int = 100):
    with conn() as c:
        rows = c.execute("""
          SELECT m.* FROM market_snapshots m
          JOIN (SELECT symbol, MAX(ts) ts FROM market_snapshots GROUP BY symbol) x
          ON m.symbol=x.symbol AND m.ts=x.ts
          ORDER BY m.quote_volume DESC LIMIT ?
        """, (min(max(limit, 1), 200),)).fetchall()
    return [dict(r) for r in rows]

@app.get("/api/predictions")
def predictions(limit: int = 50):
    with conn() as c:
        rows = c.execute("""
          SELECT p.* FROM predictions p
          JOIN (SELECT symbol, MAX(ts) ts FROM predictions WHERE horizon='24h' GROUP BY symbol) x
          ON p.symbol=x.symbol AND p.ts=x.ts
          ORDER BY p.up_prob DESC LIMIT ?
        """, (min(max(limit, 1), 200),)).fetchall()
    return [dict(r) for r in rows]

@app.get("/api/logs")
def logs(limit: int = 100):
    with conn() as c:
        rows = c.execute("SELECT * FROM market_snapshots ORDER BY ts DESC LIMIT ?",
                         (min(max(limit, 1), 500),)).fetchall()
    return [dict(r) for r in rows]

class PositionIn(BaseModel):
    symbol: str = Field(min_length=3, max_length=30)
    side: str
    entry: float = Field(gt=0)
    quantity: float = Field(gt=0)
    leverage: float = Field(default=1, gt=0, le=125)
    stop_loss: float | None = None
    take_profit: float | None = None
    notes: str = ""

@app.get("/api/positions")
def get_positions():
    with conn() as c:
        rows = c.execute("SELECT * FROM positions ORDER BY created_at DESC").fetchall()
    return [dict(r) for r in rows]

@app.post("/api/positions")
def add_position(p: PositionIn):
    side = p.side.lower()
    if side not in ("long", "short"):
        raise HTTPException(400, "side must be long or short")
    with conn() as c:
        cur = c.execute("""INSERT INTO positions
          (symbol,side,entry,quantity,leverage,stop_loss,take_profit,notes,created_at)
          VALUES(?,?,?,?,?,?,?,?,?)""",
          (p.symbol.upper(), side, p.entry, p.quantity, p.leverage,
           p.stop_loss, p.take_profit, p.notes, now_ms()))
        c.commit()
        return {"id": cur.lastrowid, **p.model_dump()}

@app.delete("/api/positions/{position_id}")
def delete_position(position_id: int):
    with conn() as c:
        cur = c.execute("DELETE FROM positions WHERE id=?", (position_id,))
        c.commit()
    if cur.rowcount == 0:
        raise HTTPException(404, "position not found")
    return {"deleted": True}

@app.get("/api/positions/analysis")
def position_analysis():
    with conn() as c:
        positions = c.execute("SELECT * FROM positions").fetchall()
        prices = {r["symbol"]: r["price"] for r in c.execute("""
          SELECT m.symbol,m.price FROM market_snapshots m
          JOIN (SELECT symbol,MAX(ts) ts FROM market_snapshots GROUP BY symbol) x
          ON m.symbol=x.symbol AND m.ts=x.ts""").fetchall()}
    out = []
    for p in positions:
        current = prices.get(p["symbol"])
        if not current:
            out.append({**dict(p), "current_price": None, "unrealized_pnl": None,
                        "suggestion": "暂无最新行情"})
            continue
        direction = 1 if p["side"] == "long" else -1
        pnl = (current - p["entry"]) * p["quantity"] * direction
        pct = ((current / p["entry"] - 1) * direction) * 100
        # ATR is not available in this MVP; use a conservative range heuristic, clearly labeled.
        sl = p["stop_loss"] or (p["entry"] * (0.98 if p["side"] == "long" else 1.02))
        tp = p["take_profit"] or (p["entry"] * (1.04 if p["side"] == "long" else 0.96))
        out.append({**dict(p), "current_price": current, "unrealized_pnl": pnl,
                    "price_return_pct": pct, "suggested_stop_loss": sl,
                    "suggested_take_profit": tp,
                    "suggestion": "初版参考值：未纳入ATR、手续费、资金费率、强平价；请勿直接作为下单指令"})
    return out

@app.get("/api/flow/{symbol}")
def flow(symbol: str):
    # Summarizes latest saved aggressor buy/sell sample per poll; not a full hourly tape.
    with conn() as c:
        rows = c.execute("""SELECT ts,buy_1h,sell_1h FROM market_snapshots
          WHERE symbol=? ORDER BY ts DESC LIMIT 24""", (symbol.upper(),)).fetchall()
    return [dict(r) for r in rows]

@app.get("/api/alerts")
def alerts(limit: int = 100):
    with conn() as c:
        rows = c.execute("SELECT * FROM alerts ORDER BY ts DESC LIMIT ?",
                         (min(max(limit, 1), 300),)).fetchall()
    return [dict(r) for r in rows]
