# -*- coding: utf-8 -*-
"""取黄金主力合约（上期所 au 主连）的最新价、买一、卖一。

用法：
    1. 确保同级目录下存在 .env 文件，且包含 TQ_USER 和 TQ_PASS
    2. python gold_quote.py                  # 主连 KQ.m@SHFE.au
    3. python gold_quote.py SHFE.au2702      # 指定真实合约
"""
import os
import sys
import time

# 导入 dotenv 库并加载配置
from dotenv import load_dotenv
# 默认会加载当前工作目录下的 .env 文件
load_dotenv(".vscode/天勤/user.env") 

from tqsdk import TqApi, TqAuth, TqSim

SYMBOL = sys.argv[1] if len(sys.argv) > 1 else "KQ.m@SHFE.au"
TIMEOUT_SEC = 15

# 此时 os.getenv 就能读取到 .env 文件里配置的变量了
user = os.getenv("TQ_USER")
pwd = os.getenv("TQ_PASS")

if not (user and pwd):
    sys.exit("未读取到账户信息，请检查同级目录下是否创建了 .env 文件，且包含 TQ_USER 和 TQ_PASS")

print(f"正在登录并获取 {SYMBOL} 行情，请稍候...")

with TqApi(TqSim(), auth=TqAuth(user, pwd)) as api:
    quote = api.get_quote(SYMBOL)

    deadline = time.time() + TIMEOUT_SEC
    while time.time() < deadline:
        if not api.wait_update(deadline=deadline):
            break
        if api.is_changing(quote, ["last_price", "ask_price1", "bid_price1"]) and quote.datetime:
            break

    print("-" * 40)
    print(f"合约           : {quote.instrument_id} ({quote.instrument_name})")
    print(f"行情时间       : {quote.datetime}")
    print(f"标的合约(主连) : {quote.underlying_symbol}")
    print(f"最新价         : {quote.last_price}")
    print(f"买一价 / 量    : {quote.bid_price1} / {quote.bid_volume1}")
    print(f"卖一价 / 量    : {quote.ask_price1} / {quote.ask_volume1}")
    print(f"昨收 / 预结算  : {quote.pre_close} / {quote.pre_settlement}")
    print(f"开盘 / 高 / 低 : {quote.open} / {quote.highest} / {quote.lowest}")
    print(f"成交量 / 持仓  : {quote.volume} / {quote.open_interest}")
    print(f"最小变动 / 乘数: {quote.price_tick} / {quote.volume_multiple}")
    print("-" * 40)
