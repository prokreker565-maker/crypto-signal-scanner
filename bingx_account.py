"""BingX READ-ONLY доступ к аккаунту (USDT-M перпетуалы). Только подписанные GET и жёсткий allowlist путей.

Правила безопасности (репозиторий публичный, логи публичные):
* клиент физически не умеет отправлять ничего, кроме GET на разрешённые пути (проверка ДО отправки);
* ключи, подписи, балансы, позиции, PnL не печатаются и не пишутся ни в какие файлы — только в память;
* наружу выходят лишь обобщённые статусы: 'ok' / код ошибки.
"""
import hashlib
import hmac
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

import portfolio

BASE = 'https://open-api.bingx.com'
ALLOWED_PATHS = frozenset({
    '/openApi/swap/v2/user/balance',            # баланс/эквити USDT-M
    '/openApi/swap/v2/user/positions',          # открытые позиции
    '/openApi/swap/v2/user/income',             # история PnL / комиссии / фандинг
    '/openApi/swap/v2/trade/allFillOrders',     # история исполнений (закрытые сделки, до 30 дней)
    '/openApi/swap/v2/trade/fillHistory',       # история исполнений с пагинацией (резерв, до 7 дней)
    '/openApi/swap/v2/trade/openOrders',        # открытые/условные ордера (только чтение: есть ли стоп-лосс у позиции)
})
# Явный запрет (defense in depth): даже если allowlist когда-нибудь расширят по ошибке
DENY_RE = re.compile(r'(?i)(trade/order|placeorder|cancel|close|leverage|margin|transfer|withdraw|'
                     r'positionside|listenkey|batch|replace|test|oco|twap|trigger|copytrading|subaccount|apikey)')
DAY_MS = 86_400_000


class GuardError(Exception):
    """Запрос не прошёл allowlist — до сети не доходит."""


class AccountError(Exception):
    """Обобщённая ошибка без секретов: .code — короткий безопасный код."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


def check_request(method, path, body=None, host=BASE):
    if str(method).upper() != 'GET':
        raise GuardError('only GET allowed')
    if body:
        raise GuardError('body not allowed')
    if not isinstance(path, str) or not path.startswith('/') or '?' in path or '#' in path or '..' in path or '//' in path:
        raise GuardError('bad path')
    if host != BASE:
        raise GuardError('host not allowed')
    if DENY_RE.search(path.replace('allFillOrders', 'allFills')):
        raise GuardError('denied path')
    if path not in ALLOWED_PATHS:
        raise GuardError('path not in allowlist')
    return True


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def sign(secret, query):
    return hmac.new(secret.encode(), query.encode(), hashlib.sha256).hexdigest()


class Client:
    """Подписанный GET-клиент. Ключи только в памяти, в исключениях и репрезентации их нет."""

    def __init__(self, api_key, secret, timeout=10, opener=None, clock=time.time, max_calls=16, retries=1, sleep=time.sleep):
        self._key, self._secret = api_key, secret
        self.timeout, self.clock, self.max_calls, self.calls = timeout, clock, max_calls, 0
        self.retries, self._sleep = max(0, int(retries)), sleep
        self._opener = opener or urllib.request.build_opener(_NoRedirect)

    def __repr__(self):
        return '<BingXReadOnlyClient>'

    def get(self, path, params=None):
        check_request('GET', path)                       # allowlist ДО любых действий
        for attempt in range(self.retries + 1):
            if self.calls >= self.max_calls:
                raise AccountError('call_budget')
            self.calls += 1
            q = dict(params or {})
            q['timestamp'] = int(self.clock() * 1000)
            q['recvWindow'] = 5000
            qs = urllib.parse.urlencode(q)
            url = f'{BASE}{path}?{qs}&signature={sign(self._secret, qs)}'
            req = urllib.request.Request(url, method='GET', headers={'X-BX-APIKEY': self._key,
                                                                    'User-Agent': 'WealthScanner/0.1',
                                                                    'Accept': 'application/json'})
            can_retry = attempt < self.retries and self.calls < self.max_calls
            try:
                with self._opener.open(req, timeout=self.timeout) as resp:
                    raw = resp.read()
                text = raw.decode('utf-8', errors='replace').strip()
                if not text:
                    if can_retry:
                        self._sleep(0.25)
                        continue
                    raise AccountError('empty_body')
                try:
                    doc = json.loads(text)
                except json.JSONDecodeError:
                    if can_retry:
                        self._sleep(0.25)
                        continue
                    raise AccountError('bad_json') from None
            except AccountError:
                raise
            except urllib.error.HTTPError as e:
                try:
                    doc = json.loads(e.read().decode('utf-8', errors='replace'))
                except Exception:
                    if e.code in (429, 500, 502, 503, 504) and can_retry:
                        self._sleep(0.25)
                        continue
                    raise AccountError(f'http_{e.code}') from None
            except (urllib.error.URLError, TimeoutError) as e:
                if can_retry:
                    self._sleep(0.25)
                    continue
                raise AccountError('network_' + type(e).__name__) from None
            except Exception as e:
                raise AccountError('network_' + type(e).__name__) from None
            code = str(doc.get('code', 0)) if isinstance(doc, dict) else 'bad_payload'
            if code != '0':
                raise AccountError(f'api_{code}')
            return doc.get('data')


# ---------- разбор ответов ----------

def _f(x, default=0.0):
    try:
        v = float(x)
        return v if v == v else default
    except (TypeError, ValueError):
        return default


def parse_equity(data):
    d = data.get('balance') if isinstance(data, dict) and 'balance' in data else data
    if isinstance(d, list):
        d = next((x for x in d if str(x.get('asset', 'USDT')).upper() == 'USDT'), d[0] if d else None)
    if not isinstance(d, dict):
        return None
    eq = _f(d.get('equity'), None) if d.get('equity') is not None else None
    if eq is None:
        eq = _f(d.get('balance'), 0.0) + _f(d.get('unrealizedProfit'), 0.0)
    return eq if eq > 0 else None


def parse_positions(data):
    """-> (set базовых тикеров с открытой позицией, суммарный нереализованный PnL)."""
    rows = data if isinstance(data, list) else (data or {}).get('positions', []) if isinstance(data, dict) else []
    syms, unreal = set(), 0.0
    for p in rows:
        if abs(_f(p.get('positionAmt'))) > 0:
            syms.add(str(p.get('symbol', '')).upper().replace('-USDT', '').replace('USDT', ''))
            unreal += _f(p.get('unrealizedProfit'))
    return syms, unreal


def parse_positions_detail(data):
    """Открытые позиции для раздела «Портфель» (только в память): [{'sym','side','entry','qty','notional','upnl'}]."""
    rows = data if isinstance(data, list) else (data or {}).get('positions', []) if isinstance(data, dict) else []
    out = []
    for p in rows:
        amt = _f(p.get('positionAmt'))
        if abs(amt) <= 0:
            continue
        ps = str(p.get('positionSide') or '').upper()
        side = ps if ps in ('LONG', 'SHORT') else ('LONG' if amt > 0 else 'SHORT')
        entry = _f(p.get('avgPrice') if p.get('avgPrice') is not None else p.get('entryPrice'))
        notional = abs(_f(p.get('positionValue'))) or abs(amt) * (entry or _f(p.get('markPrice')))
        lev = _f(p.get('leverage'), 0.0)
        liq = _f(p.get('liquidationPrice'), 0.0)
        mark = _f(p.get('markPrice'), 0.0)
        out.append({'sym': portfolio.base_symbol(p.get('symbol')), 'side': side, 'entry': entry, 'qty': abs(amt),
                    'notional': notional, 'upnl': _f(p.get('unrealizedProfit')),
                    'lev': lev or None, 'liq': liq if liq > 0 else None, 'mark': mark if mark > 0 else None,
                    'pid': str(p.get('positionId') or ''), 'opened': int(_f(p.get('createTime'), 0)) or None,
                    'raw_symbol': str(p.get('symbol') or '')})
    return out


STOP_TYPES = frozenset({'STOP_MARKET', 'STOP', 'TRAILING_STOP_MARKET', 'TRAILING_TP_SL', 'TRIGGER_MARKET', 'TRIGGER_LIMIT'})


def parse_open_orders(data):
    """Открытые ордера -> [{'sym','side','pos_side','type','stop'}] (только в памяти). Стоп-лосс = условный ордер типа STOP*."""
    rows = data if isinstance(data, list) else (data or {}).get('orders', []) if isinstance(data, dict) else []
    out = []
    for o in rows:
        if not isinstance(o, dict):
            continue
        ps = str(o.get('positionSide') or '').upper()
        out.append({'sym': portfolio.base_symbol(o.get('symbol')), 'side': str(o.get('side') or '').upper(),
                    'pos_side': ps if ps in ('LONG', 'SHORT') else None,
                    'type': str(o.get('type') or o.get('origType') or '').upper(),
                    'stop': _f(o.get('stopPrice'), 0.0) or None})
    return out


def parse_fills(data):
    if isinstance(data, dict):
        rows = data.get('fill_orders')
        if rows is None:
            rows = data.get('fill_history_orders')
        if rows is None:
            rows = data.get('fills')
        rows = rows or []
    else:
        rows = data or []
    return rows if isinstance(rows, list) else []


def closing_orders(fills, since_ms=0):
    """Закрывающие ордера = ордера, у чьих исполнений realizedPnl != 0."""
    ids = set()
    for x in fills:
        if _f(x.get('realizedPnl')) != 0 and int(_f(x.get('time'), 0)) >= since_ms:
            ids.add(str(x.get('orderId') or x.get('tradeId')))
    return len(ids)


def parse_date_ms(text):
    try:
        return int(datetime.strptime(str(text), '%Y-%m-%d').replace(tzinfo=timezone.utc).timestamp() * 1000)
    except ValueError:
        return 0


def peak_from_income(equity, unrealized, rows):
    """Пик эквити за окно истории дохода (только в памяти): кривая = кумулятив REALIZED_PNL+TRADING_FEE+FUNDING_FEE
    (переводы/депозиты не учитываются), текущая точка = сумма + нереализованный PnL. peak = equity + (max − текущая)."""
    trade = sorted(((int(_f(r.get('time'), 0)), _f(r.get('income'))) for r in rows
                    if r.get('incomeType') in ('REALIZED_PNL', 'TRADING_FEE', 'FUNDING_FEE')), key=lambda x: x[0])
    cum, top = 0.0, 0.0
    for _, v in trade:
        cum += v
        top = max(top, cum)
    now = cum + float(unrealized or 0.0)
    return float(equity) + max(top, now) - now


def snapshot(cfg, env, now_ms, client=None, sleep=time.sleep, report_days=0):
    """Моментальный снимок аккаунта (только в памяти). Каждая часть независима и может не получиться.

    {'ok': bool, 'reason': str|None, 'parts': {'balance','positions','pnl','history'} -> 'ok'|код,
     'equity','open_symbols','pnl_today','closed_trades'}"""
    out = {'ok': False, 'reason': None, 'parts': {}, 'equity': None, 'open_symbols': None, 'pnl_today': None, 'open_orders': None,
           'unrealized': None, 'closed_trades': None, 'pnl_prev': None, 'pnl_since': None,
           'positions': None, 'trades': None, 'balance_raw': None, 'positions_raw': None, 'peak_equity': None, 'net_pnl_since': None}
    if not cfg.get('enabled', True):
        out['reason'] = 'disabled'
        return out
    key, secret = (env.get('BINGX_API_KEY') or '').strip(), (env.get('BINGX_SECRET_KEY') or '').strip()
    if client is None:
        if not key or not secret:
            out['reason'] = 'нет ключей BINGX_API_KEY/BINGX_SECRET_KEY'
            return out
        client = Client(key, secret, timeout=float(cfg.get('timeout_s', 10)), max_calls=int(cfg.get('max_calls', 16)))
    day0 = now_ms // DAY_MS * DAY_MS

    def part(name, fn):
        try:
            out['parts'][name] = 'ok'
            return fn()
        except AccountError as e:
            out['parts'][name] = e.code
        except GuardError:
            out['parts'][name] = 'guard'
        except Exception:
            out['parts'][name] = 'error'
        return None

    if cfg.get('use_equity', True) or cfg.get('need_balance_parts'):
        raw_bal = part('balance', lambda: client.get('/openApi/swap/v2/user/balance'))
        out['equity'] = parse_equity(raw_bal) if raw_bal is not None else None
        out['balance_raw'] = raw_bal                              # только в памяти (сводка по счёту)
        if out['parts'].get('balance') == 'ok' and out['equity'] is None:
            out['parts']['balance'] = 'no_equity'
    if cfg.get('use_positions_filter', True) or cfg.get('use_daily_pnl', True):
        raw_pos = part('positions', lambda: client.get('/openApi/swap/v2/user/positions'))
        if raw_pos is not None:
            out['open_symbols'], out['unrealized'] = parse_positions(raw_pos)
            out['positions'] = parse_positions_detail(raw_pos)
            out['positions_raw'] = raw_pos                        # только в памяти (сводка по счёту)

    if cfg.get('watch_orders') and out['positions']:             # стоп-лосс виден только в открытых ордерах (GET, только в памяти)
        raw_ord = part('orders', lambda: client.get('/openApi/swap/v2/trade/openOrders'))
        if raw_ord is not None:
            out['open_orders'] = parse_open_orders(raw_ord)

    def today_pnl():
        rows = client.get('/openApi/swap/v2/user/income', {'startTime': day0, 'endTime': now_ms, 'limit': 1000})
        return sum(_f(r.get('income')) for r in (rows or [])
                   if r.get('incomeType') in ('REALIZED_PNL', 'TRADING_FEE', 'FUNDING_FEE'))
    if cfg.get('use_daily_pnl', True):
        realized = part('pnl', today_pnl)
        if realized is not None and out['unrealized'] is not None:
            out['pnl_today'] = realized + out['unrealized']

    all_fills = []

    def history():
        since = max(parse_date_ms(cfg.get('count_trades_since', '')), now_ms - 30 * DAY_MS)
        # окно для портфеля шире «с даты старта»: минимум portfolio_lookback_days (чтобы видеть вход открытых позиций)
        start = max(now_ms - 30 * DAY_MS, min(since, now_ms - int(cfg.get('portfolio_lookback_days', 7)) * DAY_MS))
        total, seen_ids = set(), set()

        def ingest(fills):
            for x in fills:
                ts_val = portfolio._ts_ms(x.get('time')) or portfolio._ts_ms(x.get('filledTime')) or portfolio._ts_ms(x.get('filledTm'))
                fid = str(x.get('tradeId') or '') + '/' + str(x.get('orderId') or '') + '/' + str(ts_val)
                if fid in seen_ids:
                    continue
                seen_ids.add(fid)
                all_fills.append(x)
                pnl_val = _f(x.get('realizedPnl') if x.get('realizedPnl') is not None else x.get('realizedPNL'))
                if pnl_val != 0 and ts_val >= since:
                    total.add(str(x.get('orderId') or x.get('tradeId')))

        def fallback_fill_history():
            lo = max(start, now_ms - 7 * DAY_MS + 60_000)
            for page in range(1, 6):
                data = client.get('/openApi/swap/v2/trade/fillHistory',
                                  {'startTs': lo, 'endTs': now_ms, 'pageIndex': page, 'pageSize': 1000})
                rows = parse_fills(data)
                ingest(rows)
                total_rows = int(_f((data or {}).get('total'), 0)) if isinstance(data, dict) else 0
                if len(rows) < 1000 or (total_rows and page * 1000 >= total_rows):
                    break
                sleep(0.25)

        t = start
        try:
            while t < now_ms:
                end = min(t + 7 * DAY_MS - 1, now_ms)
                fills = parse_fills(client.get('/openApi/swap/v2/trade/allFillOrders',
                                               {'tradingUnit': 'COIN', 'startTs': t, 'endTs': end}))
                ingest(fills)
                t = end + 1
                if t < now_ms:
                    sleep(0.25)
        except AccountError as e:
            if e.code in ('empty_body', 'bad_json', 'network_JSONDecodeError') or e.code.startswith('http_'):
                fallback_fill_history()
            else:
                raise
        return len(total)
    out['closed_trades'] = part('history', history)
    if out['parts'].get('history') == 'ok':
        try:
            trs = portfolio.build_trades(all_fills)
            secret = (env.get('BINGX_SECRET_KEY') or '').strip() or 'no-secret'
            for tr in trs:
                if tr['closed']:
                    tr['hid'] = portfolio.trade_hid(secret, tr)
            out['trades'] = trs
            since_ms = parse_date_ms(cfg.get('count_trades_since', ''))
            n_closed = sum(1 for tr in trs if tr['closed'] and (tr['exit_t'] or 0) >= since_ms)
            if n_closed or not out['closed_trades']:
                out['closed_trades'] = n_closed          # число реальных закрытых сделок (а не ордеров) для разгона риска
        except Exception:
            out['trades'] = None

    def income_sum(lo, hi):
        total, t = 0.0, lo
        while t < hi:
            end = min(t + 3 * DAY_MS - 1, hi)
            rows = client.get('/openApi/swap/v2/user/income', {'startTime': t, 'endTime': end, 'limit': 1000})
            total += sum(_f(r.get('income')) for r in (rows or [])
                         if r.get('incomeType') in ('REALIZED_PNL', 'TRADING_FEE', 'FUNDING_FEE'))
            t = end + 1
            if t < hi:
                sleep(0.25)
        return total
    if report_days and cfg.get('use_daily_pnl', True):          # только когда в этом запуске уходит суточный отчёт
        out['pnl_prev'] = part('report_pnl', lambda: income_sum(day0 - int(report_days) * DAY_MS, day0 - 1))
        since = parse_date_ms(cfg.get('count_trades_since', ''))
        if since and out['pnl_prev'] is not None:
            out['pnl_since'] = part('report_total', lambda: income_sum(since, day0 - 1))
    if cfg.get('peak_lookback_days') and out['equity'] is not None:
        # пик торговой кривой — только в памяти (никуда не пишется): из REALIZED_PNL+комиссий+funding без переводов
        lo = max(parse_date_ms(cfg.get('count_trades_since', '')), now_ms - int(cfg['peak_lookback_days']) * DAY_MS)

        def income_rows():
            rows_all, t = [], lo
            while t < now_ms:
                end = min(t + 7 * DAY_MS - 1, now_ms)
                rows = client.get('/openApi/swap/v2/user/income', {'startTime': t, 'endTime': end, 'limit': 1000})
                rows_all.extend(r for r in (rows or []) if isinstance(r, dict))
                t = end + 1
                if t < now_ms:
                    sleep(0.25)
            return rows_all
        rows = part('peak', income_rows)
        if rows is not None:
            out['peak_equity'] = peak_from_income(out['equity'], out['unrealized'] or 0.0, rows)
    if cfg.get('net_pnl_since') and out.get('ok', True) is not None:
        # чистый реализованный результат с даты старта счёта — только в памяти (никуда не пишется):
        # REALIZED_PNL + комиссии + funding, переводы не учитываются. Наружу отдаётся только знак (см. public_signals).
        lo = parse_date_ms(cfg.get('count_trades_since', ''))

        def net_rows():
            rows_all, t = [], lo
            while t < now_ms:
                end = min(t + 7 * DAY_MS - 1, now_ms)
                rows = client.get('/openApi/swap/v2/user/income', {'startTime': t, 'endTime': end, 'limit': 1000})
                rows_all.extend(r for r in (rows or []) if isinstance(r, dict))
                t = end + 1
                if t < now_ms:
                    sleep(0.25)
            return rows_all
        rows = part('net_pnl', net_rows) if lo else None
        if rows is not None:
            out['net_pnl_since'] = sum(_f(r.get('income')) for r in rows
                                       if r.get('incomeType') in ('REALIZED_PNL', 'TRADING_FEE', 'FUNDING_FEE'))
    good = [k for k, v in out['parts'].items() if v == 'ok']
    out['ok'] = bool(good)
    bad = {k: v for k, v in out['parts'].items() if v != 'ok'}
    if bad:
        out['reason'] = ', '.join(f'{k}: {v}' for k, v in sorted(bad.items()))
    return out


def status_line(snap):
    """Безопасная строка для публичного лога: без значений."""
    if snap.get('ok') and not snap.get('reason'):
        return 'account: ok'
    if snap.get('ok'):
        return f"account: partial ({snap['reason']})"
    return f"account: unavailable ({snap.get('reason')})"
