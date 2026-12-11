import dash
from dash import dcc, html, Input, Output
import dash_ag_grid as dag
import requests
from collections import defaultdict
import time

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
MAX_SECONDS = 60

# ==========================================
# 2. 核心函数：用 Python 生成微型 SVG 图表
# ==========================================
def generate_sparkline_svg(data):
    """根据传入的字典列表，生成包含 Bid 和 Ask 两条线的 SVG 字符串"""
    if len(data) < 2:
        return ""

    bids = [d['bid'] for d in data]
    asks = [d['ask'] for d in data]
    
    all_prices = bids + asks
    y_min = min(all_prices)
    y_max = max(all_prices)
    y_range = y_max - y_min if y_max != y_min else 1

    width = 150
    height = 40
    padding = 2
    n_points = len(data)
    x_step = (width - 2 * padding) / (n_points - 1)

    def build_points(prices):
        pts = []
        for i, p in enumerate(prices):
            x = padding + i * x_step
            y = height - padding - (p - y_min) / y_range * (height - 2 * padding)
            pts.append(f"{x:.1f},{y:.1f}")
        return " ".join(pts)

    bid_points = build_points(bids)
    ask_points = build_points(asks)

    # 必须是一行连续的字符串，避免 Markdown 解析换行符出错
    svg_html = (
        f'<svg width="{width}" height="{height}" viewBox="0 0 {width} {height}" style="background: transparent;">'
        f'<polyline points="{bid_points}" fill="none" stroke="#2EBD85" stroke-width="1.2" />'
        f'<polyline points="{ask_points}" fill="none" stroke="#F6465D" stroke-width="1.2" />'
        f'</svg>'
    )
    return svg_html

# ==========================================
# 3. 初始化 Dash 应用
# ==========================================
app = dash.Dash(__name__)

app.layout = html.Div([
    html.H2("Binance USDT 永续合约 - 盘口趋势", style={'textAlign': 'center', 'color': 'white', 'fontFamily': 'sans-serif', 'margin': '10px'}),
    dcc.Interval(id='interval-component', interval=3000, n_intervals=0),
    
    dag.AgGrid(
        id='market-grid',
        columnDefs=[
            {"field": "Instrument", "headerName": "Instrument", "width": 130, "pinned": "left"},
            {"field": "Description", "headerName": "Description", "width": 100},
            {
                "field": "Trend", 
                "headerName": "Bid/Ask Trend (1m)", 
                "width": 160,
                # 【关键配置 1】使用原生的 markdown 渲染器
                "cellRenderer": "markdown" 
            },
            {"field": "High", "headerName": "High", "type": "numericColumn", "valueFormatter": {"function": "d3.format('.4f')(params.value)"}},
            {"field": "Low", "headerName": "Low", "type": "numericColumn", "valueFormatter": {"function": "d3.format('.4f')(params.value)"}},
            {"field": "Ask", "headerName": "Ask", "type": "numericColumn", "valueFormatter": {"function": "d3.format('.4f')(params.value)"}},
            {"field": "Bid", "headerName": "Bid", "type": "numericColumn", "valueFormatter": {"function": "d3.format('.4f')(params.value)"}},
            {"field": "Last", "headerName": "Last", "type": "numericColumn", "valueFormatter": {"function": "d3.format('.4f')(params.value)"}},
            {
                "field": "Net Chg", "headerName": "Net Chg", "type": "numericColumn",
                "valueFormatter": {"function": "d3.format('.4f')(params.value)"},
                "cellStyle": {"styleConditions": [
                    {"condition": "params.value < 0", "style": {"color": "#F6465D"}},
                    {"condition": "params.value >= 0", "style": {"color": "#2EBD85"}}
                ]}
            },
            {
                "field": "% Chg", "headerName": "% Chg", "type": "numericColumn",
                "valueFormatter": {"function": "d3.format('.2f')(params.value) + '%'"},
                "cellStyle": {"styleConditions": [
                    {"condition": "params.value < 0", "style": {"color": "#F6465D"}},
                    {"condition": "params.value >= 0", "style": {"color": "#2EBD85"}}
                ]}
            },
            {"field": "Total Volume", "headerName": "Total Volume", "type": "numericColumn", "valueFormatter": {"function": "d3.format(',.0f')(params.value)"}}
        ],
        rowData=[],
        defaultColDef={"sortable": True, "filter": True, "resizable": True},
        className="ag-theme-alpine-dark",
        style={"height": "85vh", "width": "100%"},
        # 【关键配置 2】允许渲染原始 HTML/SVG 代码
        dangerously_allow_code=True,
        dashGridOptions={
            "pagination": True,
            "paginationPageSize": 50,
            "getRowId": {"function": "params.data.Instrument"},
            "animateRows": False 
        }
    )
], style={"backgroundColor": "#1e1e1e", "padding": "10px"})

# ==========================================
# 4. 每 3 秒刷新数据回调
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
    except Exception as e:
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
        price_change_pct = float(t['priceChangePercent'])
        
        if TREND_BUFFER[sym] and not isinstance(TREND_BUFFER[sym][0], dict):
            TREND_BUFFER[sym].clear()

        TREND_BUFFER[sym].append({
            "time": float(current_time),
            "bid": float(bid_price),
            "ask": float(ask_price)
        })
        
        TREND_BUFFER[sym] = [d for d in TREND_BUFFER[sym] if current_time - d["time"] <= MAX_SECONDS]
            
        row = {
            "Instrument": sym,
            "Description": "USDT",
            "Trend": generate_sparkline_svg(TREND_BUFFER[sym]), 
            "High": float(t['highPrice']),
            "Low": float(t['lowPrice']),
            "Ask": ask_price,
            "Bid": bid_price,
            "Last": last_price,
            "Net Chg": float(t['priceChange']),
            "% Chg": price_change_pct,
            "Total Volume": float(t['quoteVolume'])
        }
        rows.append(row)
    
    rows = sorted(rows, key=lambda x: x['Instrument'])
    return rows

if __name__ == '__main__':
    app.run(debug=True,port=8050)