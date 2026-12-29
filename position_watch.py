"""Наблюдение за открытыми позициями BingX (READ-ONLY: только GET; ничего не ставит, не двигает и не закрывает).

Каждый запуск: для каждой открытой позиции проверяет условия и шлёт ТОЛЬКО в Telegram (ключ 'PRIVATE:…' — в state не пишется):
  1. no_stop  — нет стоп-лосс ордера (условный ордер типа STOP*);
  2. lev      — плечо выше max_leverage (по умолчанию 10×);
  3. plus_1r  — цена достигла +1R (R = расстояние от входа до стопа) → «закрыть 50% и перенести стоп в безубыток»;
  4. near_liq — цена ближе liq_proximity (30%) расстояния «вход → ликвидация» к цене ликвидации;
  5. pyramid  — позиция ≥ +1R и стоп в безубытке или дальше → «можно добавить», размер так, чтобы общий риск ≤ исходного (1 раз);
  6. trail    — после +1R: трейлинг-стоп «лучшая цена ∓ N×ATR» улучшает текущий стоп на ≥ alert_step_r·R (шагами, с дедупом).
Только советы: бот ничего не ставит. R для 5–6 берётся из стопа сигнала бота (после переноса стопа в БУ исходный R по ручной
позиции неизвестен — тогда подсказки 5 не будет; для 6 используется ещё не перенесённый стоп-ордер).
Приватность (репозиторий и ветка state публичные): символы, суммы, цены, ID позиций — только в тексте Telegram. В state хранится лишь
постоянной длины список непрозрачных HMAC-SHA256(BINGX_SECRET_KEY, позиция|условие) для дедупликации (дополнен случайными значениями,
как seen-список портфеля) и счётчик алертов за сутки. В лог — только «positions_checked=N alerts=M»."""
import hashlib
import hmac
import os
import time
from datetime import datetime, timezone
from math import isfinite

DEFAULT = {'enabled': True, 'alert_no_stop': True, 'max_leverage': 10.0, 'r_multiple': 1.0, 'liq_proximity': 0.3,
           'max_alerts_per_day': 6, 'min_age_min': 3, 'price_timeout_calls': 8,
           'pyramid_hint': True, 'max_add_fraction': 1.0, 'trail_hint': True, 'trail_frame': '1h', 'kline_calls': 4}
TRAIL = {'atr_mult': 2.0, 'atr_period': 14, 'alert_step_r': 0.5}
KLINES_URL = 'https://open-api.bingx.com/openApi/swap/v3/quote/klines'
FRAME_MS = {'15m': 900_000, '1h': 3_600_000, '4h': 14_400_000}
SEEN_LEN = 64
PRICE_URL = 'https://open-api.bingx.com/openApi/swap/v2/quote/price'
STOP_TYPES = frozenset({'STOP_MARKET', 'STOP', 'TRAILING_STOP_MARKET', 'TRAILING_TP_SL', 'TRIGGER_MARKET', 'TRIGGER_LIMIT'})


def _f(x, d=0.0):
    try:
        v = float(x)
        return v if isfinite(v) else d
    except (TypeError, ValueError):
        return d


def _hid(secret, pos, cond):
    ident = pos.get('pid') or f"{pos['opened'] or ''}" or datetime.now(timezone.utc).strftime('%Y-%m-%d')
    msg = f"{pos['sym']}|{pos['side']}|{ident}|{cond}"
    return hmac.new((secret or 'no-secret').encode(), msg.encode(), hashlib.sha256).hexdigest()[:20]


def _fresh_seen():
    return [os.urandom(10).hex() for _ in range(SEEN_LEN)]


def stop_for(pos, orders):
    """-> (цена стоп-лосса на убыточной стороне | None, есть_ли_стоп_ордер: True/False/None). None = ордера недоступны (не знаем)."""
    if orders is None:
        return None, None
    stops = [o for o in orders if o['sym'] == pos['sym'] and o['type'] in STOP_TYPES and o['pos_side'] in (None, pos['side'])]
    if not stops:
        return None, False
    entry = pos['entry']
    adverse = [o['stop'] for o in stops if o.get('stop') and (o['stop'] < entry if pos['side'] == 'LONG' else o['stop'] > entry)]
    if adverse:
        return min(adverse, key=lambda p: abs(p - entry)), True
    return None, True                                # стоп есть, но в безубытке/в прибыли или трейлинг — R не определён


def _rec_side(v):
    """Сторона записи сигнала по уровням (стоп выше входа → SHORT, ниже → LONG); иначе сохранённое поле side."""
    fb = str(v.get('side', '')).upper()
    try:
        e, st = float(v['entry']), float(v['stop'])
    except (TypeError, ValueError, KeyError):
        return fb
    if not (isfinite(e) and isfinite(st)) or st == e:
        return fb
    return 'SHORT' if st > e else 'LONG'


def signal_stop(pos, sent, now, tol=0.01, max_age_ms=72 * 3_600_000, include_closed=False):
    """Если позиция похожа на сигнал бота (символ/сторона/вход ±tol), берём его стоп как запасной источник R."""
    best = None
    for v in (sent or {}).values():
        if (v.get('status') == 'closed' and not include_closed) or not v.get('stop') or not v.get('entry'):
            continue
        if str(v.get('symbol', '')).upper().replace('-USDT', '') != pos['sym'] or _rec_side(v) != pos['side']:
            continue
        if now - int(v.get('ts', 0)) > max_age_ms or abs(pos['entry'] / float(v['entry']) - 1) > tol:
            continue
        if best is None or v['ts'] > best['ts']:
            best = v
    return float(best['stop']) if best else None


def be_stop(pos, orders):
    """Стоп-ордер в безубытке или в прибыли (LONG: ≥ входа, SHORT: ≤ входа) — лучший (ближе к цене) или None."""
    if not orders:
        return None
    side, entry = pos['side'], pos['entry']
    st = [o['stop'] for o in orders if o['sym'] == pos['sym'] and o['type'] in STOP_TYPES and o['pos_side'] in (None, side)
          and o.get('stop') and ((o['stop'] >= entry) if side == 'LONG' else (o['stop'] <= entry))]
    if not st:
        return None
    return max(st) if side == 'LONG' else min(st)


def pyramid_add(pos, price, r, stop):
    """Сколько монет можно добавить по цене price, чтобы при общем стопе stop убыток всей позиции ≤ исходного риска qty×R.
    qty_add ≤ qty × (R + side×(stop − entry)) / (side×(price − stop)). Комиссии не учитываются (≈)."""
    sd = 1 if pos['side'] == 'LONG' else -1
    qty, entry = abs(_f(pos.get('qty'))), pos['entry']
    gap = sd * (price - stop)
    if qty <= 0 or r <= 0 or gap <= 0:
        return 0.0
    return max(qty * (r + sd * (stop - entry)) / gap, 0.0)


def pyramid_hint(pos, price, r, stop, cfg):
    """(cond, text) или None: позиция ≥ +1R и стоп в БУ/дальше → подсказка о добавлении (один раз на позицию)."""
    if not (cfg.get('pyramid_hint', True) and price and r and r > 0 and stop):
        return None
    sd = 1 if pos['side'] == 'LONG' else -1
    entry = pos['entry']
    if sd * (price - entry) < r or sd * (stop - entry) < 0:
        return None
    qty = abs(_f(pos.get('qty')))
    add = min(pyramid_add(pos, price, r, stop), qty * float(cfg.get('max_add_fraction', 1.0)))
    if add <= 0:
        return None
    same = add >= qty * 0.999
    return ('pyramid', f"➕ {pos['sym']}-USDT {pos['side']}: позиция ≥ +1R, стоп в безубытке ({stop:g}). "
                       + ("Можно добавить тем же объёмом" if same else "Можно добавить")
                       + f", общий риск не выше исходного: до {add:.6g} монет (≈${add * price:.2f}) по ≈{price:g}, "
                         f"общий стоп {stop:g}. Только совет — бот ничего не ставит.")


def atr(bars, period=14):
    prev, a, trs = None, None, []
    for b in bars:
        tr = b['h'] - b['l'] if prev is None else max(b['h'] - b['l'], abs(b['h'] - prev), abs(b['l'] - prev))
        prev = b['c']
        if a is None:
            trs.append(tr)
            if len(trs) >= period:
                a = sum(trs[-period:]) / period
        else:
            a = (a * (period - 1) + tr) / period
    return a


def trail_hint(pos, bars, r, cur_stop, tcfg, frame='1h'):
    """(cond, text) или None. После +1R (по лучшей цене с открытия): trail = лучшая ∓ atr_mult×ATR, не хуже БУ (входа);
    подсказка, если trail лучше текущего стопа на ≥ alert_step_r·R. cond содержит номер шага (дедуп по шагам)."""
    tcfg = dict(TRAIL, **(tcfg or {}))
    if not (bars and r and r > 0 and cur_stop):
        return None
    sd = 1 if pos['side'] == 'LONG' else -1
    entry = pos['entry']
    a = atr(bars, int(tcfg['atr_period']))
    since = [b for b in bars if not pos.get('opened') or b['t'] + FRAME_MS.get(frame, 3_600_000) > pos['opened']]
    if not a or not since:
        return None
    best = max(b['h'] for b in since) if sd == 1 else min(b['l'] for b in since)
    if sd * (best - entry) < r:
        return None
    lvl = best - sd * float(tcfg['atr_mult']) * a
    lvl = max(lvl, entry) if sd == 1 else min(lvl, entry)
    step = float(tcfg.get('alert_step_r', 0.5)) * r
    if sd * (lvl - cur_stop) < step:
        return None
    k = int(sd * (lvl - entry) // step)
    return (f'trail:{k}', f"📈 {pos['sym']}-USDT {pos['side']}: трейлинг-стоп можно подтянуть до {lvl:g} "
                          f"(лучшая цена {best:g} {'−' if sd == 1 else '+'} {float(tcfg['atr_mult']):g}×ATR {frame} {a:.6g}); "
                          f"текущий стоп {cur_stop:g}. Только совет — бот ничего не двигает.")


def fetch_klines(fetch, pos, frame, now_ms, limit=100):
    try:
        sym = pos.get('raw_symbol') or f"{pos['sym']}-USDT"
        doc = fetch(KLINES_URL, {'symbol': sym, 'interval': frame, 'limit': limit})
        step = FRAME_MS.get(frame, 3_600_000)
        out = []
        for x in (doc or {}).get('data') or []:
            try:
                b = {'t': int(x['time']), 'o': float(x['open']), 'h': float(x['high']), 'l': float(x['low']), 'c': float(x['close'])}
            except (KeyError, TypeError, ValueError):
                continue
            if b['t'] + step <= now_ms and min(b['o'], b['h'], b['l'], b['c']) > 0:
                out.append(b)
        return sorted(out, key=lambda b: b['t'])
    except Exception:
        return None


def fetch_price(fetch, pos):
    try:
        sym = pos.get('raw_symbol') or f"{pos['sym']}-USDT"
        doc = fetch(PRICE_URL, {'symbol': sym})
        d = (doc or {}).get('data')
        d = d[0] if isinstance(d, list) and d else d
        px = _f(d.get('price') if isinstance(d, dict) else None)
        return px if px > 0 else None
    except Exception:
        return None


def conditions(pos, price, stop, has_stop, cfg, age_min=None):
    """-> список (condition, text). Чистая функция: никаких запросов."""
    out, side, entry, sym = [], pos['side'], pos['entry'], pos['sym']
    head = f"{sym}-USDT {side}"
    # 4) ликвидация
    liq = pos.get('liq')
    if liq and price and entry:
        d_total = abs(liq - entry)
        d_left = (price - liq) if side == 'LONG' else (liq - price)
        if d_total > 0 and d_left <= float(cfg.get('liq_proximity', 0.3)) * d_total:
            out.append(('near_liq', f"🚨 {head}: цена близко к ликвидации — осталось {max(d_left, 0) / d_total * 100:.0f}% "
                                    f"пути от входа до ликвидации (≈{liq:g}, цена {price:g}). Добавь маржу, сократи позицию или закрой."))
    # 1) нет стопа
    if cfg.get('alert_no_stop', True) and has_stop is False and (age_min is None or age_min >= float(cfg.get('min_age_min', 3))):
        out.append(('no_stop', f"⚠️ {head}: у открытой позиции нет стоп-лосса. Поставь стоп сразу."))
    # 2) плечо
    lev = pos.get('lev')
    if lev and lev > float(cfg.get('max_leverage', 10)):
        out.append(('lev', f"⚠️ {head}: плечо {lev:g}× выше {float(cfg.get('max_leverage', 10)):g}×. Снизь плечо или размер позиции."))
    # 3) +1R
    if stop and price and entry:
        r = (entry - stop) if side == 'LONG' else (stop - entry)           # R > 0 только для стопа на убыточной стороне
        if r > 0:
            target = entry + float(cfg.get('r_multiple', 1.0)) * r if side == 'LONG' else entry - float(cfg.get('r_multiple', 1.0)) * r
            if (price >= target) if side == 'LONG' else (price <= target):
                out.append(('plus_1r', f"✅ {head}: цена достигла +{float(cfg.get('r_multiple', 1.0)):g}R (≈{target:g}). "
                                       f"Закрыть 50% и перенести стоп в безубыток."))
    return out


def run(state, acct, settings, fetch, env, now_ms, sent=None):
    """-> (notifications [(key, text)], info {'positions_checked','alerts'}). Ничего не пишет в лог кроме счётчиков (печатает вызывающий)."""
    cfg = dict(DEFAULT, **(settings.get('position_watch') or {}))
    info = {'positions_checked': 0, 'alerts': 0, 'orders': None}
    if not cfg.get('enabled', True) or not acct or not acct.get('ok') or acct.get('positions') is None:
        return [], info
    positions = acct['positions']
    orders = acct.get('open_orders')                       # None -> стоп-ордера недоступны: «нет стопа» не утверждаем
    info['orders'] = 'ok' if orders is not None else (acct.get('parts') or {}).get('orders', 'n/a')
    pw = state.setdefault('public_signals', {}).setdefault('pos_watch', {})
    seen = list(pw.get('seen') or _fresh_seen())
    known = set(seen)
    day = datetime.fromtimestamp(now_ms / 1000, timezone.utc).strftime('%Y-%m-%d')
    if pw.get('day') != day:
        pw['day'], pw['n'] = day, 0
    secret = (env.get('BINGX_SECRET_KEY') or '').strip()
    notes, prices_left = [], int(cfg.get('price_timeout_calls', 8))
    kl_left = int(cfg.get('kline_calls', 4))
    trc = settings.get('trailing_runner') or {}
    tcfg = {k: trc[k] for k in ('atr_mult', 'atr_period', 'alert_step_r') if k in trc}
    if trc and not trc.get('enabled', True):
        cfg['trail_hint'] = False
    for pos in positions:
        info['positions_checked'] += 1
        price = pos.get('mark')
        if not price and prices_left > 0:
            prices_left -= 1
            price = fetch_price(fetch, pos)
        stop, has_stop = stop_for(pos, orders)
        if stop is None and has_stop is not True:           # запасной источник R — стоп сигнала бота (если стопа нет/ордера недоступны)
            stop = signal_stop(pos, sent, now_ms)
        age = (now_ms - pos['opened']) / 60_000 if pos.get('opened') else None
        conds = conditions(pos, price, stop, has_stop, cfg, age)
        # исходный R: стоп сигнала бота (в т.ч. уже закрытого по журналу), иначе ещё не перенесённый стоп-ордер
        sig = signal_stop(pos, sent, now_ms, include_closed=True)
        r0 = None
        for st0 in (sig, stop):
            if st0:
                rr = (pos['entry'] - st0) if pos['side'] == 'LONG' else (st0 - pos['entry'])
                if rr > 0:
                    r0 = rr
                    break
        bst = be_stop(pos, orders)
        ph = pyramid_hint(pos, price, r0 if sig else None, bst, cfg) if bst else None
        if ph:
            conds.append(ph)
        cur = bst or (stop if has_stop else None)
        sd = 1 if pos['side'] == 'LONG' else -1
        if (cfg.get('trail_hint', True) and r0 and cur and price and sd * (price - pos['entry']) >= r0 * 0.5
                and kl_left > 0):
            kl_left -= 1
            frame = str(cfg.get('trail_frame', '1h'))
            th = trail_hint(pos, fetch_klines(fetch, pos, frame, now_ms), r0, cur, tcfg, frame)
            if th:
                conds.append(th)
        for cond, text in conds:
            h = _hid(secret, pos, cond)
            if h in known:
                continue
            if int(pw.get('n', 0)) >= int(cfg.get('max_alerts_per_day', 6)):
                continue                                   # лимит суток: не помечаем «виденным» — напомним позже, если условие сохранится
            seen.insert(0, h); known.add(h)
            pw['n'] = int(pw.get('n', 0)) + 1
            notes.append(('PRIVATE:POSWATCH:' + h, text))
            info['alerts'] += 1
    pw['seen'] = seen[:SEEN_LEN]
    return notes, info
