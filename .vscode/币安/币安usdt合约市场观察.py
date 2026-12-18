#USDT 永续合约版完整代码（7天费率）
import os
import sys
import subprocess
import time
import datetime
import threading
import json
import ssl
import socket
import webbrowser
import requests
import websocket
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
import urllib.request
from urllib.parse import urlparse
import dash
from dash import dcc, html, Input, Output
import dash_ag_grid as dag

# ==========================================
# 0. 端口清理 (防旧进程冲突)
# ==========================================
PORT = 8066
def kill_port_occupant(port):
    try:
        if sys.platform.startswith('win'):
            cmd = f'netstat -ano | findstr :{port}'
            out = subprocess.check_output(cmd, shell=True).decode('utf-8', errors='ignore')
            for line in out.strip().split('\n'):
                parts = line.split()
                if len(parts) >= 5 and f':{port}' in parts[1] and 'LISTENING' in parts[3]:
                    pid = parts[4]
                    if int(pid) != os.getpid():
                        print(f"[清理] 正在释放端口 {port} (PID: {pid})...")
                        os.system(f'taskkill /F /PID {pid} >nul 2>&1')
        else:
            cmd = f'lsof -i :{port} -t'
            pids = subprocess.check_output(cmd, shell=True).decode('utf-8', errors='ignore').strip().split('\n')
            for pid in pids:
                if pid.isdigit() and int(pid) != os.getpid():
                    os.system(f'kill -9 {pid} >/dev/null 2>&1')
    except Exception:
        pass
kill_port_occupant(PORT)

# ==========================================
# 1. 网络代理自动识别
# ==========================================
WS_FUTURES_BASE = "wss://fstream.binance.com"

def get_best_proxy():
    sys_p = urllib.request.getproxies()
    for k in ['https', 'http']:
        if k in sys_p:
            parsed = urlparse(sys_p[k])
            if parsed.hostname and parsed.port:
                print(f"[代理识别] 检测到系统代理: {parsed.hostname}:{parsed.port}")
                return parsed.hostname, parsed.port
    for p in [7890, 7897, 10809, 10808, 1080, 20811]:
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.settimeout(0.15)
        try:
            if s.connect_ex(('127.0.0.1', p)) == 0:
                s.close()
                print(f"[代理识别] 检测到代理端口: 127.0.0.1:{p}")
                return "127.0.0.1", p
        except Exception:
            pass
        finally:
            s.close()
    return None, None

PROXY_HOST, PROXY_PORT = get_best_proxy()

def get_requests_proxies():
    if PROXY_HOST and PROXY_PORT:
        return {
            "http": f"http://{PROXY_HOST}:{PROXY_PORT}",
            "https": f"http://{PROXY_HOST}:{PROXY_PORT}",
        }
    return {}

def get_ws_kwargs():
    ssl_opts = {"cert_reqs": ssl.CERT_NONE, "check_hostname": False}
    kwargs = {"sslopt": ssl_opts, "ping_interval": 20, "ping_timeout": 10}
    if PROXY_HOST and PROXY_PORT:
        kwargs["http_proxy_host"] = PROXY_HOST
        kwargs["http_proxy_port"] = PROXY_PORT
        kwargs["proxy_type"] = "http"
    return kwargs

# ==========================================
# 2. 全局数据存储
# ==========================================
DATA_LOCK = threading.Lock()
KLINE_LOCK = threading.Lock()
FUNDING_LOCK = threading.Lock()

valid_symbols = set()
TICKER_STORE = {}
BOOK_STORE = {}
TREND_BUFFER = defaultdict(list)
MAX_SECONDS = 300

# 24小时 5m K线缓存 (288根)
KLINE_24H_5M_CACHE = {}
# 24小时 资金费率缓存: sym -> [{"t": ms, "r": funding_rate_float}, ...]
FUNDING_24H_CACHE = {}
EXCLUDE_KEYWORDS = ("UPUSDT", "DOWNUSDT", "BULLUSDT", "BEARUSDT")
REFRESH_COUNT = 0

def fmt_price(v):
    try:
        v = float(v)
    except Exception:
        return "0"
    if v >= 1:
        return f"{v:.4f}"
    elif v >= 0.01:
        return f"{v:.5f}"
    elif v >= 0.0001:
        return f"{v:.6f}"
    else:
        return f"{v:.8f}"

# ==========================================
# 3. USDT 永续合约行情引擎 (REST + WS 双通道)
# ==========================================
def update_tickers_from_data(data_list):
    with DATA_LOCK:
        for t in data_list:
            sym = t.get("s") or t.get("symbol")
            if not sym or not sym.endswith("USDT") or "_" in sym or any(k in sym for k in EXCLUDE_KEYWORDS):
                continue
            last_p = t.get("c") or t.get("lastPrice")
            if not last_p or float(last_p) <= 0:
                continue
            valid_symbols.add(sym)
            high_p = t.get("h") or t.get("highPrice", last_p)
            low_p = t.get("l") or t.get("lowPrice", last_p)
            open_p = t.get("o") or t.get("openPrice", last_p)
            net_chg = t.get("p") or t.get("priceChange", "0")
            pct_chg = t.get("P") or t.get("priceChangePercent", "0")
            vol = t.get("q") or t.get("quoteVolume", "0")
            
            # 合约 24h ticker 若不含买卖一价，则保留原有缓存或以 last_p 兜底
            prev_b = BOOK_STORE.get(sym, {}).get("bid", float(last_p))
            prev_a = BOOK_STORE.get(sym, {}).get("ask", float(last_p))
            bid_p = t.get("b") or t.get("bidPrice") or prev_b
            ask_p = t.get("a") or t.get("askPrice") or prev_a

            TICKER_STORE[sym] = {
                "s": sym, "c": last_p, "h": high_p, "l": low_p, "o": open_p,
                "p": net_chg, "P": pct_chg, "q": vol, "b": bid_p, "a": ask_p
            }
            BOOK_STORE[sym] = {"bid": float(bid_p), "ask": float(ask_p)}

def initial_sync_tickers():
    proxies = get_requests_proxies()
    # 1. 精准获取交易所所有处于交易状态的 USDT 永续合约
    try:
        r_info = requests.get("https://fapi.binance.com/fapi/v1/exchangeInfo", proxies=proxies, timeout=5)
        if r_info.status_code == 200:
            info_data = r_info.json()
            with DATA_LOCK:
                for s in info_data.get("symbols", []):
                    if s.get("contractType") == "PERPETUAL" and s.get("quoteAsset") == "USDT" and s.get("status") == "TRADING":
                        valid_symbols.add(s["symbol"])
    except Exception as e:
        print(f"[合约列表拉取异常] {e}")

    # 2. 初始化 24h 价格
    try:
        r = requests.get("https://fapi.binance.com/fapi/v1/ticker/24hr", proxies=proxies, timeout=6)
        if r.status_code == 200:
            update_tickers_from_data(r.json())
            print(f"[合约初始化] 成功装载 {len(valid_symbols)} 个 USDT 永续合约")
    except Exception as e:
        print(f"[合约初始化] 失败: {e}")

    # 3. 初始同步盘口买卖一价
    sync_books_rest()

def sync_books_rest():
    proxies = get_requests_proxies()
    try:
        r = requests.get("https://fapi.binance.com/fapi/v1/ticker/bookTicker", proxies=proxies, timeout=4)
        if r.status_code == 200:
            with DATA_LOCK:
                for b in r.json():
                    sym = b.get("symbol")
                    if sym in valid_symbols:
                        BOOK_STORE[sym] = {
                            "bid": float(b.get("bidPrice", 0)),
                            "ask": float(b.get("askPrice", 0))
                        }
    except Exception:
        pass

def rest_ticker_poller():
    proxies = get_requests_proxies()
    while True:
        try:
            r = requests.get("https://fapi.binance.com/fapi/v1/ticker/24hr", proxies=proxies, timeout=4)
            if r.status_code == 200:
                update_tickers_from_data(r.json())
            sync_books_rest()
        except Exception:
            pass
        time.sleep(2.5)

def ticker_ws_worker():
    url = f"{WS_FUTURES_BASE}/ws/!ticker@arr"
    while True:
        try:
            ws = websocket.WebSocketApp(
                url,
                on_message=lambda w, m: handle_ws_message(m),
                on_error=lambda w, e: None,
                on_close=lambda w, c, m: None,
            )
            ws.run_forever(**get_ws_kwargs())
        except Exception:
            pass
        time.sleep(2)

def handle_ws_message(raw_msg):
    try:
        msg = json.loads(raw_msg)
        items = msg if isinstance(msg, list) else msg.get("data", [])
        if isinstance(items, list):
            update_tickers_from_data(items)
    except Exception:
        pass

# ==========================================
# 4. 24小时 资金费率 (Funding Rate) 引擎
# ==========================================
def initial_funding_load():
    """启动时秒级拉取全量合约的当前资金费率，并构建 24h 时间轴基底"""
    proxies = get_requests_proxies()
    try:
        r = requests.get("https://fapi.binance.com/fapi/v1/premiumIndex", proxies=proxies, timeout=6)
        if r.status_code == 200:
            data = r.json()
            if isinstance(data, list):
                now_ms = int(time.time() * 1000)
                loaded_cnt = 0
                with FUNDING_LOCK:
                    for m in data:
                        sym = m.get("symbol")
                        if not sym:
                            continue
                        raw_r = m.get("lastFundingRate")
                        if raw_r is None or raw_r == "":
                            continue
                        try:
                            funding_r = float(raw_r)  # 不再除以 8，直接使用真实资金费率
                            FUNDING_24H_CACHE[sym] = [
                                {"t": now_ms - 24 * 3600 * 1000, "r": funding_r},
                                {"t": now_ms - 16 * 3600 * 1000, "r": funding_r},
                                {"t": now_ms - 8 * 3600 * 1000, "r": funding_r},
                                {"t": now_ms, "r": funding_r}
                            ]
                            loaded_cnt += 1
                        except (ValueError, TypeError):
                            continue
                print(f"[费率初始化] 成功装载 {loaded_cnt} 个合约的 24h 资金费率基底")
    except Exception as e:
        print(f"[费率初始化] 异常: {e}")

def funding_history_worker():
    """后台异步抓取主流币过去 24 小时实际结算的历史费率 (精准还原过去24h台阶变化)"""
    time.sleep(2.0)
    proxies = get_requests_proxies()
    with DATA_LOCK:
        top_symbols = sorted(
            list(valid_symbols),
            key=lambda s: float(TICKER_STORE.get(s, {}).get("q", 0)),
            reverse=True
        )[:100]

    def fetch_sym_funding(sym):
        try:
            # limit=5 刚好涵盖过去 24~32 小时的实际结算资金费率 (8h一次结算)
            url = f"https://fapi.binance.com/fapi/v1/fundingRate?symbol={sym}&limit=5"
            res = requests.get(url, proxies=proxies, timeout=3.5)
            if res.status_code == 200:
                data = res.json()
                if isinstance(data, list) and len(data) > 0:
                    now_ms = int(time.time() * 1000)
                    pts = []
                    for item in data:
                        t_settle = int(item["fundingTime"])
                        r_settle = float(item["fundingRate"])
                        pts.append({"t": t_settle, "r": r_settle})
                    with FUNDING_LOCK:
                        cur = FUNDING_24H_CACHE.get(sym, [])
                        latest_r = cur[-1]["r"] if cur else float(data[-1]["fundingRate"])
                        pts.append({"t": now_ms, "r": latest_r})
                        pts.sort(key=lambda x: x["t"])
                        FUNDING_24H_CACHE[sym] = pts
        except Exception:
            pass

    with ThreadPoolExecutor(max_workers=6) as ex:
        for s in top_symbols:
            ex.submit(fetch_sym_funding, s)
            time.sleep(0.03)

def markprice_ws_worker():
    """实时 WebSocket：动态追加更新 24h 内的最新资金费率"""
    url = f"{WS_FUTURES_BASE}/ws/!markPrice@arr@1s"
    while True:
        try:
            ws = websocket.WebSocketApp(
                url,
                on_message=lambda w, m: handle_funding_ws(m),
                on_error=lambda w, e: None,
                on_close=lambda w, c, m: None,
            )
            ws.run_forever(**get_ws_kwargs())
        except Exception:
            pass
        time.sleep(3)

def handle_funding_ws(raw_msg):
    try:
        msg = json.loads(raw_msg)
        items = msg if isinstance(msg, list) else msg.get("data", [])
        if not isinstance(items, list):
            return
        now_ms = int(time.time() * 1000)
        cutoff_24h = now_ms - 24 * 3600 * 1000
        with FUNDING_LOCK:
            for m in items:
                sym = m.get("s")
                if not sym:
                    continue
                raw_r = m.get("r")
                if raw_r is None or raw_r == "":
                    continue
                try:
                    funding_r = float(raw_r)
                except (ValueError, TypeError):
                    continue
                hist = FUNDING_24H_CACHE.setdefault(sym, [])
                if not hist:
                    hist.append({"t": cutoff_24h, "r": funding_r})
                    hist.append({"t": now_ms, "r": funding_r})
                else:
                    last = hist[-1]
                    if abs(funding_r - last["r"]) > 1e-7 or (now_ms - last["t"] > 600000):
                        hist.append({"t": now_ms, "r": funding_r})
                    else:
                        last["t"] = now_ms
                while len(hist) > 2 and hist[0]["t"] < cutoff_24h:
                    hist.pop(0)
    except Exception:
        pass

# ==========================================
# 5. 24小时 5m K线加载 (288根)
# ==========================================
def fetch_single_24h_5m(sym, proxies):
    try:
        url = f"https://fapi.binance.com/fapi/v1/klines?symbol={sym}&interval=5m&limit=288"
        res = requests.get(url, proxies=proxies, timeout=3.5)
        if res.status_code == 200:
            data = res.json()
            if len(data) >= 20:
                closes = [float(k[4]) for k in data]
                with KLINE_LOCK:
                    KLINE_24H_5M_CACHE[sym] = closes
                return True
    except Exception:
        pass
    return False

def kline_24h_worker():
    proxies = get_requests_proxies()
    while True:
        with DATA_LOCK:
            targets = sorted(
                list(valid_symbols),
                key=lambda s: float(TICKER_STORE.get(s, {}).get("q", 0)),
                reverse=True
            )
        if targets:
            with KLINE_LOCK:
                missing = [s for s in targets if s not in KLINE_24H_5M_CACHE]
            if missing:
                with ThreadPoolExecutor(max_workers=8) as ex:
                    futures = [ex.submit(fetch_single_24h_5m, s, proxies) for s in missing[:60]]
                    for f in futures:
                        try:
                            f.result()
                        except Exception:
                            pass
        time.sleep(10)

# ==========================================
# 6. 图表生成 (SVG)
# ==========================================
def generate_funding_rate_area_svg(symbol):
    """
    24小时范围 资金费率 (Funding Rate) 面积图：
    - X轴对应过去 24 小时真实时间轴
    - 带 0 轴参考虚线，绿正红负
    - 清楚展现过去 24h 费率变动台阶与最新费率百分比 (如 +0.0100%)
    """
    with FUNDING_LOCK:
        data = list(FUNDING_24H_CACHE.get(symbol, []))
    if not data:
        return ""
    now_ms = int(time.time() * 1000)
    start_24h_ms = now_ms - 24 * 3600 * 1000
    rates = [d['r'] for d in data]
    latest_rate = rates[-1]

    width, height, padding = 160, 40, 2
    chart_width = 95
    usable_width = chart_width - 2 * padding
    usable_height = height - 2 * padding
    y_min = min(rates + [0.0])
    y_max = max(rates + [0.0])
    y_range = y_max - y_min if y_max != y_min else 0.0001
    
    pts = []
    pts.append((padding, height - padding - (data[0]['r'] - y_min) / y_range * usable_height))
    for d in data:
        t_clamped = max(start_24h_ms, min(now_ms, d['t']))
        x = padding + ((t_clamped - start_24h_ms) / (24 * 3600 * 1000)) * usable_width
        y = height - padding - (d['r'] - y_min) / y_range * usable_height
        pts.append((x, y))
    pts.append((padding + usable_width, height - padding - (latest_rate - y_min) / y_range * usable_height))

    polyline_pts = " ".join([f"{x:.1f},{y:.1f}" for x, y in pts])
    bottom_y = height - padding
    polygon_pts = f"{pts[0][0]:.1f},{bottom_y} " + polyline_pts + f" {pts[-1][0]:.1f},{bottom_y}"
    color = "#2EBD85" if latest_rate >= 0 else "#F6465D"
    zero_y = height - padding - (0.0 - y_min) / y_range * usable_height
    zero_y = max(padding, min(height - padding, zero_y))

    # 费率文本显示 (保留4位小数百分比)
    sign = "+" if latest_rate > 0 else ""
    val_text = f"{sign}{latest_rate * 100:.4f}%"
    text_y = max(10, min(height - 2, pts[-1][1] + 4))

    return (
        f'<svg width="{width}" height="{height}" viewBox="0 0 {width} {height}" style="background: transparent;">'
        f'<line x1="{padding}" y1="{zero_y:.1f}" x2="{chart_width - padding}" y2="{zero_y:.1f}" stroke="#5c6573" stroke-width="0.8" stroke-dasharray="2,2" />'
        f'<polygon points="{polygon_pts}" fill="{color}" fill-opacity="0.22" />'
        f'<polyline points="{polyline_pts}" fill="none" stroke="{color}" stroke-width="1.2" stroke-linejoin="round" />'
        f'<text x="{chart_width + 4}" y="{text_y:.1f}" fill="{color}" font-size="10" font-family="monospace">{val_text}</text>'
        f'</svg>'
    )

def generate_daily_area_svg(symbol, last_price, open_price, high_price, low_price):
    with KLINE_LOCK:
        raw_closes = list(KLINE_24H_5M_CACHE.get(symbol, []))
    if raw_closes and len(raw_closes) >= 10:
        closes = raw_closes
        closes[-1] = last_price
        base_open = closes[0]
    else:
        closes = [open_price, low_price, (high_price + low_price) / 2, high_price, last_price]
        base_open = open_price
    y_min, y_max = min(closes), max(closes)
    y_range = y_max - y_min if y_max != y_min else 1.0
    width, height, padding = 160, 40, 2
    chart_width = 95
    x_step = (chart_width - 2 * padding) / (len(closes) - 1)
    pts = []
    for i, p in enumerate(closes):
        x = padding + i * x_step
        y = height - padding - (p - y_min) / y_range * (height - 2 * padding)
        pts.append((x, y))
    polyline_pts = " ".join([f"{x:.1f},{y:.1f}" for x, y in pts])
    bottom_y = height - padding
    polygon_pts = f"{pts[0][0]:.1f},{bottom_y} " + polyline_pts + f" {pts[-1][0]:.1f},{bottom_y}"
    is_up = (last_price >= base_open)
    color = "#2EBD85" if is_up else "#F6465D"
    grad_id = f"g-d-{symbol}"
    text_y = max(10, min(height - 2, pts[-1][1] + 4))
    return (
        f'<svg width="{width}" height="{height}" viewBox="0 0 {width} {height}" style="background: transparent;">'
        f'<defs>'
        f'  <linearGradient id="{grad_id}" x1="0" y1="0" x2="0" y2="1">'
        f'    <stop offset="0%" stop-color="{color}" stop-opacity="0.38"/>'
        f'    <stop offset="100%" stop-color="{color}" stop-opacity="0.02"/>'
        f'  </linearGradient>'
        f'</defs>'
        f'<polygon points="{polygon_pts}" fill="url(#{grad_id})" />'
        f'<polyline points="{polyline_pts}" fill="none" stroke="{color}" stroke-width="1.1" stroke-linejoin="round" />'
        f'<text x="{chart_width + 4}" y="{text_y:.1f}" fill="{color}" font-size="10" font-family="monospace">{fmt_price(last_price)}</text>'
        f'</svg>'
    )

def generate_sparkline_svg(data):
    if not data:
        return ""
    if len(data) == 1:
        data = [data[0], data[0]]
    bids = [d['bid'] for d in data]
    asks = [d['ask'] for d in data]
    all_prices = bids + asks
    y_min, y_max = min(all_prices), max(all_prices)
    y_range = y_max - y_min if y_max != y_min else 1
    width, height, padding = 160, 40, 2
    chart_width = 95
    x_step = (chart_width - 2 * padding) / (len(data) - 1)
    bid_pts = []
    ask_pts = []
    for i in range(len(data)):
        x = padding + i * x_step
        by = height - padding - (bids[i] - y_min) / y_range * (height - 2 * padding)
        ay = height - padding - (asks[i] - y_min) / y_range * (height - 2 * padding)
        bid_pts.append(f"{x:.1f},{by:.1f}")
        ask_pts.append(f"{x:.1f},{ay:.1f}")
    bid_poly = " ".join(bid_pts)
    ask_poly = " ".join(ask_pts)
    last_bid_y = float(bid_pts[-1].split(",")[1])
    last_ask_y = float(ask_pts[-1].split(",")[1])
    bid_text_y = max(10, min(height - 2, last_bid_y + 4))
    ask_text_y = max(10, min(height - 2, last_ask_y + 4))
    return (
        f'<svg width="{width}" height="{height}" viewBox="0 0 {width} {height}">'
        f'<polyline points="{bid_poly}" fill="none" stroke="#2EBD85" stroke-width="1.2" />'
        f'<text x="{chart_width + 4}" y="{bid_text_y:.1f}" fill="#2EBD85" font-size="10" font-family="monospace">{fmt_price(bids[-1])}</text>'
        f'<polyline points="{ask_poly}" fill="none" stroke="#F6465D" stroke-width="1.2" />'
        f'<text x="{chart_width + 4}" y="{ask_text_y:.1f}" fill="#F6465D" font-size="10" font-family="monospace">{fmt_price(asks[-1])}</text>'
        f'</svg>'
    )

# ==========================================
# 7. Dash 前端页面
# ==========================================
app = dash.Dash(__name__)
price_fmt_js = "params.value < 0.01 ? Number(params.value).toFixed(6) : Number(params.value).toFixed(4)"

app.layout = html.Div([
    html.H2(
        "Binance USDT-M 永续合约实时监控面板 (24H 真实走势与资金费率)",
        style={'textAlign': 'center', 'color': '#eaecef', 'fontFamily': 'sans-serif', 'margin': '10px 0 5px 0'}
    ),
    html.Div(
        id='status-bar',
        style={'textAlign': 'center', 'color': '#f0b90b', 'fontSize': '15px', 'fontWeight': 'bold', 'marginBottom': '10px'}
    ),
    dcc.Interval(id='interval-component', interval=2000, n_intervals=0),
    dag.AgGrid(
        id='market-grid',
        columnDefs=[
            {"field": "Instrument", "headerName": "Contract", "width": 130, "pinned": "left"},
            {"field": "Trend", "headerName": "Point Range (5m)", "width": 175, "cellRenderer": "markdown"},
            {"field": "FundingRate", "headerName": "Funding Rate (24h)", "width": 175, "cellRenderer": "markdown"},
            {"field": "DailyTrend", "headerName": "Daily Trend (24h/5m)", "width": 175, "cellRenderer": "markdown"},
            {"field": "High", "headerName": "High", "type": "numericColumn", "valueFormatter": {"function": price_fmt_js}, "enableCellChangeFlash": True},
            {"field": "Low", "headerName": "Low", "type": "numericColumn", "valueFormatter": {"function": price_fmt_js}, "enableCellChangeFlash": True},
            {"field": "Last", "headerName": "Last", "type": "numericColumn", "valueFormatter": {"function": price_fmt_js}, "enableCellChangeFlash": True},
            {
                "field": "Net Chg",
                "headerName": "Net Chg",
                "type": "numericColumn",
                "valueFormatter": {"function": price_fmt_js},
                "cellStyle": {
                    "styleConditions": [
                        {"condition": "params.value < 0", "style": {"color": "#F6465D"}},
                        {"condition": "params.value >= 0", "style": {"color": "#2EBD85"}}
                    ]
                },
                "enableCellChangeFlash": True
            },
            {
                "field": "% Chg",
                "headerName": "% Chg",
                "type": "numericColumn",
                "valueFormatter": {"function": "d3.format('.2f')(params.value) + '%'"},
                "cellStyle": {
                    "styleConditions": [
                        {"condition": "params.value < 0", "style": {"color": "#F6465D"}},
                        {"condition": "params.value >= 0", "style": {"color": "#2EBD85"}}
                    ]
                },
                "enableCellChangeFlash": True
            },
            {"field": "Total Volume", "headerName": "Total Volume", "type": "numericColumn", "valueFormatter": {"function": "d3.format(',.0f')(params.value)"}, "enableCellChangeFlash": True}
        ],
        rowData=[],
        defaultColDef={"sortable": True, "filter": True, "resizable": True},
        className="ag-theme-alpine-dark",
        style={"height": "82vh", "width": "100%"},
        dangerously_allow_code=True,
        dashGridOptions={
            "pagination": True,
            "paginationPageSize": 50,
            "getRowId": {"function": "params.data.Instrument"},
            "animateRows": True
        }
    )
], style={"backgroundColor": "#0b0e14", "padding": "10px"})

@app.callback(
    [Output('market-grid', 'rowData'),
     Output('status-bar', 'children')],
    Input('interval-component', 'n_intervals')
)
def update_grid(n):
    global REFRESH_COUNT
    REFRESH_COUNT += 1
    current_time_str = datetime.datetime.now().strftime("%H:%M:%S")

    with DATA_LOCK:
        tickers_snapshot = dict(TICKER_STORE)
        books_snapshot = dict(BOOK_STORE)
        valid_snapshot = set(valid_symbols)
    with KLINE_LOCK:
        loaded_kline_count = len(KLINE_24H_5M_CACHE)
    with FUNDING_LOCK:
        loaded_funding_count = len(FUNDING_24H_CACHE)

    proxy_str = f"代理: {PROXY_HOST}:{PROXY_PORT}" if PROXY_PORT else "直连"
    status_text = (
        f"🔥 [{proxy_str}] 实时刷新 | 合约监控: {len(valid_snapshot)} | "
        f"24h费率就绪: {loaded_funding_count} | 24hK线就绪: {loaded_kline_count} | "
        f"刷新: 第 {REFRESH_COUNT} 次 | {current_time_str}"
    )

    if not tickers_snapshot or not valid_snapshot:
        return [], status_text

    rows = []
    current_time = time.time()
    for sym, t in tickers_snapshot.items():
        if sym not in valid_snapshot:
            continue
        try:
            last_price = float(t.get("c", 0))
            high_price = float(t.get("h", last_price))
            low_price = float(t.get("l", last_price))
            open_price = float(t.get("o", last_price))
            net_chg = float(t.get("p", 0))
            pct_chg = float(t.get("P", 0))
            total_vol = float(t.get("q", 0))

            bk = books_snapshot.get(sym, {})
            bid_price = float(bk.get("bid", last_price))
            ask_price = float(bk.get("ask", last_price))

            TREND_BUFFER[sym].append({"time": current_time, "bid": bid_price, "ask": ask_price})
            TREND_BUFFER[sym] = [d for d in TREND_BUFFER[sym] if current_time - d["time"] <= MAX_SECONDS]

            rows.append({
                "Instrument": sym,
                "Trend": generate_sparkline_svg(TREND_BUFFER[sym]),
                "FundingRate": generate_funding_rate_area_svg(sym),
                "DailyTrend": generate_daily_area_svg(sym, last_price, open_price, high_price, low_price),
                "High": high_price,
                "Low": low_price,
                "Last": last_price,
                "Net Chg": net_chg,
                "% Chg": pct_chg,
                "Total Volume": total_vol
            })
        except Exception:
            continue

    return sorted(rows, key=lambda x: x['Instrument']), status_text

# ==========================================
# 8. 启动服务
# ==========================================
if __name__ == '__main__':
    # 1. 合约全量初始化
    initial_sync_tickers()
    # 2. 资金费率 24h 基底秒级装载
    initial_funding_load()
    # 3. 启动后台线程 (K线预载、费率历史台阶抓取、实时轮询与WS)
    threading.Thread(target=kline_24h_worker, daemon=True).start()
    threading.Thread(target=funding_history_worker, daemon=True).start()
    threading.Thread(target=rest_ticker_poller, daemon=True).start()
    threading.Thread(target=ticker_ws_worker, daemon=True).start()
    threading.Thread(target=markprice_ws_worker, daemon=True).start()

    print(f"==================================================")
    print(f"合约面板已启动，访问地址: http://127.0.0.1:{PORT}/")
    print(f"==================================================")
    webbrowser.open(f"http://127.0.0.1:{PORT}/")
    app.run(debug=False, port=PORT)