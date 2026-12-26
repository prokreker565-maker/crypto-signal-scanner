#!/usr/bin/env python3
from v2_v3_forward_comparison import update as v2_v3_comparison_update
from strategy_tournament import score_trades as tournament_score_trades
from market_regime_v4 import evaluate as v4_regime_evaluate
from market_regime_gate import (evaluate_candidate as gate_regime_candidate,
                                summarize as summarize_regime_gate)
"""Read-only USDT-perpetual scanner. No exchange account keys, no orders."""
import json, os, time, math, statistics, urllib.parse, urllib.request
from market_fetching import RequestPacer, fetch_market, request_json
from registration_audit import save_cycle as save_registration_cycle
KLINE_PACER = RequestPacer()
from datetime import datetime, timezone
from pathlib import Path
from strategy_lab import update as strategy_lab_update
from scanner_diagnostics import write as write_scanner_diagnostics
from frozen_signals import kaskad_short_1h, reversal_long_4h, ALT_UNIVERSE
from crash_watch import crash_watch_events
from crash_digest import (TICKER_URL as CRASH_TICKER_URL, parse_tickers as parse_crash_tickers,
                          prepare as prepare_crash_digest, delivered as crash_digest_delivered)
from watch_followup import evaluate as evaluate_watch_followups
from research_probes import latest as research_probe_candidates, _candidate as research_make_candidate
from smc_probes import latest as smc_probe_candidates, NAMES as SMC_NAMES, VERSION as SMC_VERSION
from extra_probes import latest as extra_probe_candidates
from weak_short_paper import latest as weak_short_paper_candidates
import bingx_account  # PUBLIC: read-only аккаунт
import http_retry
import position_watch
import cvd_flow  # PUBLIC: CVD-прокси (paper-only)
import deriv_data, deriv_models, momentum_ls, liquidations, news_impulse, pump_fade, vwap_range, rs_long_vs_btc, research_papers  # PUBLIC: funding / реальный OI / моментум-портфель (paper-only)
from new_longs import latest as new_long_candidates  # PUBLIC: 2 paper-only лонг-модели
from bingx_universe import select as select_bingx_universe, active_symbols as active_paper_symbols
from oi_research import CORE as OI_CORE, parse as oi_parse, record as oi_record, evaluate as oi_evaluate
from smart_money_radar import (CORE as SMR_CORE, NAMES as SMR_NAMES, VERSION as SMR_VERSION,
    FUNDING_ENDPOINT as SMR_FUNDING_ENDPOINT, parse_premium_index as smr_parse_premium,
    record_funding as smr_record_funding, candidates as smr_candidates,
    premium_response_diagnostics as smr_premium_diagnostics,
    NO_CHAIN as SMR_NO_CHAIN)
from strategy_coverage import report as strategy_coverage_report
from active_paper_scoreboard import build as build_active_scoreboard
from strategy_quarantine import (DISABLED as DISABLED_STRATEGIES,
    filter_candidates as quarantine_filter, describe as quarantine_describe,
    status as quarantine_status)
from bull_long_regime import (ALIAS_NAMES as BULL_LONG_NAMES,
    promote_all as promote_bull_longs, report as bull_long_report)
from strategy_diagnostics import evaluate as strategy_quality_report
from signal_selector import screen as screen_paper_signals
from paper_notice import prepare as prepare_paper_notice
from signal_cohort_eval import evaluate as evaluate_signal_cohorts
from decision_council import VERSION as COUNCIL_VERSION
from portfolio_pilot import update as paper_portfolio_update
from directional_portfolio import update as directional_update, long_gate, LONGS as DIRECTIONAL_LONGS, SHORTS as DIRECTIONAL_SHORTS
from long_funnel import LongFunnel
from portfolio_selection_lab import update as selection_lab_update
from profit_signals import prepare as prepare_profit_signals
import public_signals  # PUBLIC VERSION: allowlist + sizing + filters for Telegram
from council_journal import update as council_journal_update
from council_no_primary import update as council_no_primary_update
import vwap_quote
from vwap_execution_study import update as vwap_execution_update, fresh_sources as vwap_execution_sources
from bounce_capacity_paper import update as bounce_capacity_update
from alpha_lab import evaluate_all as alpha_lab_evaluate
from research_review import build as build_research_checkpoints
from profitable_model_readiness import build as profitable_models_readiness
from edge_hypotheses import (update as update_edge_hypotheses,
                             active_retest_symbols)
from crash_paper import latest_candidate as crash_paper_candidate
from paper_journal import register as paper_register, advance as paper_advance, summary as paper_summary, HOLDS as PAPER_RULES
from paper_journal import (with_full_stop_policy, FULL_STOP_POLICY as PAPER_TARGET_POLICY,
                           FULL_STOP_REWARD_RATIO, FUNDING_RESERVE)
from trap_paper import candidate as near_trap_candidate, register as trap_register, advance as trap_advance, summary as trap_summary
from market_quality import MONITORED as DEPTH_SYMBOLS, sample as depth_sample, near_quality_gate, update_history as depth_update_history, summary as depth_summary
from execution_audit import audit_traps as audit_near_execution, summary as near_execution_summary
from top_trader_paper import MODELS as TOP_MODELS, candidates as top_candidates, register as top_register, advance as top_advance, summary as top_summary, btc_regime

from external_paper_cohorts import update_cohorts

ROOT = Path(__file__).resolve().parent
STATE_PATH = ROOT / 'state.json'
# PUBLIC VERSION: only these models are active (settings.json / env ACTIVE_MODELS).
PUBLIC_ACTIVE = public_signals.active_models(ROOT)
# PUBLIC: выход по времени — N свечей ТФ модели (settings.json -> time_exit), исход помечается 'time_exit'
import paper_journal as _paper_journal
_paper_journal.TIME_EXIT_REASON = 'time_exit'
PUBLIC_TIME_EXIT = public_signals.apply_time_exit(_paper_journal.HOLDS, public_signals.load_settings(ROOT))
LATEST_PATH = ROOT / 'latest.json'
PAPER_LOG_PATH = ROOT / 'paper_log.json'
TRAP_LOG_PATH = ROOT / 'trap_log.json'
BOOK_HISTORY_PATH = ROOT / 'market_quality_history.json'
TOP_TRADER_LOG_PATH = ROOT / 'top_trader_log.json'
SCREEN_LOG_PATH = ROOT / 'signal_screen_history.json'
EXTERNAL_COHORT_PATH = ROOT / 'external_paper_cohorts.json'
SYMBOLS = [s.strip().upper() for s in os.getenv('SYMBOLS', 'BTC,ETH,SOL,TRX,DOT,AVAX,XRP,ADA,DOGE,LINK,NEAR,SUI,AAVE,ARB,OP,SEI,INJ,RUNE,BEAT,HOME,M,RAVE,RIVER,SKR,SKYAI').split(',') if s.strip()]
FRAMES = {'15m': 900000, '30m': 1800000, '1h': 3600000, '4h': 14400000}
HEADERS = {'User-Agent': 'WealthScanner/0.1 public-market-data'}


def _http_json_once(url, params=None, post=None):
    if params: url += '?' + urllib.parse.urlencode(params)
    data = None if post is None else json.dumps(post).encode()
    req = urllib.request.Request(url, data=data, headers={**HEADERS, **({'Content-Type':'application/json'} if post else {})})
    return request_json(req)


def http_json(url, params=None, post=None):
    # BingX GET: повтор при лимите 100410 (1/2/4 с + джиттер, общий бюджет сна на запуск); POST и другие хосты — без повторов лимита
    if post is None and url.startswith('https://open-api.bingx.com/'):
        return http_retry.call_with_retry(lambda: _http_json_once(url, params, post))
    return _http_json_once(url, params, post)


def normalize_row(x, provider):
    if isinstance(x, dict):
        def get(*keys):
            for k in keys:
                if k in x: return x[k]
            raise ValueError('missing field: '+str(keys))
        a = [get('time', 'openTime', 'open_time'), get('open'), get('high'), get('low'), get('close'), get('volume')]
    else:
        if len(x) < 6: raise ValueError('short row')
        a = list(x[:6])
    t = int(a[0]); t = t*1000 if t < 10**11 else t
    return {'t':t, 'o':float(a[1]), 'h':float(a[2]), 'l':float(a[3]), 'c':float(a[4]), 'v':float(a[5])}


def fetch_bingx(symbol, frame):
    # Короткий пейсинг; повтор при BingX 100410 («попробуйте позже») делает http_json (http_retry, 1/2/4 с + джиттер).
    # Never represent fallback candles as native BingX.
    KLINE_PACER.wait()
    doc = http_json('https://open-api.bingx.com/openApi/swap/v3/quote/klines',
                    {'symbol':f'{symbol}-USDT','interval':frame,'limit':500})
    code=str(doc.get('code',0))
    if code in ('0','00000'):
        return [normalize_row(x,'BingX') for x in doc.get('data',[])]
    raise ValueError(f'BingX API code={code}: {doc.get("msg")}')


def fetch_bitget(symbol, frame):
    gran = {'15m':'15m','30m':'30m','1h':'1H','4h':'4H'}[frame]
    doc = http_json('https://api.bitget.com/api/v2/mix/market/candles', {'symbol':f'{symbol}USDT','productType':'USDT-FUTURES','granularity':gran,'limit':500})
    if str(doc.get('code')) != '00000': raise ValueError(f'Bitget API code={doc.get("code")}: {doc.get("msg")}')
    return [normalize_row(x, 'Bitget') for x in doc.get('data', [])]


def fetch_binance(symbol, frame):
    arr = http_json('https://fapi.binance.com/fapi/v1/klines', {'symbol':f'{symbol}USDT','interval':frame,'limit':500})
    if not isinstance(arr,list): raise ValueError(f'Binance unexpected payload: {str(arr)[:100]}')
    return [normalize_row(x, 'Binance') for x in arr]


def validate(rows, frame, now_ms=None, minimum=60):
    now_ms = int(time.time()*1000) if now_ms is None else now_ms
    step = FRAMES[frame]
    clean = sorted({r['t']:r for r in rows}.values(), key=lambda r:r['t'])
    clean = [r for r in clean if r['t']+step <= now_ms-2000]
    if len(clean)<minimum: raise ValueError(f'too few completed candles {len(clean)}')
    clean = clean[-500:]
    for r in clean:
        if (not all(math.isfinite(r[k]) for k in ('o','h','l','c','v')) or r['v']<0 or min(r['o'],r['c'],r['l'])<=0 or r['h']<max(r['o'],r['c'],r['l'])): raise ValueError('invalid OHLCV')
    if any(clean[i]['t']-clean[i-1]['t']!=step for i in range(1,len(clean))): raise ValueError('gap in candles')
    # Last completed bar must be within one interval of newest expected close.
    # A delayed GitHub Actions run is okay; stale exchange candles are not.
    if now_ms-(clean[-1]['t']+step)>step+180000: raise ValueError('stale candles')
    return clean


def fetch(symbol, frame, now_ms):
    errors=[]
    for name,fn in [('BingX',fetch_bingx),('Bitget',fetch_bitget),('Binance',fetch_binance)]:
        try: return name,validate(fn(symbol,frame),frame,now_ms),errors
        except Exception as e: errors.append(f'{name}: {type(e).__name__}: {str(e)[:110]}')
    return None,[],errors


def ema(vals,n):
    out=[]; prev=vals[0]; a=2/(n+1)
    for v in vals:
        prev=a*v+(1-a)*prev
        out.append(prev)
    return out


def rsi(vals,n=14):
    d=[vals[i]-vals[i-1] for i in range(1,len(vals))]
    if len(d)<n+2:return [50]*len(vals)
    gain=sum(max(v,0) for v in d[:n])/n; loss=sum(max(-v,0) for v in d[:n])/n
    output=[50]*(n+1)
    for j in range(n,len(d)):
        gain=(gain*(n-1)+max(d[j],0))/n
        loss=(loss*(n-1)+max(-d[j],0))/n
        output.append(100 if loss==0 else 100-100/(1+gain/loss))
    return output


def atr(rows,n=14):
    a=[]
    for i,r in enumerate(rows):
        p=rows[i-1]['c'] if i else r['c']
        a.append(max(r['h']-r['l'], abs(r['h']-p),abs(r['l']-p)))
    out=[a[0]]
    for v in a[1:]:out.append((out[-1]*(n-1)+v)/n)
    return out


def flag_short_proxy(candles):
    """Experimental 4H impulse, 3-10 bar flag, breakdown; NOT exact Claude."""
    if len(candles) < 80:
        return None
    closes = [r['c'] for r in candles]
    av = atr(candles)
    ema50 = ema(closes, 50)
    current = candles[-1]
    for count in range(3, 11):
        flag = candles[-1-count:-1]
        i = len(candles) - 1 - count - 4
        j = len(candles) - 1 - count - 1
        if i < 15:
            continue
        impulse = candles[i]['o'] - candles[j]['c']
        baseline_atr = av[j]
        if impulse <= 0 or baseline_atr <= 0 or impulse < 3 * baseline_atr:
            continue
        top = max(r['h'] for r in flag)
        bottom = min(r['l'] for r in flag)
        if top > candles[j]['c'] + 0.5 * impulse or top-bottom > 2 * av[-2]:
            continue
        if current['c'] >= bottom or candles[-2]['c'] < bottom:
            continue
        if current['c'] >= ema50[-1]:
            continue
        volume_avg = statistics.mean(r['v'] for r in candles[-21:-1])
        if volume_avg <= 0 or current['v'] <= volume_avg:
            continue
        stop = max(current['c'] + 1.5 * av[-1], top + 0.1 * av[-1])
        risk = stop - current['c']
        if risk <= 0 or current['c'] - 3 * risk <= 0:
            continue
        return {'stop':stop, 'take':current['c']-3*risk,
                'flag_bars':count, 'impulse_atr':round(impulse/baseline_atr,2)}
    return None


def paper_position(entry, stop, side, equity_usdt=365.0, risk_fraction=0.005):
    """Illustrative 0.5% budget; live portfolio/risk and current equity unknown."""
    if side not in ('LONG','SHORT') or entry <= 0 or stop is None:
        return None
    distance = stop-entry if side=='SHORT' else entry-stop
    if distance <= 0:
        return None
    budget = equity_usdt*risk_fraction
    qty = budget/(distance + entry*0.002)
    nominal = qty*entry
    return {'paper_risk_budget_usdt':round(budget,3),
            'quantity':round(qty,8),
            'nominal_usdt':round(nominal,2),
            'margin_5x_usdt':round(nominal/5,2),
            'margin_10x_usdt':round(nominal/10,2),
            'note':'HYPOTHETICAL $365, no live position knowledge; includes 0.2% roundtrip buffer, excludes funding.'}


def signal(symbol, frame, candles):
    c=[r['c'] for r in candles]; a=atr(candles); s=[]
    if frame=='1h' and symbol=='DOT':
        fast,slow=ema(c,20),ema(c,50)
        if fast[-2]>=slow[-2] and fast[-1]<slow[-1]:
            stop=max(c[-1]+1.5*a[-1],max(r['h'] for r in candles[-7:-1])+0.1*a[-1]); risk=stop-c[-1]
            s.append(('DOT_EMA_CROSS_SHORT','SHORT',stop,c[-1]-2*risk))
    if frame=='1h' and symbol=='SOL':
        upper=[sum(c[i-19:i+1])/20+2*statistics.pstdev(c[i-19:i+1]) for i in range(19,len(c))]
        mid=ema(c,50); long=ema(c,200)
        if len(upper)>=2 and c[-2]<=upper[-2] and c[-1]>upper[-1] and c[-1]>mid[-1]>long[-1] and mid[-1]>mid[-7]:
            stop=min(c[-1]-1.5*a[-1],min(r['l'] for r in candles[-7:-1])-0.1*a[-1]); risk=c[-1]-stop
            s.append(('SOL_BB_BREAK_LONG','LONG',stop,c[-1]+2*risk))
    if frame=='4h' and symbol=='AVAX':
        rr=rsi(c)
        if rr[-2]<=30<rr[-1]:
            stop=min(c[-1]-1.5*a[-1],min(r['l'] for r in candles[-7:-1])-0.1*a[-1]); risk=c[-1]-stop
            s.append(('AVAX_RSI_RECOVERY_LONG','LONG',stop,c[-1]+2*risk))
    if frame == '4h':
        f = flag_short_proxy(candles)
        if f:
            s.append(('FLAG_SHORT_4H_PROXY','SHORT',f['stop'],f['take']))
    # Removed legacy Claude strategy; historical journal records remain.
    # 2026-11-16 BingX-only archival crash PAPER candidates. The
    # implementation is deliberately separate from broad crash WATCH.
    if frame=='1h' and symbol in ('OP','AAVE'):
        p=crash_paper_candidate(symbol,candles)
        if p:
            s.append((p['strategy'],p['side'],p['stop'],p['take']))
    results = []
    for name, side, stop, take in s:
        results.append({'strategy':name, 'side':side, 'observed_close':c[-1],
                        'stop_illustrative':stop, 'take_illustrative':take,
                        'signal_type':('PAPER_RESEARCH_NOT_LIVE' if name.startswith(('OP_CRASH10_', 'AAVE_CRASH5_')) else
                                       'PAPER_RECONSTRUCTED' if name=='CLAUDE_SHORT_4H_RESTORED' else
                                       'PROXY_UNVALIDATED' if name=='FLAG_SHORT_4H_PROXY' else
                                       'WATCHLIST' if side=='WATCH' else 'PAPER_CANDIDATE'),
                        'paper_position':paper_position(c[-1],stop,side),
                        'note':'NOT a live order. Entry can differ next bar. Existing portfolio risk unknown.'})
    return results


def telegram(text, reply_markup=None):
    token=os.getenv('TELEGRAM_BOT_TOKEN','').strip(); chat=os.getenv('TELEGRAM_CHAT_ID','').strip()
    if not token or not chat:return False
    payload={'chat_id':chat,'disable_web_page_preview':'true'}
    payload.update(public_signals.telegram_text_payload(text))  # parse_mode=HTML только для сообщений с <b>…</b>
    if reply_markup is not None:
        payload['reply_markup']=json.dumps(reply_markup,ensure_ascii=False)
    p=urllib.parse.urlencode(payload).encode()
    req=urllib.request.Request(f'https://api.telegram.org/bot{token}/sendMessage',data=p,method='POST')
    with urllib.request.urlopen(req,timeout=15) as resp:
        result=json.loads(resp.read())
    if not result.get('ok'):raise ValueError('Telegram send failed')
    return True


def main():
    now_ms=int(time.time()*1000)
    try:state=json.loads(STATE_PATH.read_text())
    except (OSError,ValueError):state={'notified':{}}
    state.setdefault('notified',{})
    snapshots=[]; warnings=[]; notifications=[]; marketdata={}; strategy_checks=[]; crash_by_symbol={}; paper_candidates=[]
    immature_frames=[]
    universe_info={'status':'DISCOVERY_UNAVAILABLE_FALLBACK_CORE',
                   'total_listed_usdt':None,'selected_for_scan':len(SYMBOLS),
                   'full_universe_scanned_this_cycle':False}
    # Do not abandon existing PAPER positions when rotating market universe.
    pinned=set()
    # Retest PAPER positions require future native OHLCV even after the
    # source model is no longer pinned. These are NOT live positions.
    pinned.update(active_retest_symbols(state))
    journal_errors=[]
    for path in (PAPER_LOG_PATH, TOP_TRADER_LOG_PATH, TRAP_LOG_PATH,
                 ROOT/'strategy_lab_log.json',ROOT/'council_legacy_targets.json',ROOT/'target_tuning_log.json',ROOT/'short_entry_study_log.json',
                 ROOT/'council_no_primary_targets.json',ROOT/'vwap_execution_study_log.json',ROOT/'vwap_quote_log.json'):
        try:
            journal=json.loads(path.read_text(encoding='utf-8'))
            pinned.update(active_paper_symbols(journal))
        except FileNotFoundError:
            pass
        except (ValueError, OSError) as exc:
            journal_errors.append(path.name+':'+type(exc).__name__)
    # Хвосты трейлинга (статус 'runner') дальше считаются по свечам — их символы тоже нужны.
    for _bk in ('paper','sent','virtual'):
        for _v in ((state.get('public_signals') or {}).get(_bk) or {}).values():
            if isinstance(_v,dict) and _v.get('status')=='runner' and _v.get('symbol'):
                pinned.add(_v['symbol'])
    scan_symbols=list(dict.fromkeys(SYMBOLS+sorted(pinned)))
    # One lightweight all-contract ticker request BEFORE expensive OHLCV scans.
    # A ticker is a 24h rolling WATCH, never evidence of a candle-close entry.
    crash_ticker_info={'status':'UNAVAILABLE_CRASH_PREFILTER','valid_symbols':0}
    crash_tickers={}
    ticker_observed_ms=0
    try:
        ticker_observed_ms=int(time.time()*1000)
        ticker_doc=http_json(CRASH_TICKER_URL)
        crash_tickers=parse_crash_tickers(ticker_doc,ticker_observed_ms)
        crash_ticker_info={'status':'NATIVE_BINGX_VALIDATED',
                           'valid_symbols':len(crash_tickers),
                           'price_change_24h_available':sum(
                               x.get('price_change_24h_pct') is not None
                               for x in crash_tickers.values()),
                           'observed_utc':datetime.fromtimestamp(
                               ticker_observed_ms/1000,timezone.utc).isoformat()}
    except Exception as exc:
        crash_ticker_info={'status':'UNAVAILABLE_CRASH_PREFILTER',
                           'valid_symbols':0,
                           'error':type(exc).__name__+':'+str(exc)[:120]}
        crash_tickers={}
    contracts=None  # PUBLIC VERSION: kept for BingX min-order check in public_signals
    try:
        contracts=http_json('https://open-api.bingx.com/openApi/swap/v2/quote/contracts')
        scan_symbols,universe_info=select_bingx_universe(contracts,state,core=SYMBOLS,rotating=int(os.getenv('ROTATING_SYMBOLS','30')),
            pinned=pinned,tickers=crash_tickers)
    except Exception as exc:
        universe_info['error']=type(exc).__name__+':'+str(exc)[:140]
    universe_info['journal_read_errors']=journal_errors
    universe_info['active_paper_required']=len(pinned)
    universe_info['selected_for_scan']=len(scan_symbols)
    fetch_started = time.monotonic()
    fetched = fetch_market(scan_symbols, FRAMES, fetch, now_ms)
    fetch_duration_sec = round(time.monotonic() - fetch_started, 3)
    for sym in scan_symbols:
        for frame in FRAMES:
            provider,candles,errors=fetched[(sym,frame)]
            if not provider:
                # A newly listed native BingX contract may have fewer than
                # the 60 required closed bars. This is a coverage gap, not a
                # network/API malfunction or an examined trading setup.
                native_short=next((e for e in errors
                                   if e.startswith('BingX: ValueError: too few completed candles ')),None)
                if native_short:
                    immature_frames.append({'symbol':sym,'frame':frame,
                                             'status':'INSUFFICIENT_NATIVE_HISTORY_NOT_CHECKED',
                                             'reason':native_short})
                else:
                    warnings.append({'symbol':sym,'frame':frame,'errors':errors})
                continue
            last=candles[-1]
            if provider=='BingX': marketdata[(sym,frame)]=candles
            hits=signal(sym,frame,candles)
            # Never treat Bitget/Binance fallback as an original BingX Claude
            # historical signal; keep proxy experiments separately labelled.
            if provider != 'BingX':
                hits=[h for h in hits if h['strategy'] != 'CLAUDE_SHORT_4H_RESTORED'
                      and not h['strategy'].startswith(('OP_CRASH10_', 'AAVE_CRASH5_'))]
            # Quarantined models cannot issue new signals/alerts from base scanner.
            hits=[h for h in hits if h.get('strategy') not in DISABLED_STRATEGIES]
            crash_watches=crash_watch_events(candles,frame) if provider=='BingX' else []
            if crash_watches:
                crash_by_symbol.setdefault(sym, []).extend((frame, evt) for evt in crash_watches)
            snapshots.append({'symbol':sym,'frame':frame,'source':provider,'closed_bar_utc':datetime.fromtimestamp((last['t']+FRAMES[frame])/1000,timezone.utc).isoformat(),
                              'close':last['c'],'volume':last['v'],'signals':hits,'watch_events':crash_watches,'fallback_errors':errors})
            # Prospective paper audit: record only BingX-native, named
            # research models; never mistake a proxy WATCH for a trade.
            if provider=='BingX':
                for h in hits:
                    if h['strategy'] in PAPER_RULES and h['side'] in ('LONG','SHORT'):
                        paper_candidates.append({
                            'symbol':sym,'frame':frame,'source':'BingX',
                            'strategy':h['strategy'],'side':h['side'],
                            'signal_open_ms':last['t'],
                            'reference_close':last['c'],
                            'stop':h['stop_illustrative'],
                            'take':h['take_illustrative']})
            for h in hits:
                key=f'{sym}:{frame}:{h["strategy"]}:{last["t"]}'
                if key in state['notified']: continue
                label='BINGX' if provider=='BingX' else f'{provider} PROXY — NOT CONFIRMED ON BINGX'
                sized=h.get('paper_position')
                size_info=(f'\nБумажный сценарий: номинал {sized["nominal_usdt"]} USDT, '
                           f'маржа 5x {sized["margin_5x_usdt"]} / 10x {sized["margin_10x_usdt"]} USDT, '
                           f'риск {sized["paper_risk_budget_usdt"]} USDT при условных $365.'
                           if sized else '')
                msg=(f'{label}\n{sym}USDT {frame} {h["strategy"]} {h["side"]}\n'
                     f'Закрытая свеча {snapshots[-1]["closed_bar_utc"]}\n'
                     f'Цена закрытия {last["c"]} | SL {h["stop_illustrative"]} | TP {h["take_illustrative"]}'
                     f'{size_info}\n'
                     'ТОЛЬКО PAPER/WATCH. Вход на следующей свече может отличаться. '
                     'Реальный свободный риск корзины BTC/ETH/TRX неизвестен. '
                     'CLAUDE_RESTORED — восстановленный исторический вход, всё ещё ТОЛЬКО PAPER. FLAG_PROXY — отдельная экспериментальная модель.')
                notifications.append((key,msg))
    # Continue assessing WATCH events for 72 hours, even after the
    # threshold-crossing candle disappears from the next scan.
    # These are unvalidated research screens, not executable signals.
    watch_followup_checks, watch_followup_notifications, watch_followup_candidates = evaluate_watch_followups(
        crash_by_symbol, marketdata, state, now_ms, disabled_models=DISABLED_STRATEGIES)
    notifications.extend(watch_followup_notifications)
    paper_candidates.extend(watch_followup_candidates)
    strategy_checks.append({'strategy':'CRASH_WATCH_FOLLOWUP_EXPERIMENTAL',
                            'status':'SCREENING_NOT_BACKTESTED',
                            'tracked':len(watch_followup_checks),
                            'paper_candidates_proposed':len(watch_followup_candidates),
                            'screen_passes':sum(
                                x.get('phoenix_long_experimental')=='SCREEN_PASS' or
                                x.get('continuation_short_experimental')=='SCREEN_PASS'
                                for x in watch_followup_checks)})
    # Independent new research strategies (not archived historical models).
    # Only use native BingX candles; signal evaluation never places an order.
    probe_diagnostics={}
    probe_candidates=[]
    long_funnel=LongFunnel(state,int(time.time()*1000))
    bull_long_cycle={'source_setups':0,'regime_accepted':0,
                     'reversal_setups':0,'uptrend_setups':0,
                     'rejected_or_unverified':0}
    # PUBLIC: CVD-прокси (taker-buy klines Binance), только paper; ограничено числом монет и запросов
    _pub_settings=public_signals.load_settings(ROOT)
    cvd_provider=cvd_flow.Provider(_pub_settings['cvd'])
    public_signals.CVD_PROVIDER=cvd_provider
    cvd_symbols=set(scan_symbols[:int(_pub_settings['cvd'].get('scan_symbols_max',12))])
    # PUBLIC: публичные funding/OI (без ключей). Ошибки не должны ронять скан.
    _dcfg=_pub_settings['deriv']; _now_ms=int(time.time()*1000); _t_deriv=time.time()
    deriv_feed=deriv_data.Feed(http_json)
    oi_syms=set(_dcfg['oi_symbols']) if _dcfg.get('enabled',True) else set()
    try:
        public_signals.FUNDING=deriv_feed.funding()
        if oi_syms:
            _n=deriv_data.sample_oi(state,list(_dcfg['oi_symbols']),_now_ms,http_json,time.sleep,
                                    float(_dcfg.get('pace_s',1.0)),int(_dcfg.get('keep_hours',40)))
            print(f'deriv: oi_samples={_n}/{len(oi_syms)} funding_symbols={len(public_signals.FUNDING or {})}')
    except Exception as e:
        print('deriv: unavailable ('+type(e).__name__+')')
    try:
        _ml=momentum_ls.update(state,http_json,deriv_feed,_now_ms,_pub_settings['momentum_ls'])
        print(f"momentum_ls: {_ml.get('status')} equity={_ml.get('equity')}")
    except Exception as e:
        print('momentum_ls: error ('+type(e).__name__+')')
    print(f'deriv+momentum seconds={time.time()-_t_deriv:.0f}')
    _liq_notes,_liq_info,_liq_cands=[],{},0
    try:
        _t_liq=time.time()
        _liq_notes,_liq_info=liquidations.run(state,marketdata,int(time.time()*1000),_pub_settings['liquidations'])
        print(f'liquidations fetch seconds={time.time()-_t_liq:.0f}')
    except Exception as e:
        print('liquidations: error ('+type(e).__name__+')')
    for sym in scan_symbols:
        fresh,diagnostics=research_probe_candidates(sym,marketdata)
        additional,extra_diagnostics=extra_probe_candidates(sym,marketdata,research_make_candidate)
        fresh.extend(additional)
        diagnostics.update(extra_diagnostics)
        # Prospective control & two historically interesting WEAK SHORT
        # filtering hypotheses. Native closed 4H, no lookahead, PAPER only.
        weak_setups,weak_diagnostics=weak_short_paper_candidates(sym,marketdata)
        fresh.extend(weak_setups)
        diagnostics.update(weak_diagnostics)
        # PUBLIC: VP_SUPPORT_LONG_1H и OVERSOLD_HL_BREAK_LONG_1H (только paper, в Telegram не уходят)
        newlong_setups,newlong_diagnostics=new_long_candidates(sym,marketdata)
        fresh.extend(newlong_setups)
        diagnostics.update(newlong_diagnostics)
        if sym in oi_syms:
            try:
                _oi_series=state.get('oi_series') or {}
                _rs,_rd=deriv_models.real_oi(sym,marketdata,_oi_series,research_make_candidate,_dcfg)
                _bs,_bd=deriv_models.breakout_oi(sym,marketdata,_oi_series,_dcfg)
                fresh.extend(_rs+_bs); diagnostics.update(_rd); diagnostics.update(_bd)
            except Exception as e:
                diagnostics.update({n:'ERROR_'+type(e).__name__ for n in deriv_models.NAMES})
        try:
            _ni,_nd=news_impulse.candidates(sym,marketdata,state.get('oi_series'),_pub_settings.get('news_impulse'))
            fresh.extend(_ni); diagnostics.update(_nd)
        except Exception as e:
            diagnostics[news_impulse.NAME]='ERROR_'+type(e).__name__
        if sym in cvd_symbols and cvd_flow.NAME in PUBLIC_ACTIVE:
            cvd_setups,cvd_diagnostics=cvd_flow.latest(sym,marketdata,cvd_provider)
            fresh.extend(cvd_setups)
            diagnostics.update(cvd_diagnostics)
        # Three distinct frozen SMC 15m SHORT arms: BOS+OB, BOS+FVG, both.
        # Same native data and prospective PAPER journal as other probes.
        smc_setups,smc_diagnostics=smc_probe_candidates(sym,marketdata)
        fresh.extend(smc_setups)
        diagnostics.update(smc_diagnostics)
        # SMART MONEY RADAR derivatives-only hypotheses. Uses ONLY OI/funding
        # actually stored before the native 15m signal candle closed.
        smr_setups,smr_diagnostics=smr_candidates(sym,marketdata,state)
        fresh.extend(smr_setups)
        diagnostics.update(smr_diagnostics)
        # New prospective aliases for old quarantined LONG source patterns.
        # They require native closed BTC 4H bull turnaround or uptrend.
        new_bull,cycle=promote_bull_longs(fresh,marketdata,observe=long_funnel.observe)
        fresh.extend(new_bull)
        for k in bull_long_cycle:bull_long_cycle[k]+=cycle[k]
        got={z['strategy'] for z in new_bull}
        for name in BULL_LONG_NAMES:
            diagnostics[name]=('CANDIDATE' if name in got else
                               'NO_SOURCE_SETUP_OR_UNVERIFIED_BULL_REGIME')
        fresh,_skipped=quarantine_filter(fresh)
        probe_candidates.extend(fresh)
        for name,diagnostic in diagnostics.items():
            if name in DISABLED_STRATEGIES:
                diagnostic=quarantine_status(name)
            probe_diagnostics.setdefault(name,[]).append(diagnostic)
    try:
        _lc,_ld=liquidations.candidates(state,marketdata,_pub_settings['liquidations'])
        probe_candidates.extend(_lc); _liq_cands=len(_lc)
        for _n,_d in _ld.items():probe_diagnostics.setdefault(_n,[]).append(_d)
    except Exception as e:
        print('liquidations candidates: error ('+type(e).__name__+')')
    try:
        _pfc,_pfi=pump_fade.scan(state,int(time.time()*1000),_pub_settings['pump_fade'],http_json)
        probe_candidates.extend(_pfc)
        print(f"pump_fade: status={_pfi.get('status')} prefiltered={_pfi.get('prefiltered')} checked={_pfi.get('checked')} candidates={_pfi.get('candidates')} seconds={_pfi.get('seconds')} errors={_pfi.get('errors')}")
    except Exception as e:
        print('pump_fade: error ('+type(e).__name__+')')
    try:
        _vwc,_vwi=vwap_range.scan(state,int(time.time()*1000),_pub_settings['vwap_range'],http_json)
        probe_candidates.extend(_vwc)
        print(f"vwap_range: status={_vwi.get('status')} universe={_vwi.get('universe')} checked={_vwi.get('checked')} candidates={_vwi.get('candidates')} seconds={_vwi.get('seconds')} by_status={_vwi.get('by_status')} errors={_vwi.get('errors')}")
    except Exception as e:
        print('vwap_range: error ('+type(e).__name__+')')
    try:
        _n_open=0
        try:
            _pj=json.loads(PAPER_LOG_PATH.read_text(encoding='utf-8'))
            _n_open=sum(1 for x in _pj.get('trades',[]) if x.get('strategy')=='RS_LONG_VS_BTC_DOWN_1H' and x.get('status') in ('pending','open'))
        except Exception:
            pass
        _rsc,_rsi=rs_long_vs_btc.scan(state,int(time.time()*1000),dict(_pub_settings['rs_long'],open_now=_n_open),http_json)
        probe_candidates.extend(_rsc)
        print(f"rs_long: status={_rsi.get('status')} btc_regime={_rsi.get('btc_regime')} universe={_rsi.get('universe')} checked={_rsi.get('checked')} eligible={_rsi.get('eligible')} candidates={_rsi.get('candidates')} seconds={_rsi.get('seconds')} errors={_rsi.get('errors')}")
    except Exception as e:
        print('rs_long: error ('+type(e).__name__+')')
    try:
        # RESEARCH_PAPERS: 3 бумажные модели (свой журнал research_paper_log.json); в probe_candidates/Telegram НЕ попадают.
        _rpi=research_papers.scan(ROOT,marketdata,scan_symbols,int(time.time()*1000),_pub_settings['research_papers'],http_json,http_json,fetch_bytes=research_papers.http_bytes)
        print(f"research_papers: status={_rpi.get('status')} symbols={_rpi.get('symbols')} grids={_rpi.get('grids')} boot={_rpi.get('boot')} new_bar={_rpi.get('new_bar')} entries={_rpi.get('entries')} open={_rpi.get('summary')} lsr_requests={_rpi.get('lsr_requests')} lsr_blocked={_rpi.get('lsr_blocked')} lsr_warm={_rpi.get('lsr_warm')} lsr_warm_error={_rpi.get('lsr_warm_error')} oi_status={_rpi.get('oi_status')} oi_blocked={_rpi.get('oi_blocked')} oi_flush={_rpi.get('oi_flush')} whale_status={_rpi.get('whale_status')} whale_blocked={_rpi.get('whale_blocked')} whale_req={_rpi.get('whale_requests')} whale_fetched={_rpi.get('whale_fetched')} seconds={_rpi.get('seconds')} errors={_rpi.get('errors')}")
        print('research_papers skips: '+json.dumps(_rpi.get('skips'),ensure_ascii=False,sort_keys=True))
    except Exception as e:
        print('research_papers: error ('+type(e).__name__+')')
    print(http_retry.STATS.line())
    try:
        _vwl_cands,_vwl_info=research_papers.live_vwap_long_candidates(ROOT,marketdata,scan_symbols,int(time.time()*1000),_pub_settings['research_papers'])
        probe_candidates.extend(_vwl_cands)
        print(f"vwap_mr_sens_long: status={_vwl_info.get('status')} symbols={_vwl_info.get('symbols')} checked={_vwl_info.get('checked')} candidates={_vwl_info.get('candidates')} skipped_short={_vwl_info.get('skipped_short')} errors={_vwl_info.get('errors')}")
    except Exception as e:
        print('vwap_mr_sens_long: error ('+type(e).__name__+')')
    try:
        _kl_cands,_kl_info=research_papers.live_kline_long_candidates(ROOT,marketdata,scan_symbols,int(time.time()*1000),_pub_settings['research_papers'])
        probe_candidates.extend(_kl_cands)
        print(f"kline_live_long: status={_kl_info.get('status')} symbols={_kl_info.get('symbols')} checked={_kl_info.get('checked')} c9={_kl_info.get('c9_candidates')} c8={_kl_info.get('c8_candidates')} errors={_kl_info.get('errors')}")
    except Exception as e:
        print('kline_live_long: error ('+type(e).__name__+')')
    try:
        _bes_cands,_bes_info=research_papers.live_btc_eth_sol_candidates(ROOT,marketdata,scan_symbols,int(time.time()*1000),_pub_settings['research_papers'])
        probe_candidates.extend(_bes_cands)
        print(f"btc_eth_sol_live: status={_bes_info.get('status')} symbols={_bes_info.get('symbols')} checked={_bes_info.get('checked')} mr={_bes_info.get('mr_candidates')} c7={_bes_info.get('c7_candidates')} errors={_bes_info.get('errors')}")
    except Exception as e:
        print('btc_eth_sol_live: error ('+type(e).__name__+')')
    # Evaluate previously sampled OI at the last completed hourly close.
    # Today's API response must NEVER be retroactively applied to older bars.
    oi_info={'status':'POINT_IN_TIME_PAPER_RESEARCH','sampled':0,'errors':[],
             'note':'OI counts contracts, not identifiable whales or trade direction'}
    for sym in scan_symbols:
        if sym not in OI_CORE:continue
        selected,checks=oi_evaluate(sym,marketdata,state,research_make_candidate)
        selected,_skipped=quarantine_filter(selected)
        probe_candidates.extend(selected)
        for model,status in checks.items():
            probe_diagnostics.setdefault(model,[]).append(status)
    # Collect fresh observations for FUTURE candles, rate limit 1/s/IP.
    oi_targets=[sym for sym in OI_CORE if sym in scan_symbols]
    if oi_targets:
        oi_cursor=int(state.get('oi_rotation_cursor',0))%len(oi_targets)
        oi_targets=[oi_targets[(oi_cursor+i)%len(oi_targets)]
                    for i in range(min(5,len(oi_targets)))]
        state['oi_rotation_cursor']=(oi_cursor+len(oi_targets))%len(OI_CORE)
    for i,sym in enumerate(oi_targets):
        if i:time.sleep(1.1)
        try:
            doc=http_json('https://open-api.bingx.com/openApi/swap/v2/quote/openInterest',
                          {'symbol':sym+'-USDT'})
            sample=oi_parse(doc,sym,int(time.time()*1000))
            if oi_record(state,sym,sample,int(time.time()*1000)):
                oi_info['sampled']+=1
        except Exception as exc:
            oi_info['errors'].append(sym+': '+type(exc).__name__+': '+str(exc)[:100])
    # Batch public premiumIndex; snapshots first become eligible on FUTURE
    # signal closes, never on the candle that already closed before sampling.
    smr_info={'status':'DERIVATIVES_COLLECTION_UNVERIFIED',
              'source':'BingX','snapshot_count':0,'failure':None}
    try:
        premium_doc=http_json(SMR_FUNDING_ENDPOINT)
        funding_observed_ms=int(time.time()*1000)
        smr_info['source_diagnostics']=smr_premium_diagnostics(
            premium_doc,funding_observed_ms,symbols=SMR_CORE)
        premium_snap=smr_parse_premium(premium_doc,funding_observed_ms,
                                       symbols=SMR_CORE)
        new_samples=smr_record_funding(state,premium_snap,funding_observed_ms)
        smr_info.update(status='BINGX_PUBLIC_PREMIUM_SAMPLED' if new_samples else
                        'NO_VALID_PREMIUM_SAMPLES',snapshot_count=new_samples)
    except Exception as exc:
        smr_info.update(status='PREMIUM_INDEX_UNAVAILABLE',
                        failure=type(exc).__name__+': '+str(exc)[:100])
    # OI candidates were appended before newly sampled OI, avoiding lookahead.
    probe_candidates,_skipped=quarantine_filter(probe_candidates)
    paper_candidates.extend(probe_candidates)
    # Only genuinely REGISTERED prospective PAPER candidates can generate
    # research notifications; skip premature/duplicate/unfillable setups.
    probe_ids={f"{z['symbol']}:{z['frame']}:{z['strategy']}:{z['signal_open_ms']}"
               for z in probe_candidates}
    strategy_checks.append({'strategy':'ADDITIONAL_RESEARCH_PROBES',
                            'status':'SCREENING_PROSPECTIVE_ONLY',
                            'models':len(probe_diagnostics),
                            'candidates_proposed':len(probe_candidates),
                            'diagnostics':{name:{
                                status:statuses.count(status)
                                for status in set(statuses)}
                                for name,statuses in probe_diagnostics.items()}})
    # Two previously frozen research candidates. Keep them distinct from
    # experimental strategies and from account-verified LIVE positions.
    try:
        rank=json.loads((ROOT/'cmc_rank_snapshot.json').read_text(encoding='utf-8'))
        timestamp=rank.get('known_after_ms',0)
        valid_cmc=isinstance(timestamp,int) and 0<=now_ms-timestamp<=10*86400000
        if not valid_cmc:
            strategy_checks.append({'strategy':'KASKAD_SHORT_1H','status':'UNVERIFIED_CMC_RANK_STALE',
                                    'snapshot':rank.get('snapshot_date')})
            key='SYSTEM:CMC_RANK_EXPIRED:'+str(rank.get('snapshot_date'))
            if key not in state['notified']:
                notifications.append((key,'⚠️ KASKAD SHORT 1H на паузе: архивный рейтинг CMC '
                                      +str(rank.get('snapshot_date'))+
                                      ' старше допустимых 10 суток. Новые PAPER сигналы без обновления рейтинга не выдаются.'))
        elif not all((s,'1h') in marketdata for s in ('BTC',)) or not all((s,'4h') in marketdata for s in ('BTC','ETH')):
            strategy_checks.append({'strategy':'KASKAD_SHORT_1H','status':'UNVERIFIED_NATIVE_BINGX'})
        else:
            native_alts=[v for v in ALT_UNIVERSE if (v,'1h') in marketdata]
            unavailable_alts=[v for v in ALT_UNIVERSE if (v,'1h') not in marketdata]
            k=kaskad_short_1h(marketdata,rank)
            strategy_checks.append({'strategy':'KASKAD_SHORT_1H',
                                    'status':'PAPER_CANDIDATE' if k else ('PARTIAL_DATA' if unavailable_alts else 'NO_QUALIFYING_ENTRY'),
                                    'native_alts':len(native_alts),'missing_native_alts':unavailable_alts,
                                    'last_btc_1h_close':datetime.fromtimestamp((marketdata[('BTC','1h')][-1]['t']+FRAMES['1h'])/1000,timezone.utc).isoformat(),
                                    'rank_snapshot':rank.get('snapshot_date')})
            if k and k['take']>0:
                paper_candidates.append({
                    'symbol':k['symbol'],'frame':'1h','source':'BingX',
                    'strategy':'KASKAD_SHORT_1H','side':'SHORT',
                    'signal_open_ms':k['bar_open_ms'],
                    'reference_close':k['signal_close_reference'],
                    'stop':k['stop'],'take':k['take']})
                qty=paper_position(k['signal_close_reference'],k['stop'],'SHORT')
                t=datetime.fromtimestamp(k['bar_close_ms']/1000,timezone.utc).isoformat()
                key=f"{k['symbol']}:1h:{k['rule']}:{k['bar_open_ms']}"
                msg=(f"BINGX PAPER — KASKAD SHORT 1H\\n"
                     f"{k['symbol']}USDT | свеча {t}\\n"
                     f"Close reference {k['signal_close_reference']}; SL {k['stop']}; TP {k['take']} (1.5R)\\n"
                     f"CMC rank {k['cmc_snapshot']} | условный риск {qty['paper_risk_budget_usdt'] if qty else '-'} USDT\\n"
                     "Вход только на следующей свече, цена/стоп требуют пересчёта. НЕ LIVE. "
                     "Проверить свободный риск BTC/ETH/SOL и реальную ликвидность.")
                if key not in state['notified']:notifications.append((key,msg))
                strategy_checks[-1]['candidate']={k0:v0 for k0,v0 in k.items()}
    except Exception as ex:
        strategy_checks.append({'strategy':'KASKAD_SHORT_1H','status':'CHECK_ERROR',
                                'reason':f'{type(ex).__name__}:{str(ex)[:130]}'})

    # BingX-native replacement requested by user. NOT the originally
    # backtested Binance_proxy candidate; historical edge must be rechecked.
    do_reversal=os.getenv('GITHUB_EVENT_NAME')=='push' or now_ms%FRAMES['4h'] < 55*60000
    if 'REVERSAL_LONG_4H_BINGX' in DISABLED_STRATEGIES:
        strategy_checks.append({'strategy':'REVERSAL_LONG_4H_BINGX',
                                'status':quarantine_status('REVERSAL_LONG_4H_BINGX')})
    elif do_reversal:
        try:
            bbtc=marketdata.get(('BTC','4h'))
            if not bbtc or len(bbtc)<280:
                raise ValueError('native BingX BTC 4h requires >=280 continuous bars')
            ready=0;unavailable=[];candidates=[]
            for a_sym in ALT_UNIVERSE:
                a_bars=marketdata.get((a_sym,'4h'))
                if not a_bars or len(a_bars)<280:
                    unavailable.append(a_sym+':BingX native 4h unavailable/short');continue
                try:
                    ready+=1
                    candidate=reversal_long_4h(a_bars,bbtc)
                    if not candidate:continue
                    candidates.append((a_sym,candidate))
                except Exception as ex:
                    unavailable.append(a_sym+':'+type(ex).__name__+':'+str(ex)[:55])
            strategy_checks.append({'strategy':'REVERSAL_LONG_4H_BINGX',
                                    'status':'BINGX_PAPER_RETEST' if candidates else
                                             ('PARTIAL_DATA' if unavailable else 'NO_QUALIFYING_ENTRY'),
                                    'source':'BingX','backtest_status':'RETEST_COMPLETED_NOT_LIVE:VALID_NEGATIVE_STRESS_PF_0.970',
                                    'checked_alts':ready, 'unavailable':unavailable[:18],
                                    'candidates':[{'symbol':a,**z} for a,z in candidates]})
            for a_sym,z in candidates:
                paper_candidates.append({
                    'symbol':a_sym,'frame':'4h','source':'BingX',
                    'strategy':'REVERSAL_LONG_4H_BINGX','side':'LONG',
                    'signal_open_ms':z['bar_open_ms'],
                    'reference_close':(z['take']+2*z['stop'])/3,
                    'stop':z['stop'],'take':z['take']})
                k=f"{a_sym}:4h:REVERSAL_LONG_4H_BINGX:{z['bar_open_ms']}"
                entry_ref=(z['take']+2*z['stop'])/3
                risk=paper_position(entry_ref,z['stop'],'LONG')
                t=datetime.fromtimestamp(z['bar_close_ms']/1000,timezone.utc).isoformat()
                msg=(f"BINGX PAPER RETEST — REVERSAL LONG 4H\\n"
                     f"{a_sym}USDT | 4H закрытие {t}\\n"
                     f"Цена закрытия {entry_ref}; ориентир SL {z['stop']}; TP {z['take']} (2R)\\n"
                     f"Условный риск {risk['paper_risk_budget_usdt'] if risk else '-'} USDT. "
                     "Нативный BingX ретест: PF 1.085, стресс PF 0.970, VALID отрицательный. Только PAPER, НЕ LIVE.")
                if k not in state['notified']: notifications.append((k,msg))
        except Exception as ex:
            strategy_checks.append({'strategy':'REVERSAL_LONG_4H_BINGX',
                                    'status':'UNVERIFIED_NATIVE_BINGX',
                                    'reason':f'{type(ex).__name__}:{str(ex)[:130]}'})
    else:
        strategy_checks.append({'strategy':'REVERSAL_LONG_4H_BINGX',
                                'status':'WAITING_NEXT_4H_CLOSE','source':'BingX'})

    # Advance old paper positions first. Register new signals AFTER that:
    # no same-signal-candle fills, only next fully closed native BingX bars.
    try:
        paper_state=json.loads(PAPER_LOG_PATH.read_text(encoding='utf-8'))
        if not isinstance(paper_state.get('trades'),list):
            raise ValueError('bad paper journal schema')
    except FileNotFoundError:
        paper_state={'schema_version':1,'trades':[]}
    paper_advance(paper_state,marketdata)
    strategy_lab_report = strategy_lab_update(ROOT, marketdata, int(time.time()*1000))
    # Fail-closed last gate across ALL signal origins, AFTER old PAPER advances.
    # The previous pending/open trade lifecycle and history are NOT changed.
    paper_candidates,blocked_new_paper=quarantine_filter(paper_candidates)
    # PUBLIC VERSION: register only allowlisted models in the main paper journal.
    paper_candidates=[c for c in paper_candidates if c.get('strategy') in PUBLIC_ACTIVE]
    # New registrations only; previously pending/open journal rows keep their targets.
    paper_candidates = [with_full_stop_policy(c) for c in paper_candidates]
    # Signal-time native closed 4H regime: fail-closed PRIMARY selection.
    # Preserve raw PAPER hypotheses as separate research baseline.
    regime_blocked_ids=set()
    regime_cycle={'PRIMARY_PASS':0,'RESEARCH_ONLY':0}
    for c in paper_candidates:
        gate=gate_regime_candidate(c,marketdata)
        c['market_regime_gate']=gate
        regime_cycle[gate['status']]+=1
        if not gate['primary_eligible']:
            regime_blocked_ids.add(
                f"{c['symbol']}:{c['frame']}:{c['strategy']}:{c['signal_open_ms']}")
    # Never record a fictitious next-bar open that predates recognition.
    # All NEW PAPER candidates are locked to the first future bar opening
    # after this exact timestamp; historical legacy trades stay labelled.
    observed_paper_ms=int(time.time()*1000)
    paper_new=0
    newly_registered_probes=[]
    newly_registered_paper=[]
    registration_rows = []
    for c in paper_candidates:
        audit = {}
        registered = paper_register(paper_state, {**c, 'registered_at_ms': observed_paper_ms}, audit=audit)
        close_ms = c['signal_open_ms'] + FRAMES[c['frame']]
        registration_rows.append({
            'id': f"{c['symbol']}:{c['frame']}:{c['strategy']}:{c['signal_open_ms']}",
            'reason': audit['reason'], 'registered': registered,
            'signal_close_ms': close_ms, 'observed_ms': observed_paper_ms,
            'delay_sec': round((observed_paper_ms-close_ms)/1000, 3),
            'window_sec': FRAMES[c['frame']]/1000,
            'primary_eligible': c['market_regime_gate']['primary_eligible']})
        if registered:
            paper_new+=1
            newly_registered_paper.append(c)
            ident=f"{c['symbol']}:{c['frame']}:{c['strategy']}:{c['signal_open_ms']}"
            if ident in probe_ids and c['market_regime_gate']['primary_eligible']:
                newly_registered_probes.append(c)
    # One readable Telegram message per cycle for fresh PAPER registrations.
    # Unlike the previous notification, this means the candidate actually
    # made it into the journal after timestamp + price validation.
    if newly_registered_probes:
        notice=prepare_paper_notice(newly_registered_probes)
        if notice and notice[0] not in state['notified']:
            notifications.append(notice)
    # Research-only scoreboard: paper net_r ALREADY includes fee and slippage.
    # Do not subtract transaction costs twice.
    tournament_trades=[
        {'strategy':t.get('strategy'),'realized_r':t.get('net_r'),
         'closed_at_ms':t.get('exit_ms')}
        for t in paper_state.get('trades',[])
        if isinstance(t,dict) and t.get('status')=='closed'
    ]
    tournament_report=tournament_score_trades(tournament_trades)
    # Native closed BingX 4H only. Daily series not collected by this scanner:
    # explicitly UNKNOWN instead of substituting a different timeframe.
    def _v4_closes(symbol,frame):
        bars=marketdata.get((symbol,frame),[])
        return [bar['c'] for bar in bars if isinstance(bar,dict) and
                isinstance(bar.get('c'),(int,float))]
    v4_report=v4_regime_evaluate(
        _v4_closes('BTC','4h'),[],_v4_closes('ETH','4h'),[],
        _v4_closes('BTC','4h'))
    v4_report['coverage_note']='BTC_AND_ETH_4H_NATIVE_ONLY_1D_AND_ALT_SYMBOL_REGIMES_NOT_YET_CONNECTED'
    v4_report['symbol_view']='BTC_ONLY_RESEARCH_REFERENCE'
    paper_report=paper_summary(paper_state)
    PAPER_LOG_PATH.write_text(
        json.dumps(paper_state,indent=2,ensure_ascii=False)+'\n',
        encoding='utf-8')

    # Four frozen 4H research strategies. Only native BingX completed 4H
    # candles and last completed BTC 4H trend; no inferred LIVE orders.
    try:
        top_log=json.loads(TOP_TRADER_LOG_PATH.read_text(encoding='utf-8'))
        if not isinstance(top_log.get('trades'),list):
            raise ValueError('malformed top trader paper log')
    except FileNotFoundError:
        top_log={'schema_version':1,'trades':[]}
    top_advance(top_log,marketdata)
    top_btc=marketdata.get(('BTC','4h'))
    top_btc_regime=btc_regime(top_btc)
    top_new=[]
    for sym in scan_symbols:
        bars=marketdata.get((sym,'4h'))
        if not bars:continue
        for setup in top_candidates(sym,bars,top_btc,now_ms):
            if setup.get('strategy') in DISABLED_STRATEGIES or setup.get('strategy') not in PUBLIC_ACTIVE:continue
            if top_register(top_log,setup):
                top_new.append(setup)
    top_report=top_summary(top_log)
    TOP_TRADER_LOG_PATH.write_text(
        json.dumps(top_log,ensure_ascii=False,indent=2)+chr(10),
        encoding='utf-8')
    # Notify once when 30 completed model trades trigger a HUMAN review.
    # Positive PAPER PnL never authorizes real exchange orders or 2-4% risk.
    for model,score in top_report.items():
        if score['closed']<30:continue
        review_key=f'TOP_REVIEW_30:{model}'
        if review_key in state['notified']:continue
        result=score['review_gate']
        msg=chr(10).join([
            f'📊 PAPER 30 сделок · {model}',
            f'Закрыто: {score["closed"]}, R(20 б.п.): {score["total_r_20bp"]}',
            f'R(50 б.п.): {score["total_r_50bp"]}; PF(20): {score["pf_20bp"]}',
            f'Просадка (закрытые сделки): {score["max_closed_dd_r_20bp"]}R',
            f'Статус: {result}.',
            'РЕАЛ НЕ ВКЛЮЧЁН. Нужны независимая проверка,',
            'полный риск корзины, баланс, funding и отдельное решение.',
            'Автоматический риск 2–4% запрещён.'
        ])
        notifications.append((review_key,msg))

    # Send at most 4 messages per completed 4H bar (one per strategy).
    # No TP is promised on Turtle: only stop + delayed channel exit.
    for model in TOP_MODELS:
        active=[z for z in top_new if z['strategy']==model]
        if not active:continue
        close_time=datetime.fromtimestamp(
            active[0]['signal_close_ms']/1000,timezone.utc).isoformat()
        lines=[f'🧪 BINGX PAPER 4H · {model}',
               f'Завершённая свеча: {close_time}',
               f'BTC режим: {active[0]["regime_at_signal"]}',
               f'Найдено кандидатов: {len(active)}; реальные ордера ВЫКЛЮЧЕНЫ.']
        for z in active[:10]:
            lines.append(f'{z["symbol"]}USDT {z["side"]} | close {z["signal_close"]:.8g} | '
                         f'ориентир SL {z["stop"]:.8g}; вход — next 4H open.')
        if len(active)>10:
            lines.append(f'Ещё {len(active)-10} в журнале GitHub.')
        lines.append('Стоп/TP пересчитываются по открытию следующей свечи; '
                     'для Turtle TP нет, выход по каналу. '
                     'Только PAPER. Риск существующих BTC/ETH/TRX позиций неизвестен.')
        key=f'TOP_4H:{model}:{active[0]["signal_open_ms"]}'
        if key not in state['notified']:
            notifications.append((key,chr(10).join(lines)))

    # Execution research. Best bid/ask and ±0.5% visible depth are live
    # snapshots, never evidence of passive limit order fills.
    # BingX depth endpoint guidance: at most one call per second per IP.
    depth_books={}
    # Books for existing high-priority models, plus up to six fresh symbols
    # with PAPER signals. These are current observations, NOT historic fills.
    extra_depth=[]
    for candidate in sorted(paper_candidates, key=lambda c: 0 if (
            c.get('strategy') in DIRECTIONAL_LONGS and long_gate(c,marketdata)['allowed']) or (
            c.get('strategy') in DIRECTIONAL_SHORTS and c.get('market_regime_gate',{}).get('primary_eligible')) else 1):
        sym=candidate.get('symbol')
        if sym and sym not in DEPTH_SYMBOLS and sym not in extra_depth:
            extra_depth.append(sym)
        if len(extra_depth)>=6:break
    depth_targets=list(DEPTH_SYMBOLS)+extra_depth
    execution_lab_path=ROOT/'strategy_lab_log.json'
    execution_lab=json.loads(execution_lab_path.read_text(encoding='utf-8')) if execution_lab_path.exists() else {'trades':[]}
    execution_fresh=vwap_execution_sources(execution_lab,now_ms,int(time.time()*1000))
    execution_extra=[]
    for row in execution_fresh:
        if row['symbol'] not in depth_targets and row['symbol'] not in execution_extra:
            execution_extra.append(row['symbol'])
        if len(execution_extra)>=3:break
    quote_doc=vwap_quote.load(ROOT)
    depth_targets+=execution_extra
    depth_targets+=sorted(vwap_quote.due_symbols(quote_doc,int(time.time()*1000))-set(depth_targets))
    for index,symbol in enumerate(depth_targets):
        if index: time.sleep(1.1)
        depth_books[symbol]=depth_sample(symbol,http_json,int(time.time()*1000))
    vwap_quote.update(ROOT,quote_doc,execution_fresh,marketdata,depth_books,int(time.time()*1000))
    vwap_execution_report=vwap_execution_update(ROOT,execution_lab,marketdata,depth_books,
        now_ms,int(time.time()*1000))
    selection_report=screen_paper_signals(
        paper_candidates,marketdata,depth_books,paper_state,int(time.time()*1000),
        radar_state=state)
    # Append observation-time screen records once per candidate. The original
    # unfiltered PAPER trades are kept as a benchmark; screening cannot rewrite
    # their entry/exit or claim knowledge of next-open fills.
    try:
        historical=json.loads(SCREEN_LOG_PATH.read_text(encoding='utf-8'))
        if not isinstance(historical.get('records'),list):raise ValueError('bad history')
    except (OSError,ValueError):
        historical={'schema_version':1,'records':[]}
    known={row['id'] for row in historical['records'] if isinstance(row,dict) and 'id' in row}
    newly_screen_ids={row['id'] for row in selection_report['all']
                      if row['id'] not in known}
    newly_registered_ids={
        z['symbol']+':'+z['frame']+':'+z['strategy']+':'+str(z['signal_open_ms'])
        for z in paper_candidates
        if any(r['id']==z['symbol']+':'+z['frame']+':'+z['strategy']+':'+str(z['signal_open_ms'])
               and r.get('registered_at_ms')==observed_paper_ms
               for r in paper_state.get('trades',[]))
    }
    new_count=0
    for row in selection_report['all']:
        if row['id'] not in known:
            historical['records'].append(row)
            known.add(row['id'])
            new_count+=1
    historical['records']=historical['records'][-3000:]
    historical['schema_note']='Observation after candle close; public book is NOT next-open execution evidence'
    SCREEN_LOG_PATH.write_text(
        json.dumps(historical,ensure_ascii=False,indent=2)+chr(10),encoding='utf-8')
    registration_report = save_registration_cycle(ROOT, registration_rows, observed_paper_ms)
    # One compact read-only alert when a NEW, registered PAPER candidate
    # meets every frozen council gate. Never implies a real order or fill.
    council_new_pass=[z for z in selection_report['all']
                      if z['id'] in newly_registered_ids
                      and z['id'] in newly_screen_ids
                      and z['market_regime_gate']['primary_eligible']
                      and z['six_role_council']['status']=='PAPER_PASS']
    if council_new_pass:
        key='COUNCIL_PASS:'+str(council_new_pass[0]['id'])+':'+str(len(council_new_pass))
        if key not in state['notified']:
            msg='\\n'.join([
                '🧪 SIX-ROLE COUNCIL · PAPER PASS',
                f'Новых прошедших: {len(council_new_pass)}',
                *[f"{z['symbol']} {z['strategy']} {z['side']}"
                  for z in council_new_pass[:4]],
                'НЕ реальные ордера. Доходность не доказана.',
                'Вход только в исходном будущем PAPER-журнале.'])
            notifications.append((key,msg))
    # Model-pilot is an isolated 1%/2%-total forward shadow portfolio.
    # Only new first-screened, registered raw entries may reserve capacity.
    # Raw PAPER research is never modified, and no exchange API is called.
    pilot_fresh=[z for z in selection_report['all']
                 if z['id'] in newly_screen_ids and z['id'] in newly_registered_ids
                 and z['market_regime_gate']['primary_eligible']]
    portfolio_pilot_report=paper_portfolio_update(
        state,paper_state,[],int(time.time()*1000))
    portfolio_pilot_report['new_entries_route']='directional_paper_portfolio_v1'
    council_paper=council_journal_update(ROOT,paper_state,pilot_fresh,marketdata)
    selection_lab_report=selection_lab_update(
        state,paper_state,pilot_fresh,int(time.time()*1000),archive_council=False,
        council_paper=council_paper)
    selection_lab_report['arms']['COUNCIL_V3_NO_PRIMARY']=council_no_primary_update(
        ROOT,state,paper_state,
        [s for s in selection_report['all'] if s['id'] in newly_screen_ids and s['id'] in newly_registered_ids],
        marketdata,int(time.time()*1000))
    directional_report=directional_update(state,paper_state,
        [z for z in selection_report['all'] if z['id'] in newly_screen_ids and z['id'] in newly_registered_ids],
        marketdata,int(time.time()*1000))
    long_funnel_report=long_funnel.report(state,paper_state,registration_rows,newly_screen_ids)
    v2_v3_comparison_report=v2_v3_comparison_update(state,paper_state,pilot_fresh)
    edge_hypotheses_report=update_edge_hypotheses(
        state,paper_state,pilot_fresh,marketdata,depth_books,int(time.time()*1000))
    bounce_capacity_report=bounce_capacity_update(
        state,paper_state,pilot_fresh,int(time.time()*1000))
    selection_report['new_observations']=new_count
    selection_report['history_records']=len(historical['records'])
    selection_report['book_sampled_symbols']=depth_targets
    cohort_report=evaluate_signal_cohorts(historical,paper_state)
    selection_report['top_candidates']=selection_report.pop('all')[:20]
    try:
        depth_history=json.loads(BOOK_HISTORY_PATH.read_text(encoding='utf-8'))
    except (OSError,ValueError):
        depth_history={'snapshots':[]}
    depth_history=depth_update_history(depth_history,depth_books,int(time.time()*1000))
    BOOK_HISTORY_PATH.write_text(
        json.dumps(depth_history,indent=2,ensure_ascii=False)+chr(10),encoding='utf-8')
    depth_report=depth_summary(depth_history)
    near_quality=near_quality_gate(depth_books.get('NEAR'))

    # Paper limit trap is separate from immediate-entry signal journal.
    # A setup becomes a pending hypothetical buy-limit; fill/expiry are
    # resolved only from later completed native BingX hourly candles.
    try:
        trap_state=json.loads(TRAP_LOG_PATH.read_text(encoding='utf-8'))
        if not isinstance(trap_state.get('trades'),list):
            raise ValueError('bad trap log schema')
    except FileNotFoundError:
        trap_state={'schema_version':1,'trades':[]}
    trap_advance(trap_state,marketdata)
    near_bars=marketdata.get(('NEAR','1h'))
    trap_setup=near_trap_candidate('NEAR',near_bars) if near_bars else None
    if trap_setup:
        # Record conditions seen at detection time. Never infer a maker fill
        # from one snapshot or from the hourly OHLC wick.
        book=depth_books.get('NEAR',{})
        trap_setup['book_quality_at_signal']=near_quality
        trap_setup['spread_bps_at_signal']=book.get('spread_bps')
        trap_setup['bid_depth_0_5pct_usdt_at_signal']=book.get('bid_depth_within_0_5pct_usdt')
        trap_setup['ask_depth_0_5pct_usdt_at_signal']=book.get('ask_depth_within_0_5pct_usdt')
        trap_setup['book_observed_utc']=book.get('observed_utc')
        trap_setup['fill_quality_note']='One snapshot cannot measure future passive fill probability'
    if trap_setup and trap_setup.get('strategy') not in PUBLIC_ACTIVE:trap_setup=None  # PUBLIC VERSION allowlist
    trap_new=trap_register(trap_state,trap_setup)
    if trap_new:
        t=datetime.fromtimestamp((trap_setup['signal_open_ms']+FRAMES['1h'])/1000,timezone.utc).isoformat()
        key=trap_state['trades'][-1]['id']
        msg=chr(10).join([
            '🧪 BingX PAPER · NEARUSDT LONG LIMIT',
            'Причина: первый пролив −10% за 72 часа',
            f'Закрытие сигнала: {t}',
            f'Buy-limit: {trap_setup["limit"]:.6g} USDT',
            f'Stop: {trap_setup["stop"]:.6g} | TP: {trap_setup["take"]:.6g} (1.5R)',
            'Срок действия: 3 закрытые 1H свечи; далее отмена.',
            f'Спред BingX (снимок): {trap_setup["spread_bps_at_signal"]} б.п.',
            f'Качество стакана: {near_quality} — это не доказательство исполнения.',
            'Только модель на бумаге: заявка на бирже НЕ размещена.'])
        if key not in state['notified']:
            notifications.append((key,msg))
    # Connect virtual touches to observed public book spread/depth where timestamps allow.
    audit_near_execution(trap_state,depth_history,int(time.time()*1000))
    trap_execution_report=near_execution_summary(trap_state)
    trap_report=trap_summary(trap_state)
    TRAP_LOG_PATH.write_text(json.dumps(trap_state,indent=2,ensure_ascii=False)+chr(10),encoding='utf-8')

    # Auditable inventory: no strategy can disappear from the dashboard.
    # Missing original historical rules are explicit NOT_CHECKED, not zero signals.
    # Four independent research arms. Registration of 4h outcome controls
    # uses only the latest already-closed hourly bar, no look-ahead.
    alpha_lab_report=alpha_lab_evaluate(
        marketdata,paper_state,state,int(time.time()*1000))
    research_checkpoints_report=build_research_checkpoints(
        state,paper_state,alpha_lab_report)
    readiness_report=profitable_models_readiness(
        research_checkpoints_report,selection_lab_report,bounce_capacity_report)
    coverage=strategy_coverage_report(
        marketdata,snapshots,paper_state,top_report,trap_report,
        strategy_checks,probe_diagnostics)
    # Only ONE Telegram WATCH digest per hour, not one message per coin.
    # Revalidate liquidity if the scan took too long or the early ticker call
    # failed; never use a stale book snapshot for the digest.
    if ((crash_by_symbol or state.get('crash_digest_pending')) and
            (not crash_tickers or
             int(time.time()*1000)-ticker_observed_ms>8*60*1000)):
        try:
            refreshed_at=int(time.time()*1000)
            ticker_doc=http_json(CRASH_TICKER_URL)
            crash_tickers=parse_crash_tickers(ticker_doc,refreshed_at)
            crash_ticker_info={'status':'NATIVE_BINGX_VALIDATED_REFETCHED',
                               'valid_symbols':len(crash_tickers),
                               'price_change_24h_available':sum(
                                   x.get('price_change_24h_pct') is not None
                                   for x in crash_tickers.values()),
                               'observed_utc':datetime.fromtimestamp(
                                   refreshed_at/1000,timezone.utc).isoformat()}
        except Exception as exc:
            crash_tickers={}
            crash_ticker_info={'status':'UNAVAILABLE_WATCH_DIGEST_HELD',
                               'valid_symbols':0,
                               'error':type(exc).__name__+':'+str(exc)[:120]}
    digest_notification,digest_report=prepare_crash_digest(
        crash_by_symbol,state,int(time.time()*1000),crash_tickers)
    if digest_notification:
        notifications.append(digest_notification)
    digest_report['ticker']=crash_ticker_info
    state.setdefault('crash_alerts',{})
    notified=0; failed=[]; telegram_test_sent_now=False
    # First connected run sends one diagnostic message, even without trade signals.
    # This is not a market signal. Persist success to state.json to avoid repetition.
    if os.getenv('TELEGRAM_BOT_TOKEN','').strip() and os.getenv('TELEGRAM_CHAT_ID','').strip() and not state.get('telegram_test_sent') and os.getenv('SIGNAL_SKIP_TELEGRAM_CONNECTION_TEST') != '1':
        try:
            if telegram("✅ Signal 2.0: тест связи Telegram успешен. GitHub-сканер работает; это НЕ торговый сигнал."):
                state['telegram_test_sent']=True
                telegram_test_sent_now=True
                print("Telegram first-run test: sent")
        except Exception as e:
            failed.append(f'TELEGRAM_TEST_FAILED: {type(e).__name__}: {str(e)[:110]}')
            print("Telegram first-run test: failed")
    # Do not record signal as sent unless Telegram successfully confirms delivery.
    lab_path=ROOT/'strategy_lab_log.json'
    lab_for_profit=json.loads(lab_path.read_text(encoding='utf-8')) if lab_path.exists() else {'trades':[]}
    # PUBLIC VERSION: the original multi-model Telegram pipeline (profit signals, VWAP quotes,
    # watch digests, ...) is replaced by public_signals.prepare: allowlisted models only,
    # BTC-4H-regime and min-stop filters, position sizing and a daily loss guard.
    # PUBLIC: READ-ONLY аккаунт BingX (только подписанные GET по allowlist; данные только в памяти, в лог — лишь статус)
    _pub_s2=public_signals.load_settings(ROOT)
    _acct=bingx_account.snapshot(dict(_pub_s2['account'],watch_orders=bool((_pub_s2.get('position_watch') or {}).get('enabled',True)),peak_lookback_days=(int((_pub_s2.get('risk_stages') or {}).get('peak_lookback_days',30)) if (_pub_s2.get('risk_stages') or {}).get('enabled') else (int((_pub_s2.get('equity_tiers') or {}).get('peak_lookback_days',30)) if (_pub_s2.get('equity_tiers') or {}).get('enabled') else 0)),net_pnl_since=bool((_pub_s2.get('risk_stages') or {}).get('enabled'))),os.environ,int(time.time()*1000),report_days=public_signals.report_days_due(state,int(time.time()*1000),_pub_s2))
    public_signals.ACCOUNT=_acct
    print(bingx_account.status_line(_acct))
    try:
        _tg_cb=public_signals.poll_telegram_callbacks(state,os.environ)
        if _tg_cb.get('processed'):
            print(f"telegram_callbacks: processed={_tg_cb['processed']} action={_tg_cb.get('last_action')}")
    except Exception as e:
        print('telegram_callbacks: error ('+type(e).__name__+')')
    notifications,public_signals_report=public_signals.prepare(
        ROOT,paper_state,lab_for_profit,state,marketdata,int(time.time()*1000),
        contracts_payload=contracts)
    try:
        # Наблюдение за открытыми позициями (GET; алерты только в Telegram, ключи PRIVATE: не попадают в state; в лог — только счётчики)
        _pw_notes,_pw_info=position_watch.run(state,_acct,_pub_s2,http_json,os.environ,int(time.time()*1000),
                                              (state.get('public_signals') or {}).get('sent'))
        notifications.extend(_pw_notes)
        print(f"position_watch: positions_checked={_pw_info['positions_checked']} alerts={_pw_info['alerts']} orders={_pw_info['orders']}")
    except Exception as e:
        print('position_watch: error ('+type(e).__name__+')')
    try:
        notifications.extend(_liq_notes)
        print(f"liquidations: source={_liq_info.get('source')} coins_ok={_liq_info.get('coins_ok')}/{_liq_info.get('checked')} alerts={len(_liq_notes)} errors={_liq_info.get('errors')} model_candidates={_liq_cands}")
    except Exception as e:
        print('liquidations: error ('+type(e).__name__+')')
    try:
        _cs=cvd_provider.summary()
        print(f"cvd: klines_source={_cs.get('source')} ok={_cs.get('ok')}/{_cs.get('fetches')} errors={_cs.get('errors')}; trades={_cs.get('trades')}")
    except Exception as e:
        print('cvd: summary error ('+type(e).__name__+')')
    for key,msg in notifications:
        # Block raw entry alerts when the candidate is research-only.
        if key in regime_blocked_ids:
            continue
        try:
            if telegram(msg, reply_markup=public_signals.notification_reply_markup(key)):
                if not key.startswith('PRIVATE:'): state['notified'][key]=now_ms
                notified+=1
                if key.startswith('WATCH_DIGEST:'):
                    digest_report['delivered_symbols']=crash_digest_delivered(
                        state,int(time.time()*1000))
                    digest_report['status']='DELIVERED'
            else: failed.append('TELEGRAM_NOT_CONFIGURED')
        except Exception as e:failed.append(str(e)[:150])
    # limit state size; never purge recent 90 days
    threshold=now_ms-90*86400000
    state['notified']={k:v for k,v in state['notified'].items() if v>=threshold}
    STATE_PATH.write_text(json.dumps(state,indent=2,ensure_ascii=False)+'\n')
    # Observational intelligence only: never gates, scores, registers or executes trades.
    intelligence={'status':'NOT_AVAILABLE','trade_veto_enabled':False,
                  'whale_identity_verified':False,'exchange_flow_verified':False}
    intelligence_path=ROOT/'external_intelligence_latest.json'
    if intelligence_path.exists():
        try:
            external=json.loads(intelligence_path.read_text(encoding='utf-8'))
            intelligence={'status':'OBSERVATIONAL_ONLY',
                          'observed_at_utc':external.get('observed_at_utc'),
                          'source_statuses':{name:(external.get(name) or {}).get('status','UNKNOWN')
                              for name in ('news','bitcoin','ethereum','solana')},
                          'trade_veto_enabled':False,'whale_identity_verified':False,
                          'exchange_flow_verified':False,
                          'used_for_signal_scoring':False}
        except (OSError,ValueError,TypeError,AttributeError):
            intelligence['status']='INVALID_SNAPSHOT_FAIL_CLOSED'
    try:
        external_ledger=json.loads(EXTERNAL_COHORT_PATH.read_text(encoding='utf-8'))
    except (OSError,ValueError):
        external_ledger={'schema_version':1,'records':[]}
    registered_ids={t.get('id'):t for t in paper_state.get('trades',[])
                    if isinstance(t,dict)}
    fresh_trades=[]
    for c in newly_registered_paper:
        ident=f"{c['symbol']}:{c['frame']}:{c['strategy']}:{c['signal_open_ms']}"
        trade=registered_ids.get(ident)
        if trade: fresh_trades.append(trade)
    external_ledger,external_cohort_report=update_cohorts(
        external_ledger,fresh_trades,paper_state,intelligence,
        datetime.now(timezone.utc).isoformat())
    EXTERNAL_COHORT_PATH.write_text(json.dumps(external_ledger,indent=2,ensure_ascii=False)+'\n')
    registration_report['fetch_duration_sec'] = fetch_duration_sec
    registration_report['fetch_workers'] = 3
    status={'registration_audit': registration_report, 'generated_utc':datetime.now(timezone.utc).isoformat(),'market_data_only':True,'trading_enabled':False,
            'paper_target_policy': {'version': PAPER_TARGET_POLICY,
                'planned_reward_to_stop_ratio': FULL_STOP_REWARD_RATIO,
                'basis': 'MODELED_STOP_LOSS_INCLUDING_COSTS',
                'includes': ['fee', 'modeled_slippage', 'funding_reserve'],
                'funding_reserve_notional_pct': 100 * FUNDING_RESERVE,
                'funding_included': False, 'applies_to': 'NEW_MAIN_JOURNAL_REGISTRATIONS_ONLY',
                'old_positions_retargeted': False},
            'strategy_quarantine':{**quarantine_describe(),
              'blocked_candidates_last_safety_gate':blocked_new_paper,
              'new_disabled_model_signals_allowed':False},
            'scans_successful':len(snapshots),'scans_failed':len(warnings),
            'frames_not_checked_insufficient_native_history':len(immature_frames),
            'insufficient_native_history':immature_frames,
            'universe_coverage':universe_info,
            'external_intelligence_observation':intelligence,
            'external_intelligence_paper_cohorts':external_cohort_report,
            'crash_watch_digest':digest_report,
            'oi_research':oi_info,
            'smart_money_radar':{
                'status':'DERIVATIVES_RESEARCH_ACTIVE_ONCHAIN_NOT_CONNECTED',
                'version':SMR_VERSION,'derivatives':smr_info,
                'models':{name:paper_report.get(name,{'registered':0,'closed':0,
                            'win_rate_pct':None,'net_r':0}) for name in SMR_NAMES},
                'frozen_technical_cross_confirmation':True,
                'onchain_status':SMR_NO_CHAIN,
                'onchain_only_signals':'UNAVAILABLE_PROVIDER_NOT_CONNECTED',
                'three_source_confluence':'UNAVAILABLE_PROVIDER_NOT_CONNECTED',
                'live_enabled':False,'min_closed_per_model':30},
            'notifications_sent':notified,
            'notification_errors':list(sorted(set(failed))),'telegram_configured':bool(os.getenv('TELEGRAM_BOT_TOKEN','').strip() and os.getenv('TELEGRAM_CHAT_ID','').strip()),'telegram_test_sent_ever':bool(state.get('telegram_test_sent')),'telegram_test_sent_now':telegram_test_sent_now,'snapshots':snapshots,'failed':warnings,'strategy_checks':strategy_checks,'watch_followup_checks':watch_followup_checks,
            'paper_journal':paper_report,
            'active_paper_scoreboard':build_active_scoreboard(paper_state,PAPER_RULES),
             'market_regime_primary_gate':{
                 **summarize_regime_gate(paper_state),
                 'candidate_cycle_pre_registration':regime_cycle,
                 'raw_research_candidates_preserved':True,
                 'primary_selection_requires_three_aligned_native_4h':True},
            'paper_candidates_added_this_scan':paper_new,
            'bull_long_research':bull_long_report(paper_report,bull_long_cycle),
            'smc_research':{'status':'PROSPECTIVE_PAPER_ONLY',
                            'rule_version':SMC_VERSION,'native_timeframe':'15m',
                            'frozen_arms':list(SMC_NAMES),'target_closed_per_arm':30,
                            'live_enabled':False,'5m_enabled':False,
                            'models':{name:paper_report.get(name,{
                                'registered':0,'closed':0,'open':0,'pending':0,
                                'win_rate_pct':None,'net_r':0,
                                'closed_with_timestamped_future_entry':0})
                                for name in SMC_NAMES}},
            'portfolio_pilot_1_2pct':portfolio_pilot_report,
            'directional_paper_portfolio':directional_report,
            'long_funnel':long_funnel_report,
            'portfolio_selection_lab':selection_lab_report,
            'v2_v3_forward_comparison':v2_v3_comparison_report,
            'strategy_tournament':tournament_report,
            'market_regime_v4_research':v4_report,
            'bounce_capacity_forward':bounce_capacity_report,
            'edge_execution_hypotheses':edge_hypotheses_report,
            'research_checkpoints':research_checkpoints_report,
            'profitable_model_readiness':readiness_report,
            'six_role_council':{
                'version':COUNCIL_VERSION,'status':'FROZEN_PROSPECTIVE_SHADOW_ONLY',
                'roles':['SCOUT','NEWS','TECHNICAL_ANALYST','DEVILS_ADVOCATE',
                         'RISK_MANAGER','EXECUTION_AND_LOGGER'],
                'new_review_counts':selection_report['six_role_council_counts'],
                'cohort_comparison':cohort_report['six_role_council_comparison'],
                'raw_paper_unchanged':True,'news_feed_connected':False,
                'risk_settings_paper_only':{'normal_pct':1.0,
                    'conditional_max_pct':2.0,'assumed_equity_usdt':365.0,
                    'shadow_portfolio_total_stop_cap_pct':2.0,
                    'leverage_notional_cap_x':5,'live_risk_changed':False},
                'live_enabled':False},
            'strategy_quality':strategy_quality_report(paper_state),
            'signal_selection_audit':selection_report,
            'signal_cohort_comparison':cohort_report,
            'alpha_lab':alpha_lab_report,
            'signal_screen_history_file':'signal_screen_history.json',
            'strategy_coverage':coverage,
            'paper_journal_file':'paper_log.json',
            'top_traders_4h':{'btc_regime':('BULL' if top_btc_regime==1 else 'BEAR' if top_btc_regime==-1 else 'SIDEWAYS_OR_UNKNOWN'),
                              'scores':top_report,'new_setup_count':len(top_new),
                              'new_setups':[{'symbol':z['symbol'],'strategy':z['strategy'],
                                            'side':z['side'],'stop':z['stop'],
                                            'signal_close_ms':z['signal_close_ms']} for z in top_new],
                              'live_enabled':False,'target_closed_per_strategy':30},
            'top_trader_log_file':'top_trader_log.json',
            'trap_paper':trap_report,
            'trap_new_setup_this_scan':bool(trap_new),'trap_log_file':'trap_log.json',
            'trap_execution_audit':trap_execution_report,
            'execution_quality':{'observed_utc':datetime.now(timezone.utc).isoformat(),
                                 'books':depth_books,
                                 'summary_7d':depth_report,
                                 'near_limit_quality_gate':near_quality,
                                 'assumption_usdt':100,
                                 'maker_fill_probability':'NOT_MEASURABLE_FROM_SNAPSHOTS'},
            'market_quality_history_file':'market_quality_history.json'}
    status['strategy_lab'] = strategy_lab_report
    status['public_signals'] = public_signals_report
    try:
        import daily_breakout
        status['daily_breakout_paper']=daily_breakout.update(ROOT,http_json,int(time.time()*1000))
    except Exception as exc:
        status['daily_breakout_paper']={'error':str(exc)[:160]}
    status['vwap_execution_study']=vwap_execution_report
    status['diagnostics'] = write_scanner_diagnostics(ROOT,state,paper_state,status,int(time.time()*1000))
    LATEST_PATH.write_text(json.dumps(status,indent=2,ensure_ascii=False)+'\n')
    print(f"Scanned {len(snapshots)} frames, failed {len(warnings)}; alerts sent {notified}; Telegram {'configured' if os.getenv('TELEGRAM_BOT_TOKEN') and os.getenv('TELEGRAM_CHAT_ID') else 'NOT configured'}")
    if warnings:print('Data warnings:',[(w['symbol'],w['frame']) for w in warnings[:15]])
    if failed:print('Notification errors:',list(sorted(set(failed))))


if __name__=='__main__':main()
