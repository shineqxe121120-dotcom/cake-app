import csv
import datetime
import io
import json
import os
import re
import threading
import time
import uuid

from flask import (Flask, jsonify, redirect, request, Response, send_from_directory,
                   session, url_for)
from werkzeug.utils import secure_filename

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 8 * 1024 * 1024  # 单张图片上限 8MB
app.secret_key = os.environ.get("SECRET_KEY", "cake-app-local-secret-please-change")

# 数据目录：默认在代码同级 data/；云平台可用 DATA_DIR 指向挂载的持久卷
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.environ.get("DATA_DIR", os.path.join(BASE_DIR, "data"))
UPLOAD_DIR = os.path.join(DATA_DIR, "uploads")
PRODUCTS_FILE = os.path.join(DATA_DIR, "products.json")
SETTINGS_FILE = os.path.join(DATA_DIR, "settings.json")
ORDERS_FILE = os.path.join(DATA_DIR, "orders.json")
HISTORY_FILE = os.path.join(DATA_DIR, "history.json")
REPORTS_FILE = os.path.join(DATA_DIR, "reports.json")
os.makedirs(UPLOAD_DIR, exist_ok=True)

ALLOWED_EXT = {"jpg", "jpeg", "png", "webp"}
_lock = threading.Lock()


def _read_json(path, default):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def _write_json(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)

DEFAULT_PRODUCTS = [
    {
        "id": 101, "name": "草莓雪山奶油蛋糕", "name_en": "Strawberry Snow Cream Cake",
        "price": 168.0, "cost": 78.0, "stock": None, "discount": None, "category": "cake",
        "desc": "新鲜草莓搭配动物奶油", "emoji": "🍓",
        "image": "/static/img/cake-101.jpg", "available": True,
    },
    {
        "id": 102, "name": "浓郁黑森林切块", "name_en": "Black Forest Slice",
        "price": 28.0, "cost": 11.5, "stock": None, "discount": None, "category": "cake",
        "desc": "经典巧克力与樱桃", "emoji": "🍫",
        "image": "/static/img/cake-102.jpg", "available": True,
    },
    {
        "id": 201, "name": "多肉厚乳芝士茶", "name_en": "Cheese Milk Tea",
        "price": 22.0, "cost": 6.5, "stock": None, "discount": None, "category": "drink",
        "desc": "香浓芝士奶盖，搭配鲜果", "emoji": "🧋",
        "image": "/static/img/drink-201.jpg", "available": True,
    },
    {
        "id": 202, "name": "手打冰柠茉莉绿", "name_en": "Hand-shaken Lemon Jasmine",
        "price": 16.0, "cost": 4.2, "stock": None, "discount": None, "category": "drink",
        "desc": "清新绿茶与爆汁柠檬", "emoji": "🍋",
        "image": "/static/img/drink-202.jpg", "available": True,
    },
]


def load_products():
    if not os.path.exists(PRODUCTS_FILE):
        save_products(DEFAULT_PRODUCTS)
        return [dict(p) for p in DEFAULT_PRODUCTS]
    with open(PRODUCTS_FILE, "r", encoding="utf-8") as f:
        data = json.load(f)
    default_costs = {p["id"]: p.get("cost", 0.0) for p in DEFAULT_PRODUCTS}
    changed = False
    for p in data:  # 老数据补上成本字段（示例商品用预设成本，其它按售价 45% 估算，可在后台改）
        if "cost" not in p:
            p["cost"] = default_costs.get(p["id"], round(float(p.get("price", 0)) * 0.45, 2))
            changed = True
        if not p.get("name_en"):
            default_en = next((d.get("name_en", "") for d in DEFAULT_PRODUCTS if d["id"] == p.get("id")), "")
            if default_en:
                p["name_en"] = default_en
                changed = True
            elif "name_en" not in p:
                p["name_en"] = ""
                changed = True
        if "discount" not in p:
            p["discount"] = None
            changed = True
        if "stock" not in p:
            p["stock"] = None
            changed = True
    if changed:
        save_products(data)
    return data


def save_products(data):
    tmp = PRODUCTS_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, PRODUCTS_FILE)


products = load_products()


DEFAULT_SETTINGS = {
    "notice": "",
    "notice_enabled": False,
    "report_seen_date": "",
    # 营业状态
    "shop_open": True,
    "closed_note": "明天见～",
    # 折扣：discount 是“折数”，10 = 原价，9 = 九折
    "discount_enabled": False,
    "discount": 10.0,
    # 付款
    "payment_note": "",
    "payment_qr": "",
    # 取货 / 配送
    "pickup_slots": "10:00-12:00, 12:00-14:00, 14:00-17:00",
    "advance_days": 6,   # 默认可选到今天起 6 天内（一周）
    "customer_discounts": {},   # {手机号: 折数}：老客户专属折扣
    "shop_whatsapp": "",
}


def load_settings():
    if not os.path.exists(SETTINGS_FILE):
        save_settings(DEFAULT_SETTINGS)
        return dict(DEFAULT_SETTINGS)
    with open(SETTINGS_FILE, "r", encoding="utf-8") as f:
        data = json.load(f)
    result = dict(DEFAULT_SETTINGS)
    result.update(data)
    return result


def save_settings(data):
    tmp = SETTINGS_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, SETTINGS_FILE)


settings = load_settings()
orders = _read_json(ORDERS_FILE, [])      # 今日订单（落盘，重启不丢）
history = _read_json(HISTORY_FILE, [])    # 历史订单（每天凌晨归档）
reports = _read_json(REPORTS_FILE, {})    # 每日利润记录 {日期: {...}}

RESET_HOUR = int(os.environ.get("RESET_HOUR", 4))
REPORT_HOUR = int(os.environ.get("REPORT_HOUR", 21))  # 晚上几点以后自动弹“今天赚的小钱钱”
AUTO_CONFIRM_MINUTES = int(os.environ.get("AUTO_CONFIRM_MINUTES", 60))  # 买家不确认时的自动确认时长
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "").strip()


def save_orders():
    _write_json(ORDERS_FILE, orders)


def save_history():
    _write_json(HISTORY_FILE, history)


def save_reports():
    _write_json(REPORTS_FILE, reports)


def _order_cost(o):
    """订单成本：优先用下单时的成本快照，老订单按 0 算。"""
    if "cost_total" in o:
        return float(o["cost_total"])
    return sum(float(i.get("cost", 0)) * int(i.get("count", 1)) for i in o.get("items", []))


def discount_factor():
    """折数换算成系数：9 折 → 0.9。"""
    if not settings.get("discount_enabled"):
        return 1.0
    try:
        zhe = float(settings.get("discount") or 10)
    except (TypeError, ValueError):
        zhe = 10.0
    zhe = min(10.0, max(0.1, zhe))
    return round(zhe / 10.0, 4)


def product_factor(product):
    """单件商品的折扣系数：商品自己设了折数就用自己的，否则跟随全场折扣。"""
    zhe = product.get("discount")
    if zhe is None or zhe == "":
        return discount_factor()
    try:
        z = float(zhe)
    except (TypeError, ValueError):
        return discount_factor()
    if z >= 10:
        return 1.0
    return round(min(10.0, max(0.1, z)) / 10.0, 4)


def normalize_phone(raw):
    digits = re.sub(r"[^0-9]", "", str(raw or ""))
    if digits.startswith("60") and len(digits) > 9:
        digits = "0" + digits[2:]
    return digits


def customer_entry(contact):
    """取出某手机号的老客户折扣记录，统一成 {zhe, until}；兼容老格式（只存折数）。"""
    phone = normalize_phone(contact)
    if not phone:
        return None
    raw = (settings.get("customer_discounts") or {}).get(phone)
    if raw in (None, ""):
        return None
    if isinstance(raw, (int, float)):
        return {"zhe": float(raw), "until": ""}
    if isinstance(raw, dict):
        try:
            zhe = float(raw.get("zhe") or 0)
        except (TypeError, ValueError):
            return None
        return {"zhe": zhe, "until": str(raw.get("until") or "")[:10]}
    return None


def entry_expired(entry):
    until = (entry or {}).get("until") or ""
    return bool(until) and until < time.strftime("%Y-%m-%d")


def customer_factor(contact):
    """老客户专属折扣（按手机号，过期了就不再生效）；没设过就返回 None。"""
    entry = customer_entry(contact)
    if not entry:
        return None
    zhe = entry["zhe"]
    if zhe <= 0 or zhe >= 10 or entry_expired(entry):
        return None
    return round(max(0.1, zhe) / 10.0, 4)


def final_factor(product, cust=None):
    """最终折扣系数：单品/全场折扣与老客户折扣取更便宜的那个（不叠乘）。"""
    pf = product_factor(product)
    if cust and cust < pf:
        return cust
    return pf


def eff_price(product, cust=None):
    return round(float(product.get("price") or 0) * final_factor(product, cust), 2)


def slots_list():
    raw = settings.get("pickup_slots") or ""
    return [s.strip() for s in raw.replace("，", ",").split(",") if s.strip()]


def buyer_settings():
    """买家端可见的店铺状态。"""
    return {
        "shop_open": bool(settings.get("shop_open", True)),
        "closed_note": settings.get("closed_note", ""),
        "notice": settings.get("notice", ""),
        "notice_enabled": bool(settings.get("notice_enabled")),
        "discount_enabled": bool(settings.get("discount_enabled")),
        "discount": float(settings.get("discount") or 10),
        "payment_note": settings.get("payment_note", "") or "",
        "payment_qr": settings.get("payment_qr", "") or "",
        "pickup_slots": slots_list(),
        "advance_days": int(settings.get("advance_days") or 0),
        "shop_whatsapp": settings.get("shop_whatsapp", "") or "",
    }


def stock_left(product):
    """库存：None 表示不限量。"""
    stock = product.get("stock")
    if stock is None or stock == "":
        return None
    try:
        return int(stock)
    except (TypeError, ValueError):
        return None


def build_day_report(date, order_list):
    """算某一天的营业额/成本/利润。没有进账的日子返回 None（不记录）。"""
    live = [o for o in order_list if o.get("status") != "new" and float(o.get("total", 0)) > 0]
    revenue = round(sum(float(o.get("total", 0)) for o in live), 2)
    cost = round(sum(_order_cost(o) for o in live), 2)
    if revenue <= 0:
        return None
    sold = {}
    missing = set()
    for o in live:
        for i in o.get("items", []):
            name = i.get("name", "商品")
            sold[name] = sold.get(name, 0) + int(i.get("count", 1))
            if float(i.get("cost") or 0) <= 0:
                missing.add(name)
    return {
        "date": date, "orders": len(live), "items": sold,
        "missing_cost": sorted(missing),
        "revenue": revenue, "cost": cost, "profit": round(revenue - cost, 2),
    }


def _phone_key(value):
    """把联系方式归一成纯数字，方便按电话号码找回订单。"""
    return "".join(ch for ch in (value or "") if ch.isdigit())


def normalize_contact(raw):
    """校验并规范化马来西亚手机号：去掉空格/横线/+60 前缀，返回 0 开头的本地号码；不合法返回空串。"""
    digits = "".join(ch for ch in (raw or "") if ch.isdigit())
    if digits.startswith("60") and len(digits) > 9:
        digits = "0" + digits[2:]
    if 9 <= len(digits) <= 11 and digits.startswith("0"):
        return digits
    return ""


def _public_order(o, now=None, for_admin=False):
    """买家端可见的订单视图（成本、利润只给商家看）。"""
    now = now or time.time()
    out = dict(o)
    out.pop("done_ts", None)
    out.pop("confirmed_ts", None)
    if not for_admin:
        out.pop("cost_total", None)
        out.pop("profit", None)
        out["items"] = [{k: v for k, v in i.items() if k != "cost"} for i in o.get("items", [])]
    remain = 0
    if o.get("status") == "done" and not o.get("confirmed_ts"):
        remain = max(0, int(AUTO_CONFIRM_MINUTES * 60 - (now - (o.get("done_ts") or now))))
    out["auto_confirm_in"] = remain
    out["auto_confirm_minutes"] = AUTO_CONFIRM_MINUTES
    out["shelved"] = bool(o.get("shelved"))
    return out


def auto_confirm_sweep():
    """商家标记完成满 AUTO_CONFIRM_MINUTES 且买家没确认的订单，自动确认。"""
    now = time.time()
    changed = False
    with _lock:
        for o in orders + history:
            if o.get("status") == "done" and not o.get("confirmed_ts"):
                if now - (o.get("done_ts") or now) >= AUTO_CONFIRM_MINUTES * 60:
                    o["status"] = "confirmed"
                    o["confirmed_ts"] = int(now)
                    o["confirmed_at"] = time.strftime("%H:%M:%S", time.localtime(now))
                    o["confirmed_by"] = "auto"
                    changed = True
        if changed:
            save_orders()
            save_history()
    return changed


def _daily_clear_orders():
    while True:
        now = datetime.datetime.now()
        target = now.replace(hour=RESET_HOUR, minute=0, second=0, microsecond=0)
        if target <= now:
            target += datetime.timedelta(days=1)
        time.sleep(max(1, (target - now).total_seconds()))
        with _lock:
            if orders:
                date = orders[0].get("date") or time.strftime("%Y-%m-%d")
                rep = build_day_report(date, orders)
                if rep:
                    reports[date] = rep
                history.extend(orders)
                del history[:-3000]  # 只留最近 3000 笔，防止文件无限变大
                orders.clear()
                save_orders()
                save_history()
                save_reports()
        print(f"[{datetime.datetime.now():%Y-%m-%d %H:%M}] 已归档昨日订单", flush=True)


threading.Thread(target=_daily_clear_orders, daemon=True).start()

BASE_STYLE = """
    <style>
        :root { --ink:#2f3e37; --sub:#7c8f86; --matcha:#4a7d5f; }
        * { -webkit-font-smoothing: antialiased; box-sizing: border-box; }
        body {
            font-family: -apple-system, BlinkMacSystemFont, "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", sans-serif;
            color: var(--ink);
            background: linear-gradient(160deg, #eaf6fc 0%, #edf7ef 48%, #f8fbf8 100%);
            background-attachment: fixed;
            margin: 0;
        }
        .glass { background: rgba(255,255,255,.66); backdrop-filter: blur(18px); -webkit-backdrop-filter: blur(18px); }
        .card { background:#fff; border-radius:26px; box-shadow:0 12px 30px rgba(118,152,140,.10); }
        .grad { background: linear-gradient(135deg,#a9d6ea 0%,#b6ddb2 100%); }
        .pill { border-radius:999px; padding:9px 18px; font-size:13px; color:var(--sub);
                background:rgba(255,255,255,.7); border:1px solid rgba(255,255,255,.9);
                transition:all .25s ease; white-space:nowrap; cursor:pointer; }
        .pill.on { color:#33553f; background:linear-gradient(135deg,#cfe9f5 0%,#d7ecd2 100%);
                   box-shadow:0 6px 18px rgba(140,175,160,.28); }
        .thumb { position:relative; width:92px; height:92px; border-radius:20px; overflow:hidden;
                 flex:0 0 auto; background:linear-gradient(135deg,#e7f3f9 0%,#e9f4e4 100%);
                 display:flex; align-items:center; justify-content:center; font-size:30px; }
        .thumb img { position:absolute; inset:0; width:100%; height:100%; object-fit:cover; }
        .field { border:1px solid rgba(150,180,168,.35); border-radius:14px;
                 background:rgba(255,255,255,.92); padding:9px 12px; font-size:13px; font-family:inherit; }
        .field:focus { outline:none; border-color:#9cc9b1; box-shadow:0 0 0 3px rgba(156,201,177,.22); }
        .mini { border-radius:999px; padding:9px 16px; font-size:12.5px; cursor:pointer; border:none;
                min-height:36px; }
        button, .pill, .mini {
            -webkit-tap-highlight-color: transparent;
            touch-action: manipulation;
            transition: transform .12s ease, box-shadow .15s ease, filter .15s ease;
            will-change: transform;
        }
        button:active, .pill:active, .mini:active {
            transform: scale(.93);
            filter: brightness(.95);
        }
        .mini.g:active, .grad:active {
            box-shadow: 0 2px 6px rgba(118,152,140,.18);
        }
        .mini.d:active { background:#f6dede; }
        .mini.s:active { background:#e3ece7; }
        .pressed {
            transform: scale(.93) !important;
            filter: brightness(.94);
            box-shadow: inset 0 3px 8px rgba(90,120,105,.16);
        }
        .done-card {
            background:#f7f9f8;
            box-shadow:0 6px 18px rgba(118,152,140,.05);
            filter: saturate(.55);
            opacity:.82;
        }
        .done-card .txt { color:#9aada3; }
        .done-card .amount { color:#9aada3; text-decoration: line-through; text-decoration-color:#c6d4cd; }
        .done-card.archived { opacity:.68; filter: saturate(.35); }
        input, textarea, select { font-size:16px; }  /* 防止 iOS 聚焦时自动放大 */
        input.field, textarea.field, select.field { font-size:13px; }
        @media (max-width: 640px) {
            .mini { padding:10px 18px; min-height:40px; }
        }
        .mini.g { background:linear-gradient(135deg,#cfe9f5,#d7ecd2); color:#33553f; }
        .mini.d { background:#fdeeee; color:#a45757; }
        .mini.s { background:#eef4f0; color:#5d7a6b; }
        .lbl { font-size:11px; color:#93a79c; margin-bottom:4px; display:block; letter-spacing:.06em; }
        .notice { border-radius:18px; padding:12px 16px;
                  background:linear-gradient(135deg,#e6f4fb 0%,#e8f3e3 100%);
                  color:#3f6055; font-size:13px; line-height:1.65;
                  display:flex; gap:10px; align-items:flex-start;
                  box-shadow:0 8px 22px rgba(140,175,160,.14);
                  white-space:pre-wrap; text-align:left; }
        ::-webkit-scrollbar { width:6px; }
        ::-webkit-scrollbar-thumb { background:#d5e6dd; border-radius:99px; }
    </style>
    <script>
        /* iOS Safari 不认 :active，靠 pointerdown 手动加按压态；顺带触发轻微震动 */
        document.addEventListener('pointerdown', function (e) {
            var el = e.target && e.target.closest ? e.target.closest('button, .pill, .mini') : null;
            if (!el) return;
            if (navigator.vibrate) { try { navigator.vibrate(10); } catch (err) {} }
            el.classList.add('pressed');
            var clear = function () { el.classList.remove('pressed'); };
            el.addEventListener('pointerup', clear, { once: true });
            el.addEventListener('pointercancel', clear, { once: true });
            el.addEventListener('pointerleave', clear, { once: true });
            setTimeout(clear, 900);
        }, { passive: true });
    </script>
"""


# ==================== 顾客点餐页 ====================
@app.route("/")
def index():
    return """
    <!DOCTYPE html>
    <html lang="zh-CN">
    <head>
        <meta charset="UTF-8">
        <meta name="viewport" content="width=device-width, initial-scale=1.0">
        <title>甜蜜时光 · 在线点餐</title>
        <script src="https://cdn.tailwindcss.com"></script>
    """ + BASE_STYLE + """
    </head>
    <body class="min-h-screen">
        <div class="max-w-3xl mx-auto px-4 pt-8 pb-44">
            <header class="text-center mb-7 relative">
                <p class="text-[11px] tracking-[0.35em] text-[#93a79c] mb-2">SWEET TIME</p>
                <h1 class="text-2xl font-semibold tracking-wide">甜蜜时光</h1>
                <p class="text-[13px] text-[#7c8f86] mt-2">今天想吃点什么？<span class="text-[11px] text-[#a9bbb1]"> What would you like today?</span></p>
                <button onclick="openSheet()" class="pill mt-4" style="font-size:11.5px;padding:7px 15px">🧾 我的订单<span class="text-[#9aada3]"> · My orders</span></button>
            </header>
            <div id="closed-bar" class="hidden mb-5"></div>
            <div id="vip-bar" class="hidden mb-5">
                <div class="notice" style="background:linear-gradient(135deg,#fdf3e6,#eef6ef)">
                    <span style="font-size:16px;line-height:1.2">🎉</span>
                    <span id="vip-text" class="flex-1"></span>
                </div>
            </div>
            <div id="notice-bar" class="hidden mb-6">
                <div class="notice">
                    <span style="font-size:16px;line-height:1.2">📢</span>
                    <span id="notice-text" class="flex-1"></span>
                </div>
            </div>
            <div id="pay-card" class="hidden card p-5 mb-6">
                <h3 class="text-[13px] font-medium mb-1">💳 付款方式 <span class="text-[11px] text-[#a9bbb1] font-normal">Payment</span></h3>
                <p id="pay-note" class="text-[12.5px] text-[#6d8077] leading-relaxed whitespace-pre-wrap"></p>
                <img id="pay-qr" class="hidden mt-3 rounded-2xl mx-auto" style="width:180px" alt="收款码">
            </div>
            <div class="flex gap-2 justify-center mb-6">
                <button onclick="filterMenu('cake')" id="btn-cake" class="pill on">🎂 精品蛋糕 <span class="text-[10.5px] text-[#9aada3]">Cakes</span></button>
                <button onclick="filterMenu('drink')" id="btn-drink" class="pill">🧋 现制饮品 <span class="text-[10.5px] text-[#9aada3]">Drinks</span></button>
            </div>
            <div id="menu-list" class="grid gap-4 sm:grid-cols-2"></div>
        </div>
        <div class="fixed bottom-0 left-0 right-0 glass border-t border-white/70">
            <div class="max-w-3xl mx-auto px-4 pt-3 pb-5">
                <button onclick="toggleCheckout()" id="co-btn" class="w-full flex items-center justify-center gap-1 text-[11px] text-[#8fa198] mb-1.5 py-1">
                    <span id="co-label">填写取货信息</span><span class="text-[10px] text-[#b3c3ba]">Info</span><span id="co-arrow">⌃</span>
                </button>
                <div id="checkout-form" style="max-height:0;overflow:hidden;transition:max-height .35s ease">
                    <input id="customer-name" maxlength="20" placeholder="称呼 Name（方便叫你）"
                           class="field w-full mb-2" style="padding:10px 14px">
                    <input id="customer-contact" maxlength="20" inputmode="tel" placeholder="手机号 Phone · 012-3456789"
                           class="field w-full mb-2" style="padding:10px 14px"
                           onchange="applyCustomerDiscount()" onblur="applyCustomerDiscount()">
                    <p class="text-[10.5px] text-[#9aada3] mb-2 -mt-1 px-1">做好后会联系你，请填能打通的手机号 <span class="text-[#b3c3ba]">We will contact you</span></p>
                    <input id="customer-address" maxlength="80" placeholder="地址 Address（学校请注明班级，如 XX学校 XX班）"
                           class="field w-full mb-2" style="padding:10px 14px">
                    <div class="grid grid-cols-2 gap-2 mb-3">
                        <select id="pick-date" class="field col-span-2 text-[13px]" title="日期"></select>
                        <select id="fulfil" class="field text-[13px]" title="取货方式" onchange="updateFulfilNote()">
                            <option value="pickup">自取 Pick up</option>
                            <option value="delivery">送到 Delivery</option>
                        </select>
                        <select id="pick-slot" class="field text-[13px]" title="时间段"></select>
                    </div>
                    <p id="fulfil-note" class="text-[10.5px] text-[#9aada3] -mt-1 mb-3 px-1">自取请联系商家约定地点和时间 · Contact the seller for pickup</p>
                    <div class="flex gap-2 mb-3">
                        <button type="button" onclick="setPay('online')" id="pay-online" class="pill on flex-1 justify-center text-[12px]">
                            💳 线上付款 <span class="text-[10px] text-[#9aada3]">Online</span>
                        </button>
                        <button type="button" onclick="setPay('cash')" id="pay-cash" class="pill flex-1 justify-center text-[12px]">
                            💵 线下付款 <span class="text-[10px] text-[#9aada3]">Cash</span>
                        </button>
                    </div>
                </div>
                <div class="flex justify-between items-center">
                    <div class="text-[13px] text-[#7c8f86] whitespace-nowrap">
                        已选 <span id="cart-count" class="font-semibold text-[#4a7d5f]">0</span> 件
                        <span class="ml-2 text-[15px] font-semibold text-[#3f6b53]">RM <span id="cart-total">0.00</span></span>
                    </div>
                    <button onclick="submitOrder()" class="grad text-white px-5 py-2.5 rounded-full text-[13px] font-medium shadow-md whitespace-nowrap">提交订单 <span class="text-[10px] opacity-70">Place order</span></button>
                </div>
            </div>
        </div>

        <!-- 我的订单 -->
        <div id="sheet-mask" class="hidden fixed inset-0 z-40 bg-[#20352b]/30 flex items-end sm:items-center justify-center px-3 pb-3 sm:pb-0"
             onclick="if(event.target===this)closeSheet()">
            <div class="card w-full max-w-md p-6 max-h-[82vh] overflow-y-auto">
                <div class="flex justify-between items-center mb-1">
                    <h3 class="text-[15px] font-medium">我的订单 <span class="text-[11px] text-[#a9bbb1] font-normal">My orders</span></h3>
                    <button onclick="closeSheet()" class="mini s">关闭 Close</button>
                </div>
                <p class="text-[11px] text-[#9aada3] mb-4">商家做完会通知你，点一下确认就好；一小时没确认会自动确认。</p>
                <div class="flex gap-2 mb-4">
                    <input id="mine-contact" class="field flex-1" inputmode="tel"
                           placeholder="下单时的手机号 Phone number">
                    <button onclick="loginByPhone()" class="mini g">查记录 Find</button>
                </div>
                <div id="mine-list" class="space-y-3"></div>
            </div>
        </div>

        <!-- 订单完成确认 -->
        <div id="confirm-mask" class="hidden fixed inset-0 z-50 bg-[#20352b]/40 flex items-center justify-center px-5"
             onclick="if(event.target===this)closeConfirm()">
            <div class="card w-full max-w-sm p-7 text-center">
                <div style="font-size:38px;line-height:1.2">🎉</div>
                <h3 class="text-lg font-semibold mt-3">订单已完成 <span class="text-[12px] text-[#a9bbb1] font-normal">Order completed</span></h3>
                <p id="confirm-sub" class="text-[13px] text-[#7c8f86] mt-2 leading-relaxed"></p>
                <p id="confirm-countdown" class="text-[11px] text-[#9aada3] mt-3"></p>
                <button onclick="confirmOrder()" class="grad text-white w-full py-3 rounded-full text-sm font-medium mt-5 shadow-md">确认完成 Confirm</button>
                <button onclick="closeConfirm()" class="text-[12px] text-[#9aada3] mt-3 w-full">稍后再说 Later</button>
            </div>
        </div>

        <script>
            let products = [], cart = {}, currentCat = 'cake', shop = null;
            function fmtDate(d) {
                return d.getFullYear() + '-' + String(d.getMonth() + 1).padStart(2, '0') + '-' + String(d.getDate()).padStart(2, '0');
            }
            async function loadShop() {
                try {
                    shop = await (await fetch('/api/settings')).json();
                } catch (e) { return; }
                if (shop.notice_enabled && (shop.notice || '').trim()) {
                    document.getElementById('notice-text').textContent = shop.notice;
                    document.getElementById('notice-bar').classList.remove('hidden');
                }
                const bar = document.getElementById('closed-bar');
                if (shop.shop_open === false) {
                    bar.innerHTML = `<div class="card p-5 text-center">
                        <p style="font-size:26px">🌙</p>
                        <h3 class="text-[15px] font-medium mt-2">今天已经打烊啦 <span class="text-[11.5px] text-[#a9bbb1] font-normal">Closed for today</span></h3>
                        <p class="text-[12.5px] text-[#7c8f86] mt-1">${(shop.closed_note || '明天见～')}</p>
                    </div>`;
                    bar.classList.remove('hidden');
                } else {
                    bar.classList.add('hidden');
                }
                document.getElementById('pay-note').textContent = shop.payment_note || '';
                if (shop.payment_qr) {
                    const img = document.getElementById('pay-qr');
                    img.src = shop.payment_qr;
                    img.classList.remove('hidden');
                }
                updatePayCard();
                renderPickOptions();
            }
            function renderPickOptions() {
                if (!shop) return;
                const dateSel = document.getElementById('pick-date');
                const days = Math.max(0, shop.advance_days || 0);
                let opts = '';
                for (let i = 0; i <= days; i++) {
                    const d = new Date();
                    d.setDate(d.getDate() + i);
                    const wk = '日一二三四五六'[d.getDay()];
                    const label = i === 0 ? '今天 Today' : (i === 1 ? '明天 Tomorrow' : (i === 2 ? '后天' : '周' + wk));
                    opts += `<option value="${fmtDate(d)}">${label} · ${fmtDate(d).slice(5)}</option>`;
                }
                dateSel.innerHTML = opts;
                const slots = shop.pickup_slots || [];
                document.getElementById('pick-slot').innerHTML = slots.length
                    ? slots.map(s => `<option value="${s}">${s}</option>`).join('')
                    : '<option value="">尽快</option>';
            }
            loadShop();
            async function loadMenu(contact) {
                let res = await fetch('/api/products' + (contact ? '?contact=' + encodeURIComponent(contact) : ''));
                products = (await res.json()).filter(p => p.available !== false);
                // 购物车里已有的商品按新价重算
                Object.keys(cart).forEach(id => {
                    const p = products.find(x => x.id === Number(id));
                    if (p && cart[id]) cart[id] = Object.assign({}, p, { count: cart[id].count });
                    else if (!p) delete cart[id];
                });
                renderMenu(); updateSummary();
            }
            let custTimer = null;
            document.addEventListener('DOMContentLoaded', function () {
                const el = document.getElementById('customer-contact');
                if (!el) return;
                el.addEventListener('input', function () {
                    clearTimeout(custTimer);
                    custTimer = setTimeout(applyCustomerDiscount, 700);
                });
            });
            async function applyCustomerDiscount() {
                const digits = (document.getElementById('customer-contact').value || '').replace(/[^0-9]/g, '');
                const vipBar = document.getElementById('vip-bar');
                const ok = digits.length >= 9 && digits.length <= 11 && digits.startsWith('0');
                if (!ok) { vipBar.classList.add('hidden'); loadMenu(); return; }
                let zhe = 0;
                try {
                    zhe = (await (await fetch('/api/customer-discount?contact=' + digits)).json()).zhe || 0;
                } catch (e) { return; }
                if (zhe && zhe < 10) {
                    document.getElementById('vip-text').textContent = '老客户 ' + zhe + ' 折 · 已自动算进价格';
                    vipBar.classList.remove('hidden');
                } else {
                    vipBar.classList.add('hidden');
                }
                loadMenu(digits);
            }
            function filterMenu(cat) {
                currentCat = cat;
                document.getElementById('btn-cake').className = 'pill' + (cat === 'cake' ? ' on' : '');
                document.getElementById('btn-drink').className = 'pill' + (cat === 'drink' ? ' on' : '');
                renderMenu();
            }
            function renderMenu() {
                const list = products.filter(p => p.category === currentCat);
                if (!list.length) {
                    document.getElementById('menu-list').innerHTML =
                        '<div class="card p-10 text-center text-[13px] text-[#8fa198] col-span-2">这个分类暂时没有商品</div>';
                    return;
                }
                document.getElementById('menu-list').innerHTML = list.map(p => {
                    const out = p.sold_out;
                    const hasOff = p.original_price && p.original_price > p.price;
                    return `
                    <div class="card p-4 flex gap-4 items-center overflow-hidden ${out ? 'done-card' : ''}">
                        <div class="thumb">
                            <span>${p.emoji || '🍰'}</span>
                            ${p.image ? `<img src="${p.image}" alt="${p.name}" onerror="this.style.display='none'">` : ''}
                        </div>
                        <div class="flex-1 min-w-0">
                            <h4 class="font-medium text-[15px] truncate">${p.name} ${out ? '<span class="text-[10px] px-1.5 py-0.5 rounded-full bg-[#eef3ef] text-[#8ba396] align-middle">今日售罄</span>' : ''}</h4>
                            ${p.name_en ? `<p class="text-[11.5px] text-[#a8bbb1] truncate leading-tight">${p.name_en}</p>` : ''}
                            <p class="text-[12px] text-[#8fa198] mt-1 truncate">${p.desc || ''}</p>
                            <div class="flex items-center justify-between gap-2 mt-2.5">
                                <div class="min-w-0 leading-tight">
                                    <div class="text-[15px] font-semibold text-[#3f6b53] whitespace-nowrap">RM ${p.price.toFixed(2)}</div>
                                    ${hasOff ? `<div class="text-[11px] text-[#b0bfb7] line-through mt-0.5 whitespace-nowrap">RM ${p.original_price.toFixed(2)}</div>` : ''}
                                </div>
                                <div class="flex items-center gap-2">
                                    <button onclick="updateCart(${p.id}, -1)" class="mini s" ${out ? 'disabled' : ''}>−</button>
                                    <span class="text-sm font-medium w-5 text-center">${cart[p.id] ? cart[p.id].count : 0}</span>
                                    <button onclick="updateCart(${p.id}, 1)" class="mini g" ${out ? 'disabled' : ''}>+</button>
                                </div>
                            </div>
                        </div>
                    </div>`;
                }).join('');
            }
            function updateCart(id, change) {
                let p = products.find(item => item.id === id);
                if (!p || p.sold_out) { return; }
                if (!cart[id] && change > 0) cart[id] = { ...p, count: 1 };
                else if (cart[id]) {
                    cart[id].count += change;
                    if (cart[id].count <= 0) delete cart[id];
                }
                renderMenu(); updateSummary();
            }
            function updateSummary() {
                let count = 0, total = 0;
                for (let id in cart) { count += cart[id].count; total += cart[id].price * cart[id].count; }
                document.getElementById('cart-count').innerText = count;
                document.getElementById('cart-total').innerText = total.toFixed(2);
            }
            let payMethod = 'online';
            function setPay(m) {
                payMethod = (m === 'cash') ? 'cash' : 'online';
                document.getElementById('pay-online').classList.toggle('on', payMethod === 'online');
                document.getElementById('pay-cash').classList.toggle('on', payMethod === 'cash');
                updatePayCard();
            }
            function updateFulfilNote() {
                const note = document.getElementById('fulfil-note');
                if (!note) return;
                const pickup = document.getElementById('fulfil').value === 'pickup';
                note.textContent = pickup
                    ? '自取请联系商家约定地点和时间 · Contact the seller for pickup'
                    : '送到请写清地址，学校记得注明班级 · Please give a clear delivery address';
            }
            function updatePayCard() {
                const card = document.getElementById('pay-card');
                if (!card) return;
                if (payMethod !== 'online') { card.classList.add('hidden'); return; }
                card.classList.remove('hidden');
                const note = document.getElementById('pay-note');
                const hasNote = !!(shop && (shop.payment_note || '').trim());
                if (!hasNote) note.textContent = '店家会联系你确认付款方式，转好账记得告诉店家一声。';
            }
            let checkoutOpen = false;
            function toggleCheckout(force) {
                const box = document.getElementById('checkout-form');
                const arrow = document.getElementById('co-arrow');
                const label = document.getElementById('co-label');
                checkoutOpen = (force === true) ? true : (force === false ? false : !checkoutOpen);
                box.style.maxHeight = checkoutOpen ? '372px' : '0px';
                arrow.textContent = checkoutOpen ? '⌄' : '⌃';
                label.textContent = checkoutOpen ? '收起取货信息' : '填写取货信息';
                if (checkoutOpen) {
                    setTimeout(function () {
                        const el = document.getElementById('customer-name');
                        if (!el.value) el.focus();
                    }, 360);
                }
            }
            async function submitOrder() {
                if (shop && shop.shop_open === false) { alert('今天已经打烊啦，明天再来吧～'); return; }
                let items = Object.values(cart);
                if (!items.length) { alert('请先选择商品'); return; }
                let customer = document.getElementById('customer-name').value.trim();
                let contact = document.getElementById('customer-contact').value.trim();
                let address = document.getElementById('customer-address').value.trim();
                if (!checkoutOpen && (!customer || !contact || !address)) { toggleCheckout(true); return; }
                if (!customer) { alert('请先填写称呼或桌号'); return; }
                let digits = contact.replace(/[^0-9]/g, '');
                if (digits.startsWith('60') && digits.length > 9) digits = '0' + digits.slice(2);
                if (!(digits.length >= 9 && digits.length <= 11 && digits.startsWith('0'))) {
                    alert('联系方式要填手机号，例如 012-3456789，不然出餐时联系不到你哦');
                    return;
                }
                contact = digits;
                if (!address) { alert('请填写收货地址'); return; }
                let res = await fetch('/api/orders', {
                    method: 'POST', headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({
                        items, customer, contact, address, pay: payMethod,
                        fulfil: document.getElementById('fulfil').value,
                        pickup_date: document.getElementById('pick-date').value,
                        pickup_time: document.getElementById('pick-slot').value
                    })
                });
                let data = await res.json();
                if (data.success) {
                    addMyOrder(data.orderId, contact);
                    alert('下单成功！' + customer + '，订单号：' + data.orderId + '\\n可在「我的订单」里查看进度。');
                    cart = {};
                    document.getElementById('customer-name').value = '';
                    document.getElementById('customer-contact').value = '';
                    document.getElementById('customer-address').value = '';
                    renderMenu(); updateSummary();
                    openSheet();
                    pollMine();
                } else {
                    alert('下单失败：' + (data.error || '请稍后再试'));
                }
            }

            /* ============ 我的订单：本地记住 + 按电话找回 ============ */
            const MY_IDS_KEY = 'cake_my_order_ids';
            const MY_CONTACT_KEY = 'cake_my_contact';
            let pendingOrder = null, countdownTimer = null;

            function myOrderIds() {
                try { return JSON.parse(localStorage.getItem(MY_IDS_KEY) || '[]'); } catch (e) { return []; }
            }
            function addMyOrder(id, contact) {
                const ids = myOrderIds();
                if (ids.indexOf(id) === -1) ids.unshift(id);
                localStorage.setItem(MY_IDS_KEY, JSON.stringify(ids.slice(0, 20)));
                if (contact) localStorage.setItem(MY_CONTACT_KEY, contact);
            }
            function savedContact() { return localStorage.getItem(MY_CONTACT_KEY) || ''; }

            function openSheet() {
                document.getElementById('mine-contact').value = savedContact();
                document.getElementById('sheet-mask').classList.remove('hidden');
                pollMine();
            }
            function closeSheet() { document.getElementById('sheet-mask').classList.add('hidden'); }

            async function loginByPhone() {
                const phone = document.getElementById('mine-contact').value.trim();
                if (!phone) { alert('先输入下单时的联系号码'); return; }
                localStorage.setItem(MY_CONTACT_KEY, phone);
                await pollMine();
            }

            const STATUS_TEXT = {
                new: { label: '商家已收到 · 准备中', color: '#5d8a6c', bg: '#eaf5ee' },
                done: { label: '已完成 · 待你确认', color: '#3f6b53', bg: '#dcefe3' },
                confirmed: { label: '✓ 已确认完成', color: '#8ba396', bg: '#eef3ef' }
            };

            function waLink(o) {
                if (!shop || !shop.shop_whatsapp) return '';
                let num = String(shop.shop_whatsapp).replace(/[^0-9]/g, '');
                if (num.startsWith('0')) num = '6' + num;
                const text = '你好，我下单了 ' + o.id + '：' + o.items.map(i => i.name + '×' + i.count).join('，')
                    + '，合计 RM ' + o.total.toFixed(2)
                    + '，' + (o.fulfil === 'delivery' ? '请送到 ' + (o.address || '') : '我来自取')
                    + (o.pickup_date ? ('，' + o.pickup_date + ' ' + (o.pickup_time || '')) : '');
                return `<a href="https://wa.me/${num}?text=${encodeURIComponent(text)}" target="_blank" rel="noopener" class="mini g" style="text-decoration:none;display:inline-block">💬 发给店家</a>`;
            }

            function renderMine(list) {
                const box = document.getElementById('mine-list');
                if (!list.length) {
                    box.innerHTML = '<p class="text-[13px] text-[#8fa198] text-center py-6">还没有找到订单。下单时用的是同一个号码就能查到。</p>';
                    return;
                }
                box.innerHTML = list.map(o => {
                    const st = STATUS_TEXT[o.status] || STATUS_TEXT.new;
                    return `
                    <div class="border border-[#eef3ef] rounded-2xl p-4 ${o.status === 'confirmed' ? 'done-card' : ''}">
                        <div class="flex justify-between items-start gap-2">
                            <p class="text-[11px] tracking-wider text-[#9aada3]">${o.id} · ${o.date || ''} ${o.time}</p>
                            <span class="text-[11px] px-2 py-0.5 rounded-full" style="color:${st.color};background:${st.bg}">${st.label}</span>
                        </div>
                        <p class="text-[13px] mt-2 text-[#6d8077]">${o.items.map(i => i.name + ' × ' + i.count).join('，')}</p>
                        <p class="text-[11px] text-[#9aada3] mt-1">${o.pay === 'cash' ? '💵 线下付款' : (o.pay === 'online' ? '💳 线上付款' : '💲 付款方式未标注')}${o.fulfil === 'delivery' ? ' · 送到' : ' · 自取'}${o.pickup_date ? ' · ' + o.pickup_date + ' ' + (o.pickup_time || '') : ''}</p>
                        <div class="flex justify-between items-end mt-2">
                            <div class="${o.status === 'confirmed' ? 'text-[#9aada3]' : 'text-[#3f6b53]'} leading-tight">
                                <p class="text-[15px] font-semibold">RM ${o.total.toFixed(2)}</p>
                                ${o.original_total && o.original_total > o.total ? `<p class="text-[11px] text-[#b0bfb7] line-through">原价 RM ${o.original_total.toFixed(2)}</p>` : ''}
                            </div>
                            ${o.status === 'confirmed'
                                ? `<p class="text-[11px] text-[#9aada3]">${o.confirmed_at || ''} ${o.confirmed_by === 'auto' ? '自动确认' : '本人确认'}</p>`
                                : (o.status === 'done' ? `<button onclick="openConfirmFromList('${o.id}')" class="mini g">确认完成</button>` : waLink(o))}
                        </div>
                    </div>`;
                }).join('');
            }

            async function pollMine() {
                const ids = myOrderIds(), contact = savedContact();
                if (!ids.length && !contact) { renderMine([]); return; }
                const q = new URLSearchParams();
                if (ids.length) q.set('ids', ids.join(','));
                if (contact) q.set('contact', contact);
                let list = [];
                try { list = await (await fetch('/api/orders/mine?' + q.toString())).json(); } catch (e) { return; }
                renderMine(list);
                const needConfirm = list.find(o => o.status === 'done');
                if (needConfirm && !pendingOrder) showConfirm(needConfirm);
            }

            function showConfirm(o) {
                pendingOrder = o;
                const items = o.items.map(i => i.name + ' × ' + i.count).join('，');
                document.getElementById('confirm-sub').textContent =
                    '订单 ' + o.id + '：' + items + '，合计 RM ' + o.total.toFixed(2) + '。\\n东西到手了吗？确认一下就好～';
                document.getElementById('confirm-mask').classList.remove('hidden');
                startCountdown(o);
            }
            function startCountdown(o) {
                if (countdownTimer) clearInterval(countdownTimer);
                let left = o.auto_confirm_in || 0;
                const el = document.getElementById('confirm-countdown');
                const tick = () => {
                    if (left <= 0) { el.textContent = '已自动确认完成'; clearInterval(countdownTimer); pollMine(); return; }
                    const m = Math.floor(left / 60), s = left % 60;
                    el.textContent = '不点的话，' + m + ' 分 ' + String(s).padStart(2, '0') + ' 秒后自动确认';
                    left--;
                };
                tick();
                countdownTimer = setInterval(tick, 1000);
            }
            function closeConfirm() {
                document.getElementById('confirm-mask').classList.add('hidden');
                if (countdownTimer) clearInterval(countdownTimer);
                pendingOrder = null;
            }
            function openConfirmFromList(id) {
                fetch('/api/orders/mine?ids=' + id).then(r => r.json()).then(list => {
                    if (list && list[0]) { pendingOrder = null; showConfirm(list[0]); }
                });
            }
            async function confirmOrder() {
                if (!pendingOrder) { closeConfirm(); return; }
                const ok = await fetch('/api/orders/' + pendingOrder.id + '/confirm', { method: 'POST' });
                const data = await ok.json().catch(() => ({}));
                if (data && data.success) {
                    document.getElementById('confirm-sub').textContent = '谢谢！已记录确认时间 ' + (data.order.confirmed_at || '') + ' 🍰';
                    document.getElementById('confirm-countdown').textContent = '订单已归档到「我的订单」里';
                    pendingOrder = null;
                    if (countdownTimer) clearInterval(countdownTimer);
                    setTimeout(() => { document.getElementById('confirm-mask').classList.add('hidden'); }, 1600);
                    pollMine();
                } else {
                    alert((data && data.error) || '确认失败，稍后再试');
                }
            }

            if (savedContact()) document.getElementById('mine-contact').value = savedContact();
            pollMine();
            setInterval(pollMine, 5000);
            loadMenu();
        </script>
    </body>
    </html>
    """


# ==================== 后台登录 ====================
@app.route("/admin/login", methods=["GET", "POST"])
def admin_login():
    if request.method == "POST":
        if request.form.get("password", "").strip() == ADMIN_PASSWORD:
            session["admin"] = True
            return redirect(url_for("admin"))
        return """<body style="font-family:sans-serif;padding:40px;text-align:center">
                  <p style="color:#a45757">密码不对，返回再试。</p></body>"""
    return """<!DOCTYPE html><html lang="zh-CN"><head><meta charset="UTF-8">
    <meta name="viewport" content="width=device-width,initial-scale=1">
    <title>后台登录</title><script src="https://cdn.tailwindcss.com"></script>
    """ + BASE_STYLE + """</head>
    <body class="min-h-screen flex items-center justify-center px-6">
      <form method="post" class="card p-8 w-full max-w-sm text-center">
        <p class="text-[11px] tracking-[0.3em] text-[#93a79c] mb-2">ADMIN</p>
        <h2 class="text-lg font-semibold mb-6">商家后台</h2>
        <input name="password" type="password" placeholder="请输入后台密码" class="field w-full mb-4" style="padding:11px 14px">
        <button class="grad text-white w-full py-2.5 rounded-full text-sm font-medium">进入后台</button>
      </form>
    </body></html>"""


def need_admin():
    return bool(ADMIN_PASSWORD) and not session.get("admin")


# ==================== 商家后台 ====================
@app.route("/admin")
def admin():
    if need_admin():
        return redirect(url_for("admin_login"))
    if not ADMIN_PASSWORD:
        session["admin"] = True  # 没设密码时，打开后台就算商家身份（成本价据此下发）
    return """
    <!DOCTYPE html>
    <html lang="zh-CN">
    <head>
        <meta charset="UTF-8">
        <meta name="viewport" content="width=device-width, initial-scale=1.0">
        <title>商家后台</title>
        <script src="https://cdn.tailwindcss.com"></script>
    """ + BASE_STYLE + """
    </head>
    <body class="min-h-screen">
        <div class="max-w-3xl mx-auto px-4 py-10">
            <div class="text-center mb-8">
                <p class="text-[11px] tracking-[0.35em] text-[#93a79c] mb-2">MANAGER</p>
                <h2 class="text-xl font-semibold tracking-wide">商家后台</h2>
            </div>

            <div class="card p-5 mb-6">
                <div class="flex justify-between items-center mb-3 gap-2 flex-wrap">
                    <h3 class="text-[15px] font-medium">📋 订单</h3>
                    <div class="flex gap-2 flex-wrap">
                        <button onclick="openReport()" class="mini g">💰 今日利润</button>
                        <button id="notify-btn" onclick="enableNotify()" class="mini g">🔔 开启新订单提醒</button>
                        <button onclick="loadOrders(true)" class="mini s">↻ 刷新</button>
                    </div>
                </div>
            <div class="flex gap-2 mb-3 flex-wrap">
                <button id="tab-today" onclick="switchTab('today')" class="pill on">今日订单</button>
                <button id="tab-history" onclick="switchTab('history')" class="pill">订单记录</button>
                <button id="tab-customers" onclick="switchTab('customers')" class="pill">常客</button>
            </div>
            <div class="flex gap-2 mb-3 flex-wrap items-center">
                <input id="order-search" class="field flex-1" style="min-width:150px"
                       placeholder="搜订单号 / 名字 / 电话 / 地址" oninput="orderQuery=this.value.trim(); loadOrders(true)">
                <button id="f-all" onclick="setFilter('all')" class="pill on">全部</button>
                <button id="f-unpaid" onclick="setFilter('unpaid')" class="pill">未收款</button>
                <button id="f-new" onclick="setFilter('new')" class="pill">待处理</button>
                <button id="f-done" onclick="setFilter('done')" class="pill">待确认</button>
                <button id="f-confirmed" onclick="setFilter('confirmed')" class="pill">已完成</button>
            </div>
            <div class="flex justify-between items-center gap-2 mb-3 px-1">
                <p id="order-stats" class="text-[11px] text-[#9aada3]"></p>
                <div class="flex gap-2">
                    <a href="/api/export.csv" class="mini s" style="text-decoration:none;display:inline-flex;align-items:center">⬇ 导出 CSV</a>
                    <button id="shelve-toggle" onclick="toggleShelved()" class="mini s">📦 已收起</button>
                </div>
            </div>
            <div id="order-list" class="space-y-4"></div>
            <div id="history-panel" class="hidden"></div>
            <div id="customers-panel" class="hidden"></div>
            </div>

            <div class="card p-6 mb-6">
                <div class="flex justify-between items-center mb-3 gap-2">
                    <h3 class="text-[15px] font-medium">🏪 营业设置</h3>
                    <button id="shop-toggle" onclick="toggleShop()" class="mini s">读取中…</button>
                </div>
                <div class="grid gap-3 sm:grid-cols-2">
                    <div><span class="lbl">打烊时给顾客的话</span><input id="closed-note" class="field w-full" placeholder="如：明天 10:00 见～"></div>
                    <div><span class="lbl">可取 / 可送时间段（英文逗号分隔）</span><input id="pickup-slots" class="field w-full" placeholder="10:00-12:00, 12:00-14:00"></div>
                    <div><span class="lbl">可提前预订</span>
                        <select id="advance-days" class="field w-full">
                            <option value="0">只能选今天</option>
                            <option value="1">今天 + 明天</option>
                            <option value="2">今天 + 明天 + 后天</option>
                            <option value="6">未来一周</option>
                        </select>
                    </div>
                    <div><span class="lbl">店家 WhatsApp（买家可一键把订单发给你）</span><input id="shop-wa" class="field w-full" placeholder="如 012-3456789"></div>
                </div>

                <div class="mt-5 pt-4 border-t border-[#f0f5f1]">
                    <div class="flex justify-between items-center mb-2 gap-2">
                        <h4 class="text-[13px] font-medium">🏷 全场折扣</h4>
                        <button id="discount-toggle" onclick="toggleDiscount()" class="mini s">读取中…</button>
                    </div>
                    <div class="flex items-center gap-2">
                        <input id="discount-zhe" type="number" step="0.1" min="0.1" max="10" class="field" style="width:96px" placeholder="9">
                        <span class="text-[12px] text-[#7c8f86]">折（9 = 九折，10 = 原价）</span>
                    </div>
                    <p class="text-[11px] text-[#9aada3] mt-2">开启后买家页显示原价划掉 + 折后价，订单按折后价结算。</p>
                </div>

                <div class="mt-5 pt-4 border-t border-[#f0f5f1]">
                    <h4 class="text-[13px] font-medium mb-2">🧧 老客户折扣（按手机号）</h4>
                    <div class="flex gap-2 flex-wrap items-center">
                        <input id="cd-phone" class="field flex-1" style="min-width:140px" placeholder="手机号 012-3456789">
                        <input id="cd-zhe" type="number" step="0.1" min="0.1" max="9.9" class="field" style="width:88px" placeholder="如 8.5">
                        <input id="cd-until" type="date" class="field" style="width:150px" title="折扣有效期，留空 = 长期有效">
                        <button onclick="addCustDiscount()" class="mini g">添 加</button>
                    </div>
                    <div id="cd-list" class="mt-3 space-y-2"></div>
                    <p class="text-[11px] text-[#9aada3] mt-2">到期日留空 = 一直有效；到期后自动恢复原价，也可以随时删掉（取消）。</p>
                </div>

                <div class="mt-5 pt-4 border-t border-[#f0f5f1]">
                    <h4 class="text-[13px] font-medium mb-2">💳 收款说明 / 收款码</h4>
                    <textarea id="pay-note" rows="2" class="field w-full" placeholder="如：DuitNow 转账到 012-3456789，转好后截图发我"></textarea>
                    <div class="flex items-center gap-3 mt-2 flex-wrap">
                        <input id="qr-file" type="file" accept="image/*" class="field flex-1" style="padding:6px 8px">
                        <button onclick="uploadQR()" class="mini g">上传收款码</button>
                    </div>
                    <p id="qr-hint" class="text-[11px] text-[#9aada3] mt-2"></p>
                    <p class="text-[11px] text-[#9aada3] mt-1">收款说明和收款码会显示在买家点餐页，方便他们转账。</p>
                </div>

                <div class="text-right mt-4">
                    <button onclick="saveShop()" class="mini g" style="padding:10px 26px">保存营业设置</button>
                </div>
            </div>

            <div class="card p-6 mb-6">
                <div class="flex justify-between items-center mb-3 gap-2 flex-wrap">
                    <h3 class="text-[15px] font-medium">📢 买家首页顶部通知</h3>
                    <button id="notice-toggle" onclick="toggleNotice()" class="mini s">读取中…</button>
                </div>
                <textarea id="notice-input" rows="3" class="field w-full"
                          placeholder="例：本周五前下单，全单 9 折；满 RM 50 免配送费。可以换行分条写。"></textarea>
                <div class="flex justify-between items-center mt-3">
                    <p class="text-[11px] text-[#9aada3]">开启后会显示在顾客点餐页最上方</p>
                    <button onclick="saveNotice()" class="mini g">保存通知</button>
                </div>
            </div>

            <div class="card p-6 mb-6">
                <h3 class="text-[15px] font-medium mb-4">＋ 添加商品</h3>
                <form id="add-form" class="grid gap-3 sm:grid-cols-2">
                    <div><span class="lbl">商品名称</span><input name="name" class="field w-full" placeholder="如：抹茶千层蛋糕" required></div>
                    <div><span class="lbl">英文商品名（选填，显示给顾客）</span><input name="name_en" class="field w-full" placeholder="如：Matcha Mille Crepe"></div>
                    <div><span class="lbl">价格（RM）</span><input name="price" type="number" step="0.01" min="0" class="field w-full" placeholder="如：25" required></div>
                    <div><span class="lbl">成本价（RM，可不填，顾客看不到）</span><input name="cost" type="number" step="0.01" min="0" class="field w-full" placeholder="选填，如 9.5"></div>
                    <div><span class="lbl">单独折扣（折，可不填）</span><input name="discount" type="number" step="0.1" min="0.1" max="10" class="field w-full" placeholder="如 8.5 = 八五折；留空跟全场"></div>
                    <div><span class="lbl">今日份数（可不填 = 不限量）</span><input name="stock" type="number" min="0" class="field w-full" placeholder="选填，如 10"></div>
                    <div><span class="lbl">分类</span>
                        <select name="category" class="field w-full">
                            <option value="cake">精品蛋糕</option>
                            <option value="drink">现制饮品</option>
                        </select>
                    </div>
                    <div><span class="lbl">商品照片（可选）</span><input name="image" type="file" accept="image/*" class="field w-full" style="padding:6px 8px"></div>
                    <div class="sm:col-span-2"><span class="lbl">备注 / 简介</span><input name="desc" class="field w-full" placeholder="如：每日限量，需提前 2 小时预订"></div>
                    <div class="sm:col-span-2 text-right">
                        <button class="mini g" style="padding:10px 26px">添加到菜单</button>
                    </div>
                </form>
            </div>

            <div class="card p-6 mb-8">
                <div class="flex justify-between items-center mb-4">
                    <h3 class="text-[15px] font-medium">商品管理</h3>
                    <button onclick="loadProducts()" class="mini s">↻ 刷新</button>
                </div>
                <div id="product-list" class="space-y-3"></div>
            </div>

        </div>

        <!-- 今日利润 -->
        <div id="report-mask" class="hidden fixed inset-0 z-50 bg-[#20352b]/40 flex items-center justify-center px-5"
             onclick="if(event.target===this)closeReport()">
            <div class="card w-full max-w-sm p-7 text-center">
                <p id="report-title" class="text-[11px] tracking-[0.3em] text-[#93a79c] mb-2">DAILY PROFIT</p>
                <h3 class="text-lg font-semibold">今天赚的小钱钱</h3>
                <p id="report-date" class="text-[11px] text-[#9aada3] mt-1"></p>
                <div id="report-body" class="mt-5"></div>
                <button onclick="closeReport()" class="grad text-white w-full py-3 rounded-full text-sm font-medium mt-6 shadow-md">知道啦</button>
            </div>
        </div>

        <script>
            async function loadProducts() {
                let res = await fetch('/api/products');
                let items = await res.json();
                const box = document.getElementById('product-list');
                if (!items.length) { box.innerHTML = '<p class="text-[13px] text-[#8fa198]">还没有商品</p>'; return; }
                box.innerHTML = items.map(p => `
                    <div class="border border-[#eef3ef] rounded-2xl p-3 flex gap-3 items-start" data-id="${p.id}">
                        <div class="thumb" style="width:64px;height:64px;border-radius:14px">
                            <span style="font-size:20px">${p.emoji || '🍰'}</span>
                            ${p.image ? `<img src="${p.image}" onerror="this.style.display='none'">` : ''}
                        </div>
                        <div class="flex-1 min-w-0">
                            <input class="field w-full mb-2" data-f="name" value="${p.name.replace(/"/g, '&quot;')}">
                            <input class="field w-full mb-2" data-f="name_en" value="${(p.name_en || '').replace(/"/g, '&quot;')}" placeholder="英文商品名（选填，顾客页会显示在中文名下面）">
                            <div class="flex gap-2 mb-1 flex-wrap items-end">
                                <label class="text-[10px] text-[#8fa198]">售价 RM<br><input class="field" data-f="price" type="number" step="0.01" value="${p.price}" style="width:92px" title="顾客看到的价格"></label>
                                <label class="text-[10px] text-[#8fa198]">成本 RM（可不填）<br><input class="field" data-f="cost" type="number" step="0.01" value="${p.cost || ''}" placeholder="选填" style="width:104px" title="只有你能看到，用来算利润"></label>
                                <label class="text-[10px] text-[#8fa198]">单独折扣<br><input class="field" data-f="discount" type="number" step="0.1" min="0.1" max="10" value="${p.discount == null ? '' : p.discount}" placeholder="如 8.5" style="width:78px" title="填 8.5 = 八五折；留空 = 跟随全场折扣"></label>
                                <label class="text-[10px] text-[#8fa198]">今日剩几份<br><input class="field" data-f="stock" type="number" min="0" value="${p.stock === null || p.stock === undefined ? '' : p.stock}" placeholder="不限" style="width:92px" title="留空 = 不限量；0 = 今日售罄"></label>
                                <select class="field" data-f="category" style="width:100px">
                                    <option value="cake" ${p.category === 'cake' ? 'selected' : ''}>蛋糕</option>
                                    <option value="drink" ${p.category === 'drink' ? 'selected' : ''}>饮品</option>
                                </select>
                                <button class="mini ${p.available === false ? 'd' : 's'}" onclick="toggleAvailable(${p.id}, ${p.available === false})">
                                    ${p.available === false ? '已下架' : '售卖中'}
                                </button>
                            </div>
                            <p class="text-[10px] text-[#a9bbb1] mb-1">现价 RM ${(p.eff_price == null ? p.price : p.eff_price).toFixed(2)}${p.factor != null && p.factor < 1 ? `（原价 RM ${p.price.toFixed(2)}，打 ${(p.factor * 10).toFixed(1).replace('.0', '')} 折）` : ''} · 净赚 = 售价 − 成本</p>
                            <input class="field w-full" data-f="desc" value="${(p.desc || '').replace(/"/g, '&quot;')}" placeholder="备注 / 简介">
                        </div>
                        <div class="flex flex-col gap-2">
                            <button class="mini g" onclick="saveProduct(${p.id})">保存</button>
                            <button class="mini d" onclick="delProduct(${p.id})">删除</button>
                        </div>
                    </div>
                `).join('');
            }
            async function saveProduct(id) {
                const row = document.querySelector('[data-id="' + id + '"]');
                const get = f => row.querySelector('[data-f="' + f + '"]').value;
                const stockRaw = get('stock').trim();
                const discRaw = get('discount').trim();
                const body = {
                    name: get('name'), name_en: get('name_en'), price: parseFloat(get('price')),
                    cost: parseFloat(get('cost') || '0') || 0,
                    stock: stockRaw === '' ? null : parseInt(stockRaw, 10),
                    discount: discRaw === '' ? null : parseFloat(discRaw),
                    category: get('category'), desc: get('desc')
                };
                if (!body.name || isNaN(body.price)) { alert('名称和价格不能为空'); return; }
                await fetch('/api/products/' + id, {
                    method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body)
                });
                await loadProducts();
            }
            async function toggleAvailable(id, next) {
                await fetch('/api/products/' + id, {
                    method: 'PUT', headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ available: next })
                });
                await loadProducts();
            }
            async function delProduct(id) {
                if (!confirm('确定删除这个商品吗？')) return;
                await fetch('/api/products/' + id, { method: 'DELETE' });
                await loadProducts();
            }
            document.getElementById('add-form').addEventListener('submit', async (e) => {
                e.preventDefault();
                const res = await fetch('/api/products', { method: 'POST', body: new FormData(e.target) });
                const data = await res.json();
                if (data.success) {
                    alert('已添加：' + data.product.name);
                    e.target.reset();
                    loadProducts();
                } else {
                    alert('添加失败：' + (data.error || '未知错误'));
                }
            });

            let lastCount = null;
            let audioCtx = null;
            let noticeEnabled = false;

            async function loadNotice() {
                const s = await (await fetch('/api/settings')).json();
                noticeEnabled = !!s.notice_enabled;
                document.getElementById('notice-input').value = s.notice || '';
                const btn = document.getElementById('notice-toggle');
                btn.innerText = noticeEnabled ? '✅ 顾客端显示中' : '⏸ 已关闭';
                btn.className = 'mini ' + (noticeEnabled ? 's' : 'd');
            }
            async function saveNotice(silent) {
                const notice = document.getElementById('notice-input').value;
                await fetch('/api/settings', {
                    method: 'PUT', headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ notice, notice_enabled: notice.trim().length > 0 })
                });
                if (!silent) alert('通知已保存，顾客页刷新后生效。');
                loadNotice();
            }
            async function toggleNotice() {
                const notice = document.getElementById('notice-input').value;
                await fetch('/api/settings', {
                    method: 'PUT', headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ notice, notice_enabled: !noticeEnabled })
                });
                loadNotice();
            }

            /* ============ 营业设置 ============ */
            async function loadCustDiscounts() {
                let rows = [];
                try { rows = await (await fetch('/api/customer-discounts')).json(); } catch (e) { return; }
                const box = document.getElementById('cd-list');
                if (!Array.isArray(rows) || !rows.length) {
                    box.innerHTML = '<p class="text-[11.5px] text-[#a9bbb1]">还没有设置老客户折扣</p>';
                    return;
                }
                box.innerHTML = rows.map(r => `
                    <div class="flex justify-between items-center border border-[#eef3ef] rounded-xl px-3 py-2 gap-2">
                        <span class="text-[12.5px] text-[#5f736a]">${r.phone}</span>
                        <span class="flex items-center gap-2 flex-wrap justify-end">
                            <span class="text-[12.5px] font-medium ${r.active ? 'text-[#3f6b53]' : 'text-[#b0bfb7] line-through'}">${r.zhe} 折</span>
                            <span class="text-[10.5px] px-2 py-0.5 rounded-full ${r.active ? 'bg-[#eef5ef] text-[#5f8a6d]' : 'bg-[#f4f4f2] text-[#a9aaa5]'}">${r.until ? (r.active ? '到 ' + r.until : r.until + ' 已过期') : '长期有效'}</span>
                            <button class="mini d" onclick="delCustDiscount('${r.phone}')">取消</button>
                        </span>
                    </div>`).join('');
            }
            async function addCustDiscount() {
                const phone = document.getElementById('cd-phone').value.trim();
                const zhe = document.getElementById('cd-zhe').value.trim();
                const until = document.getElementById('cd-until').value;
                const res = await fetch('/api/customer-discounts', {
                    method: 'POST', headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ phone: phone, zhe: zhe, until: until })
                });
                const data = await res.json();
                if (!res.ok || !data.success) { alert(data.error || '添加失败'); return; }
                document.getElementById('cd-phone').value = '';
                document.getElementById('cd-zhe').value = '';
                document.getElementById('cd-until').value = '';
                loadCustDiscounts();
            }
            async function delCustDiscount(phone) {
                await fetch('/api/customer-discounts/' + encodeURIComponent(phone), { method: 'DELETE' });
                loadCustDiscounts();
            }
            async function loadShopSettings() {
                const s = await (await fetch('/api/settings')).json();
                document.getElementById('closed-note').value = s.closed_note || '';
                document.getElementById('pickup-slots').value = (s.pickup_slots || []).join(', ');
                document.getElementById('advance-days').value = String(s.advance_days == null ? 6 : s.advance_days);
                document.getElementById('shop-wa').value = s.shop_whatsapp || '';
                document.getElementById('pay-note').value = s.payment_note || '';
                document.getElementById('discount-zhe').value = s.discount || 10;
                document.getElementById('qr-hint').textContent = s.payment_qr ? '当前已上传收款码 ✓' : '还没上传收款码';
                const st = document.getElementById('shop-toggle');
                st.innerText = s.shop_open === false ? '⏸ 已打烊（点此营业）' : '✅ 营业中（点此打烊）';
                st.className = 'mini ' + (s.shop_open === false ? 'd' : 's');
                const dt = document.getElementById('discount-toggle');
                dt.innerText = s.discount_enabled ? ('✅ ' + (s.discount || 10) + ' 折生效中') : '⏸ 折扣未开启';
                dt.className = 'mini ' + (s.discount_enabled ? 's' : 'd');
            }
            async function saveShop() {
                const body = {
                    closed_note: document.getElementById('closed-note').value,
                    pickup_slots: document.getElementById('pickup-slots').value,
                    advance_days: parseInt(document.getElementById('advance-days').value, 10),
                    shop_whatsapp: document.getElementById('shop-wa').value,
                    payment_note: document.getElementById('pay-note').value,
                    discount: parseFloat(document.getElementById('discount-zhe').value || '10')
                };
                const res = await fetch('/api/settings', {
                    method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body)
                });
                if (res.ok) { alert('营业设置已保存，买家页刷新后生效。'); loadShopSettings(); }
                else alert('保存失败，检查一下后台密码');
            }
            async function toggleShop() {
                const s = await (await fetch('/api/settings')).json();
                await fetch('/api/settings', {
                    method: 'PUT', headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ shop_open: s.shop_open === false })
                });
                loadShopSettings();
            }
            async function toggleDiscount() {
                const s = await (await fetch('/api/settings')).json();
                const zhe = parseFloat(document.getElementById('discount-zhe').value || '10');
                await fetch('/api/settings', {
                    method: 'PUT', headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ discount_enabled: !s.discount_enabled, discount: zhe })
                });
                loadShopSettings();
                loadProducts();
            }
            async function uploadQR() {
                const input = document.getElementById('qr-file');
                if (!input.files.length) { alert('先选一张收款码图片'); return; }
                const fd = new FormData();
                fd.append('image', input.files[0]);
                const data = await (await fetch('/api/settings/qr', { method: 'POST', body: fd })).json();
                if (data.success) { alert('收款码已上传，买家页会显示'); loadShopSettings(); }
                else { alert('上传失败：' + (data.error || '请重试')); }
            }

            /* ============ 订单搜索 / 筛选 ============ */
            let orderQuery = '', orderFilter = 'all';
            function setFilter(f) {
                orderFilter = f;
                ['all', 'unpaid', 'new', 'done', 'confirmed'].forEach(k => {
                    const b = document.getElementById('f-' + k);
                    if (b) b.className = 'pill' + (k === f ? ' on' : '');
                });
                loadOrders(true);
            }
            function matchOrder(o) {
                if (orderFilter === 'unpaid' && o.paid) return false;
                if (orderFilter === 'new' && o.status !== 'new') return false;
                if (orderFilter === 'done' && o.status !== 'done') return false;
                if (orderFilter === 'confirmed' && o.status !== 'confirmed') return false;
                if (!orderQuery) return true;
                const q = orderQuery.toLowerCase();
                return (o.id + ' ' + (o.customer || '') + ' ' + (o.contact || '') + ' ' + (o.address || '')).toLowerCase().includes(q);
            }

            const RANK = { new: 0, done: 1, confirmed: 2 };

            function statusBadge(o) {
                if (o.status === 'done') {
                    const left = o.auto_confirm_in || 0;
                    const mins = Math.ceil(left / 60);
                    return `<span class="text-[11px] px-2 py-0.5 rounded-full bg-[#e8f0e9] text-[#5d7a6b]">已完成 · 待买家确认${left > 0 ? '（' + mins + ' 分钟后自动确认）' : '（即将自动确认）'}</span>`;
                }
                if (o.status === 'confirmed') {
                    const who = o.confirmed_by === 'auto' ? '自动确认' : '买家确认';
                    return `<span class="text-[11px] px-2 py-0.5 rounded-full bg-[#eef3ef] text-[#8ba396]">✓ 已完成 · ${who} ${o.confirmed_at || ''}</span>`;
                }
                return '<span class="text-[11px] px-2 py-0.5 rounded-full bg-[#eaf5ee] text-[#5d8a6c]">新订单</span>';
            }

            async function loadOrders(fromUser) {
                let res = await fetch('/api/orders');
                let orders = await res.json();
                if (fromUser) lastCount = orders.length;
                checkNewOrders(orders);
                const container = document.getElementById('order-list');
                const stat = document.getElementById('order-stats');
                const shelvedAll = orders.filter(o => o.shelved);
                const toggle = document.getElementById('shelve-toggle');
                toggle.innerText = (showShelved ? '📦 收起已收起' : '📦 已收起') + (shelvedAll.length ? ' (' + shelvedAll.length + ')' : '');
                toggle.className = 'mini ' + (showShelved ? 'g' : 's');
                const list = orders.filter(o => (showShelved || !o.shelved) && matchOrder(o));
                const waiting = list.filter(o => o.status === 'new').length;
                const unconfirmed = list.filter(o => o.status === 'done').length;
                const confirmed = list.filter(o => o.status === 'confirmed').length;
                const sum = list.filter(o => o.status !== 'new').reduce((s, o) => s + o.total, 0);
                stat.textContent = `共 ${list.length} 笔 · 待处理 ${waiting} · 待确认 ${unconfirmed} · 已确认 ${confirmed} · 已完成金额 RM ${sum.toFixed(2)}`;
                if (!list.length) {
                    container.innerHTML = '<div class="card p-10 text-center text-[#8fa198] text-[13px]">暂无订单，等待顾客下单…</div>';
                    return;
                }
                const sorted = list.slice().sort((a, b) => (RANK[a.status] ?? 0) - (RANK[b.status] ?? 0));
                container.innerHTML = sorted.map(o => {
                    const done = o.status === 'done';
                    const confirmed = o.status === 'confirmed';
                    return `
                    <div class="card p-5 ${done || o.shelved ? 'done-card' : ''} ${confirmed || o.shelved ? 'archived' : ''}">
                        <div class="flex justify-between items-start gap-3">
                            <div class="min-w-0">
                                <p class="text-[11px] tracking-wider text-[#9aada3]">${o.id} · ${o.date || ''} ${o.time}${o.done_at ? ' · 完成于 ' + o.done_at : ''}${o.shelved ? ' · 已收起' : ''}</p>
                                <p class="mt-2 text-[15px] txt">
                                    <span class="text-[11px] px-2 py-0.5 rounded-full bg-gradient-to-r from-[#e1f0f7] to-[#e6f2df] text-[#4a7d5f] mr-2">下单人</span>
                                    <span class="font-medium">${o.customer || '未留名'}</span>
                                </p>
                                <p class="mt-1 text-[13px] text-[#6d8077] txt">📞 ${o.contact ? `<a href="https://wa.me/6${o.contact.replace(/^0/, '')}" target="_blank" rel="noopener" style="color:#4a7d5f;text-decoration:underline">${o.contact}</a>` : '未填联系方式'}</p>
                                <p class="mt-1 text-[13px] text-[#6d8077] break-all txt">📍 ${o.address || '未填地址'}</p>
                                <p class="mt-1 text-[13px] text-[#6d8077] txt">🕒 ${o.fulfil === 'delivery' ? '送到' : '自取'} ${o.pickup_date || ''} ${o.pickup_time || ''}</p>
                                <p class="mt-1.5 flex items-center gap-2 flex-wrap txt">
                                    <span class="text-[11px] px-2 py-0.5 rounded-full ${o.pay === 'cash' ? 'bg-[#fbf4ea] text-[#a5845e]' : (o.pay === 'online' ? 'bg-[#eaf2fb] text-[#4a7599]' : 'bg-[#f2f3f2] text-[#9aada3]')}">${o.pay === 'cash' ? '💵 线下付款 Cash' : (o.pay === 'online' ? '💳 线上付款 Online' : '💲 未标注付款')}</span>
                                    <b class="text-[12px]" style="color:${o.paid ? '#4a7d5f' : '#b0846a'}">${o.paid ? '已收款' : '未收款'}</b>
                                </p>
                            </div>
                            <div class="text-right flex flex-col items-end gap-2 shrink-0">
                                <p class="text-lg font-semibold amount ${done || confirmed || o.shelved ? '' : 'text-[#3f6b53]'}">RM ${o.total.toFixed(2)}</p>
                                ${o.discount ? `<p class="text-[10.5px] text-[#a9bbb1] line-through">原价 RM ${(o.original_total || o.total).toFixed(2)}</p>
                                <p class="text-[10.5px] text-[#a9bbb1]">省 RM ${((o.original_total || o.total) - o.total).toFixed(2)}</p>` : ''}
                                ${typeof o.profit === 'number' ? `<p class="text-[10.5px] text-[#a9bbb1]">成本 RM ${(o.cost_total || 0).toFixed(2)}</p><p class="text-[10.5px] text-[#a9bbb1]">净赚 RM ${o.profit.toFixed(2)}</p>` : ''}
                                ${statusBadge(o)}
                                <button class="mini ${o.paid ? 's' : 'g'}" onclick="togglePaid('${o.id}', ${o.paid ? 'false' : 'true'})">${o.paid ? '✅ 已收款' : '💤 未收款'}</button>
                                ${o.status === 'new'
                                    ? `<button class="mini g" onclick="toggleDone('${o.id}', true)">✓ 标记完成</button>`
                                    : (done
                                        ? `<button class="mini s" onclick="toggleDone('${o.id}', false)">撤销完成</button>`
                                        : `<button class="mini ${o.shelved ? 'g' : 's'}" onclick="shelveOrder('${o.id}', ${o.shelved ? 'false' : 'true'})">${o.shelved ? '↥ 重新上架' : '📦 下架收起'}</button>`)}
                            </div>
                        </div>
                        <ul class="mt-3 pt-3 border-t border-[#f0f5f1] text-[13px] space-y-1 ${done || confirmed || o.shelved ? 'txt' : 'text-[#6d8077]'}">
                            ${o.items.map(i => `<li class="flex justify-between"><span>${i.name} × ${i.count}</span><span>RM ${(i.price * i.count).toFixed(2)}</span></li>`).join('')}
                        </ul>
                    </div>
                `;
                }).join('');
            }

            let showShelved = false;
            function toggleShelved() { showShelved = !showShelved; loadOrders(true); }

            async function shelveOrder(id, shelve) {
                await fetch('/api/orders/' + id, {
                    method: 'PATCH', headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ shelved: shelve })
                });
                await loadOrders(true);
            }

            async function togglePaid(id, paid) {
                await fetch('/api/orders/' + id, {
                    method: 'PATCH', headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ paid: paid })
                });
                await loadOrders(true);
            }

            async function toggleDone(id, makeDone) {                await fetch('/api/orders/' + id, {
                    method: 'PATCH', headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ status: makeDone ? 'done' : 'new' })
                });
                await loadOrders(true);
            }

            /* ============ 订单记录（历史） ============ */
            async function loadHistory() {
                const box = document.getElementById('history-panel');
                const res = await fetch('/api/orders/history');
                const list = await res.json();
                const reps = await (await fetch('/api/reports')).json();
                if (!list.length) {
                    box.innerHTML = '<div class="card p-10 text-center text-[#8fa198] text-[13px]">还没有历史订单。每天凌晨会自动归档前一天的订单。</div>';
                    return;
                }
                const groups = {};
                list.slice().reverse().forEach(o => {
                    const d = o.date || '未分组';
                    (groups[d] = groups[d] || []).push(o);
                });
                box.innerHTML = Object.keys(groups).map(date => {
                    const arr = groups[date];
                    const total = arr.reduce((s, o) => s + (o.total || 0), 0);
                    const cost = arr.reduce((s, o) => s + (o.cost_total || 0), 0);
                    const rep = reps[date];
                    const profit = rep ? rep.profit : (total - cost);
                    return `
                    <div class="card p-5 mb-4">
                        <div class="flex justify-between items-baseline mb-3">
                            <p class="text-[13px] font-medium">${date}</p>
                            <p class="text-[11px] text-[#9aada3]">${arr.length} 笔</p>
                        </div>
                        <div class="flex justify-between gap-2 text-[12px] mb-3 bg-[#f7faf8] rounded-2xl px-4 py-3">
                            <div><p class="text-[10px] text-[#9aada3]">营业额</p><p class="text-[#5f736a]">RM ${total.toFixed(2)}</p></div>
                            <div><p class="text-[10px] text-[#9aada3]">成本</p><p class="text-[#5f736a]">RM ${cost.toFixed(2)}</p></div>
                            <div><p class="text-[10px] text-[#9aada3]">净赚</p><p class="text-[#3f6b53] font-semibold">RM ${profit.toFixed(2)}</p></div>
                        </div>
                        <div class="space-y-2">
                        ${arr.map(o => `
                            <div class="flex justify-between items-start gap-3 border-t border-[#f3f7f4] pt-2 text-[13px]">
                                <div class="min-w-0">
                                    <p class="text-[#5f736a] truncate">${o.id} · ${o.customer || '未留名'}</p>
                                    <p class="text-[11px] text-[#9aada3] truncate">${o.items.map(i => i.name + '×' + i.count).join('，')}</p>
                                    <p class="text-[11px] text-[#9aada3]">${o.time} 下单 · ${o.confirmed_at || o.done_at || ''} ${o.confirmed_by === 'auto' ? '自动确认' : (o.status === 'confirmed' ? '已确认' : '未确认')}</p>
                                </div>
                                <p class="font-medium text-[#4a6b5b] shrink-0">RM ${(o.total || 0).toFixed(2)}</p>
                            </div>`).join('')}
                        </div>
                    </div>`;
                }).join('');
            }

            let currentTab = 'today';
            function switchTab(tab) {
                currentTab = tab;
                ['today', 'history', 'customers'].forEach(k => {
                    const b = document.getElementById('tab-' + k);
                    if (b) b.className = 'pill' + (k === tab ? ' on' : '');
                });
                document.getElementById('order-list').classList.toggle('hidden', tab !== 'today');
                document.getElementById('order-stats').classList.toggle('hidden', tab !== 'today');
                document.getElementById('history-panel').classList.toggle('hidden', tab !== 'history');
                document.getElementById('customers-panel').classList.toggle('hidden', tab !== 'customers');
                if (tab === 'history') loadHistory();
                else if (tab === 'customers') loadCustomers();
                else loadOrders(true);
            }

            async function loadCustomers() {
                const box = document.getElementById('customers-panel');
                const list = await (await fetch('/api/customers')).json();
                if (!list.length) {
                    box.innerHTML = '<div class="card p-10 text-center text-[#8fa198] text-[13px]">还没有客户记录，有人下单后这里会按电话自动汇总。</div>';
                    return;
                }
                box.innerHTML = list.map((c, idx) => `
                    <div class="card p-5 mb-3">
                        <div class="flex justify-between items-start gap-3">
                            <div class="min-w-0">
                                <p class="text-[13px] font-medium">#${idx + 1} ${c.names.join(' / ') || '未留名'}</p>
                                <p class="text-[12px] text-[#6d8077] mt-1">📞 <a href="https://wa.me/6${c.contact.replace(/^0/, '')}" target="_blank" rel="noopener" style="color:#4a7d5f;text-decoration:underline">${c.contact}</a></p>
                                <p class="text-[11px] text-[#9aada3] mt-1">常点：${c.favorites.map(f => f.name + '×' + f.count).join('，') || '—'}</p>
                                <p class="mt-1.5">${c.discount_zhe
                                    ? `<span class="text-[11px] px-2 py-0.5 rounded-full ${c.discount_active ? 'bg-gradient-to-r from-[#e1f0f7] to-[#e6f2df] text-[#4a7d5f]' : 'bg-[#f4f4f2] text-[#a9aaa5]'}">🎫 ${c.discount_zhe} 折${c.discount_until ? (c.discount_active ? ' · 到 ' + c.discount_until : ' · 已过期') : ''}</span>`
                                    : '<span class="text-[11px] text-[#b0bfb7]">无专属折扣</span>'}</p>
                            </div>
                            <div class="text-right shrink-0">
                                <p class="text-[15px] font-semibold text-[#3f6b53]">${c.orders} 单</p>
                                <p class="text-[11px] text-[#9aada3]">累计 RM ${c.spent.toFixed(2)}</p>
                                <p class="text-[10px] text-[#b0bfb7] mt-1">最近 ${c.last}</p>
                            </div>
                        </div>
                    </div>`).join('');
            }

            function checkNewOrders(orders) {
                if (lastCount === null) { lastCount = orders.length; return; }
                if (orders.length < lastCount) { lastCount = orders.length; return; }  // 每日清空
                if (orders.length > lastCount) {
                    const fresh = orders.slice(0, orders.length - lastCount);
                    lastCount = orders.length;
                    notifyNewOrders(fresh);
                }
            }

            function notifyNewOrders(fresh) {
                playChime();
                if (navigator.vibrate) navigator.vibrate([120, 60, 120]);
                const first = fresh[fresh.length - 1];
                document.title = '(' + fresh.length + ') 新订单 · 商家后台';
                if (window.Notification && Notification.permission === 'granted') {
                    const body = fresh.length === 1
                        ? `${first.customer} · RM ${first.total.toFixed(2)} · ${first.items.map(i => i.name + '×' + i.count).join('，')}`
                        : `共 ${fresh.length} 笔新订单，合计 RM ${fresh.reduce((s, o) => s + o.total, 0).toFixed(2)}`;
                    new Notification('🍰 有新订单进来', { body, tag: 'cake-order', renotify: true });
                }
                const list = document.getElementById('order-list');
                if (list) {
                    list.style.transition = 'box-shadow .4s';
                    list.style.boxShadow = '0 0 0 3px rgba(169,214,234,.8)';
                    setTimeout(() => { list.style.boxShadow = 'none'; }, 1400);
                }
            }

            function playChime() {
                try {
                    if (!audioCtx) audioCtx = new (window.AudioContext || window.webkitAudioContext)();
                    if (audioCtx.state === 'suspended') audioCtx.resume();
                    const t0 = audioCtx.currentTime;
                    [880, 1174].forEach((freq, idx) => {
                        const osc = audioCtx.createOscillator();
                        const gain = audioCtx.createGain();
                        osc.type = 'sine';
                        osc.frequency.value = freq;
                        const start = t0 + idx * 0.18;
                        gain.gain.setValueAtTime(0, start);
                        gain.gain.linearRampToValueAtTime(0.28, start + 0.05);
                        gain.gain.exponentialRampToValueAtTime(0.001, start + 0.5);
                        osc.connect(gain);
                        gain.connect(audioCtx.destination);
                        osc.start(start);
                        osc.stop(start + 0.55);
                    });
                } catch (e) { console.warn('提示音不可用', e); }
            }

            async function enableNotify() {
                playChime();  // 用一次用户点击解锁音频播放权限
                if (window.Notification && Notification.permission === 'default') {
                    try { await Notification.requestPermission(); } catch (e) {}
                }
                const ok = !window.Notification || Notification.permission === 'granted';
                const btn = document.getElementById('notify-btn');
                btn.innerText = ok ? '🔔 提醒已开启' : '🔕 系统通知被拒绝（声音仍有效）';
                btn.className = 'mini ' + (ok ? 's' : 'd');
                if (ok && window.Notification && Notification.permission === 'granted') {
                    new Notification('提醒已开启', { body: '顾客一下单，这里就会响铃并弹通知。' });
                }
            }

            document.addEventListener('visibilitychange', () => {
                if (!document.hidden) document.title = '商家后台';
            });

            /* ============ 今天赚的小钱钱 ============ */
            let currentReport = null;

            async function openReport() {
                const data = await (await fetch('/api/reports/today')).json();
                currentReport = data;
                const rep = data.report;
                document.getElementById('report-date').textContent = data.date + ' · 只统计有进账的单';
                const body = document.getElementById('report-body');
                if (!rep) {
                    body.innerHTML = '<p class="text-[13px] text-[#8fa198] py-6">今天还没有进账，不记账。</p>';
                } else {
                    body.innerHTML = `
                        <p class="text-[40px] font-semibold text-[#3f6b53] leading-tight">RM ${rep.profit.toFixed(2)}</p>
                        <p class="text-[12px] text-[#9aada3] mt-1">净赚</p>
                        <div class="flex justify-center gap-6 mt-4 text-[13px] text-[#6d8077]">
                            <div><p class="text-[10px] text-[#9aada3]">营业额</p><p>RM ${rep.revenue.toFixed(2)}</p></div>
                            <div><p class="text-[10px] text-[#9aada3]">成本</p><p>RM ${rep.cost.toFixed(2)}</p></div>
                            <div><p class="text-[10px] text-[#9aada3]">订单</p><p>${rep.orders} 单</p></div>
                        </div>
                        <div class="mt-5 text-[12px] text-[#8fa198] text-left bg-[#f7faf8] rounded-2xl px-4 py-3 space-y-1">
                            ${Object.keys(rep.items).map(k => `<p class="flex justify-between"><span>${k}</span><span>× ${rep.items[k]}</span></p>`).join('')}
                        </div>
                        ${rep.missing_cost && rep.missing_cost.length ? `<p class="text-[10.5px] text-[#b08a6a] mt-3 leading-relaxed">※ ${rep.missing_cost.join('、')} 还没填成本，这部分利润会偏高，去商品管理补上更准。</p>` : ''}`;
                }
                document.getElementById('report-mask').classList.remove('hidden');
            }

            function closeReport() {
                document.getElementById('report-mask').classList.add('hidden');
                if (currentReport && currentReport.need_popup) {
                    fetch('/api/reports/ack', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ date: currentReport.date }) });
                    currentReport.need_popup = false;
                }
            }

            async function checkReportPopup() {
                try {
                    const d = await (await fetch('/api/reports/today')).json();
                    if (d.need_popup) openReport();
                } catch (e) {}
            }

            loadProducts();
            loadNotice();
            loadShopSettings();
            loadCustDiscounts();
            loadOrders();
            checkReportPopup();
            setInterval(() => { if (currentTab === 'today') loadOrders(); }, 4000);
        </script>
    </body>
    </html>
    """


# ==================== API：商品 ====================
@app.route("/api/products", methods=["GET"])
def get_products():
    if not session.get("admin"):  # 顾客端不下发成本价，价格换成折后价
        cust = customer_factor(request.args.get("contact"))
        out = []
        for p in products:
            q = {k: v for k, v in p.items() if k not in ("cost", "discount")}
            q["original_price"] = round(float(p.get("price") or 0), 2)
            q["price"] = eff_price(p, cust)
            left = stock_left(p)
            q["stock"] = left
            q["sold_out"] = left is not None and left <= 0
            out.append(q)
        return jsonify(out)
    return jsonify([dict(p, eff_price=eff_price(p), stock=stock_left(p),
                         factor=product_factor(p)) for p in products])


# ==================== API：店铺设置（顶部通知） ====================
@app.route("/api/customer-discount")
def api_customer_discount():
    """买家填完手机号后查一下自己有没有老客户折扣。"""
    zhe = customer_factor(request.args.get("contact"))
    return jsonify({"success": True, "zhe": round(zhe * 10, 2) if zhe else 0})


@app.route("/api/customer-discounts", methods=["GET", "POST"])
@app.route("/api/customer-discounts/<phone>", methods=["DELETE"])
def api_customer_discounts(phone=None):
    if need_admin():
        return jsonify({"success": False, "error": "未登录"}), 401
    pool = settings.setdefault("customer_discounts", {})
    if request.method == "GET":
        rows = []
        for k in pool.keys():
            entry = customer_entry(k)
            if not entry:
                continue
            rows.append({"phone": k, "zhe": round(entry["zhe"], 2),
                         "until": entry["until"], "active": not entry_expired(entry)})
        rows.sort(key=lambda r: r["phone"])
        return jsonify(rows)
    if request.method == "DELETE":
        pool.pop(normalize_phone(phone), None)
        save_settings(settings)
        return jsonify({"success": True})
    data = request.json or {}
    phone_no = normalize_phone(data.get("phone"))
    if not (phone_no and 9 <= len(phone_no) <= 11 and phone_no.startswith("0")):
        return jsonify({"success": False, "error": "手机号格式不对"}), 400
    try:
        zhe = float(data.get("zhe"))
    except (TypeError, ValueError):
        return jsonify({"success": False, "error": "折数填个数字，比如 8.5"}), 400
    if not (0 < zhe < 10):
        return jsonify({"success": False, "error": "折数要在 0~10 之间（9 = 九折）"}), 400
    until = (data.get("until") or "").strip()[:10]
    if until:
        try:
            datetime.datetime.strptime(until, "%Y-%m-%d")
        except ValueError:
            return jsonify({"success": False, "error": "到期日格式要写成 2026-12-31"}), 400
        if until < time.strftime("%Y-%m-%d"):
            return jsonify({"success": False, "error": "到期日不能早于今天"}), 400
    with _lock:
        pool[phone_no] = {"zhe": round(zhe, 2), "until": until}
        save_settings(settings)
    return jsonify({"success": True, "phone": phone_no, "zhe": round(zhe, 2), "until": until})


@app.route("/api/settings", methods=["GET", "PUT"])
def api_settings():
    if request.method == "PUT":
        if need_admin():
            return jsonify({"success": False, "error": "未登录"}), 401
        data = request.json or {}
        text_fields = {"notice": 2000, "closed_note": 120, "payment_note": 500,
                       "pickup_slots": 200, "shop_whatsapp": 30}
        bool_fields = ("notice_enabled", "shop_open", "discount_enabled")
        with _lock:
            for f, limit in text_fields.items():
                if f in data:
                    settings[f] = str(data[f])[:limit]
            for f in bool_fields:
                if f in data:
                    settings[f] = bool(data[f])
            if "discount" in data:
                try:
                    settings["discount"] = min(10.0, max(0.1, float(data["discount"])))
                except (TypeError, ValueError):
                    pass
            if "advance_days" in data:
                try:
                    settings["advance_days"] = max(0, min(6, int(data["advance_days"])))
                except (TypeError, ValueError):
                    pass
            save_settings(settings)
        return jsonify({"success": True, **settings, "pickup_slots": slots_list()})
    if need_admin():
        return jsonify({**settings, "pickup_slots": slots_list()})
    return jsonify(buyer_settings())


@app.route("/api/settings/qr", methods=["POST"])
def upload_qr():
    """商家上传收款二维码。"""
    if need_admin():
        return jsonify({"success": False, "error": "未登录"}), 401
    file = request.files.get("image")
    if not file or not file.filename:
        return jsonify({"success": False, "error": "没有收到图片"}), 400
    ext = file.filename.rsplit(".", 1)[-1].lower()
    if ext not in ALLOWED_EXT:
        return jsonify({"success": False, "error": "只支持 jpg / png / webp"}), 400
    fname = f"qr-{int(time.time())}-{uuid.uuid4().hex[:6]}.{ext}"
    file.save(os.path.join(UPLOAD_DIR, secure_filename(fname)))
    with _lock:
        old = settings.get("payment_qr") or ""
        settings["payment_qr"] = "/media/" + fname
        save_settings(settings)
    if old.startswith("/media/"):
        path = os.path.join(UPLOAD_DIR, os.path.basename(old))
        if os.path.exists(path):
            os.remove(path)
    return jsonify({"success": True, "payment_qr": settings["payment_qr"]})


@app.route("/api/products", methods=["POST"])
def add_product():
    if need_admin():
        return jsonify({"success": False, "error": "未登录"}), 401
    name = (request.form.get("name") or "").strip()
    try:
        price = float(request.form.get("price") or 0)
    except ValueError:
        price = 0
    category = request.form.get("category") or "cake"
    desc = (request.form.get("desc") or "").strip()
    try:
        cost = float(request.form.get("cost") or 0)
    except ValueError:
        cost = 0
    stock_raw = (request.form.get("stock") or "").strip()
    if stock_raw == "":
        stock = None
    else:
        try:
            stock = max(0, int(float(stock_raw)))
        except ValueError:
            stock = None
    name_en = (request.form.get("name_en") or "").strip()[:80]
    discount_raw = (request.form.get("discount") or "").strip()
    try:
        p_discount = min(10.0, max(0.1, float(discount_raw))) if discount_raw else None
    except ValueError:
        p_discount = None
    if not name or price <= 0:
        return jsonify({"success": False, "error": "名称和价格必须填写"}), 400

    image_url = ""
    file = request.files.get("image")
    if file and file.filename:
        ext = file.filename.rsplit(".", 1)[-1].lower()
        if ext not in ALLOWED_EXT:
            return jsonify({"success": False, "error": "只支持 jpg / png / webp"}), 400
        fname = f"{int(time.time())}-{uuid.uuid4().hex[:8]}.{ext}"
        file.save(os.path.join(UPLOAD_DIR, secure_filename(fname)))
        image_url = "/media/" + fname

    with _lock:
        new_id = max([p["id"] for p in products], default=100) + 1
        item = {
            "id": new_id, "name": name, "name_en": name_en, "price": price, "cost": cost,
            "stock": stock, "discount": p_discount, "category": category,
            "desc": desc, "emoji": "🍰" if category == "cake" else "🧋",
            "image": image_url, "available": True,
        }
        products.append(item)
        save_products(products)
    return jsonify({"success": True, "product": item})


@app.route("/api/products/<int:pid>", methods=["PUT", "DELETE"])
def edit_product(pid):
    if need_admin():
        return jsonify({"success": False, "error": "未登录"}), 401
    with _lock:
        target = next((p for p in products if p["id"] == pid), None)
        if not target:
            return jsonify({"success": False, "error": "商品不存在"}), 404
        if request.method == "DELETE":
            products.remove(target)
            if target.get("image", "").startswith("/media/"):
                old = os.path.join(UPLOAD_DIR, os.path.basename(target["image"]))
                if os.path.exists(old):
                    os.remove(old)
            save_products(products)
            return jsonify({"success": True})
        data = request.json or {}
        if "name" in data and str(data["name"]).strip():
            target["name"] = str(data["name"]).strip()
        if "name_en" in data:
            target["name_en"] = str(data["name_en"]).strip()[:80]
        if "discount" in data:
            raw = data["discount"]
            if raw is None or str(raw).strip() == "":
                target["discount"] = None
            else:
                try:
                    target["discount"] = min(10.0, max(0.1, float(raw)))
                except (TypeError, ValueError):
                    target["discount"] = None
        if "price" in data:
            try:
                target["price"] = float(data["price"])
            except (TypeError, ValueError):
                pass
        if "cost" in data:
            try:
                target["cost"] = max(0.0, float(data["cost"]))
            except (TypeError, ValueError):
                pass
        if "stock" in data:
            raw = data["stock"]
            if raw is None or str(raw).strip() == "":
                target["stock"] = None
            else:
                try:
                    target["stock"] = max(0, int(float(raw)))
                except (TypeError, ValueError):
                    target["stock"] = None
        if "category" in data and data["category"] in ("cake", "drink"):
            target["category"] = data["category"]
        if "desc" in data:
            target["desc"] = str(data["desc"]).strip()
        if "available" in data:
            target["available"] = bool(data["available"])
        save_products(products)
    return jsonify({"success": True, "product": target})


@app.route("/media/<name>")
def media(name):
    return send_from_directory(UPLOAD_DIR, name)


# ==================== API：订单 ====================
@app.route("/api/orders", methods=["GET", "POST"])
def handle_orders():
    if request.method == "POST":
        if not settings.get("shop_open", True):
            return jsonify({"success": False, "error": "今天已经打烊啦"}), 400
        data = request.json or {}
        raw_items = data.get("items") or []
        if not isinstance(raw_items, list) or not raw_items:
            return jsonify({"success": False, "error": "没有选择商品"}), 400
        customer = (data.get("customer") or "").strip()[:20] or "未留名"
        contact = normalize_contact(data.get("contact"))
        address = (data.get("address") or "").strip()[:80]
        if not contact:
            return jsonify({"success": False, "error": "联系方式要填手机号，如 012-3456789"}), 400
        if not address:
            return jsonify({"success": False, "error": "请填写收货地址"}), 400
        fulfil = "delivery" if data.get("fulfil") == "delivery" else "pickup"
        pay_method = "online" if data.get("pay") == "online" else "cash"
        pickup_date = (data.get("pickup_date") or "").strip()[:20]
        pickup_time = (data.get("pickup_time") or "").strip()[:30]

        wanted = []
        for it in raw_items:
            try:
                pid = int(it.get("id"))
                count = max(1, min(99, int(it.get("count") or 1)))
            except (TypeError, ValueError):
                return jsonify({"success": False, "error": "商品数据不合法"}), 400
            wanted.append((pid, count))

        with _lock:
            items, total, cost_total, original_total = [], 0.0, 0.0, 0.0
            # 先检查库存，避免扣到一半失败
            for pid, count in wanted:
                product = next((p for p in products if p["id"] == pid), None)
                if not product:
                    return jsonify({"success": False, "error": "商品已下架，请刷新菜单"}), 400
                left = stock_left(product)
                if left is not None and left <= 0:
                    return jsonify({"success": False, "error": f"{product['name']} 今天卖完了"}), 400
                if left is not None and left < count:
                    return jsonify({"success": False, "error": f"{product['name']} 只剩 {left} 份"}), 400
            cust = customer_factor(contact)
            for pid, count in wanted:
                product = next(p for p in products if p["id"] == pid)
                base = float(product["price"])
                price = round(base * final_factor(product, cust), 2)
                unit_cost = float(product.get("cost") or 0)
                items.append({
                    "id": pid, "name": product["name"], "price": price,
                    "original_price": round(base, 2), "cost": unit_cost, "count": count,
                })
                total += price * count
                original_total += base * count
                cost_total += unit_cost * count
                left = stock_left(product)
                if left is not None:
                    product["stock"] = left - count
            save_products(products)

            oid = "ORD" + str(int(time.time()))[-6:]
            n = 1
            while any(o["id"] == oid for o in orders + history):
                oid = "ORD" + str(int(time.time()) + n)[-6:]
                n += 1
            new_order = {
                "id": oid, "customer": customer, "items": items, "total": round(total, 2),
                "original_total": round(original_total, 2),
                "discount": round(total / original_total * 10, 2) if original_total and total < original_total else 0,
                "cost_total": round(cost_total, 2), "profit": round(total - cost_total, 2),
                "contact": contact, "address": address, "status": "new",
                "fulfil": fulfil, "pickup_date": pickup_date, "pickup_time": pickup_time,
                "pay": pay_method,
                "customer_discount": round(cust * 10, 2) if cust else 0,
                "paid": bool(data.get("paid") or False),
                "time": time.strftime("%H:%M:%S"), "date": time.strftime("%Y-%m-%d"),
                "ts": int(time.time()), "done_ts": 0, "done_at": "",
                "confirmed_ts": 0, "confirmed_at": "", "confirmed_by": "",
            }
            orders.insert(0, new_order)
            save_orders()
        return jsonify({"success": True, "orderId": oid, "total": new_order["total"],
                        "original_total": new_order["original_total"]})

    if need_admin():
        return jsonify({"success": False, "error": "未登录"}), 401
    auto_confirm_sweep()
    now = time.time()
    return jsonify([_public_order(o, now, for_admin=True) for o in orders])


@app.route("/api/orders/mine")
def my_orders():
    """买家查自己的订单：凭订单号（本地记住）或下单时的电话。"""
    auto_confirm_sweep()
    ids = [i for i in (request.args.get("ids", "") or "").split(",") if i.strip()]
    key = _phone_key(request.args.get("contact", ""))
    now = time.time()
    found = []
    for o in orders + history:
        hit_id = o["id"] in ids
        hit_phone = bool(key) and _phone_key(o.get("contact")) == key
        if hit_id or hit_phone:
            found.append(_public_order(o, now))
    # 新的排前面
    found.sort(key=lambda o: (o.get("date", ""), o.get("time", "")), reverse=True)
    return jsonify(found)


@app.route("/api/orders/<oid>/confirm", methods=["POST"])
def confirm_order(oid):
    """买家点“确认完成”。商家还没标记完成时不许确认。"""
    now = time.time()
    with _lock:
        for o in orders + history:
            if o["id"] != oid:
                continue
            if o.get("status") == "confirmed":
                return jsonify({"success": True, "order": _public_order(o, now), "already": True})
            if o.get("status") != "done":
                return jsonify({"success": False, "error": "商家还没标记完成，稍等一会儿"}), 400
            o["status"] = "confirmed"
            o["confirmed_ts"] = int(now)
            o["confirmed_at"] = time.strftime("%H:%M:%S")
            o["confirmed_by"] = "buyer"
            save_orders()
            save_history()
            return jsonify({"success": True, "order": _public_order(o, now)})
    return jsonify({"success": False, "error": "订单不存在"}), 404


@app.route("/api/orders/history")
def orders_history():
    if need_admin():
        return jsonify({"success": False, "error": "未登录"}), 401
    auto_confirm_sweep()
    return jsonify(history)


# ==================== API：每日利润 ====================
@app.route("/api/reports/today")
def report_today():
    if need_admin():
        return jsonify({"success": False, "error": "未登录"}), 401
    auto_confirm_sweep()
    date = time.strftime("%Y-%m-%d")
    rep = build_day_report(date, orders)
    seen = settings.get("report_seen_date") == date
    need_popup = bool(rep) and not seen and datetime.datetime.now().hour >= REPORT_HOUR
    return jsonify({"date": date, "report": rep, "need_popup": need_popup,
                    "report_hour": REPORT_HOUR, "seen": seen})


@app.route("/api/reports/ack", methods=["POST"])
def report_ack():
    if need_admin():
        return jsonify({"success": False, "error": "未登录"}), 401
    date = (request.json or {}).get("date") or time.strftime("%Y-%m-%d")
    with _lock:
        settings["report_seen_date"] = date
        save_settings(settings)
    return jsonify({"success": True})


@app.route("/api/reports")
def reports_list():
    if need_admin():
        return jsonify({"success": False, "error": "未登录"}), 401
    auto_confirm_sweep()
    return jsonify(reports)


@app.route("/api/customers")
def customers():
    """常客统计：按电话号码汇总下单次数和常点商品。"""
    if need_admin():
        return jsonify({"success": False, "error": "未登录"}), 401
    auto_confirm_sweep()
    data = {}
    for o in history + orders:
        key = o.get("contact") or ""
        if not key:
            continue
        c = data.setdefault(key, {"contact": key, "names": set(), "orders": 0,
                                  "spent": 0.0, "last": "", "items": {}})
        c["orders"] += 1
        c["spent"] += float(o.get("total") or 0)
        if o.get("customer"):
            c["names"].add(o["customer"])
        for i in o.get("items", []):
            c["items"][i["name"]] = c["items"].get(i["name"], 0) + int(i.get("count", 1))
        stamp = f"{o.get('date', '')} {o.get('time', '')}"
        if stamp > c["last"]:
            c["last"] = stamp
    out = []
    for c in data.values():
        fav = sorted(c["items"].items(), key=lambda kv: -kv[1])[:3]
        c_entry = customer_entry(c["contact"])
        out.append({
            "contact": c["contact"], "names": sorted(c["names"]),
            "orders": c["orders"], "spent": round(c["spent"], 2), "last": c["last"],
            "favorites": [{"name": n, "count": k} for n, k in fav],
            "discount_zhe": round(c_entry["zhe"], 2) if c_entry else 0,
            "discount_until": (c_entry or {}).get("until", ""),
            "discount_active": bool(c_entry) and not entry_expired(c_entry),
        })
    out.sort(key=lambda c: (-c["orders"], -c["spent"]))
    return jsonify(out)


@app.route("/api/export.csv")
def export_csv():
    """导出全部订单（含历史）为 CSV，Excel 可直接打开。"""
    if need_admin():
        return jsonify({"success": False, "error": "未登录"}), 401
    auto_confirm_sweep()
    status_text = {"new": "新订单", "done": "待确认", "confirmed": "已完成"}
    fulfil_text = {"pickup": "自取", "delivery": "外送"}
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["日期", "时间", "订单号", "下单人", "联系方式", "地址", "取货方式",
                     "取货日期", "时间段", "商品", "数量", "原价合计", "实收", "成本",
                     "利润", "收款", "状态", "完成时间", "确认时间"])
    for o in sorted(history + orders, key=lambda x: (x.get("date", ""), x.get("time", ""))):
        items = " / ".join(f"{i.get('name')}×{i.get('count')}" for i in o.get("items", []))
        count = sum(int(i.get("count", 1)) for i in o.get("items", []))
        writer.writerow([
            o.get("date", ""), o.get("time", ""), o.get("id", ""), o.get("customer", ""),
            o.get("contact", ""), o.get("address", ""),
            fulfil_text.get(o.get("fulfil", ""), "自取"),
            o.get("pickup_date", ""), o.get("pickup_time", ""),
            items, count, f"{float(o.get('original_total') or o.get('total') or 0):.2f}",
            f"{float(o.get('total') or 0):.2f}", f"{_order_cost(o):.2f}",
            f"{float(o.get('profit') or 0):.2f}",
            "已收款" if o.get("paid") else "未收款",
            status_text.get(o.get("status", "new"), "新订单"),
            o.get("done_at", ""), o.get("confirmed_at", ""),
        ])
    data = "\ufeff" + buf.getvalue()  # BOM，Excel 打开中文不乱码
    return Response(
        data, mimetype="text/csv; charset=utf-8",
        headers={"Content-Disposition": f"attachment; filename=cake-orders-{time.strftime('%Y%m%d')}.csv"},
    )


@app.route("/api/orders/<oid>", methods=["PATCH"])
def update_order(oid):
    if need_admin():
        return jsonify({"success": False, "error": "未登录"}), 401
    data = request.json or {}
    status = data.get("status")
    if status is not None and status not in ("new", "done"):
        return jsonify({"success": False, "error": "状态只能是 new 或 done"}), 400
    if status is None and not ({"shelved", "paid"} & set(data.keys())):
        return jsonify({"success": False, "error": "没有要修改的内容"}), 400
    with _lock:
        for o in orders:
            if o["id"] != oid:
                continue
            if status and o.get("status") == "confirmed" and status == "done":
                return jsonify({"success": False, "error": "这单买家已经确认过了"}), 400
            if status:
                o["status"] = status
                if status == "done":
                    o["done_ts"] = int(time.time())
                    o["done_at"] = time.strftime("%H:%M:%S")
                else:
                    o["done_ts"] = 0
                    o["done_at"] = ""
                o["confirmed_ts"] = 0
                o["confirmed_at"] = ""
                o["confirmed_by"] = ""
                o["shelved"] = False
            if "shelved" in data:
                o["shelved"] = bool(data["shelved"])
            if "paid" in data:
                o["paid"] = bool(data["paid"])
            save_orders()
            return jsonify({"success": True, "order": _public_order(o)})
    return jsonify({"success": False, "error": "订单不存在"}), 404


if __name__ == "__main__":
    app.run(
        host="0.0.0.0",
        port=int(os.environ.get("PORT", 5001)),
        debug=os.environ.get("DEBUG", "0") == "1",
    )
