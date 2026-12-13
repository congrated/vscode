import dash
from dash import dcc, html, Input, Output, State
import plotly.graph_objects as go
from plotly.subplots import make_subplots
import pandas as pd
import numpy as np
import requests
import datetime
import pytz
import time

CHINA_TZ = pytz.timezone('Asia/Shanghai')
BINANCE_URL = "https://fapi.binance.com/fapi/v1/klines"
SYMBOL = "BTCUSDT"

DEFAULT_BARS = 120

# 全局状态变量
CURRENT_SPAN = [pd.Timedelta(minutes=DEFAULT_BARS)]  # 当前视窗的时间跨度
UIREVISION = [0]                                     # 核心：控制前端是否刷新图表

print("正在拉取初始历史数据...")
start_ts = int((datetime.datetime.now(CHINA_TZ) - datetime.timedelta(days=3)).timestamp() * 1000)
all_dfs = []

while True:
    params = {"symbol": SYMBOL, "interval": "1m", "startTime": start_ts, "limit": 1000}
    try:
        res = requests.get(BINANCE_URL, params=params, timeout=10).json()
    except Exception:
        break
    if not isinstance(res, list) or len(res) == 0:
        break
        
    df_page = pd.DataFrame(res, columns=[
        'open_time', 'open', 'high', 'low', 'close', 'volume',
        'close_time', 'quote_volume', 'trades', 'taker_buy_base', 'taker_buy_quote', 'ignore'
    ])
    all_dfs.append(df_page)
    if len(res) < 1000:
        break
    start_ts = int(df_page['open_time'].iloc[-1]) + 60000
    time.sleep(0.1)

global_df = pd.concat(all_dfs).reset_index(drop=True)
global_df['open_time'] = pd.to_datetime(global_df['open_time'], unit='ms', utc=True).dt.tz_convert(CHINA_TZ)
for col in ['open', 'high', 'low', 'close', 'volume']:
    global_df[col] = global_df[col].astype(float)
global_df.set_index('open_time', inplace=True)
global_df = global_df.sort_index()

app = dash.Dash(__name__)

app.layout = html.Div([
    html.H2(f"{SYMBOL} 实时 K线", style={'textAlign': 'center'}),
    dcc.Interval(id='interval-component', interval=3000, n_intervals=0),
    dcc.Graph(id='live-candle-chart', style={'height': '90vh'})
])

@app.callback(
    Output('live-candle-chart', 'figure'),
    [Input('interval-component', 'n_intervals')],
    [State('live-candle-chart', 'relayoutData')]
)
def update_chart(n, relayoutData):
    global global_df, CURRENT_SPAN, UIREVISION
    
    # 1. 更新最新数据
    params = {"symbol": SYMBOL, "interval": "1m", "limit": 3}
    try:
        new_data = requests.get(BINANCE_URL, params=params, timeout=5).json()
        if isinstance(new_data, list) and len(new_data) > 0:
            df_new = pd.DataFrame(new_data, columns=[
                'open_time', 'open', 'high', 'low', 'close', 'volume',
                'close_time', 'quote_volume', 'trades', 'taker_buy_base', 'taker_buy_quote', 'ignore'
            ])
            df_new['open_time'] = pd.to_datetime(df_new['open_time'], unit='ms', utc=True).dt.tz_convert(CHINA_TZ)
            for col in ['open', 'high', 'low', 'close', 'volume']:
                df_new[col] = df_new[col].astype(float)
            df_new.set_index('open_time', inplace=True)

            global_df = pd.concat([global_df, df_new])
            global_df = global_df[~global_df.index.duplicated(keep='last')].sort_index()
            if len(global_df) > 5000:
                global_df = global_df.tail(5000)
    except Exception:
        pass

    max_data_time = global_df.index[-1] + pd.Timedelta(minutes=1)
    x_start, x_end = None, None
    force_update = False # 是否需要强制前端重绘位置

    # ==========================================
    # 2. 解析用户操作
    # ==========================================
    user_start, user_end = None, None
    
    if relayoutData:
        if relayoutData.get('xaxis.autorange') == True:
            # 双击复位：重置跨度，并强制前端刷新
            CURRENT_SPAN[0] = pd.Timedelta(minutes=DEFAULT_BARS)
            force_update = True
        elif 'xaxis.range[0]' in relayoutData:
            t0, t1 = relayoutData['xaxis.range[0]'], relayoutData['xaxis.range[1]']
            dt0, dt1 = pd.to_datetime(t0), pd.to_datetime(t1)
            user_start = dt0.tz_localize(CHINA_TZ) if dt0.tz is None else dt0.tz_convert(CHINA_TZ)
            user_end = dt1.tz_localize(CHINA_TZ) if dt1.tz is None else dt1.tz_convert(CHINA_TZ)
        elif 'xaxis.range' in relayoutData:
            t0, t1 = relayoutData['xaxis.range'][0], relayoutData['xaxis.range'][1]
            dt0, dt1 = pd.to_datetime(t0), pd.to_datetime(t1)
            user_start = dt0.tz_localize(CHINA_TZ) if dt0.tz is None else dt0.tz_convert(CHINA_TZ)
            user_end = dt1.tz_localize(CHINA_TZ) if dt1.tz is None else dt1.tz_convert(CHINA_TZ)

    # 3. 计算视图范围
    if user_start is not None and user_end is not None:
        user_span = user_end - user_start
        
        # 跨度改变（超过 2 秒容差），判定为缩放
        if abs((user_span - CURRENT_SPAN[0]).total_seconds()) > 2:
            CURRENT_SPAN[0] = user_span
            # 缩放后，强制吸附到最右侧，并让前端重绘
            x_end = max_data_time
            x_start = x_end - user_span
            force_update = True
        else:
            # 跨度没变，判定为平移
            # 如果右边界距离最新时间很近（20% 视窗内），判定为看盘，自动左移
            if abs((max_data_time - user_end).total_seconds()) < (user_span.total_seconds() * 0.2):
                x_end = max_data_time
                x_start = x_end - user_span
                force_update = True  # 核心：随着新数据来，强制前端左移
            else:
                # 看历史数据：保持前端传回的范围，不许前端重绘位置
                x_start, x_end = user_start, user_end
                force_update = False
    else:
        # 初始状态
        x_end = max_data_time
        x_start = x_end - CURRENT_SPAN[0]
        force_update = True

    # 只有当需要改变位置（缩放吸附/自动左移）时，才增加 UIREVISION
    if force_update:
        UIREVISION[0] += 1

    # ==========================================
    # 4. 渲染图表
    # ==========================================
    fig = make_subplots(
        rows=2, cols=1, shared_xaxes=True, vertical_spacing=0.03, row_heights=[0.75, 0.25]
    )

    fig.add_trace(
        go.Candlestick(
            x=global_df.index, open=global_df['open'], high=global_df['high'],
            low=global_df['low'], close=global_df['close'],
            increasing_line_color='#F6465D', decreasing_line_color='#2EBD85',
            name='K线'
        ), row=1, col=1
    )

    volume_colors = np.where(global_df['close'] >= global_df['open'], '#F6465D', '#2EBD85')
    fig.add_trace(
        go.Bar(
            x=global_df.index, y=global_df['volume'], name='成交量',
            marker=dict(color=volume_colors, line=dict(color=volume_colors, width=1))
        ), row=2, col=1
    )

    # 添加每日虚线
    start_date = global_df.index.min().normalize()
    end_date = global_df.index.max()
    current_date = start_date + pd.Timedelta(days=1)
    while current_date <= end_date:
        fig.add_shape(
            type="line", x0=current_date, x1=current_date, y0=0, y1=1,
            xref="x", yref="paper", line=dict(color="lightyellow", width=1, dash="dash")
        )
        current_date += pd.Timedelta(days=1)

    fig.update_layout(
        template='plotly_dark', xaxis_rangeslider_visible=False,
        margin=dict(l=40, r=40, t=20, b=40), 
        uirevision=str(UIREVISION[0]), # 【核心修复】使用动态字符串
        showlegend=False,
        yaxis=dict(domain=[0.25, 1.0]), yaxis2=dict(domain=[0.0, 0.23])
    )

    # 5. 动态 Y 轴
    if x_start and x_end:
        visible_df = global_df[(global_df.index >= x_start) & (global_df.index <= x_end)]
        if not visible_df.empty:
            y_min = visible_df['low'].min()
            y_max = visible_df['high'].max()
            y_padding = (y_max - y_min) * 0.05 if y_max != y_min else y_max * 0.01
            vol_max = visible_df['volume'].max() * 1.1
            
            fig.update_xaxes(range=[x_start, x_end], autorange=False, row=1, col=1)
            fig.update_yaxes(range=[y_min - y_padding, y_max + y_padding], autorange=False, row=1, col=1)
            fig.update_yaxes(range=[0, vol_max], autorange=False, row=2, col=1)

    fig.update_xaxes(showticklabels=False, row=1, col=1)
    fig.update_yaxes(title_text="价格", row=1, col=1)
    fig.update_yaxes(title_text="成交量", row=2, col=1)

    return fig

if __name__ == '__main__':
    app.run(debug=True, port=8050)
