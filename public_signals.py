[... earlier output omitted: 1375 lines, 78129 characters dropped from the start ...]

def exit_modes_summary(ps, days=45):
    """Сравнение режимов выхода по закрытым A-сигналам (live+tracked): {'n', 'plain'|'partial_be'|'pyramiding': pf_stats}."""
    rows = [v for book in (ps.get('sent', {}), ps.get('virtual', {}), ps.get('paper', {})) for v in book.values()
            if v.get('status') == 'closed' and (v.get('grade') == 'A' or v.get('strategy') == 'PUMP_FADE_SHORT_15M_1H')
            and 'r_pbe' in v]
    if not rows:
        return None
    out = {'n': len(rows), 'plain': pf_stats([v['r_plain'] for v in rows]), 'partial_be': pf_stats([v['r_pbe'] for v in rows])}
    py = [v['r_pyr'] for v in rows if 'r_pyr' in v]
    if py:
        out['pyramiding'] = pf_stats(py)
    tr = [v['r_trail'] for v in rows if 'r_trail' in v]
    if tr:
        out['partial_trail'] = pf_stats(tr)
    return out


def time_exit_alerts(ps, market, now, s, open_syms):
    """По каждому отправленному сигналу, закрытому по времени (нет TP/SL за N свечей): одно сообщение «закрой вручную, если позиция
    ещё открыта». Хранит te_alert в записи сигнала (не повторяется); устаревшие (>3ч) не рассылаются."""
    out = []
    for sid, v in ps['sent'].items():
        if (v.get('status') != 'closed' or v.get('exit_reason') not in ('time_exit', 'timeout') or v.get('te_alert')
                or not (v.get('side') and v.get('entry') and v.get('stop'))):
            continue
        v['te_alert'] = True
        if now - v.get('closed_ms', now) > 3 * 3_600_000:
            continue
        sym, side = v['symbol'], v['side'].upper()
        frame = frame_of_model(v['strategy'])
        bars = market.get((sym, frame)) or []
        px = bars[-1]['c'] if bars else None
        risk = abs(float(v['entry']) - float(v['stop']))
        n = time_exit_bars(v['strategy'], s)
        hours = (n or 0) * FRAME_MS.get(frame, 3_600_000) / 3_600_000
        sent_at = datetime.fromtimestamp(v['ts'] / 1000, timezone.utc).strftime('%H:%M')
        line = f"⏱ Выход по времени: {sym} {side} ({v['strategy']}) — сигнал в {sent_at} UTC, за ~{hours:g}ч нет ни тейка, ни стопа."
        if px and risk > 0:
            r = (px - float(v['entry'])) / risk * (1 if side == 'LONG' else -1)
            line += f" Цена сейчас ≈ {px:g}, ≈ {r:+.2f}R от входа."
        line += ' Если позиция ещё открыта — закройте вручную по рынку.'
        if open_syms and sym.upper() in open_syms:
            line += ' (На BingX позиция по этому символу открыта.)'
        out.append(('PUBLIC_TIMEEXIT:' + sid, line))
    return out


def rank_models(weights, ps, now, s):
    """Недельный рейтинг моделей (live+paper) по PF среди n >= min_trades + РЕКОМЕНДАЦИИ (ничего автоматически не меняется)."""
    rc = s['ranking']
    first = {}
    for v in (ps.get('paper') or {}).values():
        first[v.get('strategy')] = min(first.get(v.get('strategy'), now), v.get('ts', now))
    rows = []
    for m, o in ((weights or {}).get('models') or {}).items():
        n = o.get('n', 0) or 0
        pf = o.get('pf')
        paper = bool(o.get('paper'))
        rec = None
        if paper:
            if n >= int(s['promote_min_trades']) and pf is not None and pf > float(s['promote_min_pf']):
                rec = 'кандидат на повышение до live'
            elif n >= int(rc['disable_min_trades']) and pf is not None and pf < float(rc['disable_pf']):
                rec = 'отключить paper-учёт (PF низкий)'
        else:
            if o.get('paused'):
                rec = 'на паузе — не включать до PF ≥ ' + f"{float(s['weighting']['unpause_pf']):g}"
            elif n >= int(rc['disable_min_trades']) and pf is not None and pf < float(rc['disable_pf']):
                rec = 'рассмотреть отключение'
            elif n >= int(rc['disable_min_trades']) and pf is not None and pf >= float(rc['boost_pf']):
                rec = 'держать/можно поднять приоритет'
        rows.append({'model': m, 'paper': paper, 'n': n, 'pf': pf, 'total_r': o.get('total_r'), 'wr_pct': o.get('wr_pct'),
                     'age_days': round((now - first[m]) / DAY_MS, 1) if m in first else None, 'recommendation': rec,
                     'ranked': n >= int(rc['min_trades']) and pf is not None})
    rows.sort(key=lambda r: (not r['ranked'], -(r['pf'] or 0), -r['n']))
    return rows


def whatif_lines(wi):
    """Таблица what-if: n и PF у сделок, прошедших/не прошедших каждый фильтр (live+paper, закрытые)."""
    if not wi:
        return []
    out = []
    for name, d in wi.items():
        a, b = d.get('pass') or {}, d.get('fail') or {}
        if not (a.get('n') or b.get('n')):
            continue
        fa = f"n={a['n']}, PF {a['pf']:.2f}" if a.get('n') else 'n=0'
        fb = f"n={b['n']}, PF {b['pf']:.2f}" if b.get('n') else 'n=0'
        out.append(f"• {name}: прошли {fa} | не прошли {fb}")
    return (['🔬 What-if по фильтрам (аннотации, сигналы не блокируют):'] + out) if out else []


def ranking_lines(rows):
    if not rows:
        return []
    out = ['🏆 Рейтинг моделей (по PF; только рекомендации, настройки сами не меняются):']
    for i, r in enumerate(rows[:12], 1):
        tag = '[paper]' if r['paper'] else '[live]'
        if r['ranked']:
            body = f"PF {r['pf']:.2f} · n={r['n']} · {r['total_r']:+.1f}R"
        else:
            body = f"данных мало (n={r['n']})"
        age = f" · {r['age_days']:g} дн." if r.get('age_days') is not None else ''
        out.append(f"{i}. {r['model']} {tag}: {body}{age}" + (f" → {r['recommendation']}" if r['recommendation'] else ''))
    return out


def dayc_blocked(ps, day_key):
    return ((ps.get('stats', {}).get('days', {}) or {}).get(day_key) or {}).get('blocked') or {}


def majors_state(ps, blocked_today, s, market, now, tier, halted, day_key):
    """Режим «только мажоры» для LIVE-сигналов: вручную (majors_only.manual) или автоматически — после шока BTC или
    срабатывания защиты за текущие сутки UTC (флаг живёт до 00:00 UTC). -> (подпись | None, множество символов | None)."""
    cfg = s['majors_only']
    syms = {x.split('-')[0].upper() for x in cfg.get('symbols') or []}
    flags = ps.setdefault('majors_flags', {})
    if flags.get('day') != day_key:
        flags.clear(); flags['day'] = day_key
    why = None
    if cfg.get('manual'):
        why = 'ручной'
    elif cfg.get('auto', True):
        if cfg.get('auto_on_shock', True):
            if btc_shock(market, now, s) or any(str(k).startswith('BTC_SHOCK') for k in blocked_today):
                flags['shock'] = True
        if cfg.get('auto_on_protection', True) and (tier in ('REDUCE', 'STOP') or halted):
            flags['protect'] = True
        why = 'авто: шок BTC' if flags.get('shock') else ('авто: защита' if flags.get('protect') else None)
    if not why or not syms:
        return None, None
    return f"{', '.join(sorted(syms))} — {why}", syms


def vwap_tags(t, regime, shock, s):
    """Аннотации VWAP_RANGE_REV_1H: VWAP/σ/ER, стоп < 2% (stop_below_live_min) и что решили бы фильтры BTC (what-if). Не блокируют."""
    out = {}
    for k in ('vwap_entry', 'sigma', 'deviation_sigma', 'er72', 'stop_pct_actual', 'reward_r', 'stop_below_live_min'):
        if k in t:
            out[k] = t[k]
    side = str(t.get('side', '')).upper()
    blocked = s.get('block_btc_4h_regimes_short' if side == 'SHORT' else 'block_btc_4h_regimes_long') or []
    out['would_block_regime'] = regime in blocked
    out['would_block_shock'] = shock == ('UP' if side == 'SHORT' else 'DOWN')
    out['would_block_filters'] = bool(out['would_block_regime'] or out['would_block_shock'])
    return out


def rs_tags(t, regime, shock, s):
    """Аннотации RS_LONG_VS_BTC_DOWN_1H: обгон BTC, доходности, объём и что РЕШИЛИ БЫ живые фильтры лонгов (what-if; paper-вход не блокируют)."""
    out = {k: t[k] for k in ('rs_outperf_pct', 'rs_coin_ret_pct', 'rs_btc_ret_pct', 'rs_vol_ratio', 'rs_btc_regime', 'stop_pct_actual') if k in t}
    blocked = s.get('block_btc_4h_regimes_long') or []
    out['would_block_regime'] = regime in blocked
    out['would_block_shock'] = shock == 'DOWN'
    out['would_block_filters'] = bool(out['would_block_regime'] or out['would_block_shock'])
    return out


def pump_tags(t, regime, shock, s):
    """Аннотации PUMP_FADE (только для статистики what-if): памп, пометки launchpad/high-vol, и что РЕШИЛИ БЫ фильтры режима BTC/шока —
    paper-вход они не блокируют."""
    out = {}
    for k in ('pump_gain_pct', 'pump_high', 'pump_low', 'launchpad_high_vol', 'new_listing', 'atr_pct_1h', 'stop_pct_actual',
              'trigger_tf', 'trigger_wick_frac', 'trigger_close_back', 'trigger_vol_ratio', 'trigger_signs', 'pump_target_1r'):
        if k in t:
            out[k] = t[k]
    blocked = s.get('block_btc_4h_regimes_short') or []
    out['would_block_regime'] = regime in blocked
    out['would_block_shock'] = shock == 'UP'
    out['would_block_filters'] = bool(out['would_block_regime'] or out['would_block_shock'])
    return out


def flags_note(row, s, market):
    """Флаги фильтров для журнала/what-if: шок BTC, ATR, 4H-фильтры (EMA50/200, RSI, Supertrend). Ничего не блокирует."""
    out = {}
    try:
        if market:
            step = FRAME_MS[row['frame']]
            out['shock'] = btc_shock(market, row['signal_open_ms'] + step, s) or 'NONE'
            ap = atr_pct(market, row)
            out['atr_flag'] = atr_flag(ap, row.get('frame'), s) or 'OK'
            out.update(filters4h.annotate(row, market, s.get('filters4h')))
    except Exception:
        pass
    return out


def note(row, s, market=None):
    """Все аннотации сигнала: CVD + funding + флаги фильтров (ничего не блокируют)."""
    return {**flags_note(row, s, market), **cvd_note(row, s), **funding_note(row, s)}


def ramp_stage(ps_state, s, real_count=None):
    """Считает закрытые live-сигналы (устойчивый счётчик, не зависит от чистки журнала) и выбирает этап."""
    cfg = s['risk_ramp']
    rs = ps_state.setdefault('ramp', {'closed': 0, 'counted': []})
    counted = set(rs.get('counted', []))
    for sid, v in ps_state['sent'].items():
        if v.get('status') == 'closed' and sid not in counted:
            counted.add(sid)
            rs['closed'] = int(rs.get('closed', 0)) + 1
    rs['counted'] = sorted(counted & set(ps_state['sent']))        # хранить id только живых записей
    thr = int(cfg.get('trades_threshold', 10))
    source = 'signals' if real_count is None else 'account'
    if real_count is not None:
        rs['acct_count'] = max(int(rs.get('acct_count', 0) or 0), int(real_count))     # непрозрачный счётчик: запасной вариант, если BingX недоступен
        base = int(real_count)
    else:                                                      # история счёта недоступна в этом запуске — не откатываемся назад
        base = max(int(rs['closed']), int(rs.get('acct_count', 0) or 0))
    count = base + int(cfg.get('offset', 0) or 0)
    forced = cfg.get('force_stage')
    if not cfg.get('enabled', True):
        name = 'full'
    elif forced in ('ramp', 'full'):
        name = forced
    else:
        name = 'ramp' if count < thr else 'full'
    return {'name': name, 'count': max(count, 0), 'threshold': thr, 'forced': forced in ('ramp', 'full'), 'source': source}


def apply_ramp(s, stage):
    """Копия настроек с рисками × factor на этапе «разгон»; на полном этапе — без изменений."""
    s = dict(s)
    if stage['name'] != 'ramp':
        return s
    f = float(s['risk_ramp'].get('factor', 0.5))
    s['risk_pct'] = round(float(s['risk_pct']) * f, 4)
    w = dict(s['weighting'])
    for k in ('priority_risk_pct', 'positive_risk_pct', 'nonpositive_risk_pct', 'default_risk_pct_other'):
        w[k] = round(float(w[k]) * f, 4)
    w['default_risk_pct'] = {m: round(float(v) * f, 4) for m, v in w['default_risk_pct'].items()}
    s['weighting'] = w
    exempt = set(s['risk_ramp'].get('exempt_low_priority_models') or [])   # эти модели не режутся рампом (остаются ≤ своего капа)
    s['low_priority_models'] = {m: (round(float(v), 4) if m in exempt else round(float(v) * f, 4))
                                for m, v in (s.get('low_priority_models') or {}).items()}
    return s


def stage_line(stage, s=None):
    cap = f"{float(stage.get('cap', (s or {}).get('risk_pct', 0))):g}%"
    if stage.get('rs') is not None:
        rs = stage['rs_info']
        if rs['fallback']:
            return f"Этап риска 1 (понижен до {rs['base']:g}%: просадка ≥{float((s or {}).get('risk_stages', {}).get('drawdown_step_down_pct', 15)):g}% от пика)"
        txt = f"Этап риска {rs['stage']}: {rs['base']:g}% на сделку, грейд A {rs['a']:g}% (потолок {rs['cap']:g}%)"
        if rs['stepped_down']:
            txt += ' · на этап ниже: просадка от пика'
        elif rs['stage'] == 1 and rs['count_ok'] and not rs['net_positive']:
            txt += ' · этап 2 не включён: ' + ('чистый результат сделок ≤ 0' if rs['pnl_known'] else 'результат сделок недоступен')
        return txt
    if stage['name'] == 'ramp':
        return f"Этап: разгон {stage['count']}/{stage['threshold']}, риск до {cap}"
    tier = ''
    if stage.get('tier') is not None:
        tier = f" · ступень {float(stage['tier']):g}%"
        if stage.get('tier_down'):
            tier += ' (на ступень ниже: просадка от пика)'
        elif stage.get('tier_peak_known') is False:
            tier += ' (пик неизвестен — нижняя ступень)'
    return f"Этап: полный риск (≥{stage['threshold']} закрытых), риск до {cap}{tier}"


def frame_of_model(model):
    m = re.search(r'_(15M|30M|1H|4H)(?:_PAPER)?$', model)
    return m.group(1).lower() if m else '1h'


FRAME_MS = {'15m': 900_000, '30m': 1_800_000, '1h': 3_600_000, '4h': 14_400_000}


def time_exit_bars(model, s):
    """Сколько свечей ТФ модели держим позицию до выхода по времени (None, если выключено)."""
    te = s['time_exit']
    if not te.get('enabled', True):
        return None
    if model in (te.get('bars_by_model') or {}):
        return int(te['bars_by_model'][model])
    return int(te['bars'].get(frame_of_model(model), 24))


def apply_time_exit(holds, s):
    """Подменяет сроки удержания paper_journal.HOLDS для моделей публичной сборки (выход по времени)."""
    if not s['time_exit'].get('enabled', True):
        return {}
    applied = {}
    for m in set(s['active_models']) | set(s.get('paper_only_models') or []):
        applied[m] = holds[m] = time_exit_bars(m, s)
    return applied


def atr_pct(market, row):
    """ATR14 (Уайлдер) на ТФ сигнала в % от close сигнальной свечи; None, если данных мало."""
    bars = market.get((row['symbol'], row['frame'])) or []
    idx = next((i for i in range(len(bars) - 1, -1, -1) if bars[i]['t'] == row['signal_open_ms']), None)
    if idx is None or idx < 20:
        return None
    seg = bars[max(0, idx - 150):idx + 1]
    val = None
    for i, b in enumerate(seg):
        prev = seg[i - 1]['c'] if i else b['c']
        tr = max(b['h'] - b['l'], abs(b['h'] - prev), abs(b['l'] - prev))
        val = tr if val is None else (val * 13 + tr) / 14
    close = seg[-1]['c']
    return val / close * 100 if close > 0 and val is not None else None


def atr_flag(pct, frame, s):
    """'LOW' / 'HIGH' / None по границам settings.atr_filter.bounds_pct[ТФ]."""
    cfg = s['atr_filter']
    if pct is None or not cfg.get('enabled', True) or frame not in cfg['bounds_pct']:
        return None
    lo, hi = cfg['bounds_pct'][frame]
    return 'LOW' if pct < lo else ('HIGH' if pct > hi else None)


def vol_ratio(market, row):
    bars = market.get((row['symbol'], row['frame'])) or []
    idx = next((i for i in range(len(bars) - 1, -1, -1) if bars[i]['t'] == row['signal_open_ms']), None)
    if idx is None or idx < 21:
        return None
    avg = sum(b['v'] for b in bars[idx - 20:idx]) / 20
    return bars[idx]['v'] / avg if avg > 0 else None


def btc_shock(market, signal_close_ms, s):
    """'DOWN' / 'UP' / None. Изменение BTC за последний закрытый 1h-бар и за 4 часа (по close) на момент сигнала."""
    cfg = s['btc_shock']
    if not cfg.get('enabled', True):
        return None
    hour = 3_600_000
    bars = sorted((b for b in (market.get(('BTC', '1h')) or []) if b['t'] + hour <= signal_close_ms),
                  key=lambda b: b['t'])
    if len(bars) < 5 or signal_close_ms - (bars[-1]['t'] + hour) >= 2 * hour:
        return None
    c = [b['c'] for b in bars]
    if min(c[-5:]) <= 0:
        return None
    ch1 = (c[-1] / c[-2] - 1) * 100
    ch4 = (c[-1] / c[-5] - 1) * 100
    h1, h4 = float(cfg['h1_pct']), float(cfg['h4_pct'])
    if ch1 <= -h1 or ch4 <= -h4:
        return 'DOWN'
    if ch1 >= h1 or ch4 >= h4:
        return 'UP'
    return None


def grade_signal(row, regime, o, vr, stop_pct, s):
    """Грейд A/B/C. Баллы: модель+PF (0..4), режим BTC (0..2), RR (0..1), объём (0..1), стоп (0..1)."""
    w = s['weighting']
    low = row['strategy'] in (s.get('low_priority_models') or {})
    n, avg, pf = o.get('n', 0) or 0, o.get('avg_r'), o.get('pf')
    ready = n >= int(w['min_trades'])
    if o.get('priority'):
        model_pts = 3.0
    elif ready and (avg or 0) > 0:
        model_pts = 2.5
    elif ready:
        model_pts = 1.0
    else:
        model_pts = 2.0
    if low:
        model_pts = min(model_pts, 1.5)
    if ready and pf is not None:
        model_pts += 1.0 if pf >= 1.5 else (0.5 if pf >= 1.0 else -1.0)
    model_pts = max(0.0, min(4.0, model_pts))
    side = row['side'].upper()
    good = 'DOWNTREND' if side == 'SHORT' else 'UPTREND'
    reg_pts = 2.0 if regime == good else (1.0 if regime == 'RANGE' else 0.0)
    risk = abs(row['reference_close'] - row['stop'])
    rr = abs((row.get('take') or row['reference_close']) - row['reference_close']) / risk if risk else 0.0
    rr_pts = 1.0 if rr >= 2.0 else (0.5 if rr >= 1.5 else 0.0)
    vol_pts = 0.0 if vr is None else (1.0 if vr >= 1.5 else (0.5 if vr >= 1.2 else 0.0))
    stop_pts = 1.0 if 2.0 <= stop_pct <= 6.0 else (0.5 if stop_pct <= 10.0 else 0.0)
    score = round(model_pts + reg_pts + rr_pts + vol_pts + stop_pts, 2)
    g = s['grading']
    grade = 'A' if score >= float(g['a_min']) else ('B' if score >= float(g['b_min']) else 'C')
    return {'grade': grade, 'score': score,
            'parts': {'model': model_pts, 'regime': reg_pts, 'rr': rr_pts, 'volume': vol_pts, 'stop': stop_pts}}


def _prune(book, now, keep_days=45, keep_closed_per_model=60):
    for sid in [k for k, v in book.items() if v.get('ts', 0) < now - keep_days * DAY_MS]:
        del book[sid]
    by_model = {}
    for sid, v in book.items():
        if v.get('status') == 'closed':
            by_model.setdefault(v.get('strategy'), []).append((v.get('closed_ms', 0), sid))
    for items in by_model.values():
        for _, sid in sorted(items)[:-keep_closed_per_model]:
            del book[sid]


def protection_disabled(prot, now_ms):
    """True, пока now < protection.disabled_until (ISO, UTC). Ошибка разбора — защита остаётся включённой."""
    until = (prot or {}).get('disabled_until')
    if not until:
        return False
    try:
        return now_ms < datetime.fromisoformat(str(until).replace('Z', '+00:00')).timestamp() * 1000
    except ValueError:
        return False


def _utc_key(ms):
    return datetime.fromtimestamp(ms / 1000, timezone.utc).strftime('%Y-%m-%d')


def report_days_due(state, now, s):
    """Сколько суток охватывает отчёт, если он должен уйти в этом запуске (иначе 0). Раз в report_every_days суток UTC."""
    if not s.get('daily_report_telegram'):
        return 0
    n = max(int(s.get('report_every_days', 1) or 1), 1)
    day0 = now // DAY_MS * DAY_MS
    if (day0 // DAY_MS) % n:
        return 0
    return 0 if 'PUBLIC_DAILY:' + _utc_key(day0) in state.get('notified', {}) else n


def _cum_update(ps, s):
    """Накопительные R и бумажная оценка $ по закрытым live-сигналам (без данных счёта; $ = R x риск% x депозит из настроек)."""
    cum = ps.setdefault('cum', {'r': 0.0, 'usd': 0.0, 'n': 0, 'ids': [], 'since_ms': None})
    seen = set(cum['ids'])
    for sid, v in ps['sent'].items():
        if v.get('status') == 'closed' and sid not in seen and isinstance(v.get('r'), (int, float)):
            seen.add(sid)
            cum['r'] += v['r']
            cum['usd'] += v['r'] * float(v.get('risk_pct', 0)) / 100 * float(s['deposit_usd'])
            cum['n'] += 1
            cum['since_ms'] = min(cum['since_ms'] or v.get('ts', 0), v.get('ts', 0))
    cum['ids'] = sorted(i for i in seen if i in ps['sent'])
    return cum


def _money(x):
    return f"{'+' if x >= 0 else '−'}${abs(x):.2f}"


def daily_report_text(ps, now, s, summary, stage, acct=None, equity=None, status=None, pf_trades=None):
    """Короткий русский отчёт за прошедшие report_every_days суток UTC. Уходит только в Telegram (в state/логи не пишется;
    в state копятся лишь R/оценка $ по бумажной модели и грубые флаги защиты)."""
    n_days = max(int(s.get('report_every_days', 1) or 1), 1)
    day0 = now // DAY_MS * DAY_MS
    lo = day0 - n_days * DAY_MS
    sent = [v for v in ps['sent'].values() if lo <= v.get('ts', 0) < day0]
    tp = sum(1 for v in sent if v.get('status') == 'closed' and v.get('exit_reason') == 'take')
    sl = sum(1 for v in sent if v.get('status') == 'closed' and v.get('exit_reason') in ('stop', 'both_stop_first'))
    te = sum(1 for v in sent if v.get('status') == 'closed' and v.get('exit_reason') in ('time_exit', 'timeout'))
    opn = sum(1 for v in sent if v.get('status') != 'closed')
    closed = [v for v in ps['sent'].values() if v.get('status') == 'closed' and lo <= v.get('closed_ms', 0) < day0]
    r_per = sum(v['r'] for v in closed)
    cum = _cum_update(ps, s)
    period = 'вчера' if n_days == 1 else f'за {n_days} сут.'
    st = status or {}
    head = {'PAUSE': '⛔ Пауза до 00:00 UTC', 'REDUCE': f"🛡 Защита: риск ×{float(s['protection'].get('reduce_factor', 0.5)):g}"}.get(
        st.get('state'), '✅ Торговля разрешена')
    if st.get('protection_off'):
        head += ' (защита по дневному убытку временно отключена)'
    if stage['name'] == 'ramp':
        stage_txt = f"разгон {stage['count']}/{stage['threshold']}" if stage.get('count') is not None else f"разгон (до {stage['threshold']} сделок)"
    else:
        stage_txt = f"полный риск (≥{stage['threshold']} сделок)"
    max_risk = float(stage.get('cap', s['risk_pct'])) * (float(s['protection'].get('reduce_factor', 0.5)) if st.get('state') == 'REDUCE' else 1.0)
    n_live = len(s['active_models'])
    paused = st.get('paused', 0)
    lines = [head,
             f"Макс. риск {max_risk:g}% · Этап: {stage_txt} · Только A: {'вкл' if s.get('only_a_signals') else 'выкл'} · "
             f"Live-моделей: {n_live - paused}" + (f" из {n_live} (на паузе {paused})" if paused else ''),
             *([f"🎯 Только мажоры: {st['majors']}"] if st.get('majors') else []),
             f"📅 Отчёт {_utc_key(lo)}" + ('' if n_days == 1 else f" — {_utc_key(day0 - DAY_MS)}") + " (UTC)",
             f"Сигналов {period}: {len(sent)} · TP {tp} · SL {sl} · по времени {te} · ещё открыто {opn}"]
    if acct and acct.get('pnl_prev') is not None:
        money = f"BingX: {_money(acct['pnl_prev'])} {period}"
        if acct.get('pnl_since') is not None:
            money += f", {_money(acct['pnl_since'])} с {s['account'].get('count_trades_since', 'старта')}"
    else:
        money = (f"оценка по сигналам: {_money(sum(v['r'] * float(v.get('risk_pct', 0)) / 100 * float(s['deposit_usd']) for v in closed))} "
                 f"{period}, {_money(cum['usd'])} всего")
    lines.append(f"Результат закрытых live: {r_per:+.2f}R {period}, {cum['r']:+.2f}R всего (n={cum['n']}) · {money}")
    if equity:
        lines.append(f"Баланс BingX: ${float(equity):.2f}")
    models = [(m, st) for m, st in ((summary.get('live_sent') or {}).get('by_model') or {}).items() if st['n']]
    if models:
        best = max(models, key=lambda kv: kv[1]['total_r'])
        worst = min(models, key=lambda kv: kv[1]['total_r'])
        f = lambda kv: f"{kv[0]} n={kv[1]['n']}, {kv[1]['total_r']:+.1f}R, PF {kv[1]['pf']:.2f}"
        lines.append(f"Лучшая live-модель: {f(best)}" + ('' if len(models) < 2 else f" · худшая: {f(worst)}"))
    else:
        lines.append('Live-модели: закрытых сделок пока нет')
    days = [ps['stats'].get('days', {}).get(_utc_key(lo + i * DAY_MS), {}) for i in range(n_days)]
    reduced = sum(d.get('risk_reduced', 0) for d in days)
    stopped = any(d.get('protect_stop') for d in days)
    lim = sum((d.get('blocked') or {}).get('DAILY_LOSS_LIMIT', 0) for d in days)
    prot = []
    if reduced:
        prot.append(f"риск ×{float(s['protection'].get('reduce_factor', 0.5)):g} на {reduced} сигн.")
    if stopped:
        prot.append('остановка сигналов (−' + f"{float(s['protection']['stop_at_pct']):g}%)")
    if lim:
        prot.append('дневной лимит −' + f"{float(s['daily_loss_limit_pct']):g}%")
    lines.append('Защита: ' + ('; '.join(prot) if prot else 'не срабатывала'))
    if acct and (pf_trades is not None or acct.get('positions') is not None):
        lines.append(portfolio.section(acct.get('positions'), pf_trades or [], now))
    pm = [(m, o['all']) for m, o in (summary.get('paper_only') or {}).items() if o['all']['n']]
    pm.sort(key=lambda kv: -kv[1]['total_r'])
    if pm:
        lines.append('Paper топ-3: ' + ' · '.join(f"{m} {o['total_r']:+.1f}R (n={o['n']})" for m, o in pm[:3]))
    return '\n'.join(lines)


def prepare(root, paper, lab, state, market, now, contracts_payload=None, settings=None):
    """Возвращает (notifications, report). notifications = [(key, text)] для telegram()."""
    s = settings or load_settings(root)
    s = dict(s)
    for k in NESTED:
        s[k] = _deep(DEFAULTS[k], s.get(k) or {})
    active = set(s['active_models'])
    paper_only = set(s.get('paper_only_models') or []) - active      # live имеет приоритет над paper
    low_priority = dict(s.get('low_priority_models') or {})
    ps = state.setdefault('public_signals', {})
    for k, d in (('sent', {}), ('virtual', {}), ('paper', {}), ('skip_log', []), ('seen_skips', {}),
                 ('stats', {'days': {}})):
        ps.setdefault(k, d)
    contracts = contract_map(contracts_payload) if contracts_payload else {}
    index = _trade_index(paper, lab)
    day0 = now // DAY_MS * DAY_MS
    day_dt = datetime.fromtimestamp(day0 / 1000, timezone.utc)
    day_key = day_dt.strftime('%Y-%m-%d')
    dayc = ps['stats'].setdefault('days', {}).setdefault(day_key, {})
    dayc.setdefault('blocked', {}); dayc.setdefault('sent_by_model', {}); dayc.setdefault('sent_by_grade', {})
    dayc.setdefault('not_sent_by_grade', {})
    send_grades = {'A'} if s.get('only_a_signals') else {'A', 'B'}
    bcfg = s.get('b_short_transition') or {}
    blcfg = s.get('b_long_by_model') or {}
    if not s['grading'].get('enabled', True):
        send_grades = {'A', 'B', 'C'}

    # 1) исходы всех отслеживаемых сигналов (отправленных и «виртуальных» моделей на паузе)
    update_outcomes(ps['sent'], index, now, market, s)
    update_outcomes(ps['virtual'], index, now, market, s)
    update_outcomes(ps['paper'], index, now, market, s)
    acct = ACCOUNT if (ACCOUNT and ACCOUNT.get('ok')) else None
    stage = ramp_stage(ps, s, acct.get('closed_trades') if acct else None)
    rscfg = s.get('risk_stages') or {}
    rs_on = bool(rscfg.get('enabled'))
    if not rs_on:
        s = apply_ramp(s, stage)                     # дальше везде эффективные риски этапа
    stage['cap'] = float(s['risk_pct'])
    deposit_public = s['deposit_usd']                # в публичные файлы идёт только настройка, не эквити счёта
    equity = acct.get('equity') if acct else None
    # ступени риска от эквити (только полный этап; пик — в памяти из истории дохода BingX, в файлы/state не попадает)
    cap_public = stage['cap']
    etcfg = s.get('equity_tiers') or {}
    so_cfg = signal_only_cfg(s)
    so_on = bool(so_cfg.get('enabled', True))
    so_matched = signal_trades(ps, acct, s) if so_on else None
    so_base = float(s['deposit_usd'])
    if so_on and so_matched is not None:
        _since = bingx_account.parse_date_ms((s.get('account') or {}).get('count_trades_since', ''))
        _net, _eq_sig, _pk_sig = signal_only_drawdown(so_matched, _since, so_base)
    eq_tier = equity_tier(etcfg, equity, acct.get('peak_equity') if acct else None) if stage['name'] != 'ramp' else None
    if so_on and eq_tier is not None:                # ступени эквити: сама ступень — по эквити, понижение за просадку — только по сделкам сигналов
        eq_tier = equity_tier(etcfg, equity, equity)           # peak = equity → просадки счёта нет
        if so_matched is not None and eq_tier is not None and _pk_sig > 0 \
                and (_pk_sig - _eq_sig) / _pk_sig * 100 >= float(etcfg.get('drawdown_step_down_pct', 15.0)):
            risks_ = [float(x) for x in etcfg.get('risk_pct', [2.0, 2.5, 3.0])]
            k_ = risks_.index(eq_tier['risk']) if eq_tier['risk'] in risks_ else 0
            if k_ > 0:
                eq_tier = dict(eq_tier, risk=risks_[k_ - 1], stepped_down=True)
    tier_factor = (eq_tier['risk'] / float(s['risk_pct'])) if (eq_tier and float(s['risk_pct']) > 0) else 1.0
    hard_cap = float(etcfg.get('hard_cap_pct', 3.0)) if etcfg.get('enabled') else None
    if eq_tier:
        stage['tier'] = eq_tier['risk']
        stage['tier_down'] = eq_tier['stepped_down']
        stage['tier_peak_known'] = eq_tier['peak_known']
        stage['cap'] = round(min(float(stage['cap']) * tier_factor, hard_cap or 1e9), 4)
    rs_stage = None
    if rs_on:
        if so_on:
            # net PnL и просадка — только по сделкам, совпавшим с отправленными сигналами; без истории сделок —
            # собственный учёт сканера по отправленным сигналам (ручные сделки не влияют)
            if so_matched is not None:
                _np, _e, _p = _net, _eq_sig, _pk_sig
            else:
                _np = sum(float(v['r']) * float(v.get('risk_pct', s['risk_pct'])) for v in ps['sent'].values()
                          if v.get('status') == 'closed' and isinstance(v.get('r'), (int, float)))
                _e = _p = None
            rs_stage = risk_stage_choice(rscfg, stage.get('count'), _np, _e, _p)
        else:
            rs_stage = risk_stage_choice(rscfg, stage.get('count'), acct.get('net_pnl_since') if acct else None,
                                         equity, acct.get('peak_equity') if acct else None)
        hard_cap = rs_stage['cap']
        stage['cap'] = rs_stage['base']
        stage['rs'] = rs_stage['stage']
        stage['rs_info'] = rs_stage
    prot_over = None
    if rs_on and rscfg.get('protection_scaled', True):
        key = 'protection_fallback' if rs_stage['fallback'] else ('protection_stage2' if rs_stage['stage'] == 2 else 'protection_stage1')
        prot_over = rscfg.get(key) or None
    if equity:
        s = dict(s, deposit_usd=round(float(equity), 2))       # размер позиции от реального эквити
    open_syms = (acct.get('open_symbols') if acct else None) or set()

    # 1b) paper-only модели: учитываем каждый зарегистрированный сигнал (БЕЗ фильтра режима BTC; режим сохраняем),
    #     в Telegram не отправляем, слоты и дневной лимит не расходуем
    for source in (paper, lab):
        for t in (source or {}).get('trades', []):
            if (isinstance(t, dict) and t.get('strategy') in paper_only and t.get('id') not in ps['paper']
                    and t.get('status') in ('pending', 'open', 'closed')):
                step_ms = {'15m': 900_000, '30m': 1_800_000, '1h': 3_600_000, '4h': 14_400_000}.get(t.get('frame'))
                if not step_ms:
                    continue
                try:
                    reg = btc_regime(market, t['signal_open_ms'] + step_ms)
                    sp = abs(t['stop'] - t['reference_close']) / t['reference_close'] * 100
                except (KeyError, TypeError, ZeroDivisionError):
                    continue
                shock = btc_shock(market, t['signal_open_ms'] + step_ms, s)
                ap = atr_pct(market, t)
                ps['paper'][t['id']] = {'ts': now, 'strategy': t['strategy'], 'symbol': t['symbol'],
                                        'side': t.get('side'), 'regime': reg, 'stop_pct': round(sp, 3),
                                        'shock': shock or 'NONE', 'atr_pct': round(ap, 3) if ap is not None else None,
                                        'atr_flag': atr_flag(ap, t.get('frame'), s) or 'OK',
                                        'signal_open_ms': t['signal_open_ms'], 'paper_only': True}
                ps['paper'][t['id']].update(note(t, s, market))
                if t.get('strategy') == 'PUMP_FADE_SHORT_15M_1H':
                    ps['paper'][t['id']].update(pump_tags(t, reg, shock, s))
                elif t.get('strategy') in ('VWAP_RANGE_REV_1H', 'VWAP_RANGE_MR_SENS_LONG_1H'):
                    ps['paper'][t['id']].update(vwap_tags(t, reg, shock, s))
                elif t.get('strategy') == 'RS_LONG_VS_BTC_DOWN_1H':
                    ps['paper'][t['id']].update(rs_tags(t, reg, shock, s))
    update_outcomes(ps['paper'], index, now, market, s)

    # 2) раз в сутки UTC (первый запуск после 00:00 UTC) — пересчёт весов
    sig = json.dumps([s['weighting'], s['risk_pct'], sorted(active), sorted(paper_only), s.get('low_priority_models'),
                      s.get('promote_min_trades'), s.get('promote_min_pf'), s.get('block_btc_4h_regimes_long'),
                      s.get('allow_btc_4h_regimes_long_by_model'),
                      s['grading'], s['atr_filter'], s['btc_shock'], stage['name']],
                     sort_keys=True)
    old = ps.get('weights') or {}
    if s['weighting'].get('enabled', True):
        prev = old.get('models')
        if old.get('day') != day_key or old.get('settings_sig') != sig:
            results = {}
            for book in (ps.get('sent', {}), ps.get('virtual', {}), ps.get('paper', {})):
                for v in book.values():
                    if v.get('status') == 'closed':
                        results.setdefault(v.get('strategy'), []).append(
                            {'r': v['r'], 'closed_ms': v['closed_ms'], 'regime': v.get('regime'),
                             'shock': v.get('shock'), 'atr_flag': v.get('atr_flag')})
            ps['weights'] = {'day': day_key, 'computed_ms': now, 'settings_sig': sig,
                             'models': compute_weights(sorted(active), results, prev, now, s,
                                                       paper_models=sorted(paper_only))}
        # модель снова стала доступна с бо́льшим капом (например, исключена из рампа): сохранённый урезанный вес
        # не должен держать её ниже её текущего значения по умолчанию (проверяется каждый запуск, без ожидания пересчёта)
        models = (ps.get('weights') or {}).get('models')
        if models:
            for m in low_priority:
                o = models.get(m)
                if o and not o.get('paused') and float(o.get('risk_pct', 0)) < default_risk(m, s):
                    models[m] = dict(o, risk_pct=default_risk(m, s))
    weights = ps.get('weights')
    _cum_update(ps, s)

    sent_today = [sid for sid, v in ps['sent'].items() if v.get('ts', 0) >= day0]
    day_r, day_pct, day_closed = realized_today(ps['sent'], now, s['risk_pct'])
    acct_day = bool(acct and acct.get('pnl_today') is not None)
    sig_day = False                                  # результат суток посчитан только по сделкам отправленных сигналов
    if so_on and acct_day:
        base = (float(equity) - acct['pnl_today']) if equity else float(s['deposit_usd'])
        base = base if base > 0 else float(s['deposit_usd'])
        if so_matched is not None:
            day_pct = signal_only_day_pct(so_matched, now, base)
        # иначе day_pct остаётся собственным учётом сканера по отправленным сигналам (realized_today)
        sig_day = True
    elif acct_day:                                   # реальный PnL суток (реализованный + комиссии + нереализованный)
        base = (float(equity) - acct['pnl_today']) if equity else float(s['deposit_usd'])
        day_pct = acct['pnl_today'] / (base if base > 0 else float(s['deposit_usd'])) * 100
    halted = day_pct <= -float((prot_over or {}).get('halt_at_pct', s['daily_loss_limit_pct']))
    prot = dict(s['protection'], **{k: v for k, v in (prot_over or {}).items() if k in ('reduce_at_pct', 'stop_at_pct')})
    tier = None
    protection_off = protection_disabled(prot, now)
    if protection_off:
        halted = False                                # временный override: никаких стопов по дневному убытку
    elif prot.get('enabled', True):
        if day_pct <= -float(prot['stop_at_pct']):
            tier = 'STOP'
        elif day_pct <= -float(prot['reduce_at_pct']):
            tier = 'REDUCE'
    protect_factor = float(prot.get('reduce_factor', 0.5)) if tier == 'REDUCE' else None
    streak = streak_info(ps, acct, dict(s, protection=prot), now, day_pct, tier, halted, _early_pf(ps, acct, s))
    block_adds = bool(tier or halted or day_pct <= -float(prot.get('reduce_at_pct', 2.0) if prot_over else s['pyramiding'].get('no_adds_day_pct', 2.0)))
    majors_label, majors_set = majors_state(ps, dayc_blocked(ps, day_key), s, market, now, tier, halted, day_key)
    notifications, skips = [], []
    try:
        notifications.extend(exit_alerts(ps, market, now, s, block_adds, open_syms))
    except Exception as e:
        print('PUBLIC exit alerts failed:', type(e).__name__)
    if s.get('time_exit_alert', True):
        notifications.extend(time_exit_alerts(ps, market, now, s, open_syms))
    account_notes = ACCOUNT if ACCOUNT is not None else None
    if account_notes is not None and (not account_notes.get('ok') or account_notes.get('reason')) \
            and s['account'].get('notify_unavailable', True) and account_notes.get('reason') != 'disabled' \
            and 'PUBLIC_ACCOUNT:' + day_key not in state.get('notified', {}):
        why = account_notes.get('reason') or 'неизвестно'
        notifications.append(('PUBLIC_ACCOUNT:' + day_key,
                              f"BingX read-only: {'недоступно' if not account_notes.get('ok') else 'частично недоступно'} ({why}). "
                              'Работаю в обычном режиме (депозит из настроек, бумажный учёт).'))

    def skip(row, reason):
        sid = row['id']
        if sid in ps['seen_skips']:
            return
        ps['seen_skips'][sid] = now
        bump(dayc['blocked'], reason_key(reason))
        entry = {'id': sid, 'strategy': row['strategy'], 'reason': reason, 'ts': now}
        ps['skip_log'].append(entry)
        skips.append(entry)
        print(f"PUBLIC SKIP {sid}: {reason}")

    candidates = []
    for source in (paper, lab):
        for t in (source or {}).get('trades', []):
            if (isinstance(t, dict) and t.get('strategy') in active and t.get('status') == 'pending'
                    and t.get('id') not in ps['sent'] and t.get('id') not in ps['virtual']
                    and now < t.get('earliest_entry_ms', 0)
                    and t.get('registered_at_ms', 0) >= now - 3 * 3_600_000):
                candidates.append(t)
    candidates.sort(key=lambda t: (t.get('registered_at_ms', 0), t['id']))

    # 3) статические фильтры: режим BTC 4H, шок BTC, ATR, минимальный стоп; затем грейд
    eligible = []
    for row in candidates:
        if row['id'] in ps['seen_skips']:
            continue
        if halted:
            skip(row, 'DAILY_LOSS_LIMIT' if acct_day else f'DAILY_LOSS_LIMIT_{day_pct:.1f}PCT'); continue
        if tier == 'STOP':
            skip(row, 'PROTECTION_STOP'); continue
        if open_syms and row['symbol'].upper() in open_syms:
            bump(dayc['blocked'], 'ACCOUNT_POSITION_OPEN')       # без id/символа в логах: позиции пользователя — приватны
            continue
        side = row['side'].upper()
        step = FRAME_MS[row['frame']]
        regime = btc_regime(market, row['signal_open_ms'] + step)
        blocked = s['block_btc_4h_regimes_short' if side == 'SHORT' else 'block_btc_4h_regimes_long']
        if side == 'LONG':
            exempt = (s.get('allow_btc_4h_regimes_long_by_model') or {}).get(row['strategy']) or []
            if exempt:
                blocked = [r for r in blocked if r not in exempt]
        if regime in blocked:
            skip(row, f'BTC_4H_{regime}_{side}'); continue
        shock = btc_shock(market, row['signal_open_ms'] + step, s)
        if (shock == 'DOWN' and side == 'LONG') or (shock == 'UP' and side == 'SHORT'):
            skip(row, f'BTC_SHOCK_{shock}_{side}'); continue
        if majors_set is not None and row['strategy'] in active and row['symbol'].upper() not in majors_set:
            skip(row, 'MAJORS_ONLY'); continue
        ap = atr_pct(market, row)
        flag = atr_flag(ap, row['frame'], s)
        if flag:
            skip(row, f'ATR_{ap:.2f}PCT_{"BELOW_MIN" if flag == "LOW" else "ABOVE_MAX"}'); continue
        if (s['funding_filter'].get('enforce_live') and row['strategy'] in active
                and funding_note(row, s).get('funding_pass') == 'FAIL'):
            skip(row, f'FUNDING_FAIL_{side}'); continue
        stop_pct = abs(row['stop'] - row['reference_close']) / row['reference_close'] * 100
        if stop_pct < float(s['min_stop_pct']):
            skip(row, f"STOP_{stop_pct:.2f}PCT_BELOW_{s['min_stop_pct']:g}PCT"); continue
        o = model_weight(weights, row['strategy'], s)
        g = grade_signal(row, regime, o, vol_ratio(market, row), stop_pct, s)
        eligible.append((row, regime, g))

    # 4) порядок отправки: оригинальные модели впереди low_priority; затем грейд A, затем вес модели
    def rank(item):
        o = model_weight(weights, item[0]['strategy'], s)
        return (item[0]['strategy'] in low_priority, item[2]['grade'], not o.get('priority'),
                -float(o.get('risk_pct', 0)), -(o.get('avg_r') or 0.0), -item[2]['score'],
                item[0].get('registered_at_ms', 0), item[0]['id'])
    eligible.sort(key=rank)

    n_today = len(sent_today)
    n_low_today = sum(1 for sid in sent_today if ps['sent'][sid].get('strategy') in low_priority)
    for row, regime, g in eligible:
        o = model_weight(weights, row['strategy'], s)
        if _has_open_duplicate((ps['sent'], ps['virtual']), index, row, now):
            skip(row, 'DUPLICATE_OPEN_TRADE_SAME_SYMBOL_MODEL'); continue
        if o.get('paused'):
            ps['virtual'][row['id']] = {'ts': now, 'strategy': row['strategy'], 'symbol': row['symbol'],
                                        'risk_pct': 0.0, 'virtual': True, 'grade': g['grade'], 'score': g['score'],
                                        'why': 'paused', **note(row, s, market)}
            skip(row, 'MODEL_PAUSED_PAPER_TRACKED_ONLY'); continue
        b_exc = bool(g['grade'] == 'B' and 'B' not in send_grades and bcfg.get('enabled', True)
                     and row['side'].upper() == 'SHORT' and regime in (bcfg.get('regimes') or []))
        b_long_exc = bool(g['grade'] == 'B' and 'B' not in send_grades and not b_exc and blcfg.get('enabled', True)
                          and row['side'].upper() == 'LONG'
                          and regime in ((blcfg.get('models') or {}).get(row['strategy']) or []))
        if g['grade'] not in send_grades and not b_exc and not b_long_exc:
            ps['virtual'][row['id']] = {'ts': now, 'strategy': row['strategy'], 'symbol': row['symbol'],
                                        'risk_pct': 0.0, 'virtual': True, 'grade': g['grade'], 'score': g['score'],
                                        'why': 'grade', **note(row, s, market)}
            bump(dayc['not_sent_by_grade'], g['grade'])
            skip(row, f"GRADE_{g['grade']}_NOT_SENT_PAPER_TRACKED"); continue
        if _signal_cap(s) and n_today >= _signal_cap(s):
            skip(row, f"MAX_SIGNALS_PER_DAY_{_signal_cap(s)}"); continue
        if _signal_cap(s) and row['strategy'] in low_priority and n_low_today >= int(s.get('low_priority_max_per_day', 2)):
            skip(row, f"LOW_PRIORITY_SLOTS_RESERVED_{int(s.get('low_priority_max_per_day', 2))}"); continue
        if rs_stage:
            risk = (rs_stage['a'] if g['grade'] == 'A' else rs_stage['base']) * (protect_factor or 1.0)
        else:
            risk = float(o.get('risk_pct', s['risk_pct'])) * (protect_factor or 1.0)
        if eq_tier and row['strategy'] not in low_priority and not b_exc and not b_long_exc:
            risk *= tier_factor                      # ступень эквити: веса масштабируются как risk_pct (2% → 2.5% / 3%)
        efr = None if rs_stage else early_full_risk(s.get('early_full_risk'), row['strategy'], g['grade'], stage)
        if efr:
            risk = max(risk, efr * (protect_factor or 1.0))
        boosted = bool(streak['active'] and not protect_factor)
        if boosted:
            risk = boosted_risk(risk, s['streak_boost'], cap=(hard_cap if (eq_tier or rs_stage) else None))
        if row['strategy'] in low_priority:          # низкоприоритетные live-модели: никогда выше своего капа (в т.ч. после бонуса серии)
            risk = min(risk, float(low_priority[row['strategy']]), float(s['low_priority_models'].get(row['strategy'], 1e9)))
        lev_max = leverage_max(s, g['grade'])
        if row['strategy'] in low_priority:          # низкоприоритетные live-модели: плечо не выше 5× (даже при грейде A)
            lev_max = min(lev_max, float(s.get('low_priority_max_leverage', 5)))
        if b_exc:                                    # B-шорт в TRANSITION: риск ≤ cap (после буста/защиты), плечо ≤ max_leverage
            risk = min(risk, float(bcfg.get('risk_cap_pct', 1.0)))
            lev_max = min(lev_max, float(bcfg.get('max_leverage', 5)))
        if b_long_exc:                               # B-лонг модели из b_long_by_model: риск ≤ cap, плечо ≤ max_leverage
            risk = min(risk, float(blcfg.get('risk_cap_pct', 2.0)))
            lev_max = min(lev_max, float(blcfg.get('max_leverage', 10)))
        if hard_cap:
            risk = min(risk, hard_cap)               # жёсткий потолок риска на сделку (включая бонус серии)
        risk = round(risk, 4)
        rs = dict(s, risk_pct=risk, max_leverage=lev_max, _symbol=row['symbol'])
        sizing = size_position(row['reference_close'], row['stop'], row['side'].upper(), rs,
                               contracts.get(row['symbol']))
        lim = None
        if not sizing.get('skip'):
            try:
                lim = limit_entry(row, s, market.get((row['symbol'], row['frame'])) if isinstance(market, dict) else None)
            except Exception:
                lim = None
            if lim:
                lsz = size_position(lim['price'], row['stop'], row['side'].upper(), dict(rs, _maker_entry_pct=lim['maker_pct']),
                                    contracts.get(row['symbol']))
                if lsz.get('skip'):
                    lim = None
                else:
                    lim['market'] = sizing           # запасной вариант «по рынку» (тейкер)
                    sizing = lsz
        if sizing.get('skip'):
            skip(row, sizing['skip']); continue
        fl = note(row, s, market)
        eq_usd = float(equity) if equity else float(s['deposit_usd'])
        send_row = dict(row, take=live_take(row, s))
        exit_lines, pyr_plan = exit_plan_lines(send_row, sizing, g['grade'], rs, stage['name'], eq_usd)
        notifications.append(('PUBLIC_SIGNAL:' + row['id'],
                              format_message(send_row, sizing, regime, rs, priority=bool(o.get('priority')),
                                             grade=g if s['grading'].get('enabled', True) else None,
                                             time_exit=time_exit_bars(row['strategy'], s), stage=stage,
                                             equity=equity, protect=protect_factor, flags=fl,
                                             majors=majors_label, exit_lines=exit_lines,
                                             streak=(streak['n'], risk) if boosted else None,
                                             b_tag=({'regime': regime, 'risk': risk, 'lev': lev_max, 'side': row['side'].upper()} if (b_exc or b_long_exc) else None),
                                             limit=lim, early=efr)))
        ps['sent'][row['id']] = {'ts': now, 'strategy': row['strategy'], 'symbol': row['symbol'],
                                 'risk_pct': round(sizing['real_risk_pct'], 4),
                                 **({} if equity else {'notional': round(sizing['notional'], 2)}),
                                 'grade': g['grade'], 'score': g['score'], 'side': side, 'entry': row['reference_close'],
                                 'stop': row['stop'], 'regime': regime, 'sig_ms': row['signal_open_ms'],
                                 'stage': stage['name'], 'take': send_row.get('take'),
                                 **({'pyr_plan': pyr_plan} if pyr_plan else {}),
                                 **({'streak': streak['n']} if boosted else {}),
                                 **({'b_transition': True} if b_exc else {}),
                                 **({'b_long_model': True} if b_long_exc else {}), **fl}
        if protect_factor:
            bump(dayc, 'risk_reduced')
        bump(dayc, 'sent'); bump(dayc['sent_by_model'], row['strategy']); bump(dayc['sent_by_grade'], g['grade'])
        if b_exc:
            bump(dayc, 'sent_b_transition')
        if b_long_exc:
            bump(dayc, 'sent_b_long_model')
        n_today += 1
        if row['strategy'] in low_priority:
            n_low_today += 1
    stop_key = 'PUBLIC_PROTECT_STOP:' + day_key
    halt_key = 'PUBLIC_HALT:' + day_key
    if tier == 'STOP':
        dayc['protect_stop'] = True
    # одно уведомление об остановке: при пересечении −stop_at ... либо (запасной предел −6.7%) сообщение о лимите
    reduce_key = 'PUBLIC_PROTECT_REDUCE:' + day_key
    if tier == 'REDUCE' and reduce_key not in state.get('notified', {}):
        notifications.append((reduce_key,
            (f"🛡 Защита: результат сделок по сигналам сканера за сутки UTC {day_pct:+.1f}% " if sig_day else f"🛡 Защита: результат по счёту BingX за сутки UTC {day_pct:+.1f}% " if acct_day else
             f"🛡 Защита: бумажный результат отправленных сигналов за сутки UTC {day_r:+.2f}R ≈ {day_pct:+.1f}% депозита ")
            + f"(порог −{float(prot['reduce_at_pct']):g}%). Риск следующих сигналов ×{protect_factor:g} до 00:00 UTC."))
    if tier == 'STOP' and not halted and stop_key not in state.get('notified', {}) \
            and halt_key not in state.get('notified', {}):
        notifications.append((stop_key,
            (f"⛔ Пауза до 00:00 UTC: результат сделок по сигналам сканера за сутки UTC {day_pct:+.1f}% " if sig_day else f"⛔ Пауза до 00:00 UTC: результат по счёту BingX за сутки UTC {day_pct:+.1f}% " if acct_day else
             f"⛔ Пауза до 00:00 UTC: бумажный результат отправленных сигналов за сутки UTC {day_r:+.2f}R ≈ {day_pct:+.1f}% депозита ")
            + f"(порог −{float(prot['stop_at_pct']):g}%). Новые сигналы не отправляются до следующих суток "
              "(00:00 UTC = 07:00 по Новосибирску)."))
    if halted and halt_key not in state.get('notified', {}) and stop_key not in state.get('notified', {}):
        notifications.append((halt_key,
            (f"⛔ Дневной лимит убытка: результат сделок по сигналам сканера за сутки UTC {day_pct:+.1f}% "
             f"(лимит −{s['daily_loss_limit_pct']:g}%). " if sig_day else
             f"⛔ Дневной лимит убытка: результат по счёту BingX за сутки UTC {day_pct:+.1f}% "
             f"(лимит −{s['daily_loss_limit_pct']:g}%). " if acct_day else
             f"⛔ Дневной лимит убытка: бумажный результат отправленных сигналов за сутки UTC "
             f"{day_r:+.2f}R ≈ {day_pct:+.1f}% депозита (лимит −{s['daily_loss_limit_pct']:g}%). ") +
            'Новые сигналы не отправляются до следующих суток (00:00 UTC = 03:00 МСК).'))
    cap_key = 'PUBLIC_CAP:' + day_key
    if _signal_cap(s) and n_today >= _signal_cap(s) and cap_key not in state.get('notified', {}):
        notifications.append((cap_key,
            f"🧱 Дневной лимит сигналов: {n_today} из {_signal_cap(s)} за сутки UTC. "
            'Новые сигналы не отправляются до следующих суток (00:00 UTC = 03:00 МСК).'))
    # 5) статистика: суточный файл + скользящая сводка (ветка state), затем недельная/суточная сводки
    _prune(ps['sent'], now); _prune(ps['virtual'], now); _prune(ps['paper'], now)
    summary = build_summary(ps, now, weights)
    summary['momentum_ls'] = momentum_ls.summary(state, s['momentum_ls'])
    if s['ranking'].get('enabled', True):
        summary['ranking'] = rank_models(weights, ps, now, s)
    summary['exit_modes'] = exit_modes_summary(ps)
    if s['promotion'].get('enabled', True):
        summary['promotion'] = promotion_candidates(ps, now, s)
    try:
        notifications.extend(promotion_alert.evaluate(ps, s, now))
    except Exception as e:
        print('PUBLIC promotion alert failed:', type(e).__name__)
    _n_loss, _fc = failure_counts(ps, now)
    summary['loss_reasons'] = {'losses': _n_loss, 'counts': _fc}
    daily = build_daily(ps, day_key, day0)
    write_stats(root, day_key, daily, summary, keep_days=int(s.get('stats_keep_days', 90)))
    iso = day_dt.isocalendar()
    week_key = f'PUBLIC_WEEKLY:{iso[0]}-W{iso[1]:02d}'
    if (s['weighting'].get('weekly_summary', True) and s['weighting'].get('enabled', True) and day_dt.weekday() == 0
            and weights and week_key not in state.get('notified', {})):
        notifications.append((week_key, weekly_summary_text(weights, summary, stage_line(stage, s) + (f"\nБаланс BingX: ${float(equity):.2f}" if equity else ''))))
    prev_dt = datetime.fromtimestamp((day0 - DAY_MS) / 1000, timezone.utc)
    prev_key = prev_dt.strftime('%Y-%m-%d')
    daily_key = 'PUBLIC_DAILY:' + day_key
    # портфель BingX: реальные сделки <-> отправленные сигналы (в памяти; наружу — только Telegram)
    pf_trades = None
    acfg = s['account']
    if acct and acct.get('trades') is not None and acfg.get('portfolio', True):
        try:
            pf_trades = portfolio.match(acct['trades'], portfolio.signal_view(ps['sent']),
                                        window_ms=int(float(acfg.get('match_window_hours', 2)) * 3_600_000),
                                        price_tol=float(acfg.get('match_price_tol_pct', 1.0)) / 100)
            fresh, ps['pf_seen'] = portfolio.new_closures(pf_trades, ps.get('pf_seen'), now,
                                                          int(float(acfg.get('close_notice_window_hours', 3)) * 3_600_000))
            if acfg.get('notify_close', True):
                for tr in fresh:                           # префикс PRIVATE: — scanner не пишет ключ (и время) в state
                    notifications.append(('PRIVATE:PFCLOSE:' + tr['hid'][:10], portfolio.close_text(tr)))
        except Exception as e:
            pf_trades = None
            print('PUBLIC portfolio failed:', type(e).__name__)
    try:
        notifications.extend(review_notes(ps, market, now, s, pf_trades))
    except Exception as e:
        print('PUBLIC review failed:', type(e).__name__)
    report_status = {'state': 'PAUSE' if (halted or tier == 'STOP') else ('REDUCE' if tier == 'REDUCE' else 'OK'),
                     'protection_off': protection_off, 'majors': majors_label,
                     'paused': sum(1 for m in s['active_models'] if ((weights or {}).get('models', {}).get(m) or {}).get('paused'))}
    if report_days_due(state, now, s):
        try:
            notifications.append((daily_key, daily_report_text(ps, now, s, summary, stage, acct, equity, status=report_status,
                                                                    pf_trades=pf_trades)))
        except Exception as e:                        # отчёт не должен ломать выдачу сигналов
            print('PUBLIC daily report failed:', type(e).__name__)
    # чистка
    cutoff = now - 3 * DAY_MS
    ps['seen_skips'] = {k: v for k, v in ps['seen_skips'].items() if v >= cutoff}
    keep_days = sorted(ps['stats']['days'])[-int(s.get('stats_keep_days', 90)):]
    ps['stats']['days'] = {k: ps['stats']['days'][k] for k in keep_days}
    ps['skip_log'] = ps['skip_log'][-300:]
    report = {'generated_ms': now, 'active_models': sorted(active), 'paper_only_models': sorted(paper_only),
              'settings': dict({k: s[k] for k in DEFAULTS if k not in ('active_models',)}, deposit_usd=deposit_public),
              'weights': weights,
              'signals_this_run': len([n for n in notifications if n[0].startswith('PUBLIC_SIGNAL:')]),
              'signals_sent_today_utc': n_today, 'day_realized_r': round(day_r, 3),
              'day_closed_trades': day_closed, 'day_result_pct_of_deposit': None if acct_day else round(day_pct, 2),
              'halted': halted, 'protection_tier': None if acct_day else tier, 'skips_this_run': skips, 'live_orders': False,
              'cvd': CVD_PROVIDER.summary() if CVD_PROVIDER else None,
              'funding': {'symbols': len(FUNDING or {}), 'enforce_live': bool(s['funding_filter'].get('enforce_live'))},
              'risk_stage': {k: v for k, v in dict(stage, cap=cap_public, **({'count': None} if stage.get('source') == 'account' else {})).items()
                             if not k.startswith('tier') and k not in ('rs', 'rs_info')},
              'account': {'used': bool(acct), 'equity_sizing': bool(equity), 'positions_filter': bool(open_syms is not None and acct and acct.get('open_symbols') is not None),
                          'daily_pnl': acct_day, 'ramp_source': stage.get('source')}}
    try:
        dest = Path(root) / 'public_signals_latest.json'
        tmp = dest.with_suffix('.tmp')
        tmp.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        tmp.replace(dest)
    except OSError:
        pass
    return notifications, report
