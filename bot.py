#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""晴天支付 · 收款监控机器人 (SafeW Bot API) — v4
数字菜单 / 支付宝明细 / USDT 链上明细 / 订单 / 统计 / 状态 / 订阅 / 播报开关
"""

import hashlib
import io
import json
import os
import re
import sqlite3
import uuid
import threading
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

import qrcode

TOKEN = os.getenv("BOT_TOKEN", "").strip()
BASE = (os.getenv("SAFEW_API_BASE") or "https://api.safew.im").rstrip("/")
API = f"{BASE}/bot{TOKEN}"

QT_DB = os.getenv("QT_DB_PATH", "/var/lib/qingtianpay/qingtianpay.sqlite3")
PAY_API = os.getenv("PAY_API_BASE", "http://127.0.0.1:8788").rstrip("/")
PAY_KEY = os.getenv("PAY_API_KEY", "qtk_test_1796944182")
PAY_PUBLIC = os.getenv("PAY_PUBLIC_BASE", "https://pay-api.lynli.me:8443").rstrip("/")
BOT_DB = os.getenv("BOT_DB_PATH", "/var/lib/safew-bot/bot.db")
PAY_API = os.getenv("PAY_API", "http://127.0.0.1:8788")
USDT_API = os.getenv("USDT_API", "http://127.0.0.1:8787")
USDT_CFG = os.getenv("USDT_CFG", "/etc/usdt-api/config.json")
TZ = timezone(timedelta(hours=8))
TICK = int(os.getenv("TICK", "15"))
PAGE = int(os.getenv("PAGE", "6"))
BRAND = os.getenv("BRAND", "晴天支付")

CN = "①②③④⑤⑥⑦⑧⑨"
LINE = "─" * 16


# ---------------- 基础 ----------------
def bdb():
    os.makedirs(os.path.dirname(BOT_DB), exist_ok=True)
    c = sqlite3.connect(BOT_DB, timeout=20, check_same_thread=False)
    c.row_factory = sqlite3.Row
    try:
        c.execute("PRAGMA busy_timeout=20000")
    except Exception:
        pass
    return c


def init():
    c = bdb()
    c.executescript("""
    CREATE TABLE IF NOT EXISTS settings(k TEXT PRIMARY KEY, v TEXT);
    CREATE TABLE IF NOT EXISTS admins(uid INTEGER PRIMARY KEY, name TEXT, added_at TEXT DEFAULT CURRENT_TIMESTAMP);
    CREATE TABLE IF NOT EXISTS events(id TEXT PRIMARY KEY, kind TEXT, ref TEXT, payload TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP);
    CREATE TABLE IF NOT EXISTS order_state(order_no TEXT PRIMARY KEY, status TEXT, updated_at TEXT DEFAULT CURRENT_TIMESTAMP);
    CREATE TABLE IF NOT EXISTS usdt_watch(address TEXT PRIMARY KEY, cursor INTEGER DEFAULT 0, added_at TEXT DEFAULT CURRENT_TIMESTAMP);
    CREATE TABLE IF NOT EXISTS daily(day TEXT PRIMARY KEY, paid_count INTEGER DEFAULT 0, paid_minor INTEGER DEFAULT 0, orders INTEGER DEFAULT 0);
    CREATE TABLE IF NOT EXISTS pay_msgs(order_no TEXT PRIMARY KEY, chat_id INTEGER, message_id INTEGER, at TEXT DEFAULT CURRENT_TIMESTAMP);
    CREATE TABLE IF NOT EXISTS pay_orders(order_no TEXT PRIMARY KEY, channel TEXT, cny TEXT, usdt TEXT, rate REAL,
        status TEXT DEFAULT 'pending', txid TEXT, chat_id INTEGER, created_at TEXT DEFAULT CURRENT_TIMESTAMP, paid_at TEXT);
    """)
    try:
        c.execute("PRAGMA journal_mode=WAL")
        c.execute("PRAGMA synchronous=NORMAL")
    except Exception:
        pass
    c.commit()
    try:
        for _r in c.execute("SELECT k,v FROM settings"):
            _SCACHE[_r["k"]] = _r["v"]
    except Exception:
        pass
    c.close()


def us_get(uid, key):
    raw = gs("%s@%s" % (key, uid)) or ""
    if "|" in raw:
        val, ts = raw.rsplit("|", 1)
        try:
            if time.time() - float(ts) > 900:
                return ""
        except Exception:
            return val
        return val
    return raw


def us_set(uid, key, val):
    try:
        ss("%s@%s" % (key, uid), "%s|%d" % (val, time.time()))
    except Exception:
        pass


_SCACHE = {}
_SCACHE_LOCK = threading.Lock()


def gs(k, d=""):
    with _SCACHE_LOCK:
        if k in _SCACHE:
            return _SCACHE[k]
    try:
        c = bdb()
        r = c.execute("SELECT v FROM settings WHERE k=?", (k,)).fetchone()
        c.close()
    except Exception:
        return d
    v = r["v"] if r else d
    with _SCACHE_LOCK:
        _SCACHE[k] = v
    return v


def ss(k, v):
    v = str(v)
    with _SCACHE_LOCK:
        _SCACHE[k] = v
    for _i in range(6):
        try:
            c = bdb()
            c.execute("INSERT INTO settings(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, v))
            c.commit()
            c.close()
            return
        except sqlite3.OperationalError as e:
            if "locked" not in str(e).lower() and "busy" not in str(e).lower():
                raise
            time.sleep(0.02 * (_i + 1))
        except Exception:
            return


def tg(method, **params):
    payload = {k: (json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else v)
               for k, v in params.items() if v is not None}
    req = urllib.request.Request(f"{API}/{method}", data=urllib.parse.urlencode(payload).encode())
    with urllib.request.urlopen(req, timeout=40) as r:
        return json.loads(r.read().decode())


def tg_json(method, payload):
    req = urllib.request.Request(f"{API}/{method}", data=json.dumps(payload, ensure_ascii=False).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=40) as r:
        return json.loads(r.read().decode())


def send(text, kb=None, chat_id=None):
    cid = chat_id or gs("chat_id")
    if not cid:
        return None
    try:
        r = tg("sendMessage", chat_id=cid, text=text, parse_mode="HTML",
               disable_web_page_preview=True, reply_markup=kb)
        if not r.get("ok"):
            print("send failed:", json.dumps(r, ensure_ascii=False)[:300], flush=True)
            return None
        return (r.get("result") or {}).get("message_id")
    except Exception as e:
        print("send error:", e, flush=True)
        return None


def reply(text, kb=None, chat_id=None, message_id=None):
    """点按钮时原位替换当前消息，失败再新建"""
    cid = chat_id or gs("chat_id")
    if not cid:
        return
    if message_id:
        try:
            tg("editMessageText", chat_id=cid, message_id=message_id, text=text, parse_mode="HTML",
               disable_web_page_preview=True, reply_markup=kb)
            return
        except Exception as e:
            err = str(e).lower()
            if "not modified" in err or "message is not modified" in err or "same as" in err:
                return
            print("edit fallback:", e, flush=True)
    send(text, kb, chat_id=cid)


def stamp():
    return datetime.now(TZ).strftime("%m-%d %H:%M:%S")


def money(minor):
    try:
        return f"{int(minor) / 100:,.2f}"
    except Exception:
        return "0.00"


def today():
    return datetime.now(TZ).strftime("%Y-%m-%d")


def ts_fmt(ms, fmt="%m-%d %H:%M"):
    try:
        return datetime.fromtimestamp(int(ms) / 1000, TZ).strftime(fmt)
    except Exception:
        return "-"


def local_dt(text, fmt="%m-%d %H:%M"):
    """把库里存的 UTC 时间字符串转成本地(UTC+8)显示"""
    if not text:
        return "-"
    try:
        dt = datetime.strptime(str(text)[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
        return dt.astimezone(TZ).strftime(fmt)
    except Exception:
        return str(text)[:16]


def short(addr, n=6):
    return f"{addr[:n]}…{addr[-4:]}" if addr and len(addr) > n + 6 else (addr or "-")


def back_kb(extra=None):
    rows = list(extra or [])
    rows.append([{"text": "主菜单", "callback_data": "menu"}])
    return {"inline_keyboard": rows}


# ---------------- 支付宝(晴天支付) ----------------
def qt_rows(sql, args=()):
    if not os.path.exists(QT_DB):
        return []
    try:
        c = sqlite3.connect(f"file:{QT_DB}?mode=ro", uri=True, timeout=10)
        c.row_factory = sqlite3.Row
        rows = [dict(x) for x in c.execute(sql, args).fetchall()]
        c.close()
        return rows
    except Exception:
        return []


ST_LABEL = {"paid": "已付款", "pending": "待支付", "failed": "支付失败",
            "closed": "已关闭", "refunded": "已退款", "processing": "处理中"}


def confirm_paid(order_no):
    """人工确认到账：先处理机器人库里的单，再兜底支付服务的站点单。"""
    try:
        c = bdb()
        n = c.execute("UPDATE pay_orders SET status='paid',txid=COALESCE(txid,'MANUAL'),paid_at=? "
                      "WHERE order_no=? AND status='pending'",
                      (datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"), order_no)).rowcount
        c.commit(); c.close()
        if n:
            purge_pay_msg(order_no)
            return True
    except Exception as e:
        print("confirm bot order error:", e, flush=True)
    if not os.path.exists(QT_DB):
        return False
    try:
        c = sqlite3.connect(QT_DB, timeout=15)
        c.row_factory = sqlite3.Row
        o = c.execute("SELECT id,status,amount_minor FROM orders WHERE order_no=?", (order_no,)).fetchone()
        if not o or o["status"] not in ("pending", "failed", "processing"):
            c.close()
            return False
        c.execute("UPDATE payments SET status='succeeded',channel_trade_no=COALESCE(channel_trade_no,'MANUAL-'+?),"
                  "paid_at=COALESCE(paid_at,CURRENT_TIMESTAMP),updated_at=CURRENT_TIMESTAMP "
                  "WHERE order_id=? AND status!='succeeded'", (order_no, o["id"]))
        c.execute("UPDATE orders SET status='paid',paid_at=COALESCE(paid_at,CURRENT_TIMESTAMP),"
                  "updated_at=CURRENT_TIMESTAMP WHERE id=?", (o["id"],))
        c.commit()
        c.close()
        return True
    except Exception as e:
        print("confirm_paid error:", e, flush=True)
        return False


def new_order(channel, cny, mode="plat"):
    """订单完全落在机器人库里，支付服务不存任何数据。"""
    cny = f"{float(cny):.2f}"
    rate = usdt_rate()
    usdt = f"{(float(cny) / rate):.2f}" if channel == "usdt" else ""
    no = "QT" + time.strftime("%y%m%d%H%M%S") + uuid.uuid4().hex[:4].upper()
    c = bdb()
    c.execute("INSERT INTO pay_orders(order_no,channel,cny,usdt,rate,status,chat_id,mode,created_at) "
              "VALUES(?,?,?,?,?,'pending',?,?,?)",
              (no, channel, cny, usdt, rate, None, mode,
               datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")))
    c.commit(); c.close()
    return {"order_no": no, "cny": cny, "usdt": usdt, "rate": rate}


def qr_png(data):
    q = qrcode.QRCode(version=None, error_correction=qrcode.constants.ERROR_CORRECT_M, box_size=8, border=4)
    q.add_data(data); q.make(fit=True)
    b = io.BytesIO(); q.make_image(fill_color="black", back_color="white").save(b, format="PNG")
    return b.getvalue()


def send_photo(cid, png, caption):
    boundary = "----qt" + uuid.uuid4().hex
    buf = []
    def part(name, value):
        buf.append(f"--{boundary}\r\nContent-Disposition: form-data; name=\"{name}\"\r\n\r\n".encode())
        buf.append(str(value).encode()); buf.append(b"\r\n")
    part("chat_id", cid); part("caption", caption); part("parse_mode", "HTML")
    buf.append(f"--{boundary}\r\nContent-Disposition: form-data; name=\"photo\"; filename=\"qr.png\"\r\nContent-Type: image/png\r\n\r\n".encode())
    buf.append(png); buf.append(f"\r\n--{boundary}--\r\n".encode())
    req = urllib.request.Request(f"{API}/sendPhoto", data=b"".join(buf),
                                 headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
    with urllib.request.urlopen(req, timeout=40) as r:
        return json.loads(r.read().decode())


def send_document(cid, filename, payload, caption=""):
    """把内存里的文件直接发出去，不在磁盘留底。"""
    boundary = "----qt" + uuid.uuid4().hex
    buf = []

    def part(name, value):
        buf.append(("--%s\r\nContent-Disposition: form-data; name=\"%s\"\r\n\r\n"
                    % (boundary, name)).encode())
        buf.append(str(value).encode()); buf.append(b"\r\n")

    part("chat_id", cid)
    if caption:
        part("caption", caption)
        part("parse_mode", "HTML")
    buf.append(("--%s\r\nContent-Disposition: form-data; name=\"document\"; filename=\"%s\"\r\n"
                "Content-Type: application/octet-stream\r\n\r\n" % (boundary, filename)).encode())
    buf.append(payload)
    buf.append(("\r\n--%s--\r\n" % boundary).encode())
    body = b"".join(buf)
    req = urllib.request.Request(API + "/sendDocument", data=body,
                                 headers={"Content-Type": "multipart/form-data; boundary=" + boundary},
                                 method="POST")
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read(200000).decode("utf-8", "ignore"))


def send_photo_file(cid, file_id, caption):
    boundary = "----qt" + uuid.uuid4().hex
    buf = []
    def part(name, value):
        buf.append(f"--{boundary}\r\nContent-Disposition: form-data; name=\"{name}\"\r\n\r\n".encode())
        buf.append(str(value).encode()); buf.append(b"\r\n")
    part("chat_id", cid); part("photo", file_id); part("caption", caption); part("parse_mode", "HTML")
    buf.append(f"--{boundary}--\r\n".encode())
    req = urllib.request.Request(f"{API}/sendPhoto", data=b"".join(buf),
                                 headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
    with urllib.request.urlopen(req, timeout=40) as r:
        return json.loads(r.read().decode())


def create_pay_order(amount, subject, method="usdt"):
    body = json.dumps({"amount": str(amount), "subject": subject, "payment_method": method,
                       "external_order_no": "BOT" + str(int(time.time() * 1000))}).encode()
    req = urllib.request.Request(PAY_API + "/api/v1/payments", data=body,
                                 headers={"Content-Type": "application/json",
                                          "Authorization": "Bearer " + PAY_KEY})
    with urllib.request.urlopen(req, timeout=25) as r:
        return json.loads(r.read().decode())


def qtpay_create(cny):
    """走本机晴天支付服务出支付宝收款码，返回二维码内容（机器人自己渲染图片）。"""
    if not PAY_KEY:
        raise RuntimeError("pay_key_missing")
    body = json.dumps({"amount": f"{float(cny):.2f}", "subject": "账号充值",
                       "payment_method": "alipay_qr",
                       "external_order_no": "BOT" + uuid.uuid4().hex[:16]}).encode()
    req = urllib.request.Request(PAY_API + "/api/v1/payments", data=body,
                                 headers={"Content-Type": "application/json",
                                          "Authorization": "Bearer " + PAY_KEY})
    with urllib.request.urlopen(req, timeout=30) as r:
        d = json.loads(r.read().decode())
    svc = str(d.get("order_no") or "")
    content = str(d.get("qr_content") or d.get("pay_url") or "")
    if not svc or not content:
        raise RuntimeError("qtpay_qr_empty")
    return {"order_no": svc, "qr": content, "amount": d.get("amount") or f"{float(cny):.2f}"}


CHG_LOCK = threading.Lock()
CHG_AT = {}


def qtpay_create_ex(cny, ext):
    body = json.dumps({"amount": f"{float(cny):.2f}", "subject": "监听开通",
                       "payment_method": "alipay_qr",
                       "external_order_no": str(ext)}).encode()
    req = urllib.request.Request(PAY_API + "/api/v1/payments", data=body,
                                 headers={"Content-Type": "application/json",
                                          "Authorization": "Bearer " + PAY_KEY})
    with urllib.request.urlopen(req, timeout=30) as r:
        d = json.loads(r.read().decode())
    svc = str(d.get("order_no") or "")
    content = str(d.get("qr_content") or d.get("pay_url") or "")
    if not svc or not content:
        raise RuntimeError("qtpay_qr_empty")
    return svc, content


def map_svc(bot_no, svc_no):
    try:
        c = bdb()
        c.execute("CREATE TABLE IF NOT EXISTS qt_map(bot_no TEXT PRIMARY KEY,svc_no TEXT,ts REAL)")
        c.execute("INSERT OR REPLACE INTO qt_map(bot_no,svc_no,ts) VALUES(?,?,?)", (bot_no, svc_no, time.time()))
        c.commit(); c.close()
    except Exception as e:
        print("map_svc error:", e, flush=True)


def svc_of(bot_no):
    try:
        c = bdb()
        r = c.execute("SELECT svc_no FROM qt_map WHERE bot_no=?", (bot_no,)).fetchone()
        c.close()
        return r["svc_no"] if r else ""
    except Exception:
        return ""


def qtpay_reconcile_loop():
    """兜底：机器人重启后仍在轮询没跑的单，每 10 秒对一次账。"""
    while True:
        time.sleep(10)
        try:
            c = bdb()
            rows = [dict(r) for r in c.execute(
                "SELECT order_no FROM pay_orders WHERE channel='alipay' AND status='pending' "
                "AND created_at >= datetime('now','-40 minutes')")]
            c.close()
        except Exception:
            continue
        for r in rows:
            no = r["order_no"]
            svc = svc_of(no)
            if not svc:
                continue
            try:
                req = urllib.request.Request(PAY_API + "/api/v1/orders/" + svc,
                                             headers={"Authorization": "Bearer " + PAY_KEY})
                with urllib.request.urlopen(req, timeout=12) as resp:
                    d = json.loads(resp.read().decode())
            except Exception:
                continue
            st = str(d.get("status") or "")
            if st == "paid":
                alipay_confirm(no, str(d.get("trade_no") or "ALIPAY"))
            elif st in ("closed", "cancelled", "expired"):
                try:
                    c = bdb()
                    c.execute("UPDATE pay_orders SET status='closed' WHERE order_no=? AND status='pending'", (no,))
                    c.commit(); c.close()
                except Exception:
                    pass


def qtpay_watch(bot_no, svc_no):
    """轮询本机支付服务订单状态，到账即确认机器人单并播报。"""
    deadline = time.time() + 900
    while time.time() < deadline:
        if time.time() - deadline + 900 > 1:
            time.sleep(2)
        try:
            req = urllib.request.Request(PAY_API + "/api/v1/orders/" + svc_no,
                                         headers={"Authorization": "Bearer " + PAY_KEY})
            with urllib.request.urlopen(req, timeout=15) as r:
                d = json.loads(r.read().decode())
        except Exception:
            continue
        st = str(d.get("status") or "")
        if st == "paid":
            alipay_confirm(bot_no, str(d.get("trade_no") or "ALIPAY"))
            return
        if st in ("closed", "cancelled", "expired"):
            return

def alipay_calls_today():
    r = qt_rows("SELECT COUNT(*) n FROM orders WHERE substr(created_at,1,10)=?", (today(),))
    return r[0]["n"] if r else 0


def alipay_page(p=0):
    cnt = qt_rows("SELECT COUNT(*) n FROM orders")[0]["n"]
    calls = alipay_calls_today()
    pn, ps = alipay_today()
    tn, ts = alipay_total()
    out = [f"{BRAND} · 支付宝收款", LINE,
           f"今日调用　{calls} 次",
           f"今日收款　{pn} 笔　<b>{money(ps)}</b> CNY",
           f"累计收款　{tn} 笔　{money(ts)} CNY",
           "",
           "调用接口",
           "POST /api/v1/orders",
           "payment_method：alipay_qr / alipay_jsapi"]
    if not cnt:
        out += ["", f"{LINE}", "暂无交易记录。", "首笔到账后自动播报到本会话。",
                f"更新 {stamp()}"]
        return "\n".join(out), back_kb([[{"text": "USDT 到账", "callback_data": "usdt"},
                                         {"text": "订单", "callback_data": "orders:0:all"}]])
    rows = qt_rows("""SELECT o.order_no,o.status,o.amount_minor,o.subject,o.created_at,o.paid_at,o.currency,
                             p.channel,p.channel_trade_no
                      FROM orders o LEFT JOIN payments p ON p.order_id=o.id
                      ORDER BY o.rowid DESC LIMIT ? OFFSET ?""", (PAGE, p * PAGE))
    total_page = (cnt + PAGE - 1) // PAGE
    out += ["", f"{LINE}", f"最近记录　共 {cnt} 笔　第 {p + 1}/{total_page} 页", ""]
    for i, r in enumerate(rows):
        st = ST_LABEL.get(r["status"], r["status"])
        out.append(f"{CN[i] if i < len(CN) else '·'} {st}　<b>{money(r['amount_minor'])}</b> {r.get('currency') or 'CNY'}")
        out.append(f"　订单　<code>{r['order_no']}</code>")
        out.append(f"　时间　{local_dt(r['paid_at'] or r['created_at'])}")
        if r.get("channel_trade_no"):
            out.append(f"　流水　<code>{r['channel_trade_no']}</code>")
        out.append("")
    nav = []
    if p > 0:
        nav.append({"text": "上一页", "callback_data": f"alipay:{p - 1}"})
    if (p + 1) * PAGE < cnt:
        nav.append({"text": "下一页", "callback_data": f"alipay:{p + 1}"})
    out.append(f"更新 {stamp()}")
    rows = ([nav] if nav else []) + [[{"text": "USDT 到账", "callback_data": "usdt"},
                                      {"text": "订单", "callback_data": "orders:0:all"}]]
    return "\n".join(out).rstrip(), back_kb(rows)


def alipay_today():
    r = qt_rows("""SELECT COUNT(*) n, COALESCE(SUM(amount_minor),0) s FROM orders
                   WHERE status='paid' AND substr(COALESCE(paid_at,created_at),1,10)=?""", (today(),))
    return (r[0]["n"], r[0]["s"]) if r else (0, 0)


def alipay_total():
    r = qt_rows("SELECT COUNT(*) n, COALESCE(SUM(amount_minor),0) s FROM orders WHERE status='paid'")
    return (r[0]["n"], r[0]["s"]) if r else (0, 0)


# ---------------- USDT ----------------
def usdt_key():
    try:
        return json.load(open(USDT_CFG))["api_key"]
    except Exception:
        return ""


def watches():
    c = bdb()
    ws = [r["address"] for r in c.execute("SELECT address FROM usdt_watch ORDER BY added_at")]
    c.close()
    return ws


_DEP_CACHE = {}
_DEP_LOCK = threading.Lock()


def _dep_fetch(addr, limit):
    items = []
    try:
        q = urllib.parse.urlencode({"address": addr, "limit": limit, "key": usdt_key()})
        with urllib.request.urlopen(f"{USDT_API}/usdt/deposits?{q}", timeout=8) as r:
            d = json.loads(r.read().decode())
        items = d.get("deposits", []) if d.get("ok") else []
    except Exception:
        items = []
    with _DEP_LOCK:
        _DEP_CACHE[(addr, limit)] = (time.time(), items)
    try:
        ss("depcache@%s@%d" % (addr, limit), json.dumps(items[:60], ensure_ascii=False))
    except Exception:
        pass
    return items


def usdt_deposits(addr, limit=10):
    """先给结果、后台刷新：页面永远不等网络。"""
    key = (addr, limit)
    with _DEP_LOCK:
        hit = _DEP_CACHE.get(key)
    if hit:
        ts, items = hit
        if time.time() - ts > 45:
            try:
                threading.Thread(target=_dep_fetch, args=(addr, limit), daemon=True).start()
            except Exception:
                pass
        return items
    disk = ""
    try:
        disk = gs("depcache@%s@%d" % (addr, limit)) or ""
    except Exception:
        disk = ""
    items = []
    if disk:
        try:
            items = json.loads(disk) or []
        except Exception:
            items = []
    with _DEP_LOCK:
        _DEP_CACHE[key] = (time.time() - 3600, items)
    try:
        threading.Thread(target=_dep_fetch, args=(addr, limit), daemon=True).start()
    except Exception:
        pass
    return items


def usdt_page():
    ws = watches()
    if not ws:
        text = (f"{BRAND} · USDT 到账\n{LINE}\n"
                "监听地址　0 个\n"
                "今日入账　0 笔　<b>0.00</b> USDT\n"
                "累计入账　0 笔　0.00 USDT\n\n"
                "调用接口\n"
                "GET /usdt/deposits\n\n"
                f"{LINE}\n"
                "添加监听\n<code>/sub add T你的TRC20地址</code>\n"
                "添加后链上入账实时播报。\n"
                f"更新 {stamp()}")
        return text, back_kb([[{"text": "刷新", "callback_data": "usdt"},
                               {"text": "支付宝收款", "callback_data": "alipay:0"}]])
    items, tcount, tsum = [], 0, 0.0
    midnight = datetime.now(TZ).replace(hour=0, minute=0, second=0, microsecond=0).timestamp() * 1000
    for a in ws:
        for d in usdt_deposits(a, 50):
            d["_addr"] = a
            items.append(d)
            if int(d.get("ts", 0)) >= midnight:
                tcount += 1
                tsum += float(d.get("amount", 0))
    items.sort(key=lambda x: int(x.get("ts", 0)), reverse=True)
    allsum = sum(float(d.get("amount", 0)) for d in items)
    out = [f"{BRAND} · USDT 到账", LINE,
           f"监听地址　{len(ws)} 个",
           f"今日入账　{tcount} 笔　<b>{tsum:,.2f}</b> USDT",
           f"累计入账　{len(items)} 笔　{allsum:,.2f} USDT",
           "",
           "调用接口",
           "GET /usdt/deposits",
           f"<code>{USDT_API}/usdt/deposits?address=T…</code>",
           "",
           f"{LINE}", "入账记录", ""]
    if not items:
        out.append("链上暂无入账。")
    for i, d in enumerate(items[:8]):
        out.append(f"{CN[i] if i < len(CN) else '·'} <b>+{float(d.get('amount', 0)):,.2f}</b> USDT")
        out.append(f"　时间　{ts_fmt(d.get('ts'))}")
        out.append(f"　地址　<code>{short(d['_addr'], 8)}</code>")
        out.append(f"　TX　　<code>{(d.get('txid') or '')[:20]}…</code>")
        out.append("")
    out.append(f"{LINE}")
    out.append("监听清单")
    for a in ws:
        out.append(f"　<code>{a}</code>")
    out.append("")
    out.append(f"更新 {stamp()}")
    return "\n".join(out).rstrip(), back_kb([[{"text": "刷新", "callback_data": "usdt"},
                                               {"text": "支付宝收款", "callback_data": "alipay:0"}]])


def usdt_today():
    midnight = datetime.now(TZ).replace(hour=0, minute=0, second=0, microsecond=0).timestamp() * 1000
    n, s = 0, 0.0
    for a in watches():
        for d in usdt_deposits(a, 20):
            if int(d.get("ts", 0)) >= midnight:
                n += 1
                s += float(d.get("amount", 0))
    return n, s


# ---------------- 统计 / 状态 ----------------
def stats_text():
    c = bdb()
    day = datetime.now(TZ).strftime("%Y-%m-%d")
    def agg(where, args):
        r = c.execute(f"SELECT COUNT(*) n, COALESCE(SUM(CAST(cny AS REAL)),0) s FROM pay_orders WHERE {where}", args).fetchone()
        return r["n"], r["s"]
    an, am = agg("channel='alipay' AND status='paid' AND substr(paid_at,1,10)=?", (day,))
    un, us = agg("channel='usdt' AND status='paid' AND substr(paid_at,1,10)=?", (day,))
    tan, tam = agg("channel='alipay' AND status='paid'", ())
    tun, tus = agg("channel='usdt' AND status='paid'", ())
    c.close()
    text = (f"{BRAND} · 收款统计\n{LINE}\n"
            f"{day}　UTC+8\n\n"
            f"支付宝　今日 <b>{an}</b> 笔　<b>{am:,.2f}</b> CNY\n"
            f"USDT　 今日 <b>{un}</b> 笔　<b>{us:,.2f}</b> CNY\n\n"
            f"{LINE}\n"
            f"累计　支付宝 {tan} 笔 {tam:,.2f} CNY　USDT {tun} 笔 {tus:,.2f} CNY")
    return text, back_kb([[{"text": "订单", "callback_data": "orders:0:all"},
                           {"text": "刷新", "callback_data": "stats"}]])


_STAT = {"pay": None, "usdt": None, "ts": 0.0}
_STAT_LOCK = threading.Lock()


def _stat_probe():
    pay = None
    try:
        pay = json.loads(urllib.request.urlopen(f"{PAY_API}/api/health", timeout=6).read().decode())
    except Exception:
        pay = None
    usdt_ok = False
    try:
        urllib.request.urlopen(f"{USDT_API}/health?key={usdt_key()}", timeout=5)
        usdt_ok = True
    except Exception:
        usdt_ok = False
    with _STAT_LOCK:
        _STAT["pay"] = pay
        _STAT["usdt"] = usdt_ok
        _STAT["ts"] = time.time()
    return pay, usdt_ok


def status_text():
    """探测放后台，页面不卡。"""
    with _STAT_LOCK:
        fresh = _STAT["ts"] and time.time() - _STAT["ts"] < 30
        h = _STAT["pay"]
        usdt_ok = bool(_STAT["usdt"])
        probing = not _STAT["ts"]
    if not fresh:
        try:
            threading.Thread(target=_stat_probe, daemon=True).start()
        except Exception:
            pass
    if probing:
        h, usdt_ok = None, False
    up = 0.0
    try:
        up = float(open("/proc/uptime").read().split()[0]) / 3600
    except Exception:
        pass
    ok = lambda v: "已配置" if v else "未配置"
    out = [f"{BRAND} · 运行状态", LINE, ""]
    out.append("支付服务　%s" % ("检测中" if probing else ("正常" if h and h.get("ok") else "异常")))
    out.append("USDT 接口　%s" % ("检测中" if probing else ("正常" if usdt_ok else "异常")))
    out.append(f"播报　{'开启' if gs('muted') != '1' else '已静音'}")
    out.append(f"监听地址　{len(watches())} 个")
    out.append(f"主机运行　{up:.1f} 小时")
    if h:
        a = h.get("alipay", {})
        out += ["", f"{LINE}", "支付宝参数", ""]
        out.append(f"app_id　　　{ok(a.get('app_id'))}")
        out.append(f"应用私钥　　{ok(a.get('private_key'))}")
        out.append(f"支付宝公钥　{ok(a.get('public_key'))}")
        out.append(f"卖家 PID　　{ok(a.get('seller_id'))}")
        ms = a.get("payment_methods") or []
        if ms:
            out.append(f"支付通道　　{', '.join(ms)}")
    out.append("")
    out.append(f"更新 {stamp()}")
    return "\n".join(out), back_kb([[{"text": "刷新", "callback_data": "status"},
                                      {"text": "订阅管理", "callback_data": "watches"}]])


ORDER_FILTERS = {"all": ("全部", None), "paid": ("已付", ("paid",)),
                 "pending": ("待付", ("pending", "processing")),
                 "closed": ("失败/关闭", ("failed", "closed", "refunded"))}


def orders_page(p=0, flt="all"):
    label, states = ORDER_FILTERS.get(flt, ORDER_FILTERS["all"])
    c = bdb()
    where, args = "", []
    if states:
        where = " WHERE status IN (%s)" % ",".join("?" * len(states))
        args = list(states)
    cnt = c.execute(f"SELECT COUNT(*) n FROM pay_orders{where}", tuple(args)).fetchone()["n"]
    dist = {r["status"]: r["n"] for r in c.execute("SELECT status,COUNT(*) n FROM pay_orders GROUP BY status")}
    total = sum(dist.values())
    rows = [dict(x) for x in c.execute(
        f"SELECT * FROM pay_orders{where} ORDER BY rowid DESC LIMIT ? OFFSET ?", tuple(args + [PAGE, p * PAGE]))]
    c.close()
    out = [f"{BRAND} · 订单", LINE,
           f"全部 {total} 笔　已付 {dist.get('paid', 0)}　待付 {dist.get('pending', 0)}　失败 {dist.get('failed', 0)}",
           f"当前筛选：{label}　{cnt} 笔"]
    if not cnt:
        out += ["", f"{LINE}", "该筛选下暂无订单。", f"更新 {stamp()}"]
        nav = [[{"text": ORDER_FILTERS[k][0], "callback_data": f"orders:0:{k}"} for k in ("all", "paid")],
               [{"text": ORDER_FILTERS[k][0], "callback_data": f"orders:0:{k}"} for k in ("pending", "closed")]]
        return "\n".join(out), back_kb(nav)
    total_page = (cnt + PAGE - 1) // PAGE
    out += ["", f"{LINE}", f"第 {p + 1}/{total_page} 页", ""]
    for i, r in enumerate(rows):
        st = ST_LABEL.get(r["status"], r["status"])
        ch_name = "USDT" if r["channel"] == "usdt" else "支付宝"
        line = f"{CN[i] if i < len(CN) else '·'} {st}　<b>{r['cny']}</b> CNY　{ch_name}"
        if r["channel"] == "usdt" and r.get("usdt"):
            line += f"（{r['usdt']} USDT）"
        out.append(line)
        out.append(f"　单号　<code>{r['order_no']}</code>")
        if r.get("txid"):
            out.append(f"　流水　<code>{r['txid']}</code>")
        out.append(f"　时间　{local_dt(r['paid_at'] or r['created_at'])}")
        out.append("")
    nav = []
    page_row = []
    if p > 0:
        page_row.append({"text": "上一页", "callback_data": f"orders:{p - 1}:{flt}"})
    if (p + 1) * PAGE < cnt:
        page_row.append({"text": "下一页", "callback_data": f"orders:{p + 1}:{flt}"})
    if page_row:
        nav.append(page_row)
    pend = [r["order_no"] for r in rows if r["status"] == "pending"]
    for on in pend[:4]:
        nav.append([{"text": f"确认到账 · {on[-4:]}", "callback_data": f"cfm:{on}"}])
    nav.append([{"text": ("· " if flt == k else "") + ORDER_FILTERS[k][0], "callback_data": f"orders:0:{k}"}
                for k in ("all", "paid")])
    nav.append([{"text": ("· " if flt == k else "") + ORDER_FILTERS[k][0], "callback_data": f"orders:0:{k}"}
                for k in ("pending", "closed")])
    out.append(f"更新 {stamp()}")
    return "\n".join(out).rstrip(), back_kb(nav)


def watches_text():
    ws = watches()
    out = [f"{BRAND} · USDT 订阅", LINE, ""]
    if ws:
        for i, a in enumerate(ws):
            out.append(f"{i + 1}. <code>{a}</code>")
    else:
        out.append("暂无监听地址。")
    out += ["", f"{LINE}", "添加　/sub add T地址", "删除　/sub del T地址", f"更新 {stamp()}"]
    return "\n".join(out), back_kb([[{"text": "刷新", "callback_data": "watches"},
                                      {"text": "USDT 到账", "callback_data": "usdt"}]])


# ---------------- 主菜单 ----------------
MENU_BODY = ("\n"
             "发送金额即生成收款码，到账实时播报\n"
             "支持通道　支付宝 · USDT\n"
             "单笔限额　1 – 1000 CNY\n"
             "收款码有效期　15 分钟\n"
             "订单明细　笔笔可查，随时可溯")


def menu_kb(uid=None):
    rows = [
        [{"text": "📄 订单与收款", "callback_data": "c:hub:0"}, {"text": "💱 实时汇率", "callback_data": "c:rate"}],
        [{"text": "🔌 接口申请", "callback_data": "c:api"}, {"text": "👥 监听用户", "callback_data": "c:list"}],
        [{"text": "💸 提现", "callback_data": "c:wd"}, {"text": "🛟 帮助中心", "callback_data": "c:help"}],
    ]
    return {"inline_keyboard": rows}


def _pick_user_name(frm):
    frm = frm or {}
    for k in ("username", "user_name", "userName", "login", "account", "tg_username"):
        v = frm.get(k)
        if isinstance(v, str) and v.strip():
            return v.strip().lstrip("@")
    u = frm.get("user") or {}
    if isinstance(u, dict):
        for k in ("username", "user_name", "login"):
            v = u.get(k)
            if isinstance(v, str) and v.strip():
                return v.strip().lstrip("@")
    return ""


_RU_AT = {}
_RU_LOCK = threading.Lock()


def remember_user(uid, frm):
    if not uid:
        return
    _now = time.time()
    with _RU_LOCK:
        if _now - _RU_AT.get(uid, 0) < 3:
            return
        _RU_AT[uid] = _now
        if len(_RU_AT) > 5000:
            _RU_AT.clear()
    try:
        try:
            with open("/var/lib/safew-bot/last_from.json", "w", encoding="utf-8") as _f:
                json.dump({"uid": uid, "from": frm}, _f, ensure_ascii=False)
        except Exception:
            pass
    except Exception:
        pass
    try:
        c = bdb()
        c.execute("CREATE TABLE IF NOT EXISTS users(uid INTEGER PRIMARY KEY,username TEXT,nickname TEXT,"
                  "updated_at TEXT DEFAULT CURRENT_TIMESTAMP)")
        _un = _pick_user_name(frm)
        _nk = (frm or {}).get("first_name") or (frm or {}).get("nickname") or ""
        _cur = c.execute("SELECT username,nickname FROM users WHERE uid=?", (int(uid),)).fetchone()
        if _cur:
            _un = _un or (_cur["username"] or "")
            _nk = _nk or (_cur["nickname"] or "")
        try:
            c.execute("ALTER TABLE users ADD COLUMN created_at TEXT DEFAULT ''")
        except Exception:
            pass
        c.execute("INSERT INTO users(uid,username,nickname,updated_at,created_at) "
                  "VALUES(?,?,?,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP) "
                  "ON CONFLICT(uid) DO UPDATE SET username=excluded.username,nickname=excluded.nickname,"
                  "updated_at=CURRENT_TIMESTAMP", (int(uid), _un, _nk))
        c.commit()
        c.close()
    except Exception as e:
        print("remember user error:", e, flush=True)


def user_info(uid):
    try:
        c = bdb()
        r = c.execute("SELECT username,nickname FROM users WHERE uid=?", (int(uid),)).fetchone()
        c.close()
        if r:
            return r["username"] or "", r["nickname"] or ""
    except Exception:
        pass
    return "", ""


def merchant_id(uid):
    c = bdb()
    c.execute("CREATE TABLE IF NOT EXISTS merchants(uid INTEGER PRIMARY KEY,mid TEXT,"
              "created_at TEXT DEFAULT CURRENT_TIMESTAMP)")
    r = c.execute("SELECT mid FROM merchants WHERE uid=?", (int(uid),)).fetchone()
    if r:
        c.close()
        return r["mid"]
    mid = "M" + hashlib.sha256(("qingtian:merchant:%s" % uid).encode()).hexdigest()[:9].upper()
    c.execute("INSERT OR IGNORE INTO merchants(uid,mid) VALUES(?,?)", (int(uid), mid))
    c.commit()
    c.close()
    return mid


def balance_of(uid):
    """账户金额 = 累计到账 − 已申请提现（含待处理）。"""
    try:
        paid, used, _ = pending_withdraw(uid)
        return round(float(paid) - float(used), 2)
    except Exception:
        return 0.0


def menu_text(uid=None):
    head = ["💠 <b>%s · 聚合收款（原生 H5）</b>" % BRAND, LINE]
    if uid:
        uname, nick = user_info(uid)
        head.append("用户 ID　<code>%s</code>" % uid)
        if uname:
            head.append("用户名　@%s" % uname)
        head.append("昵称　%s" % (nick or "—"))
        head.append("商户 ID　<code>%s</code>" % merchant_id(uid))
        head.append("账户金额　<b>¥%.2f</b>" % balance_of(uid))
        head.append("")
    return "\n".join(head) + MENU_BODY.format(brand=BRAND)


ST_LABEL_MY = {"paid": "✅ 已到账", "pending": "⏳ 待支付", "closed": "⌛ 已关闭", "failed": "❌ 支付失败"}


def orders_hub(chat_id, admin=False, p=0):
    page = 10
    c = bdb()
    day = datetime.now(TZ).strftime("%Y-%m-%d")

    def agg(where, args):
        r = c.execute("SELECT COUNT(*) n, COALESCE(SUM(CAST(cny AS REAL)),0) s FROM pay_orders WHERE " + where, args).fetchone()
        return r["n"], r["s"]

    if admin:
        dn, ds = agg("status='paid' AND substr(paid_at,1,10)=?", (day,))
        tn, ts = agg("status='paid'", ())
        w, args = "1=1", ()
    else:
        dn, ds = agg("chat_id=? AND status='paid' AND substr(paid_at,1,10)=?", (chat_id, day))
        tn, ts = agg("chat_id=? AND status='paid'", (chat_id,))
        w, args = "chat_id=?", (chat_id,)
    cnt = c.execute("SELECT COUNT(*) n FROM pay_orders WHERE " + w, args).fetchone()["n"]
    pages = max(1, (cnt + page - 1) // page)
    p = max(0, min(int(p), pages - 1))
    rows = [dict(r) for r in c.execute(
        "SELECT * FROM pay_orders WHERE " + w + " ORDER BY rowid DESC LIMIT ? OFFSET ?",
        tuple(args) + (page, p * page))]
    c.close()
    out = ["📄 <b>订单与收款</b>", LINE, "",
           "今日　<b>%d</b> 笔　<b>¥%s</b>" % (dn, money(int(round(ds * 100)))),
           "累计　<b>%d</b> 笔　<b>¥%s</b>" % (tn, money(int(round(ts * 100)))),
           "", "<b>明细</b>　<b>%d/%d</b> 页" % (p + 1, pages)]
    if not rows:
        out.append("暂无记录")
    for r in rows:
        st = ST_LABEL_MY.get(r["status"], r["status"])
        ch = "支付宝" if r["channel"] == "alipay" else "USDT"
        out.append("%s　<b>¥%s</b>　%s\n　　<code>%s</code>　%s"
                   % (st, money(int(round(float(r["cny"] or 0) * 100))), ch,
                      r["order_no"], (r["created_at"] or "")[5:16]))
    kb = []
    nav = []
    if p > 0:
        nav.append({"text": "« 上一页", "callback_data": "c:hub:%d" % (p - 1)})
    if p + 1 < pages:
        nav.append({"text": "下一页 »", "callback_data": "c:hub:%d" % (p + 1)})
    if nav:
        kb.append(nav)
    kb.append([{"text": "🔄 刷新", "callback_data": "c:hub:%d" % p},
               {"text": "« 返回", "callback_data": "menu"}])
    return "\n".join(out), {"inline_keyboard": kb}


def pending_withdraw(uid):
    c = bdb()
    c.execute("CREATE TABLE IF NOT EXISTS withdrawals(id INTEGER PRIMARY KEY AUTOINCREMENT,uid INTEGER,"
              "amount REAL,status TEXT DEFAULT 'pending',created_at TEXT DEFAULT CURRENT_TIMESTAMP)")
    rows = [dict(r) for r in c.execute("SELECT * FROM withdrawals WHERE uid=? ORDER BY id DESC LIMIT 5", (int(uid),))]
    row = c.execute("SELECT COALESCE(SUM(amount),0) s FROM withdrawals WHERE uid=? AND status IN ('pending','paid')",
                    (int(uid),)).fetchone()
    paid = c.execute("SELECT COALESCE(SUM(CAST(cny AS REAL) - COALESCE(fee,0)),0) s FROM pay_orders "
                     "WHERE chat_id=? AND status='paid' AND channel<>'listen'", (int(uid),)).fetchone()
    c.close()
    return paid["s"] or 0, row["s"] or 0, rows


def wd_addr_of(uid, kind="cny"):
    """kind: cny=支付宝账号, usdt=链上地址"""
    col = "addr" if kind == "cny" else "addr_usdt"
    try:
        c = bdb()
        c.execute("CREATE TABLE IF NOT EXISTS withdraw_addr(uid INTEGER PRIMARY KEY,addr TEXT,"
                  "addr_usdt TEXT,updated_at TEXT DEFAULT CURRENT_TIMESTAMP)")
        try:
            c.execute("ALTER TABLE withdraw_addr ADD COLUMN addr_usdt TEXT")
        except Exception:
            pass
        r = c.execute("SELECT %s v FROM withdraw_addr WHERE uid=?" % col, (int(uid),)).fetchone()
        c.close()
        return (r["v"] if r else "") or ""
    except Exception:
        return ""


def wd_addr_set(uid, addr, kind="cny"):
    col = "addr" if kind == "cny" else "addr_usdt"
    c = bdb()
    c.execute("CREATE TABLE IF NOT EXISTS withdraw_addr(uid INTEGER PRIMARY KEY,addr TEXT,"
              "addr_usdt TEXT,updated_at TEXT DEFAULT CURRENT_TIMESTAMP)")
    try:
        c.execute("ALTER TABLE withdraw_addr ADD COLUMN addr_usdt TEXT")
    except Exception:
        pass
    c.execute("INSERT INTO withdraw_addr(uid,%s,updated_at) VALUES(?,?,CURRENT_TIMESTAMP) "
              "ON CONFLICT(uid) DO UPDATE SET %s=excluded.%s,updated_at=CURRENT_TIMESTAMP"
              % (col, col, col), (int(uid), addr))
    c.commit(); c.close()


def withdraw_page(uid):
    paid, used, _ = pending_withdraw(uid)
    avail = round(paid - used, 2)
    addr = wd_addr_of(uid)
    uname, nick = user_info(uid)
    out = ["💸 <b>结算中心</b>", LINE, "",
           "账户　%s" % (nick or ("@" + uname if uname else "—")),
           "用户 ID　<code>%s</code>　商户 <code>%s</code>" % (uid, merchant_id(uid)),
           "",
           "<b>资产</b>",
           "累计到账　<b>¥%.2f</b>" % paid,
           "已申请　<b>¥%.2f</b>" % used,
           "可提现　<b>¥%.2f</b>" % avail,
           "",
           "服务费　监听 3% · 代收 支付宝 10% / USDT 3%",
           "手续费　低于 ¥500 收 ¥20，满 ¥500 免",
           "USDT 地址　%s" % ("<code>%s</code>" % wd_addr_of(uid, "usdt") if wd_addr_of(uid, "usdt") else "未绑定")]
    kb = [[{"text": "💰 申请提现", "callback_data": "c:wd:new"},
           {"text": "📜 提款记录", "callback_data": "c:wd:hist"}],
          [{"text": "💳 收款地址", "callback_data": "c:wd:addr"},
           {"text": "« 返回", "callback_data": "menu"}]]
    return "\n".join(out), {"inline_keyboard": kb}


WD_ST = {"pending": "⏳ 待打款", "paid": "✅ 已打款", "rejected": "⛔ 已驳回"}


def withdraw_history(uid, p=0):
    page = 10
    c = bdb()
    uid = int(uid)
    cnt = c.execute("SELECT COUNT(*) n FROM withdrawals WHERE uid=?", (uid,)).fetchone()["n"]
    okn = c.execute("SELECT COUNT(*) n, COALESCE(SUM(amount),0) s FROM withdrawals "
                    "WHERE uid=? AND status='paid'", (uid,)).fetchone()
    pdn = c.execute("SELECT COUNT(*) n, COALESCE(SUM(amount),0) s FROM withdrawals "
                    "WHERE uid=? AND status='pending'", (uid,)).fetchone()
    pages = max(1, (cnt + page - 1) // page)
    p = max(0, min(int(p), pages - 1))
    rows = [dict(r) for r in c.execute(
        "SELECT * FROM withdrawals WHERE uid=? ORDER BY id DESC LIMIT ? OFFSET ?",
        (uid, page, p * page))]
    c.close()
    out = ["📜 <b>提款记录</b>", LINE, "",
           "累计已打款　<b>%d</b> 笔　<b>¥%.2f</b>" % (okn["n"], float(okn["s"] or 0)),
           "待打款　<b>%d</b> 笔　<b>¥%.2f</b>" % (pdn["n"], float(pdn["s"] or 0)),
           "", "<b>明细</b>　<b>%d/%d</b> 页" % (p + 1, pages)]
    if not rows:
        out.append("暂无提款记录")
    for r in rows:
        addr = r.get("addr") or ""
        fee = float(r.get("fee") or 0)
        net = float(r.get("net") if r.get("net") is not None else (float(r["amount"] or 0) - fee))
        tail = ("　实付 ¥%.2f（手续费 ¥%.2f）" % (net, fee)) if fee else ("　实付 ¥%.2f" % net)
        if r.get("channel") == "usdt" and r.get("net_usdt"):
            tail += " ≈ %.2f USDT" % float(r["net_usdt"])
        out.append("%s　<b>¥%.2f</b>%s\n　　<code>WD%d</code>　%s\n　　<code>%s</code>"
                   % (WD_ST.get(r["status"], r["status"]), float(r["amount"] or 0), tail,
                      r["id"], (r.get("created_at") or "")[5:16], (addr or "—")[:42]))
    kb = []
    nav = []
    if p > 0:
        nav.append({"text": "« 上一页", "callback_data": "c:wd:hist:%d" % (p - 1)})
    if p + 1 < pages:
        nav.append({"text": "下一页 »", "callback_data": "c:wd:hist:%d" % (p + 1)})
    if nav:
        kb.append(nav)
    kb.append([{"text": "🔄 刷新", "callback_data": "c:wd:hist:%d" % p},
               {"text": "« 返回", "callback_data": "c:wd"}])
    return "\n".join(out), {"inline_keyboard": kb}


def addr_page(uid):
    wallet = wd_addr_of(uid, "usdt")
    out = ["💳 <b>收款钱包</b>", LINE, "",
           "USDT 地址　%s" % ("<code>%s</code>" % wallet if wallet else "未绑定"),
           "",
           "提现一律按 USDT 打款到这个地址。",
           "直接发新地址即覆盖旧地址，立即生效。"]
    btn = "✏️ 更换地址" if wallet else "➕ 绑定地址"
    kb = [[{"text": btn, "callback_data": "c:wd:setu"}],
          [{"text": "🪙 监听到账 USDT", "callback_data": "c:list:usdt"}],
          [{"text": "« 返回", "callback_data": "c:wd"}]]
    return "\n".join(out), {"inline_keyboard": kb}


WD_FEE = 20.0
WD_FREE = 500.0


def wd_fee_of(amount):
    return 0.0 if float(amount) >= WD_FREE else WD_FEE


_WD_LOCK = threading.Lock()


def withdraw_apply(uid, amount, ch="usdt"):
    """串行化提交，杜绝连点多次生成多张提现单。"""
    with _WD_LOCK:
        return _withdraw_apply(uid, amount, ch)


def _withdraw_apply(uid, amount, ch="usdt"):
    addr = wd_addr_of(uid, "usdt")
    if not addr:
        return False, "请先绑定 USDT 收款地址，再申请提现"
    paid, used, _ = pending_withdraw(uid)
    avail = round(paid - used, 2)
    fee = wd_fee_of(amount)
    net = round(float(amount) - fee, 2)
    if amount < 1:
        return False, "最低提现 1.00 CNY"
    if net <= 0:
        return False, "低于 ¥500 收 ¥20 手续费，提现金额需大于 20.00 CNY"
    if amount > avail:
        return False, "可提现 ¥%.2f，%.2f 超出余额" % (avail, amount)
    rate = float(usdt_rate()) if ch == "usdt" else 0.0
    net_usdt = round(net / rate, 2) if ch == "usdt" and rate else 0.0
    c = bdb()
    try:
        _dup = c.execute("SELECT 1 FROM withdrawals WHERE uid=? AND status='pending' "
                         "AND ABS(amount-?)<0.005 AND created_at >= datetime('now','-90 seconds') LIMIT 1",
                         (int(uid), round(float(amount), 2))).fetchone()
    except Exception:
        _dup = None
    if _dup:
        c.close()
        return False, "这笔提现刚提交过，等待打款即可，无需重复申请"

    for col in ("addr TEXT", "fee REAL", "net REAL", "channel TEXT", "rate REAL", "net_usdt REAL"):
        try:
            c.execute("ALTER TABLE withdrawals ADD COLUMN " + col)
        except Exception:
            pass
    cur = c.execute("INSERT INTO withdrawals(uid,amount,status,addr,fee,net,channel,rate,net_usdt) "
                    "VALUES(?,?,'pending',?,?,?,?,?,?)",
                    (int(uid), round(amount, 2), addr, fee, net, ch, rate, net_usdt))
    wid = cur.lastrowid
    c.commit(); c.close()
    lines = ["💸 <b>提现待打款</b>", LINE, "",
             "方式　<b>USDT</b>",
             "金额　<b>¥%.2f</b>" % amount,
             "手续费　<b>¥%.2f</b>%s" % (fee, "" if fee else "（满 500 免收）"),
             "实付　<b>¥%.2f</b>" % net,
             "折算　<b>%.2f USDT</b>（1 USDT ≈ %.4f CNY）" % (net_usdt, rate)]
    lines += ["收款地址　<code>%s</code>" % addr,
              "用户　<code>%s</code>" % uid,
              "商户　<code>%s</code>" % merchant_id(uid),
              "单号　<code>WD%d</code>" % wid]
    msg = "\n".join(lines)
    kb = {"inline_keyboard": [[{"text": "✅ 已打款", "callback_data": "c:wd:pay:%d" % wid},
                               {"text": "⛔ 驳回", "callback_data": "c:wd:reject:%d" % wid}]]}
    try:
        send(msg, kb, chat_id=int(gs("chat_id") or 0))
    except Exception as e:
        print("withdraw notify error:", e, flush=True)
    return True, ("已提交 <b>¥%.2f</b>，手续费 <b>¥%.2f</b>\n"
                  "实付 <b>¥%.2f</b> ≈ <b>%.2f USDT</b>（按 1 USDT ≈ %.4f 锁定）\n"
                  "收款地址 <code>%s</code>" % (amount, fee, net, net_usdt, rate, addr))


def wd_mark(wid, st):
    c = bdb()
    r = c.execute("SELECT * FROM withdrawals WHERE id=?", (int(wid),)).fetchone()
    if not r:
        c.close()
        return None
    c.execute("UPDATE withdrawals SET status=? WHERE id=?", (st, int(wid)))
    c.commit(); c.close()
    return dict(r)


def wd_notify_user(wid, st):
    r = wd_mark(wid, st)
    if not r:
        return False
    if st == "paid":
        fee = float(r.get("fee") or 0)
        net = float(r.get("net") if r.get("net") is not None else (float(r["amount"] or 0) - fee))
        usdt_txt = ("折算　<b>%.2f USDT</b>\n" % float(r["net_usdt"])) if r.get("net_usdt") else ""
        t = ("💸 <b>提现已打款</b>\n" + LINE + "\n\n"
             "金额　<b>¥%.2f</b>\n"
             "手续费　<b>¥%.2f</b>\n"
             "实付　<b>¥%.2f</b>\n" % (float(r["amount"] or 0), fee, net) + usdt_txt +
             "收款地址　<code>%s</code>" % (r.get("addr") or ""))
    else:
        t = ("💸 <b>提现已驳回</b>\n" + LINE + "\n\n"
             "金额　<b>¥%.2f</b>\n\n"
             "如地址有误，请在「结算中心 → 收款地址」更新后重新申请。" % float(r["amount"] or 0))
    try:
        send(t, {"inline_keyboard": [[{"text": "💸 结算中心", "callback_data": "c:wd"}]]},
             chat_id=int(r["uid"]))
    except Exception as e:
        print("wd notify user error:", e, flush=True)
    return True


def amount_picker():
    amts = ["1", "10", "50", "100", "200", "500", "1000"]
    rows = [[{"text": "¥" + a, "callback_data": "c:set:" + a} for a in amts[:3]],
            [{"text": "¥" + a, "callback_data": "c:set:" + a} for a in amts[3:6]],
            [{"text": "¥" + amts[6], "callback_data": "c:set:" + amts[6]}]]
    rows[-1].append({"text": "✍️ 自定义金额", "callback_data": "c:custom"})
    rows.append([{"text": "« 返回", "callback_data": "menu"}])
    return ("💰 <b>发起收款</b>\n" + LINE + "\n\n"
            "选择收款金额，或直接发送数字（支持两位小数）\n"
            "单笔限额 1 – 1000 CNY"), {"inline_keyboard": rows}


def my_orders(chat_id, p=0):
    page = max(1, int(PAGE))
    c = bdb()
    cnt = c.execute("SELECT COUNT(*) n FROM pay_orders WHERE chat_id=?", (chat_id,)).fetchone()["n"]
    rows = [dict(r) for r in c.execute(
        "SELECT * FROM pay_orders WHERE chat_id=? ORDER BY rowid DESC LIMIT ? OFFSET ?",
        (chat_id, page, p * page))]
    c.close()
    out = ["📄 <b>我的订单</b>", LINE, ""]
    if not rows:
        out.append("还没有收款记录。\n发一个金额给我，就能生成收款码。")
    for r in rows:
        st = ST_LABEL_MY.get(r["status"], r["status"])
        tm = (r["created_at"] or "")[5:16]
        out.append(f"{st}　<b>¥{r['cny']}</b>\n　　<code>{r['order_no']}</code>　{tm}")
    kb_rows = []
    if p > 0 or (p + 1) * page < cnt:
        nav = []
        if p > 0:
            nav.append({"text": "« 上一页", "callback_data": "c:my:%d" % (p - 1)})
        if (p + 1) * page < cnt:
            nav.append({"text": "下一页 »", "callback_data": "c:my:%d" % (p + 1)})
        kb_rows.append(nav)
    kb_rows.append([{"text": "🔄 刷新", "callback_data": "c:my:%d" % p},
                    {"text": "💰 发起收款", "callback_data": "c:amt"},
                    {"text": "« 返回", "callback_data": "menu"}])
    return "\n".join(out), {"inline_keyboard": kb_rows}


RATE_CACHE = "/var/lib/safew-bot/rates.json"


def _fetch(url, timeout=12):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def boc_usd():
    """中国银行外汇牌价：现汇买入/现钞买入/现汇卖出/中行折算价。"""
    h = _fetch("https://www.boc.cn/sourcedb/whpj/index.html").decode("utf-8", "ignore")
    i = h.find("美元")
    if i < 0:
        return None
    seg = h[i:i + 900]
    cells = [re.sub(r"<[^>]+>", "", c).strip() for c in re.findall(r"<td[^>]*>(.*?)</td>", seg, re.S)]
    nums = [c for c in cells if re.fullmatch(r"\d+\.\d+", c)]
    if len(nums) < 5:
        return None
    stamp = ""
    for c in cells:
        m = re.search(r"\d{4}/\d{1,2}/\d{1,2}\s+\d{1,2}:\d{2}:\d{2}", c)
        if m:
            stamp = m.group(0)
            break
    return {"buy": float(nums[0]), "cash": float(nums[1]), "sell": float(nums[2]),
            "mid": float(nums[4]), "stamp": stamp}


def cmb_usd():
    """招商银行外汇牌价：现汇买入 rthBid / 现钞买入 rtbBid / 现汇卖出 rthOfr。"""
    d = json.loads(_fetch("https://fx.cmbchina.com/api/v1/fx/rate").decode("utf-8", "ignore"))
    for r in d.get("body") or []:
        if "美元" in str(r.get("ccyNbr") or ""):
            return {"buy": float(r.get("rthBid")), "cash": float(r.get("rtbBid")),
                    "sell": float(r.get("rthOfr")),
                    "stamp": "%s %s" % (r.get("ratDat") or "", r.get("ratTim") or "")}
    return None


def market_usd():
    d = json.loads(_fetch("https://open.er-api.com/v6/latest/USD", timeout=15).decode("utf-8", "ignore"))
    v = (d.get("rates") or {}).get("CNY")
    return float(v) if v else None


def _try(fn, tries=2, gap=1.0):
    last = None
    for i in range(tries):
        try:
            return fn()
        except Exception as e:
            last = e
            time.sleep(gap)
    print("rate source fail:", getattr(fn, "__name__", fn), last, flush=True)
    return None


def _refresh_rates():
    c = {"ts": time.time()}
    c["boc"] = _try(boc_usd)
    c["cmb"] = _try(cmb_usd)
    c["mkt"] = _try(market_usd)
    try:
        c["usdt"] = float(usdt_rate())
    except Exception:
        c["usdt"] = None
    try:
        os.makedirs(os.path.dirname(RATE_CACHE), exist_ok=True)
        with open(RATE_CACHE, "w", encoding="utf-8") as f:
            json.dump(c, f, ensure_ascii=False)
    except Exception:
        pass
    return c


def rates_data():
    c = {}
    try:
        with open(RATE_CACHE, "r", encoding="utf-8") as f:
            c = json.load(f)
    except Exception:
        c = {}
    if c and time.time() - float(c.get("ts") or 0) < 600:
        return c
    if c:
        # 有旧数据：先秒回，后台刷新
        def _bg():
            try:
                _refresh_rates()
            except Exception:
                pass
        threading.Thread(target=_bg, daemon=True).start()
        return c
    return _refresh_rates()


def rate_page():
    c = rates_data()
    now = datetime.now(TZ).strftime("%Y-%m-%d %H:%M")
    boc, cmb = c.get("boc"), c.get("cmb")
    out = ["💱 <b>实时汇率</b>", LINE, "",
           "日期　%s（UTC+8）" % now, "",
           "1 USD 兑换 CNY（单位：元）", ""]
    if boc:
        out.append("中国银行　买入 <b>%.4f</b>　卖出 %.4f" % (boc["buy"] / 100, boc["sell"] / 100))
    if cmb:
        out.append("招商银行　买入 <b>%.4f</b>　卖出 %.4f" % (cmb["buy"] / 100, cmb["sell"] / 100))
    if c.get("mkt"):
        out.append("市场参考　<b>%.4f</b>" % c["mkt"])
    if c.get("usdt"):
        out.append("USDT 参考　<b>%.4f</b>" % c["usdt"])
    if not (boc or cmb):
        out.append("银行牌价源暂不可用，稍后再刷新。")
    stamps = [x["stamp"] for x in (boc, cmb) if x and x.get("stamp")]
    if stamps:
        out += ["", "牌价时间　%s" % stamps[0]]
    out += ["", "银行牌价为现汇买入/卖出价；USDT 为本站结算参考价，"
                "实际金额以下单时锁定的为准。"]
    return "\n".join(out), {"inline_keyboard": [[{"text": "🔄 刷新", "callback_data": "c:rate"},
                                                 {"text": "« 返回", "callback_data": "menu"}]]}


LISTENER_MAX = int(os.getenv("LISTENER_MAX", "5"))


def listeners():
    c = bdb()
    c.execute("CREATE TABLE IF NOT EXISTS listeners(uid INTEGER PRIMARY KEY,name TEXT,"
              "added_at TEXT DEFAULT CURRENT_TIMESTAMP)")
    rows = [dict(r) for r in c.execute("SELECT * FROM listeners ORDER BY added_at")]
    c.close()
    return rows


def listener_add(uid):
    rows = listeners()
    if any(int(r["uid"]) == int(uid) for r in rows):
        return False, "该用户已在监听列表里"
    if len(rows) >= LISTENER_MAX:
        return False, "监听用户已满 %d 位，先删一个再加" % LISTENER_MAX
    c = bdb()
    c.execute("INSERT OR IGNORE INTO listeners(uid,name) VALUES(?,?)", (int(uid), str(uid)))
    c.commit()
    c.close()
    return True, "已添加监听用户 <code>%s</code>" % uid


def listener_del(uid):
    c = bdb()
    n = c.execute("DELETE FROM listeners WHERE uid=?", (int(uid),)).rowcount
    c.commit()
    c.close()
    return n > 0


def lusdt_get(uid):
    try:
        return gs("lusdt@%d" % int(uid)) or ""
    except Exception:
        return ""


def lusdt_set(uid, addr):
    ss("lusdt@%d" % int(uid), str(addr or "").strip())


def lusdt_page(uid):
    a = lusdt_get(uid)
    out = ["🪙 <b>监听到账 USDT</b>", LINE, "",
           "网络　TRC20（TRON）",
           "地址　%s" % ("<code>%s</code>" % a if a else "未绑定"),
           "",
           "付款方把 USDT 打到这个地址，到账即时播报。",
           "直接发新地址即覆盖旧地址，立即生效，历史到账记录不受影响。"]
    btn = "✏️ 更换地址" if a else "➕ 绑定地址"
    kb = [[{"text": btn, "callback_data": "c:list:usdt"}],
          [{"text": "« 返回", "callback_data": "c:list"}]]
    return "\n".join(out), {"inline_keyboard": kb}


def lusdt_valid(a):
    a = (a or "").strip()
    if re.fullmatch(r"T[1-9A-HJ-NP-Za-km-z]{33}", a):
        return "TRC20"
    if re.fullmatch(r"0x[0-9a-fA-F]{40}", a):
        return "ERC20"
    return ""


def listeners_page():
    rows = listeners()
    out = ["👥 <b>监听用户</b>", LINE, "",
           "到账时同时推送给下列用户，最多 %d 位" % LISTENER_MAX, ""]
    if rows:
        for i, r in enumerate(rows, 1):
            out.append("%d. <code>%s</code>" % (i, r["uid"]))
    else:
        out.append("暂无监听用户。")
    out += ["", "对方需要先给机器人发过 /start，否则收不到播报。"]
    kb = []
    dels = [{"text": "❌ 删除 " + str(r["uid"]), "callback_data": "c:list:del:" + str(r["uid"])} for r in rows]
    for i in range(0, len(dels), 2):
        kb.append(dels[i:i + 2])
    tail = []
    if len(rows) < LISTENER_MAX:
        tail.append({"text": "➕ 添加监听用户", "callback_data": "c:list:add"})
    kb.append([{"text": "🪙 监听到账 USDT", "callback_data": "c:list:usdt"}])
    tail.append({"text": "« 返回", "callback_data": "menu"})
    kb.append(tail)
    return "\n".join(out), {"inline_keyboard": kb}


def notify_listeners(msg):
    for r in listeners():
        try:
            send(msg, chat_id=r["uid"])
        except Exception as e:
            print("listener push error:", r["uid"], e, flush=True)


def help_page():
    txt = ("🛟 <b>联系客服</b>\n" + LINE + "\n\n"
           "遇到未到账、金额不符、需要退款或对账，直接把订单号发到本对话，"
           "管理员会收到并处理。\n\n"
           "订单号可以在「我的订单」里点一下复制。\n"
           "响应时间：每天 09:00 – 24:00，一般 5 分钟内。")
    return txt, {"inline_keyboard": [[{"text": "📄 订单与收款", "callback_data": "c:hub:0"},
                                      {"text": "« 返回", "callback_data": "menu"}]]}


def _lc_migrate():
    c = bdb()
    for sql in [
        "CREATE TABLE IF NOT EXISTS user_pay(uid INTEGER PRIMARY KEY,qr_file TEXT,qr_text TEXT,"
        "token TEXT,last_seen TEXT,active INTEGER DEFAULT 0,fee_rate REAL DEFAULT 0.03,opened_at TEXT)",
        "ALTER TABLE user_pay ADD COLUMN active INTEGER DEFAULT 0",
        "ALTER TABLE user_pay ADD COLUMN fee_rate REAL DEFAULT 0.03",
        "ALTER TABLE user_pay ADD COLUMN opened_at TEXT",
        "ALTER TABLE pay_orders ADD COLUMN fee REAL DEFAULT 0",
        "ALTER TABLE pay_orders ADD COLUMN mode TEXT DEFAULT ''",
    ]:
        try:
            c.execute(sql)
        except Exception:
            pass
    c.commit(); c.close()


try:
    _lc_migrate()
except Exception as _e:
    print("lc migrate error:", _e, flush=True)

LC_PRICE = float(os.getenv("LC_PRICE", "88"))
PLAT_FEE_ALIPAY = float(os.getenv("PLAT_FEE_ALIPAY", "0.10"))
PLAT_FEE_USDT = float(os.getenv("PLAT_FEE_USDT", "0.03"))
LC_FEE = float(os.getenv("LC_FEE", "0.03"))


def lc_active(uid):
    try:
        if is_admin(uid):
            return True
        return int(up_get(uid).get("active") or 0) == 1
    except Exception:
        return False


def lc_activate(uid):
    c = bdb()
    c.execute("CREATE TABLE IF NOT EXISTS user_pay(uid INTEGER PRIMARY KEY,qr_file TEXT,qr_text TEXT,"
              "token TEXT,last_seen TEXT,active INTEGER DEFAULT 0,fee_rate REAL DEFAULT 0.03,opened_at TEXT)")
    c.execute("INSERT INTO user_pay(uid,active,opened_at) VALUES(?,1,CURRENT_TIMESTAMP) "
              "ON CONFLICT(uid) DO UPDATE SET active=1, opened_at=COALESCE(opened_at,CURRENT_TIMESTAMP)",
              (int(uid),))
    c.commit(); c.close()


def order_fee_rate(row):
    """监听自有码 3%；代收 支付宝 10%、USDT 3%；开通单和管理员 0。"""
    try:
        if row["channel"] == "listen":
            return 0.0
        uid = int(row["chat_id"] or 0)
        if uid and is_admin(uid):
            return 0.0
        mode = ""
        try:
            mode = row["mode"] or ""
        except Exception:
            mode = ""
        if mode == "own":
            return LC_FEE
        return PLAT_FEE_USDT if row["channel"] == "usdt" else PLAT_FEE_ALIPAY
    except Exception:
        return LC_FEE


def fee_rate_of(uid):
    try:
        if is_admin(uid):
            return 0.0
        r = up_get(uid).get("fee_rate")
        return float(r) if r not in (None, "") else LC_FEE
    except Exception:
        return LC_FEE


def qr_file_bytes(file_id):
    d = tg_json("getFile", {"file_id": file_id})
    fp = str(((d.get("result") or {}).get("file_path")) or "")
    if not fp:
        raise RuntimeError("no_file_path")
    with urllib.request.urlopen(BASE + "/file/bot" + TOKEN + "/" + fp, timeout=25) as r:
        return r.read()


def up_get(uid):
    try:
        c = bdb()
        c.execute("CREATE TABLE IF NOT EXISTS user_pay(uid INTEGER PRIMARY KEY,qr_file TEXT,"
                  "qr_text TEXT,token TEXT,last_seen TEXT)")
        r = c.execute("SELECT * FROM user_pay WHERE uid=?", (int(uid),)).fetchone()
        c.close()
        return dict(r) if r else {}
    except Exception:
        return {}


def up_token(uid):
    d = up_get(uid)
    if d.get("token"):
        return d["token"]
    tok = "LT" + hashlib.sha256(("listen:%s:%s" % (uid, HOOK_KEY)).encode()).hexdigest()[:22]
    c = bdb()
    c.execute("CREATE TABLE IF NOT EXISTS user_pay(uid INTEGER PRIMARY KEY,qr_file TEXT,"
              "qr_text TEXT,token TEXT,last_seen TEXT)")
    c.execute("INSERT INTO user_pay(uid,token) VALUES(?,?) ON CONFLICT(uid) DO UPDATE SET token=excluded.token",
              (int(uid), tok))
    c.commit(); c.close()
    return tok


def up_set(uid, kind, value):
    c = bdb()
    c.execute("CREATE TABLE IF NOT EXISTS user_pay(uid INTEGER PRIMARY KEY,qr_file TEXT,"
              "qr_text TEXT,token TEXT,last_seen TEXT)")
    col = "qr_file" if kind == "file" else "qr_text"
    c.execute("INSERT INTO user_pay(uid,%s) VALUES(?,?) ON CONFLICT(uid) DO UPDATE SET %s=excluded.%s"
              % (col, col, col), (int(uid), value))
    c.commit(); c.close()


def up_touch(uid):
    try:
        c = bdb()
        c.execute("UPDATE user_pay SET last_seen=CURRENT_TIMESTAMP WHERE uid=?", (int(uid),))
        c.commit(); c.close()
    except Exception:
        pass


def up_uid_by_token(token):
    try:
        c = bdb()
        r = c.execute("SELECT uid FROM user_pay WHERE token=?", (str(token),)).fetchone()
        c.close()
        return int(r["uid"]) if r else 0
    except Exception:
        return 0


def listen_open(uid):
    """生成 88 元监听开通单，返回 (订单号, 二维码内容)。"""
    no = new_order('listen', LC_PRICE)['order_no']
    c = bdb()
    c.execute("UPDATE pay_orders SET chat_id=? WHERE order_no=?", (int(uid), no))
    c.commit(); c.close()
    svc, content = qtpay_create_ex(LC_PRICE, no)
    map_svc(no, svc)
    threading.Thread(target=qtpay_watch, args=(no, svc), daemon=True).start()
    return no, content


def listen_center(uid, admin=False):
    d = up_get(uid)
    active = admin or int(d.get("active") or 0) == 1
    wallet = wd_addr_of(uid, "usdt")
    has_qr = bool(d.get("qr_file") or d.get("qr_text"))
    last = (d.get("last_seen") or "")[5:16]
    online = False
    if d.get("last_seen"):
        try:
            c = bdb()
            r = c.execute("SELECT (julianday('now')-julianday(?))*24*60 m FROM (SELECT ? t)",
                          (d["last_seen"], d["last_seen"])).fetchone()
            c.close()
            online = r and r["m"] is not None and float(r["m"]) <= 15
        except Exception:
            online = False
    alipay_state = "未绑定收款码" if not has_qr else ("在线" if online else "已绑定 · 待接入")
    try:
        c = bdb()
        r = c.execute("SELECT COUNT(*) n, COALESCE(SUM(CAST(cny AS REAL)),0) s FROM pay_orders "
                      "WHERE chat_id=? AND status='paid' AND channel<>'listen' AND substr(paid_at,1,10)=?",
                      (int(uid), datetime.now(TZ).strftime("%Y-%m-%d"))).fetchone()
        c.close()
        dn, ds = r["n"], r["s"]
    except Exception:
        dn, ds = 0, 0
    out = ["☁️ <b>云端监听</b>", LINE, "",
           "<b>支付宝 · 自有收款码</b>",
           "服务　<b>%s</b>" % ("已开通 · 长期" if active else "未开通"),
           "开通费　%s" % ("—（管理员免费）" if admin else ("已付 ¥%.0f" % LC_PRICE if active else "¥%.0f 一次性" % LC_PRICE)),
           "服务费　%d%%/笔（到账即扣）" % int(round(LC_FEE * 100)),
           "代收　支付宝 %d%% / USDT %d%%" % (int(round(PLAT_FEE_ALIPAY * 100)), int(round(PLAT_FEE_USDT * 100))),
           "收款码　%s" % ("已绑定" if has_qr else "未绑定"),
           "监听　<b>%s</b>" % alipay_state,
           "最近回调　%s" % (last if d.get("last_seen") else "—"),
           "",
           "<b>USDT · 链上地址</b>",
           "地址　%s" % ("<code>%s</code>" % wallet if wallet else "未绑定"),
           "",
           "今日到账　<b>%d</b> 笔　<b>¥%.2f</b>" % (dn, ds),
           "",
           "钱直接进你自己的收款码，我们只做到账监听和播报。"]
    if active:
        row1 = [{"text": ("✏️ 换收款码" if has_qr else "➕ 绑定收款码"), "callback_data": "c:listen:qr"},
                {"text": "🔌 接入监听", "callback_data": "c:listen:how"}]
    else:
        row1 = [{"text": "💳 开通监听 ¥%.0f" % LC_PRICE, "callback_data": "c:listen:open"},
                {"text": "🔌 接入监听", "callback_data": "c:listen:how"}]
    row2 = [{"text": ("✏️ USDT 地址" if wallet else "➕ USDT 地址"), "callback_data": "c:listen:set"},
            {"text": "« 返回", "callback_data": "menu"}]
    rows = [row1, row2]
    if admin:
        rows.append([{"text": "🔔 播报开关", "callback_data": "mute"}])
    return "\n".join(out), {"inline_keyboard": rows}


def listen_how(uid):
    tok = up_token(uid)
    out = ["🔌 <b>接入监听</b>", LINE, "",
           "把你的支付宝到账通知转发到下面这个地址，云端就能实时确认并播报。",
           "",
           "地址　<code>https://pay-api.lynli.me/hook/alipay</code>",
           "密钥　<code>%s</code>" % tok,
           "",
           "请求体（JSON 或表单都行）",
           "<code>{\"token\":\"%s\",\"amount\":\"100.00\",\"trade_no\":\"支付宝流水号\"}</code>" % tok,
           "",
           "手机端用通知转发类工具填上面的地址和密钥即可，不用装专用 App。",
           "到账金额与你发出的订单金额一致时自动确认。",
           "",
           "<b>自有码 API</b>（同一把密钥）",
           "<code>POST https://pay-api.lynli.me/self/qr</code>",
           "头　<code>X-Token: 密钥</code>",
           "体　<code>{\"amount\":\"100.00\"}</code>",
           "返回　order_no、qr_image（你的收款码图片地址）"]
    kb = [[{"text": "📋 复制密钥", "callback_data": "c:listen:tok"},
           {"text": "« 返回", "callback_data": "c:listen"}],
          [{"text": "☁️ 云端监听", "callback_data": "c:listen"}]]
    return "\n".join(out), {"inline_keyboard": [kb[0]]}


def api_key_sync(uid):
    """把商户 ID 直接注册为可用密钥：Bearer 商户ID 即可调用，无需审核。"""
    try:
        mid = merchant_id(uid)
    except Exception as e:
        print("merchant_id error:", e, flush=True)
        return ""
    try:
        c = sqlite3.connect(QT_DB, timeout=10)
        c.row_factory = sqlite3.Row
        sid = "sitebot%d" % int(uid)
        kid = "keybot%d" % int(uid)
        h = hashlib.sha256(mid.encode()).hexdigest()
        if not c.execute("SELECT id FROM business_sites WHERE id=?", (sid,)).fetchone():
            c.execute("INSERT INTO business_sites(id,name,slug,status,delivery_mode) "
                      "VALUES(?,?,?,'active','internal')",
                      (sid, "商户 %s" % mid, "bot-%s" % mid))
        k = c.execute("SELECT id,secret_hash,status FROM site_api_keys WHERE id=?", (kid,)).fetchone()
        if not k:
            c.execute("INSERT INTO site_api_keys(id,site_id,label,key_prefix,secret_hash,status) "
                      "VALUES(?,?,'商户ID',?,?,'active')", (kid, sid, mid[:8], h))
        elif k["secret_hash"] != h or k["status"] != "active":
            c.execute("UPDATE site_api_keys SET secret_hash=?,status='active' WHERE id=?", (h, kid))
        c.commit()
        c.close()
    except Exception as e:
        print("api key sync error:", e, flush=True)
    return mid


def api_state(uid):
    try:
        c = bdb()
        c.execute("CREATE TABLE IF NOT EXISTS api_apps(uid INTEGER PRIMARY KEY,status TEXT,"
                  "created_at TEXT DEFAULT CURRENT_TIMESTAMP)")
        r = c.execute("SELECT status FROM api_apps WHERE uid=?", (int(uid),)).fetchone()
        c.close()
        return (r["status"] if r else "") or ""
    except Exception:
        return ""


def api_set(uid, st):
    c = bdb()
    c.execute("CREATE TABLE IF NOT EXISTS api_apps(uid INTEGER PRIMARY KEY,status TEXT,"
              "created_at TEXT DEFAULT CURRENT_TIMESTAMP)")
    c.execute("INSERT INTO api_apps(uid,status,created_at) VALUES(?,?,CURRENT_TIMESTAMP) "
              "ON CONFLICT(uid) DO UPDATE SET status=excluded.status", (int(uid), st))
    c.commit(); c.close()


ADMIN_DM = os.getenv("ADMIN_DM", "https://safew.im/@shuji1")

API_RULES = ("本接口仅提供给合法经营的商户使用。\n"
             "严禁接入黑钱、混币、跑分、赌博、诈骗、洗钱及任何违法资金。\n"
             "资金链路全程留痕，一经发现违规，立即封停账户、拉黑商户并固定证据报警。")


def api_app_page(uid):
    mid = api_key_sync(uid)
    out = ["🔌 <b>支付接口</b>", LINE, "",
           "状态　<b>已开通</b>（无需审核，直接可调）",
           "",
           "<b>你的密钥 = 商户 ID</b>",
           "<code>%s</code>" % (mid or "—"),
           "",
           "请求头这样带：",
           "<code>Authorization: Bearer %s</code>" % (mid or "你的商户ID"),
           "",
           "接口域名　<code>https://pay-api.lynli.me</code>",
           "下单　<code>POST /api/v1/payments</code>",
           "查单　<code>GET /api/v1/orders/{order_no}</code>",
           "取码　<code>GET /api/v1/orders/{order_no}/qr</code>",
           "",
           "参数最少三个：external_order_no、amount、subject，",
           "payment_method 不填默认 alipay_qr，USDT 填 usdt。",
           "",
           "商户 ID 就是密钥，别公开贴到前端或截图外发。"]
    kb = {"inline_keyboard": [
        [{"text": "📘 完整文档", "callback_data": "c:apidoc"},
         {"text": "« 返回", "callback_data": "menu"}]]}
    return "\n".join(out), kb


ADM_BACK = {"inline_keyboard": [[{"text": "« 返回管理面板", "callback_data": "c:adm"}]]}


def _adm_stats():
    c = bdb()
    try:
        def one(sql, args=()):
            r = c.execute(sql, args).fetchone()
            return (r[0] or 0) if r else 0
        calls = one("SELECT COUNT(*) FROM pay_orders WHERE date(created_at,'+8 hours')=date('now','+8 hours')")
        newu = one("SELECT COUNT(*) FROM users WHERE date(COALESCE(created_at,updated_at),'+8 hours')"
                   "=date('now','+8 hours')")
        totu = one("SELECT COUNT(*) FROM users")
        inn = one("SELECT COUNT(*) FROM pay_orders WHERE status='paid' "
                  "AND date(COALESCE(paid_at,created_at),'+8 hours')=date('now','+8 hours')")
        inamt = one("SELECT COALESCE(SUM(CAST(cny AS REAL)),0) FROM pay_orders WHERE status='paid' "
                    "AND date(COALESCE(paid_at,created_at),'+8 hours')=date('now','+8 hours')")
        fee = one("SELECT COALESCE(SUM(COALESCE(fee,0)),0) FROM pay_orders WHERE status='paid' "
                  "AND date(COALESCE(paid_at,created_at),'+8 hours')=date('now','+8 hours')")
        wdn = one("SELECT COUNT(*) FROM withdrawals WHERE date(created_at,'+8 hours')=date('now','+8 hours')")
        wdamt = one("SELECT COALESCE(SUM(amount),0) FROM withdrawals "
                    "WHERE date(created_at,'+8 hours')=date('now','+8 hours')")
    except Exception as e:
        print("adm stats error:", e, flush=True)
        calls = newu = totu = inn = inamt = fee = wdn = wdamt = 0
    c.close()
    return calls, newu, totu, inn, inamt, fee, wdn, wdamt


def admin_home():
    calls, newu, totu, inn, inamt, fee, wdn, wdamt = _adm_stats()
    day = datetime.now(TZ).strftime("%Y-%m-%d")
    out = ["🛠 <b>晴天支付 · 管理面板</b>", LINE,
           "%s　UTC+8" % day, "",
           "今日调用　<b>%d</b> 次" % calls,
           "新用户　　<b>%d</b> 人" % newu,
           "总用户　　<b>%d</b> 人" % totu,
           "",
           "今日入金　<b>¥%.2f</b>　%d 笔" % (inamt, inn),
           "今日提现　<b>¥%.2f</b>　%d 笔" % (wdamt, wdn),
           "今日服务费　<b>¥%.2f</b>" % fee]
    kb = {"inline_keyboard": [
        [{"text": "🔌 支付接口", "callback_data": "c:adm:api"},
         {"text": "👥 用户概览", "callback_data": "c:adm:users"}],
        [{"text": "📄 订单概览", "callback_data": "c:adm:orders"},
         {"text": "💸 提现概览", "callback_data": "c:adm:wd"}],
        [{"text": "💰 入金概览", "callback_data": "c:adm:in"},
         {"text": "🛠 接口申请", "callback_data": "c:adm:apply"}],
        [{"text": "📢 推送消息", "callback_data": "c:adm:push"},
         {"text": "« 返回主菜单", "callback_data": "menu"}]]}
    return "\n".join(out), kb


def admin_users_page(p=0):
    page = 8
    c = bdb()
    try:
        tot = c.execute("SELECT COUNT(*) n FROM users").fetchone()["n"]
        d1 = c.execute("SELECT COUNT(*) n FROM users WHERE date(COALESCE(created_at,updated_at),'+8 hours')"
                       "=date('now','+8 hours')").fetchone()["n"]
        a1 = c.execute("SELECT COUNT(*) n FROM users WHERE updated_at>=datetime('now','-1 day')").fetchone()["n"]
        a7 = c.execute("SELECT COUNT(*) n FROM users WHERE updated_at>=datetime('now','-7 day')").fetchone()["n"]
        pages = max(1, (tot + page - 1) // page)
        p = max(0, min(int(p), pages - 1))
        rows = [dict(r) for r in c.execute(
            "SELECT uid,nickname,username,COALESCE(created_at,updated_at) ca,updated_at "
            "FROM users ORDER BY updated_at DESC LIMIT ? OFFSET ?", (page, p * page))]
    except Exception as e:
        print("users page error:", e, flush=True)
        tot = d1 = a1 = a7 = 0
        pages = 1
        rows = []
    c.close()
    out = ["👥 <b>用户概览</b>", LINE, "",
           "总用户 <b>%d</b>　今日新增 <b>%d</b>" % (tot, d1),
           "24h 活跃 <b>%d</b>　7 日活跃 <b>%d</b>" % (a1, a7),
           "第 <b>%d/%d</b> 页　每页 8 个" % (p + 1, pages), ""]
    if not rows:
        out.append("暂无用户")
    for r in rows:
        nm = r["nickname"] or r["uid"]
        if r["username"]:
            link = '<a href="https://safew.im/@%s">%s</a>' % (r["username"], nm)
        else:
            link = '<a href="https://safew.im/@SkeddyBOT?start=u%s">%s</a>' % (r["uid"], nm)
        out.append("%s　<code>%s</code>" % (link, r["uid"]))
        out.append("　注册 %s　活跃 %s" % ((r["ca"] or "—")[5:16], (r["updated_at"] or "—")[5:16]))
    kb = []
    nav = []
    if pages > 1:
        if p > 0:
            nav.append({"text": "‹ 上一页", "callback_data": "c:adm:users:%d" % (p - 1)})
        if p + 1 < pages:
            nav.append({"text": "下一页 ›", "callback_data": "c:adm:users:%d" % (p + 1)})
    if nav:
        kb.append(nav)
    kb.append([{"text": "« 返回管理面板", "callback_data": "c:adm"}])
    return "\n".join(out), {"inline_keyboard": kb}


def admin_user_detail(tuid):
    tuid = int(tuid)
    uname, nick = user_info(tuid)
    c = bdb()
    try:
        u = c.execute("SELECT * FROM users WHERE uid=?", (tuid,)).fetchone()
        reg = (u["created_at"] or u["updated_at"]) if u else "—"
        act = (u["updated_at"] if u else "—")
        o = c.execute("SELECT COUNT(*) n, COALESCE(SUM(CAST(cny AS REAL)),0) s, "
                      "COALESCE(SUM(COALESCE(fee,0)),0) f FROM pay_orders "
                      "WHERE chat_id=? AND status='paid'", (tuid,)).fetchone()
        on = c.execute("SELECT COUNT(*) n FROM pay_orders WHERE chat_id=?", (tuid,)).fetchone()["n"]
        w = c.execute("SELECT COUNT(*) n, COALESCE(SUM(amount),0) s FROM withdrawals "
                      "WHERE uid=? AND status='paid'", (tuid,)).fetchone()
        wp = c.execute("SELECT COUNT(*) n FROM withdrawals WHERE uid=? AND status='pending'",
                       (tuid,)).fetchone()["n"]
    except Exception as e:
        print("user detail error:", e, flush=True)
        reg = act = "—"
        o = {"n": 0, "s": 0, "f": 0}
        on = 0
        w = {"n": 0, "s": 0}
        wp = 0
    c.close()
    bal = (o["s"] or 0) - (o["f"] or 0) - (w["s"] or 0)
    out = ["👤 <b>用户详情</b>", LINE, "",
           "昵称　<b>%s</b>" % (nick or "—"),
           "ID　<code>%s</code>" % tuid,
           "用户名　%s" % ("@" + uname if uname else "—"),
           "商户ID　<code>%s</code>" % merchant_id(tuid),
           "接口　<b>已开通</b>（密钥=商户ID）",
           "",
           "注册　%s" % (reg or "—")[:16],
           "活跃　%s" % (act or "—")[:16],
           "",
           "<b>账务</b>",
           "下单 %d 笔　已付 %d 笔" % (on, o["n"]),
           "入金 ¥%.2f　服务费 ¥%.2f" % (o["s"] or 0, o["f"] or 0),
           "提现 ¥%.2f（%d 笔）　待打 %d 笔" % (w["s"] or 0, w["n"], wp),
           "可用余额 <b>¥%.2f</b>" % bal]
    kb = [[{"text": "« 返回列表", "callback_data": "c:adm:users"}]]
    return "\n".join(out), {"inline_keyboard": kb}


def admin_wd_page(p=0):
    page = 8
    c = bdb()
    try:
        pn = c.execute("SELECT COUNT(*) n, COALESCE(SUM(amount),0) s FROM withdrawals "
                       "WHERE status='pending'").fetchone()
        dn = c.execute("SELECT COUNT(*) n, COALESCE(SUM(amount),0) s FROM withdrawals "
                       "WHERE status='paid' AND date(created_at,'+8 hours')=date('now','+8 hours')").fetchone()
        tot = c.execute("SELECT COUNT(*) n FROM withdrawals").fetchone()["n"]
        pages = max(1, (tot + page - 1) // page)
        p = max(0, min(int(p), pages - 1))
        rows = [dict(r) for r in c.execute(
            "SELECT * FROM withdrawals ORDER BY id DESC LIMIT ? OFFSET ?", (page, p * page))]
    except Exception as e:
        print("wd page error:", e, flush=True)
        pn = {"n": 0, "s": 0}
        dn = {"n": 0, "s": 0}
        tot = 0
        pages = 1
        rows = []
    c.close()
    out = ["💸 <b>提现概览</b>", LINE, "",
           "待打款 <b>%d</b> 笔　¥%.2f" % (pn["n"], pn["s"] or 0),
           "今日已打 <b>%d</b> 笔　¥%.2f" % (dn["n"], dn["s"] or 0),
           "第 <b>%d/%d</b> 页　每页 8 个" % (p + 1, pages), ""]
    kb = []
    if not rows:
        out.append("暂无提现记录")
    for r in rows:
        st = {"pending": "待打款", "paid": "已打款", "rejected": "已驳回"}.get(r["status"], r["status"])
        out.append("#%d　¥%.2f　%s　<code>%s</code>" % (r["id"], float(r["amount"] or 0), st, r["uid"]))
        out.append("　%s" % (r["created_at"] or "")[5:16])
        if r["status"] == "pending":
            kb.append([{"text": "✅ 打款 #%d" % r["id"], "callback_data": "c:wd:pay:%d" % r["id"]},
                       {"text": "⛔ 驳回 #%d" % r["id"], "callback_data": "c:wd:reject:%d" % r["id"]}])
    nav = []
    if pages > 1:
        if p > 0:
            nav.append({"text": "‹ 上一页", "callback_data": "c:adm:wd:%d" % (p - 1)})
        if p + 1 < pages:
            nav.append({"text": "下一页 ›", "callback_data": "c:adm:wd:%d" % (p + 1)})
    if nav:
        kb.append(nav)
    kb.append([{"text": "« 返回管理面板", "callback_data": "c:adm"}])
    return "\n".join(out), {"inline_keyboard": kb}


def admin_in_page(p=0):
    page = 8
    c = bdb()
    try:
        r = c.execute("SELECT COUNT(*) n, COALESCE(SUM(CAST(cny AS REAL)),0) s, "
                      "COALESCE(SUM(COALESCE(fee,0)),0) f FROM pay_orders WHERE status='paid' "
                      "AND date(COALESCE(paid_at,created_at),'+8 hours')=date('now','+8 hours')").fetchone()
        tot = c.execute("SELECT COUNT(*) n FROM pay_orders WHERE status='paid'").fetchone()["n"]
        pages = max(1, (tot + page - 1) // page)
        p = max(0, min(int(p), pages - 1))
        rows = [dict(x) for x in c.execute(
            "SELECT order_no,channel,cny,fee,status,paid_at,created_at FROM pay_orders "
            "WHERE status='paid' ORDER BY rowid DESC LIMIT ? OFFSET ?", (page, p * page))]
    except Exception as e:
        print("in page error:", e, flush=True)
        r = {"n": 0, "s": 0, "f": 0}
        tot = 0
        pages = 1
        rows = []
    c.close()
    out = ["💰 <b>入金概览</b>", LINE, "",
           "今日入金 <b>%d</b> 笔　<b>¥%.2f</b>" % (r["n"], r["s"] or 0),
           "今日服务费 <b>¥%.2f</b>" % (r["f"] or 0),
           "今日净入账 <b>¥%.2f</b>" % ((r["s"] or 0) - (r["f"] or 0)),
           "第 <b>%d/%d</b> 页　每页 8 个" % (p + 1, pages), ""]
    if not rows:
        out.append("暂无到账")
    for x in rows:
        ch = "支付宝" if x["channel"] in ("alipay", "listen") else "USDT"
        out.append("%s　¥%s　已付　%s" % (ch, x["cny"], (x["paid_at"] or x["created_at"] or "")[5:16]))
        out.append("　<code>%s</code>" % x["order_no"])
    kb = []
    nav = []
    if pages > 1:
        if p > 0:
            nav.append({"text": "‹ 上一页", "callback_data": "c:adm:in:%d" % (p - 1)})
        if p + 1 < pages:
            nav.append({"text": "下一页 ›", "callback_data": "c:adm:in:%d" % (p + 1)})
    if nav:
        kb.append(nav)
    kb.append([{"text": "« 返回管理面板", "callback_data": "c:adm"}])
    return "\n".join(out), {"inline_keyboard": kb}


def admin_orders_page(p=0):
    page = 8
    c = bdb()
    try:
        tot = c.execute("SELECT COUNT(*) n FROM pay_orders").fetchone()["n"]
        paid = c.execute("SELECT COUNT(*) n FROM pay_orders WHERE status='paid'").fetchone()["n"]
        pend = c.execute("SELECT COUNT(*) n FROM pay_orders WHERE status='pending'").fetchone()["n"]
        pages = max(1, (tot + page - 1) // page)
        p = max(0, min(int(p), pages - 1))
        rows = [dict(x) for x in c.execute(
            "SELECT order_no,channel,cny,fee,status,created_at,paid_at FROM pay_orders "
            "ORDER BY rowid DESC LIMIT ? OFFSET ?", (page, p * page))]
    except Exception as e:
        print("adm orders error:", e, flush=True)
        tot = paid = pend = 0
        pages = 1
        rows = []
    c.close()
    out = ["📄 <b>订单概览</b>", LINE, "",
           "全部 <b>%d</b> 笔　已付 <b>%d</b>　待付 <b>%d</b>" % (tot, paid, pend),
           "第 <b>%d/%d</b> 页　每页 8 个" % (p + 1, pages), ""]
    if not rows:
        out.append("暂无订单")
    for x in rows:
        ch = "支付宝" if x["channel"] in ("alipay", "listen") else "USDT"
        st = {"paid": "已付", "pending": "待付", "closed": "已关", "failed": "失败"}.get(x["status"], x["status"])
        out.append("%s　¥%s　%s" % (ch, x["cny"], st))
        out.append("　<code>%s</code>　%s" % (x["order_no"], (x["created_at"] or "")[5:16]))
    kb = []
    nav = []
    if pages > 1:
        if p > 0:
            nav.append({"text": "‹ 上一页", "callback_data": "c:adm:orders:%d" % (p - 1)})
        if p + 1 < pages:
            nav.append({"text": "下一页 ›", "callback_data": "c:adm:orders:%d" % (p + 1)})
    if nav:
        kb.append(nav)
    kb.append([{"text": "« 返回管理面板", "callback_data": "c:adm"}])
    return "\n".join(out), {"inline_keyboard": kb}


def broadcast_send(admin_uid, msg, cid=None):
    c = bdb()
    try:
        uids = [r["uid"] for r in c.execute("SELECT uid FROM users ORDER BY updated_at DESC LIMIT 500")]
    except Exception:
        uids = []
    c.close()
    okn = fail = 0
    for i, tu in enumerate(uids):
        if int(tu) == int(admin_uid):
            continue
        try:
            send("📢 <b>公告</b>\n" + LINE + "\n\n" + msg, menu_kb(tu), chat_id=int(tu))
            okn += 1
        except Exception:
            fail += 1
        if i % 20 == 0:
            time.sleep(0.4)
    return okn, fail, len(uids)


def send_photo_kb(cid, file_id, caption, kb=None):
    boundary = "----qt" + uuid.uuid4().hex
    buf = []
    def part(name, value):
        buf.append(f"--{boundary}\r\nContent-Disposition: form-data; name=\"{name}\"\r\n\r\n".encode())
        buf.append(str(value).encode()); buf.append(b"\r\n")
    part("chat_id", cid); part("photo", file_id)
    part("caption", caption or " "); part("parse_mode", "HTML")
    if kb:
        part("reply_markup", json.dumps(kb, ensure_ascii=False))
    buf.append(f"--{boundary}--\r\n".encode())
    req = urllib.request.Request(f"{API}/sendPhoto", data=b"".join(buf),
                                 headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
    with urllib.request.urlopen(req, timeout=40) as r:
        return json.loads(r.read().decode())


BC_KEY = "bc_draft"


def bc_get():
    raw = gs(BC_KEY) or ""
    if not raw:
        return {}
    try:
        d = json.loads(raw)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def bc_set(d):
    ss(BC_KEY, json.dumps(d, ensure_ascii=False))


def bc_buttons(d):
    rows = d.get("buttons") or []
    return {"inline_keyboard": rows} if rows else None


def bc_deliver(cid, d):
    kb = bc_buttons(d)
    if d.get("file"):
        r = send_photo_kb(cid, d["file"], d.get("text") or "", kb)
        return bool(r and r.get("ok"))
    mid = send(d.get("text") or "", kb, chat_id=cid)
    return bool(mid)


def bc_panel():
    d = bc_get()
    out = ["📢 <b>推送消息</b>", LINE, "",
           "发一段文字或一张图片给我，就是推送内容；图片可带说明文字。",
           "再挂上按钮就相当于站内广告，按钮直接跳外链。",
           ""]
    if d.get("text") or d.get("file"):
        out.append("<b>当前草稿</b>")
        out.append("类型　%s" % ("图文" if d.get("file") else "纯文字"))
        body = (d.get("text") or "").replace("\n", " ")
        out.append("内容　%s%s" % (body[:40], "…" if len(body) > 40 else ""))
    else:
        out.append("<b>当前草稿</b>　空")
    bn = len(d.get("buttons") or [])
    out.append("按钮　<b>%d</b> 排" % bn if bn else "按钮　未设置")
    kb = [[{"text": "✍️ 填写内容", "callback_data": "c:adm:bc:new"},
           {"text": "🔘 挂按钮", "callback_data": "c:adm:bc:btn"}]]
    if bn:
        kb.append([{"text": "🧹 清空按钮", "callback_data": "c:adm:bc:clr"}])
    if d.get("text") or d.get("file"):
        kb.append([{"text": "🚀 推送给全部用户", "callback_data": "c:adm:bc:go"}])
    kb.append([{"text": "« 返回管理面板", "callback_data": "c:adm"}])
    return "\n".join(out), {"inline_keyboard": kb}


def bc_broadcast(admin_uid, d):
    c = bdb()
    try:
        uids = [r["uid"] for r in c.execute("SELECT uid FROM users")]
    except Exception:
        uids = []
    c.close()
    okn = fail = 0
    for i, tu in enumerate(uids):
        if int(tu) == int(admin_uid):
            continue
        try:
            if bc_deliver(int(tu), d):
                okn += 1
            else:
                fail += 1
        except Exception:
            fail += 1
        if i and i % 20 == 0:
            time.sleep(0.4)
    return okn, fail, len(uids)


def admin_api_panel(p=0):
    page = 8
    c = bdb()
    try:
        c.execute("CREATE TABLE IF NOT EXISTS api_apps(uid INTEGER PRIMARY KEY,status TEXT,"
                  "created_at TEXT DEFAULT CURRENT_TIMESTAMP)")
        tot = c.execute("SELECT COUNT(*) n FROM api_apps WHERE status='ok'").fetchone()["n"]
        pn = c.execute("SELECT COUNT(*) n FROM api_apps WHERE status='pending'").fetchone()["n"]
        pages = max(1, (pn + page - 1) // page)
        p = max(0, min(int(p), pages - 1))
        rows = [dict(r) for r in c.execute(
            "SELECT * FROM api_apps WHERE status='pending' ORDER BY rowid DESC LIMIT ? OFFSET ?",
            (page, p * page))]
    except Exception as e:
        print("api panel error:", e, flush=True)
        tot = pn = 0
        pages = 1
        rows = []
    c.close()
    out = ["🛠 <b>接口申请</b>", LINE, "",
           "待审核 <b>%d</b> 个　已开通 <b>%d</b> 个" % (pn, tot),
           "第 <b>%d/%d</b> 页　每页 8 个" % (p + 1, pages), ""]
    kb = []
    if not rows:
        out.append("暂无待审核申请")
    for r in rows:
        uname, nick = user_info(r["uid"])
        nm = nick or str(r["uid"])
        if uname:
            link = '<a href="https://safew.im/@%s">%s</a>' % (uname, nm)
        else:
            link = '<a href="https://safew.im/@SkeddyBOT?start=u%s">%s</a>' % (r["uid"], nm)
        out.append(link + "　<code>%s</code>" % r["uid"])
        out.append("　商户 <code>%s</code>　申请 %s"
                   % (merchant_id(r["uid"]), (r["created_at"] or "")[5:16]))
        kb.append([{"text": "✅ 放行 %s" % nm, "callback_data": "c:api:ok:%s" % r["uid"]},
                   {"text": "⛔ 拒绝 %s" % nm, "callback_data": "c:api:no:%s" % r["uid"]}])
    nav = []
    if pages > 1:
        if p > 0:
            nav.append({"text": "‹ 上一页", "callback_data": "c:adm:apply:%d" % (p - 1)})
        if p + 1 < pages:
            nav.append({"text": "下一页 ›", "callback_data": "c:adm:apply:%d" % (p + 1)})
    if nav:
        kb.append(nav)
    kb.append([{"text": "« 返回管理面板", "callback_data": "c:adm"}])
    return "\n".join(out), {"inline_keyboard": kb}


def api_page(back="c:api"):
    out = ["🔌 <b>支付接口 · 接入文档</b>", LINE, "",
           "<b>接口域名（填这个）</b>",
           "<code>https://pay-api.lynli.me</code>",
           "备用端口 <code>https://pay-api.lynli.me:8443</code>",
           "",
           "<b>鉴权</b>",
           "密钥就是你的<b>商户 ID</b>（主菜单 → 接口申请 里能看到），",
           "请求头：",
           "<code>Authorization: Bearer MFD3C0D8B0</code>",
           "开通即用，不用审核、不用等下发。",
           "",
           "<b>① 下单</b>",
           "<code>POST /api/v1/payments</code>",
           "",
           "参数（JSON）：",
           '<code>{"external_order_no":"你的订单号","amount":"1.00",'
           '"subject":"商品名","payment_method":"alipay_qr"}</code>',
           "",
           "payment_method 可选：",
           "· <code>alipay_qr</code>　支付宝扫码（默认，返回二维码图）",
           "· <code>alipay_wap</code>　手机网站收银台（返回支付链接）",
           "· <code>alipay_jsapi</code>　小程序内支付（需 buyer_id）",
           "· <code>usdt</code>　USDT·TRC20 链上收款",
           "",
           "金额写法二选一：<code>amount</code>（元，字符串）或 "
           "<code>amount_minor</code>（分，整数）。",
           "currency 只支持 CNY；external_order_no 必须唯一，重复会返回 409。",
           "",
           "<b>② 返回</b>",
           "<code>order_no</code>　平台订单号",
           "<code>qr</code>　二维码图片直链（可直接 &lt;img src&gt;）",
           "<code>qr_content</code>　二维码原文（自己渲染用）",
           "<code>pay_url</code>　收银台跳转链接（wap 通道返回）",
           "<code>amount</code>　应付金额",
           "",
           "<b>③ 查单</b>",
           "<code>GET /api/v1/orders/{order_no}</code>",
           "返回 status（pending / paid / closed）、paid_at、trade_no。",
           "主动查单会实时问支付宝，未收到回调也能补上状态。",
           "",
           "<b>④ 取码图</b>",
           "<code>GET /api/v1/orders/{order_no}/qr</code>",
           "返回 PNG 图片，适合直接贴到收银页。",
           "",
           "<b>⑤ 支付成功回调</b>",
           "款项确认后，平台 POST 到你在后台配置的回调地址：",
           '<code>{"event":"order.paid","order_no":"...","amount_minor":100,'
           '"currency":"CNY","paid_at":"..."}</code>',
           "带请求头 <code>x-qingtian-signature</code>（HMAC-SHA256），"
           "请用站点密钥验签，返回 2xx 视为成功，失败会重试。",
           "",
           "<b>⑥ curl 示例</b>",
           "<code>curl -X POST https://pay-api.lynli.me/api/v1/payments \\</code>",
           "<code>　-H \"Authorization: Bearer 你的密钥\" \\</code>",
           "<code>　-H \"Content-Type: application/json\" \\</code>",
           "<code>　-d '{\"external_order_no\":\"A1001\",\"amount\":\"1.00\",'</code>",
           "<code>　'\"subject\":\"测试\",\"payment_method\":\"alipay_qr\"}'</code>",
           "",
           "<b>注意</b>",
           "单笔 1–1000 元，订单 15 分钟过期；未开通接口密钥时下单会返回 401。"]
    kb = {"inline_keyboard": [[{"text": "« 返回上一页", "callback_data": back}]]}
    return "\n".join(out), kb


HELP_BACK = {"inline_keyboard": [[{"text": "« 返回帮助", "callback_data": "c:help"}]]}


def help_center(uid=None):
    out = ["🛟 <b>使用帮助</b>", LINE, "",
           "本服务提供支付宝与 USDT 代收。款项进入平台收款账户后，按约定点位结算至你的可用余额，可随时申请提现。",
           "",
           "<b>三步开始收款</b>",
           "1. 在本对话直接发送金额（1 – 1000 元）",
           "2. 选择支付宝或 USDT 通道",
           "3. 付款方扫码或转账，到账自动确认并播报",
           "",
           "<b>费率概览</b>",
           "代收支付宝 10%，USDT 3%，按到账金额扣除后入账",
           "提现单笔低于 ¥500 收 ¥20，满 ¥500 免",
           "收款码有效期 15 分钟，超时自动关闭",
           "",
           "<b>结算与提现</b>",
           "到账即时入账，余额随时可提；USDT 提现按提交时汇率锁定，避免汇率争议。",
           "",
           "<b>合规声明</b>",
           "仅服务合法经营业务。拒绝黑钱、混币、赌博、诈骗等资金，一经发现立即冻结账户并上报。",
           "",
           "客服：<b>@shuji1</b>"]
    kb = {"inline_keyboard": [
        [{"text": "💰 点位收取", "callback_data": "c:help:fee"},
         {"text": "🔌 接口申请", "callback_data": "c:help:api"}],
        [{"text": "⚡ 快速提现", "callback_data": "c:help:wd"},
         {"text": "🔒 数据存储", "callback_data": "c:help:data"}],
        [{"text": "📄 收款说明", "callback_data": "c:help:pay"},
         {"text": "« 返回", "callback_data": "menu"}]]}
    return "\n".join(out), kb


def help_fee():
    out = ["💰 <b>点位收取</b>", LINE, "",
           "手续费按通道收取，到账时自动扣除，入账为扣除后的净额。",
           "",
           "<b>代收费率</b>",
           "支付宝　10%",
           "USDT　3%",
           "",
           "<b>示例</b>",
           "代收 1,000 元（支付宝）　手续费 100 元　入账 900 元",
           "代收 1,000 元（USDT）　　手续费 30 元　入账 970 元",
           "",
           "<b>提现手续费</b>",
           "单笔低于 ¥500 收 ¥20，满 ¥500 免手续费",
           "",
           "<b>其他费用</b>",
           "接口开通不额外收费，无年费、无月费、无隐形扣款。"]
    return "\n".join(out), HELP_BACK


def help_data():
    out = ["🔒 <b>数据存储</b>", LINE, "",
           "用户数据采用双存储架构：云端主存储 + Cloudflare 备份存储，"
           "两边同时落盘、互为副本，单点故障也不会丢数据。",
           "",
           "<b>存储架构</b>",
           "主存储　香港独立服务器，本地加密数据库",
           "备份存储　Cloudflare（R2 对象存储 + 边缘缓存）",
           "写入方式　订单落库的同时同步写入备份，双份保存",
           "读取方式　以云端主库为准，异常时自动读取备份校验",
           "",
           "<b>为什么双存储</b>",
           "· 单台机器故障、机房抖动不影响数据可用",
           "· 双副本互为校验，账目不会因一次异常就对不上",
           "· 跨区域存放，异地容灾，历史订单随时可查",
           "",
           "<b>记录范围</b>",
           "仅保存订单号、金额、通道、状态、时间与支付流水号；",
           "不采集身份证、银行卡、人脸等敏感信息，也不读取通讯录与相册。",
           "",
           "<b>加密与访问</b>",
           "全程 HTTPS 加密传输，静态数据加密存储，接口调用需密钥鉴权；",
           "内部访问最小化授权，任何导出行为均留操作记录。",
           "",
           "<b>保留与清除</b>",
           "订单明细保留 180 天用于对账与售后，到期归档；",
           "账户与余额记录长期保留；如需注销，双端同步清除可识别信息。",
           "",
           "<b>使用边界</b>",
           "数据只用于对账、结算与风控，不出售、不出租、不共享给第三方，",
           "也不用于任何推广营销。"]
    return "\n".join(out), HELP_BACK


def help_api():
    out = ["🔌 <b>接口申请说明</b>", LINE, "",
           "本机器人提供易支付能力，便利广大开发者、站长与商户自助接入收款，"
           "下单、出码、查单均可通过 API 完成，无需人工介入。",
           "",
           "设置准入门槛并非为难正规商户，而是阻断冒用与滥用：接口一旦被用于"
           "违法资金流转，既害人也害己，因此开通前必须人工审核。",
           "",
           "<b>申请要求</b>",
           "1. 有真实、合法经营的在营业务，可提供站点或店铺信息",
           "2. 业务不涉及赌博、诈骗、洗钱、跑分、混币、代付等违规场景",
           "3. 收款资金链路清晰，能配合提供订单与流水用于对账",
           "4. 承诺不转借、不转售、不二次分发给第三方使用",
           "5. 异常交易能及时响应，配合冻结与退款处理",
           "",
           "<b>审核与风控</b>",
           "提交后由管理员人工核对，通过即下发接口密钥。",
           "若发现接入黑钱、混币、跑分、赌博、诈骗等资金，",
           "立即封停接口、拉黑商户、固定证据并移交报警处理。",
           "",
           "密钥就是你的商户 ID，主菜单「🔌 接口申请」里可见，开通即用。"]
    return "\n".join(out), HELP_BACK


def help_wd():
    out = ["⚡ <b>快速提现</b>", LINE, "",
           "余额到账即可提，不锁仓、不排队、不设观察期。",
           "",
           "<b>打款方式</b>",
           "全流程系统自动化处理，提交后立即进入打款通道，零延迟到账，",
           "7 × 24 小时均可发起，节假日照常，不需要等客服上班。",
           "",
           "<b>手续费</b>",
           "单笔低于 ¥500 收 ¥20，满 ¥500 免手续费",
           "除此外无任何名目扣费，不抽成、不压价。",
           "",
           "<b>为什么不用担心提不出去</b>",
           "· 余额实时可见，每一笔收款到账即入账，看得见摸得着",
           "· 订单笔笔可查，订单号、金额、通道、流水号全程留痕",
           "· 提现不设额度限制、不设排队名单，不玩先到先得",
           "· 平台不占用你的在途资金，收多少、扣多少、到多少一目了然",
           "",
           "钱是你的就一定能提出去，不存在拖着不给，更不存在跑路。",
           "",
           "<b>提现须知</b>",
           "收款地址一次绑定长期有效，更换直接发新地址覆盖；",
           "打款完成后会在本对话回执通知，可随时查看提现记录。"]
    kb = {"inline_keyboard": [
        [{"text": "⚡ 去提现", "callback_data": "c:wd"},
         {"text": "« 返回帮助", "callback_data": "c:help"}]]}
    return "\n".join(out), kb


def help_pay():
    out = ["📄 <b>收款说明</b>", LINE, "",
           "我们提供<b>有偿</b>易支付服务，按点位收取服务费，"
           "不是免费白嫖的公共接口，点位之内该给的稳定性和支持都给到。",
           "",
           "<b>可接入场景</b>",
           "· 网站　对接下单接口，动态出码、异步回调，用户付款自动发货",
           "· APP　内嵌收银页或调起支付宝，支持订单状态实时查询",
           "· 机器人　Telegram / SafeW 机器人直接调接口出码，到账即播报",
           "· 其他　发卡、会员、虚拟商品、SaaS 续费等标准收款场景同样适用",
           "",
           "<b>通道与时效</b>",
           "支付宝　扫码或收银台链接，到账自动核对",
           "USDT　链上地址转账，以链上确认为准",
           "单笔限额　1 – 1000 元，收款码 15 分钟有效，超时自动关闭可重发",
           "",
           "<b>接入方式</b>",
           "对话框直接发金额即可手动出码；接入自有系统则用下单接口，",
           "返回订单号与二维码，支持回调通知与主动查单两种确认方式。",
           "",
           "<b>关于风控，务必认真看</b>",
           "当前支付行业风控极其严格，通道随时可能收紧，这不是我们能完全左右的。",
           "所以接口只放给真实经营的开发者，请各位爱惜：",
           "· 不接赌博、诈骗、洗钱、跑分、混币、代付等任何违规业务",
           "· 不转借、不转售接口，不把密钥给第三方使用",
           "· 大额、高频、异地集中付款会触发风控，请提前说明业务模型",
           "· 出现投诉、退款、异常订单，第一时间配合处理，不要拖",
           "",
           "一个接口被玩坏，影响的是一整批正常开发者。",
           "违规一律封停、拉黑、固定证据并移交报警，没有例外。"]
    return "\n".join(out), HELP_BACK


def show(choice, chat_id, uid=None):
    routes = {
        "1": lambda: alipay_page(0),
        "2": lambda: usdt_page(),
        "3": lambda: orders_hub(chat_id, is_admin(uid or 0), 0),
        "4": lambda: stats_text(),
        "5": lambda: status_text(),
        "6": lambda: watches_text(),
    }
    if choice in routes:
        t, kb = routes[choice]()
        send(t, kb, chat_id=chat_id)
    elif choice == "7":
        now = gs("muted") == "1"
        ss("muted", "0" if now else "1")
        send(f"播报已{'恢复' if now else '暂停'}。", menu_kb(), chat_id=chat_id)
    elif choice == "0":
        send(menu_text(uid), menu_kb(uid), chat_id=chat_id)


# ---------------- 后台：支付宝轮播 ----------------
def bump(day, paid_count=0, paid_minor=0, orders=0):
    c = bdb()
    c.execute("INSERT INTO daily(day) VALUES(?) ON CONFLICT(day) DO NOTHING", (day,))
    c.execute("UPDATE daily SET paid_count=paid_count+?, paid_minor=paid_minor+?, orders=orders+? WHERE day=?",
              (paid_count, paid_minor, orders, day))
    c.commit()
    c.close()


PAY_MSG_TTL = int(os.getenv("PAY_MSG_TTL", "120"))


def purge_pay_msg(order_no):
    c = bdb()
    r = c.execute("SELECT chat_id,message_id FROM pay_msgs WHERE order_no=?", (order_no,)).fetchone()
    if r:
        try:
            tg_json("deleteMessage", {"chat_id": r["chat_id"], "message_id": r["message_id"]})
        except Exception as e:
            print("purge error:", e, flush=True)
        c.execute("DELETE FROM pay_msgs WHERE order_no=?", (order_no,))
        c.commit()
    c.close()


def poll_orders():
    rows = qt_rows("""SELECT o.order_no,o.status,o.amount_minor,o.subject,o.created_at,o.paid_at,o.currency,
                             p.channel,p.channel_trade_no
                      FROM orders o LEFT JOIN payments p ON p.order_id=o.id
                      ORDER BY o.rowid DESC LIMIT 60""")
    c = bdb()
    for r in rows:
        prev = c.execute("SELECT status FROM order_state WHERE order_no=?", (r["order_no"],)).fetchone()
        prev = prev["status"] if prev else None
        if prev == r["status"]:
            continue
        c.execute("INSERT INTO order_state(order_no,status,updated_at) VALUES(?,?,CURRENT_TIMESTAMP) "
                  "ON CONFLICT(order_no) DO UPDATE SET status=excluded.status,updated_at=CURRENT_TIMESTAMP",
                  (r["order_no"], r["status"]))
        c.execute("INSERT OR IGNORE INTO events(id,kind,ref,payload) VALUES(?,?,?,?)",
                  (f"order:{r['order_no']}:{r['status']}", "order", r["order_no"],
                   json.dumps(r, ensure_ascii=False)))
        c.commit()
        if prev is None:
            continue
        if gs("muted") == "1":
            continue
        st = r["status"]
        if st == "paid":
            purge_pay_msg(r["order_no"])
            bump(today(), 1, int(r["amount_minor"] or 0))
            ch_name = "USDT" if (r.get("channel") or "") == "usdt" else "支付宝"
            send(f"{BRAND} · 新到账\n{LINE}\n\n"
                 f"<b>+{money(r['amount_minor'])}</b> CNY\n\n"
                 f"通道　{ch_name}\n"
                 f"订单　<code>{r['order_no']}</code>\n"
                 f"商品　{r['subject'] or '-'}\n"
                 f"流水　<code>{r['channel_trade_no'] or '-'}</code>\n"
                 f"时间　{local_dt(r['paid_at'], '%Y-%m-%d %H:%M:%S')}")
        elif st == "refunded":
            send(f"{BRAND} · 退款\n{LINE}\n\n"
                 f"<b>{money(r['amount_minor'])}</b> CNY\n\n"
                 f"订单　<code>{r['order_no']}</code>")
        elif st == "failed":
            send(f"{BRAND} · 支付失败\n{LINE}\n\n"
                 f"<b>{money(r['amount_minor'])}</b> CNY\n\n"
                 f"订单　<code>{r['order_no']}</code>")
    c.close()


# ---------------- 后台：USDT 轮播 ----------------
def usdt_active_window():
    """窗口期内是否有待付 USDT 订单（按需监听的开关）。"""
    c = bdb()
    n = c.execute("SELECT COUNT(*) n FROM pay_orders WHERE channel='usdt' AND status='pending' "
                  "AND created_at >= datetime('now','-120 seconds')").fetchone()["n"]
    c.close()
    return bool(n)


def alipay_cfg():
    try:
        with open(ALIPAY_CFG) as f:
            return json.load(f)
    except Exception:
        return {}


def _ali_cfg():
    try:
        with open(ALIPAY_OFFICIAL_CFG) as f:
            return json.load(f)
    except Exception:
        return {}


def _ali_sign(params, key_file):
    import base64
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding
    raw = open(key_file).read().strip()
    body = b"".join(l.encode() for l in raw.split("\n") if not l.startswith("-----"))
    pk = serialization.load_der_private_key(base64.b64decode(body), password=None)
    canon = "&".join(f"{k}={v}" for k, v in sorted(params.items()) if k != "sign" and v)
    return base64.b64encode(pk.sign(canon.encode(), padding.PKCS1v15(), hashes.SHA256())).decode()


def _ali_call(method, biz, cfg):
    params = {"app_id": cfg["app_id"], "method": method, "format": "JSON", "charset": "utf-8",
              "sign_type": "RSA2", "timestamp": datetime.now(TZ).strftime("%Y-%m-%d %H:%M:%S"),
              "version": "1.0", "biz_content": json.dumps(biz, ensure_ascii=False, separators=(",", ":"))}
    if cfg.get("notify_url"):
        params["notify_url"] = cfg["notify_url"]
    params["sign"] = _ali_sign(params, cfg["key_file"])
    req = urllib.request.Request(cfg.get("gateway", "https://openapi.alipay.com/gateway.do"),
                                 data=urllib.parse.urlencode(params).encode(),
                                 headers={"Content-Type": "application/x-www-form-urlencoded; charset=utf-8"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read().decode())


def _bp_cfg():
    try:
        with open(BUFPAY_CFG) as f:
            return json.load(f)
    except Exception:
        return {}


def _md5(s):
    import hashlib
    return hashlib.md5(s.encode()).hexdigest()


def bufpay_create(order_no, cny, pay_type="alipay"):
    """BufPay 免签：收款码是你自己的支付宝码，App 监听通知后回调。"""
    import re
    cfg = _bp_cfg()
    if not cfg.get("aid"):
        return None
    notify = cfg.get("notify_url") or f"https://pay-api.lynli.me:8443/hook/bufpay?k={HOOK_KEY}"
    p = {"name": "收款", "pay_type": pay_type, "price": cny, "order_id": order_no,
         "order_uid": "bot", "notify_url": notify, "return_url": "", "feedback_url": ""}
    p["sign"] = _md5("".join([p["name"], p["pay_type"], p["price"], p["order_id"], p["order_uid"],
                              p["notify_url"], p["return_url"], p["feedback_url"], cfg["secret"]]))
    req = urllib.request.Request(f"https://bufpay.com/api/pay/{cfg['aid']}",
                                 data=urllib.parse.urlencode(p).encode(),
                                 headers={"Content-Type": "application/x-www-form-urlencoded",
                                          "User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X)"})
    with urllib.request.urlopen(req, timeout=20) as r:
        body = r.read().decode("utf-8", "ignore")
    aoid = ""
    m = re.search(r"api/query/([0-9a-f]{32})", body)
    if m:
        aoid = m.group(1)
    qr = ""
    m = re.search(r"https://qr\.alipay\.com/[0-9a-zA-Z]+", body) or re.search(r"wxp://[0-9A-Za-z\-_]+", body)
    if m:
        qr = m.group(0)
    qr_price = ""
    m = re.search(r"请手动输入[^0-9]{0,8}([0-9]+(?:\.[0-9]{1,2})?)", body)
    if m:
        qr_price = m.group(1)
    if not aoid and not qr:
        try:
            d = json.loads(body)
            return {"aoid": d.get("aoid") or "", "qr": d.get("qr") or "", "qr_price": "",
                    "png": None}, d
        except Exception:
            print("bufpay create 异常返回:", body[:160].replace("\n", " "), flush=True)
            return None
    print("bufpay created", order_no, "aoid", aoid, "qr", qr[:40], "qr_price", qr_price, flush=True)
    return {"aoid": aoid, "qr": qr, "qr_price": qr_price, "png": None}


def bufpay_watch(order_no, aoid, secs=None):
    """窗口内轮询 BufPay 订单状态，回调被墙也能确认到账。"""
    if not aoid:
        return
    import time as _t
    secs = secs or PAY_MSG_TTL
    t0 = _t.time()
    while _t.time() - t0 < secs + 30:
        _t.sleep(5)
        d = bufpay_query(aoid)
        st = str(d.get("status") or "")
        if st in ("payed", "success", "fee_error"):
            alipay_confirm(order_no, aoid)
            return
        c = bdb()
        row = c.execute("SELECT status FROM pay_orders WHERE order_no=?", (order_no,)).fetchone()
        c.close()
        if row and row["status"] == "paid":
            return


def bufpay_query(aoid):
    try:
        with urllib.request.urlopen(f"https://bufpay.com/api/query/{aoid}", timeout=15) as r:
            return json.loads(r.read().decode())
    except Exception:
        return {}


def _nz_cfg():
    try:
        with open(NZZF_CFG) as f:
            return json.load(f)
    except Exception:
        return {}


def nzzf_post(path, params):
    """NZZF 挂靠通道：RSA 签名，每笔付服务费，回调到你自己的地址。"""
    cfg = _nz_cfg()
    payload = dict(params)
    payload.update({"pid": cfg["pid"], "timestamp": str(int(time.time())), "sign_type": "RSA"})
    payload.pop("sign", None)
    payload["sign"] = _ali_sign(payload, cfg["key_file"])
    req = urllib.request.Request(str(cfg.get("api_url", "https://nzzf.org")).rstrip("/") + path,
                                 data=urllib.parse.urlencode(payload).encode(),
                                 headers={"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read().decode())


def nzzf_create(order_no, cny):
    if not _nz_cfg().get("pid"):
        return None
    d = nzzf_post("/api/pay/create", {
        "type": "alipay", "out_trade_no": order_no, "money": cny, "name": "收款",
        "notify_url": _nz_cfg().get("notify_url") or f"https://pay-api.lynli.me:8443/hook/nzzf?k={HOOK_KEY}",
        "return_url": _nz_cfg().get("return_url", "")})
    if str(d.get("code")) == "0" and d.get("trade_no"):
        return str(d.get("qrcode") or d.get("payurl") or "")
    print("nzzf create:", json.dumps(d, ensure_ascii=False)[:200], flush=True)
    return None


def alipay_official_create(order_no, cny):
    """官方 alipay.trade.precreate：拿到真收款码链接。"""
    cfg = _ali_cfg()
    if not cfg.get("app_id") or not cfg.get("key_file"):
        return None
    d = _ali_call("alipay.trade.precreate",
                  {"out_trade_no": order_no, "total_amount": cny, "subject": "收款", "timeout_express": "15m"}, cfg)
    res = d.get("alipay_trade_precreate_response") or {}
    if str(res.get("code")) == "10000" and str(res.get("qr_code") or "").startswith("https://"):
        return res["qr_code"]
    print("alipay precreate:", json.dumps(res, ensure_ascii=False)[:200], flush=True)
    return None


def alipay_official_poll():
    """对 600 秒内的待付支付宝单查一次状态。"""
    if not _ali_cfg().get("app_id"):
        return
    c = bdb()
    rows = [dict(x) for x in c.execute(
        "SELECT * FROM pay_orders WHERE channel='alipay' AND status='pending' "
        "AND created_at >= datetime('now','-600 seconds')")]
    c.close()
    cfg = _ali_cfg()
    for o in rows:
        try:
            d = _ali_call("alipay.trade.query", {"out_trade_no": o["order_no"]}, cfg)
        except Exception:
            continue
        res = d.get("alipay_trade_query_response") or {}
        if str(res.get("code")) != "10000":
            continue
        if str(res.get("trade_status")) in ("TRADE_SUCCESS", "TRADE_FINISHED"):
            alipay_confirm(o["order_no"], str(res.get("trade_no") or ""))


def alipay_create(order_no, cny):
    """走聚合下单接口拿真支付宝收款码；未配置返回 None。"""
    cf = alipay_cfg()
    if not cf.get("create_url"):
        return None
    import base64
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding
    raw = open(cf["key_file"]).read().strip()
    der = b"".join(l.encode() for l in raw.split("\n") if not l.startswith("-----"))
    pk = serialization.load_der_private_key(base64.b64decode(der), password=None)
    p = {"pid": cf.get("pid", ""), "type": cf.get("type", "alipay"), "out_trade_no": order_no,
         "notify_url": cf.get("notify_url") or f"https://pay-api.lynli.me:8443/hook/alipay?k={HOOK_KEY}",
         "return_url": cf.get("return_url", ""), "name": cf.get("name", "收款"),
         "money": cny, "timestamp": str(int(time.time()))}
    sign_str = "&".join(f"{k}={v}" for k, v in sorted(p.items()) if k != "sign" and v)
    p["sign"] = base64.b64encode(pk.sign(sign_str.encode(), padding.PKCS1v15(), hashes.SHA256())).decode()
    p["sign_type"] = "RSA"
    req = urllib.request.Request(cf["create_url"], data=urllib.parse.urlencode(p).encode(),
                                 headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=25) as r:
        return json.loads(r.read().decode())


def alipay_confirm(amount, trade_no="", uid=None):
    """支付宝到账回调：优先按订单号/服务单号精确匹配，金额匹配只取最新一单，且同一流水只播一次。"""
    c = bdb()
    row = None
    if trade_no:
        dup = c.execute("SELECT order_no FROM pay_orders WHERE status='paid' AND txid=? LIMIT 1",
                        (str(trade_no),)).fetchone()
        if dup:
            c.close()
            return False
    if amount and str(amount).startswith("QT"):
        row = c.execute("SELECT * FROM pay_orders WHERE order_no=? AND channel IN ('alipay','listen') "
                        "AND status='pending'", (str(amount),)).fetchone()
    if not row and amount:
        # 传进来的是支付服务的订单号时，用映射精确找回机器人单
        try:
            m = c.execute("SELECT bot_no FROM qt_map WHERE svc_no=? LIMIT 1", (str(amount),)).fetchone()
        except Exception:
            m = None
        if m:
            row = c.execute("SELECT * FROM pay_orders WHERE order_no=? AND channel='alipay' AND status='pending'",
                            (m["bot_no"],)).fetchone()
    if not row:
        try:
            amt = float(amount)
        except Exception:
            c.close()
            return False
        if uid:
            row = c.execute("SELECT * FROM pay_orders WHERE channel='alipay' AND status='pending' "
                            "AND chat_id=? AND created_at >= datetime('now','-600 seconds') "
                            "AND ABS(CAST(cny AS REAL) - ?) < 0.005 ORDER BY rowid DESC LIMIT 1",
                            (int(uid), amt)).fetchone()
        else:
            row = c.execute("SELECT * FROM pay_orders WHERE channel='alipay' AND status='pending' "
                            "AND created_at >= datetime('now','-600 seconds') "
                            "AND ABS(CAST(cny AS REAL) - ?) < 0.005 ORDER BY rowid DESC LIMIT 1", (amt,)).fetchone()
    if not row:
        c.close()
        return False
    paid_at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    uid_o = int(row["chat_id"] or 0)
    rate = order_fee_rate(row)
    fee = 0.0 if row["channel"] == "listen" else round(float(row["cny"]) * rate, 2)
    net = round(float(row["cny"]) - fee, 2)
    cur = c.execute("UPDATE pay_orders SET status='paid',txid=?,paid_at=?,fee=? "
                    "WHERE order_no=? AND status='pending'",
                    (trade_no or "ALIPAY-MANUAL", paid_at, fee, row["order_no"]))
    if cur.rowcount == 0:
        c.commit(); c.close()
        return False
    c.commit(); c.close()
    purge_pay_msg(row["order_no"])
    if row["channel"] == "listen":
        if uid_o:
            lc_activate(uid_o)
        if gs("muted") != "1":
            _msg = (f"✅ <b>监听已开通</b>\n{LINE}\n\n"
                    f"服务费　<b>{int(round(LC_FEE * 100))}%</b>/笔\n"
                    f"有效期　长期\n\n"
                    f"下一步：把支付宝收款码发给机器人，钱直接进你自己的账户。")
            send(_msg, chat_id=uid_o or None, kb={"inline_keyboard":
                 [[{"text": "➕ 绑定收款码", "callback_data": "c:listen:qr"},
                   {"text": "☁️ 云端监听", "callback_data": "c:listen"}]]})
        return True
    if gs("muted") != "1":
        _msg = (f"{BRAND} · 新到账\n{LINE}\n\n"
                f"<b>+{row['cny']}</b> CNY\n\n"
                f"通道　{'USDT · 代收' if row['channel'] == 'usdt' else ('支付宝 · 自有码' if (row['mode'] or '') == 'own' else '支付宝 · 代收')}\n"
                f"订单　<code>{row['order_no']}</code>\n"
                f"服务费（{int(round(rate * 100))}%）　-¥{fee:.2f}\n"
                f"入账　<b>¥{net:.2f}</b>\n"
                f"流水　<code>{trade_no or 'ALIPAY-MANUAL'}</code>\n"
                f"时间　{local_dt(paid_at, '%Y-%m-%d %H:%M:%S')}")
        send(_msg)
        notify_listeners(_msg)
    return True


def hook_server():
    """给手机端支付宝到账监听留的回调口：POST /alipay {amount, trade_no}，头 X-Key。"""
    from http.server import BaseHTTPRequestHandler, HTTPServer

    class H(BaseHTTPRequestHandler):
        def _reply(self, code, obj):
            body = json.dumps(obj, ensure_ascii=False).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _self_qr(self):
            try:
                n = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(n) or b""
                d = json.loads(raw) if raw.strip().startswith(b"{") else {}
            except Exception:
                d = {}
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            tok = str(d.get("token") or (q.get("token") or [""])[0] or self.headers.get("X-Token") or "")
            uid = up_uid_by_token(tok)
            if not uid:
                return self._reply(401, {"ok": False, "error": "bad_token"})
            if not lc_active(uid):
                return self._reply(402, {"ok": False, "error": "listen_not_active",
                                         "price": LC_PRICE, "hint": "先开通云端监听"})
            amt = d.get("amount") or (q.get("amount") or [""])[0]
            try:
                amt = float(amt)
                if not (0.01 <= amt <= 10000):
                    raise ValueError
            except Exception:
                return self._reply(400, {"ok": False, "error": "bad_amount"})
            o = new_order('alipay', amt)
            no = o["order_no"]
            c = bdb()
            c.execute("UPDATE pay_orders SET chat_id=? WHERE order_no=?", (uid, no))
            c.commit(); c.close()
            up_touch(uid)
            pay = up_get(uid)
            base = "https://pay-api.lynli.me"
            return self._reply(200, {"ok": True, "order_no": no, "amount": o["cny"], "expires_in": 900,
                                     "qr_image": (base + "/self/qr/" + no + ".png") if pay.get("qr_file") else "",
                                     "qr_url": pay.get("qr_text") or ""})

        def do_GET(self):
            path = self.path.split("?")[0].rstrip("/")
            if path.startswith("/self/qr/") and path.endswith(".png"):
                no = path[len("/self/qr/"):-4]
                try:
                    c = bdb()
                    r = c.execute("SELECT chat_id FROM pay_orders WHERE order_no=?", (no,)).fetchone()
                    c.close()
                    if not r:
                        return self._reply(404, {"ok": False, "error": "no_order"})
                    pay = up_get(r["chat_id"])
                    if not pay.get("qr_file"):
                        return self._reply(404, {"ok": False, "error": "no_qr"})
                    img = qr_file_bytes(pay["qr_file"])
                    self.send_response(200)
                    self.send_header("Content-Type", "image/png")
                    self.send_header("Content-Length", str(len(img)))
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    self.wfile.write(img)
                except Exception as e:
                    print("self qr png error:", e, flush=True)
                    self._reply(500, {"ok": False})
                return
            return self._reply(404, {"ok": False})

        def do_POST(self):
            if self.path.split("?")[0].rstrip("/").endswith("/self/qr"):
                return self._self_qr()
            if not self.path.split("?")[0].rstrip("/").endswith(("alipay", "nzzf", "bufpay")):
                return self._reply(404, {"ok": False})
            try:
                n = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(n) or b""
                if raw.lstrip()[:1] in (b"{",):
                    d = json.loads(raw)
                else:
                    d = {k: v[0] for k, v in urllib.parse.parse_qs(raw.decode(errors="ignore")).items()}
            except Exception:
                return self._reply(400, {"ok": False, "error": "bad_body"})
            user_uid = 0
            if (self.headers.get("X-Key") or "") != HOOK_KEY:
                # 用户自带监听密钥（手机端转发）
                tok = str(d.get("token") or d.get("key") or self.headers.get("X-Token") or "")
                user_uid = up_uid_by_token(tok) if tok else 0
                if not user_uid:
                    return self._reply(401, {"ok": False, "error": "bad_key"})
                up_touch(user_uid)
                if str(d.get("ping") or "") == "1":
                    return self._reply(200, {"ok": True, "pong": True})
                ok = alipay_confirm(d.get("amount"), d.get("trade_no") or d.get("txid") or "", user_uid)
                return self._reply(200, {"ok": ok, "uid": user_uid})
            if self.path.split("?")[0].rstrip("/").endswith("bufpay"):
                cfg = _bp_cfg()
                want = _md5("".join([str(d.get("aoid") or ""), str(d.get("order_id") or ""),
                                     str(d.get("order_uid") or ""), str(d.get("price") or ""),
                                     str(d.get("pay_price") or ""), cfg.get("secret", "")]))
                if cfg.get("secret") and str(d.get("sign") or "").lower() != want:
                    return self._reply(403, {"ok": False, "error": "bad_sign"})
                ok = alipay_confirm(d.get("order_id"), d.get("aoid") or "")
            else:
                ok = alipay_confirm(d.get("out_trade_no") or d.get("order_no") or d.get("amount"),
                                    d.get("trade_no") or d.get("txid") or "")
            return self._reply(200, {"ok": ok})

        def log_message(self, *a):
            pass

    try:
        HTTPServer(("127.0.0.1", HOOK_PORT), H).serve_forever()
    except Exception as e:
        print("hook server error:", e, flush=True)


def match_bot_orders(address):
    """用链上入账核对机器人库里的待付单，命中即播报。返回已用掉的 txid 集合。"""
    c = bdb()
    rows = [dict(x) for x in c.execute(
        "SELECT * FROM pay_orders WHERE channel='usdt' AND status='pending' "
        "AND created_at >= datetime('now','-120 seconds')")]
    c.close()
    if not rows:
        return set()
    deps = usdt_deposits(address, 50)
    used = set()
    for o in rows:
        try:
            want = float(o["usdt"])
            created_ms = int(datetime.strptime(o["created_at"], "%Y-%m-%d %H:%M:%S")
                             .replace(tzinfo=timezone.utc).timestamp() * 1000)
        except Exception:
            continue
        for dep in deps:
            txid = str(dep.get("txid") or "")
            if not txid or txid in used:
                continue
            try:
                amt = float(dep.get("amount")); ts = int(dep.get("ts") or 0)
            except Exception:
                continue
            if abs(amt - want) > 0.000001 or ts < created_ms - 300000:
                continue
            used.add(txid)
            paid_at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
            _rate = order_fee_rate(o)
            _fee = round(float(o["cny"]) * _rate, 2)
            _net = round(float(o["cny"]) - _fee, 2)
            c = bdb()
            c.execute("UPDATE pay_orders SET status='paid',txid=?,paid_at=?,fee=? "
                      "WHERE order_no=? AND status='pending'",
                      (txid, paid_at, _fee, o["order_no"]))
            c.commit(); c.close()
            purge_pay_msg(o["order_no"])
            if gs("muted") != "1":
                _umsg = (f"{BRAND} · 新到账\n{LINE}\n\n"
                         f"<b>+{o['cny']}</b> CNY\n\n"
                         f"通道　USDT · 代收\n"
                         f"订单　<code>{o['order_no']}</code>\n"
                         f"服务费（{int(round(_rate * 100))}%）　-¥{_fee:.2f}\n"
                         f"入账　<b>¥{_net:.2f}</b>\n"
                         f"流水　<code>{txid}</code>\n"
                         f"时间　{local_dt(paid_at, '%Y-%m-%d %H:%M:%S')}")
                send(_umsg)
                notify_listeners(_umsg)
            break
    return used


def usdt_scan():
    # 按需：没有窗口期内的待付单、且没开常驻监听时，不访问链上接口
    if gs("watch_always") != "1" and not usdt_active_window():
        return
    c = bdb()
    ws = [dict(x) for x in c.execute("SELECT address,cursor FROM usdt_watch")]
    c.close()
    if not ws:
        return
    key = usdt_key()
    for w in ws:
        try:
            q = urllib.parse.urlencode({"address": w["address"], "since_ms": w["cursor"], "key": key})
            with urllib.request.urlopen(f"{USDT_API}/usdt/poll?{q}", timeout=15) as r:
                d = json.loads(r.read().decode())
        except Exception:
            continue
        if not d.get("ok"):
            continue
        matched = match_bot_orders(w["address"])
        for dep in d.get("deposits", []):
            if str(dep.get("txid") or "") in matched:
                continue
            c = bdb()
            n = c.execute("INSERT OR IGNORE INTO events(id,kind,ref,payload) VALUES(?,?,?,?)",
                          (f"usdt:{dep['txid']}", "usdt", w["address"],
                           json.dumps(dep, ensure_ascii=False))).rowcount
            c.commit()
            c.close()
            if n and gs("muted") != "1":
                send(f"{BRAND} · USDT 到账\n{LINE}\n\n"
                     f"<b>+{dep['amount']}</b> USDT\n\n"
                     f"地址　<code>{w['address']}</code>\n"
                     f"来自　<code>{dep.get('from', '-')}</code>\n"
                     f"TX　　<code>{dep['txid']}</code>\n"
                     f"时间　{ts_fmt(dep.get('ts'))}")
        if d.get("cursor"):
            c = bdb()
            c.execute("UPDATE usdt_watch SET cursor=? WHERE address=?", (d["cursor"], w["address"]))
            c.commit()
            c.close()


def worker():
    while True:
        try:
            poll_orders()
            alipay_official_poll()
            usdt_scan()
        except Exception as e:
            print("worker error:", e, flush=True)
        time.sleep(TICK)


def daily_report_loop():
    last = ""
    while True:
        now = datetime.now(TZ)
        if now.strftime("%H:%M") == "09:00" and last != now.strftime("%Y-%m-%d"):
            last = now.strftime("%Y-%m-%d")
            y = (now - timedelta(days=1)).strftime("%Y-%m-%d")
            r = qt_rows("SELECT COUNT(*) n, COALESCE(SUM(amount_minor),0) s FROM orders "
                        "WHERE status='paid' AND substr(COALESCE(paid_at,created_at),1,10)=?", (y,))
            n = r[0]["n"] if r else 0
            s = r[0]["s"] if r else 0
            send(f"{BRAND} · 每日汇总\n{LINE}\n\n{y}\n\n"
                 f"支付宝到账　{n} 笔　<b>{money(s)}</b> CNY")
        time.sleep(30)


# ---------------- 消息处理 ----------------
def admins():
    c = bdb()
    ids = {r["uid"] for r in c.execute("SELECT uid FROM admins")}
    c.close()
    ids |= {int(x) for x in os.getenv("ADMIN_IDS", "").replace(" ", "").split(",") if x.isdigit()}
    return ids


def is_admin(uid):
    return uid in admins()


def set_commands():
    cmds = [("menu", "主菜单"), ("orders", "订单查询"), ("help", "帮助说明")]
    try:
        tg_json("setMyCommands", {"commands": [{"command": c, "description": d} for c, d in cmds]})
        print("command menu synced:", len(cmds), flush=True)
    except Exception as e:
        print("setMyCommands error:", e, flush=True)


HELP = (f"{BRAND} · 命令说明\n{LINE}\n\n"
        "/menu　主菜单\n"
        "/alipay　支付宝收款明细\n"
        "/usdt　USDT 到账明细\n"
        "/orders　订单查询\n"
        "/stats　收款统计\n"
        "/status　运行状态\n"
        "/sub　USDT 订阅管理\n"
        "/new　新建收款单\n"
        "/mute　播报开关\n"
        "/help　命令说明\n\n"
        f"{LINE}\n"
        "订阅用法\n"
        "<code>/sub add T地址</code>\n"
        "<code>/sub del T地址</code>\n\n"
        "新建收款单\n<code>/new 0.5 商品名称</code>\n\n"
        "直接发金额数字，再选支付宝或 USDT 出收款码。")


_RATE = {"v": 0.0, "ts": 0.0}


def _rate_fetch():
    try:
        with urllib.request.urlopen(PAY_API + "/api/v1/rate", timeout=6) as r:
            v = float(json.loads(r.read().decode()).get("usdt_cny") or 0)
        if 5 < v < 12:
            _RATE["v"] = v
            _RATE["ts"] = time.time()
            try:
                ss("usdt_rate", "%.6f" % v)
                ss("usdt_rate_ts", "%.0f" % _RATE["ts"])
            except Exception:
                pass
    except Exception as e:
        print("rate error:", e, flush=True)


def _rate_warm():
    try:
        if not _RATE["v"]:
            v = float(gs("usdt_rate") or 0)
            if 5 < v < 12:
                _RATE["v"] = v
                _RATE["ts"] = float(gs("usdt_rate_ts") or 0)
    except Exception:
        pass
    if not _RATE["ts"] or time.time() - _RATE["ts"] > 60:
        try:
            threading.Thread(target=_rate_fetch, daemon=True).start()
        except Exception:
            pass


def usdt_rate():
    """永远不阻塞：有缓存立即返回，过期了在后台刷新。"""
    _rate_warm()
    return _RATE["v"] or 7.0


try:
    threading.Thread(target=_rate_warm, daemon=True).start()
except Exception:
    pass


def _trim_logs():
    """日志超 3MB 只留最后 2000 行，别把服务器塞满。"""
    path = "/var/lib/safew-bot/updates.log"
    try:
        if os.path.getsize(path) > 3 * 1024 * 1024:
            with open(path, "r", errors="ignore") as f:
                tail = f.readlines()[-2000:]
            with open(path, "w") as f:
                f.writelines(tail)
    except Exception:
        pass


def _dep_warm():
    try:
        for a in watches():
            try:
                _dep_fetch(a, 50)
            except Exception:
                pass
    except Exception:
        pass


try:
    threading.Thread(target=_dep_warm, daemon=True).start()
except Exception:
    pass

try:
    _trim_logs()
except Exception:
    pass


BUFPAY_CFG = os.getenv("BUFPAY_CFG", "/etc/safew-bot/bufpay.json")
NZZF_CFG = os.getenv("NZZF_CFG", "/etc/safew-bot/nzzf.json")
ALIPAY_OFFICIAL_CFG = os.getenv("ALIPAY_OFFICIAL_CFG", "/etc/safew-bot/alipay.json")
ALIPAY_CFG = os.getenv("ALIPAY_CFG", "/etc/safew-bot/alipay_provider.json")
ALIPAY_QR_FILE = os.getenv("ALIPAY_QR_FILE", "/var/lib/safew-bot/alipay_qr.png")
HOOK_KEY = os.getenv("HOOK_KEY", "qtk_hook_" + "9f21c7")
HOOK_PORT = int(os.getenv("HOOK_PORT", "8789"))
USDT_ADDR = os.getenv("USDT_PAY_ADDRESS", "TF6hfVuUNwn314BDapWhNA2JNw1XaRv7Rg").strip()


def order_card(amount_cny, order_no, when, ch):
    t = (f"{BRAND} · 收款单\n{LINE}\n\n"
         f"金额　<b>{amount_cny}</b> CNY\n")
    qr = ""
    if ch == "usdt":
        rate = usdt_rate()
        usdt = f"{(float(amount_cny) / rate):.2f}"
        t += (f"应付　<b>{usdt}</b> USDT\n"
              f"汇率　1 USDT ≈ {rate:.4f} CNY\n")
        t += (f"时间　{when}\n"
              f"订单　<code>{order_no}</code>\n\n"
              f"地址（点一下复制）\n<code>{USDT_ADDR}</code>")
        qr = f"{PAY_PUBLIC}/qr/{order_no}.png"
    else:
        t += (f"时间　{when}\n"
              f"订单　<code>{order_no}</code>")
    return t, qr


def save_alipay_qr(msg):
    photos = msg.get("photo") or []
    if not photos:
        return False
    fid = photos[-1].get("file_id")
    try:
        r = tg("getFile", file_id=fid)
        fp = ((r.get("result") or {}).get("file_path") or "")
        if not fp:
            raise RuntimeError("no_file_path")
        with urllib.request.urlopen(f"{BASE}/file/bot{TOKEN}/{fp}", timeout=30) as resp:
            data = resp.read()
        with open(ALIPAY_QR_FILE, "wb") as f:
            f.write(data)
        return True
    except Exception as e:
        print("save qr error:", e, flush=True)
        return False


PUBLIC_CMDS = ("/start", "/menu", "/orders", "/rate", "/wd", "/help", "/chatid")
ADMIN_CMDS = ("/admin", "/stats", "/status", "/users", "/export", "/broadcast",
              "/mute", "/new", "/alipay", "/usdt", "/sub", "/watch", "/unwatch",
              "/watches", "/setchat", "/cfm")


def handle_message(msg):
    _chat = msg.get("chat") or {}
    if _chat.get("type") in ("channel", "supergroup", "group") and not (msg.get("from") or {}).get("id"):
        bind_store_chat(_chat.get("id") or 0, _chat.get("title") or _chat.get("username") or "")
        return
    chat_id = msg["chat"]["id"]
    frm = msg.get("from") or {}
    uid = frm.get("id")
    name = frm.get("username") or frm.get("first_name") or str(uid)
    remember_user(uid, frm)

    if is_admin(uid) and us_get(uid, "await_bc_text") == "1":
        fid = ""
        if msg.get("photo"):
            try:
                fid = str(((msg.get("photo") or [])[-1] or {}).get("file_id") or "")
            except Exception:
                fid = ""
        body = (msg.get("text") or msg.get("caption") or "").strip()
        if fid or body:
            us_set(uid, "await_bc_text", "0")
            d = bc_get()
            d["text"] = body
            if fid:
                d["file"] = fid
            bc_set(d)
            pmid = int(us_get(uid, "await_prompt_mid") or 0)
            us_set(uid, "await_prompt_mid", "0")
            try:
                bc_deliver(chat_id, d)
            except Exception as e:
                print("bc preview error:", e, flush=True)
            t, kb = bc_panel()
            m = "👀 上面就是用户看到的样子，确认没问题就推送。"
            if pmid:
                reply(m + "\n\n" + t, kb, chat_id, pmid)
            else:
                send(m + "\n\n" + t, kb, chat_id=chat_id)
            return

    if is_admin(uid) and us_get(uid, "await_bc_btn") == "1":
        body = (msg.get("text") or "").strip()
        if body:
            us_set(uid, "await_bc_btn", "0")
            rows = []
            for line in body.splitlines():
                line = line.strip()
                if not line:
                    continue
                row = []
                for seg in line.split("||"):
                    if "|" not in seg:
                        continue
                    bt, bu = seg.split("|", 1)
                    bt = bt.strip()[:40]
                    bu = bu.strip()
                    if bt and re.match(r"^https?://", bu):
                        row.append({"text": bt, "url": bu})
                if row:
                    rows.append(row)
                if len(rows) >= 6:
                    break
            d = bc_get()
            d["buttons"] = rows
            bc_set(d)
            pmid = int(us_get(uid, "await_prompt_mid") or 0)
            us_set(uid, "await_prompt_mid", "0")
            try:
                bc_deliver(chat_id, d)
            except Exception as e:
                print("bc btn preview error:", e, flush=True)
            t, kb = bc_panel()
            m = ("🔘 按钮已挂上 <b>%d</b> 排。" % len(rows)) if rows else "⚠️ 没识别到合法按钮，格式要是 文字|https://链接"
            if pmid:
                reply(m + "\n\n" + t, kb, chat_id, pmid)
            else:
                send(m + "\n\n" + t, kb, chat_id=chat_id)
            return

    if us_get(uid, "await_lusdt") == "1" and (msg.get("text") or "").strip():
        body = (msg.get("text") or "").strip()
        us_set(uid, "await_lusdt", "0")
        pmid = int(us_get(uid, "await_prompt_mid") or 0)
        us_set(uid, "await_prompt_mid", "0")
        net = lusdt_valid(body)
        if net:
            lusdt_set(uid, body)
            head = ("✅ 监听到账地址已更新（%s）。\n新的 USDT 直接打这个地址，到账即播报。"
                    % net)
        else:
            head = ("⚠️ 地址格式不对：TRC20 是 T 开头 34 位，ERC20 是 0x 开头 42 位。\n"
                    "再发一次，或点下方按钮重填。")
        t, kb = lusdt_page(uid)
        if pmid:
            reply(head + "\n\n" + t, kb, chat_id, pmid)
        else:
            send(head + "\n\n" + t, kb, chat_id=chat_id)
        return

    if msg.get("photo"):
        photos = msg.get("photo") or []
        fid = ""
        try:
            fid = str((photos[-1] or {}).get("file_id") or "")
        except Exception:
            fid = ""
        if us_get(uid, "await_qr") == "1" and fid:
            us_set(uid, "await_qr", "0")
            up_set(uid, "file", fid)
            pmid = int(us_get(uid, "await_prompt_mid") or 0)
            us_set(uid, "await_prompt_mid", "0")
            m = "收款码已绑定，钱直接进你自己的账户。"
            t, kb = listen_center(uid, is_admin(uid))
            if pmid:
                reply(m + "\n\n" + t, kb, chat_id, pmid)
            else:
                send(m + "\n\n" + t, kb, chat_id=chat_id)
            return
        if not is_admin(uid):
            return
        if save_alipay_qr(msg):
            send("支付宝收款码已保存，之后点支付宝按钮就出这张码。", menu_kb(), chat_id=chat_id)
        else:
            send("收款码保存失败，再发一次试试。", menu_kb(), chat_id=chat_id)
        return

    text = (msg.get("text") or "").strip()
    if not text:
        return

    if us_get(uid, "await_listener") == "1" and re.fullmatch(r"\d{5,15}", text):
        us_set(uid, "await_listener", "0")
        if not is_admin(uid):
            send(menu_text(uid), menu_kb(uid), chat_id=chat_id)
            return
        ok, m = listener_add(int(text))
        t, kb = listeners_page()
        pmid = int(us_get(uid, "await_prompt_mid") or 0)
        us_set(uid, "await_prompt_mid", "0")
        if pmid:
            reply(m + "\n\n" + t, kb, chat_id, pmid)
        else:
            send(m + "\n\n" + t, kb, chat_id=chat_id)
        return

    if us_get(uid, "await_qr") == "1" and text.startswith(("http://", "https://")):
        us_set(uid, "await_qr", "0")
        up_set(uid, "text", text)
        pmid = int(us_get(uid, "await_prompt_mid") or 0)
        us_set(uid, "await_prompt_mid", "0")
        m = "收款码链接已保存，钱直接进你自己的账户。"
        t, kb = listen_center(uid, is_admin(uid))
        if pmid:
            reply(m + "\n\n" + t, kb, chat_id, pmid)
        else:
            send(m + "\n\n" + t, kb, chat_id=chat_id)
        return

    _aa = us_get(uid, "await_addr")
    if _aa in ("1", "cny", "usdt"):
        kind = "usdt" if _aa == "usdt" else "cny"
        us_set(uid, "await_addr", "0")
        a = text.strip()
        pmid = int(us_get(uid, "await_prompt_mid") or 0)
        us_set(uid, "await_prompt_mid", "0")
        need = 20 if kind == "usdt" else 4
        if len(a) < need or a.startswith("/"):
            m = "地址太短了，重新发一次。"
            t, kb = addr_page(uid)
        else:
            wd_addr_set(uid, a, kind)
            m = ("%s收款地址已保存：<code>%s</code>" % ("USDT " if kind == "usdt" else "支付宝", a))
            t, kb = addr_page(uid)
        if pmid:
            reply(m + "\n\n" + t, kb, chat_id, pmid)
        else:
            send(m + "\n\n" + t, kb, chat_id=chat_id)
        return

    if us_get(uid, "await_broadcast") == "1" and is_admin(uid):
        us_set(uid, "await_broadcast", "0")
        pmid = int(us_get(uid, "await_prompt_mid") or 0)
        us_set(uid, "await_prompt_mid", "0")
        okn, fail, tot = broadcast_send(uid, text)
        m = ("📢 群发完成\n" + LINE + "\n\n成功 %d　失败 %d\n范围：最近活跃 %d 个用户"
             % (okn, fail, tot))
        t, kb = admin_home()
        if pmid:
            reply(m + "\n\n" + t, kb, chat_id, pmid)
        else:
            send(m + "\n\n" + t, kb, chat_id=chat_id)
        return

    if us_get(uid, "await_withdraw") in ("1", "cny", "usdt") and re.fullmatch(r"\d{1,7}(?:\.\d{1,2})?", text):
        us_set(uid, "await_withdraw", "0")
        ok, m = withdraw_apply(uid, float(text), "usdt")
        t, kb = withdraw_page(uid)
        pmid = int(us_get(uid, "await_prompt_mid") or 0)
        us_set(uid, "await_prompt_mid", "0")
        if pmid:
            reply(m + "\n\n" + t, kb, chat_id, pmid)
        else:
            send(m + "\n\n" + t, kb, chat_id=chat_id)
        return

    if re.fullmatch(r"\d{1,7}(?:\.\d{1,6})?", text):
        try:
            val = float(text)
        except ValueError:
            val = 0
        if val < 1 or val > 1000:
            send(f"{BRAND} · 金额超出范围\n{LINE}\n\n当前输入　<b>{text}</b>\n"
                 f"单笔限额　1 – 1000 CNY\n\n重新发一个金额即可。", menu_kb(uid), chat_id=chat_id)
            return
        kb = {"inline_keyboard": [[{"text": "支付宝", "callback_data": f"chg:{text}:alipay"},
                                   {"text": "USDT", "callback_data": f"chg:{text}:usdt"}]]}
        send(f"{BRAND} · 收款\n{LINE}\n\n金额　<b>{text}</b>\n\n选择收款方式：", kb, chat_id=chat_id)
        return

    if not text.startswith("/"):
        low = text.lower()
        if "usdt" in low or "泰达" in text or "链上" in text:
            show("2", chat_id, uid)
        elif "支付宝" in text or "alipay" in low:
            show("1", chat_id, uid)
        elif "客服" in text or "人工" in text:
            t, kb = help_page()
            send(t, kb, chat_id=chat_id)
        elif "汇率" in text or "rate" in low:
            t, kb = rate_page()
            send(t, kb, chat_id=chat_id)
        elif "订单" in text or "记录" in text:
            t, kb = my_orders(chat_id, 0)
            send(t, kb, chat_id=chat_id)
        elif "收款" in text or "充值" in text or "付款" in text:
            t, kb = amount_picker()
            send(t, kb, chat_id=chat_id)
        else:
            send(menu_text(uid), menu_kb(uid), chat_id=chat_id)
        return

    cmd, _, arg = text.partition(" ")
    cmd = cmd.split("@")[0].lower()

    if cmd == "/start":
        try:
            api_key_sync(uid)
        except Exception:
            pass
        if arg.startswith("u") and arg[1:].isdigit() and is_admin(uid):
            _t, _k = admin_user_detail(int(arg[1:]))
            send(_t, _k, chat_id=chat_id)
            return
        if not admins():
            c = bdb()
            c.execute("INSERT OR IGNORE INTO admins(uid,name) VALUES(?,?)", (uid, name))
            c.commit()
            c.close()
            ss("chat_id", chat_id)
            send(f"初始化完成。\n管理员 <b>{name}</b>\n本会话接收收款播报。\n\n" + menu_text(uid), menu_kb(uid))
            return
        if is_admin(uid):
            ss("chat_id", chat_id)
            send("已连接，本会话接收收款播报。\n\n" + menu_text(uid), menu_kb(uid))
        else:
            send(menu_text(uid), menu_kb(uid), chat_id=chat_id)
        return

    if cmd == "/admin" and is_admin(uid):
        t, kb = admin_home()
        send(t, kb, chat_id=chat_id)
        return
    if cmd == "/chatid":
        send(f"chat_id <code>{chat_id}</code>\nuser_id <code>{uid}</code>", chat_id=chat_id)
        return
    if cmd == "/help":
        send(HELP, menu_kb(uid), chat_id=chat_id)
        return
    if cmd in ADMIN_CMDS and not is_admin(uid):
        try:
            with open("/var/lib/safew-bot/updates.log", "a") as _f:
                _f.write("%s DENY %s uid=%s\n" % (time.strftime("%H:%M:%S"), cmd, uid))
        except Exception:
            pass
        send("⛔ <b>该命令仅超级管理员可用</b>\n" + LINE +
             "\n\n你当前是普通用户，可用命令：\n"
             "/menu 主菜单　/orders 我的订单　/rate 汇率　/help 使用帮助\n\n"
             "直接发金额即可收款，需要接口请点「🔌 接口申请」。",
             menu_kb(uid), chat_id=chat_id)
        return
    if cmd not in PUBLIC_CMDS and not is_admin(uid):
        send(menu_text(uid), menu_kb(uid), chat_id=chat_id)
        return

    if cmd == "/menu":
        send(menu_text(uid), menu_kb(uid), chat_id=chat_id)
    elif cmd == "/wd":
        t, kb = withdraw_page(uid)
        send(t, kb, chat_id=chat_id)
    elif cmd == "/alipay":
        t, kb = alipay_page(int(arg) if arg.isdigit() else 0)
        send(t, kb, chat_id=chat_id)
    elif cmd == "/usdt":
        t, kb = usdt_page()
        send(t, kb, chat_id=chat_id)
    elif cmd == "/orders":
        t, kb = orders_hub(chat_id, is_admin(uid or 0), int(arg) if arg.isdigit() else 0)
        send(t, kb, chat_id=chat_id)
    elif cmd == "/rate":
        t, kb = rate_page()
        send(t, kb, chat_id=chat_id)
    elif cmd == "/stats":
        t, kb = stats_text()
        send(t, kb, chat_id=chat_id)
    elif cmd == "/status":
        t, kb = status_text()
        send(t, kb, chat_id=chat_id)
    elif cmd == "/mute":
        now = gs("muted") == "1"
        ss("muted", "0" if now else "1")
        send(f"播报已{'恢复' if now else '暂停'}。", menu_kb(), chat_id=chat_id)
    elif cmd == "/users":
        c = bdb()
        try:
            tot = c.execute("SELECT COUNT(*) n FROM users").fetchone()["n"]
            day = c.execute("SELECT COUNT(*) n FROM users WHERE updated_at>=datetime('now','-1 day')").fetchone()["n"]
            rows = [dict(r) for r in c.execute(
                "SELECT uid,nickname,username,updated_at FROM users ORDER BY updated_at DESC LIMIT 10")]
        except Exception:
            tot, day, rows = 0, 0, []
        c.close()
        out = ["👥 <b>用户概览</b>", LINE, "",
               "累计用户　<b>%d</b>" % tot,
               "24h 活跃　<b>%d</b>" % day, "",
               "<b>最近活跃</b>"]
        for r in rows:
            out.append("%s　<code>%s</code>　%s" % (r["nickname"] or ("@" + (r["username"] or "—")),
                                                    r["uid"], (r["updated_at"] or "")[5:16]))
        send("\n".join(out), {"inline_keyboard": [[{"text": "« 返回", "callback_data": "menu"}]]},
             chat_id=chat_id)
    elif cmd == "/export":
        ok = do_export("weekly" if arg.strip() in ("week", "weekly", "周") else "daily", force=True)
        send("📦 归档已推送：" + ("成功" if ok else "失败，检查频道绑定或日志"),
             {"inline_keyboard": [[{"text": "« 返回", "callback_data": "menu"}]]}, chat_id=chat_id)
    elif cmd == "/broadcast":
        msg = arg.strip()
        if not msg:
            send("用法：<code>/broadcast 公告内容</code>\n仅超级管理员可用，发送给全部用户。",
                 menu_kb(), chat_id=chat_id)
            return
        okn, fail, tot = broadcast_send(uid, msg)
        send("📢 群发完成\n" + LINE + "\n\n成功 %d　失败 %d\n范围：最近活跃 %d 个用户"
             % (okn, fail, tot), menu_kb(), chat_id=chat_id)
    elif cmd == "/new":
        parts = arg.split(maxsplit=1)
        if len(parts) < 2:
            send("用法：<code>/new 金额 商品名称</code>\n例：<code>/new 0.5 会员一个月</code>", menu_kb(), chat_id=chat_id)
            return
        amt, subject = parts[0].strip(), parts[1].strip()[:60]
        try:
            d = create_pay_order(amt, subject)
        except Exception as e:
            send(f"{BRAND} · 建单失败\n{LINE}\n\n{str(e)[:160]}", menu_kb(), chat_id=chat_id)
            return
        no = d.get("order_no")
        text = (f"{BRAND} · 收款单\n{LINE}\n\n"
                f"金额　<b>{d.get('amount')}</b> USDT\n"
                f"单号　<code>{no}</code>\n\n"
                f"收款码\n{d.get('qr')}")
        kb = back_kb([[{"text": "订单进度", "callback_data": "orders:0:pending"}]])
        send(text, kb, chat_id=chat_id)
        try:
            tg("sendPhoto", chat_id=chat_id, photo=d.get("qr"),
               caption=f"{d.get('amount')} USDT · {no}")
        except Exception as e:
            print("sendPhoto failed:", e, flush=True)
    elif cmd in ("/sub", "/watch", "/unwatch", "/watches"):
        a = arg.strip()
        act = None
        if cmd == "/sub":
            if a.startswith("add "):
                act, a = "add", a[4:].strip()
            elif a.startswith("del "):
                act, a = "del", a[4:].strip()
        elif cmd == "/watch":
            act = "add"
        elif cmd == "/unwatch":
            act = "del"
        if act is None:
            t, kb = watches_text()
            send(t, kb, chat_id=chat_id)
            return
        if not (a.startswith("T") and len(a) > 30):
            send("用法：/sub add T地址　或　/sub del T地址", chat_id=chat_id)
            return
        c = bdb()
        if act == "add":
            c.execute("INSERT OR IGNORE INTO usdt_watch(address,cursor) VALUES(?,?)",
                      (a, int(time.time() * 1000)))
            c.commit()
            c.close()
            send(f"已订阅\n<code>{a}</code>\n链上入账将自动播报。", chat_id=chat_id)
        else:
            c.execute("DELETE FROM usdt_watch WHERE address=?", (a,))
            c.commit()
            c.close()
            send(f"已取消\n<code>{a}</code>", chat_id=chat_id)
    elif cmd == "/addadmin":
        if not arg.isdigit():
            send("用法：/addadmin 用户ID", chat_id=chat_id)
            return
        c = bdb()
        c.execute("INSERT OR IGNORE INTO admins(uid,name) VALUES(?,?)", (int(arg), "added"))
        c.commit()
        c.close()
        send(f"已添加管理员 <code>{arg}</code>", chat_id=chat_id)
    elif cmd == "/admins":
        c = bdb()
        rows = [dict(r) for r in c.execute("SELECT uid,name FROM admins")]
        c.close()
        body = "\n".join(f"· <code>{r['uid']}</code>　{r['name']}" for r in rows) or "（无）"
        send(f"{BRAND} · 管理员\n{LINE}\n\n" + body, chat_id=chat_id)
    elif cmd == "/setchat":
        if is_admin(uid):
            ss("chat_id", chat_id)
            send("✅ 播报会话已设为当前对话。\n<code>%s</code>" % chat_id, chat_id=chat_id)
    elif cmd == "/cfm":
        if is_admin(uid) and arg:
            ok = confirm_paid(arg.strip())
            send(("✅ 已标记到账　<code>%s</code>" if ok else "⚠️ 未找到待付订单　<code>%s</code>")
                 % arg.strip(), menu_kb(), chat_id=chat_id)
        elif is_admin(uid):
            send("用法：/cfm 订单号", chat_id=chat_id)


def handle_cb(cb):
    uid = (cb.get("from") or {}).get("id")
    remember_user(uid, cb.get("from") or {})
    data = cb.get("data", "")
    msg = cb.get("message") or {}
    cid = (msg.get("chat") or {}).get("id") or gs("chat_id")
    mid = msg.get("message_id")
    try:
        with open("/var/lib/safew-bot/updates.log", "a") as f:
            f.write(time.strftime("%H:%M:%S") + " CALLBACK " + data + "\n")
    except Exception:
        pass

    admin = is_admin(uid)
    if data.split(":")[0] in ("stats", "status", "mute", "watches", "alipay", "orders", "cfm", "usdt") and not admin:
        try:
            tg("answerCallbackQuery", callback_query_id=cb["id"], text="该功能仅管理员可用")
        except Exception:
            pass
        return

    toast = ""
    if data.startswith("chg:"):
        try:
            _, amt, ch = data.split(":")
        except ValueError:
            return
        now_ts = time.time()
        with CHG_LOCK:
            last = CHG_AT.get(uid, 0)
            if now_ts - last < 4:
                try:
                    tg("answerCallbackQuery", callback_query_id=cb["id"],
                       text="收款码正在生成，稍等", show_alert=False)
                except Exception:
                    pass
                return
            CHG_AT[uid] = now_ts
        try:
            cc = bdb()
            dup = cc.execute("SELECT order_no,created_at FROM pay_orders WHERE chat_id=? AND channel=? "
                             "AND status='pending' AND ABS(CAST(cny AS REAL)-?)<0.005 "
                             "AND created_at >= datetime('now','-120 seconds') ORDER BY rowid DESC LIMIT 1",
                             (cid, ch, float(amt))).fetchone()
            cc.close()
        except Exception:
            dup = None
        if dup:
            try:
                tg("answerCallbackQuery", callback_query_id=cb["id"],
                   text="已有同金额待付订单，直接扫上面那张码", show_alert=True)
            except Exception:
                pass
            return
        try:
            o = new_order(ch, amt, "plat")
        except Exception as e:
            send(f"{BRAND} · 建单失败\n{LINE}\n\n{str(e)[:160]}", menu_kb(), chat_id=cid)
            return
        no = o["order_no"]
        when = datetime.now(TZ).strftime("%Y-%m-%d %H:%M:%S")
        sent_id = None
        if ch == "usdt":
            caption = (f"{BRAND} · 收款单\n{LINE}\n\n"
                       f"金额　<b>{o['cny']}</b> CNY\n"
                       f"应付　<b>{o['usdt']}</b> USDT\n"
                       f"汇率　1 USDT ≈ {o['rate']:.4f} CNY\n"
                       f"时间　{when}\n"
                       f"订单　<code>{no}</code>\n"
                       f"代收服务费　3%（入账按扣除后金额）\n\n"
                       f"地址（点一下复制）\n<code>{USDT_ADDR}</code>")
            try:
                r = send_photo(cid, qr_png(USDT_ADDR), caption)
                if r.get("ok"):
                    sent_id = (r.get("result") or {}).get("message_id")
                else:
                    print("sendPhoto failed:", json.dumps(r, ensure_ascii=False)[:200], flush=True)
            except Exception as e:
                print("sendPhoto error:", e, flush=True)
            if not sent_id:
                sent_id = send(caption, back_kb([[{"text": "订单进度", "callback_data": "orders:0:pending"}]]), chat_id=cid)
        else:
            caption = (f"{BRAND} · 收款单\n{LINE}\n\n"
                       f"金额　<b>{o['cny']}</b> CNY\n"
                       f"时间　{when}\n"
                       f"订单　<code>{no}</code>\n"
                       f"代收服务费　10%（入账按扣除后金额）\n\n"
                       f"支付宝扫码付款，备注可填 <code>{no[-4:]}</code>")
            bp = None
            aoid = ""
            try:
                qt = qtpay_create(o["cny"])
            except Exception as e:
                qt = None
                print("qtpay create error:", e, flush=True)
            if qt and qt.get("qr"):
                caption = (f"💠 <b>{BRAND}</b>\n\n"
                           f"金额　¥{qt['amount']}\n"
                           f"通道　支付宝\n"
                           f"时间　{when}\n"
                           f"订单　<code>{no}</code>\n"
                           f"代收服务费　10%（入账按扣除后金额）\n\n"
                           f"扫码付款（15 分钟内有效），{PAY_MSG_TTL} 秒后自动删除")
                try:
                    r = send_photo(cid, qr_png(qt["qr"]), caption)
                    if r.get("ok"):
                        sent_id = (r.get("result") or {}).get("message_id")
                except Exception as e:
                    print("qtpay photo error:", e, flush=True)
                if sent_id:
                    map_svc(no, qt["order_no"])
                    threading.Thread(target=qtpay_watch, args=(no, qt["order_no"]), daemon=True).start()
            try:
                bp = None if sent_id else bufpay_create(no, o["cny"])
            except Exception as e:
                print("bufpay error:", e, flush=True)
            if bp and bp.get("qr"):
                aoid = bp.get("aoid") or ""
                pay_amt = bp.get("qr_price") or o["cny"]
                caption = (f"💠 <b>晴天支付</b>\n\n"
                           f"金额　¥{pay_amt}\n"
                           f"通道　支付宝\n"
                           f"时间　{when}\n"
                           f"订单　<code>{no}</code>\n\n"
                           f"扫码付款，{PAY_MSG_TTL} 秒后自动删除")
                if aoid:
                    c = bdb()
                    c.execute("UPDATE pay_orders SET txid=?, cny=? WHERE order_no=?", (aoid, pay_amt, no))
                    c.commit(); c.close()
                try:
                    r = send_photo(cid, qr_png(bp["qr"]), caption)
                    if r.get("ok"):
                        sent_id = (r.get("result") or {}).get("message_id")
                except Exception as e:
                    print("bufpay photo error:", e, flush=True)
                if sent_id and aoid:
                    threading.Thread(target=bufpay_watch, args=(no, aoid), daemon=True).start()
            prov_qr = None
            if not sent_id:
                try:
                    prov_qr = alipay_official_create(no, o["cny"])
                except Exception as e:
                    print("alipay official error:", e, flush=True)
            if not prov_qr and not sent_id:
                try:
                    prov_qr = nzzf_create(no, o["cny"])
                except Exception as e:
                    print("nzzf create error:", e, flush=True)
            if prov_qr and not sent_id:
                try:
                    r = send_photo(cid, qr_png(prov_qr), caption)
                    if r.get("ok"):
                        sent_id = (r.get("result") or {}).get("message_id")
                except Exception as e:
                    print("alipay prov photo error:", e, flush=True)
            if not sent_id:
                caption += "\n\n（还没收到你的支付宝收款码，把收款码截图发给机器人即可）"
                sent_id = send(caption, back_kb([[{"text": "改用 USDT", "callback_data": f"chg:{amt}:usdt"}]]), chat_id=cid)

        if sent_id:
            try:
                c = bdb()
                c.execute("INSERT OR REPLACE INTO pay_msgs(order_no,chat_id,message_id) VALUES(?,?,?)", (no, cid, sent_id))
                c.execute("UPDATE pay_orders SET chat_id=? WHERE order_no=?", (cid, no))
                c.commit(); c.close()
                threading.Timer(PAY_MSG_TTL, purge_pay_msg, args=(no,)).start()
            except Exception as e:
                print("pay_msgs error:", e, flush=True)
        if mid:
            try:
                tg_json("deleteMessage", {"chat_id": cid, "message_id": mid})
            except Exception as e:
                print("delete prompt error:", e, flush=True)
        try:
            tg("answerCallbackQuery", callback_query_id=cb["id"], text="收款单已生成")
        except Exception:
            pass
        return

    if data.startswith("c:") and not data.startswith(("c:listen", "c:api", "c:admin", "c:apidoc", "c:adm")):
        parts = data.split(":")
        act = parts[1] if len(parts) > 1 else ""
        if act == "amt":
            text, kb = amount_picker()
            toast = "选择金额"
        elif act == "hub":
            pp = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 0
            text, kb = orders_hub(cid, admin, pp)
            toast = "订单与收款"
        elif act == "my":
            pp = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 0
            text, kb = orders_hub(cid, admin, pp)
            toast = "订单与收款"
        elif act == "rate":
            text, kb = rate_page()
            toast = "实时汇率"
        elif act == "help":
            sub = parts[2] if len(parts) > 2 else ""
            if sub == "fee":
                text, kb = help_fee(); toast = "点位收取"
            elif sub == "data":
                text, kb = help_data(); toast = "数据存储"
            elif sub == "pay":
                text, kb = help_pay(); toast = "收款说明"
            elif sub == "api":
                text, kb = help_api(); toast = "接口申请"
            elif sub == "wd":
                text, kb = help_wd(); toast = "快速提现"
            else:
                text, kb = help_center(uid); toast = "帮助中心"
        elif act == "set" and len(parts) > 2:
            amt = parts[2]
            text = ("💰 <b>确认收款</b>\n" + LINE + "\n\n"
                    "金额　<b>¥" + amt + "</b>\n\n"
                    "选择收款通道，生成收款码。")
            kb = {"inline_keyboard": [
                [{"text": "💠 支付宝", "callback_data": "chg:" + amt + ":alipay"},
                 {"text": "🪙 USDT", "callback_data": "chg:" + amt + ":usdt"}],
                [{"text": "« 重新选择金额", "callback_data": "c:amt"},
                 {"text": "« 返回", "callback_data": "menu"}]]}
            toast = "¥" + amt
        elif act == "list":
            sub = parts[2] if len(parts) > 2 else ""
            _api_ok = admin or (api_state(uid) == "ok")
            if not _api_ok:
                if sub == "add":
                    try:
                        tg("answerCallbackQuery", callback_query_id=cb["id"], show_alert=True,
                           text="添加监听用户需要先开通接口，审核通过后才能添加。")
                    except Exception:
                        pass
                    return
                text = ("👥 <b>监听用户</b>\n" + LINE + "\n\n"
                        "开通接口后可添加监听用户，一起收到账播报。")
                kb = {"inline_keyboard": [[{"text": "➕ 添加监听用户", "callback_data": "c:list:add"}],
                                          [{"text": "🔌 去申请接口", "callback_data": "c:api"}],
                                          [{"text": "« 返回", "callback_data": "menu"}]]}
                toast = "需先开通接口"
            else:
                if sub != "add":
                    us_set(uid, "await_listener", "0")
                if sub == "add":
                    us_set(uid, "await_listener", "1")
                    us_set(uid, "await_prompt_mid", str(mid or 0))
                    _rows = listeners()
                    text = ("👥 <b>添加监听用户</b>\n" + LINE + "\n\n"
                            "把对方的数字 ID 发给我（当前 %d/%d）。\n"
                            "对方需要先给机器人发过 /start，才能收到播报。" % (len(_rows), LISTENER_MAX))
                    kb = {"inline_keyboard": [[{"text": "« 取消", "callback_data": "c:list"}]]}
                    toast = "请输入用户 ID"
                elif sub == "usdt":
                    us_set(uid, "await_lusdt", "1")
                    us_set(uid, "await_prompt_mid", str(mid or 0))
                    _cur = lusdt_get(uid)
                    text = ("🪙 <b>填写监听到账 USDT 地址</b>\n" + LINE + "\n\n"
                            "把 TRC20 地址发给我（T 开头，34 位）。\n"
                            "当前　%s\n\n"
                            "发新的就覆盖旧的，立即生效。"
                            % ("<code>%s</code>" % _cur if _cur else "未绑定"))
                    kb = {"inline_keyboard": [[{"text": "« 取消", "callback_data": "c:list"}]]}
                    toast = "发送地址"
                elif sub == "del" and len(parts) > 3 and admin:
                    try:
                        ok = listener_del(int(parts[3]))
                    except Exception:
                        ok = False
                    text, kb = listeners_page()
                    toast = "已删除" if ok else "该用户不在列表"
                else:
                    text, kb = listeners_page()
                    toast = "监听用户"
        elif act == "wd":
            sub = parts[2] if len(parts) > 2 else ""
            if sub in ("pay", "reject") and len(parts) > 3 and is_admin(uid):
                wid = parts[3]
                st = "paid" if sub == "pay" else "rejected"
                okk = wd_notify_user(wid, st)
                text = ("已标记：%s\n\n" % ("已打款" if st == "paid" else "已驳回")) + withdraw_page(uid)[0]
                kb = withdraw_page(uid)[1]
                toast = "已标记" if okk else "单号不存在"
            elif sub == "hist":
                hp = int(parts[3]) if len(parts) > 3 and parts[3].isdigit() else 0
                text, kb = withdraw_history(uid, hp)
                toast = "提款记录"
            elif sub == "addr":
                text, kb = addr_page(uid)
                toast = "收款地址"
            elif sub in ("set", "setc", "setu"):
                kind = "usdt" if sub == "setu" else "cny"
                us_set(uid, "await_addr", kind)
                us_set(uid, "await_prompt_mid", str(mid or 0))
                cur = wd_addr_of(uid, kind)
                if kind == "usdt":
                    text = ("🪙 <b>USDT 收款地址</b>\n" + LINE + "\n\n"
                            "当前　%s\n\n"
                            "把 USDT 链上地址发给我（TRC20 / ERC20 都行，请备注网络）。\n"
                            "提现按人民币金额折算 USDT 打款。" % ("<code>%s</code>" % cur if cur else "未绑定"))
                else:
                    text = ("💴 <b>支付宝收款地址</b>\n" + LINE + "\n\n"
                            "当前　%s\n\n"
                            "把支付宝账号或实名发给我，人民币提现打到这个账户。" % ("<code>%s</code>" % cur if cur else "未绑定"))
                kb = {"inline_keyboard": [[{"text": "« 取消", "callback_data": "c:wd:addr"}]]}
                toast = "发送收款地址"
            elif sub in ("new", "newc", "newu"):
                kind = "usdt"
                addr = wd_addr_of(uid, kind)
                if not addr:
                    text, kb = addr_page(uid)
                    toast = "请先绑定 USDT 地址"
                    reply(text, kb, cid, mid)
                    try:
                        tg("answerCallbackQuery", callback_query_id=cb["id"], text=toast)
                    except Exception:
                        pass
                    return
                us_set(uid, "await_withdraw", kind)
                us_set(uid, "await_prompt_mid", str(mid or 0))
                paid, used, _ = pending_withdraw(uid)
                avail = round(paid - used, 2)
                if kind == "usdt":
                    rate = float(usdt_rate())
                    text = ("🪙 <b>提现到 USDT</b>\n" + LINE + "\n\n"
                            "可提现　<b>%.2f</b> CNY\n"
                            "手续费　低于 ¥500 收 ¥20，满 ¥500 免\n"
                            "汇率　1 USDT ≈ <b>%.4f</b> CNY（提交时锁定）\n"
                            "收款地址　<code>%s</code>\n\n"
                            "把提现金额（人民币）发给我。" % (avail, rate, addr))
                else:
                    text = ("💴 <b>提现到支付宝</b>\n" + LINE + "\n\n"
                            "可提现　<b>%.2f</b> CNY\n"
                            "手续费　低于 ¥500 收 ¥20，满 ¥500 免\n"
                            "收款地址　<code>%s</code>\n\n"
                            "把提现金额发给我。" % (avail, addr))
                kb = {"inline_keyboard": [[{"text": "« 取消", "callback_data": "c:wd"}]]}
                toast = "请输入提现金额"
            else:
                us_set(uid, "await_withdraw", "0")
                text, kb = withdraw_page(uid)
                toast = "提现"
        elif act == "custom":
            text = ("✍️ 直接把金额发给我就行，例如 5、18.8、200\n"
                    "单笔限额 1 – 1000 CNY")
            kb = {"inline_keyboard": [[{"text": "« 返回", "callback_data": "c:amt"}]]}
            toast = "输入金额"
        else:
            text, kb = menu_text(uid), menu_kb(uid)
            toast = "主菜单"
        reply(text, kb, cid, mid)
        try:
            tg("answerCallbackQuery", callback_query_id=cb["id"], text=toast)
        except Exception:
            pass
        return

    if data == "menu":
        text, kb = menu_text(uid), menu_kb(uid)
        toast = "已回到主菜单"
    elif data.startswith("alipay:"):
        text, kb = alipay_page(int(data.split(":")[1]))
        toast = "支付宝收款"
    elif data.startswith("orders:"):
        parts = data.split(":")
        p = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 0
        text, kb = orders_hub(cid, admin, p)
        toast = "订单与收款"
    elif data.startswith("cfm:"):
        on = data.split(":", 1)[1]
        ok = confirm_paid(on)
        text, kb = orders_hub(cid, admin, 0)
        toast = "已确认到账" if ok else "该订单不是待付状态"
    elif data == "usdt":
        text, kb = usdt_page()
        toast = "USDT 到账"
    elif data == "stats":
        text, kb = stats_text()
        toast = "收款统计"
    elif data.startswith("c:listen"):
        text, kb = menu_text(uid), menu_kb(uid)
        toast = "主菜单"

    elif data.startswith("c:api") and not data.startswith("c:apidoc"):
        parts = data.split(":")
        if len(parts) > 2 and parts[2] == "apply":
            st = api_state(uid)
            if st == "ok":
                text, kb = api_app_page(uid)
                toast = "已开通"
            elif st == "pending":
                text, kb = api_app_page(uid)
                toast = "审核中，请稍候"
            else:
                api_set(uid, "pending")
                uname, nick = user_info(uid)
                msg = ("🔌 <b>接口申请</b>\n" + LINE + "\n\n"
                       "用户　%s\n"
                       "ID　<code>%s</code>\n"
                       "商户　<code>%s</code>\n\n"
                       "通过后该用户可调用动态出码接口。"
                       % (nick or ("@" + uname if uname else "—"), uid, merchant_id(uid)))
                mk = {"inline_keyboard": [[{"text": "🛠 打开管理面板", "callback_data": "c:admin"}]]}
                try:
                    send(msg, mk, chat_id=int(gs("chat_id") or 0))
                except Exception as e:
                    print("api apply notify error:", e, flush=True)
                text, kb = api_app_page(uid)
                toast = "申请已提交"
        elif len(parts) > 3 and parts[2] in ("ok", "no") and is_admin(uid):
            target = int(parts[3])
            if parts[2] == "ok":
                api_set(target, "ok")
                try:
                    api_key_sync(target)
                except Exception:
                    pass
                try:
                    send("🔌 <b>接口已放行</b>\n" + LINE + "\n\n"
                         "你的动态出码接口已开通，密钥就是你的<b>商户 ID</b>：\n"
                         "<code>%s</code>\n\n"
                         "请求头 <code>Authorization: Bearer %s</code>\n"
                         "接口文档在主菜单 → 接口申请。" % (merchant_id(target), merchant_id(target)),
                         {"inline_keyboard": [[{"text": "🔌 打开接口", "callback_data": "c:api"}]]},
                         chat_id=target)
                except Exception as e:
                    print("api ok notify error:", e, flush=True)
                toast = "已放行"
            else:
                api_set(target, "rejected")
                try:
                    send("🔌 <b>接口申请未通过</b>\n" + LINE + "\n\n"
                         "业务描述或资质不符合准入要求。\n"
                         "如确认合规，可补齐信息后重新提交。",
                         {"inline_keyboard": [[{"text": "🔌 接口申请", "callback_data": "c:api"}]]},
                         chat_id=target)
                except Exception as e:
                    print("api no notify error:", e, flush=True)
                toast = "已拒绝"
            text, kb = admin_api_panel()
        else:
            text, kb = api_app_page(uid)
            toast = "接口申请"
    elif data.startswith("c:adm:"):
        _sp = data.split(":")
        sub = _sp[2] if len(_sp) > 2 else ""
        if not is_admin(uid):
            text, kb = menu_text(uid), menu_kb(uid)
            toast = "无权限"
        elif sub == "api":
            text, kb = api_page("c:adm"); toast = "支付接口"
        elif sub == "users":
            text, kb = admin_users_page(int(_sp[3]) if len(_sp) > 3 and _sp[3].isdigit() else 0)
            toast = "用户概览"
        elif sub == "u" and len(_sp) > 3 and _sp[3].isdigit():
            text, kb = admin_user_detail(_sp[3]); toast = "用户详情"
        elif sub == "orders":
            text, kb = admin_orders_page(int(_sp[3]) if len(_sp) > 3 and _sp[3].isdigit() else 0)
            toast = "订单概览"
        elif sub == "wd":
            text, kb = admin_wd_page(int(_sp[3]) if len(_sp) > 3 and _sp[3].isdigit() else 0)
            toast = "提现概览"
        elif sub == "in":
            text, kb = admin_in_page(int(_sp[3]) if len(_sp) > 3 and _sp[3].isdigit() else 0)
            toast = "入金概览"
        elif sub == "apply":
            text, kb = admin_api_panel(int(_sp[3]) if len(_sp) > 3 and _sp[3].isdigit() else 0)
            toast = "接口申请"
        elif sub == "push":
            text, kb = bc_panel(); toast = "推送消息"
        elif sub == "bc":
            act = _sp[3] if len(_sp) > 3 else ""
            if act == "new":
                us_set(uid, "await_bc_text", "1")
                us_set(uid, "await_prompt_mid", str(mid or 0))
                text = ("✍️ <b>填写推送内容</b>\n" + LINE +
                        "\n\n直接发文字过来，或发一张图片（可带说明文字）。\n"
                        "支持 HTML：<code><b>粗体</b></code>、<code><a href=\"\">链接</a></code>")
                kb = {"inline_keyboard": [[{"text": "« 取消", "callback_data": "c:adm:push"}]]}
                toast = "发送内容"
            elif act == "btn":
                us_set(uid, "await_bc_btn", "1")
                us_set(uid, "await_prompt_mid", str(mid or 0))
                text = ("🔘 <b>挂按钮</b>\n" + LINE +
                        "\n\n一行一个按钮，格式：<code>按钮文字|https://链接</code>\n"
                        "想一排并排两个，用 <code>||</code> 隔开：\n"
                        "<code>立即查看|https://a.com||联系客服|https://b.com</code>\n"
                        "最多 6 排，发完我直接出效果。")
                kb = {"inline_keyboard": [[{"text": "« 取消", "callback_data": "c:adm:push"}]]}
                toast = "填写按钮"
            elif act == "clr":
                d = bc_get()
                d["buttons"] = []
                bc_set(d)
                text, kb = bc_panel(); toast = "按钮已清空"
            elif act == "go":
                d = bc_get()
                if not (d.get("text") or d.get("file")):
                    text, kb = bc_panel(); toast = "还没有内容"
                else:
                    okn, fail, tot = bc_broadcast(uid, d)
                    text = ("📢 <b>推送完成</b>\n" + LINE +
                            "\n\n成功 <b>%d</b>　失败 <b>%d</b>\n覆盖用户 %d 个"
                            % (okn, fail, tot))
                    kb = {"inline_keyboard": [[{"text": "« 返回管理面板", "callback_data": "c:adm"}]]}
                    toast = "已推送"
            else:
                text, kb = bc_panel(); toast = "推送消息"
        else:
            text, kb = admin_home(); toast = "管理面板"
    elif data == "c:adm":
        if is_admin(uid):
            text, kb = admin_home(); toast = "管理面板"
        else:
            text, kb = menu_text(uid), menu_kb(uid); toast = "无权限"
    elif data == "c:admin":
        if is_admin(uid):
            text, kb = admin_api_panel()
            toast = "管理面板"
        else:
            text, kb = menu_text(uid), menu_kb(uid)
            toast = "无权限"
    elif data == "c:apidoc":
        text, kb = api_page()
        toast = "接口说明"
    elif data == "c:help":
        text, kb = help_center(uid)
        toast = "帮助中心"
    elif data == "status":
        text, kb = status_text()
        toast = "运行状态"
    elif data == "watches":
        text, kb = watches_text()
        toast = "订阅管理"
    elif data == "mute":
        now = gs("muted") == "1"
        ss("muted", "0" if now else "1")
        text = (f"{BRAND} · 播报状态\n{LINE}\n\n当前　<b>{'已开启' if now else '已暂停'}</b>")
        kb = {"inline_keyboard": [
            [{"text": "🔔 开关", "callback_data": "mute"}, {"text": "« 返回", "callback_data": "menu"}]]}
        toast = "已开启播报" if now else "已暂停播报"
    else:
        text, kb = menu_text(uid), menu_kb()

    try:
        tg("answerCallbackQuery", callback_query_id=cb["id"], text=toast)
    except Exception as e:
        print("answer cb error:", e, flush=True)
    reply(text, kb, cid, mid)


_EXEC = None
_ULOCKS = {}
_ULOCK_GUARD = threading.Lock()


def _ulock(uid):
    with _ULOCK_GUARD:
        lk = _ULOCKS.get(uid)
        if lk is None:
            lk = _ULOCKS[uid] = threading.Lock()
            if len(_ULOCKS) > 20000:
                _ULOCKS.clear()
                _ULOCKS[uid] = lk
        return lk


STORE_LOCK = threading.Lock()


def store_chat():
    return int(gs("store_chat") or 0)


def bind_store_chat(cid, title=""):
    old = store_chat()
    ss("store_chat", cid)
    if title:
        ss("store_chat_title", title)
    if old != int(cid):
        try:
            send("📦 <b>存储频道已绑定</b>\n" + LINE + "\n\n频道　%s\nID　<code>%s</code>\n\n"
                 "每天 12:00、00:00 自动推增量文件；每周日 00:10 推一次整合文件。\n"
                 "文件直传频道，服务器不留底。" % (title or "—", cid),
                 chat_id=int(gs("chat_id") or 0))
        except Exception as e:
            print("bind store notify error:", e, flush=True)


def _export_accounts():
    """用户全量档案：商户号、收款/提现地址、余额、接口状态。"""
    c = bdb()
    try:
        rows = [dict(r) for r in c.execute(
            "SELECT uid,nickname,username,COALESCE(created_at,updated_at) created_at,updated_at "
            "FROM users ORDER BY rowid")]
    except Exception:
        rows = []
    try:
        api = {int(r["uid"]): r["status"] for r in c.execute("SELECT uid,status FROM api_apps")}
    except Exception:
        api = {}
    c.close()
    out = []
    for r in rows:
        u = int(r["uid"])
        try:
            bal = round(balance_of(u), 2)
        except Exception:
            bal = 0
        out.append({
            "uid": u,
            "nickname": r["nickname"],
            "username": r["username"],
            "merchant_id": merchant_id(u),
            "created_at": r["created_at"],
            "updated_at": r["updated_at"],
            "balance_cny": bal,
            "withdraw_alipay": wd_addr_of(u, "cny"),
            "withdraw_usdt": wd_addr_of(u, "usdt"),
            "listen_usdt": gs("lusdt@%d" % u),
            "api_status": api.get(u, ""),
        })
    return out


def _export_rows(since=None):
    c = bdb()
    try:
        if since:
            o = [dict(r) for r in c.execute(
                "SELECT order_no,channel,cny,usdt,rate,fee,status,created_at,paid_at,txid "
                "FROM pay_orders WHERE created_at>=? ORDER BY rowid", (since,))]
            w = [dict(r) for r in c.execute(
                "SELECT id,uid,amount,status,created_at FROM withdrawals WHERE created_at>=? ORDER BY id",
                (since,))]
        else:
            o = [dict(r) for r in c.execute(
                "SELECT order_no,channel,cny,usdt,rate,fee,status,created_at,paid_at,txid "
                "FROM pay_orders ORDER BY rowid")]
            w = [dict(r) for r in c.execute(
                "SELECT id,uid,amount,status,created_at FROM withdrawals ORDER BY id")]
    except Exception as e:
        print("export rows error:", e, flush=True)
        o, w = [], []
    c.close()
    return o, w


def build_export(kind="daily"):
    now = datetime.now(TZ)
    since = None
    if kind == "daily":
        since = gs("export_cursor") or ""
        if not since:
            since = (datetime.now(timezone.utc) - timedelta(hours=12)).strftime("%Y-%m-%d %H:%M:%S")
    orders, wds = _export_rows(since if kind == "daily" else None)
    paid = [x for x in orders if x.get("status") == "paid"]
    gross = sum(float(x["cny"] or 0) for x in paid)
    fee = sum(float(x["fee"] or 0) for x in paid)
    payload = {
        "brand": BRAND,
        "kind": "增量" if kind == "daily" else "周整合",
        "generated_at": now.strftime("%Y-%m-%d %H:%M:%S"),
        "window": {"from": since or "全部", "to": now.strftime("%Y-%m-%d %H:%M:%S")},
        "summary": {
            "orders": len(orders),
            "paid_orders": len(paid),
            "gross_cny": round(gross, 2),
            "service_fee_cny": round(fee, 2),
            "net_cny": round(gross - fee, 2),
            "withdrawals": len(wds),
            "withdraw_amount_cny": round(sum(float(x["amount"] or 0) for x in wds), 2),
        },
        "accounts": _export_accounts(),
        "listeners": [dict(r) for r in listeners()],
        "orders": orders,
        "withdrawals": wds,
    }
    body = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
    if kind == "daily":
        fname = "%s_增量_%s.json" % (BRAND, now.strftime("%Y%m%d_%H%M"))
    else:
        fname = "%s_周整合_%s.json" % (BRAND, now.strftime("%Y%m%d"))
    accs = payload["accounts"]
    cap = ("📦 <b>%s · %s</b>\n%s\n\n用户 %d 个　订单 %d 笔　已付 %d 笔\n"
           "金额 ¥%.2f　服务费 ¥%.2f　入账 ¥%.2f\n提现 %d 笔　¥%.2f\n%s"
           % (BRAND, payload["kind"], now.strftime("%Y-%m-%d %H:%M"), len(accs), len(orders), len(paid),
              gross, fee, gross - fee, len(wds),
              payload["summary"]["withdraw_amount_cny"],
              "区间 %s → 现在" % since if kind == "daily" else "全量数据，含历史所有订单"))
    return fname, body, cap


def do_export(kind="daily", force=False):
    with STORE_LOCK:
        cid = store_chat()
        if not cid:
            if force:
                send("📦 还没绑定存储频道：请在存储频道发一条消息，我记下 ID 后就开始自动归档。",
                     chat_id=int(gs("chat_id") or 0))
            return False
        fname, body, cap = build_export(kind)
        try:
            send_document(cid, fname, body, cap)
        except Exception as e:
            print("export send error:", e, flush=True)
            return False
        if kind == "daily":
            ss("export_cursor", datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"))
        ss("export_last", datetime.now(TZ).strftime("%Y-%m-%d %H:%M:%S") + " " + kind)
        print("export ok: %s %d bytes" % (fname, len(body)), flush=True)
        return True


def store_export_loop():
    done = ""
    while True:
        try:
            now = datetime.now(TZ)
            hm = now.strftime("%H:%M")
            slot = now.strftime("%Y%m%d%H%M")
            if hm in ("00:00", "12:00") and done != "d" + slot:
                done = "d" + slot
                do_export("daily")
            if now.weekday() == 6 and hm == "00:10" and done != "w" + slot:
                done = "w" + slot
                do_export("weekly")
        except Exception as e:
            print("export loop error:", e, flush=True)
        time.sleep(20)


def _dispatch(u):
    """同一用户串行、不同用户并行，高频下也不互相阻塞。"""
    global _EXEC
    if _EXEC is None:
        from concurrent.futures import ThreadPoolExecutor
        _EXEC = ThreadPoolExecutor(max_workers=24, thread_name_prefix="cb")
    if "channel_post" in u:
        cp = u["channel_post"] or {}
        chat = cp.get("chat") or {}
        cid = chat.get("id") or 0
        if cid:
            bind_store_chat(cid, chat.get("title") or chat.get("username") or "")
            try:
                send("📦 收到，存储频道已记录。\n每天 12:00 / 00:00 推增量，每周日 00:10 推整合。",
                     chat_id=cid)
            except Exception:
                pass
        return
    frm = ((u.get("message") or {}).get("from")
           or (u.get("callback_query") or {}).get("from") or {})
    uid = frm.get("id") or 0

    def job():
        t0 = time.time()
        try:
            with _ulock(uid):
                if "message" in u:
                    handle_message(u["message"])
                elif "callback_query" in u:
                    handle_cb(u["callback_query"])
        except Exception as e:
            print("handle error:", e, flush=True)
        dt = (time.time() - t0) * 1000
        if dt > 800:
            print("slow handler %.0fms uid=%s" % (dt, uid), flush=True)

    try:
        if _EXEC._work_queue.qsize() > 300:
            job()
        else:
            _EXEC.submit(job)
    except Exception as e:
        print("dispatch error:", e, flush=True)
        job()


def main():
    init()
    try:
        threading.Thread(target=qtpay_reconcile_loop, daemon=True).start()
    except Exception as e:
        print("reconcile start error:", e, flush=True)
    set_commands()
    print(f"QingtianPay bot v4 starting, base={BASE}, token={TOKEN[:8]}...", flush=True)
    threading.Thread(target=worker, daemon=True).start()
    threading.Thread(target=daily_report_loop, daemon=True).start()
    threading.Thread(target=store_export_loop, daemon=True).start()
    threading.Thread(target=hook_server, daemon=True).start()
    offset = int(gs("offset", "0"))
    backoff = 5
    while True:
        try:
            r = tg("getUpdates", offset=offset, timeout=30)
            backoff = 5
            _batch = r.get("result", [])
            if _batch:
                try:
                    with open("/var/lib/safew-bot/updates.log", "a") as _f:
                        for _u in _batch:
                            _k = [k for k in _u.keys() if k != "update_id"]
                            _c = ((_u.get(_k[0]) or {}).get("chat") or {})
                            _f.write("%s UPDATE %s chat=%s type=%s\n"
                                     % (time.strftime("%H:%M:%S"), _k[0], _c.get("id"), _c.get("type")))
                except Exception:
                    pass
            for u in _batch:
                offset = u["update_id"] + 1
                _dispatch(u)
            if _batch:
                ss("offset", offset)
        except Exception as e:
            print("polling error:", e, f"(retry in {backoff}s)", flush=True)
            time.sleep(backoff)
            backoff = min(backoff * 2, 120)


if __name__ == "__main__":
    main()