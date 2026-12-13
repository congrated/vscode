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

def background_kline_updater():
    while True:
        time.sleep(300) 
        update_all_klines()

# ==========================================
# 3. 核心函数：生成微型 SVG 图表
# ==========================================
def generate_sparkline_svg(data):
    if len(data) < 2:
        return ""
    bids = [d['bid'] for d in data]
    asks = [d['ask'] for d in data]
    all_prices = bids + asks
    y_min, y_max = min(all_prices), max(all_prices)
    y_range = y_max - y_min if y_max != y_min else 1

    width, height, padding = 150, 40, 2
    x_step = (width - 2 * padding) / (len(data) - 1)

    def build_points(prices):
        return " ".join([f"{padding + i * x_step:.1f},{height - padding - (p - y_min) / y_range * (height - 2 * padding):.1f}" for i, p in enumerate(prices)])

    svg_html = (
        f'<svg width="{width}" height="{height}" viewBox="0 0 {width} {height}" style="background: transparent;">'
        f'<polyline points="{build_points(bids)}" fill="none" stroke="#2EBD85" stroke-width="1.2" />'
        f'<polyline points="{build_points(asks)}" fill="none" stroke="#F6465D" stroke-width="1.2" />'
        f'</svg>'
    )
    return svg_html

def generate_daily_area_svg(symbol, last_price):
    with KLINE_LOCK:
        klines = KLINE_CACHE.get(symbol, [])

    if len(klines) < 2:
        return ""

    closes = [k['c'] for k in klines]
    closes[-1] = last_price

    step = 4
    sampled_closes = closes[::step]
    if closes[-1] != sampled_closes[-1]:
        sampled_closes.append(closes[-1])

    y_min, y_max = min(sampled_closes), max(sampled_closes)
    y_range = y_max - y_min if y_max != y_min else 1

    width, height, padding = 150, 40, 2
    x_step = (width - 2 * padding) / (len(sampled_closes) - 1)

    pts = []
    for i, p in enumerate(sampled_closes):
        x = padding + i * x_step
        y = height - padding - (p - y_min) / y_range * (height - 2 * padding)
        pts.append((x, y))

    polyline_pts = " ".join([f"{x:.1f},{y:.1f}" for x, y in pts])
    polygon_pts = f"{padding},{height} " + polyline_pts + f" {width-padding},{height}"
    
    open_price = closes[0]
    color = "#2EBD85" if last_price >= open_price else "#F6465D"
    
    svg_html = (
        f'<svg width="{width}" height="{height}" viewBox="0 0 {width} {height}" style="background: transparent;">'
        f'<polygon points="{polygon_pts}" fill="{color}" fill-opacity="0.2" />'
        f'<polyline points="{polyline_pts}" fill="none" stroke="{color}" stroke-width="1.2" />'
        f'</svg>'
    )
    return svg_html

# ==========================================
# 4. 初始化 Dash 应用 & 注入自定义样式
# ==========================================
app = dash.Dash(__name__)

# 自定义 HTML 模板，注入全局暗黑 CSS 和闪烁动画
app.index_string = '''
<!DOCTYPE html>
<html>
    <head>
        {%metas%}
        <title>Binance Monitor</title>
        {%favicon%}
        {%css%}
        <style>
            /* 彻底暗黑主题微调 */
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
            
            /* 单元格闪烁效果：淡黄底色 3 秒内渐隐 */
            .ag-theme-alpine-dark .ag-cell-data-changed {
                background-color: rgba(255, 235, 59, 0.4) !important; /* 淡黄色 */
                animation: yellowFlash 3s ease-out forwards !important;
            }
            @keyframes yellowFlash {
                0% { background-color: rgba(255, 235, 59, 0.6); }
                100% { background-color: transparent; }
            }
            
            /* 移除选中的默认蓝色外框 */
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
            {"field": "Description", "headerName": "Description", "width": 100, "enableCellChangeFlash": False},
            {"field": "Trend", "headerName": "Point Range (5m)", "width": 160, "cellRenderer": "markdown", "enableCellChangeFlash": False},
            {"field": "DailyTrend", "headerName": "Daily Trend (5m)", "width": 160, "cellRenderer": "markdown", "enableCellChangeFlash": False},
            # 数值列开启闪烁
            {"field": "High", "headerName": "High", "type": "numericColumn", "valueFormatter": {"function": "d3.format('.4f')(params.value)"}, "enableCellChangeFlash": True},
            {"field": "Low", "headerName": "Low", "type": "numericColumn", "valueFormatter": {"function": "d3.format('.4f')(params.value)"}, "enableCellChangeFlash": True},
            {"field": "Ask", "headerName": "Ask", "type": "numericColumn", "valueFormatter": {"function": "d3.format('.4f')(params.value)"}, "enableCellChangeFlash": True},
            {"field": "Bid", "headerName": "Bid", "type": "numericColumn", "valueFormatter": {"function": "d3.format('.4f')(params.value)"}, "enableCellChangeFlash": True},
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
            # 配置闪烁延迟和持续时间 (毫秒)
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
            "Description": "USDT",
            "Trend": generate_sparkline_svg(TREND_BUFFER[sym]), 
            "DailyTrend": generate_daily_area_svg(sym, last_price),
            "High": float(t['highPrice']),
            "Low": float(t['lowPrice']),
            "Ask": ask_price,
            "Bid": bid_price,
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
    threading.Thread(target=background_kline_updater, daemon=True).start()
    threading.Timer(1.5, lambda: webbrowser.open("http://127.0.0.1:8050/")).start()
    
    app.run(debug=True, port=8050)