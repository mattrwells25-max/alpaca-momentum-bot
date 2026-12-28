import datetime as dt, os
from concurrent.futures import ThreadPoolExecutor
from openbb import obb
t=dt.date(2026,12,28); e=t+dt.timedelta(days=7)
F={
"nasdaq.economy.calendar":lambda:obb.nasdaq.economy.calendar(start_date=t,end_date=e),
"nasdaq.earnings":lambda:obb.nasdaq.equity.calendar.earnings(start_date=t,end_date=e),
"nasdaq.options":lambda:obb.nasdaq.options.chains(symbol="SPY"),
"finra.short":lambda:obb.finra.equity.shorts.short_interest(symbol="AAPL"),
"news.company":lambda:obb.news.company(symbol="AAPL"),
}
def go(k):
    try:
        d=F[k]().to_dataframe(); return f"OK {k} {d.shape} {list(d.columns)}\n{d.head(3).to_string()[:900]}"
    except Exception as x: return f"FAIL {k} {type(x).__name__} {str(x)[:250]}"
with ThreadPoolExecutor(5) as p:
    for r in p.map(go,F): print(r,flush=True)
from alpaca.data.historical.option import OptionHistoricalDataClient
from alpaca.data.requests import OptionChainRequest
from alpaca.data.enums import OptionsFeed
c=OptionHistoricalDataClient(os.environ["ALPACA_API_KEY"],os.environ["ALPACA_SECRET_KEY"]).get_option_chain(OptionChainRequest(underlying_symbol="SPY",feed=OptionsFeed.INDICATIVE,expiration_date_gte=t+dt.timedelta(days=1),expiration_date_lte=e))
v=[(k,s.implied_volatility) for k,s in c.items() if s.implied_volatility]
print("alpaca chain",len(c),"with iv",len(v),v[:3])
