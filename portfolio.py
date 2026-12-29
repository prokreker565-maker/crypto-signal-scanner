"""Портфель BingX (READ-ONLY): реконструкция сделок из исполнений, привязка к отправленным сигналам, тексты для Telegram.

Приватность (репозиторий публичный): всё считается в памяти на каждом запуске из ответов API; в state/логи ничего из этого
не пишется. Единственное исключение — «seen»-список закрытых сделок для однократных уведомлений: это фиксированной длины
список непрозрачных HMAC-SHA256(BINGX_SECRET_KEY, идентификатор сделки), без времён, символов и сумм, дополненный случайными
значениями до постоянной длины (длина не выдаёт число сделок). Подобрать сделку по такому хешу без секретного ключа нельзя."""
import hashlib
import hmac
import os
from datetime import datetime
from math import isfinite

MIN = 60_000
HOUR = 3_600_000
SEEN_LEN = 64


def _f(x, default=0.0):
    try:
        v = float(x)
        return v if isfinite(v) else default
    except (TypeError, ValueError):
        return default


def base_symbol(sym):
    return str(sym or '').upper().replace('-USDT', '').replace('USDT', '')


def _ts_ms(val):
    if val is None or val == '':
        return 0
    num = _f(val, 0.0)
    if num > 0:
        return int(num)
    if isinstance(val, str):
        s = val.strip()
        if s.endswith('Z'):
            s = s[:-1] + '+00:00'
        try:
            return int(datetime.fromisoformat(s).timestamp() * 1000)
        except ValueError:
            pass
    return 0


def norm_fill(x):
    """Приводит исполнение BingX к единому виду; None, если не хватает обязательных полей."""
    sym = base_symbol(x.get('symbol'))
    price = _f(x.get('price') if x.get('price') is not None else x.get('avgPrice'))
    qty = abs(_f(x.get('qty') if x.get('qty') is not None else x.get('volume')))
    t = _ts_ms(x.get('time')) or _ts_ms(x.get('filledTime')) or _ts_ms(x.get('filledTm'))
    side = str(x.get('side') or '').upper()
    if not sym or price <= 0 or qty <= 0 or t <= 0 or side not in ('BUY', 'SELL'):
        return None
    ps = str(x.get('positionSide') or '').upper()
    pnl = _f(x.get('realizedPnl') if x.get('realizedPnl') is not None else x.get('realizedPNL'))
    return {'sym': sym, 'side': side, 'pos_side': ps if ps in ('LONG', 'SHORT') else 'NET', 'price': price, 'qty': qty,
            't': t, 'pnl': pnl, 'fee': _f(x.get('fee') if x.get('fee') is not None else x.get('commission')),
            'oid': str(x.get('orderId') or ''), 'tid': str(x.get('tradeId') or '')}


def build_trades(fills):
    """Исполнения -> сделки. Сделка = от нулевой позиции до возврата в ноль (по символу и стороне позиции).
    {'sym','side','entry_t','entry','qty','notional','exit_t','exit','pnl','closed','fills'}; pnl = realizedPnl + комиссии."""
    rows = sorted((n for n in (norm_fill(x) for x in fills or []) if n), key=lambda n: (n['t'], n['tid'], n['oid']))
    books, out = {}, []
    for f in rows:
        key = (f['sym'], f['pos_side'])
        b = books.get(key)
        if f['pos_side'] == 'NET':
            signed = f['qty'] if f['side'] == 'BUY' else -f['qty']
        else:                                   # хедж-режим: BUY открывает LONG, SELL открывает SHORT (закрытия наоборот)
            opening = (f['side'] == 'BUY') == (f['pos_side'] == 'LONG')
            signed = f['qty'] if opening else -f['qty']
            signed = signed if f['pos_side'] == 'LONG' else -signed
        if b is None:
            b = books[key] = {'pos': 0.0, 'tr': None}
        remaining = signed
        touched = None
        while abs(remaining) > 1e-12:
            tr = b['tr']
            if tr is None:
                if touched is None and abs(f['pnl']) > 0:           # закрытие позиции, открытие которой вне окна истории — пропускаем
                    break
                side = 'LONG' if remaining > 0 else 'SHORT'
                tr = b['tr'] = {'sym': f['sym'], 'side': side, 'entry_t': f['t'], 'open_qty': 0.0, 'open_cost': 0.0,
                                'max_qty': 0.0, 'close_qty': 0.0, 'close_cost': 0.0, 'exit_t': None, 'pnl': 0.0,
                                'api_pnl': 0.0, 'fee_sum': 0.0, 'has_api_pnl': False,
                                'closed': False, 'fills': 0}
                b['pos'] = 0.0
            if touched is None:
                touched = tr
            same = (remaining > 0) == (tr['side'] == 'LONG')
            if same:
                q = abs(remaining)
                tr['open_qty'] += q; tr['open_cost'] += q * f['price']; b['pos'] += q if tr['side'] == 'LONG' else -q
                tr['max_qty'] = max(tr['max_qty'], abs(b['pos']))
                remaining = 0.0
            else:
                q = min(abs(remaining), abs(b['pos']))
                tr['close_qty'] += q; tr['close_cost'] += q * f['price']
                b['pos'] += -q if tr['side'] == 'LONG' else q
                remaining += q if remaining < 0 else -q
                tr['exit_t'] = f['t']
                if abs(b['pos']) < 1e-12:
                    tr['closed'] = True
                    out.append(b['tr']); b['tr'] = None
            tr['fills'] += 1
        if touched is not None:                  # PnL и комиссия исполнения относятся к сделке, которую оно затронуло первой
            touched['pnl'] += f['pnl'] + f['fee']
            touched['api_pnl'] += f['pnl']
            touched['fee_sum'] += f['fee']
            if f['pnl'] != 0:
                touched['has_api_pnl'] = True
            touched['last_oid'] = f['oid'] or f['tid']
    for b in books.values():
        if b['tr'] is not None:
            out.append(b['tr'])
    res = []
    for tr in out:
        entry = tr['open_cost'] / tr['open_qty'] if tr['open_qty'] else None
        if not entry:
            continue
        pnl = tr['api_pnl'] + tr['fee_sum']
        # fillHistory (резерв) не отдаёт realizedPnl: для закрытой сделки считаем PnL по ценам входа/выхода + комиссии.
        # Если realizedPnl был хотя бы у одного исполнения — оставляем точное значение API.
        if not tr['has_api_pnl'] and tr['closed'] and tr['open_qty'] > 0 and tr['close_qty'] > 0:
            gross = (tr['close_cost'] - tr['open_cost']) if tr['side'] == 'LONG' else (tr['open_cost'] - tr['close_cost'])
            pnl = gross + tr['fee_sum']
        res.append({'sym': tr['sym'], 'side': tr['side'], 'entry_t': tr['entry_t'], 'entry': entry, 'qty': tr['max_qty'],
                    'notional': entry * tr['max_qty'], 'exit_t': tr['exit_t'] if tr['closed'] else None,
                    'exit': (tr['close_cost'] / tr['close_qty']) if tr['closed'] and tr['close_qty'] else None,
                    'pnl': pnl, 'closed': tr['closed'], 'oid': tr.get('last_oid', '')})
    return sorted(res, key=lambda r: r['entry_t'])



def _side_from_levels(v):
    """Сторона сигнала по уровням (стоп выше входа → SHORT, ниже → LONG); иначе сохранённое поле side."""
    fb = str(v['side']).upper()
    try:
        e, st = float(v['entry']), float(v['stop'])
    except (TypeError, ValueError, KeyError):
        return fb
    if not (isfinite(e) and isfinite(st)) or st == e:
        return fb
    return 'SHORT' if st > e else 'LONG'


def signal_view(sent):
    """Из ps['sent'] — только те отправленные сигналы, у которых сохранены сторона/вход/стоп."""
    out = []
    for sid, v in (sent or {}).items():
        if v.get('side') and v.get('entry') and v.get('stop') and v.get('ts'):
            out.append({'id': sid, 'sym': base_symbol(v.get('symbol')), 'side': _side_from_levels(v),
                        'entry': float(v['entry']), 'stop': float(v['stop']), 't': int(v['ts']),
                        'model': v.get('strategy')})
    return out


def match(trades, signals, window_ms=2 * HOUR, price_tol=0.01, lead_ms=2 * MIN):
    """Сделка <-> сигнал: тот же символ и сторона, вход после сигнала не позже window_ms, цена входа в пределах price_tol.
    Каждый сигнал и каждая сделка используются один раз (ближайшие по времени пары первыми). Остальное — «ручная»."""
    pairs = []
    for i, tr in enumerate(trades):
        for j, sg in enumerate(signals):
            if tr['sym'] != sg['sym'] or tr['side'] != sg['side']:
                continue
            dt = tr['entry_t'] - sg['t']
            if -lead_ms <= dt <= window_ms and abs(tr['entry'] / sg['entry'] - 1) <= price_tol:
                pairs.append((abs(dt), i, j))
    used_t, used_s, res = set(), set(), {}
    for _, i, j in sorted(pairs):
        if i in used_t or j in used_s:
            continue
        used_t.add(i); used_s.add(j)
        res[i] = signals[j]
    out = []
    for i, tr in enumerate(trades):
        z = dict(tr, model=None, signal_id=None, r=None)
        sg = res.get(i)
        if sg:
            z['model'], z['signal_id'] = sg['model'], sg['id']
            risk = abs(tr['entry'] - sg['stop'])
            if tr['closed'] and tr['exit'] and risk > 0:
                z['r'] = (1 if tr['side'] == 'LONG' else -1) * (tr['exit'] - tr['entry']) / risk
        out.append(z)
    return out


def trade_hid(secret, tr):
    msg = f"{tr['sym']}|{tr['side']}|{tr['entry_t']}|{tr.get('exit_t')}|{tr.get('oid')}"
    return hmac.new(secret.encode(), msg.encode(), hashlib.sha256).hexdigest()[:20]


def _fresh_seen():
    return [os.urandom(10).hex() for _ in range(SEEN_LEN)]


def new_closures(trades, seen, now_ms, window_ms=3 * HOUR):
    """Закрытые за последние window_ms сделки, чьих хешей ещё нет в seen -> (список сделок, обновлённый seen).
    Первый запуск (seen пуст): всё, что уже закрыто, считается виденным — без уведомлений о прошлом."""
    first = not seen
    seen = list(seen) if seen else _fresh_seen()
    known = set(seen)
    fresh = []
    for tr in trades:
        if not tr['closed'] or not tr.get('hid') or tr['hid'] in known:
            continue
        if not first and now_ms - (tr['exit_t'] or 0) <= window_ms:
            fresh.append(tr)
        seen.insert(0, tr['hid']); known.add(tr['hid'])
    return fresh, seen[:SEEN_LEN]


# ---------- тексты (только Telegram) ----------

def _usd(x):
    return f"{'+' if x >= 0 else '−'}${abs(x):.2f}"


def _px(x):
    return f"{x:.6g}"


def close_text(tr):
    src = f"по сигналу {tr['model']}" if tr.get('model') else 'ручная'
    r = f" ({tr['r']:+.2f}R)" if tr.get('r') is not None else ''
    icon = '📗' if tr['pnl'] > 0 else '📕'
    return (f"{icon} Позиция закрыта: {tr['sym']} {tr['side']} · {src} · {_usd(tr['pnl'])}{r} · "
            f"вход {_px(tr['entry'])} → выход {_px(tr['exit'])}")


def per_model(trades):
    g = {}
    for tr in trades:
        if not tr['closed']:
            continue
        k = tr.get('model') or 'ручная'
        a = g.setdefault(k, {'n': 0, 'usd': 0.0, 'r': 0.0, 'nr': 0})
        a['n'] += 1; a['usd'] += tr['pnl']
        if tr.get('r') is not None:
            a['r'] += tr['r']; a['nr'] += 1
    return g


def section(positions, trades, now_ms, max_rows=8):
    """Раздел «Портфель» суточного отчёта: открытые позиции + закрытые за 24ч + реальные итоги по моделям."""
    lines = ['💼 Портфель']
    open_tr = {(t['sym'], t['side']): t for t in trades if not t['closed']}
    if positions:
        lines.append(f"Открыто ({len(positions)}):")
        for p in positions[:max_rows]:
            tr = open_tr.get((p['sym'], p['side']))
            src = f" · {tr['model']}" if tr and tr.get('model') else (' · ручная' if tr else '')
            lines.append(f"• {p['sym']} {p['side']} вход {_px(p['entry'])} · объём ${p['notional']:.2f} · uPnL {_usd(p['upnl'])}{src}")
        if len(positions) > max_rows:
            lines.append(f"… ещё {len(positions) - max_rows}")
    elif positions is not None:
        lines.append('Открытых позиций нет')
    day = [t for t in trades if t['closed'] and now_ms - (t['exit_t'] or 0) <= 24 * HOUR]
    if day:
        lines.append(f"Закрыто за 24ч ({len(day)}):")
        for t in day[-max_rows:]:
            src = f"сигнал {t['model']}" if t.get('model') else 'ручная'
            r = f" ({t['r']:+.2f}R)" if t.get('r') is not None else ''
            lines.append(f"• {t['sym']} {t['side']} · {src} · {_usd(t['pnl'])}{r}")
    else:
        lines.append('Закрыто за 24ч: нет')
    pm = per_model(trades)
    if pm:
        lines.append('Реальные итоги по моделям: ' + ' · '.join(
            f"{k} n={a['n']}, {_usd(a['usd'])}" + (f", {a['r']:+.1f}R" if a['nr'] else '')
            for k, a in sorted(pm.items(), key=lambda kv: -kv[1]['n'])[:5]))
    return '\n'.join(lines)
