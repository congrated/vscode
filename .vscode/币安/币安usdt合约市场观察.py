#USDT 永续合约版完整代码（7天费率）
import dash
from dash import dcc, html, Input, Output
import dash_ag_grid as dag
import requests
from collections import defaultdict
import time
import threading
import concurrent.futures

# ==========================================
# 1. 初始化数据
# ==========================================
print("正在获取币安全量 USDT 永续合约列表...")
exchange_url = "https://fapi.binance.com/fapi/v1/exchangeInfo"

try:
    exchange_data = requests.get(exchange_url, timeout=10).json()
    valid_symbols = set([
        s["symbol"] for s in exchange_data["symbols"]
        if s["quoteAsset"] == "USDT" 
        and s["contractType"] == "PERPETUAL" 
        and s["status"] == "TRADING"
    ])
    print(f"共找到 {len(valid_symbols)} 个有效 USDT 永续合约。")
except Exception as e:
    print(f"获取合约列表失败: {e}")
    valid_symbols = set(["BTCUSDT", "ETHUSDT"])

TREND_BUFFER = defaultdict(list)
MAX_SECONDS = 300 

KLINE_CACHE = {}
KLINE_LOCK = threading.Lock()

FUNDING_CACHE = {}
FUNDING_LOCK = threading.Lock()

# ==========================================
# 2. 数据拉取与缓存更新机制
# ==========================================
def fetch_klines_for_symbol(symbol):
    url = f"https://fapi.binance.com/fapi/v1/klines?symbol={symbol}&interval=5m&limit=288"
    try:
        res = requests.get(url, timeout=5).json()
        return symbol, [{"t": x[0], "c": float(x[4])} for x in res]
    except Exception:
        return symbol, []

def fetch_funding_for_symbol(symbol):
    url = f"https://fapi.binance.com/fapi/v1/fundingRate?symbol={symbol}&limit=24"
    try:
        res = requests.get(url, timeout=5).json()
        return symbol, [{"t": x["fundingTime"], "r": float(x["fundingRate"])} for x in res]
    except Exception:
        return symbol, []

def update_all_klines():
    print("开始更新 24h 5m K 线缓存...")
    new_cache = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=10) as executor:
        futures = {executor.submit(fetch_klines_for_symbol, sym): sym for sym in valid_symbols}
        for future in concurrent.futures.as_completed(futures):
            sym, klines = future.result()
            if klines:
                new_cache[sym] = klines
                
    with KLINE_LOCK:
        KLINE_CACHE.clear()
        KLINE_CACHE.update(new_cache)
    print(f"K线缓存更新完毕，共包含 {len(KLINE_CACHE)} 个合约。")

def update_all_fundings():
    print("开始更新 7 天资金费率缓存...")
    new_cache = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=10) as executor:
        futures = {executor.submit(fetch_funding_for_symbol, sym): sym for sym in valid_symbols}
        for future in concurrent.futures.as_completed(futures):
            sym, rates = future.result()
            if rates:
                new_cache[sym] = rates
                
    with FUNDING_LOCK:
        FUNDING_CACHE.clear()
        FUNDING_CACHE.update(new_cache)
    print(f"资金费率缓存更新完毕，共包含 {len(FUNDING_CACHE)} 个合约。")

def background_data_updater():
    counter = 0
    while True:
        time.sleep(300)
        counter += 1
        update_all_klines()
        if counter % 6 == 0:
            update_all_fundings()

# ==========================================
# 3. 核心函数：生成纯 SVG 图表与文字
# ==========================================
def generate_sparkline_svg(data):
    if len(data) < 2: return ""
    bids = [d['bid'] for d in data]
    asks = [d['ask'] for d in data]
    
    latest_bid = bids[-1]
    latest_ask = asks[-1]
    
    all_prices = bids + asks
    y_min, y_max = min(all_prices), max(all_prices)
    y_range = y_max - y_min if y_max != y_min else 1

    width, height, padding = 160, 40, 2
    chart_width = 90 # 画图区域宽度，右边留给文字
    x_step = (chart_width - 2 * padding) / (len(data) - 1)

    def build_points(prices):
        pts = []
        for i, p in enumerate(prices):
            x = padding + i * x_step
            y = height - padding - (p - y_min) / y_range * (height - 2 * padding)
            pts.append((x, y))
        return pts, " ".join([f"{x:.1f},{y:.1f}" for x, y in pts])

    bid_pts, bid_poly = build_points(bids)
    ask_pts, ask_poly = build_points(asks)
    
    bid_last_y = bid_pts[-1][1]
    ask_last_y = ask_pts[-1][1]
    
    # 调整文字 Y 坐标，+4 是为了让文字垂直居中于折线点
    bid_text_y = bid_last_y + 4
    ask_text_y = ask_last_y + 4
    
    # 【防重叠逻辑】如果 Bid 和 Ask 距离太近，强制上下错开
    if abs(bid_text_y - ask_text_y) < 14:
        if bid_last_y >= ask_last_y:
            bid_text_y = bid_last_y + 8
            ask_text_y = ask_last_y - 4
        else:
            bid_text_y = bid_last_y - 4
            ask_text_y = ask_last_y + 8
            
    # 限制文字不要超出 SVG 的上下边界
    bid_text_y = max(10, min(height - 2, bid_text_y))
    ask_text_y = max(10, min(height - 2, ask_text_y))
    
    svg_html = (
        f'<svg width="{width}" height="{height}" viewBox="0 0 {width} {height}" style="background: transparent;">'
        # Bid
        f'<polyline points="{bid_poly}" fill="none" stroke="#2EBD85" stroke-width="1.2" />'
        f'<text x="{chart_width + 2}" y="{bid_text_y:.1f}" fill="#2EBD85" font-size="10" font-family="monospace">{latest_bid:.4f}</text>'
        # Ask
        f'<polyline points="{ask_poly}" fill="none" stroke="#F6465D" stroke-width="1.2" />'
        f'<text x="{chart_width + 2}" y="{ask_text_y:.1f}" fill="#F6465D" font-size="10" font-family="monospace">{latest_ask:.4f}</text>'
        f'</svg>'
    )
    return svg_html

def generate_daily_area_svg(symbol, last_price):
    with KLINE_LOCK:
        klines = KLINE_CACHE.get(symbol, [])

    if len(klines) < 2: return ""

    closes = [k['c'] for k in klines]
    closes[-1] = last_price

    step = 4
    sampled_closes = closes[::step]
    if closes[-1] != sampled_closes[-1]:
        sampled_closes.append(closes[-1])

    y_min, y_max = min(sampled_closes), max(sampled_closes)
    y_range = y_max - y_min if y_max != y_min else 1

    width, height, padding = 160, 40, 2
    chart_width = 90
    x_step = (chart_width - 2 * padding) / (len(sampled_closes) - 1)

    pts = []
    for i, p in enumerate(sampled_closes):
        x = padding + i * x_step
        y = height - padding - (p - y_min) / y_range * (height - 2 * padding)
        pts.append((x, y))

    polyline_pts = " ".join([f"{x:.1f},{y:.1f}" for x, y in pts])
    polygon_pts = f"{padding},{height} " + polyline_pts + f" {chart_width-padding},{height}"
    
    last_y = pts[-1][1]
    text_y = max(10, min(height - 2, last_y + 4))
    
    open_price = closes[0]
    color = "#2EBD85" if last_price >= open_price else "#F6465D"
    
    svg_html = (
        f'<svg width="{width}" height="{height}" viewBox="0 0 {width} {height}" style="background: transparent;">'
        f'<polygon points="{polygon_pts}" fill="{color}" fill-opacity="0.2" />'
        f'<polyline points="{polyline_pts}" fill="none" stroke="{color}" stroke-width="1.2" />'
        f'<text x="{chart_width + 2}" y="{text_y:.1f}" fill="{color}" font-size="10" font-family="monospace">{last_price:.4f}</text>'
        f'</svg>'
    )
    return svg_html

def generate_funding_area_svg(symbol):
    with FUNDING_LOCK:
        data = FUNDING_CACHE.get(symbol, [])

    if len(data) < 2: return ""

    rates = [d['r'] for d in data]
    y_min = min(rates + [0]) 
    y_max = max(rates + [0])
    y_range = y_max - y_min if y_max != y_min else 1

    width, height, padding = 160, 40, 2
    chart_width = 90
    x_step = (chart_width - 2 * padding) / (len(rates) - 1)

    pts = []
    for i, r in enumerate(rates):
        x = padding + i * x_step
        y = height - padding - (r - y_min) / y_range * (height - 2 * padding)
        pts.append((x, y))

    polyline_pts = " ".join([f"{x:.1f},{y:.1f}" for x, y in pts])
    polygon_pts = f"{padding},{height} " + polyline_pts + f" {chart_width-padding},{height}"
    
    latest_rate = rates[-1]
    last_y = pts[-1][1]
    text_y = max(10, min(height - 2, last_y + 4))
    
    color = "#2EBD85" if latest_rate >= 0 else "#F6465D"
    zero_y = height - padding - (0 - y_min) / y_range * (height - 2 * padding)
    
    val_text = f"{latest_rate * 100:.4f}%"
    
    svg_html = (
        f'<svg width="{width}" height="{height}" viewBox="0 0 {width} {height}" style="background: transparent;">'
        f'<line x1="{padding}" y1="{zero_y:.1f}" x2="{chart_width-padding}" y2="{zero_y:.1f}" stroke="#5c6573" stroke-width="0.8" stroke-dasharray="2,2" />'
        f'<polygon points="{polygon_pts}" fill="{color}" fill-opacity="0.2" />'
        f'<polyline points="{polyline_pts}" fill="none" stroke="{color}" stroke-width="1.2" />'
        f'<text x="{chart_width + 2}" y="{text_y:.1f}" fill="{color}" font-size="10" font-family="monospace">{val_text}</text>'
        f'</svg>'
    )
    return svg_html

# ==========================================
# 4. 初始化 Dash 应用 & 注入样式
# ==========================================
app = dash.Dash(__name__)

app.index_string = '''
<!DOCTYPE html>
<html>
    <head>
        {%metas%}
        <title>Binance Monitor</title>
        {%favicon%}
        {%css%}
        <style>
            body, html { background-color: #0b0e14 !important; margin: 0; padding: 0; }
            .ag-theme-alpine-dark {
                --ag-background-color: #0b0e14;
                --ag-header-background-color: #1e2329;
                --ag-odd-row-background-color: #151a21;
                --ag-row-hover-color: #2b3139;
                --ag-border-color: #2b3139;
                --ag-header-foreground-color: #848e9c;
                --ag-foreground-color: #eaecef;
                font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif;
            }
            .ag-theme-alpine-dark .ag-cell-data-changed {
                background-color: rgba(255, 235, 59, 0.4) !important;
                animation: yellowFlash 3s ease-out forwards !important;
            }
            @keyframes yellowFlash {
                0% { background-color: rgba(255, 235, 59, 0.6); }
                100% { background-color: transparent; }
            }
            .ag-theme-alpine-dark .ag-row-selected::before { background-color: transparent !important; }
            .ag-theme-alpine-dark .ag-cell:focus { border: none !important; outline: none !important; }
        </style>
    </head>
    <body>
        {%app_entry%}
        <footer>
            {%config%}
            {%scripts%}
            {%renderer%}
        </footer>
    </body>
</html>
'''

app.layout = html.Div([
    html.H2("Binance USDT 永续合约", style={'textAlign': 'center', 'color': '#eaecef', 'fontFamily': 'sans-serif', 'margin': '10px'}),
    dcc.Interval(id='interval-component', interval=3000, n_intervals=0),
    
    dag.AgGrid(
        id='market-grid',
        columnDefs=[
            {"field": "Instrument", "headerName": "Instrument", "width": 130, "pinned": "left"},
            # 删除了 Description 列
            {"field": "Trend", "headerName": "Point Range (5m)", "width": 170, "cellRenderer": "markdown", "enableCellChangeFlash": False},
            {"field": "FundingTrend", "headerName": "Funding Rate (7d)", "width": 170, "cellRenderer": "markdown", "enableCellChangeFlash": False},
            {"field": "DailyTrend", "headerName": "Daily Trend (5m)", "width": 170, "cellRenderer": "markdown", "enableCellChangeFlash": False},
            
            {"field": "High", "headerName": "High", "type": "numericColumn", "valueFormatter": {"function": "d3.format('.4f')(params.value)"}, "enableCellChangeFlash": True},
            {"field": "Low", "headerName": "Low", "type": "numericColumn", "valueFormatter": {"function": "d3.format('.4f')(params.value)"}, "enableCellChangeFlash": True},
            # 删除了 Ask 和 Bid 列
            {"field": "Last", "headerName": "Last", "type": "numericColumn", "valueFormatter": {"function": "d3.format('.4f')(params.value)"}, "enableCellChangeFlash": True},
            {
                "field": "Net Chg", "headerName": "Net Chg", "type": "numericColumn",
                "valueFormatter": {"function": "d3.format('.4f')(params.value)"},
                "cellStyle": {"styleConditions": [{"condition": "params.value < 0", "style": {"color": "#F6465D"}}, {"condition": "params.value >= 0", "style": {"color": "#2EBD85"}}]},
                "enableCellChangeFlash": True
            },
            {
                "field": "% Chg", "headerName": "% Chg", "type": "numericColumn",
                "valueFormatter": {"function": "d3.format('.2f')(params.value) + '%'"},
                "cellStyle": {"styleConditions": [{"condition": "params.value < 0", "style": {"color": "#F6465D"}}, {"condition": "params.value >= 0", "style": {"color": "#2EBD85"}}]},
                "enableCellChangeFlash": True
            },
            {"field": "Total Volume", "headerName": "Total Volume", "type": "numericColumn", "valueFormatter": {"function": "d3.format(',.0f')(params.value)"}, "enableCellChangeFlash": True}
        ],
        rowData=[],
        defaultColDef={"sortable": True, "filter": True, "resizable": True},
        className="ag-theme-alpine-dark",
        style={"height": "85vh", "width": "100%"},
        dangerously_allow_code=True,
        dashGridOptions={
            "pagination": True, 
            "paginationPageSize": 50, 
            "getRowId": {"function": "params.data.Instrument"}, 
            "animateRows": False,
            "cellFlashDelay": 100,  
            "cellFadeDelay": 3000   
        }
    )
], style={"backgroundColor": "#0b0e14", "padding": "10px"})

# ==========================================
# 5. 每 3 秒刷新数据回调
# ==========================================
@app.callback(
    Output('market-grid', 'rowData'),
    Input('interval-component', 'n_intervals')
)
def update_grid(n):
    ticker_url = "https://fapi.binance.com/fapi/v1/ticker/24hr"
    book_url = "https://fapi.binance.com/fapi/v1/ticker/bookTicker"
    
    try:
        tickers = requests.get(ticker_url, timeout=5).json()
        books = requests.get(book_url, timeout=5).json()
    except Exception:
        return dash.no_update
    
    if not isinstance(tickers, list) or not isinstance(books, list):
        return dash.no_update

    book_map = {b['symbol']: b for b in books if b.get('symbol')}
    rows = []
    current_time = time.time()
    
    for t in tickers:
        sym = t['symbol']
        if sym not in valid_symbols:
            continue

        book = book_map.get(sym, {})
        ask_price = float(book.get('askPrice', t.get('lastPrice', 0)))
        bid_price = float(book.get('bidPrice', t.get('lastPrice', 0)))
        last_price = float(t['lastPrice'])
        
        if TREND_BUFFER[sym] and not isinstance(TREND_BUFFER[sym][0], dict):
            TREND_BUFFER[sym].clear()

        TREND_BUFFER[sym].append({"time": float(current_time), "bid": float(bid_price), "ask": float(ask_price)})
        TREND_BUFFER[sym] = [d for d in TREND_BUFFER[sym] if current_time - d["time"] <= MAX_SECONDS]
            
        row = {
            "Instrument": sym,
            # Description 不再需要传给前端
            "Trend": generate_sparkline_svg(TREND_BUFFER[sym]), 
            "FundingTrend": generate_funding_area_svg(sym), 
            "DailyTrend": generate_daily_area_svg(sym, last_price),
            "High": float(t['highPrice']),
            "Low": float(t['lowPrice']),
            # Ask/Bid 已在图表里，不再单独提供
            "Last": last_price,
            "Net Chg": float(t['priceChange']),
            "% Chg": float(t['priceChangePercent']),
            "Total Volume": float(t['quoteVolume'])
        }
        rows.append(row)
    
    return sorted(rows, key=lambda x: x['Instrument'])

# ==========================================
# 6. 启动
# ==========================================
if __name__ == '__main__':
    import webbrowser
    
    update_all_klines()
    update_all_fundings() 
    threading.Thread(target=background_data_updater, daemon=True).start()
    threading.Timer(1.5, lambda: webbrowser.open("http://127.0.0.1:8050/")).start()
    
    app.run(debug=True, port=8050)