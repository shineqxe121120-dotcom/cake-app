import datetime
import os
import threading
import time

from flask import Flask, jsonify, request

app = Flask(__name__)

# 模拟数据库：商品列表与订单列表
# image 支持两种写法："/static/img/xxx.jpg"（本地图片）或 "https://..." （网络图片）
products = [
    {
        "id": 101,
        "name": "草莓雪山奶油蛋糕",
        "price": 168.0,
        "category": "cake",
        "desc": "新鲜草莓搭配动物奶油",
        "emoji": "🍓",
        "image": "/static/img/cake-101.jpg",
    },
    {
        "id": 102,
        "name": "浓郁黑森林切块",
        "price": 28.0,
        "category": "cake",
        "desc": "经典巧克力与樱桃",
        "emoji": "🍫",
        "image": "/static/img/cake-102.jpg",
    },
    {
        "id": 201,
        "name": "多肉厚乳芝士茶",
        "price": 22.0,
        "category": "drink",
        "desc": "香浓芝士奶盖，搭配鲜果",
        "emoji": "🧋",
        "image": "/static/img/drink-201.jpg",
    },
    {
        "id": 202,
        "name": "手打冰柠茉莉绿",
        "price": 16.0,
        "category": "drink",
        "desc": "清新绿茶与爆汁柠檬",
        "emoji": "🍋",
        "image": "/static/img/drink-202.jpg",
    },
]

orders = []  # 存储顾客提交的订单

# 每天固定时间自动清空订单（默认凌晨 4 点，可用环境变量 RESET_HOUR 调整）
RESET_HOUR = int(os.environ.get("RESET_HOUR", 4))


def _daily_clear_orders():
    while True:
        now = datetime.datetime.now()
        target = now.replace(hour=RESET_HOUR, minute=0, second=0, microsecond=0)
        if target <= now:
            target += datetime.timedelta(days=1)
        time.sleep(max(1, (target - now).total_seconds()))
        orders.clear()
        print(f"[{datetime.datetime.now():%Y-%m-%d %H:%M}] 已清空昨日订单", flush=True)


threading.Thread(target=_daily_clear_orders, daemon=True).start()

# 两个页面共用的视觉样式（浅蓝 → 抹茶绿 柔和渐变，ins 风）
BASE_STYLE = """
    <style>
        :root {
            --sky: #dceef7;
            --mint: #dcefdc;
            --ink: #2f3e37;
            --sub: #7c8f86;
            --matcha: #4a7d5f;
        }
        * { -webkit-font-smoothing: antialiased; }
        body {
            font-family: -apple-system, BlinkMacSystemFont, "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", sans-serif;
            color: var(--ink);
            background: linear-gradient(160deg, #eaf6fc 0%, #edf7ef 48%, #f8fbf8 100%);
            background-attachment: fixed;
        }
        .glass {
            background: rgba(255, 255, 255, 0.66);
            backdrop-filter: blur(18px);
            -webkit-backdrop-filter: blur(18px);
        }
        .card {
            background: #fff;
            border-radius: 26px;
            box-shadow: 0 12px 30px rgba(118, 152, 140, 0.10);
            transition: transform .25s ease, box-shadow .25s ease;
        }
        .card:hover { transform: translateY(-3px); box-shadow: 0 16px 36px rgba(118, 152, 140, 0.16); }
        .grad { background: linear-gradient(135deg, #a9d6ea 0%, #b6ddb2 100%); }
        .grad-text {
            background: linear-gradient(120deg, #6faecb 0%, #79ab74 100%);
            -webkit-background-clip: text;
            background-clip: text;
            color: transparent;
        }
        .pill {
            border-radius: 999px;
            padding: 9px 18px;
            font-size: 13px;
            color: var(--sub);
            background: rgba(255,255,255,.7);
            border: 1px solid rgba(255,255,255,.9);
            transition: all .25s ease;
            white-space: nowrap;
        }
        .pill.on {
            color: #33553f;
            background: linear-gradient(135deg, #cfe9f5 0%, #d7ecd2 100%);
            box-shadow: 0 6px 18px rgba(140, 175, 160, 0.28);
        }
        .thumb {
            position: relative;
            width: 92px; height: 92px;
            border-radius: 20px;
            overflow: hidden;
            flex: 0 0 auto;
            background: linear-gradient(135deg, #e7f3f9 0%, #e9f4e4 100%);
            display: flex; align-items: center; justify-content: center;
            font-size: 30px;
        }
        .thumb img { position: absolute; inset: 0; width: 100%; height: 100%; object-fit: cover; }
        .step {
            width: 30px; height: 30px; border-radius: 999px;
            display: flex; align-items: center; justify-content: center;
            font-size: 16px; line-height: 1;
        }
        input, button { font-family: inherit; }
        .field {
            border: 1px solid rgba(150, 180, 168, .35);
            border-radius: 16px;
            background: rgba(255,255,255,.85);
        }
        .field:focus { outline: none; border-color: #9cc9b1; box-shadow: 0 0 0 3px rgba(156,201,177,.22); }
        ::-webkit-scrollbar { width: 6px; }
        ::-webkit-scrollbar-thumb { background: #d5e6dd; border-radius: 99px; }
    </style>
"""


# ==================== 1. 顾客点餐端页面 ====================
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
        <div class="max-w-3xl mx-auto px-4 pt-8 pb-40">
            <header class="text-center mb-7">
                <p class="text-[11px] tracking-[0.35em] text-[#93a79c] mb-2">SWEET TIME</p>
                <h1 class="text-2xl font-semibold tracking-wide">甜蜜时光</h1>
                <p class="text-[13px] text-[#7c8f86] mt-2">今天想吃点什么？</p>
            </header>

            <div class="flex gap-2 justify-center mb-6">
                <button onclick="filterMenu('cake')" id="btn-cake" class="pill on">🎂 精品蛋糕</button>
                <button onclick="filterMenu('drink')" id="btn-drink" class="pill">🧋 现制饮品</button>
            </div>

            <div id="menu-list" class="grid gap-4 sm:grid-cols-2"></div>
        </div>

        <div class="fixed bottom-0 left-0 right-0 glass border-t border-white/70">
            <div class="max-w-3xl mx-auto px-4 pt-3 pb-5">
                <input id="customer-name" maxlength="20" placeholder="留个称呼或桌号，方便叫号"
                       class="field w-full px-4 py-2.5 text-sm mb-3">
                <div class="flex justify-between items-center">
                    <div class="text-sm text-[#7c8f86]">
                        已选 <span id="cart-count" class="font-semibold text-[#4a7d5f]">0</span> 件
                        <span class="ml-3 text-base font-semibold text-[#3f6b53]">RM <span id="cart-total">0.00</span></span>
                    </div>
                    <button onclick="submitOrder()" class="grad text-white px-6 py-2.5 rounded-full text-sm font-medium shadow-md">提交订单</button>
                </div>
            </div>
        </div>

        <script>
            let products = [];
            let cart = {};
            let currentCat = 'cake';

            async function loadMenu() {
                let res = await fetch('/api/products');
                products = await res.json();
                renderMenu();
            }

            function filterMenu(cat) {
                currentCat = cat;
                document.getElementById('btn-cake').className = 'pill' + (cat === 'cake' ? ' on' : '');
                document.getElementById('btn-drink').className = 'pill' + (cat === 'drink' ? ' on' : '');
                renderMenu();
            }

            function renderMenu() {
                const list = products.filter(p => p.category === currentCat);
                document.getElementById('menu-list').innerHTML = list.map(p => `
                    <div class="card p-4 flex gap-4 items-center">
                        <div class="thumb">
                            <span>${p.emoji || '🍰'}</span>
                            ${p.image ? `<img src="${p.image}" alt="${p.name}" onerror="this.style.display='none'">` : ''}
                        </div>
                        <div class="flex-1 min-w-0">
                            <h4 class="font-medium text-[15px] truncate">${p.name}</h4>
                            <p class="text-[12px] text-[#8fa198] mt-1 truncate">${p.desc}</p>
                            <div class="flex items-center justify-between mt-3">
                                <span class="text-[15px] font-semibold text-[#3f6b53]">RM ${p.price.toFixed(2)}</span>
                                <div class="flex items-center gap-2">
                                    <button onclick="updateCart(${p.id}, -1)" class="step bg-[#eef4f0] text-[#6b8579]">−</button>
                                    <span class="text-sm font-medium w-5 text-center">${cart[p.id] ? cart[p.id].count : 0}</span>
                                    <button onclick="updateCart(${p.id}, 1)" class="step grad text-white shadow-sm">+</button>
                                </div>
                            </div>
                        </div>
                    </div>
                `).join('');
            }

            function updateCart(id, change) {
                let p = products.find(item => item.id === id);
                if (!cart[id] && change > 0) {
                    cart[id] = { ...p, count: 1 };
                } else if (cart[id]) {
                    cart[id].count += change;
                    if (cart[id].count <= 0) delete cart[id];
                }
                renderMenu();
                updateSummary();
            }

            function updateSummary() {
                let count = 0, total = 0;
                for (let id in cart) {
                    count += cart[id].count;
                    total += cart[id].price * cart[id].count;
                }
                document.getElementById('cart-count').innerText = count;
                document.getElementById('cart-total').innerText = total.toFixed(2);
            }

            async function submitOrder() {
                let items = Object.values(cart);
                if (items.length === 0) { alert('请先选择商品'); return; }
                let customer = document.getElementById('customer-name').value.trim();
                if (!customer) { alert('请先填写称呼或桌号'); return; }
                let res = await fetch('/api/orders', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ items, customer })
                });
                let data = await res.json();
                if (data.success) {
                    alert('下单成功！' + customer + '，订单号：' + data.orderId);
                    cart = {};
                    document.getElementById('customer-name').value = '';
                    renderMenu();
                    updateSummary();
                }
            }
            loadMenu();
        </script>
    </body>
    </html>
    """


# ==================== 2. 商家后台收单页面 ====================
@app.route("/admin")
def admin():
    return """
    <!DOCTYPE html>
    <html lang="zh-CN">
    <head>
        <meta charset="UTF-8">
        <meta name="viewport" content="width=device-width, initial-scale=1.0">
        <title>商家接单后台</title>
        <script src="https://cdn.tailwindcss.com"></script>
    """ + BASE_STYLE + """
    </head>
    <body class="min-h-screen">
        <div class="max-w-2xl mx-auto px-4 py-10">
            <div class="text-center mb-8">
                <p class="text-[11px] tracking-[0.35em] text-[#93a79c] mb-2">ORDER BOARD</p>
                <h2 class="text-xl font-semibold tracking-wide">商家实时订单</h2>
            </div>
            <div class="flex justify-end mb-4">
                <button onclick="loadOrders()" class="pill on">↻ 刷新</button>
            </div>
            <div id="order-list" class="space-y-4"></div>
        </div>
        <script>
            async function loadOrders() {
                let res = await fetch('/api/orders');
                let orders = await res.json();
                const container = document.getElementById('order-list');
                if (orders.length === 0) {
                    container.innerHTML = '<div class="card p-10 text-center text-[#8fa198] text-sm">暂无订单，等待顾客下单…</div>';
                    return;
                }
                container.innerHTML = orders.map(o => `
                    <div class="card p-5">
                        <div class="flex justify-between items-start">
                            <div>
                                <p class="text-[11px] tracking-wider text-[#9aada3]">${o.id} · ${o.date || ''} ${o.time}</p>
                                <p class="mt-2 text-[15px]">
                                    <span class="text-[11px] px-2 py-0.5 rounded-full bg-gradient-to-r from-[#e1f0f7] to-[#e6f2df] text-[#4a7d5f] mr-2">下单人</span>
                                    <span class="font-medium">${o.customer || '未留名'}</span>
                                </p>
                            </div>
                            <div class="text-right">
                                <p class="text-lg font-semibold text-[#3f6b53]">RM ${o.total.toFixed(2)}</p>
                                <span class="text-[11px] px-2 py-0.5 rounded-full bg-[#eaf5ee] text-[#5d8a6c]">新订单</span>
                            </div>
                        </div>
                        <ul class="mt-3 pt-3 border-t border-[#f0f5f1] text-[13px] text-[#6d8077] space-y-1">
                            ${o.items.map(i => `<li class="flex justify-between"><span>${i.name} × ${i.count}</span><span>RM ${(i.price * i.count).toFixed(2)}</span></li>`).join('')}
                        </ul>
                    </div>
                `).join('');
            }
            loadOrders();
            setInterval(loadOrders, 5000);
        </script>
    </body>
    </html>
    """


# ==================== 3. API 接口 ====================
@app.route("/api/products", methods=["GET"])
def get_products():
    return jsonify(products)


@app.route("/api/orders", methods=["GET", "POST"])
def handle_orders():
    if request.method == "POST":
        data = request.json or {}
        items = data.get("items") or []
        customer = (data.get("customer") or "").strip() or "未留名"
        total = sum(item["price"] * item["count"] for item in items)

        order_id = "ORD" + str(int(time.time()))[-6:]

        new_order = {
            "id": order_id,
            "customer": customer,
            "items": items,
            "total": total,
            "time": time.strftime("%H:%M:%S"),
            "date": time.strftime("%Y-%m-%d"),
        }
        orders.insert(0, new_order)  # 最新订单排在前面
        return jsonify({"success": True, "orderId": order_id})
    else:
        return jsonify(orders)


if __name__ == "__main__":
    app.run(
        host="0.0.0.0",
        port=int(os.environ.get("PORT", 5001)),
        debug=os.environ.get("DEBUG", "0") == "1",
    )
