import subprocess, sys
S={
"ecocal":'obb.nasdaq.economy.calendar(start_date="2026-12-29",end_date="2027-01-05")',
"earn":'obb.nasdaq.equity.calendar.earnings(start_date="2026-12-29",end_date="2027-01-05")',
"nqopt":'obb.nasdaq.options.chains(symbol="SPY")',
"short":'obb.finra.equity.shorts.short_interest(symbol="AAPL")',
"news":'obb.news.company(symbol="AAPL")',
"rates":'obb.federal_reserve.treasury_rates(start_date="2026-12-15")',
"effr":'obb.federal_reserve.ny.effr(start_date="2026-12-15")',
"sec":'obb.sec.equity.shorts.fails_to_deliver(symbol="AAPL")',
}
ALP='''
import os,datetime as dt
from alpaca.data.historical.option import OptionHistoricalDataClient as C
from alpaca.data.requests import OptionChainRequest as Q
from alpaca.data.enums import OptionsFeed as F
c=C(os.environ["ALPACA_API_KEY"],os.environ["ALPACA_SECRET_KEY"]).get_option_chain(Q(underlying_symbol="SPY",feed=F.INDICATIVE,expiration_date_gte=dt.date(2026,12,29),expiration_date_lte=dt.date(2026,12,30)))
v=[(k,s.implied_volatility) for k,s in c.items() if s.implied_volatility]
print("OK",len(c),"with iv",len(v),v[len(v)//2:len(v)//2+3])
'''
P={"alpaca":subprocess.Popen([sys.executable,"-c",ALP],stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True)}
for k,e in S.items():
    P[k]=subprocess.Popen(["timeout","50",sys.executable,"-c",f"from openbb import obb\nd={e}\nd=d.to_dataframe()\nprint('OK',d.shape,list(d.columns)[:14]);print(d.tail(2).to_string()[:500])"],stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True)
for k,p in P.items():
    o=p.communicate()[0]; print("##",k,"exit",p.returncode,o[-900:],flush=True)
