import os
import sys
import json
import time
import datetime
import threading
from collections import deque

# 清理代理协议前缀，防止 websocket 报错
for env_k in ["HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"]:
    if env_k in os.environ:
        val = os.environ[env_k]
        if val.startswith("https://"):
            os.environ[env_k] = val.replace("https://", "http://")

import requests
import websocket
import pandas as pd
import plotly.graph_objects as go

import dash
from dash import dcc, html
from dash.dependencies import Input, Output

# ----------------- 全局配置 -----------------
SYMBOL = "SPCXUSDT"
PORT = 8055

def kill_process_on_port(port):
    """自动清理端口占用"""
    try:
        if sys.platform.startswith("win"):
            cmd = f'netstat -ano | findstr :{port}'
            lines = os.popen(cmd).read().strip().split("\n")
            pids = set()
            for line in lines:
                parts = line.split()
                if len(parts) >= 5 and f":{port}" in parts[1]:
                    pids.add(parts[4])
            for pid in pids:
                if pid and pid != "0":
                    os.system(f"taskkill /F /PID {pid} >nul 2>&1")
        else:
            os.system(f"lsof -ti:{port} | xargs kill -9 > /dev/null 2>&1")
        time.sleep(0.5)
    except Exception:
        pass

kill_process_on_port(PORT)

# ----------------- 数据存储 -----------------
kline_data = {}    # { timestamp_ms: {open, high, low, close, volume} }
depth_data = {"bids": [], "asks": []}
trades_data = deque(maxlen=60)
latest_trade_price = 0.0

data_lock = threading.Lock()

session = requests.Session()
session.headers.update({"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"})

# 运行状态与心跳标记
last_ws_msg_time = time.time()
active_ws_app = None
current_running_day = datetime.datetime.now().day

def get_today_bounds():
    """获取当天 00:00 与次日 00:00 的时间对象及毫秒戳"""
    now = datetime.datetime.now()
    today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    tomorrow_start = today_start + datetime.timedelta(days=1)
    today_start_ms = int(today_start.timestamp() * 1000)
    tomorrow_start_ms = int(tomorrow_start.timestamp() * 1000)
    return today_start, tomorrow_start, today_start_ms, tomorrow_start_ms

def preload_market_data():
    """启动前预加载当天 00:00 开始的所有 1m K线、盘口深度与成交"""
    global kline_data, depth_data, latest_trade_price, current_running_day
    print(f"[*] 正在校准预加载 {SYMBOL} 当日分时与盘口数据...")
    try:
        _, _, today_start_ms, _ = get_today_bounds()
        current_running_day = datetime.datetime.now().day

        # 1. 抓取当天 00:00 至今的 1m K线
        url = f"https://fapi.binance.com/fapi/v1/klines?symbol={SYMBOL}&interval=1m&startTime={today_start_ms}&limit=1440"
        res = session.get(url, timeout=5).json()
        with data_lock:
            kline_data.clear()
            if isinstance(res, list):
                for item in res:
                    t = int(item[0])
                    kline_data[t] = {
                        "open": float(item[1]),
                        "high": float(item[2]),
                        "low": float(item[3]),
                        "close": float(item[4]),
                        "volume": float(item[5]),
                    }
                    latest_trade_price = float(item[4])
        print(f"[✓] 成功预载今日 {len(kline_data)} 根 1m 分时K线")

        # 2. 抓取深度 20
        d_url = f"https://fapi.binance.com/fapi/v1/depth?symbol={SYMBOL}&limit=20"
        d_res = session.get(d_url, timeout=4).json()
        with data_lock:
            depth_data["bids"] = [[float(p), float(q)] for p, q in d_res.get("bids", [])]
            depth_data["asks"] = [[float(p), float(q)] for p, q in d_res.get("asks", [])]

        # 3. 抓取最新成交
        t_url = f"https://fapi.binance.com/fapi/v1/trades?symbol={SYMBOL}&limit=50"
        t_res = session.get(t_url, timeout=4).json()
        with data_lock:
            if isinstance(t_res, list):
                for t in t_res:
                    trades_data.append({
                        "price": float(t["price"]),
                        "qty": float(t["qty"]),
                        "time": int(t["time"]),
                        "is_buyer_maker": bool(t["isBuyerMaker"])
                    })
        print(f"[✓] 市场数据校准完成，当前现价: {latest_trade_price:,.2f}")
    except Exception as e:
        print(f"[!] 预加载数据提示: {e}")

preload_market_data()

# ----------------- 后台数据同步（双保险机制） -----------------
def active_sync_worker():
    """保活轮询：即使 WS 挂掉，也会每隔 1.5 秒兜底同步最新 K 线，保证时间轴持续推进"""
    global latest_trade_price, current_running_day
    poll_counter = 0

    while True:
        try:
            time.sleep(1.2)
            poll_counter += 1

            # 1. 跨日自动重新校准
            now_day = datetime.datetime.now().day
            if now_day != current_running_day:
                print(f"[*] 检测到系统跨日（北京时间 00:00），执行全天重载...")
                preload_market_data()
                continue

            # 2. 定期轮询深度与成交
            d_url = f"https://fapi.binance.com/fapi/v1/depth?symbol={SYMBOL}&limit=20"
            t_url = f"https://fapi.binance.com/fapi/v1/trades?symbol={SYMBOL}&limit=30"

            d_res = session.get(d_url, timeout=2).json()
            t_res = session.get(t_url, timeout=2).json()

            with data_lock:
                if "bids" in d_res and "asks" in d_res:
                    depth_data["bids"] = [[float(p), float(q)] for p, q in d_res["bids"]]
                    depth_data["asks"] = [[float(p), float(q)] for p, q in d_res["asks"]]

                if isinstance(t_res, list) and len(t_res) > 0:
                    for t in t_res:
                        item = {
                            "price": float(t["price"]),
                            "qty": float(t["qty"]),
                            "time": int(t["time"]),
                            "is_buyer_maker": bool(t["isBuyerMaker"])
                        }
                        if not trades_data or item["time"] > trades_data[-1]["time"]:
                            trades_data.append(item)
                    latest_trade_price = float(t_res[-1]["price"])

            # 3. 【核心防卡死修复】：每 3 次循环（约 3.6 秒）强制用 REST 同步最新的 1m K线
            if poll_counter % 3 == 0:
                k_url = f"https://fapi.binance.com/fapi/v1/klines?symbol={SYMBOL}&interval=1m&limit=5"
                k_res = session.get(k_url, timeout=2.5).json()
                if isinstance(k_res, list):
                    with data_lock:
                        for item in k_res:
                            t = int(item[0])
                            kline_data[t] = {
                                "open": float(item[1]),
                                "high": float(item[2]),
                                "low": float(item[3]),
                                "close": float(item[4]),
                                "volume": float(item[5]),
                            }

        except Exception as err:
            time.sleep(1.5)

threading.Thread(target=active_sync_worker, daemon=True).start()

def ws_stream_worker():
    """WebSocket 实时推流"""
    global active_ws_app, last_ws_msg_time
    stream_url = f"wss://fstream.binance.com/stream?streams={SYMBOL.lower()}@kline_1m/{SYMBOL.lower()}@depth20@100ms/{SYMBOL.lower()}@aggTrade"

    def on_message(ws, msg):
        global latest_trade_price, last_ws_msg_time
        last_ws_msg_time = time.time()  # 记录心跳时间戳
        try:
            payload = json.loads(msg)
            stream = payload.get("stream", "")
            data = payload.get("data", {})

            if "kline" in stream:
                k = data.get("k", {})
                t = int(k.get("t", 0))
                with data_lock:
                    kline_data[t] = {
                        "open": float(k.get("o", 0)),
                        "high": float(k.get("h", 0)),
                        "low": float(k.get("l", 0)),
                        "close": float(k.get("c", 0)),
                        "volume": float(k.get("v", 0)),
                    }
                    if len(kline_data) > 2200:
                        oldest = min(kline_data.keys())
                        del kline_data[oldest]

            elif "depth20" in stream:
                bids = [[float(p), float(q)] for p, q in data.get("b", [])]
                asks = [[float(p), float(q)] for p, q in data.get("a", [])]
                with data_lock:
                    depth_data["bids"] = bids
                    depth_data["asks"] = asks

            elif "aggTrade" in stream:
                p = float(data.get("p", 0))
                q = float(data.get("q", 0))
                t = int(data.get("T", 0))
                m = bool(data.get("m", False))
                with data_lock:
                    latest_trade_price = p
                    trades_data.append({
                        "price": p,
                        "qty": q,
                        "time": t,
                        "is_buyer_maker": m
                    })
        except Exception:
            pass

    def on_error(ws, err):
        pass

    def on_close(ws, c, m):
        pass

    while True:
        try:
            active_ws_app = websocket.WebSocketApp(
                stream_url,
                on_message=on_message,
                on_error=on_error,
                on_close=on_close
            )
            # 设置 ping 间隔，保活底层 socket
            active_ws_app.run_forever(ping_interval=15, ping_timeout=8)
        except Exception:
            pass
        time.sleep(2)

threading.Thread(target=ws_stream_worker, daemon=True).start()

# ----------------- 看门狗守护线程 -----------------
def ws_watchdog_worker():
    """监测心跳，一旦超过 12 秒无推流，强杀旧连接触发重连"""
    global active_ws_app, last_ws_msg_time
    while True:
        time.sleep(4)
        if active_ws_app and (time.time() - last_ws_msg_time > 12):
            print("[!] 警告: WebSocket 静默无数据超过 12 秒，看门狗正在重启连接...")
            try:
                active_ws_app.close()
            except Exception:
                pass
            last_ws_msg_time = time.time()  # 重置避免反复触发

threading.Thread(target=ws_watchdog_worker, daemon=True).start()

# ----------------- Dash Web 界面 -----------------
app = dash.Dash(__name__)
app.title = f"{SYMBOL} 永续合约高频分时监控"

app.index_string = '''
<!DOCTYPE html>
<html>
    <head>
        {%metas%}
        <title>{%title%}</title>
        {%favicon%}
        {%css%}
        <style>
            html, body {
                margin: 0 !important;
                padding: 0 !important;
                width: 100vw !important;
                height: 100vh !important;
                overflow: hidden !important;
                background-color: #131722 !important;
            }
            * {
                box-sizing: border-box !important;
            }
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
    html.Div([
        # 左侧：分时图
        html.Div([
            dcc.Graph(
                id='market-minute-chart',
                config={'displayModeBar': False, 'responsive': True},
                style={'width': '100%', 'height': '100%'}
            )
        ], style={
            'width': '100%',
            'height': '100%',
            'minWidth': '0',
            'overflow': 'hidden',
            'backgroundColor': '#131722',
            'borderRight': '1px solid #2b313a'
        }),

        # 右侧：盘口与成交
        html.Div([
            html.Div(id='orderbook-container', style={
                'width': '100%',
                'height': '56%',
                'overflow': 'hidden',
                'backgroundColor': '#131722',
                'borderBottom': '1px solid #2b313a',
                'display': 'flex',
                'flexDirection': 'column'
            }),
            html.Div(id='trades-container', style={
                'width': '100%',
                'height': '44%',
                'overflow': 'hidden',
                'backgroundColor': '#131722',
                'display': 'flex',
                'flexDirection': 'column'
            })
        ], style={
            'width': '315px',
            'height': '100%',
            'overflow': 'hidden',
            'backgroundColor': '#131722'
        })
    ], style={
        'display': 'grid',
        'gridTemplateColumns': 'minmax(0, 1fr) 315px',
        'width': '100vw',
        'height': '100vh',
        'overflow': 'hidden',
        'backgroundColor': '#131722'
    }),

    dcc.Interval(id='ui-interval', interval=1000, n_intervals=0, max_intervals=-1)
], style={'width': '100vw', 'height': '100vh', 'overflow': 'hidden', 'backgroundColor': '#131722'})


@app.callback(
    [
        Output('market-minute-chart', 'figure'),
        Output('orderbook-container', 'children'),
        Output('trades-container', 'children')
    ],
    [Input('ui-interval', 'n_intervals')]
)
def update_dashboard(_):
    try:
        with data_lock:
            klines_copy = dict(kline_data)
            bids_copy = list(depth_data["bids"][:11])
            asks_copy = list(depth_data["asks"][:11])
            trades_copy = list(trades_data)
            curr_p = latest_trade_price

        # ---------------- 1. 构建左侧分时图 ----------------
        fig = go.Figure()

        today_00, tomorrow_00, today_00_ms, tomorrow_00_ms = get_today_bounds()
        today_times = [t for t in sorted(klines_copy.keys()) if t >= today_00_ms]

        if len(today_times) >= 1:
            df = pd.DataFrame([
                {
                    "datetime": datetime.datetime.fromtimestamp(t / 1000.0),
                    "open": klines_copy[t]["open"],
                    "high": klines_copy[t]["high"],
                    "low": klines_copy[t]["low"],
                    "close": klines_copy[t]["close"],
                    "volume": klines_copy[t]["volume"]
                }
                for t in today_times
            ])

            # 当日加权均价线 (VWAP)
            df["pv"] = df["close"] * df["volume"]
            cum_vol = df["volume"].cumsum()
            df["vwap"] = df["pv"].cumsum() / cum_vol.replace(0, 1)
            df.loc[cum_vol == 0, "vwap"] = df["close"]

            first_p = df["open"].iloc[0]   # 当天开盘价
            last_p = df["close"].iloc[-1]
            last_vwap = df["vwap"].iloc[-1]
            chg_amt = last_p - first_p
            chg_pct = (chg_amt / first_p) * 100 if first_p != 0 else 0.0

            is_up = chg_amt >= 0
            line_color = "#0ecb81" if is_up else "#f6465d"
            fill_color = "rgba(14, 203, 129, 0.12)" if is_up else "rgba(246, 70, 93, 0.12)"

            # 1. 开盘价横线
            fig.add_trace(go.Scatter(
                x=[today_00, tomorrow_00],
                y=[first_p, first_p],
                mode='lines',
                line=dict(color='#848e9c', width=2.0, dash='dash'),
                name='开盘价',
                hoverinfo='skip',
                yaxis='y1'
            ))

            # 2. 价格折线
            fig.add_trace(go.Scatter(
                x=df["datetime"],
                y=df["close"],
                mode='lines',
                line=dict(color=line_color, width=1.8),
                fill='tozeroy',
                fillcolor=fill_color,
                name='现价',
                hoverinfo='x+y',
                yaxis='y1'
            ))

            # 3. 均价线
            fig.add_trace(go.Scatter(
                x=df["datetime"],
                y=df["vwap"],
                mode='lines',
                line=dict(color='#f0b90b', width=1.2, dash='dot'),
                name='均价',
                hoverinfo='x+y',
                yaxis='y1'
            ))

            # 4. 成交量底图
            vol_colors = [
                "rgba(14, 203, 129, 0.35)" if df["close"].iloc[i] >= df["open"].iloc[i] else "rgba(246, 70, 93, 0.35)"
                for i in range(len(df))
            ]
            fig.add_trace(go.Bar(
                x=df["datetime"],
                y=df["volume"],
                marker=dict(color=vol_colors, line=dict(width=0)),
                name='成交量',
                hoverinfo='x+y',
                yaxis='y2'
            ))

            # 5. 开盘价左侧标注
            fig.add_annotation(
                xref="paper", yref="y1",
                x=0.003, y=first_p,
                text=f"<b>开盘 {first_p:,.1f}</b>",
                showarrow=False,
                xanchor="left",
                align="left",
                bgcolor="#1f2430",
                bordercolor="#848e9c",
                borderpad=2,
                font=dict(color="#cdd5df", size=9, family="Roboto Mono, Consolas, monospace")
            )

            # 6. 最新价右侧标注
            chg_sign = "+" if chg_pct >= 0 else ""
            chg_text = f"<b>{last_p:,.1f} ({chg_sign}{chg_pct:.2f}%)</b>"

            fig.add_annotation(
                xref="paper", yref="y1",
                x=1.008, y=last_p,
                text=chg_text,
                showarrow=False,
                xanchor="left",
                align="left",
                bgcolor=line_color,
                bordercolor=line_color,
                borderpad=4,
                font=dict(color="#ffffff", size=10, family="Roboto Mono, Consolas, monospace")
            )

            # 垂直 100% 撑满上下极值计算
            p_min = min(df["close"].min(), df["vwap"].min(), first_p)
            p_max = max(df["close"].max(), df["vwap"].max(), first_p)
            if p_min == p_max:
                p_min -= 1.0
                p_max += 1.0

            max_vol = df["volume"].max() if not df.empty and df["volume"].max() > 0 else 1.0

            tick_times = [today_00 + datetime.timedelta(hours=h) for h in range(0, 25, 3)]
            tick_texts = [t.strftime("%H:%M") for t in tick_times]

            fig.update_layout(
                uirevision='market-chart-today',
                template='plotly_dark',
                paper_bgcolor='#131722',
                plot_bgcolor='#131722',
                margin=dict(l=10, r=85, t=32, b=24),
                showlegend=False,
                bargap=0.0,
                xaxis=dict(
                    range=[today_00, tomorrow_00],
                    tickvals=tick_times,
                    ticktext=tick_texts,
                    showgrid=True,
                    gridcolor='#1e222d',
                    zeroline=False,
                    tickfont=dict(color='#848e9c', size=10, family="Roboto Mono"),
                    type='date'
                ),
                yaxis=dict(
                    side='right',
                    showgrid=True,
                    gridcolor='#1e222d',
                    zeroline=False,
                    tickfont=dict(color='#848e9c', size=10, family="Roboto Mono"),
                    tickformat=",.1f",
                    range=[p_min, p_max],
                    domain=[0.0, 1.0]
                ),
                yaxis2=dict(
                    overlaying='y',
                    showgrid=False,
                    zeroline=False,
                    showticklabels=False,
                    range=[0, max_vol * 5.0]
                ),
                title=dict(
                    text=(
                        f"<b>{SYMBOL} 当日分时</b> "
                        f"<span style='font-size:12px;color:#848e9c;margin-left:8px;'>开盘: {first_p:,.2f}</span> "
                        f"<span style='font-size:12px;color:#ffffff;margin-left:8px;'>现价: {last_p:,.2f}</span> "
                        f"<span style='font-size:12px;color:#f0b90b;margin-left:8px;'>均价: {last_vwap:,.2f}</span> "
                        f"<span style='font-size:12px;color:#848e9c;margin-left:8px;'>涨跌: {chg_sign}{chg_pct:.2f}%</span>"
                    ),
                    x=0.015, y=0.98,
                    font=dict(size=14, color="#e1e3e6", family="Roboto Mono, Arial")
                )
            )
        else:
            fig.update_layout(
                template='plotly_dark',
                paper_bgcolor='#131722',
                plot_bgcolor='#131722',
                annotations=[dict(text="正在校准数据...", x=0.5, y=0.5, showarrow=False, font=dict(size=14, color="#848e9c"))]
            )

        # ---------------- 2. 构建右上角盘口 ----------------
        asks_rows = []
        cum_ask = 0.0
        for p, q in asks_copy:
            cum_ask += q
            asks_rows.append((p, q, cum_ask))

        bids_rows = []
        cum_bid = 0.0
        for p, q in bids_copy:
            cum_bid += q
            bids_rows.append((p, q, cum_bid))

        max_depth = max(cum_ask, cum_bid, 0.001)

        best_ask = asks_copy[0][0] if asks_copy else curr_p
        best_bid = bids_copy[0][0] if bids_copy else curr_p
        spread = max(0.0, best_ask - best_bid)
        spread_pct = (spread / best_ask * 100) if best_ask > 0 else 0.0

        asks_elements = []
        for p, q, c in reversed(asks_rows):
            pct = min(100.0, (c / max_depth) * 100.0)
            asks_elements.append(html.Div([
                html.Div(f"{p:,.2f}", style={'width': '36%', 'textAlign': 'left', 'color': '#f6465d', 'paddingLeft': '8px', 'zIndex': '1'}),
                html.Div(f"{q:.2f}", style={'width': '28%', 'textAlign': 'right', 'color': '#cdd5df', 'paddingRight': '8px', 'zIndex': '1'}),
                html.Div(f"{c:,.2f}", style={'width': '36%', 'textAlign': 'right', 'color': '#ffffff', 'fontWeight': 'bold', 'paddingRight': '14px', 'zIndex': '1'}),
                html.Div(style={
                    'position': 'absolute', 'left': '0', 'top': '0', 'bottom': '1px',
                    'width': f'{pct}%', 'backgroundColor': 'rgba(246, 70, 93, 0.28)', 'zIndex': '0'
                })
            ], style={
                'display': 'flex', 'position': 'relative', 'height': '20px', 'lineHeight': '19px',
                'fontSize': '11px', 'fontFamily': 'Roboto Mono, Consolas, monospace', 'whiteSpace': 'nowrap',
                'borderBottom': '1px solid #080a0f'
            }))

        bids_elements = []
        for p, q, c in bids_rows:
            pct = min(100.0, (c / max_depth) * 100.0)
            bids_elements.append(html.Div([
                html.Div(f"{p:,.2f}", style={'width': '36%', 'textAlign': 'left', 'color': '#0ecb81', 'paddingLeft': '8px', 'zIndex': '1'}),
                html.Div(f"{q:.2f}", style={'width': '28%', 'textAlign': 'right', 'color': '#cdd5df', 'paddingRight': '8px', 'zIndex': '1'}),
                html.Div(f"{c:,.2f}", style={'width': '36%', 'textAlign': 'right', 'color': '#ffffff', 'fontWeight': 'bold', 'paddingRight': '14px', 'zIndex': '1'}),
                html.Div(style={
                    'position': 'absolute', 'left': '0', 'top': '0', 'bottom': '1px',
                    'width': f'{pct}%', 'backgroundColor': 'rgba(14, 203, 129, 0.22)', 'zIndex': '0'
                })
            ], style={
                'display': 'flex', 'position': 'relative', 'height': '20px', 'lineHeight': '19px',
                'fontSize': '11px', 'fontFamily': 'Roboto Mono, Consolas, monospace', 'whiteSpace': 'nowrap',
                'borderBottom': '1px solid #080a0f'
            }))

        orderbook_children = [
            html.Div([
                html.Div("价格", style={'width': '36%', 'textAlign': 'left', 'paddingLeft': '8px'}),
                html.Div("数量", style={'width': '28%', 'textAlign': 'right', 'paddingRight': '8px'}),
                html.Div("总额", style={'width': '36%', 'textAlign': 'right', 'paddingRight': '14px'})
            ], style={
                'display': 'flex', 'height': '24px', 'lineHeight': '24px',
                'fontSize': '11px', 'color': '#848e9c', 'borderBottom': '1px solid #1e222d',
                'fontFamily': 'Roboto Mono, Consolas, monospace', 'fontWeight': 'bold'
            }),
            html.Div(asks_elements, style={'flex': '1', 'overflow': 'hidden', 'display': 'flex', 'flexDirection': 'column', 'justifyContent': 'flex-end'}),
            html.Div(
                f"价差: {spread:,.2f} ({spread_pct:.4f}%)",
                style={
                    'display': 'flex', 'justifyContent': 'center', 'alignItems': 'center',
                    'height': '24px', 'backgroundColor': '#181c26',
                    'borderTop': '1px solid #2b313a', 'borderBottom': '1px solid #2b313a',
                    'fontSize': '11px', 'color': '#848e9c',
                    'fontFamily': 'Roboto Mono, Consolas, monospace', 'letterSpacing': '0.3px'
                }
            ),
            html.Div(bids_elements, style={'flex': '1', 'overflow': 'hidden', 'display': 'flex', 'flexDirection': 'column'})
        ]

        # ---------------- 3. 构建右侧成交列表 ----------------
        trades_rows = []
        for tr in reversed(trades_copy):
            dt_str = datetime.datetime.fromtimestamp(tr["time"] / 1000.0).strftime('%H:%M:%S')
            is_buy = not tr["is_buyer_maker"]
            color = "#0ecb81" if is_buy else "#f6465d"

            trades_rows.append(html.Div([
                html.Div(f"{tr['price']:,.2f}", style={'width': '36%', 'textAlign': 'left', 'color': color, 'paddingLeft': '8px'}),
                html.Div(f"{tr['qty']:.3f}", style={'width': '28%', 'textAlign': 'right', 'color': '#cdd5df', 'paddingRight': '8px'}),
                html.Div(dt_str, style={'width': '36%', 'textAlign': 'right', 'color': '#848e9c', 'paddingRight': '14px'})
            ], style={
                'display': 'flex', 'height': '18px', 'lineHeight': '18px',
                'fontSize': '11px', 'fontFamily': 'Roboto Mono, Consolas, monospace', 'whiteSpace': 'nowrap',
                'borderBottom': '1px solid #0e121a'
            }))

        trades_children = [
            html.Div([
                html.Div("成交价", style={'width': '36%', 'textAlign': 'left', 'paddingLeft': '8px'}),
                html.Div("成交量", style={'width': '28%', 'textAlign': 'right', 'paddingRight': '8px'}),
                html.Div("时间", style={'width': '36%', 'textAlign': 'right', 'paddingRight': '14px'})
            ], style={
                'display': 'flex', 'height': '24px', 'lineHeight': '24px',
                'fontSize': '11px', 'color': '#848e9c', 'borderBottom': '1px solid #1e222d',
                'fontFamily': 'Roboto Mono, Consolas, monospace', 'fontWeight': 'bold'
            }),
            html.Div(trades_rows, style={
                'flex': '1', 'overflowY': 'hidden', 'display': 'flex', 'flexDirection': 'column'
            })
        ]

        return fig, orderbook_children, trades_children

    except Exception as e:
        # 兜底捕获异常，防止 Dash 前端由于局部错误整个断联
        return dash.no_update, dash.no_update, dash.no_update


# ----------------- 主程序启动 -----------------
if __name__ == '__main__':
    print("=" * 65)
    print(f"  {SYMBOL} 分时监控系统已启动 (双通道保活 + 看门狗自动重连)")
    print(f"  请在浏览器访问: http://127.0.0.1:{PORT}")
    print("=" * 65)
    app.run(host='0.0.0.0', port=PORT, debug=False)