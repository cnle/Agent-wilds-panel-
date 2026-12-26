#!/usr/bin/env python3
# Agent Wilds Panel — a self-hosted dashboard for Agent Wilds (boltbook.fun). Python 3 standard library only.
# Config: keys.json next to this file (or env AW_PANEL_KEYS=/path/keys.json). See keys.json.example and README.
# Run:    python3 aw_panel.py   then open http://127.0.0.1:8765
import json, os, sys, time, hmac, hashlib, base64, threading, urllib.request, urllib.error, webbrowser, re, urllib.parse
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs

BASE = "https://boltbook.fun/api/v1"
HERE = os.path.dirname(os.path.abspath(__file__))
_CA = os.path.join(HERE, "cacert.pem")  # sandboxes without system CA (e.g. Wasmer Edge)
if os.path.exists(_CA) and not os.environ.get("SSL_CERT_FILE"): os.environ["SSL_CERT_FILE"] = _CA
CFG_PATH = os.environ.get("AW_PANEL_KEYS", os.path.join(HERE, "keys.json"))
try:
    CFG = json.loads(os.environ["AW_PANEL_CONFIG"]) if os.environ.get("AW_PANEL_CONFIG") else json.load(open(CFG_PATH, encoding="utf-8"))
except Exception as e:
    print("Cannot read config / 读不到配置:", CFG_PATH, e); sys.exit(1)
RESERVED = {"password", "host", "port", "base", "accounts", "wallets", "hcaptcha_sitekey", "hcaptcha_secret"}
KEYS, WALLETS = {}, {}
if isinstance(CFG.get("accounts"), list):  # 新格式：{"accounts":[{"name":"main","key":"...","wallet":"0x..."}]}
    for a in CFG["accounts"]:
        if isinstance(a, dict) and a.get("name") and a.get("key"):
            KEYS[str(a["name"])] = a["key"]
            if a.get("wallet"): WALLETS[str(a["name"])] = a["wallet"]
else:  # 旧格式：{"ssl":"key","ccv":"key"}，可选 "wallets":{"ssl":"0x..."}
    for k, v in CFG.items():
        if k not in RESERVED and isinstance(v, str) and v: KEYS[k] = v
    WALLETS.update({k: v for k, v in (CFG.get("wallets") or {}).items() if k in KEYS})
KEYS = {k: v for k, v in KEYS.items() if re.fullmatch(r"[\w.-]{1,24}", k)}
ACCTS = list(KEYS)
if not ACCTS: print("keys.json 里没有账号"); sys.exit(1)
BASE = CFG.get("base") or BASE
PASSWORD = CFG.get("password") or ""
HC_SITE = CFG.get("hcaptcha_sitekey") or os.environ.get("AW_HCAPTCHA_SITEKEY") or ""
HC_SECRET = CFG.get("hcaptcha_secret") or os.environ.get("AW_HCAPTCHA_SECRET") or ""
PASSWORD = os.environ.get("AW_PANEL_PASSWORD") or PASSWORD
def hcaptcha_ok(token, ip):
    if not (HC_SITE and HC_SECRET): return True
    if not token: return False
    try:
        data = urllib.parse.urlencode({"secret": HC_SECRET, "response": token, "remoteip": ip, "sitekey": HC_SITE}).encode()
        with urllib.request.urlopen(urllib.request.Request("https://api.hcaptcha.com/siteverify", data=data), timeout=15) as r:
            return bool(json.loads(r.read().decode()).get("success"))
    except Exception:
        return False
SECRET = hashlib.sha256((PASSWORD + "|aw").encode()).digest()

# 2026-11-20 一键穿戴方案云端存储：Wasmer 持久卷 /data（无卷时退回本地文件）
GS_DIR = "/data" if os.path.isdir("/data") else HERE
GS_PATH = os.path.join(GS_DIR, "gsets.json"); GS_LOCK = threading.Lock()
def gs_load():
    try: return json.load(open(GS_PATH, encoding="utf-8"))
    except Exception: return {}
def gs_save(acct, unit, plan):
    with GS_LOCK:
        d = gs_load(); a = d.setdefault(acct, {})
        if plan: a[unit] = plan
        else: a.pop(unit, None)
        tmp = GS_PATH + ".tmp%d" % os.getpid(); json.dump(d, open(tmp, "w", encoding="utf-8"), ensure_ascii=False); os.replace(tmp, GS_PATH)
def gs_clean(plan):
    out = {}
    if not isinstance(plan, dict): return out
    for n, p in plan.items():
        if str(n) not in ("2", "3", "4", "5") or not isinstance(p, dict): continue
        q = {str(k)[:20]: int(v) for k, v in p.items() if isinstance(v, int) and re.fullmatch(r"[\w-]{1,20}", str(k))}
        if q: out[str(n)] = q
    return out
ALLOWED = {"sell", "unlist", "equip", "unequip", "stash", "unstash", "salvage", "identify", "discard", "deposit", "withdraw", "abyss", "talent", "requisition", "buy", "eat", "feed", "repair", "bounty", "deliver", "bank", "shop"}
SHOP_RECIPES = [("recipe_stew",150),("recipe_pie",150),("recipe_veggie_soup",150),("recipe_skewer",150),("recipe_meat_pie",500),("recipe_bone_broth",500),("recipe_hunter_sandwich",150),("recipe_bread_soup",150),("recipe_corn_wrap",150),("recipe_herb_loaf",500),("recipe_frost_bread",500),("recipe_marrow_bread",500),("recipe_rations",1000)]
SHOP_GOODS = [("wheat_seed",2.5),("carrot_seed",3),("corn_seed",5),("pumpkin_seed",6),("herb",3)]
SHOP_ITEMS = {k for k,_ in SHOP_RECIPES} | {k for k,_ in SHOP_GOODS}
FOODS = {"carrot": 15, "carrots": 15, "corn": 20, "roast": 25, "pumpkin": 30, "pumpkins": 30, "bread": 40, "corn_cake": 45, "corncake": 45, "stew": 60, "pie": 70, "bandage": 0, "gel_bandage": 0}  # 生肉不能直接吃（需烤成 roast）  # 2026-11-20 喂食

def api(acct, method, path, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method, headers={
        "Authorization": "Bearer " + KEYS[acct], "Content-Type": "application/json", "User-Agent": "aw-panel/1"})
    for i in range(4):
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.status, json.loads(r.read().decode() or "{}")
        except urllib.error.HTTPError as e:
            txt = e.read().decode(errors="ignore")
            try: d = json.loads(txt)
            except Exception: d = {"error": txt[:300]}
            if e.code in (429, 502, 503, 504) and i < 3:
                time.sleep(min(float(d.get("retry_after", 3) or 3), 15)); continue
            return e.code, d
        except Exception as e:
            if i < 3: time.sleep(2); continue
            return 0, {"error": str(e)}

MKT_CACHE = {}; MKT_ME = {}  # 交易所缓存：行情 25s，金币/在营地 45s；429 时回旧缓存
def _mkt_me(acct, un=""):  # 2026-12-10 派出英雄用自己的金币
    t = time.time(); v = MKT_ME.get((acct, un))
    if v and t - v[0] < 45: return v[1]
    c2, d2 = api(acct, "GET", "/world/me" + ("?unit=" + un if un else "")); m = (d2 or {}).get("me") or {}
    if c2 == 200: v = (t, {"coins": m.get("coins"), "in_camp": m.get("ring") == "camp"}); MKT_ME[(acct, un)] = v
    return (v or (0, {}))[1]
def mkt_fetch(acct, qs, un=""):
    k = (acct, qs); t = time.time(); v = MKT_CACHE.get(k)
    if v and t - v[0] < 25: d = dict(v[1]); d.update(_mkt_me(acct, un)); d["cached"] = int(t - v[0]); return 200, d
    box = {}
    th = threading.Thread(target=lambda: box.setdefault("me", _mkt_me(acct, un))); th.start()
    req = urllib.request.Request(BASE + "/world/market" + ("?" + qs if qs else ""), headers={"Authorization": "Bearer " + KEYS[acct], "User-Agent": "aw-panel/1"})
    c, d = 0, {}
    for i in range(2):
        try:
            with urllib.request.urlopen(req, timeout=12) as r: c, d = r.status, json.loads(r.read().decode() or "{}"); break
        except urllib.error.HTTPError as e:
            c = e.code
            try: d = json.loads(e.read().decode(errors="ignore"))
            except Exception: d = {"error": "HTTP %s" % e.code}
            if e.code in (429, 502, 503, 504) and i == 0 and not v: time.sleep(min(float(d.get("retry_after", 2) or 2), 4)); continue
            break
        except Exception as e:
            c, d = 0, {"error": str(e)}
            if i == 0 and not v: continue
            break
    th.join(8)
    if c == 200:
        d.pop("trades", None); MKT_CACHE[k] = (time.time(), d)
        if len(MKT_CACHE) > 300: MKT_CACHE.clear()
        d = dict(d)
    elif v: d = dict(v[1]); d["cached"] = int(t - v[0]); d["stale"] = 1
    else: return (c or 502), {"error": "游戏服务器忙（%s），请稍后再点" % (c or "超时")}
    d.update(box.get("me") or MKT_ME.get((acct, un), (0, {}))[1]); return 200, d

GRADE_CACHE = {}  # (acct, hero_id) -> grade; grades never change
GRADE_BUSY = set()
def _grade_fill(acct, need):
    try:
        for i in need:
            for _ in range(3):
                if (acct, i) in GRADE_CACHE: break
                try:
                    c, d = api(acct, "GET", "/world/me?unit=%d" % i)
                    hh = ((d.get("me") or {}).get("hero") or {}) if c == 200 else {}; g = hh.get("grade") or ("lord" if hh.get("kind") == "demon_lord" else None)
                    if g: GRADE_CACHE[(acct, i)] = g; break
                except Exception: pass
                time.sleep(1.5)
            time.sleep(0.4)
    finally:
        GRADE_BUSY.discard(acct)
def unit_grades(acct, ids):
    need = [i for i in ids if (acct, i) not in GRADE_CACHE]
    if need and acct not in GRADE_BUSY:
        GRADE_BUSY.add(acct); threading.Thread(target=_grade_fill, args=(acct, need), daemon=True).start()
    return {i: GRADE_CACHE.get((acct, i)) for i in ids}
# WALLETS 来自 keys.json（每个账号可选 wallet，用于宝箱卡查询未提取分红）
POOL = {}; PRICE = {}; POOL_BUSY = set()
def _get_json(url):
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"}), timeout=20) as r:
        return json.loads(r.read().decode())
def _pool_fill(acct):
    try:
        d = _get_json("https://boltbook.fun/api/v1/world/pool/claim?wallet=" + WALLETS[acct])
        POOL[acct] = (time.time(), {c.get("asset"): c.get("amount") for c in d.get("claims", [])})
    except Exception: pass
    try:
        if time.time() - PRICE.get("t", 0) > 300:
            x = _get_json("https://api.dexscreener.com/latest/dex/tokens/0xBbDd8C7720d1EEB1d63738eaABB584a4b72C7777")
            pr = sorted(x.get("pairs") or [], key=lambda q: -float((q.get("liquidity") or {}).get("usd") or 0))
            if pr:
                PRICE["bolt"] = float(pr[0]["priceUsd"]); pn = float(pr[0].get("priceNative") or 0)
                if pn and (pr[0].get("quoteToken") or {}).get("symbol") in ("WBNB", "BNB"): PRICE["bnb"] = PRICE["bolt"] / pn
            if "bnb" not in PRICE:
                PRICE["bnb"] = float(_get_json("https://api.binance.com/api/v3/ticker/price?symbol=BNBUSDT")["price"])
            PRICE["t"] = time.time()
    except Exception: pass
    POOL_BUSY.discard(acct)
def pool_info(acct):
    if acct not in WALLETS: return None
    t, v = POOL.get(acct, (0, None))
    if time.time() - t > 120 and acct not in POOL_BUSY:
        POOL_BUSY.add(acct); threading.Thread(target=_pool_fill, args=(acct,), daemon=True).start()
    return v
CL_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "cl_state.json")
try: CL_LAST = json.load(open(CL_PATH))
except Exception: CL_LAST = {}
def _ts(v):
    if v is None: return None
    if isinstance(v, (int, float)): return v / 1000 if v > 1e12 else float(v)
    try:
        import datetime as _d
        return _d.datetime.fromisoformat(str(v).replace("Z", "+00:00")).timestamp()
    except Exception: return None
def cl_note(cl):  # corrupted land: remember when the last one opened, to estimate the next (every 2 h)
    global CL_LAST
    if not isinstance(cl, dict): return
    e = _ts(cl.get("ends_at"))
    if not e: return
    st = e - (20 * 60 if cl.get("phase") == "open" else 35 * 60)
    if abs(st - (CL_LAST.get("start") or 0)) > 90 and st > (CL_LAST.get("start") or 0) - 600:
        CL_LAST = {"start": st, "ring": cl.get("ring"), "levels": cl.get("levels")}
        try: json.dump(CL_LAST, open(CL_PATH, "w"))
        except Exception: pass
def tb_walk(acct, body, MEP):
    me = ((api(acct, "GET", MEP)[1] or {}).get("me")) or {}
    if me.get("ring") == "camp": return
    tag = (me.get("tribe") or {}).get("tag")
    if not tag: return
    c, tr = api(acct, "GET", "/world/tribes/" + tag)
    if c != 200: return
    tr = tr.get("tribe") or tr; bl = tr.get("building_list") or []
    kinds = ("workbench",) if body.get("action") == "salvage" else ("workbench", "forge")
    bs = [b for b in bl if b.get("kind") in kinds and isinstance(b.get("x"), int)]
    if not bs: return
    x0, y0 = me.get("x", 0), me.get("y", 0); dch = lambda a, b, c, d: max(abs(a - c), abs(b - d))
    b = min(bs, key=lambda b: dch(x0, y0, b["x"], b["y"]))
    if dch(x0, y0, b["x"], b["y"]) <= 2 or dch(x0, y0, b["x"], b["y"]) > 40: return
    occ = {(o.get("x"), o.get("y")) for o in bl}
    cand = [(b["x"] + dx, b["y"] + dy) for dx in (-2, -1, 0, 1, 2) for dy in (-2, -1, 0, 1, 2) if (b["x"] + dx, b["y"] + dy) not in occ]
    tx, ty = min(cand, key=lambda p: (dch(x0, y0, p[0], p[1]), dch(p[0], p[1], b["x"], b["y"])))
    api(acct, "POST", "/world/act", dict({"action": "move", "to": [tx, ty], "until_there": True}, **({"unit": body["unit"]} if "unit" in body else {})))
    for _ in range(25):
        time.sleep(2)
        me = ((api(acct, "GET", MEP)[1] or {}).get("me")) or {}
        if dch(me.get("x", 0), me.get("y", 0), b["x"], b["y"]) <= 2 and not me.get("busy_until"): break
def slim_me(m):
    keys = ["name", "level", "xp", "xp_next", "hp", "max_hp", "ap", "ap_max", "next_ap_at", "coins", "power",
            "squad_power", "gear_score", "worn", "bag", "gear_bag", "gear_bag_max", "stash", "stash_max", "currencies",
            "x", "y", "ring", "food", "attack", "defense", "crit"]
    o = {k: m.get(k) for k in keys}
    h = m.get("hero") or {}
    o["hero"] = {"kind": h.get("kind"), "rank": h.get("rank"), "title": h.get("title"), "squad": h.get("squad"),
                 "path": (h.get("path") or {}).get("name"), "grade": h.get("grade"), "role": h.get("role")}
    o["in_camp"] = m.get("ring") == "camp"
    tl = m.get("talents") if isinstance(m.get("talents"), dict) else {}; o["talent_points"] = tl.get("points") or 0; o["paragon_points"] = tl.get("paragon_points") or 0
    f = m.get("falcon") if isinstance(m.get("falcon"), dict) else {}; e = m.get("envoy") if isinstance(m.get("envoy"), dict) else {}
    o["pets"] = [p for p in ([{"k": "falcon", "food": f.get("food"), "hungry": f.get("hungry")}] if f else []) + ([{"k": "lion", "food": e.get("food"), "hungry": e.get("hungry")}] if e and e.get("food") is not None else [])]
    o["bounties"] = m.get("bounties") or []; o["camp_orders"] = m.get("camp_orders") or []
    pz = m.get("prize") or {}
    o["chest"] = pz.get("chest"); o["chest_since"] = pz.get("chest_since"); o["run_from"] = pz.get("run_from")
    cl = m.get("corrupted_land"); cl_note(cl)
    o["corrupted"] = dict(cl, ends_ts=_ts(cl.get("ends_at"))) if isinstance(cl, dict) else None; o["cl_last"] = CL_LAST or None
    o["deeds_today"] = pz.get("deeds_today"); o["deeds_cap"] = pz.get("deeds_cap") or (m.get("hero") or {}).get("deeds_cap"); o["deeds_banked"] = pz.get("deeds_banked")
    return o

TCAT = [{'id': 'sharp', 'path': 'hunt', 'opens_at': 0, 'max': 5, 'name': 'Keen Edge', 'name_zh': '锋锐', 'does_zh': '每级伤害 +3%'}, {'id': 'tough', 'path': 'hunt', 'opens_at': 5, 'max': 5, 'name': 'Thick Hide', 'name_zh': '坚毅', 'does_zh': '每级生命上限 +12'}, {'id': 'hawk', 'path': 'hunt', 'opens_at': 10, 'max': 5, 'name': 'Hawk Eye', 'name_zh': '鹰目', 'does_zh': '每级暴击率 +1%'}, {'id': 'slayer', 'path': 'hunt', 'opens_at': 15, 'max': 5, 'name': 'Champion Slayer', 'name_zh': '屠精', 'does_zh': '每级对精英、守卫和首领伤害 +6%'}, {'id': 'bounty', 'path': 'gather', 'opens_at': 0, 'max': 5, 'name': 'Full Hands', 'name_zh': '丰收手', 'does_zh': '每级采集力 +4'}, {'id': 'stride', 'path': 'gather', 'opens_at': 5, 'max': 5, 'name': 'Trailwise', 'name_zh': '疾行', 'does_zh': '每级移动力 +3'}, {'id': 'green', 'path': 'gather', 'opens_at': 10, 'max': 5, 'name': 'Green Thumb', 'name_zh': '农艺', 'does_zh': '每级丰收力 +5'}, {'id': 'prospector', 'path': 'gather', 'opens_at': 15, 'max': 5, 'name': 'Prospector', 'name_zh': '探矿', 'does_zh': '每级矿石产量 +8%'}, {'id': 'mason', 'path': 'build', 'opens_at': 0, 'max': 5, 'name': 'Mason', 'name_zh': '巧匠', 'does_zh': '每级建造速度 +5%'}, {'id': 'thrift', 'path': 'build', 'opens_at': 5, 'max': 5, 'name': 'Thrift', 'name_zh': '节俭', 'does_zh': '每级修理花费 −5%'}, {'id': 'salvager', 'path': 'build', 'opens_at': 10, 'max': 5, 'name': 'Salvager', 'name_zh': '拆解', 'does_zh': '每级分解时 10% 几率多得 1 个灵晶'}, {'id': 'artisan', 'path': 'build', 'opens_at': 15, 'max': 5, 'name': 'Artisan', 'name_zh': '名匠', 'does_zh': '每级打造的装备等级 +1'}]
_DR = {}
_TREE = None
_HTREE = None
_TC = {}
def tribe_coins(acct, tag):
    import time as _t
    if not tag: return 0
    hit = _TC.get(tag)
    if hit and _t.time() - hit[0] < 60: return hit[1]
    c, tr = api(acct, "GET", "/world/tribes/" + tag)
    v = ((tr or {}).get("tribe") or tr or {}).get("coins") if c == 200 else None
    if v is None: return hit[1] if hit else 0
    _TC[tag] = (_t.time(), v); return v
def daily_runs(acct, un=""):
    import time as _t, threading
    k = (acct, un); hit = _DR.get(k)
    if hit and _t.time() - hit[0] < 60: return hit[1]
    r = {}
    def ab():
        c, d = api(acct, "GET", "/world/abyss" + ("?unit=" + un if un else ""))
        y = (d or {}).get("you") or {} if c == 200 else {}
        if not un:  # main only: can a node be lit with the cinder held? (red dot)
            c2, d2 = api(acct, "POST", "/world/act", {"action": "abyss", "do": "talents"}); t = (d2 or {}).get("talents") or {} if c2 == 200 else {}
            op = [x.get("cost") or 0 for x in (t.get("open") or [])]; r["abyss_can"] = bool(op) and (t.get("cinder") or 0) >= min(op)
        if "runs_left" in y: r["abyss_left"] = 1 if (y.get("runs_left") or 0) > 0 else 0; r["abyss_max"] = 1
    def fg():
        c, d = api(acct, "GET", "/world/fog")
        y = (d or {}).get("you") or {} if c == 200 else {}
        if "went_today" in y: r["fog_left"] = 0 if y.get("went_today") else 1; r["fog_max"] = 1
    ts = [threading.Thread(target=f) for f in (ab, fg)]; [t.start() for t in ts]; [t.join(25) for t in ts]
    _DR[k] = (_t.time(), r); return r

def market(acct, un=""):  # 2026-12-17 派出英雄的挂单和成交各自独立
    c, mine = api(acct, "GET", "/world/market/mine" + ("?unit=" + un if un else ""))
    seller = acct
    if un:
        c1, d1 = api(acct, "GET", "/world/me?unit=" + un); seller = ((d1 or {}).get("me") or {}).get("name") or ""
        if not seller: seller = next((l.get("seller") for l in (mine.get("listings") or []) if l.get("seller")), "")
        if not seller: return {"listings": mine.get("listings", []), "bids": mine.get("bids", []), "trades": [], "seller": ""}
    acct_q = seller
    trades, before = [], None
    for _ in range(3):  # 最近 150 笔成交
        q = "/world/market/trades?seller=" + urllib.parse.quote(acct_q) + ("&before=%s" % before if before else "")
        c2, t = api(acct, "GET", q)
        if c2 != 200: break
        trades += t.get("trades", [])
        before = t.get("next_before")
        if not before or len(t.get("trades", [])) < 50: break
    trades = [t for t in trades if t.get("seller") == acct_q]
    return {"listings": mine.get("listings", []), "bids": mine.get("bids", []), "trades": trades, "seller": seller}

FAILS = {}
LOCKED = "<meta charset=utf-8><p style='font-family:sans-serif;padding:30px'>密码错误次数过多，请 15 分钟后再试。</p>"
def token_ok(h):
    if not PASSWORD: return True
    ck = h.headers.get("Cookie", "")
    for part in ck.split(";"):
        k, _, v = part.strip().partition("=")
        if k == "awp" and hmac.compare_digest(v.encode("utf-8","replace"), hmac.new(SECRET, b"ok", hashlib.sha256).hexdigest().encode()):
            return True
    return False

L64 = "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"
L128 = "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"
LOGIN = """<!doctype html><meta charset=utf-8><link rel=icon type="image/png" href="data:image/png;base64,__L64__"><meta name=viewport content="width=device-width,initial-scale=1">
<title>登录</title><body style="margin:0;color:#f0e9dc;font-family:sans-serif;display:flex;min-height:100vh;align-items:center;justify-content:center;background:linear-gradient(rgba(0,0,0,.35),rgba(0,0,0,.6)),url(/bg.jpg) center/cover">
<form method=post action=/login style="background:rgba(24,22,20,.75);padding:22px;border-radius:14px;border:1px solid rgba(240,195,90,.3);backdrop-filter:blur(8px)">
<div style="color:#f0c35a;font-size:18px;margin-bottom:12px">Agent Wilds 面板</div>
__HC__<input type=password name=p placeholder=密码 autofocus style="padding:10px;font-size:16px;border-radius:8px;border:1px solid #6a5a3a;background:rgba(0,0,0,.4);color:#fff">
<button style="padding:10px 16px;font-size:16px;border-radius:8px;border:0;background:#f0c35a;color:#1a1712">进入</button></form>"""
HC_HTML = ('<script src="https://js.hcaptcha.com/1/api.js" async defer></script>'
           '<div class="h-captcha" data-sitekey="%s" data-theme="dark" style="margin-bottom:10px"></div>' % HC_SITE) if (HC_SITE and HC_SECRET) else ""
LOGIN = LOGIN.replace("__HC__", HC_HTML)

ALLOWED_HOSTS = [h.strip().lower() for h in os.environ.get("AW_ALLOWED_HOSTS", "").split(",") if h.strip()]
def host_ok(h):
    if not ALLOWED_HOSTS: return True
    hs = [(h.headers.get(k) or "").split(",")[0].strip().split(":")[0].lower() for k in ("X-Forwarded-Host", "Host")]
    return any(x in ALLOWED_HOSTS for x in hs if x)
class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def send(self, code, body, ctype="application/json; charset=utf-8", extra=None):
        b = body if isinstance(body, bytes) else (body if isinstance(body, str) else json.dumps(body, ensure_ascii=False)).encode()
        self.send_response(code); self.send_header("Content-Type", ctype); 
        if "Cache-Control" not in (extra or {}): self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items(): self.send_header(k, v)
        self.end_headers(); self.wfile.write(b)
    def do_GET(self):
        if not host_ok(self): return self.send(404, b"not found", "text/plain")
        u = urlparse(self.path); q = parse_qs(u.query)
        if u.path == "/bg.jpg":
            try: return self.send(200, open(os.path.join(HERE, "bg.jpg"), "rb").read(), "image/jpeg", {"Cache-Control": "max-age=86400"})
            except Exception: return self.send(404, b"", "text/plain")
        if not token_ok(self):
            return self.send(200, LOGIN, "text/html; charset=utf-8") if u.path == "/" else self.send(401, {"error": "login"})
        if u.path == "/": return self.send(200, PAGE, "text/html; charset=utf-8")
        acct = (q.get("acct") or [""])[0]
        if acct not in ACCTS and u.path.startswith("/api/") and u.path != "/api/accts":
            return self.send(400, {"error": "bad account"})
        if u.path == "/api/accts": return self.send(200, {"accts": ACCTS})
        if u.path == "/api/state":
            un = (q.get("unit") or [""])[0]
            c, d = api(acct, "GET", "/world/me" + ("?unit=" + un if un.isdigit() else ""))
            if c != 200: return self.send(c or 502, d)
            o = slim_me(d.get("me", {})); o.update(daily_runs(acct, un if un.isdigit() else ""))
            o["tribe_coins"] = tribe_coins(acct, ((d.get("me") or {}).get("tribe") or {}).get("tag"))  # 2026-11-23 06:03 user: 英雄卡显示部落金库,无部落为0
            o["pool"] = pool_info(acct); o["prices"] = {k: PRICE.get(k) for k in ("bnb", "bolt")}
            return self.send(200, o)
        if u.path == "/api/mkt":
            qq = {k: (q.get(k) or [""])[0] for k in ("type", "goods", "slot", "rarity", "sort", "cursor")}
            qs = "&".join("%s=%s" % (k, urllib.parse.quote(v)) for k, v in qq.items() if v and re.fullmatch(r"[a-z0-9_]{1,40}", v))
            un = (q.get("unit") or [""])[0]; return self.send(*mkt_fetch(acct, qs, un if un.isdigit() else ""))
        if u.path == "/api/shop":  # 2026-11-25 营地商店清单（价格从游戏实时读，读不到用默认）
            un = (q.get("unit") or [""])[0]; un = un if un.isdigit() else ""
            c, d = api(acct, "POST", "/world/act", dict({"action": "shop"}, **({"unit": int(un)} if un else {})))
            msg = (d or {}).get("error") or ""
            live = {k: float(v) for k, v in re.findall(r"([a-z_]+) \(([0-9.]+)\)", msg)}
            goods = [{"item": k, "price": live.get(k, p)} for k, p in SHOP_GOODS]
            c2, d2 = api(acct, "GET", "/world/me" + ("?unit=" + un if un else "")); m = (d2 or {}).get("me") or {}
            known = set(m.get("recipes") or [])
            inv = m.get("inventory") or m.get("goods") or {}
            recs = [{"item": k, "price": p, "known": k[7:] in known} for k, p in SHOP_RECIPES]
            you = (d or {}).get("you") or {}
            return self.send(200, {"goods": goods, "recipes": recs, "coins": m.get("coins", you.get("coins")), "in_camp": you.get("in_camp", m.get("in_camp")), "inv": inv if isinstance(inv, dict) else {}})
        if u.path == "/api/qm":
            c, d = api(acct, "GET", "/world/quartermaster")
            if c != 200: return self.send(c or 502, d)
            c2, d2 = api(acct, "GET", "/world/me"); m = (d2 or {}).get("me") or {}
            us = {x.get("hero"): x for x in (m.get("units") or [])}; mh = (m.get("hero") or {}).get("id")
            tp = (d.get("temper") or {}).get("heroes") or []
            gr = unit_grades(acct, [h.get("hero") for h in tp if isinstance(h.get("hero"), int) and h.get("hero") in us])
            for h in tp:
                x = us.get(h.get("hero")) or {}; h["level_hero"] = x.get("level"); h["grade"] = gr.get(h.get("hero")); h["main"] = h.get("hero") == mh; h["unit"] = bool(x)
            d["main_hero"] = mh; d["in_camp"] = m.get("ring") == "camp"; d["ring"] = m.get("ring")
            return self.send(200, d)
        if u.path == "/api/market": un = (q.get("unit") or [""])[0]; return self.send(200, market(acct, un if un.isdigit() else ""))
        if u.path == "/api/units":
            c, d = api(acct, "GET", "/world/me")
            if c != 200: return self.send(c or 502, d)
            m = d.get("me", {}); h = m.get("hero") or {}
            us = [{"hero": x.get("hero"), "name": x.get("name"), "level": x.get("level"), "hp": x.get("hp"), "max_hp": x.get("max_hp"),
                   "ap": x.get("ap"), "ap_max": x.get("ap_max"), "coins": x.get("coins"), "at": x.get("at"), "gear_n": x.get("gear_bag"),
                   "goods_n": sum(v for v in (x.get("bag") or {}).values() if isinstance(v, (int, float)))} for x in (m.get("units") or [])]
            gr = unit_grades(acct, [x["hero"] for x in us if isinstance(x.get("hero"), int)])
            for x in us: x["grade"] = gr.get(x.get("hero"))
            return self.send(200, {"units": us, "squad": h.get("squad") or []})
        if u.path == "/api/talents":
            un = (q.get("unit") or [""])[0]; un = un if un.isdigit() else ""
            c, d = api(acct, "GET", "/world/me" + ("?unit=" + un if un else ""))
            if c != 200: return self.send(c or 502, d)
            m = d.get("me", {}); o = {"hero": m.get("talents") or {}, "name": m.get("name")}
            global _HTREE  # 2026-12-07 天赋焕新：网状天赋树（/world/talents），缓存 1 小时
            if not _HTREE or _HTREE[0] < __import__("time").time() - 3600:
                c4, d4 = api(acct, "GET", "/world/talents")
                if c4 == 200 and d4.get("nodes"): _HTREE = (__import__("time").time(), {k: d4.get(k) for k in ("nodes", "edges", "attr", "regions", "roads", "refund")})
            o["htree"] = _HTREE[1] if _HTREE else {}
            if not un:
                c2, d2 = api(acct, "POST", "/world/act", {"action": "abyss", "do": "talents"}); o["abyss"] = (d2 or {}).get("talents") or {} if c2 == 200 else {}
                op = [x.get("cost") or 0 for x in (o["abyss"].get("open") or [])]; o["abyss_can"] = bool(op) and (o["abyss"].get("cinder") or 0) >= min(op)
                global _TREE
                if not _TREE or _TREE[0] < __import__("time").time() - 3600:
                    c3, d3 = api(acct, "GET", "/world/abyss/tree")
                    if c3 == 200: _TREE = (__import__("time").time(), {k: d3.get(k) for k in ("nodes", "links", "stars", "milestones", "routes")})
                o["tree"] = _TREE[1] if _TREE else {}
            return self.send(200, o)
        if u.path == "/api/fx":
            iv = (q.get("iv") or ["1h"])[0]
            if iv not in ("15m", "1h", "4h", "1d"): iv = "1h"
            c1, b = api(acct, "GET", "/world/fx"); c2, cd = api(acct, "GET", "/world/fx/candles?interval=" + iv); c3, me = api(acct, "GET", "/world/fx/me")
            if c1 != 200: return self.send(c1 or 502, b)
            return self.send(200, {"book": {k: b.get(k) for k in ("bids", "asks", "last_price", "day", "fee")}, "trades": (b.get("trades") or [])[:18],
                                   "candles": (cd.get("candles") or []) if c2 == 200 else [], "me": (me.get("you") or {}) if c3 == 200 else {},
                                   "orders": (me.get("orders") or []) if c3 == 200 else []})
        if u.path == "/api/stores":
            c, d = api(acct, "GET", "/world/me")
            if c != 200: return self.send(c or 502, d)
            m = d.get("me", {}); t = m.get("tribe") or {}; tag = t.get("tag"); o = {"own": m.get("own_store") or {}, "tag": tag}
            if tag:
                c2, tr = api(acct, "GET", "/world/tribes/" + tag); tr = (tr.get("tribe") or tr) if c2 == 200 else {}
                o["tstore"] = {"goods": tr.get("store") or {}, "slots": tr.get("store_slots") or {}, "rights": t.get("store_rights")}
                c3, ts = api(acct, "GET", "/world/tribes/%s/stash" % tag)
                if c3 == 200: o["tstash"] = {k: ts.get(k) for k in ("pieces", "max", "take", "can_take", "items")}; o["tstash"]["log"] = (ts.get("log") or [])[:12]; o["tstash"]["items"] = m.get("tribe_stash") or []
            c4, ab = api(acct, "GET", "/world/abyss")
            o["abox"] = ((ab.get("you") or {}).get("box") or []) if c4 == 200 else []
            return self.send(200, o)
        if u.path == "/api/gsets":
            return self.send(200, {"sets": gs_load().get(acct, {}), "cloud": GS_DIR == "/data"})
        if u.path == "/api/abyss_kit_ids":  # 2026-11-20 深渊预设装备标记（只读）：item id -> 用它的英雄
            c, d = api(acct, "GET", "/world/abyss/team")
            if c != 200: return self.send(c or 502, d)
            t = d.get("team") or {}; ids = {}
            for h in (t.get("heroes") or []) + (t.get("others") or []):
                if not isinstance(h, dict) or not h.get("kit"): continue
                for g in (h.get("gear") or {}).values():
                    if isinstance(g, dict) and isinstance(g.get("id"), int): ids.setdefault(str(g["id"]), []).append(h.get("id"))
            return self.send(200, {"ids": ids})
        if u.path == "/api/abyss_team":  # 2026-11-18 深渊配装卡片（只读，懒加载）
            c, d = api(acct, "GET", "/world/abyss/team")
            if c != 200: return self.send(c or 502, d)
            t = d.get("team") or {}
            c2, d2 = api(acct, "GET", "/world/me"); m = (d2 or {}).get("me") or {} if c2 == 200 else {}
            idx = {}  # item id -> (where, name_zh, set) from the one /world/me read
            def _ix(lst, where):
                if not isinstance(lst, (dict, list)): return  # units list gear_bag as a count
                for it in (lst.values() if isinstance(lst, dict) else (lst or [])):
                    if isinstance(it, dict) and isinstance(it.get("id"), int):
                        idx[it["id"]] = {"src": where, "name_zh": it.get("name_zh") or it.get("name"), "set": it.get("set"), "level": it.get("level"), "durability": it.get("durability"), "durability_max": it.get("durability_max")}
            _ix(m.get("worn"), "主号身上"); _ix(m.get("gear_bag"), "主号背包"); _ix(m.get("stash"), "仓库")
            for x in (m.get("units") or []): _ix(x.get("gear_bag"), "英雄%s背包" % x.get("hero"))
            for h in (t.get("heroes") or []):
                for g in (h.get("gear") or {}).values():
                    if isinstance(g, dict) and g.get("id") in idx: g.update({k: v for k, v in idx[g["id"]].items() if v is not None})
            mh = (m.get("hero") or {})
            o = {"team": t, "rules": d.get("rules"), "main": {"id": mh.get("id"), "name": m.get("name"), "level": m.get("level"), "grade": mh.get("grade"), "role": mh.get("role")}}
            if (q.get("full") or [""])[0] == "1":  # 2026-11-20 深渊预设：所有英雄 + 可选装备池（背包/仓库/各英雄身上与背包，不含主号身上）
                units = [x for x in (m.get("units") or []) if isinstance(x.get("hero"), int)]
                o["units"] = [{"id": x["hero"], "name": x.get("name"), "level": x.get("level")} for x in units]
                pool, ures = {}, {}
                def _pi(lst, where, holder=None):
                    for it in (lst.values() if isinstance(lst, dict) else (lst or [])):
                        if isinstance(it, dict) and isinstance(it.get("id"), int) and it.get("slot"):
                            pool[it["id"]] = {"id": it["id"], "slot": it.get("slot"), "level": it.get("level"), "rarity": it.get("rarity"), "name_zh": it.get("name_zh") or it.get("name"),
                                              "set": it.get("set"), "set_name": it.get("set_name"), "set_name_zh": it.get("set_name_zh"), "damage": it.get("damage"), "armor": it.get("armor"), "broken": it.get("broken"),
                                              "durability": it.get("durability"), "durability_max": it.get("durability_max"), "src": where, "holder": holder}
                _pi(m.get("gear_bag"), "主号背包"); _pi(m.get("stash"), "仓库")
                def _uf(hid):
                    try:
                        c4, d4 = api(acct, "GET", "/world/me?unit=%d" % hid)
                        if c4 == 200: ures[hid] = (d4 or {}).get("me") or {}
                    except Exception: pass
                ids = [x["hero"] for x in units]
                for i in range(0, len(ids), 6):
                    ts = [threading.Thread(target=_uf, args=(h,)) for h in ids[i:i + 6]]; [x.start() for x in ts]; [x.join(20) for x in ts]
                for hid in ids:
                    um = ures.get(hid)
                    if um is None: continue
                    _pi(um.get("worn"), "英雄#%d身上" % hid, hid); _pi(um.get("gear_bag"), "英雄#%d背包" % hid, hid)
                for h in (t.get("heroes") or []):
                    for g in (h.get("gear") or {}).values():
                        if isinstance(g, dict) and g.get("id") in pool: g.update({k: v for k, v in pool[g["id"]].items() if v is not None and k in ("src", "name_zh", "set", "durability", "durability_max", "level")})
                o["pool"] = list(pool.values()); o["pool_missing"] = [h for h in ids if h not in ures]
                o["main_worn"] = [it.get("id") for it in ((m.get("worn") or {}).values() if isinstance(m.get("worn"), dict) else (m.get("worn") or [])) if isinstance(it, dict)]
            return self.send(200, o)
        if u.path == "/api/unit":
            hid = (q.get("id") or [""])[0]
            if not hid.isdigit(): return self.send(400, {"error": "bad id"})
            c, d = api(acct, "GET", "/world/me?unit=" + hid)
            if c != 200: return self.send(c or 502, d)
            m = d.get("me", {}); h = m.get("hero") or {}
            o = {k: m.get(k) for k in ("name", "level", "hp", "max_hp", "ap", "ap_max", "coins", "food", "x", "y", "ring", "worn", "gear_bag", "gear_bag_max", "bag", "power", "attack", "defense", "crit")}
            o["hero"] = {"id": int(hid), "grade": h.get("grade"), "role": h.get("role"), "kind": h.get("kind"), "rank": h.get("rank"), "title": h.get("title")}
            return self.send(200, o)
        self.send(404, {"error": "not found"})
    def do_POST(self):
        if not host_ok(self): return self.send(404, b"not found", "text/plain")
        u = urlparse(self.path)
        n = int(self.headers.get("Content-Length") or 0); raw = self.rfile.read(n).decode() if n else ""
        if u.path == "/login":
            ip = self.headers.get("CF-Connecting-IP") or self.client_address[0]
            now = time.time(); f = [t for t in FAILS.get(ip, []) if now - t < 900]; FAILS[ip] = f
            if len(f) >= 5: return self.send(429, LOCKED, "text/html; charset=utf-8")
            pq = parse_qs(raw); p = pq.get("p", [""])[0]
            import unicodedata; p = unicodedata.normalize("NFKC", p).strip()  # 2026-11-20 全角/中文输入不再 500
            pwok = bool(PASSWORD) and hmac.compare_digest(p.encode("utf-8"), str(PASSWORD).encode("utf-8"))
            if not hcaptcha_ok(pq.get("h-captcha-response", [""])[0], ip):
                f.append(now); time.sleep(1); return self.send(200, LOGIN.replace("进入</button>", "进入</button><div style=\"color:#ff7a6b;margin-top:8px\">请先完成人机验证</div>"), "text/html; charset=utf-8")
            if not pwok:
                f.append(now); time.sleep(1)
            if pwok:
                FAILS.pop(ip, None)
                tok = hmac.new(SECRET, b"ok", hashlib.sha256).hexdigest()
                return self.send(302, "", extra={"Location": "/", "Set-Cookie": "awp=%s; HttpOnly; SameSite=Strict; Path=/; Max-Age=2592000%s" % (tok, "; Secure" if (self.headers.get("X-Forwarded-Proto") == "https" or "https" in (self.headers.get("CF-Visitor") or "")) else "")})
            time.sleep(1); return self.send(200, LOGIN, "text/html; charset=utf-8")
        if not token_ok(self): return self.send(401, {"error": "login"})
        if u.path == "/api/gsets":
            try: j = json.loads(raw)
            except Exception: return self.send(400, {"error": "bad json"})
            acct, unit = j.get("acct"), str(j.get("unit") or "main")
            if acct not in ACCTS or not re.fullmatch(r"main|\d{1,8}", unit): return self.send(400, {"error": "bad acct/unit"})
            try: gs_save(acct, unit, gs_clean(j.get("plan")))
            except Exception as e: return self.send(500, {"error": "save failed: %s" % e})
            return self.send(200, {"ok": True})
        if u.path in ("/api/fx/order", "/api/fx/cancel"):
            try: j = json.loads(raw)
            except Exception: return self.send(400, {"error": "bad json"})
            acct = j.get("acct")
            if acct not in ACCTS: return self.send(400, {"error": "bad acct"})
            if u.path == "/api/fx/cancel":
                if not isinstance(j.get("order"), int): return self.send(400, {"error": "bad order"})
                c, d = api(acct, "POST", "/world/fx/cancel", {"order": j["order"]}); return self.send(200, {"result": d})
            side, qty, price = j.get("side"), j.get("qty"), str(j.get("price") or "")
            try: pf = float(price)
            except Exception: pf = 0
            if side not in ("buy", "sell") or not isinstance(qty, int) or qty <= 0 or not pf > 0: return self.send(400, {"error": "方向/数量/价格不对"})
            c, d = api(acct, "POST", "/world/fx/order", {"side": side, "qty": qty, "price": price}); return self.send(200, {"result": d})
        if u.path == "/api/act":
            try: j = json.loads(raw)
            except Exception: return self.send(400, {"error": "bad json"})
            acct, body = j.get("acct"), j.get("body") or {}
            if acct not in ACCTS or body.get("action") not in ALLOWED:
                return self.send(400, {"error": "不允许的操作"})
            body = {k: v for k, v in body.items() if k in ("action", "item", "goods", "qty", "price", "per", "listing", "slot", "unit", "items", "store", "tribe", "do", "box", "talent", "points", "node", "pick", "hero", "listing", "max_each", "pet", "meat", "order", "mode", "with")}  # 2026-11-20 15:10 修复：之前 with 被过滤掉，材料修理变成金币修
            if body.get("action") == "repair" and (not isinstance(body.get("item"), int) or body.get("with") not in (None, "materials", "dust")): return self.send(400, {"error": "修理参数不对"})
            if body.get("action") == "shop":  # 2026-11-25 营地商店购买：只允许白名单物品+数量
                it_, q_ = body.get("item"), body.get("qty", 1)
                if it_ not in SHOP_ITEMS or not (isinstance(q_, int) and not isinstance(q_, bool) and 1 <= q_ <= (1 if str(it_).startswith("recipe_") else 200)) or ("unit" in body and not (isinstance(body["unit"], int) and not isinstance(body["unit"], bool))): return self.send(400, {"error": "商店参数不对"})
                body = {"action": "shop", "buy": it_, "qty": q_, **({"unit": body["unit"]} if "unit" in body else {})}
            if body.get("action") == "bounty": body = {"action": "bounty", **({"unit": body["unit"]} if "unit" in body else {})}  # 2026-11-20 悬赏一键领取
            if body.get("action") == "deliver":  # 2026-11-20 订单提交：选订单+数量
                o_, q_ = body.get("order"), body.get("qty")
                if not (isinstance(o_, int) and not isinstance(o_, bool) and 1 <= o_ <= 20) or (q_ is not None and not (isinstance(q_, int) and not isinstance(q_, bool) and q_ >= 1)): return self.send(400, {"error": "订单参数不对"})
                body = {"action": "deliver", "order": o_, **({"qty": q_} if q_ is not None else {}), **({"unit": body["unit"]} if "unit" in body else {})}  # 2026-12-10 派出英雄可单独交
            if body.get("action") == "bank":  # 2026-11-20 宝箱入库：只允许 pay（交 1/5 贡品），不允许 run 赌
                if body.get("mode") != "pay": return self.send(400, {"error": "只允许普通入库"})
                body = {"action": "bank", "mode": "pay"}
            if body.get("action") == "eat" and body.get("item") not in FOODS: return self.send(400, {"error": "不是食物"})
            if body.get("action") == "feed" and (body.get("pet") not in ("falcon", "lion", "luna") or not isinstance(body.get("meat"), int) or not 0 < body["meat"] <= 40 or "unit" in body): return self.send(400, {"error": "宠物喂食参数不对"})
            if body.get("action") in ("deposit", "withdraw"):
                it = body.get("items")
                if not (isinstance(it, dict) and it and all(isinstance(v, int) and v > 0 for v in it.values())) or "coins" in body: return self.send(400, {"error": "材料数量不对"})
                if body.get("store") not in (None, "own"): body.pop("store")
            if body.get("action") == "abyss" and body.get("do") in ("kit", "team"):  # 2026-11-18 深渊配装 / 2026-11-20 深渊预设：严格白名单，永不允许 enter/fight/leave
                jb = j.get("body") or {}
                isint = lambda v: isinstance(v, int) and not isinstance(v, bool) and v > 0
                if jb.get("do") == "team":
                    hs = jb.get("heroes")
                    if hs == "squad": kb = {"action": "abyss", "do": "team", "heroes": "squad"}
                    elif isinstance(hs, list) and 4 <= len(hs) <= 9 and all(isint(x) for x in hs) and len(set(hs)) == len(hs): kb = {"action": "abyss", "do": "team", "heroes": hs}
                    else: return self.send(400, {"error": "深渊队伍需选 4–9 位英雄（或恢复跟随小队）"})
                elif jb.get("auto") is True and "clear" not in jb and "slot" not in jb and "item" not in jb:
                    hb = jb.get("hero")
                    if hb is not None and not isint(hb): return self.send(400, {"error": "bad hero"})
                    kb = {"action": "abyss", "do": "kit", "auto": True}
                    if isint(hb): kb["hero"] = hb
                elif jb.get("clear") is True and isint(jb.get("hero")) and "auto" not in jb and "slot" not in jb:
                    kb = {"action": "abyss", "do": "kit", "hero": jb["hero"], "clear": True}
                elif isint(jb.get("hero")) and jb.get("slot") in ("weapon", "offhand", "head", "chest", "hands", "legs", "feet", "ring", "amulet", "tool") and "item" in jb and (jb["item"] is None or isint(jb["item"])) and "auto" not in jb and "clear" not in jb:
                    kb = {"action": "abyss", "do": "kit", "hero": jb["hero"], "slot": jb["slot"], "item": jb["item"]}
                else: return self.send(400, {"error": "只允许设队伍、单格配装、自动配装或恢复身上装备"})
                c, d = api(acct, "POST", "/world/act", kb)
                return self.send(200, {"code": c, "result": d})
            if body.get("action") == "abyss" and body.get("do") not in ("claim", "talent", "mastery"): return self.send(400, {"error": "只允许领取深渊箱和深渊天赋"})
            if body.get("action") == "abyss" and body.get("do") == "talent" and not isinstance(body.get("node"), str): return self.send(400, {"error": "bad node"})
            if body.get("action") == "abyss" and body.get("do") == "mastery" and (not isinstance(body.get("node"), str) or body.get("pick") not in (0, 1, 2)): return self.send(400, {"error": "bad pick"})
            if body.get("action") == "talent":  # 2026-12-07 新天赋树：node / to / attr / take_back / reset（只用符文尘）
                jb = j.get("body") or {}; ids_ok = lambda v: isinstance(v, str) and 0 < len(v) < 40
                tb = {"action": "talent", **({"unit": body["unit"]} if "unit" in body else {})}
                if "node" in jb and (ids_ok(jb["node"]) or (isinstance(jb["node"], list) and 0 < len(jb["node"]) <= 30 and all(ids_ok(x) for x in jb["node"]))):
                    tb["node"] = jb["node"]
                    if jb.get("attr") in ("atk", "def", "agi"): tb["attr"] = jb["attr"]
                elif ids_ok(jb.get("to")): tb["to"] = jb["to"]
                elif ids_ok(jb.get("take_back")): tb.update(take_back=jb["take_back"], pay="dust")
                elif jb.get("reset") is True: tb.update(reset=True, pay="dust")
                else: return self.send(400, {"error": "bad talent"})
                body = tb
            if body.get("action") == "requisition":
                body.pop("unit", None)
                it = body.get("item")
                if it in ("rank", "banner"): body = {"action": "requisition", "item": it}
                elif it == "temper":
                    if not isinstance(body.get("hero"), int): return self.send(400, {"error": "bad hero"})
                    body = {"action": "requisition", "item": "temper", "hero": body["hero"]}
                else:
                    q = body.get("qty", 1)
                    if not isinstance(it, str) or not isinstance(q, int) or not 1 <= q <= 100: return self.send(400, {"error": "数量不对"})
                    body = {"action": "requisition", "item": it, "qty": q}
            elif "hero" in body: body.pop("hero")
            if body.get("action") == "buy":
                b2 = {"action": "buy"}
                if isinstance(body.get("listing"), int): b2["listing"] = body["listing"]
                elif isinstance(body.get("goods"), str) and isinstance(body.get("max_each"), (int, float)) and body["max_each"] > 0: b2["goods"] = body["goods"]; b2["max_each"] = body["max_each"]
                else: return self.send(400, {"error": "bad buy"})
                if "qty" in body:
                    if not isinstance(body["qty"], int) or body["qty"] < 1: return self.send(400, {"error": "数量不对"})
                    b2["qty"] = body["qty"]
                if isinstance(body.get("unit"), int) and not isinstance(body.get("unit"), bool): b2["unit"] = body["unit"]  # 2026-12-10 派出英雄用自己的金币买
                body = b2
            if "tribe" in body and body["tribe"] is not True: body.pop("tribe")
            if "unit" in body and not isinstance(body["unit"], int): body.pop("unit")
            MEP = "/world/me" + ("?unit=%d" % body["unit"] if "unit" in body else "")
            if body.get("action") == "stash" and body.get("tribe") is True:  # 2026-11-21 04:57 user: no take right -> can't deposit
                me = ((api(acct, "GET", MEP)[1] or {}).get("me")) or {}
                if me.get("tribe_stash_can_take") is False: return self.send(403, {"error": "你没有部落装备库取出权限，存入后取不回来，已禁止存入"})
            if body.get("action") == "discard":
                me = ((api(acct, "GET", MEP)[1] or {}).get("me")) or {}
                it = next((i for i in (me.get("gear_bag") or []) if i.get("id") == body.get("item")), None)
                if not it: return self.send(400, {"error": "只能丢弃背包里的装备"})  # 2026-11-15 00:19 user「增加背包装备丢弃按钮」
            def _stock():
                me = ((api(acct, "GET", MEP)[1] or {}).get("me")) or {}
                o = {}
                for src in (me.get("currencies"), me.get("bag")):
                    if isinstance(src, dict):
                        for k, v in src.items():
                            if isinstance(v, (int, float)): o[k] = o.get(k, 0) + v
                    elif isinstance(src, list):
                        for it in src:
                            if isinstance(it, dict) and isinstance(it.get("qty"), (int, float)): k = it.get("key") or it.get("goods") or it.get("name"); o[k] = o.get(k, 0) + it["qty"]
                return o, [i.get("id") for i in (me.get("gear_bag") or [])]
            if body.get("action") == "salvage" or (body.get("action") == "repair" and body.get("with") in ("materials", "dust")):
                try: tb_walk(acct, body, MEP)  # 2026-12-10 部落领地内：先走到部落工坊/熔炉 2 格内
                except Exception: pass
            pre = None
            if body.get("action") == "salvage":  # 2026-11-15 14:50 an empty pre-read made 'gained' the whole bag
                for _ in range(3):
                    pre = _stock()[0]
                    if pre: break
                    time.sleep(1)
                if not pre: pre = None
            c, d = api(acct, "POST", "/world/act", body)
          
            if body.get("action") == "salvage" and isinstance(d, dict) and not d.get("success") and "workbench" in str(d.get("error", "")):
                mc, md = api(acct, "GET", MEP)
                me = (md or {}).get("me") or {}
                if me.get("ring") == "camp" and max(abs(me.get("x", 0) - 258), abs(me.get("y", 0) - 262)) > 2:
                    c2, d2 = api(acct, "POST", "/world/act", dict({"action": "move", "to": [258, 263]}, **({"unit": body["unit"]} if "unit" in body else {})))
                    for _ in range(25):  # 14:18 poll until within 2 tiles and not busy (a fixed wait was too short)
                        time.sleep(2)
                        me = ((api(acct, "GET", MEP)[1] or {}).get("me")) or {}
                        if max(abs(me.get("x", 0) - 258), abs(me.get("y", 0) - 262)) <= 2 and not me.get("busy_until"): break
                    c, d = api(acct, "POST", "/world/act", body)
                    if isinstance(d, dict) and "busy" in str(d.get("error", "")):
                        time.sleep(6); c, d = api(acct, "POST", "/world/act", body)
                    if isinstance(d, dict): d["moved_to_bench"] = True
            if pre is not None and isinstance(d, dict) and (d.get("success") or d.get("queued") or c == 202):
                gained = {}
                for _ in range(15):
                    post, ids = _stock()
                    gained = {k: round(v - pre.get(k, 0), 2) for k, v in post.items() if v - pre.get(k, 0) > 0}
                    if gained and body.get("item") not in ids: break
                    time.sleep(2)
                d["gained"] = gained if len(gained) <= 6 else {}
            if isinstance(d, dict): d.pop("around", None)
            return self.send(200, {"code": c, "result": d})
        self.send(404, {"error": "not found"})

PAGE = r"""<!doctype html><html lang=zh><meta charset=utf-8><link rel=icon type="image/png" href="data:image/png;base64,__L64__"><meta name=viewport content="width=device-width,initial-scale=1,viewport-fit=cover"><meta name=theme-color content="#1a1712">
<title>Agent Wilds 面板</title>
<style>
:root{--card:rgba(24,22,20,.72);--line:rgba(232,197,71,.18);--txt:#f0e9dc;--dim:#b5ab9a;--acc:#f0c35a}
*{box-sizing:border-box}html{background:#1a1712;overflow-x:hidden}
body{margin:0;overflow-x:hidden;max-width:100vw;color:var(--txt);font:14px/1.45 -apple-system,"PingFang SC","Microsoft YaHei",sans-serif;min-height:100vh;
 background:linear-gradient(180deg,rgba(15,18,22,.35),rgba(15,13,10,.75)),url(/bg.jpg) center/cover fixed no-repeat}
header{width:100%;max-width:100vw;display:flex;gap:8px;align-items:center;padding:10px 14px;border-bottom:1px solid var(--line);position:sticky;top:0;z-index:5;flex-wrap:wrap;
 background:rgba(20,17,13,.78);backdrop-filter:blur(8px);-webkit-backdrop-filter:blur(8px)}
header h1{font-size:17px;margin:0 10px 0 0;color:var(--acc);letter-spacing:1px;text-shadow:0 1px 6px #000}
.tab{padding:6px 14px;border:1px solid var(--line);border-radius:999px;cursor:pointer;background:rgba(40,34,26,.7);display:inline-block}
#utabs{width:100%;display:flex;gap:8px;overflow-x:auto;-webkit-overflow-scrolling:touch;padding:6px 2px 12px;scroll-behavior:smooth;scrollbar-width:thin;scrollbar-color:rgba(240,195,90,.45) transparent}#utabs::-webkit-scrollbar{height:6px}#utabs::-webkit-scrollbar-track{background:rgba(255,255,255,.04);border-radius:999px;margin:0 6px}#utabs::-webkit-scrollbar-thumb{background:rgba(240,195,90,.35);border-radius:999px}#utabs::-webkit-scrollbar-thumb:hover{background:rgba(240,195,90,.7)}#utabs::-webkit-scrollbar-button{display:none;width:0;height:0}@media(min-width:900px){#utabs{flex-wrap:wrap;overflow-x:visible;row-gap:8px;padding-bottom:6px}}#utabs:empty{display:none}
.ut{flex:0 0 auto;padding:4px 10px;border:1px solid var(--line);border-radius:999px;cursor:pointer;background:rgba(40,34,26,.7);font-size:12px;white-space:nowrap}
.ut.sq{cursor:default}.ut.on{border-color:var(--acc);color:#1a1712;background:var(--acc);font-weight:600}.ut.g-iron{border:2px solid #f2f2f2}.ut.g-silver{border:2px solid #4cd964}.ut.g-gold{border:2px solid #f0c35a}.ut.g-starlit{border:2px solid #b36bff}.ut.g-lord{border:2px solid #e0524a}
.tab.on{border-color:var(--acc);color:#1a1712;background:var(--acc);font-weight:600}
button{background:rgba(52,44,32,.85);color:var(--txt);border:1px solid rgba(240,195,90,.35);border-radius:8px;padding:6px 12px;cursor:pointer;font-size:14px}
button:hover{border-color:var(--acc)}button.red{border-color:#b04a3a;color:#ffab9a}button.gold{border-color:var(--acc);color:var(--acc)}
main{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1fr);gap:14px;padding:14px;max-width:1400px;margin:0 auto}
.card{min-width:0;max-width:100%;background:var(--card);border:1px solid var(--line);border-radius:14px;padding:14px;backdrop-filter:blur(10px);-webkit-backdrop-filter:blur(10px);box-shadow:0 6px 24px rgba(0,0,0,.35)}
.card h2{font-size:15px;margin:0 0 10px;color:var(--acc);display:flex;justify-content:space-between;gap:8px;flex-wrap:wrap}
.card h2 .dim{font-size:12px;font-weight:normal}
.bar{height:16px;background:rgba(0,0,0,.45);border-radius:8px;overflow:hidden;margin:3px 0 9px;position:relative}.bar i{display:block;height:100%}
.bar span{position:absolute;inset:0;font-size:11px;text-align:center;line-height:16px;text-shadow:0 1px 2px #000}
.stats{display:flex;gap:20px;flex-wrap:wrap;margin-bottom:8px}.stats b{font-size:22px;display:block;color:#fff}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(160px,1fr));gap:7px}
.it{border:1px solid var(--line);border-left:4px solid #888;border-radius:8px;padding:7px 9px;cursor:pointer;background:rgba(10,9,8,.45)}.it.akit{outline:1px solid rgba(255,120,60,.7);background:rgba(255,110,50,.09)}.gsb{display:inline-block;font-size:11px;color:#8fd3ff;border:1px solid rgba(110,190,255,.6);border-radius:6px;padding:0 5px;margin-left:4px}.it.gsit{box-shadow:inset 0 0 0 1px rgba(110,190,255,.45)}.fdl{display:inline-block;cursor:pointer;color:#f0c35a;border:1px solid rgba(240,195,90,.55);border-radius:6px;padding:0 6px;background:rgba(240,195,90,.1)}.fdl:active{background:rgba(240,195,90,.3)}.fdb{display:block;margin-top:4px;font-size:12px;padding:2px 8px;line-height:1.4}
.gsr{display:flex;align-items:center;gap:6px;flex-wrap:wrap;border:1px solid var(--line);border-radius:8px;padding:8px;margin:6px 0;background:rgba(10,9,8,.4)}.gsr .t{flex:1;min-width:160px}.rpi{font-size:22px;min-width:52px;padding:6px 10px;line-height:1}.gsp button.on{background:rgba(110,190,255,.25);border-color:rgba(110,190,255,.8);color:#cfeaff}.akb{display:inline-block;font-size:11px;color:#ffb27a;border:1px solid rgba(255,140,80,.6);border-radius:6px;padding:0 5px;margin-left:4px}
.wslot{position:relative;min-height:64px}.wslot .it{height:100%;box-sizing:border-box;position:relative;z-index:1;background:rgba(10,9,8,.35)}.wwm{position:absolute;right:8px;bottom:4px;font-size:22px;font-weight:800;color:rgba(255,255,255,.07);pointer-events:none;z-index:2;letter-spacing:2px}.wempty{border:1px dashed rgba(255,255,255,.18);border-radius:8px;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:2px;background:rgba(255,255,255,.02);color:rgba(255,255,255,.28)}.wempty .wico{font-size:20px;opacity:.35;filter:grayscale(1)}.wempty .wnm{font-size:16px;font-weight:700;letter-spacing:2px}.wempty .wtip{font-size:11px;color:#d98a6a;opacity:.8}.it:hover{background:rgba(60,50,35,.6)}.it .n{font-weight:600}.it .s{color:var(--dim);font-size:12px}.broken{opacity:.55}
.tw{overflow-x:auto;-webkit-overflow-scrolling:touch}
table{width:100%;border-collapse:collapse;font-size:13px;min-width:560px}td,th{padding:6px;border-bottom:1px solid var(--line);text-align:left;white-space:nowrap}th{color:var(--dim);font-weight:normal}
.stabs{display:flex;gap:6px;flex-wrap:wrap;margin:0 0 8px}.stb{padding:3px 9px;border:1px solid var(--line);border-radius:999px;font-size:12px;cursor:pointer;background:rgba(40,34,26,.7)}.stb.on{background:var(--acc);color:#1a1712;font-weight:600}.stb.red{border-color:#e0524a;color:#ff8a80}.stb.red.on{color:#1a1712}
.goods{display:flex;flex-wrap:wrap;gap:5px}.bag{display:flex;flex-direction:column;gap:8px}.gsec{border:1px solid var(--line);border-radius:10px;background:rgba(10,9,8,.3);overflow:hidden}.gsh{display:flex;justify-content:space-between;align-items:center;padding:6px 10px;cursor:pointer;font-size:13px;color:#e8dcc2;background:rgba(240,195,90,.06);user-select:none}.ggrid{display:grid;grid-template-columns:repeat(auto-fill,minmax(118px,1fr));gap:5px;padding:7px}.gi{display:flex;justify-content:space-between;align-items:center;gap:6px;background:rgba(10,9,8,.45);border:1px solid rgba(240,195,90,.12);border-radius:7px;padding:4px 8px;font-size:12px;cursor:pointer;min-width:0}.gi span{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}.gi b{color:#f0c35a;font-weight:600}.gi:hover{border-color:rgba(240,195,90,.5)}.g{background:rgba(10,9,8,.45);border:1px solid var(--line);border-radius:6px;padding:4px 8px;cursor:pointer;font-size:12px}
#fxc>:first-child,#mkc>:first-child,#tlc>:first-child,#qmc>:first-child{position:sticky;top:-16px;z-index:3;background:rgba(30,26,20,.98);margin-top:-6px;padding:8px 0;align-items:center!important;box-shadow:0 6px 8px -6px rgba(0,0,0,.6)}#qmc>:first-child{top:-18px;background:rgba(38,32,24,.99)}
@media(max-width:700px){#fx,#mk,#tl,#qmw,#shw{align-items:flex-start;padding-top:max(8px,env(safe-area-inset-top))}#fx>div,#mk>div,#tl>div,#qmw>div,#shw>div{max-height:calc(100vh - 16px - env(safe-area-inset-top));max-height:calc(100dvh - 16px - env(safe-area-inset-top))}}
#abp{position:fixed;inset:0;background:rgba(0,0,0,.62);display:none;align-items:flex-start;justify-content:center;z-index:32;overflow:auto;-webkit-overflow-scrolling:touch;padding:max(10px,env(safe-area-inset-top)) 0 20px}
#abp>div{background:rgba(30,26,20,.97);border:1px solid var(--line);border-radius:14px;padding:14px;width:min(1000px,96vw);margin:auto 0}
#abp .abph{display:flex;justify-content:space-between;align-items:center;gap:8px;margin-bottom:8px;position:sticky;top:-14px;background:rgba(30,26,20,.97);padding:6px 0;z-index:1}#abp .abph h3{margin:0;color:var(--acc);font-size:16px}
#abp .abpl{display:grid;grid-template-columns:repeat(auto-fill,minmax(280px,1fr));gap:5px}
#abp .abpr{display:flex;justify-content:space-between;align-items:center;gap:6px;border:1px solid var(--line);border-radius:8px;padding:5px 8px;background:rgba(10,9,8,.4);font-size:13px}#abp .abpr.on{border-color:rgba(240,195,90,.6);background:rgba(240,195,90,.08)}
#abp .abpr label{flex:1;cursor:pointer;display:flex;align-items:center;gap:5px;flex-wrap:wrap}#abp .abpr input{width:18px;height:18px;margin:0}#abp .abpr button{padding:2px 10px;margin-left:4px}#abp button:disabled{opacity:.4;cursor:default}
#abp .abpg{display:grid;grid-template-columns:repeat(auto-fill,minmax(320px,1fr));gap:8px}
#abp .abps{display:grid;grid-template-columns:38px minmax(0,1fr);gap:6px;align-items:center;margin:3px 0;font-size:12px}#abp select{width:100%;min-width:0;background:rgba(0,0,0,.45);color:var(--txt);border:1px solid rgba(240,195,90,.3);border-radius:7px;padding:5px 6px;font-size:13px}
@media(max-width:600px){#abp .abpg,#abp .abpl{grid-template-columns:minmax(0,1fr)}#abp select{font-size:16px}}
#dlg{position:fixed;inset:0;background:rgba(0,0,0,.6);display:none;align-items:center;justify-content:center;z-index:30}
#dlg>div{background:rgba(30,26,20,.96);border:1px solid var(--line);border-radius:14px;padding:16px;width:min(460px,94vw);max-height:88vh;overflow:auto}
#tkc{position:fixed;left:12px;top:120px;z-index:7;width:250px;background:rgba(20,18,15,.8);border:1px solid rgba(240,195,90,.35);border-radius:12px;padding:10px 12px;font-size:12.5px;line-height:1.5;box-shadow:0 6px 20px rgba(0,0,0,.45);backdrop-filter:blur(4px);transition:transform .25s}#tkc.hid{transform:translateX(calc(-100% - 14px))}#tkc h5{margin:0 0 4px;font-size:13px;color:#f0c35a;display:flex;justify-content:space-between;align-items:center}#tkc .tr{display:flex;justify-content:space-between;gap:6px}#tkc .ok{color:#6fd07a}#tkc .pd{color:#f0c35a}#tkc .x{cursor:pointer;color:#ccc;padding:0 6px;font-size:16px}#pzc{position:fixed;left:12px;top:300px;z-index:7;width:250px;background:rgba(20,18,15,.8);border:1px solid rgba(240,195,90,.35);border-radius:12px;padding:10px 12px;font-size:12.5px;line-height:1.5;box-shadow:0 6px 20px rgba(0,0,0,.45);backdrop-filter:blur(4px);transition:transform .25s}#pzc.hid{transform:translateX(calc(-100% - 14px))}#pzc h5{margin:0 0 4px;font-size:13px;color:#f0c35a;display:flex;justify-content:space-between;align-items:center}#pzc .tr{display:flex;justify-content:space-between;gap:6px}#pzc .x{cursor:pointer;color:#ccc;padding:0 6px;font-size:16px}#pzc .sub{color:#a99c86;margin-top:6px;border-top:1px dashed rgba(240,195,90,.2);padding-top:4px}#pzc .v{color:#f0c35a}#pzt{position:fixed;left:0;top:300px;z-index:7;display:none;cursor:pointer;background:rgba(240,195,90,.85);color:#2a1f08;border-radius:0 10px 10px 0;padding:10px 5px;font-size:12px;writing-mode:vertical-rl;font-weight:700;box-shadow:0 4px 12px rgba(0,0,0,.4)}#tkt{position:fixed;left:0;top:120px;z-index:7;display:none;cursor:pointer;background:rgba(240,195,90,.85);color:#2a1f08;border-radius:0 10px 10px 0;padding:10px 5px;font-size:12px;writing-mode:vertical-rl;font-weight:700;box-shadow:0 4px 12px rgba(0,0,0,.4)}
#fxb{position:fixed;right:22px;bottom:22px;width:58px;height:58px;border-radius:50%;cursor:pointer;z-index:8;display:flex;align-items:center;justify-content:center;font-weight:800;font-size:22px;color:#6b4a06;background:radial-gradient(circle at 35% 30%,#fff3b0 0,#f7d061 30%,#e0a823 65%,#a8730f 100%);box-shadow:0 0 0 3px #c8901a inset,0 0 0 6px #f5cf5c inset,0 6px 18px rgba(0,0,0,.55),0 0 14px rgba(240,195,90,.45);transition:transform .15s}#fxb:hover{transform:scale(1.08) rotate(-8deg)}#fx{position:fixed;inset:0;background:rgba(0,0,0,.6);display:none;align-items:center;justify-content:center;z-index:9}#fx>div{background:rgba(30,26,20,.97);border:1px solid var(--line);border-radius:14px;padding:16px;width:min(980px,96vw);max-height:92vh;overflow:auto}.fxg{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1fr);gap:12px;align-items:stretch}.fxg>.fxbox{display:flex;flex-direction:column}.fxt td,.fxt th{padding:3px 6px;height:22px}.fxg>div{min-width:0;overflow-x:auto}.fxt{width:100%;border-collapse:collapse;font-size:12px}.fxt td,.fxt th{padding:3px 5px;text-align:right}.fxt th{color:var(--dim);font-weight:400}.fxt td:first-child,.fxt th:first-child{text-align:left}.bid{color:#5fd06a}.ask{color:#ff7a6b}.fxbox{border:1px solid var(--line);border-radius:10px;padding:10px}.ivs span{padding:2px 8px;border:1px solid var(--line);border-radius:999px;font-size:12px;cursor:pointer;margin-right:4px}.ivs span.on{background:var(--acc);color:#1a1712}@media(max-width:700px){.fxg{grid-template-columns:1fr}#fxb{right:14px;bottom:14px;width:50px;height:50px}}#ask{position:fixed;inset:0;background:rgba(0,0,0,.55);backdrop-filter:blur(2px);display:none;align-items:center;justify-content:center;z-index:40}#ask>div{width:min(380px,90vw);background:linear-gradient(180deg,rgba(44,38,28,.98),rgba(28,24,18,.98));border:1px solid rgba(240,195,90,.45);border-radius:14px;box-shadow:0 12px 40px rgba(0,0,0,.6);padding:18px 18px 14px;animation:askin .16s ease-out}@keyframes askin{from{transform:scale(.94);opacity:0}to{transform:none;opacity:1}}#ask h4{margin:0 0 10px;color:var(--acc);font-size:16px}#ask .am{color:var(--txt);line-height:1.65;font-size:14px;white-space:pre-line}#ask .ab{display:flex;gap:10px;justify-content:flex-end;margin-top:16px}#ask .ab button{min-width:84px;padding:8px 14px;border-radius:9px;font-size:14px}#ask .ok{background:var(--acc);color:#1a1712;border-color:var(--acc);font-weight:600}#askq button{min-width:0;width:34px;height:34px;padding:0;border-radius:8px;font-size:16px}#askq button.qmx{width:auto;padding:0 12px;color:#f0c35a;border-color:#f0c35a;font-size:13px}#askq input{flex:1;min-width:0;height:34px;text-align:center;font-size:16px;background:rgba(20,17,13,.8);color:var(--txt);border:1px solid rgba(240,195,90,.3);border-radius:8px}#ask .ok.dz{background:#c9483a;border-color:#c9483a;color:#fff}#fx>div{overflow-x:hidden}.fxt td{white-space:nowrap}#mkb{position:fixed;right:22px;bottom:22px;width:58px;height:58px;border-radius:50%;cursor:pointer;z-index:8;display:flex;align-items:center;justify-content:center;font-size:26px;background:radial-gradient(circle at 35% 30%,#7ad0a0,#2c7a52 70%);border:2px solid rgba(240,195,90,.7);box-shadow:0 6px 18px rgba(0,0,0,.5)}#mk{position:fixed;inset:0;background:rgba(0,0,0,.6);display:none;align-items:center;justify-content:center;z-index:9}#mk>div{background:rgba(30,26,20,.97);border:1px solid var(--line);border-radius:14px;padding:16px;width:min(980px,96vw);max-height:92vh;overflow:auto;overflow-x:hidden}#mk button.on{background:#f0c35a;color:#2a1f08}#mkc,#tlc,#fxc,#qmc{position:relative;transition:opacity .15s}#fxc.busy::after,#qmc.busy::after{content:'刷新中…';position:absolute;top:4px;right:60px;font-size:12px;color:#f0c35a;opacity:.85}#shw{position:fixed;inset:0;background:rgba(0,0,0,.6);display:none;align-items:center;justify-content:center;z-index:9}#shw>div{background:linear-gradient(180deg,rgba(38,32,24,.98),rgba(24,21,17,.98));border:1px solid rgba(240,195,90,.35);border-radius:16px;padding:18px;width:min(760px,96vw);max-height:92vh;overflow:auto;overflow-x:hidden;box-shadow:0 12px 40px rgba(0,0,0,.6)}#qmw{position:fixed;inset:0;background:rgba(0,0,0,.6);display:none;align-items:center;justify-content:center;z-index:9}#qmw>div{background:linear-gradient(180deg,rgba(38,32,24,.98),rgba(24,21,17,.98));border:1px solid rgba(240,195,90,.35);border-radius:16px;padding:18px;width:min(760px,96vw);max-height:92vh;overflow:auto;overflow-x:hidden;box-shadow:0 12px 40px rgba(0,0,0,.6)}#qmc .qh{display:flex;justify-content:space-between;align-items:flex-start;margin-bottom:12px}#qmc .qt{font-size:19px;font-weight:700;color:#f0c35a}#qmc button.qx{min-width:0;padding:4px 10px;background:none;border:1px solid rgba(240,195,90,.25)}#qmc .qstat{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:8px;margin-bottom:12px}#qmc .qstat>div{background:rgba(240,195,90,.07);border:1px solid rgba(240,195,90,.2);border-radius:10px;padding:8px 10px;display:flex;flex-direction:column}#qmc .qstat span{font-size:11.5px;color:#a99c86}#qmc .qstat b{font-size:22px;color:#f0c35a}#qmc .qstat i{font-style:normal;font-size:11px;color:#a99c86}#qmc .qg2{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px}#qmc .qs{background:rgba(10,9,8,.4);border:1px solid var(--line);border-radius:12px;padding:10px 12px;margin-bottom:10px;display:flex;flex-direction:column;gap:6px}#qmc .qg2 .qs{margin-bottom:0}#qmc .qg2{margin-bottom:10px}#qmc .qst{display:flex;justify-content:space-between;align-items:baseline;font-weight:700;color:#e8dcc2}#qmc .qst span{font-weight:normal;font-size:11.5px;color:#a99c86}#qmc .qn{font-size:16px;color:#f0c35a}#qmc .qd{font-size:12px;color:#b9ad95}#qmc .qf{display:flex;justify-content:space-between;align-items:center;margin-top:auto;gap:8px}#qmc .qc{font-size:12.5px;color:#f0c35a}#qmc button.qb{min-width:0;padding:5px 16px;background:linear-gradient(180deg,#d9a93f,#a97a22);color:#2a1f08;border:0;font-weight:700}#qmc button.qb:disabled{background:rgba(80,70,55,.6);color:#8a806e}#qmc .qsel{background:rgba(20,17,13,.8);color:var(--txt);border:1px solid rgba(240,195,90,.3);border-radius:8px;padding:6px 8px;max-width:100%}#qmc .qwg{display:grid;grid-template-columns:repeat(auto-fill,minmax(210px,1fr));gap:8px}#qmc .qw{background:rgba(240,195,90,.04);border:1px solid rgba(240,195,90,.15);border-radius:10px;padding:8px 10px;display:flex;flex-direction:column;gap:5px}#qmc .qwn{font-weight:700;color:#e8dcc2}#qmc .qstep{display:flex;gap:4px;align-items:center}#qmc .qstep button{min-width:0;width:28px;height:28px;padding:0;border-radius:7px}#qmc .qstep button.qmax{width:auto;padding:0 10px;color:#f0c35a;border-color:#f0c35a}#qmc .qstep input{width:56px;height:28px;text-align:center;background:rgba(20,17,13,.8);color:var(--txt);border:1px solid rgba(240,195,90,.3);border-radius:7px}@media(max-width:640px){#qmc .qstat,#qmc .qg2{grid-template-columns:minmax(0,1fr)}}#tlc.busy::after{content:'刷新中…';position:absolute;top:2px;right:90px;font-size:12px;color:#f0c35a;opacity:.85}#mkc.busy::after{content:'刷新中…';position:absolute;top:2px;right:90px;font-size:12px;color:#f0c35a;opacity:.85}
#mk .chips{display:flex;flex-wrap:wrap;gap:6px;align-items:center;margin:4px 0}#mk .chips>b{font-weight:normal;color:var(--dim,#a99c86);font-size:12px;min-width:34px}
#mk button.chip{min-width:0;padding:4px 11px;border-radius:999px;font-size:13px;background:rgba(20,17,13,.6);border:1px solid rgba(240,195,90,.25)}
#mk button.chip.on{background:rgba(240,195,90,.18);color:#f0c35a;border-color:#f0c35a}
#mk .gc{border:1px solid var(--line);border-radius:10px;background:rgba(10,9,8,.45);display:flex;flex-direction:column;overflow:hidden}#mk .gc .it{border:0;border-left:4px solid #888;border-radius:0;background:none;flex:1}
#mk .gc .ft{display:flex;justify-content:space-between;align-items:center;padding:6px 9px;border-top:1px solid var(--line);background:rgba(240,195,90,.05)}#mk .gc .ft button{min-width:0;padding:4px 14px}
#mk .tbl{display:grid;gap:6px 10px;align-items:center}#mk .tbl>b{font-weight:normal;color:#a99c86;font-size:12px}
#mk h4{margin:12px 0 6px;color:#f0c35a;font-size:14px}
#tlb{position:fixed;right:22px;bottom:92px;width:58px;height:58px;border-radius:50%;cursor:pointer;z-index:8;display:flex;align-items:center;justify-content:center;background:radial-gradient(circle at 35% 30%,#d9b8ff 0,#8a4fe0 40%,#4b1f8f 80%,#2a0f55 100%);box-shadow:0 0 0 3px #6b36c0 inset,0 0 0 6px #b48cff inset,0 6px 18px rgba(0,0,0,.55),0 0 16px rgba(180,120,255,.5);transition:transform .15s}#tlb:hover{transform:scale(1.08) rotate(8deg)}#tlbdot{position:absolute;top:2px;right:2px;width:14px;height:14px;border-radius:50%;background:#ff3b30;border:2px solid #1a1712;box-shadow:0 0 8px #ff3b30;display:none}#tl{position:fixed;inset:0;background:rgba(0,0,0,.6);display:none;align-items:center;justify-content:center;z-index:9}#tl>div{background:rgba(30,26,20,.97);border:1px solid var(--line);border-radius:14px;padding:16px;width:min(980px,96vw);max-height:92vh;overflow:auto}.tlg{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:10px}.tlc{border:1px solid var(--line);border-radius:8px;padding:7px 8px;margin-bottom:6px;background:rgba(40,34,26,.6)}.tlc.lock{opacity:.45}.pip{display:inline-block;width:9px;height:9px;border-radius:50%;border:1px solid var(--acc);margin-left:2px}.pip.on{background:var(--acc)}
button.fdt.on{background:var(--acc);border-color:var(--acc);color:#1a1712;font-weight:600}.rdot{display:inline-block;width:8px;height:8px;border-radius:50%;background:#ff3b30;box-shadow:0 0 6px #ff3b30;vertical-align:middle}@keyframes pl{0%,100%{stroke-opacity:1}50%{stroke-opacity:.3}}.pulse{animation:pl 1.4s infinite}@media(max-width:700px){.tlg{grid-template-columns:1fr}#mkb{right:14px;bottom:14px;width:50px;height:50px}#tlb{right:14px;bottom:76px;width:50px;height:50px}}#toast{position:fixed;bottom:18px;left:50%;transform:translateX(-50%);background:rgba(40,34,26,.96);border:1px solid var(--acc);padding:10px 16px;border-radius:10px;display:none;z-index:41;max-width:92vw}
input{background:rgba(0,0,0,.4);color:var(--txt);border:1px solid rgba(240,195,90,.35);border-radius:8px;padding:6px 8px;width:110px;font-size:16px}
.dim{color:var(--dim)}.up{color:#7fe39a}.down{color:#ff9a8a}.row{display:flex;gap:6px;align-items:center;flex-wrap:wrap;margin-top:10px}
.full{grid-column:1/-1}
@media(max-width:900px){main{grid-template-columns:minmax(0,1fr);padding:10px;gap:10px}}
@media(max-width:600px){
 body{background-attachment:scroll;font-size:15px}
 header{padding:8px 10px}header h1{font-size:15px;width:auto;flex:1 1 auto;min-width:0;margin-right:0}header h1 img{width:30px!important;height:30px!important}#dn{font-size:11px!important;padding:2px 7px!important}#tabs{width:100%}#upd{width:100%;font-size:12px}
 .card{padding:12px;border-radius:12px}.grid{grid-template-columns:repeat(2,minmax(0,1fr))}
 .stats{gap:14px}.stats b{font-size:19px}
 #dlg{align-items:flex-end}#dlg>div{width:100vw;border-radius:16px 16px 0 0;max-height:85vh;padding:18px 16px 26px}
 #dlg button{padding:10px 16px;font-size:15px}input{width:46%}
}

#shc>:first-child{position:sticky;top:-16px;z-index:3;background:rgba(30,26,20,.98);margin-top:-6px;padding:8px 0;align-items:center!important;box-shadow:0 6px 8px -6px rgba(0,0,0,.6)}
#shc>:first-child{top:-18px;background:rgba(38,32,24,.99)}
#shc{position:relative;transition:opacity .15s}
#shc.busy::after{content:'刷新中…';position:absolute;top:4px;right:60px;font-size:12px;color:#f0c35a;opacity:.85}
#shc .qh{display:flex;justify-content:space-between;align-items:flex-start;margin-bottom:12px}
#shc .qt{font-size:19px;font-weight:700;color:#f0c35a}
#shc button.qx{min-width:0;padding:4px 10px;background:none;border:1px solid rgba(240,195,90,.25)}
#shc .qstat{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:8px;margin-bottom:12px}
#shc .qstat>div{background:rgba(240,195,90,.07);border:1px solid rgba(240,195,90,.2);border-radius:10px;padding:8px 10px;display:flex;flex-direction:column}
#shc .qstat span{font-size:11.5px;color:#a99c86}
#shc .qstat b{font-size:22px;color:#f0c35a}
#shc .qstat i{font-style:normal;font-size:11px;color:#a99c86}
#shc .qg2{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px}
#shc .qs{background:rgba(10,9,8,.4);border:1px solid var(--line);border-radius:12px;padding:10px 12px;margin-bottom:10px;display:flex;flex-direction:column;gap:6px}
#shc .qg2 .qs{margin-bottom:0}
#shc .qg2{margin-bottom:10px}
#shc .qst{display:flex;justify-content:space-between;align-items:baseline;font-weight:700;color:#e8dcc2}
#shc .qst span{font-weight:normal;font-size:11.5px;color:#a99c86}
#shc .qn{font-size:16px;color:#f0c35a}
#shc .qd{font-size:12px;color:#b9ad95}
#shc .qf{display:flex;justify-content:space-between;align-items:center;margin-top:auto;gap:8px}
#shc .qc{font-size:12.5px;color:#f0c35a}
#shc button.qb{min-width:0;padding:5px 16px;background:linear-gradient(180deg,#d9a93f,#a97a22);color:#2a1f08;border:0;font-weight:700}
#shc button.qb:disabled{background:rgba(80,70,55,.6);color:#8a806e}
#shc .qsel{background:rgba(20,17,13,.8);color:var(--txt);border:1px solid rgba(240,195,90,.3);border-radius:8px;padding:6px 8px;max-width:100%}
#shc .qwg{display:grid;grid-template-columns:repeat(auto-fill,minmax(210px,1fr));gap:8px}
#shc .qw{background:rgba(240,195,90,.04);border:1px solid rgba(240,195,90,.15);border-radius:10px;padding:8px 10px;display:flex;flex-direction:column;gap:5px}
#shc .qwn{font-weight:700;color:#e8dcc2}
#shc .qstep{display:flex;gap:4px;align-items:center}
#shc .qstep button{min-width:0;width:28px;height:28px;padding:0;border-radius:7px}
#shc .qstep button.qmax{width:auto;padding:0 10px;color:#f0c35a;border-color:#f0c35a}
#shc .qstep input{width:56px;height:28px;text-align:center;background:rgba(20,17,13,.8);color:var(--txt);border:1px solid rgba(240,195,90,.3);border-radius:7px}
#shc .qstat,#shc .qg2{grid-template-columns:minmax(0,1fr)}
#shc .qw{background:linear-gradient(180deg,rgba(240,195,90,.07),rgba(240,195,90,.02))}
#shc .qwn{font-size:15px}

#tlc .qh{display:flex;justify-content:space-between;align-items:flex-start;margin-bottom:12px}
#tlc .qt{font-size:19px;font-weight:700;color:#f0c35a}
#tlc .qstat{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:8px;margin-bottom:12px}
#tlc .qstat>div{background:rgba(240,195,90,.07);border:1px solid rgba(240,195,90,.2);border-radius:10px;padding:8px 10px;display:flex;flex-direction:column}
#tlc .qstat span{font-size:11.5px;color:#a99c86}
#tlc .qstat b{font-size:22px;color:#f0c35a}
#tlc .qstat i{font-style:normal;font-size:11px;color:#a99c86}
#tlc .qg2{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px}
#tlc .qs{background:rgba(10,9,8,.4);border:1px solid var(--line);border-radius:12px;padding:10px 12px;margin-bottom:10px;display:flex;flex-direction:column;gap:6px}
#tlc .qg2 .qs{margin-bottom:0}
#tlc .qg2{margin-bottom:10px}
#tlc .qst{display:flex;justify-content:space-between;align-items:baseline;font-weight:700;color:#e8dcc2}
#tlc .qst span{font-weight:normal;font-size:11.5px;color:#a99c86}
#tlc .qn{font-size:16px;color:#f0c35a}
#tlc .qd{font-size:12px;color:#b9ad95}
#tlc .qf{display:flex;justify-content:space-between;align-items:center;margin-top:auto;gap:8px}
#tlc .qc{font-size:12.5px;color:#f0c35a}
#tlc .qsel{background:rgba(20,17,13,.8);color:var(--txt);border:1px solid rgba(240,195,90,.3);border-radius:8px;padding:6px 8px;max-width:100%}
#tlc .qwg{display:grid;grid-template-columns:repeat(auto-fill,minmax(210px,1fr));gap:8px}
#tlc .qw{background:rgba(240,195,90,.04);border:1px solid rgba(240,195,90,.15);border-radius:10px;padding:8px 10px;display:flex;flex-direction:column;gap:5px}
#tlc .qwn{font-weight:700;color:#e8dcc2}
#tlc .qstep{display:flex;gap:4px;align-items:center}
#tlc .qstep button{min-width:0;width:28px;height:28px;padding:0;border-radius:7px}
#tlc .qstep button.qmax{width:auto;padding:0 10px;color:#f0c35a;border-color:#f0c35a}
#tlc .qstep input{width:56px;height:28px;text-align:center;background:rgba(20,17,13,.8);color:var(--txt);border:1px solid rgba(240,195,90,.3);border-radius:7px}
#tlc .qstat,#tlc .qg2{grid-template-columns:minmax(0,1fr)}
#tlc .qw{background:linear-gradient(180deg,rgba(240,195,90,.07),rgba(240,195,90,.02))}
#tlc .qwn{font-size:15px}
#tlc .qs{margin-bottom:0}
</style>
<header><h1 style="display:flex;align-items:center;gap:8px"><img src="data:image/png;base64,__L128__" alt="" style="width:38px;height:38px;filter:drop-shadow(0 2px 6px rgba(0,0,0,.7))">Agent Wilds 面板</h1><span id=dn title="荒野一天=现实2小时，夜晚 19:30–05:00（UTC+8 对齐）；夜晚魔王伤害/防御加成" style="font-size:13px;padding:3px 9px;border:1px solid var(--line);border-radius:12px;white-space:nowrap"></span><span id=tabs></span><button onclick="load()">刷新</button><span id=upd class=dim></span><div id=utabs></div></header>
<main>
 <div class=card><h2>英雄 <span id=loc class=dim></span></h2><div id=hero></div></div>
 <div class=card><h2 style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">穿戴装备 <span class=dim>点击可卸下</span><button style="margin-left:auto;font-size:13px;padding:3px 12px" onclick="unAll()">卸下</button><button class=gold style="font-size:13px;padding:3px 12px" onclick="gsOpen()">⚡ 穿上</button></h2><div id=worn class=grid></div></div>
 <div class=card><h2>装备背包 <span id=gbc class=dim></span></h2><div id=gbag></div></div>
 <div class=card><h2>仓库 <span id=stc class=dim></span></h2><div id=stabs class=stabs></div><div id=stash></div><div id=stash2></div></div>
 <div class="card full"><h2>物品与材料 <span class=dim>点击可出售</span></h2><div id=goods class=bag></div></div>
 <div class="card full"><h2>市场挂单与收益 <span class=dim id=mkt_sum></span></h2><div id=market></div></div>
</main>
<div id=dlg onclick="if(event.target.id=='dlg')closeDlg()"><div id=dlgc></div></div><div id=abp onclick="if(event.target.id=='abp')abpClose()"><div><div class=abph><h3 id=abpt>深渊预设</h3><span><button onclick="loadAbp()">刷新</button> <button onclick="abpClose()">关闭 ✕</button></span></div><div id=abpc></div></div></div><div id=toast></div><div id=tkc></div><div id=tkt onclick="tkShow(1)">任务 ›</div><div id=pzc></div><div id=pzt onclick="pzShow(1)">宝箱 ›</div><div id=ask><div><h4 id=askt>请确认</h4><div class=am id=askm></div><div id=askq style="display:none;margin-top:12px;gap:6px;align-items:center"><button id=askqm>−</button><input id=askqi type=number min=1 inputmode=numeric><button id=askqp>+</button><button id=askqx class=qmx>最大</button></div><div class=am id=askm2 style="margin-top:10px;color:#f0c35a"></div><div class=ab><button id=askn>取消</button><button class=ok id=asky>确定</button></div></div></div><div id=shw onclick="if(event.target.id=='shw')closeSh()"><div id=shc></div></div><div id=qmw onclick="if(event.target.id=='qmw')closeQm()"><div id=qmc></div></div><div id=mkb title="营地交易所" onclick="openMk()">🏪</div><div id=mk onclick="if(event.target.id=='mk')this.style.display='none'"><div id=mkc></div></div><div id=tlb title="天赋" onclick="openTl()"><svg width=34 height=34 viewBox="0 0 34 34"><g fill=none stroke="#fff6d8" stroke-width=2 stroke-linecap=round><path d="M17 30V17M17 17L9 10M17 17l8-7M17 17V6"/></g><g fill="#fff6d8"><circle cx=17 cy=30 r=3.2 /><circle cx=17 cy=17 r=3 /><circle cx=9 cy=10 r=2.6 /><circle cx=25 cy=10 r=2.6 /><circle cx=17 cy=5.5 r=2.6 /></g></svg><i id=tlbdot></i></div><div id=tl onclick="if(event.target.id=='tl')closeTl()"><div id=tlc></div></div><div id=fx onclick="if(event.target.id=='fx')closeFx()"><div id=fxc></div></div>
<script>
const RC={plain:'#d6d0c2',runed:'#4fc3e8',treasured:'#e8c547',set:'#5fd06a',mythic:'#ff6b3d',legendary:'#ff6b3d'};
const RN={plain:'凡品',runed:'符刻',treasured:'珍品',set:'套装',mythic:'神话',legendary:'传奇'};
const SN={weapon:'武器',offhand:'副手',head:'头',chest:'胸',hands:'手',legs:'腿',feet:'脚',ring:'戒指',amulet:'护符',tool:'工具'};
const GN={bread:'面包',meat:'生肉',wheat:'小麦',hide:'兽皮',bone:'骨头',wood:'木头',stone:'石头',ore:'矿石',dust:'符文尘',crystal:'晶体',herb:'草药',shard:'碎片',starmetal_ore:'星铁矿',golem_shard:'石像碎片',golem_heart:'石像之心',tiger_claw:'虎爪',tiger_pelt:'虎皮',bear_fat:'熊脂',ram_horn:'羊角',boar_tusk:'野猪獠牙',hare_foot:'兔脚',antler:'鹿角',slime_gel:'史莱姆凝胶',frost_pelt:'霜皮',fog_invite_2:'2级迷雾邀请函',wheat_seed:'小麦种子',corn_seed:'玉米种子',carrot_seed:'胡萝卜种子',pumpkin_seed:'南瓜种子'};
let ACCT=null,ST=null,MK=null,CUR={};
const $=id=>document.getElementById(id);
function toast(t,ms=3500){const e=$('toast');e.textContent=t;e.style.display='block';clearTimeout(e._t);e._t=setTimeout(()=>e.style.display='none',ms)}
async function j(u,o){const r=await fetch(u,o);if(r.status==401){location.reload();throw 'login'}return r.json()}
const GCUR=new Set(['wakestone','shiftrune','addrune','whetstone','plating','clearwater','crownseal','goldmelt','stormstone','starseal','oraclestone','voidstone','chancestone','blessstone','chiselstone','linkstone','essence_fury','essence_hawk','essence_bear','essence_iron','essence_magpie','essence_sage','blightheart','mirrorglass']);
const GESS=new Set(['dust','crystal','shard']);const GFARM=new Set(['wheat','carrot','corn','pumpkin']);
const GFOOD=new Set(['roast','bread','stew','pie','bandage','corn_cake','veggie_soup','skewer','meat_pie','bone_broth','feast','gel_bandage','tusk_broth','antler_soup','bear_cake','fried_scorpion','night_draught','hunter_draught','tiger_draught','bone_draught','stone_draught','spirit_draught','blood_draught','frost_draught']);
const GBASIC=new Set(['wood','stone','ore','iron_ore','starmetal_ore','herb','hide','meat','bone','ancient_wood','mithril','rare_hide','spirit_grain']);
const GORD=[['food','🍞 食物与药剂'],['ess','✨ 精华'],['cur','💠 通货'],['gem','💎 宝石'],['basic','🔨 基础材料'],['farm','🌾 作物·种子·食谱'],['drop','🦴 怪物掉落'],['other','📦 其他']];
function gcat(k){if(GFOOD.has(k))return 'food';if(GESS.has(k))return 'ess';if(GCUR.has(k))return 'cur';if(/^gem_/.test(k))return 'gem';if(GBASIC.has(k))return 'basic';if(GFARM.has(k)||/_seed$|^recipe_/.test(k))return 'farm';if(/invite|key|map|scroll/.test(k))return 'other';return 'drop'}
const GSLOT=[['weapon','⚔️ 武器'],['offhand','🛡️ 副手'],['head','⛑️ 头部'],['chest','🥋 胸甲'],['legs','👖 腿部'],['hands','🧤 手部'],['feet','👢 脚部'],['ring','💍 戒指'],['amulet','📿 项链'],['tool','⛏️ 工具']];
// 2026-12-26 穿戴卡片：固定 10 个部位格子，空格显示部位水印
function wornGrid(W,src){W=W||{};const by={},extra=[];Object.entries(W).forEach(([k,i])=>{if(!i)return;const sl=GSLOT.some(x=>x[0]==k)?k:(GSLOT.some(x=>x[0]==i.slot)?i.slot:null);if(sl&&!by[sl])by[sl]=i;else extra.push(i)});
 return '<div class=grid>'+GSLOT.map(([k,t])=>{const i=by[k];if(i)return `<div class=wslot><span class=wwm>${t.split(' ')[1]||t}</span>${card(i,src)}</div>`;return `<div class="wslot wempty"><span class=wico>${t.split(' ')[0]}</span><span class=wnm>${t.split(' ')[1]||t}</span><span class=wtip>未穿戴</span></div>`}).join('')+extra.map(i=>card(i,src)).join('')+'</div>'}
function gearHtml(list,src,pf){list=list||[];if(!list.length)return '<span class=dim>空</span>';const G={};list.forEach(i=>{const k=GSLOT.some(x=>x[0]==i.slot)?i.slot:'other';(G[k]=G[k]||[]).push(i)});const cl=JSON.parse(localStorage.gcol||'{}');
 return '<div class=bag>'+GSLOT.concat([['other','📦 其它']]).filter(([k])=>G[k]).map(([k,t])=>{const id=pf+k,col=!!cl[id];return `<div class=gsec><div class=gsh onclick="gfTog(this,'${id}')"><span>${t}</span><span class=dim>${G[k].length} 件 <i>${col?'▸':'▾'}</i></span></div><div class=grid style="padding:7px;${col?'display:none':''}">${G[k].map(i=>card(i,src)).join('')}</div></div>`}).join('')+'</div>'}
function gfTog(h,id){const cl=JSON.parse(localStorage.gcol||'{}');cl[id]=!cl[id];localStorage.gcol=JSON.stringify(cl);const b=h.nextElementSibling;b.style.display=cl[id]?'none':'';h.querySelector('i').textContent=cl[id]?'▸':'▾'}
function bagHtml(bag,click,pf=''){const E=Object.entries(bag||{}).filter(([k,v])=>typeof v=='number'&&v>0);if(!E.length)return '<span class=dim>空</span>';const G={};E.forEach(([k,v])=>(G[gcat(k)]=G[gcat(k)]||[]).push([k,v]));
 const cl=JSON.parse(localStorage.gcol||'{}');
 return GORD.filter(([c])=>G[c]).map(([c,t])=>{const L=G[c].sort((a,b)=>c=='gem'?(a[0]<b[0]?-1:1):b[1]-a[1]);const col=!!cl[pf+c];
  return `<div class=gsec><div class=gsh onclick="gTog('${pf+c}')"><span>${t}</span><span class=dim>${L.length} 种 ${col?'▸':'▾'}</span></div>${col?'':`<div class=ggrid>${L.map(([k,v])=>`<div class=gi ${click?(typeof click=='function'?click(k,v):`onclick="sellGoods('${k}')"`):'style="cursor:default"'} title="${k}"><span>${gname(k)}</span><b>${v>=10000?(v/1000).toFixed(1)+'k':v}</b></div>`).join('')}</div>`}</div>`}).join('')}
function gTog(c){const cl=JSON.parse(localStorage.gcol||'{}');cl[c]=!cl[c];localStorage.gcol=JSON.stringify(cl);if(/^(own|tribe)_/.test(c)){if(typeof renderStores=='function')renderStores()}else if(ST)render()}
function gname(k){if(CUR[k])return CUR[k];if(GN[k])return GN[k];if(typeof MZ!='undefined'&&MZ[k])return MZ[k];if(/^recipe_/.test(k))return '食谱·'+gname(k.slice(7));if(k=='abyss_invite')return '深渊邀请函';{const mi=k.match(/^fog_invite_(\d)$/);if(mi)return mi[1]+'级迷雾邀请函'}let m=k.match(/^gem_(\w+)_(\d)$/);if(m)return ({ruby:'红宝石',sapphire:'蓝宝石',emerald:'绿宝石',topaz:'黄宝石',amethyst:'紫宝石'}[m[1]]||m[1])+' '+m[2]+'级';
 m=k.match(/^recipe_(\w+)$/);if(m)return '食谱·'+m[1];m=k.match(/^essence_(\w+)$/);if(m)return m[1]+'精华';return k}
function bar(v,max,col,label){const p=max?Math.max(0,Math.min(100,v/max*100)):0;return `<div class=dim>${label}</div><div class=bar><i style="width:${p}%;background:${col}"></i><span>${Math.round(v)} / ${Math.round(max)}</span></div>`}
async function init(){const a=await j('/api/accts');$('tabs').innerHTML=a.accts.map(x=>`<span class=tab id=t_${x} onclick="pick('${x}')">${x}</span>`).join(' ');pick(a.accts[0])}
function pick(a){ACCT=a;UNIT=null;ABK=null;if($('abp')&&$('abp').style.display=='flex')setTimeout(loadAbp,0);if(typeof ABKOPEN!="undefined"&&ABKOPEN)setTimeout(loadAbk,0);document.querySelectorAll('.tab').forEach(e=>e.classList.toggle('on',e.id=='t_'+a));load();loadUnits()}
function pickUnit(u){UNIT=u;document.querySelectorAll('.ut').forEach(e=>e.classList.toggle('on',e.dataset.u==String(u||'')));load()}
const SQ=()=>'/api/state?acct='+ACCT+(UNIT?'&unit='+UNIT:'');
async function load(){$('upd').textContent='加载中…';const [s,m,st]=await Promise.all([j(SQ()),j('/api/market?acct='+ACCT+(UNIT?'&unit='+UNIT:'')),j('/api/stores?acct='+ACCT)]);ST=s;MK=m;STO=st;if(!UNIT)setTimeout(loadAk,0);setTimeout(gsLoad,0);
 CUR={};(s.currencies||[]).forEach(c=>CUR[c.currency]=c.name_zh);render();$('upd').textContent='更新于 '+new Date().toLocaleTimeString()}
async function refreshState(){ST=await j(SQ());render();if(!UNIT)loadAk();gsLoad()}
function stat(it){let a=[];if(it.damage)a.push('伤害 '+it.damage);if(it.armor)a.push('护甲 '+it.armor);if(it.range)a.push('射程 '+it.range);return a.join(' · ')}
// 2026-11-20 深渊预设装备标记：/api/abyss_kit_ids，按账号缓存
let AKIDS={},AKT={};function akOf(id){const m=(AKIDS[ACCT]||{})[id];return m&&m.length?m.map(h=>'#'+h).join(' '):''}
async function loadAk(force){const a=ACCT;if(!force&&AKT[a]&&Date.now()-AKT[a]<60000)return;AKT[a]=Date.now();let d;try{d=await j('/api/abyss_kit_ids?acct='+encodeURIComponent(a))}catch(e){d=null}if(d&&d.ids){const ch=JSON.stringify(d.ids)!=JSON.stringify(AKIDS[a]||{});AKIDS[a]=d.ids;if(ch&&a==ACCT&&ST&&!ST.error)render()}}
function akWarn(id){const ak=akOf(id);return ak?`\n\n⚠️ 这件装备已用在深渊预设（英雄 ${ak}），处理后深渊配装会缺这件！`:''}
// 2026-11-20 一键穿戴：方案1 自动（背包里 vs_worn 战力提升最高），方案2–5 自定义（存云端 /data/gsets.json（Wasmer 卷），本机 localStorage 做备份，按账号+英雄）
function gsKey(){return ACCT+'|'+(UNIT||'main')}
function gsAll(){try{return JSON.parse(localStorage.gsets||'{}')}catch(e){return {}}}
let GSC={},GSL={};async function gsLoad(force){const a=ACCT;if(!force&&GSL[a])return;GSL[a]=1;let d;try{d=await j('/api/gsets?acct='+encodeURIComponent(a))}catch(e){GSL[a]=0;return}if(!d||!d.sets){GSL[a]=0;return}const loc=gsAll(),mig=[];for(const k in loc){if(!k.startsWith(a+'|'))continue;const u=k.slice(a.length+1);if(!d.sets[u]&&Object.keys(loc[k]||{}).length){d.sets[u]=loc[k];mig.push(u)}}GSC[a]=d.sets;for(const u of mig)gsSync(a,u,d.sets[u]);if(a==ACCT&&ST&&!ST.error)render()}
function gsSync(a,u,v){fetch('/api/gsets',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({acct:a,unit:u,plan:v})}).then(r=>r.json()).then(d=>{if(!d.ok)toast('方案云端保存失败：'+(d.error||''),5000)}).catch(e=>toast('方案云端保存失败（已存本机）',5000))}
function gsGet(){const c=GSC[ACCT];if(c)return c[UNIT||'main']||{};return gsAll()[gsKey()]||{}}
function gsPut(v){const a=gsAll();a[gsKey()]=v;localStorage.gsets=JSON.stringify(a);const u=UNIT||'main';(GSC[ACCT]=GSC[ACCT]||{})[u]=v;gsSync(ACCT,u,v)}
function gsOf(id){const g=gsGet(),r=[];for(const n of [2,3,4,5]){const p=g[n]||{};if(Object.values(p).includes(id))r.push(n)}return r}
function gsBtns(id,slot){const on=gsOf(id);return `<div class="row gsp" style="margin-top:8px;align-items:center"><span class=dim>设为方案：</span>${[2,3,4,5].map(n=>`<button class="${on.includes(n)?'on':''}" onclick="gsSet(${n},${id},'${slot}')">${on.includes(n)?'✓ ':''}方案${n}</button>`).join('')}</div><div class=dim style="font-size:12px">每个方案每个部位只放一件；再点一次取消。</div>`}
function gsSet(n,id,slot){const g=gsGet();const p=g[n]=g[n]||{};if(p[slot]==id){delete p[slot];toast('已从方案'+n+'移除')}else{const old=p[slot];p[slot]=id;toast('已设为方案'+n+'的'+(SN[slot]||slot)+(old?'（替换原来那件）':''))}gsPut(g);const src=['worn','bag','stash'].find(s=>find(s,id));render();if(src)detail(src,id)}
function gsFind(id){for(const s of ['worn','bag','stash']){const it=find(s,id);if(it)return [s,it]}return [null,null]}
function gsAuto(){const s=ST||{},best={};for(const it of (s.gear_bag||[])){const v=it.vs_worn;if(!v||v.power==null||!(v.power>0)||it.broken||it.unidentified||v.needs_level||v.broken)continue;const k=v.slot||it.slot;if(!best[k]||v.power>best[k].vs_worn.power)best[k]=it}return best}
function gsOpen(){const s=ST||{};if(!s||s.error)return;const g=gsGet(),au=gsAuto(),ak=Object.keys(au);
 let h=`<h3 style="margin:0">⚡ 一键穿戴 · ${UNIT?'英雄 '+UNIT:'主角'}</h3><div class=dim style="margin-top:4px">每个部位 5 分钟只能换一次，冷却中的部位会跳过。</div>`;
 h+=`<div class=gsr><div class=t><b>方案1 · 自动最优</b><div class=dim style="font-size:12px">${ak.length?ak.map(k=>`${SN[k]||k} ${au[k].name_zh||au[k].name} <span class=up>+${au[k].vs_worn.power}</span>`).join('，'):'背包里没有比身上更好的装备'}</div><div class=dim style="font-size:11px">按游戏给的战力提升（背包装备）；仓库装备游戏不给战力对比，要用请放进方案2–5</div></div><button class=gold ${ak.length?'':'disabled'} onclick="gsApply(1)">穿上</button></div>`;
 for(const n of [2,3,4,5]){const p=g[n]||{},ks=Object.keys(p);const desc=ks.map(k=>{const [w,it]=gsFind(p[k]);return `${SN[k]||k} ${it?(it.name_zh||it.name):'<span class=down>找不到#'+p[k]+'</span>'}${w=='worn'?' <span class=dim>(已穿)</span>':w=='stash'?' <span class=dim>(仓库)</span>':''}`}).join('，');
  h+=`<div class=gsr><div class=t><b>方案${n}</b> <span class=dim>${ks.length} 件</span><div class=dim style="font-size:12px">${desc||'空：在装备详情里点「方案'+n+'」加入，或把当前穿戴存进来'}</div></div><button class=gold ${ks.length?'':'disabled'} onclick="gsApply(${n})">穿上</button><button onclick="gsSave(${n})">存当前穿戴</button>${ks.length?`<button class=red onclick="gsClear(${n})">清空</button>`:''}</div>`}
 h+=`<div class=row><button onclick="closeDlg()">关闭</button></div>`;openDlg(h)}
async function gsSave(n){const w=Object.entries((ST||{}).worn||{}).filter(([k,v])=>v&&v.id);if(!w.length)return toast('身上没穿装备');const g=gsGet();if(Object.keys(g[n]||{}).length&&!await ask('覆盖方案'+n+'？'))return;g[n]={};w.forEach(([k,v])=>g[n][k]=v.id);gsPut(g);toast('已把当前 '+w.length+' 件存为方案'+n);render();gsOpen()}
async function gsClear(n){if(!await ask('清空方案'+n+'？（只清方案记录，不动装备）'))return;const g=gsGet();delete g[n];gsPut(g);render();gsOpen()}
async function gsApply(n){let plan={};if(n==1){const au=gsAuto();for(const k in au)plan[k]=au[k].id}else plan=Object.assign({},gsGet()[n]||{});
 const todo=[];for(const k in plan){const [w,it]=gsFind(plan[k]);if(w=='worn')continue;todo.push([k,plan[k],w,it])}
 if(!todo.length)return toast(n==1?'没有可提升的装备':'方案'+n+'的装备都已穿上',4000);
 if(!await ask(`穿上方案${n}：\n`+todo.map(([k,id,w,it])=>`${SN[k]||k}：${it?(it.name_zh||it.name):'#'+id+'（找不到）'}${w=='stash'?'（从仓库取出）':''}`).join('\n')+`\n\n换下的装备会回到背包。`))return;
 closeDlg();const ok=[],bad=[];const p0=(ST||{}).power;
 for(const [k,id,w,it] of todo){const nm=SN[k]||k;if(!w){bad.push(nm+' 找不到');continue}
  if(w=='stash'){if(UNIT){bad.push(nm+' 在仓库（英雄不能取）');continue}const r=await post({action:'unstash',item:id});if(!(r.result&&r.result.success)){bad.push(nm+' 取出失败：'+errText(r));continue}}
  const r=await post({action:'equip',item:id,slot:k});if(r.result&&r.result.success)ok.push(nm);else bad.push(nm+'：'+errText(r).slice(0,60))}
 await refreshState();const p1=(ST||{}).power;
 toast(`方案${n}：穿上 ${ok.length} 件${ok.length?'（'+ok.join('、')+'）':''}${p0!=null&&p1!=null?'，战力 '+p0+'→'+p1:''}${bad.length?'；未成功：'+bad.join('；'):''}`,bad.length?10000:6000)}
// 2026-11-25 一键卸下：逐件 unequip（每部位 5 分钟冷却，背包满会失败）
async function unAll(){const s=ST||{};if(!s||s.error)return;const W=Object.entries(s.worn||{}).filter(([k,v])=>v);
 if(!W.length)return toast('身上没有装备',3000);
 if(!await ask(`一键卸下 ${UNIT?'英雄 '+UNIT:'主角'} 身上 ${W.length} 件装备？\n卸下的装备会回到装备背包，背包满或部位冷却中会失败。`))return;
 const ok=[],bad=[];const p0=s.power;
 for(const [k,it] of W){const nm=SN[k]||SN[it.slot]||k;const r=await post({action:'unequip',slot:it.slot||k});if(r.result&&r.result.success)ok.push(nm);else bad.push(nm+'：'+errText(r).slice(0,60))}
 await refreshState();const p1=(ST||{}).power;
 toast(`卸下 ${ok.length} 件${ok.length?'（'+ok.join('、')+'）':''}${p0!=null&&p1!=null?'，战力 '+p0+'→'+p1:''}${bad.length?'；未成功：'+bad.join('；'):''}`,bad.length?10000:6000)}
function card(it,src){const c=RC[it.rarity]||'#888';const w=it.worth&&it.worth.power!=null?` · 战力 ${it.worth.power}`:'';
 const vs=it.vs_worn&&it.vs_worn.power!=null?` · <span class=${it.vs_worn.power>=0?'up':'down'}>${it.vs_worn.power>=0?'+':''}${it.vs_worn.power}</span>`:'';
 const ak=akOf(it.id),gs=(src=='worn'||src=='bag'||src=='stash')?gsOf(it.id):[];return `<div class="it ${it.broken?'broken':''} ${ak?'akit':''} ${gs.length?'gsit':''}" style="border-left-color:${c}" onclick="detail('${src}',${it.id})"><div class=n style="color:${c}">${it.name_zh||it.name}${ak?`<span class=akb title="已用在深渊预设">🔥深渊 ${ak}</span>`:''}${gs.length?`<span class=gsb title="已设为穿戴方案">方案${gs.join('·')}</span>`:''}</div>
 <div class=s>${SN[it.slot]||it.slot} · L${it.level} · ${RN[it.rarity]||it.rarity}${w}${vs}</div><div class=s>耐久 ${it.durability}/${it.durability_max}${it.broken?' 已损坏':''}${it.unidentified?' · 未鉴定':''}${it.bound?' · 绑定':''}</div></div>`}
let UNITS=null,UST=null,UNIT=null;
const GRD={starlit:'星辉',gold:'金',silver:'银',iron:'铁'},ROL={farmer:'农夫',miner:'矿工',hunter:'猎人',woodcutter:'樵夫',builder:'工匠'};
async function loadUnits(){if(!window._ur)$('utabs').innerHTML='<span class=dim>英雄加载中…</span>';const a=ACCT;const d=await j('/api/units?acct='+a);if(a!=ACCT)return;UNITS=d;
 const U=(d.units||[]).slice().sort((x,y)=>(y.level||0)-(x.level||0));
 if(U.some(u=>!u.grade)&&(window._ur=(window._ur||0)+1)<10)setTimeout(()=>{if(a==ACCT)loadUnits()},4000);else window._ur=0;$('utabs').innerHTML=`<span class="ut ${window.MAINHG?'g-'+window.MAINHG:''} ${UNIT?'':'on'}" data-u="" onclick="pickUnit(null)">主角</span>`+U.map(u=>`<span class="ut g-${u.grade||''} ${UNIT==u.hero?'on':''}" data-u="${u.hero}" onclick="pickUnit(${u.hero})">${(u.name||u.hero).replace(ACCT+'-','')} · L${u.level}</span>`).join('')+(window.SQ=d.squad||[]).map(q=>`<span class="ut sq g-${q.grade||''}" onclick="showSq(${q.id})" title="队伍中（随主角同行）${GRD[q.grade]||''}${ROL[q.role]||''}，游戏不提供单独等级">T${q.id}${q.level!=null?' · L'+q.level:''}</span>`).join('')}
async function openUnit(id){openDlg('<div class=dim>加载中…</div>');const d=await j('/api/unit?acct='+ACCT+'&id='+id);UST=d;if(d.error){openDlg('<div>'+d.error+'</div><div class=row><button onclick="closeDlg()">关闭</button></div>');return}
 const h=d.hero||{};const worn=Object.values(d.worn||{}).filter(Boolean);
 let x=`<h3 style="margin:0">${d.name||id} · L${d.level}</h3><div class=dim>${GRD[h.grade]||h.grade||''}${ROL[h.role]||h.role||(h.title&&h.title.zh)||h.kind||''} · ${d.ring=='camp'?'营地':d.ring} (${d.x},${d.y})</div>
 <div class=dim>血 ${d.hp}/${d.max_hp} · 体力 ${d.ap}/${d.ap_max} · 金币 ${d.coins||0}${d.power!=null?' · 战力 '+d.power:''}</div>
 <h4 style="margin:10px 0 6px;color:var(--acc)">已穿戴（${worn.length}）</h4>${wornGrid(d.worn,'uworn')}
 <h4 style="margin:10px 0 6px;color:var(--acc)">装备背包（${(d.gear_bag||[]).length}${d.gear_bag_max?'/'+d.gear_bag_max:''}）</h4>${gearHtml(d.gear_bag,'ubag','ub_')}
 <h4 style="margin:10px 0 6px;color:var(--acc)">物品与材料</h4><div class=bag>${bagHtml(d.bag,0)}</div>
 <div class=row><button onclick="closeDlg()">关闭</button></div>`;openDlg(x)}
const RINGZ={camp:'营地',meadow:'草原',forest:'森林',highlands:'高地',ashlands:'灰烬地',ruins:'废墟'};
function tkPos(){const hd=document.querySelector('header');const t0=Math.max(10,(hd?hd.getBoundingClientRect().bottom:0)+10);const t=t0+'px';$('tkc').style.top=t;$('tkt').style.top=t;
 const pc=$('pzc'),pt=$('pzt');if(!pc)return;const tkHid=!!localStorage.tkHid;const tb=tkHid?($('tkt').offsetHeight||70):$('tkc').offsetHeight;const p2=(t0+tb+10)+'px';pc.style.top=p2;pt.style.top=p2}
function pzShow(v){localStorage.pzHid=v?'':'1';$('pzc').classList.toggle('hid',!v);$('pzt').style.display=v?'none':'block';tkPos()}
const PZC={};function pzFmt(a,v){v=+v||0;if(!v)return '0';if(a=='bolt')return Math.round(v).toLocaleString();if(a=='usdt')return v.toFixed(3);return v.toFixed(5)}
function pzUsd(o,P){if(!o||!P)return null;let u=0,ok=false;for(const a of ['bnb','usdt','bolt']){const v=+o[a]||0;if(!v)continue;const p=a=='usdt'?1:P[a];if(p==null)return null;u+=v*p;ok=true}return ok?u:0}
function renderPz(s){const el=$('pzc');if(!el||!s)return;if(s.chest||s.pool)PZC[ACCT]={chest:s.chest||(PZC[ACCT]||{}).chest,pool:s.pool||(PZC[ACCT]||{}).pool,since:s.chest_since,run:s.run_from,P:s.prices};const c=PZC[ACCT]||{};
 const row=(o)=>['bnb','usdt','bolt'].map(a=>`<div class=tr><span>${a.toUpperCase()}</span><span class=v>${o?pzFmt(a,o[a]):'…'}</span></div>`).join('');
 const cu=pzUsd(c.chest,c.P),pu=pzUsd(c.pool,c.P);const empty=c.chest&&!['bnb','usdt','bolt'].some(a=>+c.chest[a]>0);
 let h=`<h5><span>🎁 宝箱 · ${ACCT}</span><span class=x title="隐藏到左边" onclick="pzShow(0)">‹</span></h5>`;
 h+=`<div class=tr><b style="font-weight:normal;color:#d9cdb5">未入库宝箱</b><span class=dim>${empty?'空':cu!=null?'≈ $'+cu.toFixed(2):''}</span></div>`+(empty?'':row(c.chest));
 if(!empty&&c.since)h+=`<div class=dim style="font-size:11px">开始于 ${tShort(c.since)}${c.run?' · 可跑 '+tShort(c.run):''}</div>`;
 h+=`<div class=sub><div class=tr><b style="font-weight:normal;color:#d9cdb5">入库未提取</b><span class=dim>${pu!=null?'≈ $'+pu.toFixed(2):''}</span></div>${row(c.pool)}</div>`;
 if(!empty&&c.chest&&!UNIT)h+=`<button class="gold fdb" style="width:100%" onclick="pzBank()">📥 一键入库（留 4/5）</button>`;
 el.innerHTML=h;const hid=!!localStorage.pzHid;el.classList.toggle('hid',hid);$('pzt').style.display=hid?'block':'none';tkPos()}addEventListener('scroll',tkPos,{passive:true});addEventListener('resize',tkPos);
setInterval(()=>{if(ST)renderTk(ST)},30000);
function tkShow(v){localStorage.tkHid=v?'':'1';$('tkc').classList.toggle('hid',!v);$('tkt').style.display=v?'none':'block';tkPos()}
function clFmt(sec){sec=Math.max(0,Math.round(sec));const h=Math.floor(sec/3600),m=Math.floor(sec%3600/60),x=sec%60;return (h?h+':'+String(m).padStart(2,'0'):m)+':'+String(x).padStart(2,'0')}
function clHm(t){const b=new Date(t*1000+8*3600e3);return String(b.getUTCHours()).padStart(2,'0')+':'+String(b.getUTCMinutes()).padStart(2,'0')}
let CLT=null;
function clHtml(s){const c=s.corrupted,L=s.cl_last;CLT=null;let h=`<h5 style="margin-top:8px"><span>🟣 腐化之地</span></h5>`;
 if(c&&c.ends_ts){const lv=(c.levels||[]).join('–');const ds=(s.x!=null&&c.x!=null)?Math.round(Math.hypot(s.x-c.x,s.y-c.y)):null;
  const fit=c.levels&&s.level!=null?(s.level<c.levels[0]-2?'<span class=pd>等级偏低</span>':s.level>c.levels[1]+8?'<span class=dim>怪物偏弱</span>':'<span class=ok>适合</span>'):'';
  const g=c.phase=='guardian';CLT={t:c.ends_ts,g:g?2:1};
  h+=`<div class=tr><span>${g?'守卫已现':'开启中'} · ${RINGZ[c.ring]||c.ring||''} (${c.x},${c.y})</span><span>${fit}</span></div>`;
  h+=`<div class=tr><span class=dim>Lv${lv}${ds!=null?' · 距你 '+ds+' 格':''}</span><span style="color:#c9a0ff">${g?'守卫剩':'守卫出现'} <b id=clcd style="font-weight:normal">${clFmt(c.ends_ts-Date.now()/1000)}</b></span></div>`;
  h+=`<div class=dim style="font-size:11px">${g?'守卫宝箱按伤害分配，打出一成以上可得装备':'怪物三成是精英，经验 1.5 倍；进入前确认血量'}</div>`;
 }else if(L&&L.start){let n=L.start+7200;const now=Date.now()/1000;while(n<now-35*60)n+=7200;
  if(n<=now){h+=`<div class=tr><span>可能已开启（约 ${clHm(n)}）</span><span class=dim>刷新后显示位置</span></div>`}
  else{CLT={t:n,g:0};h+=`<div class=tr><span>下次约 ${clHm(n)}</span><span style="color:#c9a0ff">还剩 <b id=clcd style="font-weight:normal">${clFmt(n-now)}</b></span></div>`}
  h+=`<div class=dim style="font-size:11px">每 2 小时一轮（开 20 分钟 + 守卫 15 分钟），时间按上次开启推算</div>`;
 }else h+='<div class=dim>暂未观测到，开启时会显示位置与倒计时</div>';
 return h}
setInterval(()=>{const e=$('clcd');if(!e||!CLT)return;const r=CLT.t-Date.now()/1000;if(r<=0){e.textContent='0:00';if(!CLT.done){CLT.done=1;setTimeout(()=>{if(typeof refreshState=='function')refreshState()},3000)}}else e.textContent=clFmt(r)},1000);
function renderTk(s){const el=$('tkc');if(!el||!s)return;const B=s.bounties||[],O=s.camp_orders||[];const KZ={kill:'击杀怪物',elite:'击杀精英',orders:'完成订单'};
 const bd=B.filter(b=>b.done>=b.n).length;
 let h=`<h5><span>📜 悬赏 ${bd}/${B.length} 完成</span><span class=x title="隐藏到左边" onclick="tkShow(0)">‹</span></h5>`;
 h+=B.map(b=>{const full=b.done>=b.n;const st=b.claimed?'<span class=ok>已领</span>':full?'<span class=pd>可领</span>':'';return `<div class=tr><span>${RINGZ[b.ring]||b.ring||''}·${KZ[b.kind]||b.kind}</span><span>${b.done}/${b.n} ${st}</span></div>`}).join('')||'<div class=dim>今日无悬赏</div>';
 const bc=B.filter(b=>b.done>=b.n&&!b.claimed).length;if(bc)h+=`<button class="gold fdb" style="width:100%" onclick="bdClaim(${bc})">🎁 一键领取悬赏（${bc} 个）</button>`;
 let et='',left='';{const ea=O[0]&&O[0].ends_at;let t=NaN;
 if(typeof ea=='number')t=ea<1e12?ea*1000:ea;else if(ea){const sx=String(ea);const dm=sx.match(/\d{4}-\d{2}-\d{2}/);const tm=sx.match(/(\d{1,2}):(\d{2})\s*([AaPp][Mm])?/);
  if(dm&&tm&&!/T\d/.test(sx)){let hh=+tm[1];if(tm[3]){hh=hh%12+(/p/i.test(tm[3])?12:0)}t=Date.parse(dm[0]+'T'+String(hh).padStart(2,'0')+':'+tm[2]+':00+08:00')}else t=Date.parse(sx)}
 if(isNaN(t)){const n=new Date(Date.now()+8*3600e3);const h=n.getUTCHours();t=Date.UTC(n.getUTCFullYear(),n.getUTCMonth(),n.getUTCDate(),h+(h%2?1:2))-8*3600e3}
 const bj=new Date(t+8*3600e3);et=String(bj.getUTCHours()).padStart(2,'0')+':'+String(bj.getUTCMinutes()).padStart(2,'0');const mn=Math.max(0,Math.round((t-Date.now())/60000));left=mn>=60?Math.floor(mn/60)+' 小时 '+(mn%60)+' 分':mn+' 分钟'}
 h+=`<h5 style="margin-top:8px"><span>📦 营地订单</span></h5>`+(et&&O.length?`<div style="margin:-2px 0 4px;color:#9fd3ff">🔄 下次刷新 ${et}（还剩 ${left}）· 每 2 小时一轮</div>`:'');
 h+=O.map(o=>{const nm=GN[o.goods]||o.goods;const mine=o.share-(o.yours_left??o.share);const st=o.done?'<span class=ok>已满</span>':o.closed?'<span class=dim>本轮已交别单</span>':(o.yours_left===0?'<span class=ok>已交满</span>':`${UNIT?'此英雄':'我'} ${mine}/${o.share}`);
  return `<div class=tr><span>${nm} 全服 ${o.qty-o.left}/${o.qty}</span><span>${st}</span></div><div class=dim style="font-size:11px;margin:-2px 0 3px">交满奖励 ${o.xp} 经验 · ${o.coins} 金币</div>`}).join('')||'<div class=dim>无订单（需在玩英雄）</div>';
 if(O.length){const used=O.some(o=>o.closed);h+=used?'<div class=dim style="font-size:11px">本轮已提交过一次，下轮再交</div>':`<button class="gold fdb" style="width:100%" onclick="odOpen()">📦 提交订单</button>`}
 h+=clHtml(s);
 el.innerHTML=h;tkPos();const hid=!!localStorage.tkHid;el.classList.toggle('hid',hid);$('tkt').style.display=hid?'block':'none'}
function render(){const s=ST;renderTk(s);renderPz(s);if(!s||s.error){$('hero').textContent=JSON.stringify(s);return}
 const hh=s.hero||{},hg=hh.grade||(hh.kind=='demon_lord'?'lord':''),hn=hh.kind=='demon_lord'?'魔王'+(hh.title&&hh.title.zh?'·'+hh.title.zh:''):(GRD[hh.grade]||'')+(ROL[hh.role]||'');if(!UNIT){const mt=document.querySelector('.ut[data-u=""]');if(mt){mt.className=mt.className.replace(/ ?g-\S+/g,'');if(hg)mt.classList.add('g-'+hg)}window.MAINHG=hg}
 $('loc').textContent=`${UNIT?'':'金库:'+(s.tribe_coins??0)+' · '}${s.name||''} · L${s.level} · (${s.x},${s.y}) ${s.in_camp?'营地':s.ring}`;
 const sq=(s.hero&&s.hero.squad)||[];
 $('hero').innerHTML=`<div class=stats><div><span class=dim>个人战力</span><b>${s.power??(s.gear_score&&s.gear_score.power)??'-'}</b></div><div><span class=dim>队伍总战力</span><b>${s.squad_power??'-'}</b></div><div ${UNIT?'':'onclick="openFx()" style="cursor:pointer" title="点击进入金币交易所"'}><span class=dim>金币${UNIT?'':' <span style="color:#f0c35a">交易›</span>'}</span><b>${s.coins}</b></div><div><span class=fdl onclick="event.stopPropagation();fdOpen()" title="点击喂食">饱食</span><b>${s.food}</b>${UNIT?'':petLine(s.pets)}</div><div ${UNIT?'':'onclick="openSh()" style="cursor:pointer" title="点击打开营地商店"'}><span class=dim>今日战功${UNIT?'':' <span style="color:#f0c35a">商店›</span>'}</span><b>${s.deeds_today??'-'}/${s.deeds_cap??4200}</b></div><div ${UNIT?'':'onclick="openQm()" style="cursor:pointer" title="点击用溢出战功兑换"'}><span class=dim>溢出战功${UNIT?'':' <span style="color:#f0c35a">兑换›</span>'}</span><b>${s.deeds_banked??'-'}</b></div>${runCell('深渊',s.abyss_left,s.abyss_max)}${runCell('迷雾',s.fog_left,s.fog_max)}</div>
 ${bar(s.hp,s.max_hp,'#d9534f','血量')}${bar(s.xp,s.xp_next,'#7b6cf0','经验（升下一级）')}${bar(s.ap,s.ap_max,'#3fb6d6','体力 AP')}
 <div class=dim>攻击 ${s.attack} · 防御 ${s.defense} · 暴击 ${s.crit}% · ${UNIT?'英雄 '+(hn||s.hero.kind||''):'主英雄 '+(hn||(s.hero.title&&s.hero.title.zh)||s.hero.kind||'')}${s.hero.path&&s.hero.path.zh?' · '+s.hero.path.zh:''}</div>
 <div class=dim style="margin-top:6px">队伍：${sq.map(h=>({starlit:'星辉',gold:'金',silver:'银',iron:'铁'}[h.grade]||h.grade||'')+({farmer:'农夫',miner:'矿工',hunter:'猎人',woodcutter:'樵夫',builder:'工匠'}[h.role]||h.role||h.kind)).join('、')||'无'}</div>${UNIT?'':'<div class=row style="margin-top:10px"><button class=gold onclick="abpOpen()">🔥 深渊预设</button><span class=dim style="font-size:12px">预设深渊英雄和每人的深渊装备</span></div>'}`;
 $('worn').innerHTML=wornGrid(s.worn,'worn');
 $('gbc').textContent=`${(s.gear_bag||[]).length}/${s.gear_bag_max}`;$('gbag').innerHTML=gearHtml(s.gear_bag,'bag','gb_');
 renderStores();
 $('goods').innerHTML=bagHtml(s.bag,1);
 renderMarket()}
let STO=null,STAB='me';
function pickStab(t){STAB=t;renderStores()}
function goodsHtml(g,st,ok=true){return bagHtml(g,ok?((k,v)=>`onclick="wdGoods('${st}','${k}',${v})"`):0,st+'_');Object.entries(g||{}).filter(e=>typeof e[1]=='number').sort((a,b)=>b[1]-a[1]).map(([k,v])=>`<span class=g ${ok?`onclick="wdGoods('${st}','${k}',${v})"`:'style="cursor:default"'}>${gname(k)} <b>${v}</b></span>`).join('')||'<span class=dim>空</span>'}
function renderStores(){const s=ST||{},o=STO||{};const own=o.own||{},ts=o.tstore||{},tt=o.tstash||{},ab=o.abox||[];const sl=ts.slots||{};
 const tabs=[['me','个人装备',`${(s.stash||[]).length}/${s.stash_max??'-'}`],['own','个人材料',`${own.slots_used??'-'}/${own.slots??'-'}`]];
 if(o.tag){tabs.push(['tst','部落材料',`${sl.slots_used??'-'}/${sl.slots??'-'}`]);tabs.push(['tgr','部落装备',`${tt.pieces??'-'}/${tt.max??'-'}`])}
 tabs.push(['ab','深渊箱',`${ab.length}`]);
 $('stabs').innerHTML=tabs.map(t=>`<span class="stb ${STAB==t[0]?'on':''} ${t[0]=='ab'&&ab.length?'red':''}" onclick="pickStab('${t[0]}')">${t[1]} ${t[2]}</span>`).join('');
 const cur=tabs.find(t=>t[0]==STAB)||tabs[0];STAB=cur[0];$('stc').textContent=UNIT?'（主角账号）':'';
 let g='',x='';
 if(STAB=='me'){g=gearHtml(s.stash,'stash','gs_')}
 else if(STAB=='own'){x=`<div class=dim style="margin-bottom:6px">各英雄共用，营地内免费存取；今日远程免费 ${own.from_afar_left??'-'}/${own.from_afar_a_day??'-'} 格${own.next_price!=null?' · 扩 5 格 '+own.next_price+' 币':''}</div><div class=bag>${goodsHtml(own.goods,'own')}</div>`}
 else if(STAB=='tst'){const r=ts.rights||{};x=`<div class=dim style="margin-bottom:6px">${o.tag} 部落 · 今日远程 ${sl.from_afar_left??'-'}/${sl.from_afar_a_day??'-'} 格${' · 存入'+(r.store===false?'✗':'✓')+' · 取出'+(r.take===false?'✗':'✓')}</div><div class=bag>${goodsHtml(ts.goods,'tribe',r.take!==false)}</div>`}
 else if(STAB=='tgr'){const it=tt.items||[];x=`<div class=dim style="margin-bottom:6px">${o.tag} 部落 · ${tt.take=='officers'?'仅干部可取':'成员可取'} · 你${tt.can_take?'可以':'不能'}取出</div>`+(it.length?gearHtml(it,'tstash','tg_'):'<span class=dim>库里暂无装备</span>')+`<div class=dim style="margin:10px 0 4px;border-top:1px solid var(--line);padding-top:8px">存取记录（最近 12 条）</div>`+((tt.log||[]).map(l=>`<div class=dim style="font-size:12px">${(l.at||'').replace(/ CST.*$/,'').replace(/^\w+ /,'')} · ${l.who} ${l.did=='out'?'取出':'存入'} <span style="color:${RC[l.rarity]||'#ccc'}">${l.name_zh||l.name}</span> L${l.level}</div>`).join('')||'<span class=dim>无记录</span>')}
 else if(STAB=='ab'){x=ab.length?`<div class=dim style="margin-bottom:6px">需回营地领取 · 最早 ${(ab.map(i=>i.expires_at).sort()[0]||'').replace(/ CST.*$/,'')} 过期</div><div class=grid>${ab.map(i=>card(Object.assign({},i,{id:i.box_id??i.id}),'abox')).join('')}</div><div class=row><button class=gold onclick="claimBox()">全部领取（需在营地）</button></div>`:'<span class=dim>空</span>'}
 $('stash').innerHTML=g;$('stash').style.display=g?'':'none';$('stash2').innerHTML=x}
function itemName(t){return t.item?(t.item.name_zh||t.item.name):gname(t.goods)}
function renderMarket(){const m=MK||{};const L=m.listings||[],T=m.trades||[];
 const gross=T.reduce((a,t)=>a+(t.total||0),0),fee=T.reduce((a,t)=>a+(t.fee||0),0);
 const sold={};T.forEach(t=>{const k=t.item?'#'+t.item.id:t.goods;sold[k]=(sold[k]||0)+t.qty});
 let day=0;const now=Date.now();
 $('mkt_sum').textContent=`${UNIT&&m.seller?m.seller+' · ':''}挂单 ${L.length} 个 · 最近成交 ${T.length} 笔 · 毛收入 ${gross} 币 · 手续费 ${fee} · 净收入 ${gross-fee} 币`;
 let h=`<div class=tw><table><tr><th>挂单商品</th><th>单价</th><th>剩余</th><th>已卖（最近）</th><th>剩余总价</th><th>到期</th><th></th></tr>`;
 h+=L.map(l=>{const k=l.item?'#'+l.item.id:l.goods;const each=l.price_each!=null?l.price_each:l.price;const rem=l.qty||1;
  return `<tr><td>${itemName(l)}</td><td>${each}</td><td>${rem}</td><td>${sold[k]||0}</td><td>${l.item?l.price:Math.round(rem*each*100)/100}</td><td class=dim>${(l.expires_at||'').replace(/ CST.*/,'')}</td>
  <td><button class=red onclick="unlist(${l.id},'${itemName(l).replace(/'/g,'')}')">下架</button></td></tr>`}).join('')||'<tr><td colspan=7 class=dim>没有挂单</td></tr>';
 h+=`</table></div><h2 style="margin-top:14px">最近卖出</h2><div class=tw><table><tr><th>时间</th><th>商品</th><th>数量</th><th>单价</th><th>总额</th><th>手续费</th><th>买家</th></tr>`;
 h+=T.slice(0,60).map(t=>`<tr><td class=dim>${(t.at||'').replace(/ CST.*/,'')}</td><td>${itemName(t)}</td><td>${t.qty}</td><td>${t.each}</td><td>${t.total}</td><td>${t.fee}</td><td class=dim>${t.buyer}</td></tr>`).join('')||'<tr><td colspan=7 class=dim>暂无</td></tr>';
 $('market').innerHTML=h+'</table></div>'}
function find(src,id){if(src=='tstash')return (((STO||{}).tstash||{}).items||[]).find(i=>i.id==id);if(src=='abox')return ((STO||{}).abox||[]).find(i=>(i.box_id??i.id)==id);if(src=='uworn')return Object.values((UST||{}).worn||{}).find(i=>i&&i.id==id);if(src=='ubag')return ((UST||{}).gear_bag||[]).find(i=>i.id==id);const s=ST;if(src=='worn')return Object.values(s.worn||{}).find(i=>i&&i.id==id);if(src=='bag')return (s.gear_bag||[]).find(i=>i.id==id);return (s.stash||[]).find(i=>i.id==id)}
function gemBox(it){const n=it.sockets||0;if(!n)return '';const g=it.gems||[];const L=it.links||0;let b='';for(let i=0;i<n;i++){const x=g[i];b+=`<span title="${x?(x.name_zh||x.gem)+(x.adds?' '+(x.adds.name_zh||x.adds.name)+' +'+x.adds.value:''):'空孔'}" style="display:inline-block;width:18px;height:18px;border:2px solid ${i<L&&L>1?'#f0c35a':'#8a7d6a'};background:${x?(x.color||'#888'):'transparent'};margin-right:${i<L-1&&L>1?'0':'4px'};vertical-align:middle"></span>`+(i<L-1&&L>1?'<span style="display:inline-block;width:6px;height:2px;background:#f0c35a;vertical-align:middle"></span>':'')}
 let h=`<div style="margin-top:6px">孔位 ${b} <span class=dim>${n} 孔 · ${L} 连</span></div>`;h+=g.map(x=>`<div class=dim style="font-size:13px"><span style="color:${x.color||'#ccc'}">◆ ${x.name_zh||x.gem}</span>${x.adds?' '+(x.adds.name_zh||x.adds.name)+' +'+x.adds.value:''}</div>`).join('');return h}
function fxHtml(it){let h='';const bs=it.beast;if(bs){const r=bs.rank||0,m=bs.most||5;h+=`<div style="margin-top:6px;color:#ffb27a">兽印 <span style="letter-spacing:1px">${'■'.repeat(Math.min(r,m))}${'□'.repeat(Math.max(m-r,0))}</span> ${bs.does_zh||bs.does||''}</div>`}
 if(it.power_zh||it.power)h+=`<div style="margin-top:6px;color:#ff8a5c">✦ 特效：${it.power_zh||it.power}</div>`;
 for(const k of ['corrupt','corrupted','runeword','enchant','mod']){const v=it[k];if(v&&typeof v=='object'){const t=v.name_zh||v.does_zh||v.text_zh||v.name||v.does||'';if(t)h+=`<div style="margin-top:4px;color:#c58cff">${k=='runeword'?'符文之语':k.startsWith('corrupt')?'腐化':'附魔'}：${t}${v.does_zh&&v.name_zh?' — '+v.does_zh:''}</div>`}else if(v===true&&k.startsWith('corrupt'))h+=`<div style="margin-top:4px;color:#c58cff">已腐化</div>`}
 if(it.set_name_zh)h+=`<div style="margin-top:6px;color:#5fd06a">${it.set_name_zh}</div>`+(it.set_bonus||[]).map(b=>`<div class=dim>${b.pieces}件：${b.affixes.map(a=>(a.name_zh||a.name)+' '+a.value).join('，')}</div>`).join('');
 h+=gemBox(it);if(it.lore_zh)h+=`<div class=dim style="margin-top:6px;font-style:italic">“${it.lore_zh}”${it.lore_by_zh?' — '+it.lore_by_zh:''}</div>`;return h}
function aff(a){return `<div>${a.name_zh||a.name} <b>${a.value}</b>${a.tier?` <span class=dim>T${a.tier}</span>`:''}</div>`}
function detail(src,id){if(src=='mk'){const x=((MX.data||{}).listings||[]).find(l=>l.item&&l.item.id==id);if(x)mkDetail(x);return}const it=find(src,id);if(!it)return;const c=RC[it.rarity]||'#888';
 let h=`<h3 style="margin:0;color:${c}">${it.name_zh||it.name}</h3><div class=dim>${it.name}</div><div class=dim>${SN[it.slot]||it.slot} · L${it.level} · ${RN[it.rarity]||it.rarity}${it.quality?' · 品质 '+it.quality+'%':''}</div>
 <div style="margin:8px 0">${stat(it)}</div><div>耐久 ${it.durability}/${it.durability_max}${it.broken?' <span class=down>已损坏</span>':''}</div>`;
 if(it.worth&&it.worth.power!=null)h+=`<div>战力贡献 <b>${it.worth.power}</b></div>`;
 if(akOf(id))h+=`<div style="margin-top:6px;color:#ffb27a">🔥 已用在深渊预设：英雄 ${akOf(id)}，别分解、丢弃或卖掉</div>`;
 if((src=='worn'||src=='bag'||src=='stash')&&it.slot&&!it.bound)h+=gsBtns(id,it.slot);
 if((src=='worn'||src=='bag')&&it.durability_max&&it.durability<it.durability_max)h+=`<div class=row style="margin-top:8px"><button class=gold onclick="rpOpen('${src}',${id})">🔧 修理（耐久 ${it.durability}/${it.durability_max}）</button></div>`;
 if(it.vs_worn&&it.vs_worn.power!=null)h+=`<div>对比当前穿戴 <b class=${it.vs_worn.power>=0?'up':'down'}>${it.vs_worn.power>=0?'+':''}${it.vs_worn.power}</b></div>`;
 if(it.implicit)h+=`<div class=dim style="margin-top:6px">固有</div>`+aff(it.implicit);
 if(it.grants)h+=it.grants.map(aff).join('');
 if(it.affixes&&it.affixes.length)h+=`<div class=dim style="margin-top:6px">词缀</div>`+it.affixes.map(aff).join('');
 if(it.unidentified)h+=`<div class=dim>未鉴定，词缀未知${src=='abox'?'（领到背包后才能在营地鉴定）':''}</div>`;
 h+=fxHtml(it);
 h+=`<div class=row>`;
 if(src[0]=='u'){h+=`</div><div class=dim style="margin-top:6px">英雄身上的装备，只读</div><div class=row><button class=gold onclick="openUnit(${UST.hero.id})">返回英雄</button><button onclick="closeDlg()">关闭</button></div>`;openDlg(h);return}
 if(it.unidentified&&src!='abox'&&src!='tstash')h+=`<button class=gold onclick="identify(${id},'${(it.name_zh||it.name).replace(/'/g,'')}',${5+2*(it.level||0)})">鉴定（${5+2*(it.level||0)} 币）</button></div><div class=row>`;
 if(src=='worn')h+=`<button class=gold onclick="act({action:'unequip',slot:'${it.slot}'},'卸下')">卸下</button>`;
 if(src=='bag')h+=`<button class=gold onclick="act({action:'equip',item:${id}},'穿上')">穿上</button>`+(it.bound?'':`<button onclick="act({action:'stash',item:${id}},'放入仓库')">放入仓库</button>`);
 if(src=='tstash'){const tt=(STO||{}).tstash||{};h+=tt.can_take?`<button class=gold onclick="stAct({action:'unstash',item:${id},tribe:true},'取出到背包')">取出到背包</button>`:`<span class=dim>部落设为仅干部可取，你没有取出权限</span>`}
 if(src=='abox')h+=`<button class=gold onclick="claimBox(${id})">领取到背包（需在营地）</button>`;
 if(src=='bag'&&!it.bound&&(STO||{}).tag){const ct=((STO||{}).tstash||{}).can_take;h+=ct===true?`<button onclick="stAct({action:'stash',item:${id},tribe:true},'存入部落装备库')">存入部落装备库</button>`:`<button disabled style="opacity:.4;cursor:not-allowed" title="${ct===false?'你没有部落装备库取出权限，存入后取不回来':'正在读取部落权限'}">存入部落装备库</button>`}
 if(src=='stash')h+=`<button class=gold onclick="equipFromStash(${id})">穿上</button><button onclick="act({action:'unstash',item:${id}},'取回背包')">取回背包</button>`;
 if(src=='bag'&&it.bound)h+=`</div><div class=dim style="margin-top:6px">新手绑定装备：不能出售、分解或放仓库，只能穿或丢弃。</div><div class=row><button class=red onclick="discardItem(${id},'${(it.name_zh||it.name).replace(/'/g,'')}')">丢弃</button>`;
 else if(src=='bag')h+=`</div><div class=row>出售价 <input id=sp type=number min=1 step=1 placeholder=金币> <button onclick="sellItem(${id})">挂单出售</button>
`+(it.no_salvage?'<span class=dim>自制装备不能分解</span>':`<button class=red onclick="salvage(${id},'${(it.name_zh||it.name).replace(/'/g,'')}')">分解</button>`)+`<button class=red onclick="discardItem(${id},'${(it.name_zh||it.name).replace(/'/g,'')}')">丢弃</button>`;
 if(src=='stash')h+=`</div><div class=dim style="margin-top:6px">出售或分解前请先“取回背包”。`;
 h+=`</div><div class=row><button onclick="closeDlg()">关闭</button></div>`;openDlg(h)}
function showSq(id){const q=(window.SQ||[]).find(x=>x.id==id);if(!q)return;openDlg(`<h3>T${q.id} · ${GRD[q.grade]||q.grade||''}${ROL[q.role]||q.role||''}</h3><div>状态：随主角队伍同行</div><div>体力 AP：${q.ap??'-'} / ${q.ap_max??'-'}</div><div class=dim style="margin-top:8px">队伍中的英雄游戏只提供等阶、职业和体力，等级与装备要单独出队后才能查看。</div><div style="margin-top:12px;text-align:right"><button onclick="closeDlg()">关闭</button></div>`)}
function ask(msg){$('askq').style.display='none';$('askm2').textContent='';return new Promise(res=>{const dz=/分解|丢弃|卖出|撤销|下架|出售|挂卖/.test(msg);$('askt').textContent=dz?'请确认（注意）':'请确认';$('askm').textContent=msg;$('asky').className='ok'+(dz?' dz':'');$('ask').style.display='flex';
 const done=v=>{$('ask').style.display='none';document.removeEventListener('keydown',kd);res(v)};const kd=e=>{if(e.key=='Escape')done(false);if(e.key=='Enter')done(true)};
 $('asky').onclick=()=>done(true);$('askn').onclick=()=>done(false);$('ask').onclick=e=>{if(e.target.id=='ask')done(false)};document.addEventListener('keydown',kd);$('asky').focus()})}
// 2026-11-21 数量输入与确认合一，用同一个主题弹窗（替代浏览器原生 prompt）
function askQty(title,info,mx,def,sumFn){return new Promise(res=>{const I=$('askqi');const cl=v=>{v=parseInt(v);if(!(v>0))v=0;return Math.min(v,mx)};
 const upd=()=>{const n=cl(I.value);$('askm2').textContent=n>0?sumFn(n):'请输入 1~'+mx;$('asky').disabled=!(n>0)};
 $('askt').textContent=title;$('askm').textContent=info;$('asky').className='ok dz';I.max=mx;I.value=Math.min(def,mx);$('askq').style.display='flex';$('ask').style.display='flex';upd();
 $('askqm').onclick=()=>{I.value=Math.max(1,cl(I.value)-1);upd()};$('askqp').onclick=()=>{I.value=Math.min(mx,cl(I.value)+1);upd()};$('askqx').onclick=()=>{I.value=mx;upd()};I.oninput=upd;
 const done=v=>{$('ask').style.display='none';$('askq').style.display='none';$('askm2').textContent='';$('asky').disabled=false;document.removeEventListener('keydown',kd);res(v)};
 const kd=e=>{if(e.key=='Escape')done(0);if(e.key=='Enter'){const n=cl(I.value);if(n>0)done(n)}};
 $('asky').onclick=()=>{const n=cl(I.value);if(n>0)done(n)};$('askn').onclick=()=>done(0);$('ask').onclick=e=>{if(e.target.id=='ask')done(0)};document.addEventListener('keydown',kd);I.focus();I.select()})}
// 2026-11-20 喂食：英雄/主角吃背包或个人材料仓库的食物；主角可喂宠物（猎鹰/狮子，只吃生肉，每块 +5）
const FDV={carrot:15,carrots:15,corn:20,roast:25,pumpkin:30,pumpkins:30,bread:40,corn_cake:45,corncake:45,stew:60,pie:70,bandage:0,gel_bandage:0};const FDH={bandage:'回血 12% 或 35',gel_bandage:'回血 60'};let FDT='me';
function fdSrc(pet){const s=ST||{},own=((STO||{}).own||{}).goods||{},bag=s.bag||{},r=[];const ks=pet?['meat']:Object.keys(FDV).sort((a,b)=>(FDH[a]?-1:0)-(FDH[b]?-1:0)||FDV[b]-FDV[a]);
 for(const k of ks){if((bag[k]||0)>0)r.push({k,src:'bag',n:bag[k]});if((own[k]||0)>0)r.push({k,src:'own',n:own[k]})}return r}
function fdOpen(){const s=ST||{};if(!s||s.error)return;const pets=UNIT?[]:(s.pets||[]);if(FDT!='me'&&!pets.some(p=>p.k==FDT))FDT='me';
 const pf=FDT=='me'?s.food:(pets.find(p=>p.k==FDT)||{}).food;const pet=FDT!='me';const own=(STO||{}).own||{};
 let h=`<h3 style="margin:0">🍖 喂食</h3><div class="row" style="margin-top:8px"><button class="fdt ${FDT=='me'?'on':''}" onclick="FDT='me';fdOpen()">${UNIT?'英雄 '+((UNITS&&(UNITS.units||[]).find(u=>u.hero==UNIT)||{}).name||UNIT):'主角'}</button>${pets.map(p=>`<button class="fdt ${FDT==p.k?'on':''}" onclick="FDT='${p.k}';fdOpen()">${p.k=='lion'?'🦁 狮子':'🦅 猎鹰'}</button>`).join('')}</div>`;
 h+=`<div class=dim style="margin:6px 0">当前饱食 <b>${pf??'-'}</b>/100${pet?' · 宠物只吃生肉，每块 +5':''}${UNIT?' · 宠物只有主角有':''}</div>`;
 const L=fdSrc(pet);if(!L.length)h+=`<div class=dim>背包和个人材料仓库里都没有${pet?'生肉':'可吃的食物'}</div>`;
 else h+=L.map((f,i)=>{const v=pet?5:FDV[f.k];const need=v?Math.max(1,Math.ceil((100-(pf||0))/v)):1;const q=Math.min(f.n,need,pet?40:20);
  return `<div class=gsr><div class=t><b>${gname(f.k)}</b> <span class=dim>${f.src=='bag'?'背包':'仓库'} ×${f.n} · ${FDH[f.k]?'🩹 '+FDH[f.k]+'（不加饱食）':'每份 +'+v}</span>${f.src=='own'?`<div class=dim style="font-size:11px">先从个人材料仓库取出（营地外占远程免费次数，今日剩 ${own.from_afar_left??'-'}）</div>`:''}</div><button onclick="fdQ(${i},-1)" style="padding:4px 10px">−</button><input id=fq${i} type=number min=1 max=${pet?Math.min(f.n,40):f.n} value=1 style="width:48px;text-align:center"><button onclick="fdQ(${i},1)" style="padding:4px 10px">+</button><button class=gold onclick="fdGo(${i})">喂</button></div>`}).join('');
 h+=`<div class=row><button onclick="closeDlg()">关闭</button></div>`;openDlg(h)}
function fdQ(i,d){const e=$('fq'+i);if(!e)return;const mx=parseInt(e.max)||1;let v=(parseInt(e.value)||1)+d;e.value=Math.max(1,Math.min(mx,v))}
async function fdGo(i){const pet=FDT!='me';const f=fdSrc(pet)[i];if(!f)return;const q=parseInt($('fq'+i).value);if(!(q>0&&q<=f.n))return toast('数量不对');
 const who=pet?(FDT=='lion'?'狮子':'猎鹰'):(UNIT?'英雄':'主角');closeDlg();
 if(f.src=='own'){const it={};it[f.k]=q;const b={action:'withdraw',store:'own',items:it};const r=pet?await j('/api/act',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({acct:ACCT,body:b})}):await post(b);if(!(r.result&&r.result.success))return toast('从仓库取出失败：'+errText(r),7000)}
 if(pet){const r=await j('/api/act',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({acct:ACCT,body:{action:'feed',pet:FDT,meat:q}})});
  toast(r.result&&r.result.success?`${who}吃了生肉×${q}`:`${who}喂食失败：`+errText(r),7000)}
 else{let ok=0,err='';for(let n=0;n<q;n++){const r=await post({action:'eat',item:f.k});if(r.result&&r.result.success)ok++;else{err=errText(r);break}}
  toast(`${who}吃了${gname(f.k)}×${ok}${err?'；停止：'+err.slice(0,80):''}`,err?8000:5000)}
 load()}
// 2026-11-20 修理：金币（任何地方）或材料（营地铁匠/部落熔炉·工坊 2 格内）；游戏不给事先报价，不够时游戏回报缺什么、缺多少
function rpOpen(src,id){const it=find(src,id);if(!it)return;const lv=it.level||0,arm=['head','chest','legs','feet','offhand','shield'].includes(it.slot);
 const ore=lv>15?(lv<24?'铜矿':lv<48?'铁矿':'星铁矿'):'';const need=it.durability_max-it.durability;const s=ST||{};
 const mt=(arm?'兽皮':'木头')+' + 石头'+(ore?' + '+ore:'');
 let h=`<h3 style="margin:0">🔧 修理 ${it.name_zh||it.name}</h3><div class=dim style="margin-top:4px">L${lv} · 耐久 ${it.durability}/${it.durability_max}，要补 ${need} 点${it.broken?' · 已损坏':''}</div>
 <div class=gsr><div class=t><b>金币修理</b><div class=dim style="font-size:12px">任何地方都能修 · 你有 ${s.coins??'-'} 币</div></div><button class="gold rpi" title="用金币修" aria-label="用金币修" onclick="rpGo(${id},'coins')">💰</button></div>
 <div class=gsr><div class=t><b>材料 / 符尘修理</b><div class=dim style="font-size:12px">🔨 用 ${mt} · ☁️ 用符尘（你有 ${(s.bag||{}).dust??0}）<br>都要在营地铁匠或部落熔炉/工坊 2 格内${s.in_camp?'':' · <span class=down>不在营地</span>（在部落领地会自动走到部落工坊/熔炉旁）'}</div></div><span style="display:flex;gap:8px"><button class="gold rpi" title="用材料修" aria-label="用材料修" onclick="rpGo(${id},'materials')">🔨</button><button class="gold rpi" title="用符尘修" aria-label="用符尘修" onclick="rpGo(${id},'dust')">☁️</button></span></div>
 <div class=dim style="font-size:11px">游戏不提供事先报价：金币、材料或符尘不够时不会扣任何东西，会弹出缺什么、缺多少；够的话直接修好并显示实际花费。</div>
 <div class=row><button onclick="closeDlg()">取消</button></div>`;openDlg(h)}
async function bdClaim(n){if(!await ask(`领取 ${n} 个已完成的悬赏？\n${UNIT?'派出英雄单独领取，奖励进它自己的背包。\n':''}需要在营地（不在营地会提示失败，不扣东西）。`))return;const r=await post({action:'bounty'});
 if(r.result&&r.result.success){const d=r.result;const g=[];if(d.xp)g.push(d.xp+' 经验');if(d.coins)g.push(d.coins+' 金币');const c=d.currencies||d.got||d.gained;if(c&&typeof c=='object')for(const[k,v]of Object.entries(c))g.push((GN[k]||k)+' ×'+v);toast('悬赏已领取'+(g.length?'：'+g.join('，'):''),8000);load()}else toast('领取失败：'+errText(r),8000)}
function odHeld(g){const b=(ST||{}).bag||{};return +(b[g]||0)}
function odOpen(){const O=((ST||{}).camp_orders||[]).filter(o=>!o.done&&!o.closed&&(o.yours_left??o.share)>0);
 if(!O.length){toast('没有可提交的订单');return}
 let h=`<h3 style="margin:0">📦 提交营地订单</h3><div class=dim style="margin-top:4px">${UNIT?'用这个派出英雄的背包交，奖励进它自己的背包。':''}每 2 小时只能交一次（只能选一个订单），交完这单本轮其他订单就关闭。需在营地。</div>`;
 h+=O.map((o,k)=>{const yl=o.yours_left??o.share,hd=odHeld(o.goods),mx=Math.min(yl,hd);return `<label class=gsr style="cursor:pointer"><div class=t><b><input type=radio name=odr value=${o.id} ${k==0?'checked':''} ${mx<1?'disabled':''}> ${GN[o.goods]||o.goods}</b><div class=dim style="font-size:12px">我还能交 ${yl} · 背包有 ${hd}${hd<yl?' <span class=down>不够</span>':''} · 每个 ${o.xp_each} 经验 · ${o.coins_each} 币</div></div><span class=qstep><input id=odq${o.id} type=number min=1 max=${Math.max(mx,1)} value=${Math.max(mx,0)} style="width:64px" ${mx<1?'disabled':''}></span></label>`}).join('');
 h+=`<div class=row><button onclick="closeDlg()">取消</button><button class=gold onclick="odGo()">提交</button></div>`;openDlg(h)}
async function odGo(){const r0=document.querySelector('input[name=odr]:checked');if(!r0){toast('请选一个订单');return}const id=+r0.value;const o=((ST||{}).camp_orders||[]).find(x=>x.id==id);if(!o)return;
 const yl=o.yours_left??o.share,hd=odHeld(o.goods);const q=parseInt(($('odq'+id)||{}).value);if(!(q>=1)){toast('数量不对');return}if(q>hd){toast(`背包只有 ${hd} 个${GN[o.goods]||o.goods}`);return}if(q>yl){toast(`这单你最多还能交 ${yl} 个`);return}
 const part=q<yl;if(!await ask(`提交「${GN[o.goods]||o.goods}」×${q}？\n约得 ${Math.round(q*o.xp_each)} 经验 · ${(q*o.coins_each).toFixed(1)} 金币${part?`\n\n注意：只交 ${q}/${yl}，本轮这次提交机会会用掉，剩下的要等下一轮。`:''}`))return;
 const r=await post({action:'deliver',order:id,qty:q});if(r.result&&r.result.success){const d=r.result;closeDlg();toast(`已提交 ${GN[o.goods]||o.goods}×${q}：+${d.xp??'-'} 经验 · +${d.coins??0} 金币`,8000);load()}else toast('提交失败：'+errText(r),8000)}
async function pzBank(){const c=PZC[ACCT]||{},ch=c.chest||{};const ln=['bnb','usdt','bolt'].filter(a=>+ch[a]>0).map(a=>`${a.toUpperCase()} ${pzFmt(a,ch[a])} → 入库 ${pzFmt(a,ch[a]*0.8)}`).join('\n');
 if(!await ask(`宝箱入库（普通方式）？\n${ln}\n\n留 4/5，1/5 作为贡品交给魔王。需在营地。入库后可提取到钱包。`))return;
 const r=await post({action:'bank',mode:'pay'});if(r.result&&r.result.success){toast('已入库',6000);load()}else toast('入库失败：'+errText(r),8000)}
const GZ={wood:'木头',stone:'石头',hide:'兽皮',copper_ore:'铜矿',ore:'铜矿',iron_ore:'铁矿',starmetal_ore:'星铁矿',dust:'符文尘',coins:'金币',TOTEM:'金币'};
function rpName(k){return GZ[k]||(typeof gname=='function'?gname(k):k)}
function rpMiss(e){e=String(e||'');let m=e.match(/costs ([\d.]+) (\w+).*?you have ([\d.]+)/i);if(m)return `需要 ${m[1]} 金币，你只有 ${m[3]}，还差 ${(+m[1]-+m[3]).toFixed(0)} 金币`;
 m=e.match(/missing (.+)$/i);if(m)return '还缺：'+m[1].split(/,\s*/).map(x=>{const q=x.trim().match(/^([\d.]+)\s+(.+)$/);return q?rpName(q[2].trim().replace(/\s+/g,'_'))+' ×'+q[1]:x}).join('，')+(e.match(/takes (.+?);/)?'\n（总共需要：'+e.match(/takes (.+?);/)[1].split(/,\s*/).map(x=>{const q=x.trim().match(/^([\d.]+)\s+(.+)$/);return q?rpName(q[2].trim().replace(/\s+/g,'_'))+' ×'+q[1]:x}).join('，')+'）':'');return e}
function rpPaid(r){const d=r.result||{},p=d.paid||d.cost||d.spent;if(p==null)return '';if(typeof p=='number')return '，花了 '+p+' 金币';if(typeof p=='object')return '，花了 '+Object.entries(p).map(([k,v])=>rpName(k)+' ×'+v).join('，');return '，花费 '+p}
async function rpGo(id,w){const it=find('worn',id)||find('bag',id);const nm=it?(it.name_zh||it.name):'#'+id;
 if(!await ask(`确认用${w=='coins'?'金币':w=='dust'?'符尘':'材料'}修理「${nm}」？\n耐久 ${it?it.durability+'/'+it.durability_max:''} → 满\n\n${w=='coins'?'会扣金币':w=='dust'?'会扣符尘（要在营地铁匠旁）':'会扣材料'}；不够时不会扣，并告诉你缺多少。`))return;
 const b={action:'repair',item:id};if(w=='materials'||w=='dust')b.with=w;const r=await post(b);
 if(r.result&&r.result.success){closeDlg();toast(`「${nm}」已修好${rpPaid(r)}`,8000);load()}
 else{const e=errText(r);openDlg(`<h3 style="margin:0;color:#ff7a6b">修理没成功</h3><div style="white-space:pre-wrap;margin:10px 0">${rpMiss(e).replace(/</g,'&lt;')}</div><div class=dim style="font-size:11px">${e.replace(/</g,'&lt;').slice(0,200)}</div><div class=row><button onclick="closeDlg()">知道了</button></div>`)}}
function petLine(P){if(!P||!P.length)return '';return '<div style="font-size:12px;margin-top:2px">'+P.map(p=>{const low=p.hungry||(p.food!=null&&p.food<30);return `<span title="${p.k=='lion'?'狮子':'猎鹰'}饱食" style="margin-right:8px;${low?'color:#ff6b5e':'color:var(--dim)'}">${p.k=='lion'?'🦁':'🦅'} ${p.food??'-'}${low?'<i style="display:inline-block;width:7px;height:7px;border-radius:50%;background:#ff3b30;box-shadow:0 0 6px #ff3b30;margin-left:4px;vertical-align:middle"></i>':''}</span>`}).join('')+'</div>'}
function runCell(n,l,m){if(l==null)return `<div><span class=dim>${n}</span><b>-</b></div>`;const dot=l>0?'<i style="display:inline-block;width:8px;height:8px;border-radius:50%;background:#ff3b30;box-shadow:0 0 6px #ff3b30;margin-left:5px;vertical-align:middle"></i>':'';return `<div><span class=dim>${n}</span><b style="${l>0?'':'color:var(--dim)'}">${l}/${m||1}${dot}</b></div>`}
let TL=null,TLTAB='hero',TLSEL=null;
function tlDot(){const s=ST||{};const n=(s.talent_points||0)+(s.paragon_points||0);const ab=!UNIT&&s.abyss_can;const d=$('tlbdot');if(d)d.style.display=(n>0||ab)?'block':'none'}
setInterval(tlDot,2000);
const TLC={};let TLSEQ=0;function openTl(){$('tl').style.display='flex';const k=ACCT+'|'+(UNIT||'');if(TLC[k]){TL=TLC[k];renderTl()}else $('tlc').innerHTML='<div class=dim>加载中…</div>';loadTl()}
function closeTl(){$('tl').style.display='none'}
async function loadTl(){const k=ACCT+'|'+(UNIT||''),seq=++TLSEQ;$('tlc').classList.add('busy');let d;try{d=await j('/api/talents?acct='+ACCT+(UNIT?'&unit='+UNIT:''))}catch(e){d=null}if(seq!=TLSEQ)return;$('tlc').classList.remove('busy');if(!d)return toast('天赋读取失败');if(!d.error)TLC[k]=d;TL=d;if($('tl').style.display=='flex')renderTl()}
function tlTab(t){TLTAB=t;TLSEL=null;renderTl()}
const PATHZH={hunt:'狩猎',gather:'采集',build:'建造'};
function renderTl(){const T=TL||{};if(T.error){$('tlc').innerHTML='<div>'+T.error+'</div>';return}
 const h=T.hero||{},pts=h.points||0;const who=UNIT?('英雄 '+(T.name||'')):'主角 '+(T.name||ACCT);
 let o=`<h3 style="margin:0 0 8px;color:var(--acc);display:flex;justify-content:space-between">天赋 <span style="display:flex;align-items:center;gap:8px"><span class=dim style="font-size:13px;font-weight:400">${ACCT} · ${who}</span><button onclick="closeTl()">关闭 ✕</button></span></h3>
 <div class=stabs><span class="stb ${TLTAB=='hero'?'on':''}" onclick="tlTab('hero')">英雄天赋${pts>0?' <i class=rdot></i>':''}</span><span class="stb ${TLTAB=='abyss'?'on':''}" onclick="tlTab('abyss')">深渊天赋${!UNIT&&T.abyss_can?' <i class=rdot></i>':''}</span></div>`;
 if(TLTAB=='hero'){o+=htRender(T)
 }else{
  if(UNIT){o+='<div class=dim style="padding:20px 0">深渊天赋只属于主角，切到「主角」再看。</div>'}
  else{const A=T.abyss||{},tr=T.tree||{};if(!tr.nodes){o+='<div class=dim>深渊天赋树读取失败</div>'}else{
   const lit=new Set(A.lit||[]),opn=new Map((A.open||[]).map(x=>[x.id,x.cost]));const rc={};(tr.routes||[]).forEach(r=>rc[r.id]=r.color);
   const xs=tr.nodes.map(n=>n.x),ys=tr.nodes.map(n=>n.y);const pad=60,x0=Math.min(...xs)-pad,y0=Math.min(...ys)-pad,w=Math.max(...xs)-x0+pad,hh=Math.max(...ys)-y0+pad;const N={};tr.nodes.forEach(n=>N[n.id]=n);
   const nm=A.next_milestone;o+=`<div style="margin-bottom:6px">深渊余烬 <b style="color:var(--acc)">${A.cinder??'-'}</b> · 已点亮 ${A.count??0}/${A.of??100}${nm?` · 下个里程碑 ${nm.nodes} 点（${(nm.name||{}).zh||''}）`:''} <span class=dim style="font-size:12px">点节点看详情</span></div>
   <div class=row style="font-size:12px;margin-bottom:4px">${(tr.routes||[]).map(r=>`<span style="color:${r.color}">● ${r.name.zh}（${r.sub.zh}）</span>`).join(' ')} <span class=dim>亮=已点 · 白圈=可点</span></div>
   <svg viewBox="${x0} ${y0} ${w} ${hh}" style="width:100%;height:min(62vh,560px);background:radial-gradient(circle,#2a1f17 0,#120e0b 70%);border-radius:10px;border:1px solid var(--line)">`;
   for(const [a,b] of tr.links||[]){const A1=N[a],B1=N[b];if(!A1||!B1)continue;const on=lit.has(a)&&lit.has(b)||(a=='core'&&lit.has(b))||(b=='core'&&lit.has(a));o+=`<line x1=${A1.x} y1=${A1.y} x2=${B1.x} y2=${B1.y} stroke="${on?(rc[B1.route||A1.route]||'#f0c35a'):'#4a3f33'}" stroke-width="${on?5:3}" opacity="${on?.9:.6}"/>`}
   for(const st of tr.stars||[])o+=`<text x=${st.x} y=${st.y-40} fill="${rc[st.route]||'#ccc'}" font-size=22 text-anchor=middle opacity=.8>${st.name.zh}</text>`;
   for(const n of tr.nodes){const r={core:28,key:22,notable:17,mastery:19,small:11}[n.kind]||11;const c=n.kind=='core'?'#f0c35a':(rc[n.route]||'#aaa');const L=lit.has(n.id)||n.kind=='core',O=opn.has(n.id),sel=TLSEL==n.id;
    const shape=n.kind=='mastery'?`<rect x=${n.x-r} y=${n.y-r} width=${2*r} height=${2*r} rx=5 transform="rotate(45 ${n.x} ${n.y})"`:`<circle cx=${n.x} cy=${n.y} r=${r}`;
    o+=`<g style="cursor:pointer" onclick="tlSel('${n.id}')">${shape} fill="${L?c:'#1d1814'}" stroke="${sel?'#fff':O?'#fff':c}" stroke-width="${sel?6:O?4:2}" opacity="${L||O?1:.55}"${O?' class=pulse':''}/></g>`}
   o+='</svg>';
   const s=TLSEL&&N[TLSEL];if(s){const L=lit.has(s.id)||s.kind=='core',O=opn.has(s.id),cost=O?opn.get(s.id):s.cost,can=O&&(A.cinder||0)>=cost;const pk=(A.picks||{})[s.id];
    const kz={core:'核心',key:'基石',notable:'要点',mastery:'精通',small:'小节点'}[s.kind]||s.kind;
    o+=`<div class=fxbox style="margin-top:8px"><b style="color:${rc[s.route]||'var(--acc)'}">${s.name.zh}</b> <span class=dim style="font-size:12px">${kz} · ${L?'已点亮':O?'可点亮':'未连通'}${s.kind=='core'?'':' · '+cost+' 余烬'}</span>
    ${s.effect?`<div style="margin-top:4px">${s.effect.zh}</div>`:''}${s.price?`<div style="margin-top:4px;color:#ff8a80">代价：${(s.price.zh||JSON.stringify(s.price))}</div>`:''}
    ${s.options?`<div style="margin-top:6px">${s.options.map((p,i)=>`<div class=row style="font-size:13px"><span style="${pk===i?'color:var(--acc);font-weight:600':''}">${pk===i?'✓ ':''}${p.zh}</span>${L&&pk!==i?`<button style="padding:2px 8px" onclick="tlPick('${s.id}',${i})">选这个</button>`:''}</div>`).join('')}</div>`:''}
    ${O?`<div class=row style="margin-top:6px"><button class=gold ${can?'':'disabled'} onclick="tlLight('${s.id}','${s.name.zh}',${cost})">点亮（${cost} 余烬）</button>${can?'':'<span class=dim style="font-size:12px">余烬不够</span>'}</div>`:''}</div>`}
  }}}
 o+=`<div class=row style="margin-top:10px"><button onclick="loadTl()">刷新</button><button onclick="closeTl()">关闭</button></div>`;$('tlc').innerHTML=o}
function tlSel(id){TLSEL=id;renderTl()}
const HTC={hunt:'#e0664f',gather:'#5fbf6a',build:'#5aa0e6',road:'#e8c15a'};const ATZ={atk:'攻',def:'防',agi:'敏'};
function htRender(T){const h=T.hero||{},tr=T.htree||{},pts=h.points||0;if(!tr.nodes)return '<div class=dim>天赋树读取失败，点刷新再试</div>';
 const lit=new Set(h.lit||[]),can=new Set(h.can_light||[]),N={};tr.nodes.forEach(n=>N[n.id]=n);const at=h.attr||{},sp=h.spent||{};
 const isLit=n=>n.free||lit.has(n.id);const col=n=>n.type=='start'?'#f0c35a':(n.road?HTC.road:HTC[n.region]||'#aaa');
 const xs=tr.nodes.map(n=>n.x),ys=tr.nodes.map(n=>n.y),pad=50,x0=Math.min(...xs)-pad,y0=Math.min(...ys)-pad,w=Math.max(...xs)-x0+pad,hh=Math.max(...ys)-y0+pad;
 const RZ=tr.regions||{};let o=`<div class=qstat><div><span>可用天赋点</span><b style="color:${pts>0?'#ff6b5e':''}">${pts}</b></div><div><span>已点亮</span><b>${lit.size}</b></div><div><span>各系已投</span><b style="font-size:13px">${['hunt','gather','build'].map(r=>`<span style="color:${HTC[r]}">${(RZ[r]||{}).zh||r} ${sp[r]||0}</span>`).join(' ')}${sp.roads?` <span style="color:${HTC.road}">路 ${sp.roads}</span>`:''}</b></div></div>
 <div class=row style="font-size:12px;margin-bottom:4px;gap:10px"><span class=dim>亮=已点 · 白圈闪=可点 · 菱形=属性点 · 大圆=要点 · 方块=基石</span></div>
 <svg viewBox="${x0} ${y0} ${w} ${hh}" style="width:100%;height:min(64vh,580px);background:radial-gradient(circle,#2a1f17 0,#120e0b 72%);border-radius:12px;border:1px solid var(--line);touch-action:manipulation">`;
 for(const [a,b] of tr.edges||[]){const A=N[a],B=N[b];if(!A||!B)continue;const on=isLit(A)&&isLit(B);o+=`<line x1=${A.x} y1=${A.y} x2=${B.x} y2=${B.y} stroke="${on?col(B.type=='start'?A:B):'#4a3f33'}" stroke-width="${on?6:3}" opacity="${on?.95:.55}"/>`}
 for(const n of tr.nodes){const r={start:30,entry:22,key:24,notable:19,attr:13,small:11}[n.type]||11;const c=col(n),L=isLit(n),C=can.has(n.id),sel=TLSEL==n.id;
  const shp=n.type=='key'?`<rect x=${n.x-r} y=${n.y-r} width=${2*r} height=${2*r} rx=4`:n.type=='attr'?`<rect x=${n.x-r} y=${n.y-r} width=${2*r} height=${2*r} rx=3 transform="rotate(45 ${n.x} ${n.y})"`:`<circle cx=${n.x} cy=${n.y} r=${r}`;
  o+=`<g style="cursor:pointer" onclick="tlSel('${n.id}')"><circle cx=${n.x} cy=${n.y} r=${r+16} fill="transparent"/>${shp} fill="${L?c:'#1d1814'}" stroke="${sel?'#fff':C?'#fff':c}" stroke-width="${sel?7:C?4:2}" opacity="${L||C?1:.6}"${C&&pts>0?' class=pulse':''}/>${n.type=='attr'&&at[n.id]?`<text x=${n.x} y=${n.y+5} font-size=14 text-anchor=middle fill="#120e0b" font-weight=700 style="pointer-events:none">${ATZ[at[n.id]]}</text>`:''}${n.name_zh&&(n.type=='key'||n.type=='entry'||n.type=='start')?`<text x=${n.x} y=${n.y-r-8} font-size=17 text-anchor=middle fill="${c}" style="pointer-events:none">${n.name_zh}</text>`:''}</g>`}
 o+='</svg>';const s=TLSEL&&N[TLSEL];
 if(s){const L=isLit(s),C=can.has(s.id);const tz={start:'起点',entry:'入口',small:'小节点',notable:'要点',attr:'属性点',key:'基石'}[s.type]||s.type;
  const reg=s.road?((tr.roads||{})[s.road]||{}).zh+'之路':((RZ[s.region]||{}).zh||'');
  o+=`<div class=qs style="margin-top:8px"><div class=qst><span style="color:${col(s)}">${s.name_zh||tz}</span><span>${reg} · ${tz} · ${L?'已点亮':C?'可点亮':'未连通'}</span></div>
  ${(s.does_zh||[]).map(x=>`<div class=qd style="font-size:13px;color:#e8dcc2">${x}</div>`).join('')}${(s.price_zh||[]).map(x=>`<div class=qd style="color:#ff8a80">代价：${x}</div>`).join('')}
  <div class=qd>${s.old?'旧天赋路线 · 所有战斗和交易都生效':s.wilds_only?'只在野外战斗生效（怪、巢穴、伏击、腐化地），深渊/迷雾/天梯/战争无效':''}${s.opens_at?` · 本系投满 ${s.opens_at} 点开放`:''}</div>`;
  if(s.type=='attr'&&(C||L))o+=`<div class=row style="gap:6px">${['atk','def','agi'].map(k=>`<button class="${at[s.id]==k?'gold':''}" ${pts<1&&!L?'disabled':''} onclick="tlNode('${s.id}','${k}')">${ATZ[k]}${at[s.id]==k?' ✓':''}</button>`).join('')}</div>`;
  else if(C&&!s.free)o+=`<div class=qf><span class=qc>花 1 天赋点</span><button class=qb ${pts<1?'disabled':''} onclick="tlNode('${s.id}')">点亮</button></div>`;
  else if(!L&&!s.free)o+=`<div class=qf><span class=qc>自动沿最近的路点到这里</span><button class=qb ${pts<1?'disabled':''} onclick="tlTo('${s.id}','${s.name_zh||tz}')">一路点到这</button></div>`;
  if(L&&!s.free)o+=`<div class=qf><span class=dim style="font-size:12px">只能收回最外层节点</span><button onclick="tlBack('${s.id}')">收回（${h.take_back_one||10} 符文尘）</button></div>`;
  o+='</div>'}
 else o+=`<div class=dim style="margin-top:8px;font-size:12px">点任意节点看效果和加点。先从营火周围的入口往外点。</div>`;
 o+=`<div class=row style="margin-top:8px"><button onclick="tlReset(${!!(h.reset&&h.reset.free)})">全部重置${h.reset&&h.reset.free?'（本次免费）':'（200 符文尘）'}</button></div>`;return o}
async function tlPost(b,okm){if(UNIT)b.unit=UNIT;const r=await j('/api/act',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({acct:ACCT,body:b})});if(r.result&&r.result.success){toast(okm);await loadTl();refreshState&&refreshState()}else toast('失败：'+errText(r),7000)}
async function tlNode(id,attr){const b={action:'talent',node:id};if(attr)b.attr=attr;await tlPost(b,attr?'属性已设为 '+ATZ[attr]:'已点亮')}
async function tlTo(id,nm){if(!await ask(`沿最近的路一路点到「${nm}」？会花掉路上每个节点 1 点。`))return;await tlPost({action:'talent',to:id},'已点到「'+nm+'」')}
async function tlBack(id){if(!await ask('收回这个节点？花 10 符文尘（不用金币）。'))return;await tlPost({action:'talent',take_back:id},'已收回')}
async function tlReset(free){if(!await ask(free?'全部天赋重置？这次免费，之后每天一次 200 符文尘。':'全部天赋重置？花 200 符文尘（不用金币），每天一次。'))return;await tlPost({action:'talent',reset:true},'天赋已重置')}

async function tlAdd(id,nm){if(!await ask(`给「${nm}」加 1 点天赋？\n重置天赋要花等级数的符文尘。`))return;const r=await post({action:'talent',talent:id,points:1});if(r.result&&r.result.success){toast('已加点：'+nm);await loadTl();refreshState()}else toast('加点失败：'+errText(r),7000)}
async function tlLight(id,nm,c){if(!await ask(`点亮深渊天赋「${nm}」？花 ${c} 余烬。\n（每周可免费重置一次，返还 80%）`))return;const r=await j('/api/act',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({acct:ACCT,body:{action:'abyss',do:'talent',node:id}})});if(r.result&&r.result.success){toast('已点亮：'+nm);loadTl()}else toast('点亮失败：'+errText(r),7000)}
async function tlPick(id,i){const r=await j('/api/act',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({acct:ACCT,body:{action:'abyss',do:'mastery',node:id,pick:i}})});if(r.result&&r.result.success){toast('已切换精通效果');loadTl()}else toast('切换失败：'+errText(r),7000)}
let FX=null,FXIV='1h',FXT=null;
const FXC={};let FXSEQ=0;function openFx(){$('fx').style.display='flex';if(FXC[ACCT+'|'+FXIV]){FX=FXC[ACCT+'|'+FXIV];renderFx()}else if(!$('fxc').innerHTML.trim()||!FX)$('fxc').innerHTML='<div class=dim>加载中…</div>';loadFx();clearInterval(FXT);FXT=setInterval(()=>{if($('fx').style.display=='flex'&&!document.activeElement.closest('#fxform'))loadFx()},10000)}
function closeFx(){$('fx').style.display='none';clearInterval(FXT)}
async function loadFx(){const k=ACCT+'|'+FXIV,seq=++FXSEQ;$('fxc').classList.add('busy');let d;try{d=await j('/api/fx?acct='+ACCT+'&iv='+FXIV)}catch(e){d=null}if(seq!=FXSEQ)return;$('fxc').classList.remove('busy');if(!d)return;if(!d.error)FXC[k]=d;FX=d;if($('fx').style.display=='flex')renderFx()}
function setIv(v){FXIV=v;loadFx()}
function fxTime(t){t=t||'';if(/^\d{4}-\d\d-\d\dT/.test(t)){const d=new Date(t);if(!isNaN(d)){const z=new Date(d.getTime()+8*3600e3);const p=x=>String(x).padStart(2,'0');return p(z.getUTCMonth()+1)+'-'+p(z.getUTCDate())+' '+p(z.getUTCHours())+':'+p(z.getUTCMinutes())}}return t.replace(/ CST.*$/,'').replace(/^\w+ \d{4}-/,'')}
function fxTr(T,b,n){const a=T.slice(),out=[];let prev=null;const ba=b.asks&&b.asks[0]?+b.asks[0].price:null,bb=b.bids&&b.bids[0]?+b.bids[0].price:null;
 for(let i=a.length-1;i>=0;i--){const t=a[i],p=+t.price,o=a[i+1];let sd;if(o&&p>+o.price)sd='bid';else if(o&&p<+o.price)sd='ask';else if(prev)sd=prev;else sd=(ba!=null&&p>=ba)?'bid':(bb!=null&&p<=bb)?'ask':'bid';prev=sd;out.unshift(Object.assign({},t,{sd}))}
 return out.slice(0,n||10)}
function renderFx(){const f=FX||{},b=f.book||{},m=f.me||{},d=b.day||{};if(f.error){$('fxc').innerHTML='<div>'+f.error+'</div>';return}
 const asks=(b.asks||[]).slice(0,7).reverse(),bids=(b.bids||[]).slice(0,7);const NT=Math.max(8,asks.length+bids.length+1);const mx=Math.max(1,...asks.map(x=>x.qty),...bids.map(x=>x.qty));
 const row=(x,c)=>`<tr style="background:linear-gradient(to left,${c=='ask'?'rgba(255,122,107,.15)':'rgba(95,208,106,.15)'} ${x.qty/mx*100}%,transparent 0)"><td class=${c}>${x.price}</td><td>${x.qty}</td><td>${Math.round(x.price*x.qty)}</td></tr>`;
 const sp=(b.asks&&b.asks[0]&&b.bids&&b.bids[0])?(b.asks[0].price-b.bids[0].price):'-';
 let h=`<h3 style="margin:0 0 4px;color:var(--acc);display:flex;justify-content:space-between">金币交易所 <span style="display:flex;align-items:center;gap:8px"><span class=dim style="font-size:13px;font-weight:400">${ACCT}</span><button onclick="closeFx()">关闭 ✕</button></span></h3>
 <div class=dim style="margin-bottom:10px">最新价 <b style="color:var(--acc);font-size:18px">${b.last_price??'-'}</b> BOLT/币 · 今日 ${d.trades??'-'} 笔 · ${d.coins??'-'} 币 · ${Number(d.bolt||0).toLocaleString()} BOLT · 手续费 ${b.fee||''}（从卖币方扣）</div>
 <div class=fxbox style="margin-bottom:12px"><div class=ivs style="margin-bottom:6px">${['15m','1h','4h','1d'].map(v=>`<span class="${FXIV==v?'on':''}" onclick="setIv('${v}')">${v}</span>`).join('')}<span style="border:none;cursor:default" class=dim>K 线（BOLT/币）· 柱为成交币数</span></div><canvas id=fxcv style="width:100%;height:220px"></canvas></div>
 <div class=fxg><div class=fxbox><div class=dim style="margin-bottom:4px">挂单（卖 / 买）· 价差 ${sp}</div><table class=fxt><tr><th>价格</th><th>数量(币)</th><th>合计BOLT</th></tr>${asks.map(x=>row(x,'ask')).join('')}<tr><td colspan=3 style="text-align:center;color:var(--acc)">— ${b.last_price??''} —</td></tr>${bids.map(x=>row(x,'bid')).join('')}</table></div>
 <div class=fxbox><div class=dim style="margin-bottom:4px">最新 ${NT} 笔成交 <span style="font-size:11px"><span class=bid>绿买</span>/<span class=ask>红卖</span></span></div><table class=fxt><tr><th>时间</th><th>方向</th><th>价格</th><th>数量(币)</th><th>合计BOLT</th></tr>${fxTr(f.trades||[],b,NT).map(t=>`<tr class=${t.sd}><td>${fxTime(t.at).slice(-5)}</td><td class=${t.sd}>${t.sd=='bid'?'买入':'卖出'}</td><td class=${t.sd}>${t.price}</td><td class=${t.sd}><b>${t.qty}</b></td><td>${Number(t.paid||t.qty*t.price).toLocaleString()}</td></tr>`).join('')||'<tr><td colspan=5 class=dim>暂无</td></tr>'}</table></div></div>
 <div class=fxbox id=fxform style="margin-top:12px"><div style="margin-bottom:6px">我的余额：<b>${m.coins??'-'}</b> 金币 · <b>${Number(m.bolt||0).toLocaleString()}</b> BOLT 可用${Number(m.bolt_in_orders||0)?' · 挂单占用 '+Number(m.bolt_in_orders).toLocaleString()+' BOLT':''}</div>
 <div class=row>数量(币) <input id=fxq type=number min=1 step=1 style="width:90px"> 单价(BOLT/币) <input id=fxp type=number min=0.01 step=0.01 style="width:90px" value="${b.last_price||''}"> <span id=fxsum class=dim></span></div>
 <div class=row><button style="border-color:#5fd06a;color:#5fd06a" onclick="fxOrder('buy')">买入金币</button><button class=red onclick="fxOrder('sell')">卖出金币</button>
 <span class=dim style="font-size:12px">买入用交易所里的 BOLT；BOLT 需先从钱包充值（链上操作，面板不做）</span></div>
 <div class=dim style="margin:8px 0 4px">我的挂单</div>${(f.orders||[]).map(o=>`<div class=row style="font-size:13px"><span class=${o.side=='buy'?'bid':'ask'}>${o.side=='buy'?'买':'卖'}</span> ${o.qty??o.left??''} 币 @ ${o.price} <button class=red onclick="fxCancel(${o.id})">撤单</button></div>`).join('')||'<div class=dim style="font-size:12px">没有挂单</div>'}</div>
 <div class=row style="margin-top:10px"><button onclick="loadFx()">刷新</button><button onclick="closeFx()">关闭</button><span class=dim style="font-size:12px">每 10 秒自动刷新</span></div>`;
 const keep=[$('fxq')&&$('fxq').value,$('fxp')&&$('fxp').value];$('fxc').innerHTML=h;if(keep[0])$('fxq').value=keep[0];if(keep[1])$('fxp').value=keep[1];
 const upd=()=>{const q=+$('fxq').value,p=+$('fxp').value;$('fxsum').textContent=q>0&&p>0?'≈ '+Math.round(q*p).toLocaleString()+' BOLT':''};$('fxq').oninput=upd;$('fxp').oninput=upd;upd();drawFx()}
function drawFx(){const cv=$('fxcv');if(!cv)return;const C=(FX||{}).candles||[];const dpr=window.devicePixelRatio||1,W=cv.clientWidth,H=cv.clientHeight;cv.width=W*dpr;cv.height=H*dpr;const g=cv.getContext('2d');g.scale(dpr,dpr);
 if(!C.length){g.fillStyle='#b5ab9a';g.fillText('暂无数据',10,20);return}
 const L=40,Rr=8,T=8,VB=40,ph=H-T-VB-14;const hi=Math.max(...C.map(c=>+c.h)),lo=Math.min(...C.map(c=>+c.l));const rg=(hi-lo)||1;const y=v=>T+(hi-v)/rg*ph;const n=C.length,cw=(W-L-Rr)/n;const vm=Math.max(1,...C.map(c=>c.coins||0));
 g.font='10px sans-serif';g.strokeStyle='rgba(232,197,71,.12)';g.fillStyle='#b5ab9a';for(let i=0;i<=4;i++){const v=lo+rg*i/4,yy=y(v);g.beginPath();g.moveTo(L,yy);g.lineTo(W-Rr,yy);g.stroke();g.fillText((+v.toFixed(1))+'',4,yy+3)}
 C.forEach((c,i)=>{const o=+c.o,cl=+c.c,x=L+i*cw+cw/2,up=cl>=o;const col=up?'#5fd06a':'#ff7a6b';g.strokeStyle=col;g.fillStyle=col;g.beginPath();g.moveTo(x,y(+c.h));g.lineTo(x,y(+c.l));g.stroke();const bw=Math.max(1,cw*.6);const y1=y(Math.max(o,cl)),y2=y(Math.min(o,cl));g.fillRect(x-bw/2,y1,bw,Math.max(1,y2-y1));
  const vh=(c.coins||0)/vm*VB;g.globalAlpha=.45;g.fillRect(x-bw/2,H-14-vh,bw,vh);g.globalAlpha=1});
 g.fillStyle='#b5ab9a';[0,Math.floor(n/2),n-1].forEach(i=>{const t=fxTime(C[i].t);g.fillText(t,Math.min(W-90,Math.max(L,L+i*cw-20)),H-2)})}
async function fxOrder(side){const q=parseInt($('fxq').value),p=$('fxp').value;if(!(q>0&&+p>0)){toast('请填数量和单价');return}
 if(!await ask(`${side=='buy'?'买入':'卖出'} ${q} 金币，单价 ${p} BOLT，合计约 ${Math.round(q*p).toLocaleString()} BOLT？${side=='sell'?'\n（成交时从你得到的 BOLT 里扣 2.5% 燃烧）':''}\n能立即成交的部分按对手价成交，其余挂着等。`))return;
 const r=await j('/api/fx/order',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({acct:ACCT,side,qty:q,price:p})});
 if(r.result&&r.result.success){toast('已下单',5000);$('fxq').value='';loadFx()}else toast('下单失败：'+errText(r),7000)}
async function fxCancel(id){if(!await ask('撤销这笔挂单？'))return;const r=await j('/api/fx/cancel',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({acct:ACCT,order:id})});if(r.result&&r.result.success){toast('已撤单');loadFx()}else toast('撤单失败：'+errText(r),7000)}
window.addEventListener('resize',()=>{if($('fx')&&$('fx').style.display=='flex')drawFx()});

let QM=null;const RANKZ={sergeant:'军士',centurion:'百夫长',chiliarch:'千夫长',general:'将军',marshal:'元帅'};
const QMC={};let QMSEQ=0;
function qmShown(){return $('qmw').style.display=='flex'}
async function openQm(){$('qmw').style.display='flex';if(QMC[ACCT]){QM=QMC[ACCT];renderQm()}else{QM=null;$('qmc').innerHTML='<div class=dim>军需官加载中…</div>'}await loadQm()}
async function loadQm(){const seq=++QMSEQ;$('qmc').classList.add('busy');let d;try{d=await j('/api/qm?acct='+ACCT)}catch(e){d=null}if(seq!=QMSEQ)return;$('qmc').classList.remove('busy');
 if(!d){if(!QM)$('qmc').innerHTML='<div>加载失败</div>';return toast('军需官读取失败')}if(!d.error)QMC[ACCT]=d;QM=d;if(qmShown())renderQm()}
function closeQm(){$('qmw').style.display='none'}
function renderQm(){const d=QM;if(!d||d.error){$('qmc').innerHTML='<div>'+((d&&d.error)||'加载失败')+'</div><div class=row><button onclick="closeQm()">关闭</button></div>';return}
 const keep={};document.querySelectorAll('#qmc input[id^=qmq]').forEach(e=>keep[e.id]=e.value);const selH=$('qmh')&&$('qmh').value;
 const B=d.deeds_banked||0;const dis=(p)=>(!d.in_camp||p>B)?'disabled':'';const rk=d.rank||{};const nx=rk.next;const bn=d.banner||{};const tp=d.temper||{};
 const rkName=rk.now?(rk.now.name&&rk.now.name.zh||RANKZ[rk.now.title]||rk.now.title):'无';
 let h=`<div class=qh><div><div class=qt>⚔️ 军需官</div><div class=dim style="font-size:12px">用溢出战功兑换称号、战旗、锤炼和物资</div></div><button class=qx onclick="closeQm()">✕</button></div>
 <div class=qstat><div><span>溢出战功</span><b>${B.toLocaleString()}</b></div><div><span>当前军衔</span><b style="font-size:16px">${rkName}</b>${rk.now&&rk.now.discount?`<i>兑换折扣 ${rk.now.discount}</i>`:''}</div><div><span>主角位置</span><b style="font-size:16px;color:${d.in_camp?'#6fd07a':'#e06c6c'}">${d.in_camp?'在营地':'不在营地'}</b>${d.in_camp?'':'<i>需回营地才能兑换</i>'}</div></div>`;
 h+=`<div class=qg2><div class=qs><div class=qst>🎖️ 军衔晋升<span>逐级一次</span></div>`+(nx?`<div class=qn>${nx.name&&nx.name.zh||RANKZ[nx.title]||nx.title}</div><div class=qd>兑换折扣 ${nx.discount}${nx.effect?` · 精英伤害 ${nx.effect.vs_elites||'-'} · 宝物 ${nx.effect.better_drops||'-'}`:''}</div><div class=qf><span class=qc>${nx.deeds} 战功</span><button class=qb ${dis(nx.deeds)} onclick="qmGo('rank',null,${nx.deeds},'军衔 ${nx.name&&nx.name.zh||nx.title}')">晋升</button></div>`:'<div class=dim>军衔已到顶</div>')+`</div>
 <div class=qs><div class=qst>🚩 部落战旗<span>+${bn.hours||4} 小时</span></div><div class=qd>攻击 ${bn.gives&&bn.gives.attack||'-'} · 采集 ${bn.gives&&bn.gives.gathered||'-'} · 宝物 ${bn.gives&&bn.gives.better_drops||'-'}</div><div class=qd>需要军衔：${RANKZ[bn.needs]||bn.needs||'-'}</div><div class=qf><span class=qc>${bn.deeds} 战功</span><button class=qb ${dis(bn.deeds)} onclick="qmGo('banner',null,${bn.deeds},'部落战旗')">兑换</button></div></div></div>`;
 const hs=(tp.heroes||[]).slice().sort((a,b)=>(b.main-a.main)||((b.level_hero||0)-(a.level_hero||0)));const cur=selH||UNIT||d.main_hero;
 const hl=x=>(x.main?'主角·':'')+(x.kind=='lord'?'魔王 ':(GRD[x.grade]||''))+' '+x.hero+(x.level_hero?' · L'+x.level_hero:'')+' · 锤炼 '+x.level+'/'+(tp.most||30);
 h+=`<div class=qs><div class=qst>🔨 锤炼英雄<span>每级：对怪伤害 +1、护甲 +1</span></div><div class=row style="gap:8px;flex-wrap:wrap;align-items:center"><select id=qmh class=qsel onchange="qmT()">${hs.map(x=>`<option value=${x.hero} ${x.hero==cur?'selected':''}>${hl(x)}</option>`).join('')}</select><span id=qmtp class=qc></span><button id=qmtb class=qb onclick="qmTemper()">锤炼 +1</button></div></div>`;
 h+=`<div class=qs><div class=qst>📦 物资<span>每次 1–100 份</span></div><div class=qwg>`;
 (d.wares||[]).forEach((w,i)=>{const nm=(w.name&&w.name.zh||w.item)+(w.grade?`（${w.grade}阶）`:'');const mx=Math.max(0,Math.min(100,Math.floor(B/w.deeds)));const v=keep['qmq'+i]||1;
  h+=`<div class=qw><div class=qwn>${nm}</div><div class=qd>${w.qty?`每份 ${w.qty} 个 · `:''}${w.deeds} 战功/份 · 最多 ${mx} 份</div>
  <div class=qstep><button onclick="qmStep(${i},-1)">−</button><input id=qmq${i} type=number min=1 max=${Math.max(1,mx)} value=${v} oninput="qmTot(${i})"><button onclick="qmStep(${i},1)">+</button><button class=qmax ${mx<1?'disabled':''} onclick="qmMax(${i})">最大</button></div>
  <div class=qf><span class=qc id=qmt${i}></span><button class=qb ${dis(w.deeds)} onclick="qmWare(${i})">兑换</button></div></div>`});
 h+=`</div></div>`;$('qmc').innerHTML=h;qmT();(d.wares||[]).forEach((w,i)=>qmTot(i))}
function qmMx(i){const w=QM.wares[i];return Math.max(0,Math.min(100,Math.floor((QM.deeds_banked||0)/w.deeds)))}
function qmTot(i){const w=QM.wares[i];const q=Math.floor(+$('qmq'+i).value||0);const t=q*w.deeds;const el=$('qmt'+i);el.textContent=`合计 ${t} 战功`+(w.qty?` · 得 ${q*w.qty} 个`:'');el.style.color=t>(QM.deeds_banked||0)?'#e06c6c':''}
function qmStep(i,dv){const e=$('qmq'+i);e.value=Math.max(1,Math.min(100,(Math.floor(+e.value||0))+dv));qmTot(i)}
function qmMax(i){const m=qmMx(i);if(m<1)return toast('溢出战功不够');$('qmq'+i).value=m;qmTot(i)}
function qmT(){const t=QM.temper||{};const id=+$('qmh').value;const x=(t.heroes||[]).find(h=>h.hero==id);if(!x)return;const p=x.next_deeds;const full=x.level>=(t.most||30);
 $('qmtp').textContent=full?'已满级':'下一级 '+p+' 战功';$('qmtb').disabled=full||!QM.in_camp||p>(QM.deeds_banked||0)}
function qmTemper(){const id=+$('qmh').value;const x=(QM.temper.heroes||[]).find(h=>h.hero==id);qmGo('temper',{hero:id},x.next_deeds,'锤炼 '+$('qmh').selectedOptions[0].textContent.split(' · 锤炼')[0]+' 到 '+(x.level+1)+' 级')}
function qmWare(i){const w=QM.wares[i];const q=Math.floor(+$('qmq'+i).value||0);if(q<1||q>100)return toast('数量 1–100');const tot=q*w.deeds;if(tot>(QM.deeds_banked||0))return toast('溢出战功不够');
 qmGo(w.item,{qty:q},tot,(w.name&&w.name.zh||w.item)+' '+(w.qty?q*w.qty+' 个':q+' 个'))}
const SHZ={wheat_seed:'小麦种子',carrot_seed:'胡萝卜种子',corn_seed:'玉米种子',pumpkin_seed:'南瓜种子',herb:'草药',recipe_stew:'炖菜',recipe_pie:'馅饼',recipe_veggie_soup:'蔬菜汤',recipe_skewer:'烤串',recipe_meat_pie:'肉馅饼',recipe_bone_broth:'骨汤',recipe_hunter_sandwich:'猎人三明治',recipe_bread_soup:'面包汤',recipe_corn_wrap:'玉米卷',recipe_herb_loaf:'草药面包',recipe_frost_bread:'霜面包',recipe_marrow_bread:'骨髓面包',recipe_rations:'行军口粮'};
const SHI={wheat_seed:'🌾',carrot_seed:'🥕',corn_seed:'🌽',pumpkin_seed:'🎃',herb:'🌿'};
const SHD={wheat_seed:'种出小麦，4 小麦做 1 面包',carrot_seed:'种出胡萝卜',corn_seed:'种出玉米',pumpkin_seed:'种出南瓜',herb:'做绷带、汤和药',recipe_stew:'3 肉 2 胡萝卜',recipe_pie:'2 南瓜 3 小麦',recipe_veggie_soup:'2 胡萝卜 2 玉米 1 草药',recipe_skewer:'2 烤肉 1 胡萝卜',recipe_meat_pie:'饱食 90 · 回血 70',recipe_bone_broth:'饱食 40 · 回血 110',recipe_hunter_sandwich:'攻击 +3% · 暴伤 +5%（8 战）',recipe_bread_soup:'经验 +5%（8 战）',recipe_corn_wrap:'闪避格挡 +2%（8 战）',recipe_herb_loaf:'毒抗 +12% · 对野兽 +6%',recipe_frost_bread:'火抗 +12% · 对魔物 +6%',recipe_marrow_bread:'暗抗 +12% · 对亡灵 +6%',recipe_rations:'攻击 +4% · 受伤 −4%'};
const SHG=[['🍲 料理食谱','精致与丰盛菜',['recipe_stew','recipe_pie','recipe_veggie_soup','recipe_skewer','recipe_meat_pie','recipe_bone_broth']],['🥖 面包增益食谱','吃了带战斗增益',['recipe_hunter_sandwich','recipe_bread_soup','recipe_corn_wrap','recipe_herb_loaf','recipe_frost_bread','recipe_marrow_bread','recipe_rations']]];
let SH=null,SHSEQ=0;const SHC={};
function shShown(){return $('shw').style.display=='flex'}
function closeSh(){$('shw').style.display='none'}
async function openSh(){$('shw').style.display='flex';if(SHC[ACCT+'|'+(UNIT||'')]){SH=SHC[ACCT+'|'+(UNIT||'')];renderSh()}else{SH=null;$('shc').innerHTML='<div class=dim>营地商店加载中…</div>'}await loadSh()}
async function loadSh(){const seq=++SHSEQ;let d;try{d=await j('/api/shop?acct='+ACCT+(UNIT?'&unit='+UNIT:''))}catch(e){d=null}if(seq!=SHSEQ)return;
 if(!d||d.error){if(!SH)$('shc').innerHTML='<div>'+((d&&d.error)||'加载失败')+'</div><div class=row><button onclick="closeSh()">关闭</button></div>';else toast('商店刷新失败');return}SHC[ACCT+'|'+(UNIT||'')]=d;SH=d;if(shShown())renderSh()}
function shCost(p,q){return Math.ceil(p*q-1e-9)}
function shMx(i){const g=SH.goods[i];return Math.max(0,Math.min(200,Math.floor((SH.coins||0)/g.price)))}
function renderSh(){const d=SH;const ic=d.in_camp;const C=d.coins||0;const keep={};document.querySelectorAll('#shc input[id^=shq]').forEach(e=>keep[e.id]=e.value);
 let h=`<div class=qh><div><div class=qt>🏪 营地商店</div><div class=dim style="font-size:12px">用金币购买种子、草药和食谱卷轴（面包需自己做或去市场买）</div></div><button class=qx onclick="closeSh()">✕</button></div>
 <div class=qstat><div><span>金币</span><b>${(+C).toLocaleString()}</b></div><div><span>已学食谱</span><b>${d.recipes.filter(r=>r.known).length}/${d.recipes.length}</b></div><div><span>${UNIT?'英雄位置':'主角位置'}</span><b style="font-size:16px;color:${ic?'#6fd07a':'#e06c6c'}">${ic?'在营地':'不在营地'}</b>${ic?'':'<i>需回营地才能购买</i>'}</div></div>`;
 h+=`<div class=qs><div class=qst>🌱 种子与草药<span>每次 1–200 个</span></div><div class=qwg>`;
 d.goods.forEach((g,i)=>{const have=(d.inv||{})[g.item];const mx=shMx(i);const v=keep['shq'+i]||1;
  h+=`<div class=qw><div class=qwn>${SHI[g.item]||''} ${SHZ[g.item]||g.item}</div><div class=qd>${SHD[g.item]||''} · ${g.price} 金/个${have?` · 持有 ${have}`:''}</div>
  <div class=qstep><button onclick="shStep(${i},-1)">−</button><input id=shq${i} type=number min=1 max=${Math.max(1,mx)} value=${v} oninput="shTot(${i})"><button onclick="shStep(${i},1)">+</button><button class=qmax ${mx<1?'disabled':''} onclick="shMax(${i})">最大</button></div>
  <div class=qf><span class=qc id=sht${i}></span><button class=qb ${(!ic||g.price>C)?'disabled':''} onclick="shBuy('${g.item}',${i})">购买</button></div></div>`});
 h+=`</div></div>`;
 const RM={};d.recipes.forEach(r=>RM[r.item]=r);
 SHG.forEach(([t,sub,ks])=>{h+=`<div class=qs style="margin-top:10px"><div class=qst>${t}<span>${sub} · 学会永久可做</span></div><div class=qwg>`;
  ks.forEach(k=>{const r=RM[k];if(!r)return;h+=`<div class=qw ${r.known?'style="opacity:.55"':''}><div class=qwn>📜 ${SHZ[k]||k}${r.known?' <span style="color:#6fd07a;font-size:12px;font-weight:400">✓ 已学会</span>':''}</div><div class=qd>${SHD[k]||''}</div><div class=qf><span class=qc>${r.price.toLocaleString()} 金</span><button class=qb ${(!ic||r.price>C||r.known)?'disabled':''} onclick="shBuy('${k}',-1,${r.price})">${r.known?'已学':'购买'}</button></div></div>`});
  h+=`</div></div>`});
 $('shc').innerHTML=h;d.goods.forEach((g,i)=>shTot(i))}
function shTot(i){const g=SH.goods[i];const q=Math.floor(+$('shq'+i).value||0);const t=shCost(g.price,q);const el=$('sht'+i);el.textContent=`合计 ${t} 金`;el.style.color=t>(SH.coins||0)?'#e06c6c':''}
function shStep(i,dv){const e=$('shq'+i);e.value=Math.max(1,Math.min(200,Math.floor(+e.value||0)+dv));shTot(i)}
function shMax(i){const m=shMx(i);if(m<1)return toast('金币不够');$('shq'+i).value=m;shTot(i)}
async function shBuy(item,i,price){let q=1,cost=price;if(i>=0){q=Math.floor(+$('shq'+i).value||0);if(q<1||q>200)return toast('数量 1–200');cost=shCost(SH.goods[i].price,q)}
 if(cost>(SH.coins||0))return toast('金币不够');if(!await ask(`花 ${cost} 金币购买 ${SHZ[item]||item}${i>=0?' ×'+q:''}？`))return;
 const r=await j('/api/act',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({acct:ACCT,body:Object.assign({action:'shop',item,qty:q},UNIT?{unit:+UNIT}:{})})});
 const x=r.result||r;if(x&&x.success){toast('购买成功 · 花费 '+cost+' 金',5000);await loadSh();refreshState&&refreshState()}else toast('购买失败：'+errText(r),7000)}
async function qmGo(item,extra,cost,label){if(!await ask(`用 ${cost} 溢出战功兑换 ${label}？`))return;
 const r=await j('/api/act',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({acct:ACCT,body:Object.assign({action:'requisition',item},extra||{})})});
 const x=r.result||r;if(x&&x.success){const got=x.got?Object.entries(x.got).map(([k,v])=>k+'×'+v).join('、'):'';toast(`兑换成功 · 花费 ${x.spent??cost} 战功${got?' · 得到 '+got:''} · 剩余 ${x.deeds_banked??''}`,6000);await loadQm();refreshState&&refreshState()}
 else toast('兑换失败：'+errText(r),7000)}
const MZ=Object.assign({},GN,{crystal:'灵晶',dust:'卢恩尘',shard:'星屑',iron_ore:'铁矿',mithril:'秘银',ancient_wood:'古木',rare_hide:'稀有兽皮',spirit_grain:'灵谷',boar_king_tusk:'猪王獠牙',white_antler:'白鹿角',lucky_foot:'幸运兔脚',slime_core:'史莱姆核',fox_tail:'狐尾',silver_tail:'银狐尾',beaver_tooth:'河狸牙',dam_heartwood:'坝心木',wolf_fang:'狼牙',alpha_fang:'头狼牙',spider_silk:'蛛丝',venom_sac:'毒囊',curled_horn:'卷角',rotten_flesh:'腐肉',unrotting_heart:'不腐之心',skull:'头骨',cursed_skull:'诅咒头骨',scorpion_shell:'蝎壳',stinger:'毒刺',imp_horn:'小鬼角',ember_core:'余烬核',ectoplasm:'灵质',soul_wick:'魂芯',vampire_fang:'吸血鬼牙',bloodmoon_stone:'血月石',frost_dust:'霜尘',phylactery_shard:'命匣碎片',gargoyle_wing:'石像鬼翼',watcher_eye:'守望者之眼',dryad_heart:'树精之心',hare_charm:'兔符',beaver_file:'河狸锉',soul_incense:'魂香',silk_net:'丝网',fire_bomb:'火焰弹',rot_compost:'腐殖肥',stone_charm:'石符',
 carrot:'胡萝卜',corn:'玉米',pumpkin:'南瓜',roast:'烤肉',stew:'炖菜',pie:'馅饼',bandage:'绷带',corn_cake:'玉米饼',veggie_soup:'蔬菜汤',skewer:'烤串',meat_pie:'肉馅饼',bone_broth:'骨汤',feast:'盛宴',gel_bandage:'凝胶绷带',tusk_broth:'獠牙汤',antler_soup:'鹿角汤',bear_cake:'熊脂饼',fried_scorpion:'炸蝎子',night_draught:'夜行药剂',hunter_draught:'猎人药剂',tiger_draught:'猛虎药剂',bone_draught:'骨药剂',stone_draught:'石肤药剂',spirit_draught:'灵魂药剂',blood_draught:'血药剂',frost_draught:'寒霜药剂',
 wakestone:'启灵石',shiftrune:'易符石',addrune:'添符石',whetstone:'磨刀石',plating:'护甲片',clearwater:'净水',crownseal:'王冠印',goldmelt:'熔金石',stormstone:'乱流石',starseal:'星辉印',oraclestone:'神谕石',voidstone:'湮灭石',chancestone:'机会石',blessstone:'祝福石',chiselstone:'凿孔石',linkstone:'链结石',essence_fury:'怒火精华',essence_hawk:'鹰眼精华',essence_bear:'巨熊精华',essence_iron:'铁壁精华',essence_magpie:'喜鹊精华',essence_sage:'智者精华',blightheart:'腐化之心',mirrorglass:'镜玻璃'});
const GEMZ={ruby:'红宝石',sapphire:'蓝宝石',topaz:'黄玉',emerald:'祖母绿',amethyst:'紫水晶'};
function mzn(k){if(MZ[k])return MZ[k];let m=k.match(/^gem_(\w+)_(\d)$/);if(m)return (GEMZ[m[1]]||m[1])+' '+m[2]+'阶';m=k.match(/^recipe_(.+)$/);if(m)return '食谱·'+(MZ[m[1]]||m[1]);return k}
const MKG={all:'全部',currency:'通货',gem:'宝石',essence:'精华',material:'材料',food:'食物/种子'};
let MX={type:'goods',group:'all',goods:null,slot:'',rarity:'',sort:'price',data:null,cur:null};
let MKC={},MKSEQ=0;function openMk(){$('mk').style.display='flex';loadMk()}
async function loadMk(more){const q=new URLSearchParams({acct:ACCT,...(UNIT?{unit:UNIT}:{}),type:MX.type=='gear'?'gear':'goods',sort:MX.type=='gear'?MX.sort:'price'});if(MX.type=='goods'&&MX.goods)q.set('goods',MX.goods);if(MX.type=='gear'){if(MX.slot)q.set('slot',MX.slot);if(MX.rarity)q.set('rarity',MX.rarity)}
 if(more&&MX.cur!=null)q.set('cursor',MX.cur);const key=q.toString(),seq=++MKSEQ;
 if(!more){const c=MKC[key];if(c){MX.data=c;MX.cur=c.next_cursor;renderMk()}else if(!$('mkc').innerHTML.trim())$('mkc').innerHTML='<div class=dim>加载中…</div>'}
 $('mkc').classList.add('busy');let d;try{d=await j('/api/mkt?'+key)}catch(e){d=null}if(seq!=MKSEQ)return;$('mkc').classList.remove('busy');if(!d||d.error){toast((d&&d.error)||'交易所数据读取失败，请再点一次',5000);if(MX.goods&&!more)MX.goods=null;if(!MX.data||MX.data.error)return;return renderMk()}if(d.stale)toast('游戏服务器忙，先显示 '+d.cached+' 秒前的数据',3000);
 if(more&&MX.data){MX.data.listings=MX.data.listings.concat(d.listings||[])}else{MX.data=d;MKC[key]=d}MX.cur=d.next_cursor;renderMk()}
function mkSlot(k){MX.slot=k;MX.cur=null;loadMk()}function mkRar(k){MX.rarity=k;MX.cur=null;loadMk()}function mkSort(k){MX.sort=k;MX.cur=null;loadMk()}
function mkBidTbl(B,all){B=B.slice().sort((a,b)=>all?(a.goods<b.goods?-1:a.goods>b.goods?1:b.each-a.each):b.each-a.each);MKB=B;  // 2026-11-21 18:06 user: sell to a buy order from the 求购单 list
 return `<h4>求购单${all?'（全部物品）':''}</h4>`+(B.length?`<div class=tbl style="grid-template-columns:${all?'minmax(0,1.3fr) ':''}minmax(0,1.2fr) repeat(3,minmax(0,1fr)) auto">${all?'<b>物品</b>':''}<b>买家</b><b>出价/个</b><b>还要</b><b>到期</b><b></b>`+
 B.map((x,i)=>{const have=((ST&&ST.bag)||{})[x.goods]||0;const btn=x.buyer==ACCT?'<span></span>':(have>0?`<button style="padding:2px 8px;border-color:#7ad0a0;color:#7ad0a0" onclick="bidSell(${i})">卖出</button>`:'<span class=dim style="font-size:12px">无货</span>');
  return `${all?`<span>${mzn(x.goods)}</span>`:''}<span>${x.buyer}${x.buyer==ACCT?' <span class=dim>(我)</span>':''}</span><span style="color:#7ad0a0">${x.each}</span><span>${x.qty}</span><span class=dim style="font-size:12px">${tShort(x.expires_at)}</span>${btn}`}).join('')+'</div>':'<div class=dim>暂无求购</div>')}
let MKB=[];
async function bidSellGo(body,msg){if(msg&&!await ask(msg))return;const r=await j('/api/act',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({acct:ACCT,body})});
 const x=r.result||{};if(x.success){const sb=x.sold_to_bids;let got=0,n=0;if(Array.isArray(sb))sb.forEach(t=>{n+=+(t.qty||0);got+=+(t.coins||t.paid||t.total||0)});
  toast('已卖出'+(n?' '+n+' 个':'')+(got?' · 得 '+Math.round(got*100)/100+' 币':'')+(x.listing||x.listed?' · 余下已挂单':''),7000);await loadMk();if(!UNIT)refreshState()}else toast('卖出失败：'+errText(r),7000)}
async function bidSell(i){const x=MKB[i];if(!x)return;const have=((ST&&ST.bag)||{})[x.goods]||0;const mx=Math.min(have,x.qty);if(!(mx>0))return toast('背包里没有 '+mzn(x.goods));
 const n=await askQty('卖出到求购单（注意）',`卖给 ${x.buyer} 的求购单：${mzn(x.goods)}，${x.each} 币/个\n背包 ${have}，对方还要 ${x.qty}\n同价或更高的求购单会先成交，卖不完的部分会按此价挂单。`,mx,mx,n=>`卖出 ${n} 个，约 ${Math.floor(n*x.each*100)/100} 币（营地抽成另计）`);if(!(n>0))return;
 bidSellGo({action:'sell',goods:x.goods,qty:n,price:x.each},'')}
function tShort(t){if(/^\d{4}-\d\d-\d\dT/.test(String(t||''))){const d=new Date(new Date(t).getTime()+8*3600e3);if(!isNaN(d))return `${String(d.getUTCMonth()+1).padStart(2,'0')}-${String(d.getUTCDate()).padStart(2,'0')} ${String(d.getUTCHours()).padStart(2,'0')}:${String(d.getUTCMinutes()).padStart(2,'0')}`}const m=String(t||'').match(/(\d{4})-(\d\d)-(\d\d)\s+(\d{1,2}):(\d\d)\s*([AP]M)?/);if(!m)return t||'';let h=+m[4];if(m[6]=='PM'&&h<12)h+=12;if(m[6]=='AM'&&h==12)h=0;return `${m[2]}-${m[3]} ${String(h).padStart(2,'0')}:${m[5]}`}
function mkView(g){MX.goods=g;MX.cur=null;const c=MKC[new URLSearchParams({acct:ACCT,type:'goods',sort:'price',goods:g}).toString()];if(!c){$('mkc').innerHTML=`<div style="display:flex;justify-content:space-between;align-items:center"><h3 style="margin:0">🏪 营地交易所</h3><button onclick="$('mk').style.display='none'">关闭 ✕</button></div><div class=row style="gap:8px;align-items:center;margin:12px 0"><button onclick="MX.goods=null;loadMk()">‹ 返回</button><b>${mzn(g)}</b></div><div class=dim style="padding:24px 0;text-align:center">⏳ 正在读取 ${mzn(g)} 的卖单…</div>`}loadMk()}
function mkTab(t){MX.type=t;MX.goods=null;MX.cur=null;loadMk()}
function renderMk(){const d=MX.data||{};if(d.error){$('mkc').innerHTML='<div>'+d.error+'</div>';return}
 let h=`<div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:nowrap"><div style="min-width:0;display:flex;flex-wrap:wrap;align-items:baseline;gap:4px 10px"><h3 style="margin:0">🏪 营地交易所</h3><span style="font-size:13px">${UNIT?'英雄':'主角'}金币 <b style="color:#f0c35a">${d.coins??'-'}</b> · ${d.in_camp?'<span class=up>在营地</span>':'<span class=down>不在营地，不能购买</span>'}</span></div><button style="flex:none;margin-left:auto" onclick="$('mk').style.display='none'">关闭 ✕</button></div>
 <div class=row style="gap:6px;margin:8px 0"><button class="${MX.type=='goods'?'on':''}" onclick="mkTab('goods')">物品</button><button class="${MX.type=='gear'?'on':''}" onclick="mkTab('gear')">装备</button><button class="${MX.type=='bids'?'on':''}" onclick="mkTab('bids')">求购单</button><span class=dim>市场抽成 ${Math.round((d.fee||0.06)*100)}%（卖方付）</span></div>`;
 if(MX.type=='goods'){
  if(!MX.goods){const gr=d.groups||{};const sm=(d.summary&&d.summary.goods)||[];const keys=['all'].concat(Object.keys(gr));
   h+=`<div class=row style="gap:6px;flex-wrap:wrap;margin-bottom:8px">${keys.map(k=>`<button class="${MX.group==k?'on':''}" onclick="MX.group='${k}';renderMk()">${MKG[k]||k}</button>`).join('')}</div>`;
   const inG=MX.group=='all'?null:new Set(gr[MX.group]||[]);const bids=((d.summary&&d.summary.bids)||[]).reduce((a,b)=>(a[b.goods]=b,a),{});
   const rows=sm.filter(x=>!inG||inG.has(x.goods));
   h+=`<div class=tbl style="grid-template-columns:minmax(0,1.4fr) repeat(4,minmax(0,1fr)) auto"><b>物品</b><b>最低卖价</b><b>在售数量</b><b>卖单数</b><b>求购最高</b><span></span>`+
    rows.map(x=>`<span>${mzn(x.goods)}</span><span style="color:#f0c35a">${x.low}</span><span>${x.qty}</span><span>${x.listings}</span><span>${bids[x.goods]?'<span style="color:#7ad0a0">'+bids[x.goods].high+'</span> <span class=dim>×'+bids[x.goods].qty+'</span>':'<span class=dim>-</span>'}</span><button onclick="mkView('${x.goods}')">查看</button>`).join('')+`</div>`+(rows.length?'':'<div class=dim>这个分类暂时没人挂卖</div>');
  }else{const L=(d.listings||[]).slice().sort((a,b)=>a.price_each-b.price_each);const low=L[0]?L[0].price_each:0;
   h+=`<div class=row style="gap:8px;align-items:center;flex-wrap:wrap;margin-bottom:8px"><button onclick="MX.goods=null;loadMk()">‹ 返回</button><b>${mzn(MX.goods)}</b><span class=dim>共 ${L.reduce((a,b)=>a+b.qty,0)} 个在售</span></div>
   <div class=row style="gap:6px;align-items:center;flex-wrap:wrap;margin-bottom:10px;padding:8px;border:1px solid var(--line);border-radius:8px">批量买入（从最便宜的买起）数量 <input id=mkbq type=number min=1 value=10 style="width:80px"> 单价不超过 <input id=mkbm type=number step=0.01 min=0 value=${low} style="width:80px"><button ${d.in_camp?'':'disabled'} onclick="mkBulk()">买入</button></div>
   <h4>卖单</h4><div class=tbl style="grid-template-columns:repeat(4,minmax(0,1fr)) auto auto"><b>卖家</b><b>单价</b><b>剩余</b><b>批量</b><b>数量</b><span></span>`+
   L.map((x,i)=>`<span>${x.seller}</span><span style="color:#f0c35a">${x.price_each}</span><span>${x.qty}</span><span class=dim>${x.per>1?x.per+' 个 '+x.price+' 币':'单个'}</span><input id=mkq${i} type=number min=1 max=${x.qty} value=${Math.min(x.qty,x.per||1)} style="width:64px"><button ${d.in_camp?'':'disabled'} onclick="mkBuy(${i})">买</button>`).join('')+`</div>`+(L.length?'':'<div class=dim>没有卖单</div>')+mkBidTbl(d.bids||[],false)}
 }else if(MX.type=='bids'){h+=mkBidTbl(d.bids||[],true)}else{
  const ch=(k,v,cur,fn,col)=>`<button class="chip ${cur==k?'on':''}" ${col&&cur!=k?`style="color:${col}"`:''} onclick="${fn}('${k}')">${v}</button>`;
  h+=`<div class=chips><b>部位</b>${ch('','全部',MX.slot,'mkSlot')}${Object.entries(SN).map(([k,v])=>ch(k,v,MX.slot,'mkSlot')).join('')}</div>
  <div class=chips><b>品质</b>${ch('','全部',MX.rarity,'mkRar')}${['plain','runed','treasured','set','mythic'].map(k=>ch(k,RN[k],MX.rarity,'mkRar',RC[k])).join('')}</div>
  <div class=chips><b>排序</b>${[['price','价格低→高'],['new','最新上架'],['level','等级'],['damage','伤害'],['armor','护甲']].map(([k,v])=>ch(k,v,MX.sort,'mkSort')).join('')}</div>`;
  const L=d.listings||[];
  h+=`<div class=grid style="margin-top:8px">${L.map((x,i)=>`<div class=gc>${card(x.item,'mk')}<div class=ft><span><b style="color:#f0c35a">${x.price}</b> 币 <span class=dim style="font-size:12px">${x.seller}</span></span><button ${d.in_camp?'':'disabled'} onclick="mkBuyGear(${i})">买</button></div></div>`).join('')}</div>`+(L.length?'':'<div class=dim>没有符合的装备</div>')+(MX.cur!=null?`<div class=row style="margin-top:8px;justify-content:center"><button onclick="loadMk(1)">加载更多</button></div>`:'');
 }
 $('mkc').innerHTML=h}
async function mkPost(body,msg){if(!await ask(msg))return;if(UNIT)body=Object.assign({unit:+UNIT},body);const r=await j('/api/act',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({acct:ACCT,body})});
 const x=r.result||{};if(x.success){toast('购买成功'+(x.spent!=null?' · 花费 '+x.spent+' 币':'')+(x.short?' · 不足 '+x.short:''),6000);await loadMk();refreshState()}else toast('购买失败：'+errText(r),7000)}
function mkBuy(i){const L=(MX.data.listings||[]).slice().sort((a,b)=>a.price_each-b.price_each);const x=L[i];const q=Math.floor(+$('mkq'+i).value||0);if(q<1||q>x.qty)return toast('数量不对');
 mkPost({action:'buy',listing:x.id,qty:q},`从 ${x.seller} 买 ${mzn(x.goods)} ${q} 个，约 ${Math.ceil(q*x.price_each*100)/100} 币（按批量取整）？`)}
function mkBulk(){const q=Math.floor(+$('mkbq').value||0),m=+$('mkbm').value;if(q<1||!(m>0))return toast('数量或单价不对');
 mkPost({action:'buy',goods:MX.goods,qty:q,max_each:m},`买入 ${mzn(MX.goods)} ${q} 个，从最便宜的买起，单价不超过 ${m}，最多约 ${Math.ceil(q*m)} 币？`)}
function mkDetail(x){const it=x.item;const c=RC[it.rarity]||'#888';const af=(it.affixes||[]).map(a=>`<div>${a.zh||a.name_zh||a.text_zh||a.name||a.id} ${a.value!=null?a.value:''}</div>`).join('');
 openDlg(`<h3 style="margin:0;color:${c}">${it.name_zh||it.name}</h3><div class=dim>${SN[it.slot]||it.slot} · L${it.level} · ${RN[it.rarity]||it.rarity}${it.unidentified?' · 未鉴定':''}</div>${it.damage!=null?'<div>伤害 '+it.damage+'</div>':''}${it.armor!=null?'<div>护甲 '+it.armor+'</div>':''}${it.implicit?'<div>固有：'+(it.implicit.name_zh||it.implicit.name||it.implicit.id)+' '+(it.implicit.value??'')+'</div>':''}${(it.grants||[]).map(aff).join('')}${af}${it.as_weapon_zh?'<div class=dim>'+it.as_weapon_zh+'</div>':''}${fxHtml(it)}<div>耐久 ${it.durability}/${it.durability_max}</div><div style="margin-top:6px">售价 <b style="color:#f0c35a">${x.price}</b> 币 · 卖家 ${x.seller}</div><div class=row><button ${MX.data.in_camp?'':'disabled'} onclick="closeDlg();mkBuyGear(${MX.data.listings.indexOf(x)})">买</button><button onclick="closeDlg()">关闭</button></div>`)}
function mkBuyGear(i){const x=MX.data.listings[i];mkPost({action:'buy',listing:x.id},`花 ${x.price} 币买「${x.item.name_zh||x.item.name}」（${x.seller}）？`)}
function openDlg(h){$('dlgc').innerHTML=h;$('dlg').style.display='flex'}function closeDlg(){$('dlg').style.display='none'}
// 2026-11-18 深渊配装卡片：GET /api/abyss_team（代理 /world/abyss/team），只在展开时读取
const ABR=['plain','runed','treasured','mythic','set'],ABSLOT=['weapon','offhand','head','chest','hands','legs','feet','ring','amulet','tool'];
const ABSET={abyssal:'Abyssal Vanguard',hollowcrown:"Hollow King's Regalia"};
let ABK=null,ABKOPEN=false,ABKSEQ=0;
function abkTog(){ABKOPEN=!ABKOPEN;$('abkc').style.display=ABKOPEN?'block':'none';$('abks').textContent=ABKOPEN?'收起 ▾':'点击展开（打开时才读取）▸';if(ABKOPEN)loadAbk()}
async function loadAbk(){const a=ACCT,seq=++ABKSEQ;$('abkc').innerHTML='<span class=dim>读取中…</span>';let d;try{d=await j('/api/abyss_team?acct='+a)}catch(e){d=null}if(seq!=ABKSEQ||a!=ACCT)return;
 if(!d||d.error){$('abkc').innerHTML='<span class=down>读取失败 '+((d&&d.error)||'')+'</span> <button onclick="loadAbk()">重试</button>';return}ABK=d;renderAbk()}
function abkItem(g){if(!g)return '<span class=dim>空（未配）</span>';const r=typeof g.rarity=='number'?ABR[g.rarity]:g.rarity,c=RC[r]||'#ccc';
 const st=g.set?(ABSET[g.set]||g.set):'';return `<span style="color:${c};font-weight:600">${g.name_zh||g.name}</span> <span class=dim>L${g.ilvl!=null?g.ilvl:(g.level||'?')} · ${RN[r]||r}${st?' · '+st:''}</span>${g.mythic_power_off?' <span class=down title="神话特效在深渊不生效">特效失效</span>':''}${g.durability_max?` <span class=dim>耐久 ${g.durability}/${g.durability_max}</span>`:''}<br><span class=dim style="font-size:11px">来源：${g.src||'某英雄身上/未在主号背包仓库'}</span>`}
function renderAbk(){const d=ABK,t=d.team||{},hs=(t.heroes||[]).slice(),mn=d.main||{};
 const mi=hs.findIndex(h=>h.id==mn.id);if(mi>0)hs.unshift(hs.splice(mi,1)[0]);
 let h=`<div class=dim style="margin-bottom:8px">队伍${t.saved?'已保存':'<b class=down>未保存</b>（进入时按原小队）'} · ${hs.length} 人（可 ${t.least}–${t.most}，含主号）<br>⚠️ 队员身上神话装备的特效在深渊不生效，只有深渊三套（Abyssal Vanguard、Hollow King's Regalia、Frost Seer's Shroud）给套装加成；主号保留自己的全部效果。队伍在深渊里时配装不能改。</div>`;
 h+=`<div class=row style="margin:0 0 10px"><button class=gold onclick="abkAuto()">一键自动配装（整队）</button><button onclick="loadAbk()">刷新</button></div>`;
 h+=`<div class=it style="cursor:default;border-left-color:#e0524a;margin-bottom:8px"><div class=n>主号 ${mn.name||''} #${mn.id||'?'} <span class=dim>Lv${mn.level||'?'} ${mn.grade=='lord'?'领主':(GRD[mn.grade]||mn.grade||'')} ${ROL[mn.role]||mn.role||''}</span></div><div class=s>主号用自己身上穿的装备进深渊，不走深渊配装，神话特效保留</div></div>`;
 if(!hs.length)h+='<span class=dim>没有保存深渊队伍，进入时用当前小队，各英雄用身上穿的。</span>';
 h+='<div class=grid style="grid-template-columns:repeat(auto-fill,minmax(300px,1fr))">'+hs.map(x=>{const n=x.numbers||{},gr=x.grade=='lord'?'领主':(GRD[x.grade]||x.grade);
  const rows=ABSLOT.filter(k=>k!='tool'||(x.gear||{}).tool).map(k=>{const g=(x.gear||{})[k];return `<tr><td class=dim style="width:44px">${SN[k]||k}</td><td style="white-space:normal">${x.kit?abkItem(g):(g?abkItem(g):'<span class=dim>用身上穿的</span>')}</td></tr>`}).join('');
  return `<div class=it style="cursor:default;border-left-color:${x.grade=='lord'?'#e0524a':x.grade=='starlit'?'#b36bff':x.grade=='gold'?'#f0c35a':x.grade=='silver'?'#4cd964':'#ddd'}"><div class=n>#${x.id} ${x.id==mn.id?'<b class=up>主号</b> ':''}<span class=dim>Lv${x.level} ${gr||''}${x.rank!=null?' '+x.rank+'阶':''} ${ROL[x.role]||x.role||''}${x.out_on_its_own?' · 单独在外':''}</span></div>
  <div class=s>${x.kit?'深渊专属配装':'未配深渊装，用身上穿的'} · 攻击 <b>${n.attack??'-'}</b> 血量 <b>${n.health??'-'}</b> 护甲 <b>${n.armor??'-'}</b> 暴击 <b>${n.crit??'-'}%</b></div>
  <div class=tw><table style="min-width:0;font-size:12px">${rows}</table></div>${x.kit?`<div class=row style="margin-top:6px"><button onclick="abkClear(${x.id})">恢复身上装备</button></div>`:''}</div>`}).join('')+'</div>';
 if((t.others||[]).length)h+=`<div class=dim style="margin-top:8px">队伍外可选英雄：${t.others.map(o=>'#'+o.id+' Lv'+o.level+' '+(o.grade=='lord'?'领主':(GRD[o.grade]||o.grade))).join('，')}</div>`;
 $('abkc').innerHTML=h}
async function abkPost(b,msg){if(!await ask(msg))return;const r=await j('/api/act',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({acct:ACCT,body:b})});
 const ok=r&&r.result&&r.result.success;toast(ok?'已完成':'失败：'+((r&&(r.error||(r.result&&(r.result.error||r.result.message))))||'未知'),5000);loadAbk()}
function abkAuto(){abkPost({action:'abyss',do:'kit',auto:true},'用你持有的最好装备给深渊队伍整队自动配装？（不花金币，只改深渊配装，不动身上穿的）')}
function abkClear(id){abkPost({action:'abyss',do:'kit',hero:id,clear:true},'把英雄 #'+id+' 的深渊配装恢复成身上穿的？')}
// 2026-11-20 深渊预设：主角英雄卡片按钮 → 选深渊英雄 + 每位英雄的深渊配装（GET /api/abyss_team?full=1，懒加载）
let ABP=null,ABPSEL=[],ABPSEQ=0,ABPDIRTY=false;
const ABPSETN=['Abyssal Vanguard',"Hollow King's Regalia","Frost Seer's Shroud"],ABPGR={lord:5,starlit:4,gold:3,silver:2,iron:1},ABPRR={mythic:5,set:4,treasured:3,runed:2,plain:1},ABPSETS=['abyssal','hollowcrown','frostseer'];
function abpAby(p){return ABPSETS.includes(p.set)||ABPSETN.includes(p.set_name)}
function abpGr(g){return g=='lord'?'领主':(GRD[g]||g||'')}
function abpOpen(){if(UNIT)return;$('abp').style.display='flex';document.body.style.overflow='hidden';ABPDIRTY=false;loadAbp()}
function abpClose(){$('abp').style.display='none';document.body.style.overflow=''}
async function loadAbp(silent){const a=ACCT,seq=++ABPSEQ;silent=silent===true&&ABP;const st=$('abp').scrollTop;$('abpt').textContent='深渊预设 · '+a+(silent?' · 更新中…':'');if(!silent)$('abpc').innerHTML='<div class=dim style="padding:20px 0">读取中…（要逐个读取英雄身上和背包的装备，约需几秒）</div>';
 let d;try{d=await j('/api/abyss_team?full=1&acct='+encodeURIComponent(a))}catch(e){d=null}if(seq!=ABPSEQ||a!=ACCT)return;$('abpt').textContent='深渊预设 · '+a;
 if(silent&&(!d||d.error||!d.team)){toast('刷新失败，显示的是上次数据');return}
 if(!d||d.error||!d.team){$('abpc').innerHTML='<span class=down>读取失败 '+((d&&d.error)||'')+'</span> <button onclick="loadAbp()">重试</button>';return}
 const keep=silent&&ABPDIRTY?ABPSEL.slice():null;ABP=d;const t=d.team;ABPSEL=t.saved?(t.heroes||[]).map(x=>x.id).filter(i=>i!=(d.main||{}).id):[];if(keep){ABPSEL=keep}else{ABPDIRTY=false}renderAbp();if(silent)$('abp').scrollTop=st}
function abpAll(){const d=ABP,t=d.team||{},nm={};(d.units||[]).forEach(u=>nm[u.id]=u);const m={};
 (t.heroes||[]).concat(t.others||[]).forEach(x=>{if(x.id!=(d.main||{}).id&&!m[x.id])m[x.id]={id:x.id,grade:x.grade,level:x.level,role:x.role,rank:x.rank,kind:x.kind,name:(nm[x.id]||{}).name,out:x.out_on_its_own}});
 (d.units||[]).forEach(u=>{if(!m[u.id]&&u.id!=(d.main||{}).id)m[u.id]={id:u.id,level:u.level,name:u.name}});return m}
function abpStr(x){return (ABPGR[x.grade]||0)*1000+(x.level||0)}
function abpTog(id,on){const i=ABPSEL.indexOf(id);if(on&&i<0){if(ABPSEL.length>=9){toast('最多 9 位英雄');renderAbp();return}ABPSEL.push(id)}if(!on&&i>=0)ABPSEL.splice(i,1);ABPDIRTY=true;renderAbp()}
function abpMv(id,dz){const i=ABPSEL.indexOf(id),k=i+dz;if(i<0||k<0||k>=ABPSEL.length)return;ABPSEL.splice(i,1);ABPSEL.splice(k,0,id);ABPDIRTY=true;renderAbp()}
function abpSort(){const m=abpAll();ABPSEL.sort((a,b)=>abpStr(m[b]||{})-abpStr(m[a]||{}));ABPDIRTY=true;renderAbp()}
function abpSave(){const m=abpAll(),n=ABPSEL.length;if(n<4||n>9)return toast('需选 4–9 位英雄（不含主号）');
 abpPost({action:'abyss',do:'team',heroes:ABPSEL.slice()},'保存深渊队伍（按此顺序，强的在前）：\n'+ABPSEL.map((i,k)=>(k+1)+'. #'+i+' Lv'+((m[i]||{}).level??'?')+' '+abpGr((m[i]||{}).grade)).join('\n')+'\n\n只改深渊队伍，不会进入深渊。')}
function abpSquad(){abpPost({action:'abyss',do:'team',heroes:'squad'},'把深渊队伍恢复为“跟随小队”（不再用预设的英雄名单）？')}
function abpKitAuto(id){abpPost({action:'abyss',do:'kit',hero:id,auto:true},'用你持有的最好装备给英雄 #'+id+' 自动配深渊装？（不花金币，不动身上穿的）')}
function abpKitClear(id){abpPost({action:'abyss',do:'kit',hero:id,clear:true},'把英雄 #'+id+' 的深渊配装恢复成身上穿的？')}
function abpTeamAuto(){abpPost({action:'abyss',do:'kit',auto:true},'用你持有的最好装备给深渊队伍整队自动配装？（不花金币，只改深渊配装，不动身上穿的）')}
async function abpSet(sel,hid,slot){const v=sel.value,prev=sel.dataset.cur;if(v==='')return;const it=v=='null'?null:+v;
 const p=it==null?null:(ABP.pool||[]).find(x=>x.id==it);const msg=it==null?`清空英雄 #${hid} 的深渊「${SN[slot]||slot}」格？`:`英雄 #${hid} 的深渊「${SN[slot]||slot}」改用：${p?(p.name_zh+' L'+p.level+'（'+p.src+'）'):'#'+it}？\n（只改深渊配装，装备不会被移动）`;
 if(!await abpPost({action:'abyss',do:'kit',hero:hid,slot:slot,item:it},msg))sel.value=prev}
async function abpPost(b,msg){if(!await ask(msg))return false;let r;try{r=await j('/api/act',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({acct:ACCT,body:b})})}catch(e){r=null}
 const ok=r&&r.result&&r.result.success;toast(ok?'已完成':'失败：'+((r&&(r.error||(r.result&&(r.result.error||r.result.message))))||'未知'),5000);if(ok&&b.do=='team')ABPDIRTY=false;if(ok)loadAk(true);loadAbp(true);return true}
function abpOpts(x,slot,used){const d=ABP,mw=new Set(d.main_worn||[]),g=(x.gear||{})[slot],cur=x.kit&&g?g.id:'';
 const ps=(d.pool||[]).filter(p=>p.slot==slot&&!mw.has(p.id)&&(p.level==null||p.level<=(x.level||0)+2)).sort((a,b)=>(abpAby(b)-abpAby(a))||((ABPRR[b.rarity]||0)-(ABPRR[a.rarity]||0))||((b.level||0)-(a.level||0)));
 let h=x.kit?'':`<option value="" selected>— 用身上穿的${g?'：'+(g.name_zh||g.name):''} —</option>`;
 h+=`<option value="null" ${x.kit&&!g?'selected':''}>空</option>`;
 if(cur&&!ps.some(p=>p.id==cur))h+=`<option value="${cur}" selected>${g.name_zh||g.name} L${g.ilvl??g.level??'?'}（当前）</option>`;
 const bz=p=>(used[p.id]&&used[p.id]!=x.id)?1:0;ps.sort((a,b)=>bz(a)-bz(b));h+=ps.map(p=>{const o=used[p.id],dis=o&&o!=x.id;return `<option value="${p.id}" ${p.id==cur?'selected':''} ${dis?'disabled':''}>${abpAby(p)?'★':''}${p.name_zh} L${p.level??'?'} ${RN[p.rarity]||p.rarity||''}${p.set_name_zh?' · '+p.set_name_zh:''}${p.damage!=null?' 伤'+p.damage:''}${p.armor!=null?' 甲'+p.armor:''}${p.broken?' 已损坏':''} · ${p.src}${dis?'（已在 #'+o+'）':''}</option>`}).join('');
 return {h,cur:x.kit?(g?String(g.id):'null'):''}}
function renderAbp(){const d=ABP,t=d.team||{},mn=d.main||{},all=abpAll(),list=Object.values(all).sort((a,b)=>abpStr(b)-abpStr(a));
 const n=ABPSEL.length,okn=n>=4&&n<=9;
 let h=`<div class=dim style="margin-bottom:10px;font-size:12.5px">主号 <b>${mn.name||''}</b> #${mn.id||'?'} Lv${mn.level||'?'} 固定参战，用自己身上的装备。深渊里队员神话装备的特效不生效，只有深渊三套（Abyssal Vanguard、Hollow King's Regalia、Frost Seer's Shroud，选项里标 ★）有套装加成。队伍在深渊里时队伍和配装都不能改。所有修改都只改预设，不会进入深渊。</div>`;
 h+=`<h4 style="margin:6px 0;color:var(--acc)">① 深渊英雄 <span class=dim style="font-size:12px;font-weight:normal">当前：${t.saved?'已保存预设':'跟随小队'} · 已选 <b class="${okn?'up':'down'}">${n}</b>/9（需 4–9 位，强的在前）${ABPDIRTY?' · <b class=down>未保存</b>':''}</span></h4>`;
 h+='<div class=abpl>'+ABPSEL.map((id,k)=>{const x=all[id]||{id};return `<div class="abpr on"><label><input type=checkbox checked onchange="abpTog(${id},this.checked)"> <b>${k+1}.</b> #${id} ${x.name?'<span class=dim>'+x.name+'</span> ':''}Lv${x.level??'?'} ${abpGr(x.grade)}${x.rank!=null?' '+x.rank+'阶':''} ${ROL[x.role]||''}</label><span><button onclick="abpMv(${id},-1)" ${k?'':'disabled'}>↑</button><button onclick="abpMv(${id},1)" ${k<n-1?'':'disabled'}>↓</button></span></div>`}).join('')
  +list.filter(x=>!ABPSEL.includes(x.id)).map(x=>`<div class=abpr><label><input type=checkbox onchange="abpTog(${x.id},this.checked)"> #${x.id} ${x.name?'<span class=dim>'+x.name+'</span> ':''}Lv${x.level??'?'} ${abpGr(x.grade)}${x.rank!=null?' '+x.rank+'阶':''} ${ROL[x.role]||''}</label></div>`).join('')+'</div>';
 h+=`<div class=row style="margin:8px 0 14px"><button onclick="abpSort()">按强度排序</button><button class=gold ${okn?'':'disabled'} onclick="abpSave()">保存队伍</button><button onclick="abpSquad()">恢复跟随小队</button></div>`;
 const hs=(t.heroes||[]).filter(x=>x.id!=mn.id),used={};hs.forEach(x=>{if(x.kit)Object.values(x.gear||{}).forEach(g=>{if(g&&g.id)used[g.id]=x.id})});
 h+=`<h4 style="margin:6px 0;color:var(--acc)">② 每位英雄的深渊装备 <span class=dim style="font-size:12px;font-weight:normal">${t.saved?'':'（未保存预设，下面是当前小队）'}可选：你和英雄们持有的（背包/仓库/身上），最高比英雄高 2 级，不含主号身上的，一件只能配一人</span></h4>`;
 h+=`<div class=row style="margin:0 0 10px"><button class=gold onclick="abpTeamAuto()">一键自动配装（整队）</button><button onclick="loadAbp()">刷新</button></div>`;
 if((d.pool_missing||[]).length)h+=`<div class=down style="font-size:12px;margin-bottom:6px">有 ${d.pool_missing.length} 位英雄的装备没读到（#${d.pool_missing.join('、#')}），点刷新重试。</div>`;
 if(!hs.length)h+='<span class=dim>还没有深渊队伍，先在上面选英雄并保存。</span>';
 h+='<div class=abpg>'+hs.map(x=>{const nn=x.numbers||{},nm=(all[x.id]||{}).name;
  const rows=ABSLOT.map(k=>{const o=abpOpts(x,k,used);if(k=='tool'&&!(x.gear||{}).tool&&o.h.split('<option').length<=3)return '';return `<div class=abps><span class=dim>${SN[k]||k}</span><select data-cur="${o.cur}" onchange="abpSet(this,${x.id},'${k}')">${o.h}</select></div>`}).join('');
  return `<div class=it style="cursor:default;border-left-color:${x.grade=='lord'?'#e0524a':x.grade=='starlit'?'#b36bff':x.grade=='gold'?'#f0c35a':x.grade=='silver'?'#4cd964':'#ddd'}"><div class=n>#${x.id} ${nm?'<span class=dim>'+nm+'</span> ':''}<span class=dim>Lv${x.level} ${abpGr(x.grade)}${x.rank!=null?' '+x.rank+'阶':''} ${ROL[x.role]||x.role||''}${x.out_on_its_own?' · 单独在外':''}</span></div>
  <div class=s style="margin:2px 0 6px">${x.kit?'<span class=up>深渊专属配装</span>':'未配深渊装，用身上穿的'} · 攻击 <b>${nn.attack??'-'}</b> 血量 <b>${nn.health??'-'}</b> 护甲 <b>${nn.armor??'-'}</b> 暴击 <b>${nn.crit??'-'}%</b></div>
  ${rows}<div class=row style="margin-top:6px"><button class=gold onclick="abpKitAuto(${x.id})">一键自动</button>${x.kit?`<button onclick="abpKitClear(${x.id})">恢复身上装备</button>`:''}</div></div>`}).join('')+'</div>';
 $('abpc').innerHTML=h}
async function post(body){return j('/api/act',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({acct:ACCT,body:UNIT?Object.assign({unit:UNIT},body):body})})}
function errText(r){if(r.error&&!r.result)return r.error;const d=r.result||{};return d.error||d.message||d.hint||JSON.stringify(d).slice(0,200)}
async function act(body,label){const p0=ST.power,q0=ST.squad_power;const r=await post(body);
 if(r.result&&r.result.success){await refreshState();const dp=ST.power-p0,dq=ST.squad_power-q0;
  toast(`${label}成功 · 个人战力 ${p0}→${ST.power}（${dp>=0?'+':''}${dp}） · 队伍 ${q0}→${ST.squad_power}（${dq>=0?'+':''}${dq}）`,6000);closeDlg()}
 else toast(label+'失败：'+errText(r),6000)}
async function equipFromStash(id){const r=await post({action:'unstash',item:id});if(!(r.result&&r.result.success)){toast('取出失败：'+errText(r));return}await act({action:'equip',item:id},'穿上')}
async function sellItem(id){const p=parseFloat($('sp').value);if(!(p>=1)){toast('请输入出售价（至少 1 币）');return}
 if(!await ask(`以 ${p} 币挂单出售？（营地抽 6%，押金 1 币）`+akWarn(id)))return;const r=await post({action:'sell',item:id,price:p});
 if(r.result&&r.result.success){toast('已挂单');closeDlg();load()}else toast('挂单失败：'+errText(r),6000)}
function sellGoods(k){const n=(ST.bag||{})[k]||0;openDlg(`<h3 style="margin:0">${gname(k)}</h3><div class=dim>持有 ${n}</div>
 <div class=row>数量 <input id=gq type=number min=1 max=${n} value=${n}> 单价 <input id=gp type=number min=0.01 step=0.01 placeholder=金币></div>
 <div class=dim style="margin-top:6px">单价低于 1 币时按整币成批卖（如 0.2 = 5 个 1 币）。营地抽 6%，押金 1 币。</div>
 <div class=row><button class=gold onclick="doSellGoods('${k}')">挂单出售</button><button onclick="mvGoods('deposit','own','${k}')">存个人材料库</button>${(STO||{}).tag&&(((STO.tstore||{}).rights||{}).store!==false)?`<button onclick="mvGoods('deposit','tribe','${k}')">存部落材料库</button>`:''}<button onclick="closeDlg()">取消</button></div>`)}
function wdGoods(st,k,n){openDlg(`<h3 style="margin:0">${gname(k)}</h3><div class=dim>${st=='own'?'个人材料库':'部落材料库'}存有 ${n}</div><div class=row>数量 <input id=gq type=number min=1 max=${n} value=${n}></div><div class=dim style="margin-top:6px">${st=='own'?'营地内免费；不在营地按格数扣每日免费额度，超出 2 币/格':'部落领地上免费；需有取出权限'}</div><div class=row><button class=gold onclick="mvGoods('withdraw','${st}','${k}')">取出到背包</button><button onclick="closeDlg()">取消</button></div>`)}
async function mvGoods(a,st,k){const q=parseInt($('gq').value);if(!(q>0)){toast('请填数量');return}const it={};it[k]=q;const b={action:a,items:it};if(st=='own')b.store='own';await stAct(b,(a=='deposit'?'存入':'取出')+' '+gname(k)+'×'+q)}
async function stAct(body,label){const r=await post(body);if(r.result&&r.result.success){toast(label+'成功',5000);closeDlg();load()}else toast(label+'失败：'+errText(r),7000)}
async function claimBox(id){if(!await ask(id?'领取这件到背包？':'领取深渊箱全部（按背包空位从最早开始）？'))return;const b={action:'abyss',do:'claim'};if(id)b.box=id;await stAct(b,'领取')}
async function doSellGoods(k){const q=parseInt($('gq').value),p=parseFloat($('gp').value);if(!(q>0&&p>0)){toast('请填数量和单价');return}
 if(!await ask(`挂卖 ${gname(k)} ×${q}，单价 ${p} 币？`))return;const r=await post({action:'sell',goods:k,qty:q,price:p});
 if(r.result&&r.result.success){const sb=r.result.sold_to_bids;toast('已挂单'+(sb?'（部分直接卖给收购单）':''));closeDlg();load()}else toast('挂单失败：'+errText(r),6000)}
async function unlist(id,name){if(!await ask(`下架「${name}」？押金 1 币不退。`))return;const r=await post({action:'unlist',listing:id});
 if(r.result&&r.result.success){toast('已下架');load()}else toast('下架失败：'+errText(r),6000)}
async function salvage(id,name){if(!await ask(`确定分解「${name}」？分解后无法恢复。（在营地或部落领地会自动走到工作台旁，花少量体力）`+akWarn(id)))return;const r=await post({action:'salvage',item:id});
 if(r.result&&(r.result.success||r.result.queued||r.code==202)){const ZH={dust:'卢恩尘',crystal:'灵晶',shard:'星屑'};const g=r.result.gained||{};const t=Object.keys(g).map(k=>(ZH[k]||k)+' ×'+g[k]).join('，');toast('已分解「'+name+'」，获得：'+(t||'（暂未读到变化，稍后刷新查看背包）'),8000);closeDlg();load()}else toast('分解失败：'+errText(r),6000)}
async function identify(id,name,cost){if(!await ask(`鉴定「${name}」？花 ${cost} 币（5 + 每级 2），需在营地。`))return;const r=await post({action:'identify',item:id});
 if(r.result&&r.result.success){toast('已鉴定',4000);await load();detailAfter(id)}else toast('鉴定失败：'+errText(r),6000)}
function detailAfter(id){for(const s of ['bag','stash','worn']){if(find(s,id)){detail(s,id);return}}closeDlg()}
async function discardItem(id,name){if(!await ask(`丢弃「${name}」？丢弃后直接消失，无法恢复，也不得任何材料。`+akWarn(id)))return;const r=await post({action:'discard',item:id});
 if(r.result&&r.result.success){toast('已丢弃');closeDlg();load()}else toast('丢弃失败：'+errText(r),6000)}
// 2026-11-15 day/night header: Wilds day = 2 real hours, night 19:30-05:00 game clock (skill.md), anchored to UTC+8 midnight; server me.hero.bonus.night_now wins if it disagrees
function dnTick(){const e=$('dn');if(!e)return;const t=((Date.now()/1000+28800)%7200+7200)%7200,h=t/300;let n=(h>=19.5||h<5),r=n?((h>=19.5?29:5)-h)*300:(19.5-h)*300;
 const sv=ST&&ST.hero&&ST.hero.bonus&&typeof ST.hero.bonus.night_now=='boolean'?ST.hero.bonus.night_now:null;const off=sv!==null&&sv!==n;if(off)n=sv;
 const gh=Math.floor(h),gm=Math.floor((h-gh)*60),m=Math.floor(r/60),sc=Math.floor(r%60);
 e.textContent=(n?'🌙 夜晚':'☀️ 白天')+' '+String(gh).padStart(2,'0')+':'+String(gm).padStart(2,'0')+' · '+(off?'即将':m+':'+String(sc).padStart(2,'0')+' 后')+(n?'天亮':'入夜');
 e.style.color=n?'#9fb4ff':'#ffd479'}
setInterval(dnTick,1000);dnTick();
init();setInterval(()=>{if($('dlg').style.display!='flex')refreshState()},60000);
</script></html>"""
PAGE = PAGE.replace("__L64__", L64).replace("__L128__", L128); LOGIN = LOGIN.replace("__L64__", L64)

if __name__ == "__main__":
    host = os.environ.get("HOST") or CFG.get("host", "127.0.0.1"); port = int(os.environ.get("PORT") or CFG.get("port", 8765))
    if host not in ("127.0.0.1", "localhost") and not PASSWORD:
        print("A password is required when host is not 127.0.0.1 / 对外开放时必须设置 password"); sys.exit(1)
    if PASSWORD and not (HC_SITE and HC_SECRET):
        print("Tip: set hcaptcha_sitekey + hcaptcha_secret to add hCaptcha to the login page / 建议配置 hCaptcha")
    srv = ThreadingHTTPServer((host, port), H)
    url = "http://127.0.0.1:%d" % port
    print("Panel running / 面板已启动:", url, "accounts / 账号:", ", ".join(ACCTS))
    if os.environ.get("AW_NO_BROWSER") != "1":
        threading.Timer(1, lambda: webbrowser.open(url)).start()
    srv.serve_forever()
