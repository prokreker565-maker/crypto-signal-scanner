"""RESEARCH_PAPERS — три бумажные модели исследовательского бота (ТОЛЬКО paper, в Telegram не уходят).

Модели (логика 1:1 с /workspace/strategy-research: highwr.vwap_range, batch100 f101, cycle9_s2.retail_vs_trend):
* VWAP_RANGE_MR_SENS_1H_PAPER  — возврат к VWAP12 в боковике (ER72 < 0.1), вход по закрытию 1h-бара.
* MT_M1TREND_D1DIP_1D_PAPER    — 30д-тренд + дневной RSI(2): решение раз в сутки по закрытию бара 23:00 UTC.
* C9S2_RETAIL_VS_TREND_1H_PAPER — тренд (SMA720) + контртрендовая толпа (z лог-L/S глобальных аккаунтов Binance USDT-M).

Изоляция: собственный журнал research_paper_log.json (не paper_log.json), собственные кэши; в probe_candidates, grade,
risk, protection, Telegram ничего не отдаётся. Только публичные GET (BingX klines, Binance /futures/data). Никаких ордеров.
Сигналы считаются по закрытым 1h-барам BingX (исследование — Binance USDT-M); σ_дневная = std(pct_change 1h, 720 баров,
min 360) × √24 — как в коде исследования. Вход по ЗАКРЫТИЮ сигнального бара; оценка: внутрибарно по high/low (стоп первым,
гэп — по open), плюс «close-only» вариант (как в исследовании: выходы по закрытиям) на тех же входах.
"""
import csv
import datetime
import io
import json
import math
import os
import time
import urllib.error
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor

from pump_fade import parse_klines

H1 = 3_600_000
D1 = 24 * H1
KLINE = 'https://open-api.bingx.com/openApi/swap/v3/quote/klines'
LSR_PATH = '/futures/data/globalLongShortAccountRatio'
N_VWAP, N_DIP, N_C9 = 'VWAP_RANGE_MR_SENS_1H_PAPER', 'MT_M1TREND_D1DIP_1D_PAPER', 'C9S2_RETAIL_VS_TREND_1H_PAPER'
N_ASIA, N_OIF = 'C11S1_ASIA_VWAP_1H_PAPER', 'C12S2_MKT_OI_FLUSH_1H_PAPER'
N_WK, N_WHALE = 'C14S1_WK_OPEN_MAGNET_1H_PAPER', 'C14S2_TOP_ACCT_VS_POS_1H_PAPER'
N_WKREV = 'C18S1_WEEKEND_MOVE_REV_1H_PAPER'
N_VWAP_LIVE_LONG = 'VWAP_RANGE_MR_SENS_LONG_1H'
N_C9_CLIMAX_LIVE_LONG = 'C9S1_HOURNORM_CLIMAX_LONG_1H'
N_C8_WKND_LIVE_LONG = 'C8S1_WEEKEND_VWAP_LONG_1H'
MODELS = (N_VWAP, N_DIP, N_C9, N_ASIA, N_OIF, N_WK, N_WHALE, N_WKREV)
OI_PATH = '/futures/data/openInterestHist'
OI_FILE = 'research_oi_cache.json'
VISION_BASE = 'https://data.binance.vision/data/futures/um/daily/metrics'
WHALE_FILE = 'research_whale_skew_cache.json'
CORE11 = ['BTC', 'ETH', 'SOL', 'BNB', 'XRP', 'DOGE', 'ADA', 'AVAX', 'LINK', 'LTC', 'SUI']
LEDGER_FILE, BARS_FILE, LSR_FILE, SUMMARY_FILE = ('research_paper_log.json', 'research_bars_1h.json',
                                                   'research_lsr_cache.json', 'research_paper_latest.json')
DEFAULT = {
    'enabled': True,
    'core11': CORE11,
    'cache_bars': 800, 'bootstrap_bars': 1000, 'bootstrap_per_run': 30, 'workers': 3, 'pace_s': 0.15, 'time_budget_s': 90,
    'max_catchup_bars': 3, 'cost_a_each_side': 0.0007, 'cost_b_each_side': 0.0012,
    'vwap_range_mr_sens': {'enabled': True, 'vwap_bars': 12, 'z': 1.0, 'er_bars': 72, 'er_max': 0.1, 'sl_mult': 1.5,
                           'max_hold_bars': 48},
    'mt_m1trend_d1dip': {'enabled': True, 'ret_bars': 720, 'rsi_k': 10, 'hold_bars': 96, 'sl_sigma': 3.0, 'min_daily_chain': 20},
    'c9s2_retail_vs_trend': {'enabled': True, 'lookback': 720, 'lz': 1.0, 'pz': 0.0, 'tp_sigma': 1.5, 'sl_sigma': 1.5,
                             'max_hold_bars': 72, 'lsr_hosts': ['https://fapi.binance.com'], 'lsr_max_age_h': 48,
                             'vision_ffill_h': 48, 'lsr_warm_per_run': 12, 'lsr_budget_s': 60, 'lsr_keep': 760,
                             'lsr_pace_s': 0.1, 'vision_base': VISION_BASE, 'metrics_keep_days': 35,
                             'metrics_workers': 6, 'pub_hour_utc': 8},
    'c11s1_asia_vwap': {'enabled': True, 'vwap_bars': 24, 'z': 1.5, 'er_bars': 72, 'er_max': 0.3, 'tp_mult': 1.0, 'sl_mult': 1.5,
                        'entry_hour_max': 4, 'exit_hour': 8, 'max_hold_bars': 24},
    'c12s2_mkt_oi_flush': {'enabled': True, 'oi_hours': 24, 'oi_drop': 0.05, 'ret_z': 1.0, 'tp_sigma': 1.5, 'sl_sigma': 1.5,
                           'max_hold_bars': 72, 'oi_hosts': ['https://fapi.binance.com'], 'oi_keep': 120,
                           'oi_max_lag_h': 48, 'oi_pace_s': 0.1, 'vision_base': VISION_BASE, 'metrics_keep_days': 5,
                           'metrics_workers': 6, 'pub_hour_utc': 8},
    'c14s1_wk_open_magnet': {'enabled': True, 'z': 1.5, 'days': 'early', 'tp_mult': 0.7, 'sl_mult': 1.5, 'er_bars': 72,
                             'er_max': 9.0, 'after_hours': 6, 'max_hold_bars': 24},
    'c14s2_top_acct_vs_pos': {'enabled': True, 'dz': 1.5, 'pz': 1.5, 'sgn': 1, 'tp_sigma': 1.0, 'sl_sigma': 1.0,
                              'ret_hours': 24, 'z_window': 30, 'z_minp': 15, 'pub_hour_utc': 8, 'ffill_limit_h': 48,
                              'max_hold_bars': 48, 'vision_base': VISION_BASE, 'metrics_keep_days': 45,
                              'metrics_max_req_per_run': 180, 'metrics_budget_s': 30, 'metrics_workers': 6},
    # cycle18_s1.t4(k=2.0, xh=12, tpf=0.7): Пн 00–11 UTC, движение от закрытия бара Пт 20:00 UTC > 2·sigd → против движения
    'c18s1_weekend_move_rev': {'enabled': True, 'k': 2.0, 'xh': 12, 'tpf': 0.7, 'sl_move': 0.6, 'sl_sigma': 0.5,
                               'ref_ffill_bars': 60, 'max_hold_bars': 24},
    'c9s1_hournorm_climax': {'enabled': True, 'k': 2.5, 'm': 2.5, 'loc': 0.6, 'tpf': 1.0, 'sl_sigma': 0.1,
                             'atr_bars': 24, 'vol_days': 30, 'vol_min_days': 15, 'max_hold_bars': 24,
                             'max_stop_pct': 25.0},
    'c8s1_weekend_vwap': {'enabled': True, 'vwap_bars': 24, 'z': 1.5, 'er_bars': 72, 'er_max': 1.01,
                          'tp_mult': 1.0, 'sl_mult': 1.5, 'max_hold_bars': 48, 'max_stop_pct': 25.0},
}


# ---------------------------------------------------------------- persistence
def load_json(path, default):
    try:
        with open(path, encoding='utf-8') as f:
            d = json.load(f)
        return d if isinstance(d, dict) else default
    except (OSError, ValueError):
        return default


def save_json(path, doc):
    tmp = str(path) + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(doc, f, ensure_ascii=False, separators=(',', ':'))
    os.replace(tmp, path)


# ---------------------------------------------------------------- hourly grid
class Grid:
    """Часовая сетка баров без пропусков: индекс i ↔ t0 + i*H1; отсутствующий бар = None."""

    def __init__(self, bars):
        bars = sorted(bars, key=lambda b: b['t'])
        self.t0 = bars[0]['t']
        n = (bars[-1]['t'] - self.t0) // H1 + 1
        self.n = n
        self.o, self.h, self.l, self.c, self.v = ([None] * n for _ in range(5))
        for b in bars:
            i = (b['t'] - self.t0) // H1
            self.o[i], self.h[i], self.l[i], self.c[i], self.v[i] = b['o'], b['h'], b['l'], b['c'], b['v']

    def t(self, i):
        return self.t0 + i * H1

    def idx(self, t):
        i = (t - self.t0) // H1
        return i if 0 <= i < self.n else None

    def full(self, a, b):
        return a >= 0 and all(self.c[k] is not None for k in range(a, b + 1))


def sig1(g, i, w=720, minp=360):
    """c.pct_change().rolling(720, min_periods=360).std() (ddof=1) на баре i; None, если данных мало."""
    xs = []
    for k in range(max(1, i - w + 1), i + 1):
        a, b = g.c[k - 1], g.c[k]
        if a is not None and b is not None and a > 0:
            xs.append(b / a - 1)
    if len(xs) < minp or len(xs) < 2:
        return None
    m = sum(xs) / len(xs)
    return math.sqrt(sum((x - m) ** 2 for x in xs) / (len(xs) - 1))


def sigma_d(g, i):
    s = sig1(g, i)
    return None if s is None else s * math.sqrt(24)


def vwap_n(g, i, n):
    """Σ(tp·qv)/Σqv за n баров (включая i); tp=(H+L+C)/3; qv ≈ volume·tp (прокси котируемого объёма Binance)."""
    if i - n + 1 < 0:
        return None
    num = den = 0.0
    for k in range(i - n + 1, i + 1):
        if g.c[k] is None:
            return None
        tp = (g.h[k] + g.l[k] + g.c[k]) / 3
        w = max(g.v[k], 0.0) * tp
        num += tp * w
        den += w
    return num / den if den > 0 else None


def er_n(g, i, n):
    """|ln(C_i/C_{i-n})| / Σ_{n баров}|ln(C_k/C_{k-1})|."""
    if i - n < 0 or not g.full(i - n, i):
        return None
    den = sum(abs(math.log(g.c[k] / g.c[k - 1])) for k in range(i - n + 1, i + 1))
    return abs(math.log(g.c[i] / g.c[i - n])) / den if den > 0 else None


# ---------------------------------------------------------------- signals
def signal_vwap(g, i, cfg):
    """-> (dict | None, reason). highwr.vwap_range(z=1, er=0.1, vw=12)."""
    c = cfg
    if g.c[i] is None:
        return None, 'NO_BAR'
    s = sigma_d(g, i)
    if s is None or s <= 0:
        return None, 'NO_SIGMA'
    vw = vwap_n(g, i, int(c['vwap_bars']))
    if vw is None:
        return None, 'NO_VWAP'
    er = er_n(g, i, int(c['er_bars']))
    if er is None:
        return None, 'NO_ER'
    if not er < float(c['er_max']):
        return None, 'NOT_RANGE'
    px = g.c[i]
    dev = (px / vw - 1) / s
    if dev < -float(c['z']):
        side = 'LONG'
    elif dev > float(c['z']):
        side = 'SHORT'
    else:
        return None, 'INSIDE_BAND'
    dist = abs(vw / px - 1)
    if not dist > 0:
        return None, 'NO_DISTANCE'
    return {'side': side, 'tp_frac': dist, 'sl_frac': float(c['sl_mult']) * dist, 'tp_px': vw, 'sigma_d': s,
            'max_bars': int(c['max_hold_bars']), 'ind': {'vwap12': vw, 'dev_sigma': round(dev, 4), 'er72': round(er, 4)}}, 'SIGNAL'


def daily_closes(g, i):
    """Дневные закрытия (UTC) из часовых: день валиден при >=18 из 24 баров (как htf('1D')); -> [(day_start_idx, close)]
    для подряд идущих дней, заканчивающихся днём бара i (бар i = 23:00 UTC)."""
    out = []
    day_end = i
    while day_end - 23 >= 0:
        a = day_end - 23
        cl = [g.c[k] for k in range(a, day_end + 1) if g.c[k] is not None]
        if len(cl) < 18:
            break
        last = next(g.c[k] for k in range(day_end, a - 1, -1) if g.c[k] is not None)
        out.append(last)
        day_end -= 24
    out.reverse()
    return out


def rsi2(closes):
    """_rsi_s(x, 2): ewm(alpha=1/2, adjust=False) по приростам; None, если цепочка < 3 дней."""
    if len(closes) < 3:
        return None
    up = dn = None
    for k in range(1, len(closes)):
        d = closes[k] - closes[k - 1]
        u, w = max(d, 0.0), max(-d, 0.0)
        up = u if up is None else 0.5 * up + 0.5 * u
        dn = w if dn is None else 0.5 * dn + 0.5 * w
    if dn == 0:
        return 100.0 if up > 0 else None
    return 100 - 100 / (1 + up / dn)


def signal_dip(g, i, cfg):
    """-> (dict | None, reason). batch100 f101(k=10, H=96) + X_time(sl=3σ_d)."""
    c = cfg
    if (g.t(i) // H1) % 24 != 23:
        return None, 'NOT_DAY_CLOSE'
    nb = int(c['ret_bars'])
    if g.c[i] is None or i - nb < 0 or g.c[i - nb] is None:
        return None, 'NO_RET'
    m = g.c[i] / g.c[i - nb] - 1
    if m == 0:
        return None, 'NO_TREND'
    s = sigma_d(g, i)
    if s is None or s <= 0:
        return None, 'NO_SIGMA'
    chain = daily_closes(g, i)
    if len(chain) < int(c['min_daily_chain']):
        return None, 'NO_DAILY_HISTORY'
    r2 = rsi2(chain)
    if r2 is None:
        return None, 'NO_RSI'
    k = float(c['rsi_k'])
    if m > 0 and r2 < k:
        side = 'LONG'
    elif m < 0 and r2 > 100 - k:
        side = 'SHORT'
    else:
        return None, 'NO_DIP'
    return {'side': side, 'tp_frac': None, 'sl_frac': float(c['sl_sigma']) * s, 'tp_px': None, 'sigma_d': s,
            'max_bars': int(c['hold_bars']), 'ind': {'ret30d': round(m, 5), 'rsi2_daily': round(r2, 3)}}, 'SIGNAL'


def zscore_lsr(series, i, w=720, minp=360):
    """_zscore(log(ratio)) на баре i по словарю {i: log_ratio}; ffill(limit=3) делается до вызова."""
    xs = [series[k] for k in range(i - w + 1, i + 1) if series.get(k) is not None]
    if len(xs) < minp or len(xs) < 2 or series.get(i) is None:
        return None
    m = sum(xs) / len(xs)
    sd = math.sqrt(sum((x - m) ** 2 for x in xs) / (len(xs) - 1))
    return None if sd <= 0 else (series[i] - m) / sd


def lsr_hourly(g, lsr, ffill_limit=3):
    """{ts: ratio} → {i: ln(ratio)} для бара i берётся запись с timestamp = t_i + 1ч (срез на закрытии бара); ffill(limit=ffill_limit)."""
    out, last, gap = {}, None, 0
    lim = int(ffill_limit)
    for i in range(g.n):
        v = lsr.get(str(g.t(i) + H1))
        if v is not None and v > 0:
            last, gap = math.log(v), 0
            out[i] = last
        elif last is not None and gap < lim:
            gap += 1
            out[i] = last
        else:
            out[i] = None
    return out


def c9_pre(g, i, cfg):
    """Тренд + откат без сети. -> (want_long, want_short, r24z, σ_1h, why)."""
    L = int(cfg['lookback'])
    if i - L < 0 or not g.full(i - L, i):
        return False, False, None, None, 'NO_HISTORY'
    sma = sum(g.c[i - L + 1:i + 1]) / L
    up = g.c[i] > sma and g.c[i] > g.c[i - L]
    dn = g.c[i] < sma and g.c[i] < g.c[i - L]
    s1 = sig1(g, i)
    if s1 is None or s1 <= 0 or i - 24 < 0 or g.c[i - 24] is None:
        return False, False, None, None, 'NO_SIGMA'
    r = (g.c[i] / g.c[i - 24] - 1) / (s1 * math.sqrt(24))
    pz = float(cfg['pz'])
    wl, ws = up and r < -pz, dn and r > pz
    return wl, ws, r, s1, (None if (wl or ws) else 'NO_TREND_PULLBACK')


def c9_condition(g, i, cfg, lx):
    """-> (+1 | -1 | 0, info). up&z<-lz&r24z<-pz → +1; down&z>lz&r24z>pz → -1 (_ev: оба сразу → 0)."""
    wl, ws, r, s1, why = c9_pre(g, i, cfg)
    if why:
        return 0, {'why': why}
    if lx is None:
        return 0, {'why': 'NO_LSR'}
    z = zscore_lsr(lx, i)
    if z is None:
        return 0, {'why': 'NO_Z'}
    lz = float(cfg['lz'])
    ev = (1 if (wl and z < -lz) else 0) + (-1 if (ws and z > lz) else 0)
    return ev, {'z': z, 'r24z': r, 'sigma_d': s1 * math.sqrt(24), 'ratio': math.exp(lx[i])}


def signal_c9(g, i, cfg, lx):
    ev, info = c9_condition(g, i, cfg, lx)
    if ev == 0:
        return None, info.get('why', 'NO_SIGNAL_Z')
    prev, _ = c9_condition(g, i - 1, cfg, lx)         # _edge: вход только в момент появления сигнала
    if prev == ev:
        return None, 'NOT_ONSET'
    s = info['sigma_d']
    return {'side': 'LONG' if ev > 0 else 'SHORT', 'tp_frac': float(cfg['tp_sigma']) * s, 'sl_frac': float(cfg['sl_sigma']) * s,
            'tp_px': None, 'sigma_d': s, 'max_bars': int(cfg['max_hold_bars']),
            'ind': {'lsr_z': round(info['z'], 4), 'lsr_ratio': round(info['ratio'], 4), 'ret24_z': round(info['r24z'], 4)}}, 'SIGNAL'


def signal_asia(g, i, cfg):
    """-> (dict | None, reason). cycle11_s1.t8(z=1.5, tpf=1.0, er=0.3, xh=8): входы на закрытии баров 00–04 UTC."""
    c = cfg
    if (g.t(i) // H1) % 24 > int(c['entry_hour_max']):
        return None, 'NOT_ASIA_HOUR'
    if g.c[i] is None:
        return None, 'NO_BAR'
    s = sigma_d(g, i)
    if s is None or s <= 0:
        return None, 'NO_SIGMA'
    vw = vwap_n(g, i, int(c['vwap_bars']))
    if vw is None:
        return None, 'NO_VWAP'
    er = er_n(g, i, int(c['er_bars']))
    if er is None:
        return None, 'NO_ER'
    if not er < float(c['er_max']):
        return None, 'NOT_RANGE'
    px = g.c[i]
    dev = (px / vw - 1) / s
    if dev < -float(c['z']):
        side = 'LONG'
    elif dev > float(c['z']):
        side = 'SHORT'
    else:
        return None, 'INSIDE_BAND'
    dist = abs(vw / px - 1)
    if not dist > 0:
        return None, 'NO_DISTANCE'
    return {'side': side, 'tp_frac': float(c['tp_mult']) * dist, 'sl_frac': float(c['sl_mult']) * dist, 'tp_px': vw, 'sigma_d': s,
            'max_bars': int(c['max_hold_bars']), 'force_exit_hour': (int(c['exit_hour']) - 1) % 24,
            'ind': {'vwap24': vw, 'dev_sigma': round(dev, 4), 'er72': round(er, 4)}}, 'SIGNAL'


def oi_at_ts(series, ts, max_lag_h=3):
    """Возвращает (значение OI, timestamp среза) на ts с ffill не дальше max_lag_h часов."""
    for k in range(int(max_lag_h) + 1):
        t_k = ts - k * H1
        v = series.get(str(t_k))
        if v is not None and v > 0:
            return float(v), t_k
    return None, None


def oi_at(series, ts, max_lag_h=3):
    """Значение OI на срезе ts (ffill не дальше max_lag_h ч, по умолчанию 3 ч)."""
    return oi_at_ts(series, ts, max_lag_h)[0]


def _median(xs):
    xs = sorted(xs)
    n = len(xs)
    if not n:
        return None
    return xs[n // 2] if n % 2 else (xs[n // 2 - 1] + xs[n // 2]) / 2


def oi_flush_state(grids, oi, coins, t, cfg):
    """Рыночное условие c12s2 на баре t (open). -> (lo, info). Бар t ↔ срез OI с timestamp t+1ч (≈ последний 5-мин срез часа в архиве).
    lo = median ln(OI_t/OI_{t-k}) < -d  И  median ((C_t/C_{t-k} - 1) / σ_дн) < -rz (медианы по доступным монетам)."""
    k = int(cfg['oi_hours'])
    max_lag = int(cfg.get('oi_max_lag_h', 3))
    mo, mr, ok = [], [], []
    for s in coins:
        g = grids.get(s)
        i = g.idx(t) if g else None
        if i is None or g.c[i] is None:
            continue
        o1, ts1 = oi_at_ts(oi.get(s, {}), t + H1, max_lag)
        o0 = oi_at(oi.get(s, {}), ts1 - k * H1, 3) if ts1 is not None else None
        if o1 is not None:
            ok.append(s)
            if o0 is not None:
                mo.append(math.log(o1 / o0))
        sd = sigma_d(g, i)
        if i - k >= 0 and g.c[i - k] is not None and sd:
            mr.append((g.c[i] / g.c[i - k] - 1) / sd)
    m_oi, m_r = _median(mo), _median(mr)
    lo = m_oi is not None and m_r is not None and m_oi < -float(cfg['oi_drop']) and m_r < -float(cfg['ret_z'])
    return lo, {'oi_med': m_oi, 'ret_z_med': m_r, 'ok': ok, 'n_oi': len(mo), 'n_ret': len(mr)}


def oi_update(ext, cfg, cache, sym, latest_ts, ctl):
    """Публичный GET openInterestHist (1h): дополняет кэш sumOpenInterest (в монетах) до latest_ts."""
    cur = cache.setdefault('v', {}).setdefault(sym, {})
    if cur and max(int(x) for x in cur) >= latest_ts:
        return
    p = {'symbol': sym + 'USDT', 'period': '1h', 'limit': int(cfg['oi_keep'])}
    last = None
    for h in cfg['oi_hosts']:
        try:
            doc = ext(h + OI_PATH, p)
        except urllib.error.HTTPError as e:
            last = 'HTTP_%d' % e.code
            if e.code in (400, 404):
                raise LsrError('SYMBOL_UNSUPPORTED')
            continue
        except Exception as e:
            last = type(e).__name__
            continue
        if not isinstance(doc, list):
            last = 'BAD_RESPONSE'
            continue
        ctl['requests'] += 1
        for r in doc:
            try:
                cur[str(int(r['timestamp']))] = float(r['sumOpenInterest'])
            except (KeyError, TypeError, ValueError):
                continue
        for x in sorted(cur, key=int)[:-int(cfg['oi_keep'])]:
            del cur[x]
        return
    raise LsrError(last or 'NO_HOST')


def wk_open_at(g, i):
    """Открытие первого доступного 1h-бара текущей календарной недели (с Пн 00:00 UTC) до бара i включительно."""
    t = g.t(i)
    day_num = t // D1
    dow = (day_num + 3) % 7
    wk_start = (day_num - dow) * D1
    start_j = max(0, (wk_start - g.t0) // H1)
    for j in range(start_j, i + 1):
        if g.t(j) >= wk_start and g.o[j] is not None and g.o[j] > 0:
            return g.o[j], dow, (t // H1) % 24
    return None, dow, (t // H1) % 24


def signal_wk_open(g, i, cfg):
    """-> (dict | None, reason). cycle14_s1.t3(z=1.5, days='early', tpf=0.7, er=9.0): возврат к открытию недели."""
    c = cfg
    t = g.t(i)
    day_num = t // D1
    dow = (day_num + 3) % 7
    hr = (t // H1) % 24
    max_dow = 2 if c.get('days', 'early') == 'early' else 4
    if dow > max_dow:
        return None, 'NOT_WEEK_DAY'
    if dow == 0 and hr < int(c['after_hours']):
        return None, 'TOO_EARLY_MON'
    if g.c[i] is None or g.o[i] is None:
        return None, 'NO_BAR'
    wo, _, _ = wk_open_at(g, i)
    if wo is None or wo <= 0:
        return None, 'NO_WK_OPEN'
    s = sigma_d(g, i)
    if s is None or s <= 0:
        return None, 'NO_SIGMA'
    er = er_n(g, i, int(c['er_bars']))
    if er is None:
        return None, 'NO_ER'
    if not er < float(c['er_max']):
        return None, 'NOT_RANGE'
    px = g.c[i]
    dev = (px / wo - 1) / s
    if dev < -float(c['z']) and px > g.o[i]:
        side = 'LONG'
    elif dev > float(c['z']) and px < g.o[i]:
        side = 'SHORT'
    else:
        return None, 'INSIDE_BAND' if abs(dev) <= float(c['z']) else 'NO_REV_BAR'
    dist = abs(wo / px - 1)
    if not dist > 0:
        return None, 'NO_DISTANCE'
    return {'side': side, 'tp_frac': float(c['tp_mult']) * dist, 'sl_frac': float(c['sl_mult']) * dist, 'tp_px': wo,
            'sigma_d': s, 'max_bars': int(c['max_hold_bars']),
            'ind': {'wk_open': wo, 'dev_sigma': round(dev, 4), 'er72': round(er, 4), 'dow': dow, 'hour': hr}}, 'SIGNAL'


def fri20_ref(g, i, limit=60):
    """Закрытие бара Пт 20:00 UTC (индекс = время открытия, как в исследовании), протянутое вперёд ffill(limit=60):
    доступно на барах со смещением 0..limit от этого бара; None, если такого бара нет или он дальше limit."""
    for back in range(0, int(limit) + 1):
        j = i - back
        if j < 0:
            return None, None
        t = g.t(j)
        if ((t // D1) + 3) % 7 == 4 and (t // H1) % 24 == 20:
            if g.c[j] is None or g.c[j] <= 0:
                return None, None
            return g.c[j], t
    return None, None


def signal_weekend_move_rev(g, i, cfg):
    """-> (dict | None, reason). cycle18_s1.t4(k=2.0, xh=12, tpf=0.7): разворот движения выходных в понедельник.
    Пн, час открытия бара < xh: mv = C / C(Пт 20:00) − 1; mv < −k·sigd → LONG, mv > k·sigd → SHORT.
    TP = tpf·|mv|, SL = 0.6·|mv| + 0.5·sigd, удержание ≤ 24 баров. Вход по закрытию сигнального бара."""
    c = cfg
    t = g.t(i)
    dow = ((t // D1) + 3) % 7
    hr = (t // H1) % 24
    if dow != 0 or hr >= int(c['xh']):
        return None, 'NOT_MONDAY_SESSION'
    if g.c[i] is None or g.c[i] <= 0:
        return None, 'NO_BAR'
    ref, ref_t = fri20_ref(g, i, int(c.get('ref_ffill_bars', 60)))
    if ref is None:
        return None, 'NO_FRI_REF'
    s_ = sigma_d(g, i)
    if s_ is None or s_ <= 0:
        return None, 'NO_SIGMA'
    px = g.c[i]
    mv = px / ref - 1
    thr = float(c['k']) * s_
    if mv < -thr:
        side = 'LONG'
    elif mv > thr:
        side = 'SHORT'
    else:
        return None, 'MOVE_TOO_SMALL'
    dist = abs(mv)
    return {'side': side, 'tp_frac': float(c['tpf']) * dist,
            'sl_frac': float(c['sl_move']) * dist + float(c['sl_sigma']) * s_,
            'sigma_d': s_, 'max_bars': int(c['max_hold_bars']),
            'ind': {'fri20_close': ref, 'fri20_open_ms': ref_t, 'weekend_move': round(mv, 6), 'thr': round(thr, 6),
                    'dow': dow, 'hour': hr}}, 'SIGNAL'


def _day_str(day_ms):
    return datetime.datetime.fromtimestamp(day_ms / 1000, tz=datetime.timezone.utc).strftime('%Y-%m-%d')


def _day_ms(day_s):
    return int(datetime.datetime.strptime(day_s, '%Y-%m-%d').replace(tzinfo=datetime.timezone.utc).timestamp() * 1000)


def http_bytes(url, timeout=15):
    """Публичный GET бинарного файла (zip-архив data.binance.vision). Никаких ключей/ордеров."""
    req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def _parse_create_time_ms(val):
    if not val:
        return None
    s = str(val).strip()
    try:
        dt = datetime.datetime.strptime(s[:19], '%Y-%m-%d %H:%M:%S').replace(tzinfo=datetime.timezone.utc)
        return int(dt.timestamp() * 1000)
    except ValueError:
        return None


def parse_vision_metrics_zip_all(raw_bytes):
    """Разбирает дневной zip data.binance.vision за один проход для C14S2 (whale), C9S2 (lsr) и C12S2 (oi).
    Почасовые срезы (lsr, oi) привязываются к закрытию часа: ts_ms если ровно на часе, иначе ((ts_ms // H1) + 1) * H1."""
    out = {'whale': None, 'lsr': {}, 'oi': {}}
    with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
        names = zf.namelist()
        if not names:
            return out
        with zf.open(names[0]) as f:
            for row in csv.DictReader(io.TextIOWrapper(f, encoding='utf-8')):
                try:
                    pos = float(row['sum_toptrader_long_short_ratio'])
                    acct = float(row['count_toptrader_long_short_ratio'])
                    if pos > 0 and acct > 0:
                        out['whale'] = (pos, acct)
                except (KeyError, TypeError, ValueError):
                    pass
                ts_ms = _parse_create_time_ms(row.get('create_time'))
                if ts_ms is None:
                    continue
                h_close = ts_ms if (ts_ms % H1 == 0) else ((ts_ms // H1) + 1) * H1
                key = str(h_close)
                try:
                    lsr_v = float(row['count_long_short_ratio'])
                    if lsr_v > 0:
                        out['lsr'][key] = lsr_v
                except (KeyError, TypeError, ValueError):
                    pass
                try:
                    oi_v = float(row['sum_open_interest'])
                    if oi_v > 0:
                        out['oi'][key] = oi_v
                except (KeyError, TypeError, ValueError):
                    pass
    return out


def parse_vision_metrics_zip(raw_bytes):
    """Извлекает последнее валидное значение (sum_toptrader_LSR, count_toptrader_LSR) за UTC-день из zip data.binance.vision."""
    return parse_vision_metrics_zip_all(raw_bytes)['whale']


def whale_daily_z(sym_days, t, cfg):
    """Дневной 30d z-score log(top_pos_LSR / top_acct_LSR) с лагом публикации D+1 (pub_hour_utc-1):00 UTC и ffill<=48h."""
    if not sym_days:
        return None, None
    skew = {}
    for d_s, pair in sym_days.items():
        if not isinstance(pair, (list, tuple)) or len(pair) < 2:
            continue
        try:
            pos, acct = float(pair[0]), float(pair[1])
            if pos > 0 and acct > 0:
                skew[_day_ms(d_s)] = math.log(pos / acct)
        except (TypeError, ValueError):
            continue
    if not skew:
        return None, None
    pub_h = int(cfg['pub_hour_utc'])
    lim_h = int(cfg['ffill_limit_h'])
    w = int(cfg['z_window'])
    minp = int(cfg['z_minp'])
    lag_ms = D1 + (pub_h - 1) * H1
    max_d = ((t - lag_ms) // D1) * D1
    for back in range(0, lim_h // 24 + 2):
        d_ms = max_d - back * D1
        avail_t = d_ms + lag_ms
        if avail_t > t or t - avail_t > lim_h * H1:
            continue
        if d_ms not in skew:
            continue
        xs = [skew[d_ms - k * D1] for k in range(w) if (d_ms - k * D1) in skew]
        if len(xs) < minp:
            continue
        m = sum(xs) / len(xs)
        var = sum((x - m) ** 2 for x in xs) / (len(xs) - 1)
        if var <= 0:
            continue
        return (skew[d_ms] - m) / math.sqrt(var), _day_str(d_ms)
    return None, None


def whale_condition(g, i, cfg, sym_days):
    """-> (side | None, skz, ret_z, metrics_day, reason). cycle14_s2.top_acct_vs_pos."""
    k = int(cfg['ret_hours'])
    if g.c[i] is None:
        return None, None, None, None, 'NO_BAR'
    if i - k < 0 or g.c[i - k] is None or g.c[i - k] <= 0:
        return None, None, None, None, 'NO_RET'
    s1 = sig1(g, i)
    if s1 is None or s1 <= 0:
        return None, None, None, None, 'NO_SIGMA'
    r = (g.c[i] / g.c[i - k] - 1) / (s1 * math.sqrt(k))
    skz, dstr = whale_daily_z(sym_days, g.t(i), cfg)
    if skz is None:
        return None, None, r, None, 'NO_METRICS'
    dz, pz, sgn = float(cfg['dz']), float(cfg['pz']), int(cfg['sgn'])
    if sgn > 0:
        if skz > dz and r < -pz:
            return 'LONG', skz, r, dstr, None
        if skz < -dz and r > pz:
            return 'SHORT', skz, r, dstr, None
    else:
        if skz < -dz and r < -pz:
            return 'LONG', skz, r, dstr, None
        if skz > dz and r > pz:
            return 'SHORT', skz, r, dstr, None
    return None, skz, r, dstr, 'NO_SIGNAL'


def signal_whale(g, i, cfg, sym_days):
    """-> (dict | None, reason). Вход только на смене сигнала (edge-triggered, как _edge в cycle11_s2)."""
    side, skz, r, dstr, why = whale_condition(g, i, cfg, sym_days)
    if side is None:
        return None, why or 'NO_SIGNAL'
    if i > 0:
        prev_side, _, _, _, _ = whale_condition(g, i - 1, cfg, sym_days)
        if prev_side == side:
            return None, 'NOT_ONSET'
    sd = sigma_d(g, i)
    if sd is None or sd <= 0:
        return None, 'NO_SIGMA'
    return {'side': side, 'tp_frac': float(cfg['tp_sigma']) * sd, 'sl_frac': float(cfg['sl_sigma']) * sd, 'tp_px': None,
            'sigma_d': sd, 'max_bars': int(cfg['max_hold_bars']),
            'ind': {'skew_z': round(skz, 4), 'ret_z_24h': round(r, 4), 'metrics_day': dstr}}, 'SIGNAL'


def _vision_max_day(last_closed, cfg):
    pub_h = int(cfg.get('pub_hour_utc', 8))
    lag_ms = D1 + (pub_h - 1) * H1
    return ((last_closed - lag_ms) // D1) * D1


def _merge_vision_series(cache, sym, d_str, series, keep_hours, keep_days):
    if not series:
        return
    cur = cache.setdefault('v', {}).setdefault(sym, {})
    cur.update(series)
    if keep_hours and len(cur) > keep_hours:
        for k in sorted(cur, key=int)[:-keep_hours]:
            del cur[k]
    days = cache.setdefault('days', {}).setdefault(sym, {})
    days[d_str] = 1
    if keep_days and len(days) > keep_days:
        for k in sorted(days)[:-keep_days]:
            del days[k]


def whale_update_cache(fetch_bytes, cfg, cache, coins, last_closed, info, lsr_cache=None, oi_cache=None, vision_mem=None):
    """Догружает недостающие дневные zip-архивы data.binance.vision для CORE11 (от свежих дней к старым).
    Попутно наполняет lsr_cache и oi_cache (и vision_mem) из тех же zip без повторных скачиваний."""
    if fetch_bytes is None:
        info['whale_status'] = 'NO_FETCHER'
        return
    max_d = _vision_max_day(last_closed, cfg)
    need_days = int(cfg['z_window']) + 5
    keep_days = int(cfg['metrics_keep_days'])
    v = cache.setdefault('v', {})
    todo = []
    for back in range(need_days):
        d_str = _day_str(max_d - back * D1)
        for s in coins:
            if d_str not in v.setdefault(s, {}):
                todo.append((s, d_str))
    todo = todo[:int(cfg['metrics_max_req_per_run'])]
    info['whale_requests'] = 0
    info['whale_fetched'] = 0
    if not todo:
        info['whale_status'] = 'OK'
        return
    base = str(cfg['vision_base']).rstrip('/')
    t0 = time.time()
    budget = float(cfg['metrics_budget_s'])
    blocked = None

    def pull(item):
        s, d_str = item
        if vision_mem is not None and (s, d_str) in vision_mem:
            return s, d_str, vision_mem[(s, d_str)], False
        url = f'{base}/{s}USDT/{s}USDT-metrics-{d_str}.zip'
        raw = fetch_bytes(url)
        return s, d_str, parse_vision_metrics_zip_all(raw), True

    with ThreadPoolExecutor(max_workers=int(cfg['metrics_workers'])) as ex:
        futs = [ex.submit(pull, it) for it in todo]
        for f in futs:
            if time.time() - t0 > budget:
                info['errors'].append('whale_budget')
                break
            info['whale_requests'] += 1
            try:
                s, d_str, parsed, _fetched = f.result()
            except urllib.error.HTTPError as e:
                if e.code in (451, 403, 429, 418):
                    blocked = 'HTTP_%d' % e.code
                    info['whale_blocked'] = blocked
                    break
                continue
            except Exception:
                continue
            if vision_mem is not None:
                vision_mem[(s, d_str)] = parsed
            pair = parsed.get('whale')
            if pair is not None:
                v.setdefault(s, {})[d_str] = [round(pair[0], 8), round(pair[1], 8)]
                info['whale_fetched'] += 1
            if lsr_cache is not None and parsed.get('lsr'):
                _merge_vision_series(lsr_cache, s, d_str, parsed['lsr'], 760, keep_days)
            if oi_cache is not None and parsed.get('oi'):
                _merge_vision_series(oi_cache, s, d_str, parsed['oi'], 120, keep_days)
    for s in coins:
        cur = v.get(s)
        if cur and len(cur) > keep_days:
            for k in sorted(cur)[:-keep_days]:
                del cur[k]
    info['whale_status'] = 'BLOCKED' if blocked else 'OK'


def vision_fill_series(fetch_bytes, cfg, target_cache, syms, last_closed, field, keep_hours, ctl,
                       t0=None, budget_s=30.0, vision_mem=None, sib_cache=None, sib_field=None, sib_keep_hours=None):
    """Догружает почасовые ряды (lsr или oi) из дневных zip data.binance.vision, переиспользуя vision_mem."""
    base = str(cfg.get('vision_base', VISION_BASE)).rstrip('/')
    max_d = _vision_max_day(last_closed, cfg)
    keep_days = int(cfg.get('metrics_keep_days', 35 if field == 'lsr' else 5))
    need_days = keep_days
    workers = int(cfg.get('metrics_workers', 6))
    t0 = time.time() if t0 is None else t0
    todo = []
    for back in range(need_days):
        d_str = _day_str(max_d - back * D1)
        for s in syms:
            if d_str in target_cache.setdefault('days', {}).setdefault(s, {}):
                continue
            if vision_mem is not None and (s, d_str) in vision_mem:
                parsed = vision_mem[(s, d_str)]
                if parsed.get(field):
                    _merge_vision_series(target_cache, s, d_str, parsed[field], keep_hours, keep_days)
                if sib_cache is not None and sib_field and parsed.get(sib_field):
                    _merge_vision_series(sib_cache, s, d_str, parsed[sib_field], sib_keep_hours or keep_hours, keep_days)
                continue
            todo.append((s, d_str))
    if not todo:
        return 0
    not_found_by_sym = {}
    fetched_by_sym = {}
    fetched = 0

    def pull(item):
        s, d_str = item
        url = f'{base}/{s}USDT/{s}USDT-metrics-{d_str}.zip'
        raw = fetch_bytes(url)
        return s, d_str, parse_vision_metrics_zip_all(raw)

    with ThreadPoolExecutor(max_workers=workers) as ex:
        futs = [(it, ex.submit(pull, it)) for it in todo]
        for (s_it, _d_it), f in futs:
            if time.time() - t0 > budget_s:
                break
            ctl['requests'] += 1
            try:
                s, d_str, parsed = f.result()
            except urllib.error.HTTPError as e:
                if e.code in (451, 403, 429, 418):
                    ctl['blocked'] = 'HTTP_%d' % e.code
                    raise LsrError('HTTP_%d' % e.code)
                if e.code in (400, 404):
                    not_found_by_sym[s_it] = not_found_by_sym.get(s_it, 0) + 1
                continue
            except Exception:
                continue
            if vision_mem is not None:
                vision_mem[(s, d_str)] = parsed
            if parsed.get(field):
                _merge_vision_series(target_cache, s, d_str, parsed[field], keep_hours, keep_days)
                fetched_by_sym[s] = fetched_by_sym.get(s, 0) + 1
                fetched += 1
            if sib_cache is not None and sib_field and parsed.get(sib_field):
                _merge_vision_series(sib_cache, s, d_str, parsed[sib_field], sib_keep_hours or keep_hours, keep_days)
    for s in syms:
        if not_found_by_sym.get(s, 0) >= 3 and not fetched_by_sym.get(s) and not target_cache.get('v', {}).get(s):
            raise LsrError('SYMBOL_UNSUPPORTED')
    return fetched


# ---------------------------------------------------------------- exits
def _result(row, v, t, px, reason, bars, cfg):
    sign = 1 if row['side'] == 'LONG' else -1
    gross = sign * (px / row['entry'] - 1)
    ca, cb = 2 * float(cfg['cost_a_each_side']), 2 * float(cfg['cost_b_each_side'])
    row[v].update(status='closed', exit_t=t, exit=px, reason=reason, bars=bars, gross_pct=round(gross * 100, 4),
                  net_a_pct=round((gross - ca) * 100, 4), net_b_pct=round((gross - cb) * 100, 4),
                  r_a=round((gross - ca) / row['sl_frac'], 4), r_b=round((gross - cb) / row['sl_frac'], 4))


def step_bar(row, v, b, cfg):
    """Один закрытый бар b для варианта v ('ib' внутрибарно, 'co' по закрытиям). Возвращает True, если вариант закрыт."""
    st = row[v]
    if st['status'] != 'open' or b['t'] <= st['eval_t']:
        return st['status'] != 'open'
    st['eval_t'] = b['t']
    age = (b['t'] - row['signal_open_ms']) // H1          # 1 = первый бар после входа
    L = row['side'] == 'LONG'
    sl, tp = row['stop'], row['take']
    if v == 'ib':
        sl_hit = b['l'] <= sl if L else b['h'] >= sl
        tp_hit = tp is not None and (b['h'] >= tp if L else b['l'] <= tp)
        if sl_hit:                                         # оба в одной свече → стоп первым; гэп — по open
            px = min(b['o'], sl) if L else max(b['o'], sl)
            _result(row, v, b['t'] + H1, px, 'stop' if not tp_hit else 'both_stop_first', age, cfg)
            return True
        if tp_hit:
            _result(row, v, b['t'] + H1, tp, 'take', age, cfg)
            return True
    else:
        sl_hit = b['c'] <= sl if L else b['c'] >= sl
        tp_hit = tp is not None and (b['c'] >= tp if L else b['c'] <= tp)
        if sl_hit or tp_hit:
            _result(row, v, b['t'] + H1, b['c'], 'stop' if sl_hit else 'take', age, cfg)
            return True
    if age >= row['max_bars']:
        _result(row, v, b['t'] + H1, b['c'], 'time_exit', age, cfg)
        return True
    if row.get('force_exit_hour') is not None and (b['t'] // H1) % 24 == row['force_exit_hour']:
        _result(row, v, b['t'] + H1, b['c'], 'session_exit', age, cfg)      # принудительный выход на закрытии бара 07:00 UTC
        return True
    return False


def advance_rows(rows, grids, cfg, now_ms=None):
    for r in rows:
        if now_ms and r['status'] == 'open' and now_ms - r['entry_t'] > (r['max_bars'] + 24) * H1:
            for v in ('ib', 'co'):                           # нет свежих баров дольше суток после срока — снимаем с учёта
                if r[v]['status'] == 'open':
                    r[v]['status'] = 'expired'
            r['status'] = 'expired'
            continue
        g = grids.get(r['symbol'])
        if g is None or (r['ib']['status'] != 'open' and r['co']['status'] != 'open'):
            continue
        for k in range(g.n):
            if g.c[k] is None or g.t(k) <= r['signal_open_ms']:
                continue
            b = {'t': g.t(k), 'o': g.o[k], 'h': g.h[k], 'l': g.l[k], 'c': g.c[k]}
            for v in ('ib', 'co'):
                if r[v]['status'] == 'open':
                    step_bar(r, v, b, cfg)
        r['status'] = r['ib']['status']


def make_row(model, sym, frame, sig, g, i, now_ms, core11):
    entry = g.c[i]
    sign = 1 if sig['side'] == 'LONG' else -1
    stop = entry * (1 - sign * sig['sl_frac'])
    take = entry * (1 + sign * sig['tp_frac']) if sig['tp_frac'] else None
    t = g.t(i)
    base = {'status': 'open', 'eval_t': t}
    return {'id': f'{sym}:{frame}:{model}:{t}', 'strategy': model, 'symbol': sym, 'frame': frame, 'side': sig['side'],
            'signal_open_ms': t, 'entry_t': t + H1, 'entry': entry, 'stop': stop, 'take': take, 'sl_frac': sig['sl_frac'],
            'max_bars': sig['max_bars'], 'sigma_d': sig['sigma_d'], 'in_core11': sym in core11, 'status': 'open',
            'registered_at_ms': now_ms, 'late_bars': max(0, (now_ms - (t + H1)) // H1), 'ind': sig['ind'],
            'ib': dict(base), 'co': dict(base), 'source': 'BingX',
            **({'force_exit_hour': sig['force_exit_hour']} if sig.get('force_exit_hour') is not None else {})}


# ---------------------------------------------------------------- Binance L/S ratio (public GET)
class LsrError(Exception):
    pass


def lsr_fetch(ext, hosts, sym, limit, end_ms=None):
    """Публичный GET /futures/data/globalLongShortAccountRatio (1h). -> [(ts, ratio)]; LsrError с причиной."""
    p = {'symbol': sym + 'USDT', 'period': '1h', 'limit': int(limit)}
    if end_ms:
        p['endTime'] = int(end_ms)
    last = None
    for h in hosts:
        try:
            doc = ext(h + LSR_PATH, p)
        except urllib.error.HTTPError as e:
            last = 'HTTP_%d' % e.code
            if e.code in (400, 404):
                raise LsrError('SYMBOL_UNSUPPORTED')
            continue
        except Exception as e:
            last = type(e).__name__
            continue
        if not isinstance(doc, list):
            last = 'BAD_RESPONSE'
            continue
        out = []
        for r in doc:
            try:
                out.append((int(r['timestamp']), float(r['longShortRatio'])))
            except (KeyError, TypeError, ValueError):
                continue
        return out
    raise LsrError(last or 'NO_HOST')


def lsr_update(ext, cfg, cache, sym, latest_ts, ctl):
    """Дополняет кэш символа до latest_ts (≤2 запроса). ctl — счётчик блокировок/бюджета запуска."""
    cur = cache.setdefault('v', {}).setdefault(sym, {})
    keep = int(cfg['lsr_keep'])
    have = sorted(int(k) for k in cur)
    need_from = latest_ts - (keep - 1) * H1
    if have and have[-1] >= latest_ts:
        return
    hosts = cfg['lsr_hosts']
    if have and have[-1] >= latest_ts - 400 * H1:        # докачка хвоста
        rows = lsr_fetch(ext, hosts, sym, min(500, (latest_ts - have[-1]) // H1 + 2))
        ctl['requests'] += 1
    else:
        rows = lsr_fetch(ext, hosts, sym, 500)
        ctl['requests'] += 1
        if rows and min(t for t, _ in rows) > need_from:
            time.sleep(float(cfg['lsr_pace_s']))
            more = lsr_fetch(ext, hosts, sym, 500, min(t for t, _ in rows) - 1)
            ctl['requests'] += 1
            rows = more + rows
    for t, v in rows:
        cur[str(t)] = v
    for k in [k for k in cur if int(k) < need_from]:
        del cur[k]


# ---------------------------------------------------------------- stats
def _agg(rows, v):
    done = [r for r in rows if r[v]['status'] == 'closed']
    rs = [r[v]['r_a'] for r in done]
    wins = [x for x in rs if x > 0]
    losses = [-x for x in rs if x <= 0]
    return {'n_closed': len(done), 'n_open': sum(1 for r in rows if r[v]['status'] == 'open'),
            'win_rate_pct': round(100 * len(wins) / len(done), 1) if done else None,
            'sum_r_a': round(sum(rs), 3), 'avg_r_a': round(sum(rs) / len(done), 4) if done else None,
            'sum_r_b': round(sum(r[v]['r_b'] for r in done), 3),
            'profit_factor_a': round(sum(wins) / sum(losses), 3) if losses else None}


def summarize(trades):
    out = {}
    for m in MODELS:
        rows = [r for r in trades if r['strategy'] == m]
        d = {'total': len(rows)}
        for side in ('ALL', 'LONG', 'SHORT'):
            sub = [r for r in rows if side == 'ALL' or r['side'] == side]
            d[side] = {'intrabar': _agg(sub, 'ib'), 'close_only': _agg(sub, 'co')}
        d['in_core11'] = {'intrabar': _agg([r for r in rows if r['in_core11']], 'ib'),
                          'close_only': _agg([r for r in rows if r['in_core11']], 'co')}
        d['outside_core11'] = {'intrabar': _agg([r for r in rows if not r['in_core11']], 'ib'),
                               'close_only': _agg([r for r in rows if not r['in_core11']], 'co')}
        out[m] = d
    return out


# ---------------------------------------------------------------- main entry
def _scan(root, marketdata, scan_symbols, now_ms, cfg, fetch, ext, sleep=time.sleep, fetch_bytes=None):
    """Один проход. Никогда не бросает исключений. Ничего не отдаёт в probe_candidates / Telegram.
    fetch — GET BingX (scanner.http_json), ext — GET прочих хостов (Binance public)."""
    c = dict(DEFAULT, **(cfg or {}))
    info = {'status': 'OK', 'symbols': 0, 'grids': 0, 'boot': 0, 'new_bar': None, 'entries': {}, 'skips': {},
            'errors': [], 'lsr_requests': 0}
    if not c.get('enabled', True):
        info['status'] = 'DISABLED'
        return info
    t0 = time.time()
    root = str(root)
    ledger = load_json(os.path.join(root, LEDGER_FILE), {})
    ledger.setdefault('schema_version', 1)
    trades = ledger.setdefault('trades', [])
    prog = ledger.setdefault('progress', {})
    skips = ledger.setdefault('skips', {})
    core11 = set(c['core11'])
    cache = load_json(os.path.join(root, BARS_FILE), {})
    store = cache.setdefault('bars', {})
    meta = cache.setdefault('meta', {})
    last_closed = (now_ms // H1) * H1 - H1                 # открытие последнего закрытого 1h-бара
    open_syms = {r['symbol'] for r in trades if r['status'] == 'open' or r['co']['status'] == 'open'}
    syms = list(dict.fromkeys([s for s in scan_symbols] + [s for s in c['core11']] + sorted(open_syms)))
    info['symbols'] = len(syms)
    keep = int(c['cache_bars'])
    # 1) бары из уже скачанного сканером рынка (бесплатно) → кэш
    for s in syms:
        bars = marketdata.get((s, '1h'))
        if bars:
            merged = {int(b[0]): b for b in store.get(s, [])}
            for b in bars:
                if b['t'] + H1 <= now_ms:
                    merged[b['t']] = [b['t'], b['o'], b['h'], b['l'], b['c'], b['v']]
            store[s] = [merged[t] for t in sorted(merged)][-keep:]
            meta.setdefault(s, {})['seen'] = now_ms
    # 2) догрузка: недостающая история (≥ bootstrap) и символы без свежих баров (открытые позиции / core11)
    need = int(c['bootstrap_bars']) - 200

    def stale(s):
        b = store.get(s)
        return not b or b[-1][0] < last_closed

    def short(s):
        m = meta.get(s, {})
        return len(store.get(s, [])) < need and now_ms - int(m.get('boot_t', 0)) > 24 * H1 * 7

    todo = [s for s in syms if stale(s) and s not in marketdata_syms(marketdata)]
    todo += [s for s in syms if short(s) and s not in todo]
    todo = todo[:int(c['bootstrap_per_run'])]

    def pull(s):
        sleep(float(c['pace_s']))
        lim = int(c['bootstrap_bars']) if short(s) else 120
        return s, parse_klines(fetch(KLINE, {'symbol': s + '-USDT', 'interval': '1h', 'limit': lim}), now_ms, H1), lim

    if todo:
        with ThreadPoolExecutor(max_workers=int(c['workers'])) as ex:
            for f in [ex.submit(pull, s) for s in todo]:
                if time.time() - t0 > float(c['time_budget_s']):
                    info['errors'].append('time_budget')
                    break
                try:
                    s, bars, lim = f.result()
                except Exception as e:
                    if len(info['errors']) < 5:
                        info['errors'].append(type(e).__name__)
                    continue
                merged = {int(b[0]): b for b in store.get(s, [])}
                for b in bars:
                    merged[b['t']] = [b['t'], b['o'], b['h'], b['l'], b['c'], b['v']]
                store[s] = [merged[t] for t in sorted(merged)][-keep:]
                if lim >= int(c['bootstrap_bars']):
                    meta.setdefault(s, {})['boot_t'] = now_ms
                    info['boot'] += 1
    for s in [s for s in store if s not in syms and now_ms - int(meta.get(s, {}).get('seen', 0)) > 7 * 24 * H1]:
        store.pop(s, None)
        meta.pop(s, None)
    # 3) сетки
    grids = {}
    for s in syms:
        b = store.get(s)
        if b and len(b) >= 30:
            try:
                grids[s] = Grid([{'t': r[0], 'o': r[1], 'h': r[2], 'l': r[3], 'c': r[4], 'v': r[5]} for r in b])
            except Exception as e:
                info['errors'].append('grid_' + type(e).__name__)
    info['grids'] = len(grids)
    if grids:                                               # бар, который реально есть в данных (рынок скачан чуть раньше now)
        last_closed = min(last_closed, max(g.t(g.n - 1) for g in grids.values()))
    # 4) открытые позиции — по новым барам
    advance_rows(trades, grids, c, now_ms)
    ids = {r['id'] for r in trades}
    # 5) новые сигналы по моделям
    lsr_cache = load_json(os.path.join(root, LSR_FILE), {})
    ctl = {'requests': 0, 'blocked': None}
    ext_budget_t0 = time.time()
    day_state = {}

    def skip(model, why):
        skips.setdefault(model, {})[why] = skips.setdefault(model, {}).get(why, 0) + 1
        info['skips'].setdefault(model, {})[why] = info['skips'].setdefault(model, {}).get(why, 0) + 1

    def open_now(model, sym):
        return any(r['strategy'] == model and r['symbol'] == sym and r['status'] == 'open' for r in trades)

    def exited_on_bar(model, sym, t):
        return any(r['strategy'] == model and r['symbol'] == sym and r['ib'].get('exit_t') == t + H1 for r in trades)

    oi_cache = load_json(os.path.join(root, OI_FILE), {})
    whale_cache = load_json(os.path.join(root, WHALE_FILE), {})
    vision_mem = {}
    coins = [x for x in c['core11']]
    mc_whale = dict(c.get('c14s2_top_acct_vs_pos') or DEFAULT['c14s2_top_acct_vs_pos'])
    if mc_whale.get('enabled', True) and grids:
        whale_update_cache(fetch_bytes, mc_whale, whale_cache, coins, last_closed, info,
                           lsr_cache=lsr_cache, oi_cache=oi_cache, vision_mem=vision_mem)
    for model, key in ((N_VWAP, 'vwap_range_mr_sens'), (N_DIP, 'mt_m1trend_d1dip'), (N_C9, 'c9s2_retail_vs_trend'),
                       (N_ASIA, 'c11s1_asia_vwap'), (N_OIF, 'c12s2_mkt_oi_flush'),
                       (N_WK, 'c14s1_wk_open_magnet'), (N_WHALE, 'c14s2_top_acct_vs_pos'),
                       (N_WKREV, 'c18s1_weekend_move_rev')):
        mc = dict(c.get(key) or DEFAULT[key])
        if not mc.get('enabled', True):
            continue
        mc.setdefault('cost_a_each_side', c['cost_a_each_side'])
        done = int(prog.get(model, 0))
        if done == 0:
            bars_todo = [last_closed]                      # первый запуск: только последний бар, без истории
        else:
            first = max(done + H1, last_closed - (int(c['max_catchup_bars']) - 1) * H1)
            bars_todo = list(range(first, last_closed + 1, H1))
        if not bars_todo or (done and done >= last_closed):
            continue
        info['new_bar'] = last_closed
        n_entries = 0
        if model == N_OIF:
            for t in bars_todo:
                n_entries += _oif_bar(t, mc, grids, oi_cache, coins, ext, ctl, info, skip, open_now, exited_on_bar,
                                      trades, ids, now_ms, core11, sleep, fetch_bytes=fetch_bytes,
                                      vision_mem=vision_mem, lsr_cache=lsr_cache, root=root)
                prog[model] = t
            info['entries'][model] = n_entries
            continue
        model_syms = coins if model in (N_ASIA, N_WK, N_WHALE, N_WKREV) else syms  # только 11 монет, как в исследовании
        for t in bars_todo:
            for s in model_syms:
                g = grids.get(s)
                if g is None:
                    skip(model, 'NO_DATA')
                    continue
                i = g.idx(t)
                if i is None or g.c[i] is None:
                    skip(model, 'NO_BAR')
                    continue
                if open_now(model, s) or exited_on_bar(model, s, t):
                    continue
                if model == N_VWAP:
                    sig, why = signal_vwap(g, i, mc)
                elif model == N_DIP:
                    sig, why = signal_dip(g, i, mc)
                elif model == N_ASIA:
                    sig, why = signal_asia(g, i, mc)
                elif model == N_WK:
                    sig, why = signal_wk_open(g, i, mc)
                elif model == N_WHALE:
                    sig, why = signal_whale(g, i, mc, whale_cache.get('v', {}).get(s, {}))
                elif model == N_WKREV:
                    sig, why = signal_weekend_move_rev(g, i, mc)
                else:
                    sig, why = None, None
                    # дешёвый префильтр без сети: тренд + откат по 24ч-доходности
                    _wl, _ws, _r, _s1, pwhy = c9_pre(g, i, mc)
                    if pwhy:
                        why = pwhy
                    elif ctl['blocked']:
                        why = 'LSR_' + ctl['blocked']
                    elif time.time() - ext_budget_t0 > float(mc['lsr_budget_s']):
                        why = 'LSR_BUDGET'
                    else:
                        try:
                            if fetch_bytes is not None:
                                vision_fill_series(fetch_bytes, mc, lsr_cache, [s], t, 'lsr', int(mc['lsr_keep']),
                                                   ctl, t0=ext_budget_t0, budget_s=float(mc['lsr_budget_s']),
                                                   vision_mem=vision_mem, sib_cache=oi_cache, sib_field='oi',
                                                   sib_keep_hours=120)
                            else:
                                lsr_update(ext, mc, lsr_cache, s, t + H1, ctl)
                        except LsrError as e:
                            why = 'LSR_' + str(e)
                            if str(e) in ('HTTP_451', 'HTTP_403', 'HTTP_429', 'HTTP_418'):
                                ctl['blocked'] = str(e)
                            elif str(e) == 'SYMBOL_UNSUPPORTED':
                                lsr_cache.setdefault('bad', {})[s] = now_ms
                        except Exception as e:
                            why = 'LSR_ERR_' + type(e).__name__
                        if why is None:
                            if fetch_bytes is None:
                                sleep(float(mc['lsr_pace_s']))
                            have = lsr_cache.get('v', {}).get(s, {})
                            newest = max((int(k) for k in have), default=0)
                            max_age_h = int(mc['lsr_max_age_h']) if fetch_bytes is not None else min(int(mc['lsr_max_age_h']), 1)
                            if newest < t + H1 - max_age_h * H1:
                                why = 'LSR_STALE'
                            else:
                                ffill_h = int(mc.get('vision_ffill_h', 48)) if fetch_bytes is not None else 3
                                lx = lsr_hourly(g, {k: float(v) for k, v in have.items()}, ffill_limit=ffill_h)
                                sig, why = signal_c9(g, i, mc, lx)
                if not sig:
                    skip(model, why or 'NO_SIGNAL')
                    continue
                row = make_row(model, s, '1d' if model == N_DIP else '1h', sig, g, i, now_ms, core11)
                if row['id'] in ids:
                    continue
                trades.append(row)
                ids.add(row['id'])
                n_entries += 1
            prog[model] = t
        info['entries'][model] = n_entries
    advance_rows(trades, grids, c, now_ms)
    info['lsr_requests'] = ctl['requests']
    info['lsr_blocked'] = ctl['blocked']
    # 6) прогрев кэша L/S для core11 (и далее по списку), чтобы z был готов к моменту сигнала
    mc9 = c['c9s2_retail_vs_trend']
    if mc9.get('enabled', True) and ctl['blocked'] is None:
        warmed = 0
        for s in [x for x in syms]:
            if warmed >= int(mc9['lsr_warm_per_run']) or time.time() - ext_budget_t0 > float(mc9['lsr_budget_s']):
                break
            if s in (lsr_cache.get('bad') or {}) and now_ms - int(lsr_cache['bad'][s]) < 7 * 24 * H1:
                continue
            have = lsr_cache.get('v', {}).get(s, {})
            if len(have) >= int(mc9['lsr_keep']) - 40 and max((int(k) for k in have), default=0) >= last_closed:
                continue
            try:
                if fetch_bytes is not None:
                    got = vision_fill_series(fetch_bytes, mc9, lsr_cache, [s], last_closed, 'lsr', int(mc9['lsr_keep']),
                                             ctl, t0=ext_budget_t0, budget_s=float(mc9['lsr_budget_s']),
                                             vision_mem=vision_mem, sib_cache=oi_cache, sib_field='oi',
                                             sib_keep_hours=120)
                    if got:
                        warmed += 1
                else:
                    lsr_update(ext, mc9, lsr_cache, s, last_closed + H1, ctl)
                    warmed += 1
                    sleep(float(mc9['lsr_pace_s']))
            except LsrError as e:
                info['lsr_warm_error'] = str(e)
                if str(e) in ('HTTP_451', 'HTTP_403', 'HTTP_429', 'HTTP_418'):
                    ctl['blocked'] = str(e)
                    info['lsr_blocked'] = ctl['blocked']
                    break
                if str(e) == 'SYMBOL_UNSUPPORTED':
                    lsr_cache.setdefault('bad', {})[s] = now_ms
            except Exception as e:
                info['lsr_warm_error'] = type(e).__name__
        info['lsr_warm'] = warmed
        info['lsr_requests'] = ctl['requests']
    # 7) сохранение
    ledger['updated_ms'] = now_ms
    ledger['trades'] = trades[-5000:]
    summ = summarize(ledger['trades'])
    ledger['summary'] = summ
    try:
        save_json(os.path.join(root, LEDGER_FILE), ledger)
        save_json(os.path.join(root, BARS_FILE), cache)
        save_json(os.path.join(root, LSR_FILE), lsr_cache)
        save_json(os.path.join(root, OI_FILE), oi_cache)
        save_json(os.path.join(root, WHALE_FILE), whale_cache)
        save_json(os.path.join(root, SUMMARY_FILE), {'updated_ms': now_ms, 'summary': summ, 'skips': skips,
                                                      'lsr_blocked': info.get('lsr_blocked'), 'oi_blocked': info.get('oi_blocked'),
                                                      'oi_status': info.get('oi_status'), 'oi_flush': info.get('oi_flush'),
                                                      'oi_sources': info.get('oi_sources'), 'oi_okx': info.get('oi_okx'),
                                                      'whale_status': info.get('whale_status'), 'whale_blocked': info.get('whale_blocked')})
    except OSError as e:
        info['errors'].append('save_' + type(e).__name__)
    info['summary'] = {m: {'total': summ[m]['total'], 'open': summ[m]['ALL']['intrabar']['n_open']} for m in MODELS}
    info['seconds'] = round(time.time() - t0, 1)
    return info


OKX_OI_HIST = 'https://www.okx.com/api/v5/rubik/stat/contracts/open-interest-history'
BINGX_OI_LIVE = 'https://open-api.bingx.com/openApi/swap/v2/quote/openInterest'


def okx_inst_id(sym):
    """BingX/Binance-имя монеты ('BTC', 'BTC-USDT', 'BTCUSDT') -> OKX instId 'BTC-USDT-SWAP'."""
    s = str(sym).upper().strip().replace('-', '').replace('_', '').replace('/', '')
    if s.endswith('SWAP'):
        s = s[:-4]
    if s.endswith('USDT'):
        s = s[:-4]
    return s + '-USDT-SWAP'


def parse_okx_oi_history(doc, now_ms, keep=120):
    """OKX rubik 1H: [ts, oi(контракты), oiCcy(монеты), oiUsd]; ts — начало часа, значение ≈ срез на ts+55 мин.
    Ключ ряда = ts + 1ч (закрытие часа), как у Binance-кэша sumOpenInterest (в монетах). Незакрытый час отбрасывается."""
    if not isinstance(doc, dict) or str(doc.get('code')) != '0' or not isinstance(doc.get('data'), list):
        raise ValueError('BAD_OKX_RESPONSE')
    out = {}
    for row in doc['data']:
        try:
            ts, coin = int(row[0]), float(row[2])
        except (TypeError, ValueError, IndexError):
            continue
        if not (math.isfinite(coin) and coin > 0) or ts % H1:
            continue
        key = ts + H1
        if key > now_ms:
            continue
        out[str(key)] = coin
    if keep and len(out) > keep:
        for k in sorted(out, key=int)[:-keep]:
            del out[k]
    return out


def okx_oi_refresh(ext, oi_cache, coins, now_ms, sleep=None, pace_s=0.2, keep=120):
    """Свежий почасовой OI OKX (в монетах) -> oi_cache['okx'][sym]. Возвращает (число монет, ошибки)."""
    store = oi_cache.setdefault('okx', {})
    ok, errors = 0, []
    for i, s in enumerate(coins):
        if i and sleep and pace_s > 0:
            sleep(pace_s)
        try:
            doc = ext(OKX_OI_HIST, {'instId': okx_inst_id(s), 'period': '1H', 'limit': 100})
            parsed = parse_okx_oi_history(doc, now_ms, keep)
            if not parsed:
                raise ValueError('EMPTY')
        except Exception as e:
            code = getattr(e, 'code', None)
            errors.append(s + ':' + ('HTTP_%d' % code if isinstance(code, int) else type(e).__name__))
            continue
        cur = store.setdefault(s, {})
        cur.update(parsed)
        for k in sorted(cur, key=int)[:-keep]:
            del cur[k]
        ok += 1
    return ok, errors


def bingx_live_oi_coins(ext, sym, now_ms):
    """Текущий OI BingX (значение в USDT) -> (время закрытия часа, OI в монетах = USDT / цена) для последнего закрытого часа.
    Записывается только в первые 20 минут часа, когда снимок близок к закрытию часа."""
    hour_close = (now_ms // H1) * H1
    if now_ms - hour_close > 20 * 60_000:
        return None
    doc = ext(BINGX_OI_LIVE, {'symbol': sym + '-USDT'})
    if not isinstance(doc, dict) or str(doc.get('code', 0)) not in ('0', '00000') or not isinstance(doc.get('data'), dict):
        raise ValueError('BAD_BINGX_RESPONSE')
    usd, ts = float(doc['data']['openInterest']), int(doc['data']['time'])
    if not (math.isfinite(usd) and usd > 0) or abs(now_ms - ts) > 10 * 60_000:
        raise ValueError('STALE_BINGX_OI')
    px_doc = ext('https://open-api.bingx.com/openApi/swap/v2/quote/price', {'symbol': sym + '-USDT'})
    px = float(px_doc['data']['price'])
    if not (math.isfinite(px) and px > 0):
        raise ValueError('BAD_PRICE')
    return hour_close, usd / px


def bingx_oi_record(oi_cache, ext, coins, now_ms, sleep=None, pace_s=0.2, keep=120):
    """Копит собственный почасовой ряд BingX (в монетах) в oi_cache['bingx'][sym]; без истории у BingX ряд набирается со временем."""
    hour_close = (now_ms // H1) * H1
    if now_ms - hour_close > 20 * 60_000:
        return 0, []
    store = oi_cache.setdefault('bingx', {})
    ok, errors = 0, []
    for i, s in enumerate(coins):
        if str(hour_close) in store.get(s, {}):
            ok += 1
            continue
        if i and sleep and pace_s > 0:
            sleep(pace_s)
        try:
            got = bingx_live_oi_coins(ext, s, now_ms)
        except Exception as e:
            errors.append(s + ':' + type(e).__name__)
            continue
        if got is None:
            continue
        cur = store.setdefault(s, {})
        cur[str(got[0])] = got[1]
        for k in sorted(cur, key=int)[:-keep]:
            del cur[k]
        ok += 1
    return ok, errors


def bingx_series_from_state(root, grids, coins, keep=120, tol_ms=20 * 60_000):
    """Резерв: почасовой ряд из снимков BingX state['oi_series'] (scanner, ~каждые 15 мин, OI в USDT).
    На закрытие часа H берётся ближайший снимок (±20 мин) и делится на close бара, закрывшегося в H -> OI в монетах."""
    st = load_json(os.path.join(str(root), 'state.json'), {})
    src = st.get('oi_series') if isinstance(st, dict) else None
    out = {}
    if not isinstance(src, dict):
        return out
    for s in coins:
        rows, g = src.get(s), grids.get(s)
        if not rows or g is None:
            continue
        pts = []
        for r in rows:
            try:
                ts, usd = int(r[0]), float(r[1])
            except (TypeError, ValueError, IndexError):
                continue
            if math.isfinite(usd) and usd > 0:
                pts.append((ts, usd))
        if not pts:
            continue
        pts.sort()
        cur = {}
        h = ((pts[0][0] + tol_ms) // H1) * H1
        last_h = ((pts[-1][0] + tol_ms) // H1) * H1
        while h <= last_h:
            ts, usd = min(pts, key=lambda p: abs(p[0] - h))
            i = g.idx(h - H1)
            px = g.c[i] if i is not None else None
            if abs(ts - h) <= tol_ms and px and px > 0:
                cur[str(h)] = usd / px
            h += H1
        if keep and len(cur) > keep:
            for k in sorted(cur, key=int)[:-keep]:
                del cur[k]
        if cur:
            out[s] = cur
    return out


def select_oi_series(oi_cache, coins, t, max_lag_h=3):
    """Для каждой монеты выбирает один источник: OKX (свежий) -> собственный ряд BingX -> Binance vision/fapi (кэш 'v').
    Источники не смешиваются внутри монеты (разный уровень OI на биржах). -> (series_by_sym, source_by_sym)."""
    need = t + H1
    out, used = {}, {}
    for s in coins:
        for name, key in (('okx', 'okx'), ('bingx', 'bingx'), ('binance', 'v')):
            series = (oi_cache.get(key) or {}).get(s)
            if not series:
                continue
            _, ts1 = oi_at_ts(series, need, max_lag_h)
            if ts1 is None:
                continue
            out[s], used[s] = series, name
            break
    return out, used


def _oif_bar(t, mc, grids, oi_cache, coins, ext, ctl, info, skip, open_now, exited_on_bar, trades, ids, now_ms, core11, sleep,
             fetch_bytes=None, vision_mem=None, lsr_cache=None, root='.'):
    """c12s2_mkt_oi_flush на баре t: при появлении условия — LONG по всем 11 монетам с данными (цена и OI)."""
    model = N_OIF
    # Свежий OI: OKX rubik 1H (в монетах) — основной; BingX live-снимки копятся как резерв; Binance vision — последний резерв.
    if not info.get('_oi_fresh_done'):
        info['_oi_fresh_done'] = True
        if mc.get('oi_fresh', True):
            try:
                n_ok, errs = okx_oi_refresh(ext, oi_cache, coins, now_ms, sleep, float(mc.get('oi_pace_s', 0.1)),
                                            int(mc['oi_keep']))
                info['oi_okx'] = {'ok': n_ok, 'errors': errs[:5]}
            except Exception as e:
                info['oi_okx'] = {'ok': 0, 'errors': [type(e).__name__]}
            try:
                for s_b, ser_b in bingx_series_from_state(root, grids, coins, int(mc['oi_keep'])).items():
                    cur_b = oi_cache.setdefault('bingx', {}).setdefault(s_b, {})
                    for k_b, v_b in ser_b.items():
                        cur_b.setdefault(k_b, v_b)
                    for k_b in sorted(cur_b, key=int)[:-int(mc['oi_keep'])]:
                        del cur_b[k_b]
            except Exception as e:
                info.setdefault('oi_errors', []).append('bingx_state_' + type(e).__name__)
            try:
                n_b, errs_b = bingx_oi_record(oi_cache, ext, coins, now_ms, sleep, float(mc.get('oi_pace_s', 0.1)),
                                              int(mc['oi_keep']))
                info['oi_bingx'] = {'ok': n_b, 'errors': errs_b[:5]}
            except Exception as e:
                info['oi_bingx'] = {'ok': 0, 'errors': [type(e).__name__]}
    fresh_view, fresh_used = select_oi_series(oi_cache, coins, t, 3) if mc.get('oi_fresh', True) else ({}, {})
    fresh_ok = any(v in ('okx', 'bingx') for v in fresh_used.values())
    if info.get('oi_blocked') and not fresh_ok:
        skip(model, 'OI_' + info['oi_blocked'])
        return 0
    fresh_all = bool(coins) and all(fresh_used.get(s) in ('okx', 'bingx') for s in coins)
    if fresh_all:
        pass
    elif fetch_bytes is not None:
        try:
            vision_fill_series(fetch_bytes, mc, oi_cache, coins, t, 'oi', int(mc['oi_keep']),
                               ctl, budget_s=30.0, vision_mem=vision_mem,
                               sib_cache=lsr_cache, sib_field='lsr', sib_keep_hours=760)
        except LsrError as e:
            if str(e) in ('HTTP_451', 'HTTP_403', 'HTTP_429', 'HTTP_418'):
                info['oi_blocked'] = str(e)
                info['oi_status'] = 'BLOCKED_' + str(e)
                if not fresh_ok:
                    skip(model, 'OI_' + str(e))
                    return 0
            info.setdefault('oi_errors', []).append(str(e))
        except Exception as e:
            info.setdefault('oi_errors', []).append(type(e).__name__)
    else:
        for s in coins:
            try:
                oi_update(ext, mc, oi_cache, s, t + H1, ctl)
                sleep(float(mc['oi_pace_s']))
            except LsrError as e:
                if str(e) in ('HTTP_451', 'HTTP_403', 'HTTP_429', 'HTTP_418'):
                    info['oi_blocked'] = str(e)
                    info['oi_status'] = 'BLOCKED_' + str(e)
                    if not fresh_ok:
                        skip(model, 'OI_' + str(e))
                        return 0
                info.setdefault('oi_errors', []).append(s + ':' + str(e))
            except Exception as e:
                info.setdefault('oi_errors', []).append(s + ':' + type(e).__name__)
    info['oi_status'] = 'OK'
    if mc.get('oi_fresh', True):
        view, used = select_oi_series(oi_cache, coins, t, int(mc.get('oi_max_lag_h', 3)))
        info['oi_sources'] = {n: sum(1 for v in used.values() if v == n) for n in ('okx', 'bingx', 'binance')}
        if any(v in ('okx', 'bingx') for v in used.values()):
            info['oi_status'] = 'OK_FRESH'
            info.pop('oi_blocked', None)
    else:
        view = oi_cache.get('v', {})
    lo, st = oi_flush_state(grids, view, coins, t, mc)
    lo_prev, _ = oi_flush_state(grids, view, coins, t - H1, mc)
    info['oi_flush'] = {'oi_med': None if st['oi_med'] is None else round(st['oi_med'], 4),
                        'ret_z_med': None if st['ret_z_med'] is None else round(st['ret_z_med'], 3), 'n_oi': st['n_oi']}
    if st['oi_med'] is None:
        skip(model, 'NO_OI')
        return 0
    if not lo:
        skip(model, 'NO_FLUSH')
        return 0
    if lo_prev:
        skip(model, 'NOT_ONSET')
        return 0
    n = 0
    for s in st['ok']:
        g = grids[s]
        i = g.idx(t)
        if open_now(model, s) or exited_on_bar(model, s, t):
            continue
        sd = sigma_d(g, i)
        if not sd:
            skip(model, 'NO_SIGMA')
            continue
        sig = {'side': 'LONG', 'tp_frac': float(mc['tp_sigma']) * sd, 'sl_frac': float(mc['sl_sigma']) * sd, 'tp_px': None,
               'sigma_d': sd, 'max_bars': int(mc['max_hold_bars']),
               'ind': {'oi_med_24h': round(st['oi_med'], 5), 'ret_z_med_24h': round(st['ret_z_med'], 4)}}
        row = make_row(model, s, '1h', sig, g, i, now_ms, core11)
        if row['id'] in ids:
            continue
        trades.append(row)
        ids.add(row['id'])
        n += 1
    return n


def scan(root, marketdata, scan_symbols, now_ms, cfg, fetch, ext, sleep=time.sleep, fetch_bytes=None):
    """Обёртка: любая ошибка → статус, исключения наружу не идут (на live-сканер не влияет)."""
    try:
        return _scan(root, marketdata, scan_symbols, now_ms, cfg, fetch, ext, sleep, fetch_bytes)
    except Exception as e:
        return {'status': 'ERROR_' + type(e).__name__, 'errors': [str(e)[:120]], 'entries': {}, 'skips': {}}


def marketdata_syms(marketdata):
    return {k[0] for k in marketdata if k[1] == '1h'}


def vwap_long_candidate(sym, g, i, mc):
    """LONG-only кандидат VWAP_RANGE_MR_SENS_LONG_1H (логика 1:1 с signal_vwap; SHORT отбрасывается)."""
    sig, why = signal_vwap(g, i, mc)
    if not sig:
        return None, why
    if sig['side'] != 'LONG':
        return None, 'SHORT_EXCLUDED'
    px = g.c[i]
    tp = sig['tp_px']
    stop = px * (1 - sig['sl_frac'])
    if not (stop > 0 and stop < px < tp):
        return None, 'INVALID_PRICES'
    sp = abs(px - stop) / px * 100
    return dict(
        strategy=N_VWAP_LIVE_LONG, symbol=sym, source='BingX', frame='1h', side='LONG',
        signal_open_ms=g.t(i), reference_close=px, stop=stop, take=tp, fixed_take=True,
        vwap_entry=tp, sigma=sig['sigma_d'], deviation_sigma=sig['ind']['dev_sigma'],
        er72=sig['ind']['er72'], stop_pct_actual=round(sp, 3),
        reward_r=round(1 / float(mc['sl_mult']), 4), stop_below_live_min=sp < 2.0,
    ), 'CANDIDATE'


def live_vwap_long_candidates(root, marketdata, scan_symbols, now_ms, cfg):
    """Читает кэш 1h-баров research_bars_1h.json + marketdata и возвращает LONG-only кандидатов для VWAP_RANGE_MR_SENS_LONG_1H."""
    c = dict(DEFAULT, **(cfg or {}))
    info = {'status': 'OK', 'symbols': 0, 'checked': 0, 'candidates': 0, 'skipped_short': 0, 'errors': []}
    mc = dict(DEFAULT['vwap_range_mr_sens'], **(c.get('vwap_range_mr_sens') or {}))
    if not c.get('enabled', True) or not mc.get('enabled', True):
        info['status'] = 'DISABLED'
        return [], info
    cache = load_json(os.path.join(str(root), BARS_FILE), {})
    store = cache.get('bars') or {}
    syms = list(dict.fromkeys([s for s in scan_symbols] + [s for s in c['core11']]))
    info['symbols'] = len(syms)
    keep = int(c['cache_bars'])
    grids = {}
    for s in syms:
        merged = {int(b[0]): b for b in store.get(s, [])}
        bars = (marketdata or {}).get((s, '1h'))
        if bars:
            for b in bars:
                if b['t'] + H1 <= now_ms:
                    merged[b['t']] = [b['t'], b['o'], b['h'], b['l'], b['c'], b['v']]
        rows = [merged[t] for t in sorted(merged)][-keep:]
        if len(rows) >= 30:
            try:
                grids[s] = Grid([{'t': r[0], 'o': r[1], 'h': r[2], 'l': r[3], 'c': r[4], 'v': r[5]} for r in rows])
            except Exception as e:
                info['errors'].append('grid_' + type(e).__name__)
    if not grids:
        return [], info
    last_closed = min((now_ms // H1) * H1 - H1, max(g.t(g.n - 1) for g in grids.values()))
    out = []
    for s in syms:
        g = grids.get(s)
        if g is None:
            continue
        i = g.idx(last_closed)
        if i is None or g.c[i] is None:
            continue
        info['checked'] += 1
        try:
            cand, why = vwap_long_candidate(s, g, i, mc)
        except Exception as e:
            info['errors'].append(type(e).__name__)
            continue
        if why == 'SHORT_EXCLUDED':
            info['skipped_short'] += 1
        elif cand:
            out.append(cand)
    info['candidates'] = len(out)
    return out, info


def atr_n(g, i, n=24):
    """Простое скользящее среднее TR за n баров (включая i); None, если данных недостаточно."""
    if i - n + 1 < 1:
        return None
    acc = 0.0
    for k in range(i - n + 1, i + 1):
        if g.c[k] is None or g.c[k - 1] is None:
            return None
        pc = g.c[k - 1]
        tr = max(g.h[k] - g.l[k], abs(g.h[k] - pc), abs(g.l[k] - pc))
        acc += tr
    return acc / n


def hour_vol_z(g, i, days=30, min_days=15):
    """log(v_i) против медианы и std (ddof=1) того же часа UTC за предыдущие days дней (строго каузально, shift 1)."""
    if g.c[i] is None or g.v[i] is None or g.v[i] <= 0:
        return None
    vals = []
    for d in range(1, int(days) + 1):
        k = i - 24 * d
        if k < 0:
            break
        if g.c[k] is not None and g.v[k] is not None and g.v[k] > 0:
            vals.append(math.log(g.v[k]))
    if len(vals) < int(min_days) or len(vals) < 2:
        return None
    svals = sorted(vals)
    mid = len(svals) // 2
    med = svals[mid] if len(svals) % 2 == 1 else 0.5 * (svals[mid - 1] + svals[mid])
    mean = sum(vals) / len(vals)
    sd = math.sqrt(sum((x - mean) ** 2 for x in vals) / (len(vals) - 1))
    if sd <= 0:
        return None
    return (math.log(g.v[i]) - med) / sd


def signal_c9_climax(g, i, cfg):
    """-> (dict | None, reason). cycle9_s1.t6(k=2.5, m=2.5, loc=0.6, tpf=1.0), LONG-only."""
    c = cfg
    if i < 1 or g.c[i] is None or g.c[i - 1] is None:
        return None, 'NO_BAR'
    s = sigma_d(g, i)
    if s is None or s <= 0:
        return None, 'NO_SIGMA'
    prev_atr = atr_n(g, i - 1, int(c['atr_bars']))
    if prev_atr is None or prev_atr <= 0:
        return None, 'NO_ATR'
    vz = hour_vol_z(g, i, int(c['vol_days']), int(c['vol_min_days']))
    if vz is None:
        return None, 'NO_VOLZ'
    rng = g.h[i] - g.l[i]
    if rng <= 0:
        return None, 'ZERO_RANGE'
    if not rng > float(c['m']) * prev_atr:
        return None, 'LOW_RANGE'
    if not vz > float(c['k']):
        return None, 'LOW_VOLZ'
    px = g.c[i]
    cl = (px - g.l[i]) / rng
    if px < g.c[i - 1] and cl > float(c['loc']):
        side = 'LONG'
    elif px > g.c[i - 1] and cl < 1.0 - float(c['loc']):
        return None, 'SHORT_EXCLUDED'
    else:
        return None, 'NO_WICK_REVERSAL'
    tp_frac = float(c['tpf']) * rng / px
    sl_frac = (1.0 - g.l[i] / px) + float(c['sl_sigma']) * s
    if not (tp_frac > 0 and sl_frac > 0):
        return None, 'INVALID_DIST'
    return {
        'side': side, 'tp_frac': tp_frac, 'sl_frac': sl_frac, 'sigma_d': s,
        'max_bars': int(c['max_hold_bars']),
        'ind': {'hour_vol_z': round(vz, 4), 'range_atr_ratio': round(rng / prev_atr, 4), 'close_loc': round(cl, 4)},
    }, 'SIGNAL'


def c9_climax_long_candidate(sym, g, i, cfg):
    """LONG-only live-кандидат C9S1_HOURNORM_CLIMAX_LONG_1H."""
    mc = dict(DEFAULT['c9s1_hournorm_climax'], **(cfg or {}))
    sig, why = signal_c9_climax(g, i, mc)
    if not sig:
        return None, why
    px = g.c[i]
    tp = px * (1.0 + sig['tp_frac'])
    stop = px * (1.0 - sig['sl_frac'])
    if not (stop > 0 and stop < px < tp):
        return None, 'INVALID_PRICES'
    sp = abs(px - stop) / px * 100.0
    if sp > float(mc.get('max_stop_pct', 25.0)):
        return None, 'STOP_TOO_WIDE'
    return dict(
        strategy=N_C9_CLIMAX_LIVE_LONG, symbol=sym, source='BingX', frame='1h', side='LONG',
        signal_open_ms=g.t(i), reference_close=px, stop=stop, take=tp, fixed_take=True,
        sigma=sig['sigma_d'], hour_vol_z=sig['ind']['hour_vol_z'],
        range_atr_ratio=sig['ind']['range_atr_ratio'], close_loc=sig['ind']['close_loc'],
        stop_pct_actual=round(sp, 3), reward_r=round(sig['tp_frac'] / sig['sl_frac'], 4),
    ), 'CANDIDATE'


def signal_c8_weekend_vwap(g, i, cfg):
    """-> (dict | None, reason). cycle8_s1.t2(vw=24, z=1.5, er=1.01, tpf=1.0), LONG-only, flat Sun 23 UTC."""
    c = cfg
    if g.c[i] is None:
        return None, 'NO_BAR'
    dt = datetime.datetime.fromtimestamp(g.t(i) / 1000, datetime.timezone.utc)
    dow, hr = dt.weekday(), dt.hour
    if not (dow == 5 or (dow == 6 and hr <= 20)):
        return None, 'NOT_WEEKEND'
    s = sigma_d(g, i)
    if s is None or s <= 0:
        return None, 'NO_SIGMA'
    vw = vwap_n(g, i, int(c['vwap_bars']))
    if vw is None:
        return None, 'NO_VWAP'
    er = er_n(g, i, int(c['er_bars']))
    if er is None:
        return None, 'NO_ER'
    if not er < float(c['er_max']):
        return None, 'NOT_RANGE'
    px = g.c[i]
    dev = (px / vw - 1.0) / s
    if dev < -float(c['z']):
        side = 'LONG'
    elif dev > float(c['z']):
        return None, 'SHORT_EXCLUDED'
    else:
        return None, 'INSIDE_BAND'
    dist = abs(vw / px - 1.0)
    if not dist > 0:
        return None, 'NO_DISTANCE'
    bars_to_sun23 = (47 - hr) if dow == 5 else (23 - hr)
    max_bars = min(int(c['max_hold_bars']), max(1, bars_to_sun23))
    return {
        'side': side, 'tp_frac': float(c['tp_mult']) * dist, 'sl_frac': float(c['sl_mult']) * dist,
        'tp_px': px * (1.0 + float(c['tp_mult']) * dist), 'vwap24': vw, 'sigma_d': s,
        'max_bars': max_bars, 'force_exit_utc': 'SUN_23_UTC',
        'ind': {'vwap24': vw, 'dev_sigma': round(dev, 4), 'er72': round(er, 4)},
    }, 'SIGNAL'


def c8_weekend_vwap_long_candidate(sym, g, i, cfg):
    """LONG-only live-кандидат C8S1_WEEKEND_VWAP_LONG_1H (входы сб 00 – вс 20 UTC, выход не позже вс 23:00 UTC)."""
    mc = dict(DEFAULT['c8s1_weekend_vwap'], **(cfg or {}))
    sig, why = signal_c8_weekend_vwap(g, i, mc)
    if not sig:
        return None, why
    px = g.c[i]
    tp = sig['tp_px']
    stop = px * (1.0 - sig['sl_frac'])
    if not (stop > 0 and stop < px < tp):
        return None, 'INVALID_PRICES'
    sp = abs(px - stop) / px * 100.0
    if sp > float(mc.get('max_stop_pct', 25.0)):
        return None, 'STOP_TOO_WIDE'
    return dict(
        strategy=N_C8_WKND_LIVE_LONG, symbol=sym, source='BingX', frame='1h', side='LONG',
        signal_open_ms=g.t(i), reference_close=px, stop=stop, take=tp, fixed_take=True,
        vwap_entry=sig['vwap24'], sigma=sig['sigma_d'], deviation_sigma=sig['ind']['dev_sigma'],
        er72=sig['ind']['er72'], stop_pct_actual=round(sp, 3),
        reward_r=round(sig['tp_frac'] / sig['sl_frac'], 4),
        max_hold_bars=sig['max_bars'], force_exit_utc=sig['force_exit_utc'],
    ), 'CANDIDATE'



# ---------------------------------------------------------------- BTC+ETH+SOL verified kline models (both sides)
N_MR_VWAP_ADX = 'MR_VWAP_ADX_MEAN_1H'
N_C7_NAKED_POC = 'C7S1_NAKED_POC_V2_1H'

DEFAULT['mr_vwap_adx_mean'] = {'enabled': True, 'vwap_bars': 12, 'z': 1.0, 'adx_bars': 14, 'adx_max': 25.0,
                               'sl_mult': 1.5, 'max_hold_bars': 48, 'max_stop_pct': 25.0}
DEFAULT['c7s1_naked_poc_v2'] = {'enabled': True, 'z': 2.0, 'er_bars': 72, 'er_max': 0.15, 'sl_mult': 1.5,
                                'h0': 0, 'h_last': 20, 'poc_bins': 40, 'poc_min_bars': 18,
                                'max_hold_bars': 24, 'exit_hour': 23, 'max_stop_pct': 25.0}


def _qv(g, k):
    """Прокси котируемого объёма Binance (исследование взвешивает по qv): base volume BingX × tp, tp=(H+L+C)/3."""
    tp = (g.h[k] + g.l[k] + g.c[k]) / 3.0
    return max(g.v[k] or 0.0, 0.0) * tp, tp


def adx_n(g, i, n=14):
    """ADX(n) как в batch100/features.py F.adx: Уайлдер через ewm(alpha=1/n, adjust=False); ATR с min_periods=n.
    -> None, пока ATR не прогрет или знаменатели нулевые."""
    if i < 1:
        return None
    a = 1.0 / n
    atr = None
    tr_seen = 0
    pdm_s = mdm_s = None
    dx_s = None
    for k in range(1, i + 1):
        if any(x is None for x in (g.h[k], g.l[k], g.c[k], g.h[k - 1], g.l[k - 1], g.c[k - 1])):
            return None
        pc = g.c[k - 1]
        tr = max(g.h[k] - g.l[k], abs(g.h[k] - pc), abs(g.l[k] - pc))
        tr_seen += 1
        atr = tr if atr is None else (1 - a) * atr + a * tr
        up = g.h[k] - g.h[k - 1]
        dn = g.l[k - 1] - g.l[k]
        pdm = up if (up > dn and up > 0) else 0.0
        mdm = dn if (dn > up and dn > 0) else 0.0
        pdm_s = pdm if pdm_s is None else (1 - a) * pdm_s + a * pdm
        mdm_s = mdm if mdm_s is None else (1 - a) * mdm_s + a * mdm
        if tr_seen < n or atr is None or atr <= 0:
            continue
        pdi = 100.0 * pdm_s / atr
        mdi = 100.0 * mdm_s / atr
        if pdi + mdi == 0:
            continue
        dx = 100.0 * abs(pdi - mdi) / (pdi + mdi)
        dx_s = dx if dx_s is None else (1 - a) * dx_s + a * dx
    return dx_s


def _utc(g, i):
    return datetime.datetime.fromtimestamp(g.t(i) / 1000, datetime.timezone.utc)


def prev_day_poc(g, i, nb=40, min_bars=18):
    """POC предыдущих суток UTC по 1h-барам (cycle7_s1.prevday_poc): объём бара равномерно по бинам, пересекающим [low, high],
    nb бинов между min(low) и max(high) суток; сутки с < min_bars барами POC не дают. -> цена POC или None."""
    day0 = (g.t(i) // 86_400_000) * 86_400_000
    p0 = day0 - 86_400_000
    bars = []
    for k in range(i, -1, -1):
        t = g.t(k)
        if t < p0:
            break
        if t < day0 and g.c[k] is not None and g.h[k] is not None and g.l[k] is not None and g.v[k] is not None:
            bars.append(k)
    if len(bars) < int(min_bars):
        return None
    lo = min(g.l[k] for k in bars)
    hi = max(g.h[k] for k in bars)
    if hi <= lo:
        return None
    edges = [lo + (hi - lo) * b / nb for b in range(nb + 1)]
    prof = [0.0] * nb
    for k in bars:
        w, _tp = _qv(g, k)
        m = [b for b in range(nb) if edges[b + 1] >= g.l[k] and edges[b] <= g.h[k]]
        if m:
            for b in m:
                prof[b] += w / len(m)
    best = max(range(nb), key=lambda b: prof[b])  # numpy argmax: первый максимум
    return (edges[best] + edges[best + 1]) / 2.0


def signal_mr_vwap_adx(g, i, cfg):
    """-> (dict | None, reason). batch100 f14 mr_vwap_adx_mean(z=1, vw=12, ax=25), LONG и SHORT."""
    c = cfg
    if g.c[i] is None:
        return None, 'NO_BAR'
    s = sigma_d(g, i)
    if s is None or s <= 0:
        return None, 'NO_SIGMA'
    vw = vwap_n(g, i, int(c['vwap_bars']))
    if vw is None:
        return None, 'NO_VWAP'
    adx = adx_n(g, i, int(c['adx_bars']))
    if adx is None:
        return None, 'NO_ADX'
    if not adx < float(c['adx_max']):
        return None, 'NOT_RANGE'
    px = g.c[i]
    dev = (px / vw - 1.0) / s
    if dev < -float(c['z']):
        side = 'LONG'
    elif dev > float(c['z']):
        side = 'SHORT'
    else:
        return None, 'INSIDE_BAND'
    dist = abs(vw / px - 1.0)
    if not dist > 0:
        return None, 'NO_DISTANCE'
    return {'side': side, 'tp_frac': dist, 'sl_frac': float(c['sl_mult']) * dist, 'tp_px': vw,
            'target': vw, 'sigma_d': s, 'max_bars': int(c['max_hold_bars']),
            'ind': {'vwap12': vw, 'dev_sigma': round(dev, 4), 'adx14': round(adx, 4)}}, 'SIGNAL'


def signal_c7_naked_poc(g, i, cfg):
    """-> (dict | None, reason). cycle7_s1.t6 c7s1_naked_poc_v2(z=2.0, er=0.15, slm=1.5, h0=0), LONG и SHORT.
    Выход: закрытие бара 23:00 UTC тех же суток (xl/xs hr==23) и не позже H=24 баров."""
    c = cfg
    if g.c[i] is None:
        return None, 'NO_BAR'
    hr = _utc(g, i).hour
    if not (int(c['h0']) <= hr <= int(c['h_last'])):
        return None, 'OUT_OF_HOURS'
    poc = prev_day_poc(g, i, int(c['poc_bins']), int(c['poc_min_bars']))
    if poc is None or poc <= 0:
        return None, 'NO_POC'
    day0 = (g.t(i) // 86_400_000) * 86_400_000
    for k in range(i, -1, -1):
        if g.t(k) < day0:
            break
        if g.l[k] is not None and g.h[k] is not None and g.l[k] <= poc <= g.h[k]:
            return None, 'POC_TOUCHED'
    er = er_n(g, i, int(c['er_bars']))
    if er is None:
        return None, 'NO_ER'
    if not er < float(c['er_max']):
        return None, 'NOT_RANGE'
    s = sigma_d(g, i)
    if s is None or s <= 0:
        return None, 'NO_SIGMA'
    px = g.c[i]
    dev = (px / poc - 1.0) / s
    if dev < -float(c['z']):
        side = 'LONG'
    elif dev > float(c['z']):
        side = 'SHORT'
    else:
        return None, 'INSIDE_BAND'
    dist = abs(poc / px - 1.0)
    if not dist > 0:
        return None, 'NO_DISTANCE'
    bars_to_exit = int(c['exit_hour']) - hr          # бары от входа (час hr+1) до бара exit_hour включительно
    max_bars = min(int(c['max_hold_bars']), max(1, bars_to_exit))
    return {'side': side, 'tp_frac': dist, 'sl_frac': float(c['sl_mult']) * dist, 'tp_px': poc,
            'target': poc, 'sigma_d': s, 'max_bars': max_bars, 'force_exit_utc': 'DAY_23_UTC',
            'ind': {'naked_poc': poc, 'dev_sigma': round(dev, 4), 'er72': round(er, 4)}}, 'SIGNAL'


def _bes_candidate(name, sym, g, i, sig, mc):
    px = g.c[i]
    tp = sig['tp_px']
    if sig['side'] == 'LONG':
        stop = px * (1.0 - sig['sl_frac'])
        ok = stop > 0 and stop < px < tp
    else:
        stop = px * (1.0 + sig['sl_frac'])
        ok = tp < px < stop
    if not ok:
        return None, 'INVALID_PRICES'
    sp = abs(px - stop) / px * 100.0
    if sp > float(mc.get('max_stop_pct', 25.0)):
        return None, 'STOP_TOO_WIDE'
    row = dict(
        strategy=name, symbol=sym, source='BingX', frame='1h', side=sig['side'],
        signal_open_ms=g.t(i), reference_close=px, stop=stop, take=tp, fixed_take=True,
        sigma=sig['sigma_d'], stop_pct_actual=round(sp, 3),
        reward_r=round(sig['tp_frac'] / sig['sl_frac'], 4), stop_below_live_min=sp < 2.0,
        max_hold_bars=sig['max_bars'],
    )
    if name == N_MR_VWAP_ADX:
        row.update(vwap_entry=sig['target'], deviation_sigma=sig['ind']['dev_sigma'], adx14=sig['ind']['adx14'])
    else:
        row.update(naked_poc=sig['target'], deviation_sigma=sig['ind']['dev_sigma'], er72=sig['ind']['er72'],
                   force_exit_utc=sig['force_exit_utc'])
    return row, 'CANDIDATE'


def live_btc_eth_sol_candidates(root, marketdata, scan_symbols, now_ms, cfg):
    """Live-кандидаты MR_VWAP_ADX_MEAN_1H и C7S1_NAKED_POC_V2_1H (LONG и SHORT) из кэша 1h-баров, без доп. HTTP."""
    c = dict(DEFAULT, **(cfg or {}))
    info = {'status': 'OK', 'symbols': 0, 'checked': 0, 'mr_candidates': 0, 'c7_candidates': 0, 'errors': []}
    mmr = dict(DEFAULT['mr_vwap_adx_mean'], **(c.get('mr_vwap_adx_mean') or {}))
    mc7 = dict(DEFAULT['c7s1_naked_poc_v2'], **(c.get('c7s1_naked_poc_v2') or {}))
    if not c.get('enabled', True) or (not mmr.get('enabled', True) and not mc7.get('enabled', True)):
        info['status'] = 'DISABLED'
        return [], info
    cache = load_json(os.path.join(str(root), BARS_FILE), {})
    store = cache.get('bars') or {}
    syms = list(dict.fromkeys([s for s in scan_symbols] + [s for s in c['core11']]))
    info['symbols'] = len(syms)
    keep = int(c['cache_bars'])
    grids = {}
    for s in syms:
        merged = {int(b[0]): b for b in store.get(s, [])}
        bars = (marketdata or {}).get((s, '1h'))
        if bars:
            for b in bars:
                if b['t'] + H1 <= now_ms:
                    merged[b['t']] = [b['t'], b['o'], b['h'], b['l'], b['c'], b['v']]
        rows = [merged[t] for t in sorted(merged)][-keep:]
        if len(rows) >= 30:
            try:
                grids[s] = Grid([{'t': r[0], 'o': r[1], 'h': r[2], 'l': r[3], 'c': r[4], 'v': r[5]} for r in rows])
            except Exception as e:
                info['errors'].append('grid_' + type(e).__name__)
    if not grids:
        return [], info
    last_closed = min((now_ms // H1) * H1 - H1, max(g.t(g.n - 1) for g in grids.values()))
    out = []
    for s in syms:
        g = grids.get(s)
        if g is None:
            continue
        i = g.idx(last_closed)
        if i is None or g.c[i] is None:
            continue
        info['checked'] += 1
        for key, mc, fn, name, cnt in (('mr', mmr, signal_mr_vwap_adx, N_MR_VWAP_ADX, 'mr_candidates'),
                                      ('c7', mc7, signal_c7_naked_poc, N_C7_NAKED_POC, 'c7_candidates')):
            if not mc.get('enabled', True):
                continue
            try:
                sig, _why = fn(g, i, mc)
                if sig:
                    cand, _w = _bes_candidate(name, s, g, i, sig, mc)
                    if cand:
                        out.append(cand)
                        info[cnt] += 1
            except Exception as e:
                info['errors'].append(key + '_' + type(e).__name__)
    return out, info


def live_kline_long_candidates(root, marketdata, scan_symbols, now_ms, cfg):
    """Возвращает live LONG-кандидатов для C9S1_HOURNORM_CLIMAX_LONG_1H и C8S1_WEEKEND_VWAP_LONG_1H из кэша 1h-баров."""
    c = dict(DEFAULT, **(cfg or {}))
    info = {'status': 'OK', 'symbols': 0, 'checked': 0, 'c9_candidates': 0, 'c8_candidates': 0, 'errors': []}
    mc9 = dict(DEFAULT['c9s1_hournorm_climax'], **(c.get('c9s1_hournorm_climax') or {}))
    mc8 = dict(DEFAULT['c8s1_weekend_vwap'], **(c.get('c8s1_weekend_vwap') or {}))
    if not c.get('enabled', True) or (not mc9.get('enabled', True) and not mc8.get('enabled', True)):
        info['status'] = 'DISABLED'
        return [], info
    cache = load_json(os.path.join(str(root), BARS_FILE), {})
    store = cache.get('bars') or {}
    syms = list(dict.fromkeys([s for s in scan_symbols] + [s for s in c['core11']]))
    info['symbols'] = len(syms)
    keep = int(c['cache_bars'])
    grids = {}
    for s in syms:
        merged = {int(b[0]): b for b in store.get(s, [])}
        bars = (marketdata or {}).get((s, '1h'))
        if bars:
            for b in bars:
                if b['t'] + H1 <= now_ms:
                    merged[b['t']] = [b['t'], b['o'], b['h'], b['l'], b['c'], b['v']]
        rows = [merged[t] for t in sorted(merged)][-keep:]
        if len(rows) >= 30:
            try:
                grids[s] = Grid([{'t': r[0], 'o': r[1], 'h': r[2], 'l': r[3], 'c': r[4], 'v': r[5]} for r in rows])
            except Exception as e:
                info['errors'].append('grid_' + type(e).__name__)
    if not grids:
        return [], info
    last_closed = min((now_ms // H1) * H1 - H1, max(g.t(g.n - 1) for g in grids.values()))
    out = []
    for s in syms:
        g = grids.get(s)
        if g is None:
            continue
        i = g.idx(last_closed)
        if i is None or g.c[i] is None:
            continue
        info['checked'] += 1
        if mc9.get('enabled', True):
            try:
                cand, _ = c9_climax_long_candidate(s, g, i, mc9)
                if cand:
                    out.append(cand)
                    info['c9_candidates'] += 1
            except Exception as e:
                info['errors'].append('c9_' + type(e).__name__)
        if mc8.get('enabled', True):
            try:
                cand, _ = c8_weekend_vwap_long_candidate(s, g, i, mc8)
                if cand:
                    out.append(cand)
                    info['c8_candidates'] += 1
            except Exception as e:
                info['errors'].append('c8_' + type(e).__name__)
    return out, info
