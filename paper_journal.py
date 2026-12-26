"""Prospective PAPER tracker: next completed bar open, SL-first ambiguity, costs.
No exchange keys, account data, trades or executable orders."""
from collections import defaultdict
from math import isfinite
from bull_long_regime import ALIAS_HOLDS, VERSION as BULL_LONG_VERSION
from hourly_entry_guard import rejection as entry_guard_rejection
STEPS={'15m':900000,'30m':1800000,'1h':3600000,'4h':14400000}
FEE=0.0005
SLIP=0.0005
TARGET_POLICY = 'NET_2R_FROM_ACTUAL_ENTRY_V1_20261127'
BALANCED_POLICY = 'NET_REWARD_TO_STOP_V1_20261202'
FULL_STOP_POLICY = 'NET_2X_FULL_PLANNED_STOP_V1_20261203'
FULL_STOP_REWARD_RATIO = 2.
FUNDING_RESERVE = .0005


def required_target_r(entry,stop,side,slip=SLIP,fee=FEE,ratio=1.):
    sign=1 if side=='LONG' else -1
    risk=sign*(entry-stop)
    stop_fill=stop*(1-sign*slip)
    loss=sign*(entry-stop_fill)+fee*(entry+stop_fill)
    if side not in ('LONG','SHORT') or risk<=0 or ratio<=0 or not isfinite(ratio):
        raise ValueError('invalid planned stop risk')
    return ratio*loss/risk


def target_2r(entry, stop, side, slip=SLIP, fee=FEE, target_net_r=2.):
    """Raw target whose modeled net profit is 2 * abs(entry-stop).

    Entry already includes entry slippage. Solve the same exit-slippage and
    two-sided fee equation as _close. Funding is not modeled by this ledger.
    """
    direction = 1 if side == 'LONG' else -1
    risk = direction * (entry-stop)
    if side not in ('LONG', 'SHORT') or risk <= 0 or not isfinite(target_net_r) or target_net_r<=0:
        raise ValueError('stop must be on the loss side of entry')
    exit_fill = (target_net_r*risk + (direction+fee)*entry)/(direction-fee)
    take = exit_fill/(1-direction*slip)
    if not isfinite(take) or take <= 0 or direction*(take-entry) <= 0:
        raise ValueError('2R target is not a valid positive price')
    return take


def planned_stop_loss(entry, stop, side, slip=SLIP, fee=FEE):
    """Cost per unit if the modeled stop fills, including the funding reserve."""
    direction = 1 if side == 'LONG' else -1
    if (side not in ('LONG', 'SHORT')
            or not all(isfinite(x) and x > 0 for x in (entry, stop))
            or direction * (entry - stop) <= 0):
        raise ValueError('invalid planned stop')
    stop_fill = stop * (1 - direction * slip)
    loss = direction * (entry - stop_fill) + fee * (entry + stop_fill)
    return loss + entry * FUNDING_RESERVE


def _full_stop_target(entry, stop, side, slip):
    loss = planned_stop_loss(entry, stop, side, slip)
    # Reserve funding on either outcome. Journal PnL still excludes actual funding.
    profit_before_funding = FULL_STOP_REWARD_RATIO * loss + entry * FUNDING_RESERVE
    target_net_r = profit_before_funding / abs(entry - stop)
    take = target_2r(entry, stop, side, slip, target_net_r=target_net_r)
    return take, target_net_r, loss


def with_full_stop_policy(candidate):
    """Opt new main-journal candidates into 2:1 on the complete planned risk."""
    if candidate.get('fixed_take'):               # модели с собственной целью (VWAP_RANGE_REV_1H): тейк не пересчитывается
        return dict(candidate)
    c = dict(candidate, paper_target_policy=FULL_STOP_POLICY)
    c['signal_take_before_2r'] = c['take']
    try:
        take, target_net_r, loss = _full_stop_target(
            c['reference_close'], c['stop'], c['side'], c.get('paper_slippage_each_side', SLIP))
        c.update(take=take, paper_target_net_r=target_net_r,
                 paper_planned_stop_loss_at_registration=loss)
    except (ValueError, TypeError, KeyError):
        c['paper_target_error'] = 'INVALID_FULL_STOP_TARGET'
    return c


def with_2r_policy(candidate):
    """Explicit scanner opt-in; old journal rows and research fixtures retain policy."""
    c = dict(candidate)
    c['signal_take_before_2r'] = c['take']
    try:
        if c.get('paper_reward_to_stop_ratio'):
            c['paper_target_net_r']=required_target_r(c['reference_close'],c['stop'],c['side'],
                c.get('paper_slippage_each_side',SLIP),ratio=c['paper_reward_to_stop_ratio'])
        c['take'] = target_2r(c['reference_close'], c['stop'], c['side'],
                               c.get('paper_slippage_each_side', SLIP),
                               target_net_r=c.get('paper_target_net_r',2.0))
    except (ValueError, TypeError, KeyError):
        c['paper_target_error'] = 'INVALID_2R_TARGET'
    c['paper_target_policy'] = BALANCED_POLICY if c.get('paper_reward_to_stop_ratio') else TARGET_POLICY
    return c
HOLDS={'CLAUDE_SHORT_4H_RESTORED':30,'KASKAD_SHORT_1H':12,
       'REVERSAL_LONG_4H_BINGX':30,'OP_CRASH10_72H_SHORT_PAPER':12,
       'AAVE_CRASH5_72H_LONG_PAPER':12,
       'WATCH_PHOENIX_PROXY_LONG_1H':12,
       'WATCH_PHOENIX_NO_BTC_PROXY_LONG_1H':12,
       'WATCH_CONTINUATION_PROXY_SHORT_1H':12,
       'DOT_EMA_CROSS_SHORT':12,
       'SOL_BB_BREAK_LONG':12,
       'AVAX_RSI_RECOVERY_LONG':30,
       'FLAG_SHORT_4H_PROXY':30,
       'LEADER_RELATIVE_STRENGTH_PROXY_LONG_1H':12,
       'BOUNCE_RESISTANCE_EARLY_PROXY_SHORT_1H':12,
       'BOUNCE_RESISTANCE_CONFIRMED_PROXY_SHORT_1H':12,
       'MTF_ALIGNED_TREND_PROXY_LONG_15M':48,
       'MTF_ALIGNED_TREND_PROXY_SHORT_15M':48,
       'SWEEP_REVERSAL_LONG_1H':12,
       'SWEEP_REVERSAL_SHORT_1H':12,
       'BREAK_RETEST_SHORT_1H':12,
       'ROLLING_VWAP_REV_LONG_15M':48,
       'ROLLING_VWAP_REV_SHORT_15M':48,
       'SMC_BOS_OB_SHORT_15M':48,
       'SMC_BOS_FVG_SHORT_15M':48,
       'SMC_BOS_OB_FVG_SHORT_15M':48,
       'SMR_DERIV_SHORT_15M':48,
       'SMR_DERIV_LONG_15M':48,
       'BB_SQUEEZE_LONG_1H':12,
       'BB_SQUEEZE_SHORT_1H':12,
       'EMA_PULLBACK_LONG_1H':12,
       'EMA_PULLBACK_SHORT_1H':12,
       'FAILED_BREAKDOWN_LONG_1H':12,
       'OI_PRICE_EXPANSION_PROXY_LONG_1H':12,
       'OI_PRICE_EXPANSION_PROXY_SHORT_1H':12,
       'OI_SHORT_SQUEEZE_PROXY_LONG_1H':12,
       'WEAK_BREAKDOWN_RAW_SHORT_4H_PAPER':18,
       'WEAK_BREAKDOWN_ALT_TREND_SHORT_4H_PAPER':18,
       'WEAK_BREAKDOWN_VOLUME_GUARD_SHORT_4H_PAPER':18,
       'VP_SUPPORT_LONG_1H':12,'OVERSOLD_HL_BREAK_LONG_1H':12,'CVD_DIVERGENCE_REV_1H':12,
       'PUMP_FADE_SHORT_15M_1H':48,'VWAP_RANGE_REV_1H':48,'VWAP_RANGE_MR_SENS_LONG_1H':48,'C9S1_HOURNORM_CLIMAX_LONG_1H':24,'C8S1_WEEKEND_VWAP_LONG_1H':48,'MR_VWAP_ADX_MEAN_1H':48,'C7S1_NAKED_POC_V2_1H':24,'RS_LONG_VS_BTC_DOWN_1H':24,'NEWS_IMPULSE_15M':8,'LIQ_CONTINUATION_15M':8,'LIQ_REVERSAL_15M':8,'BREAKOUT_OI_VOL_4H':12,'OI_PRICE_EXPANSION_REAL_OI_SHORT_1H':12,'OI_PRICE_EXPANSION_REAL_OI_LONG_1H':12}
HOLDS.update(ALIAS_HOLDS)
FINAL={'closed','invalid','unverifiable'}
# PUBLIC: scanner.py ставит 'time_exit' (выход по времени); по умолчанию прежнее значение 'timeout'
TIME_EXIT_REASON='timeout'

def _registration_result(audit, reason, accepted=False):
    if audit is not None:
        audit['reason'] = reason
    return accepted


def register(journal, c, *, audit=None):
    if c.get('paper_target_error'):return _registration_result(audit, c['paper_target_error'])
    if c.get('source')!='BingX' or c.get('strategy') not in HOLDS:return _registration_result(audit, 'UNSUPPORTED_SOURCE_OR_MODEL')
    if c.get('side') not in ('LONG','SHORT') or c.get('frame') not in STEPS:return _registration_result(audit, 'INVALID_SIDE_OR_FRAME')
    px,stop,take=c.get('reference_close'),c.get('stop'),c.get('take')
    if not all(isinstance(v,(float,int)) and v>0 for v in (px,stop,take)):return _registration_result(audit, 'INVALID_PRICE')
    if c['side']=='LONG' and not stop<px<take:return _registration_result(audit, 'INVALID_LONG_STOP_TARGET')
    if c['side']=='SHORT' and not take<px<stop:return _registration_result(audit, 'INVALID_SHORT_STOP_TARGET')
    t=c.get('signal_open_ms');step=STEPS[c['frame']]
    if not isinstance(t,int) or t<1_000_000_000_000 or t%step:return _registration_result(audit, 'INVALID_SIGNAL_TIME')
    key=f"{c['symbol']}:{c['frame']}:{c['strategy']}:{t}"
    slip=c.get('paper_slippage_each_side',SLIP)
    if not isinstance(slip,(int,float)) or not SLIP<=slip<=.005:return _registration_result(audit, 'INVALID_SLIPPAGE')
    planned_loss = c.get('paper_planned_stop_loss_at_registration')
    if c.get('paper_target_policy') == FULL_STOP_POLICY and (
            not isinstance(planned_loss, (int, float)) or not isfinite(planned_loss) or planned_loss <= 0):
        return _registration_result(audit, 'INVALID_FULL_STOP_TARGET')
    rows=journal.setdefault('trades',[])
    if any(x['id']==key for x in rows):return _registration_result(audit, 'DUPLICATE_ID')
    # Publication time is measured only by the scanner during registration.
    # Never assume a next-bar OPEN that happened before the signal was seen.
    observed=c.get('registered_at_ms')
    if observed is not None:
        if (not isinstance(observed,int) or
            observed<t+step or observed>=t+2*step):
            reason = ('REGISTRATION_WINDOW_EXPIRED' if isinstance(observed, int) and observed >= t+2*step else 'INVALID_OBSERVATION_TIME')
            return _registration_result(audit, reason)
        earliest_entry=((observed//step)+1)*step
        entry_policy='OBSERVED_NEXT_FUTURE_OPEN'
    else:
        # Preserve existing manually created/research records; disclose that
        # their assumed next-open execution was not timestamp-audited.
        earliest_entry=t+step
        entry_policy='LEGACY_NEXT_OPEN_UNOBSERVED'
    # No overlapping virtual positions for the same experimental model/coin.
    if c['strategy'].startswith(('WATCH_', 'LEADER_', 'BOUNCE_', 'MTF_', 'SWEEP_', 'BREAK_', 'ROLLING_', 'BB_', 'EMA_', 'FAILED_', 'OI_', 'WEAK_BREAKDOWN_', 'SMC_', 'SMR_', 'BULL_REV_V1_', 'BULL_TREND_V1_', 'VP_', 'OVERSOLD_', 'CVD_', 'BREAKOUT_', 'NEWS_', 'LIQ_', 'PUMP_', 'VWAP_RANGE_', 'RS_LONG_', 'C9S1_', 'C8S1_', 'MR_VWAP_ADX_', 'C7S1_')) and any(
        x['symbol']==c['symbol'] and x['strategy']==c['strategy']
        and x['status'] in ('pending','open') for x in rows):return _registration_result(audit, 'ACTIVE_SAME_MODEL_SYMBOL')
    record={'id':key,'symbol':c['symbol'],'frame':c['frame'],
                 'strategy':c['strategy'],'side':c['side'],
                 'signal_open_ms':t,'reference_close':px,'stop':stop,
                 'take':take,'status':'pending','entry_ms':None,
                 'entry':None,'exit_ms':None,'exit':None,'reason':None,
                 'bars_held':0,'net_r':None,'last_processed_ms':t,
                 'registered_at_ms':observed,
                 'earliest_entry_ms':earliest_entry,
                 'entry_policy':entry_policy,
                 'source':'BingX','fee_each_side':FEE,
                 'slippage_each_side':slip}
    if c.get('strategy') in ('VWAP_RANGE_REV_1H','VWAP_RANGE_MR_SENS_LONG_1H','C8S1_WEEKEND_VWAP_LONG_1H'):
        for k in ('vwap_entry','sigma','deviation_sigma','er72','stop_pct_actual','reward_r','stop_below_live_min','fixed_take','max_hold_bars','force_exit_utc'):
            if k in c:record[k]=c[k]
    if c.get('strategy') in ('MR_VWAP_ADX_MEAN_1H','C7S1_NAKED_POC_V2_1H'):
        for k in ('vwap_entry','naked_poc','sigma','deviation_sigma','adx14','er72','stop_pct_actual','reward_r','stop_below_live_min','fixed_take','max_hold_bars','force_exit_utc'):
            if k in c:record[k]=c[k]
    if c.get('strategy')=='C9S1_HOURNORM_CLIMAX_LONG_1H':
        for k in ('hour_vol_z','range_atr_ratio','close_loc','sigma','stop_pct_actual','reward_r','fixed_take','max_hold_bars'):
            if k in c:record[k]=c[k]
    if c.get('strategy')=='RS_LONG_VS_BTC_DOWN_1H':
        for k in ('rs_outperf_pct','rs_coin_ret_pct','rs_btc_ret_pct','rs_vol_ratio','rs_btc_regime','stop_pct_actual'):
            if k in c:record[k]=c[k]
    if c.get('strategy')=='PUMP_FADE_SHORT_15M_1H':          # аннотации (памп, пометки launchpad/high-vol) сохраняются в журнале
        for k in ('pump_gain_pct','pump_high','pump_low','launchpad_high_vol','new_listing','atr_pct_1h','stop_pct_actual',
                  'trigger_tf','trigger_wick_frac','trigger_close_back','trigger_vol_ratio','trigger_signs','pump_target_1r'):
            if k in c:record[k]=c[k]
    if c.get('paper_target_policy') in (TARGET_POLICY,BALANCED_POLICY,FULL_STOP_POLICY):
        record.update(target_policy=c['paper_target_policy'], target_net_r=c.get('paper_target_net_r',2.0),
                      signal_take_before_2r=c.get('signal_take_before_2r'),
                      take_at_registration=take)
    if c.get('paper_target_policy') == FULL_STOP_POLICY:
        record.update(planned_reward_to_stop_ratio=FULL_STOP_REWARD_RATIO,
                      funding_reserve_fraction=FUNDING_RESERVE,
                      planned_stop_loss_at_registration=planned_loss)
    # Frozen, as-of-signal regime label. No retroactive rewrite of older rows.
    if c.get('paper_reward_to_stop_ratio'):
        record['reward_to_stop_ratio']=c['paper_reward_to_stop_ratio']
    if c.get('entry_guard'):
        record['entry_guard']=dict(c['entry_guard'])
    gate = c.get('market_regime_gate')
    if isinstance(gate, dict) and gate.get('version') == 'MARKET_REGIME_PRIMARY_GATE_V1_20261123':
        record['market_regime_gate'] = gate
        record['primary_regime_eligible'] = gate.get('status') == 'PRIMARY_PASS'
    if c['strategy'].startswith('SMC_'):
        record['smc_rule_version']=c.get('smc_rule_version')
        record['smc_evidence']=c.get('smc_evidence')
    if c['strategy'].startswith('SMR_'):
        record['smart_money_radar_version']=c.get('radar_version')
        record['smart_money_radar_evidence']=c.get('radar_evidence')
    if c['strategy'] in ALIAS_HOLDS:
        if c.get('bull_long_version')!=BULL_LONG_VERSION or not isinstance(c.get('bull_mode_at_signal'),dict):return _registration_result(audit, 'INVALID_BULL_METADATA')
        record['bull_long_version']=c['bull_long_version']
        record['bull_mode_at_signal']=c['bull_mode_at_signal']
        record['original_quarantined_strategy']=c.get('original_quarantined_strategy')
        record['live_allowed']=False
    rows.append(record)
    return _registration_result(audit, 'REGISTERED', True)

def _close(r,b,raw,reason):
    side=1 if r['side']=='LONG' else -1
    out=raw*(1-side*r.get('slippage_each_side',SLIP));ent=r['entry'];risk=abs(ent-r['stop'])
    if risk<=0:
        r.update(status='invalid',reason='invalid_risk');return
    net=side*(out-ent)-FEE*(out+ent)
    r.update(status='closed',exit_ms=b['t']+STEPS[r['frame']],
             exit=out,reason=reason,net_r=round(net/risk,6))

def advance(journal,market):
    """Only fully CLOSED native candles passed from scanner; no future bars."""
    for r in journal.get('trades',[]):
        if r['status'] in FINAL:continue
        bars=market.get((r['symbol'],r['frame']))
        if not bars:continue
        step=STEPS[r['frame']]
        future=[b for b in bars if b['t']>r['last_processed_ms']]
        if not future:
            if r['last_processed_ms']+step<bars[0]['t']:
                r.update(status='unverifiable',reason='history_rolled_out')
            continue
        for b in future:
            if b['t'] != r['last_processed_ms']+step:
                r.update(status='unverifiable',reason='candle_gap');break
            r['last_processed_ms']=b['t']
            if r['status']=='pending':
                # Existing candle was already open when registered. Its
                # opening price was never tradable after detection.
                if b['t']<r.get('earliest_entry_ms',r['signal_open_ms']+step):
                    # If the intended setup already reached stop or target
                    # while we were not able to enter, it is no longer valid.
                    if r.get('entry_policy')=='OBSERVED_NEXT_FUTURE_OPEN':
                        invalidated=(b['l']<=r['stop'] or b['h']>=r['take']) if r['side']=='LONG' else (b['h']>=r['stop'] or b['l']<=r['take'])
                        if invalidated:
                            r.update(status='invalid',reason='setup_touched_before_delayed_entry')
                            break
                    continue
                side=1 if r['side']=='LONG' else -1
                ent=b['o']*(1+side*r.get('slippage_each_side',SLIP))
                guard_reason=entry_guard_rejection(r,ent)
                if guard_reason:
                    r.update(status='invalid',reason=guard_reason);break
                bad=not (r['stop']<ent<r['take']) if side==1 else not (r['take']<ent<r['stop'])
                if bad:r.update(status='invalid',reason='delayed_entry_outside_bracket');break
                if r.get('target_policy') in (TARGET_POLICY,BALANCED_POLICY,FULL_STOP_POLICY):
                    try:
                        slip = r.get('slippage_each_side', SLIP)
                        if r['target_policy'] == FULL_STOP_POLICY:
                            take, net_target, loss = _full_stop_target(ent, r['stop'], r['side'], slip)
                            r.update(target_net_r=net_target, planned_stop_loss_at_entry=loss)
                        else:
                            if r.get('reward_to_stop_ratio'):
                                r['target_net_r'] = required_target_r(
                                    ent, r['stop'], r['side'], slip, ratio=r['reward_to_stop_ratio'])
                            take = target_2r(ent, r['stop'], r['side'], slip,
                                             target_net_r=r.get('target_net_r', 2.0))
                    except ValueError:
                        reason = 'invalid_full_stop_target' if r['target_policy'] == FULL_STOP_POLICY else 'invalid_2r_target'
                        r.update(status='invalid', reason=reason);break
                    r.update(take=take, price_risk_at_entry=abs(ent-r['stop']),
                             target_fixed_at_entry_ms=b['t'])
                r.update(status='open',entry_ms=b['t'],entry=ent)
            r['bars_held']+=1
            is_long=r['side']=='LONG'
            stop_hit=b['l']<=r['stop'] if is_long else b['h']>=r['stop']
            take_hit=b['h']>=r['take'] if is_long else b['l']<=r['take']
            if stop_hit:
                raw=min(b['o'],r['stop']) if is_long else max(b['o'],r['stop'])
                _close(r,b,raw,'both_stop_first' if take_hit else 'stop');break
            if take_hit:_close(r,b,r['take'],'take');break
            if r['bars_held']>=int(r.get('max_hold_bars') or HOLDS[r['strategy']]):
                _close(r,b,b['c'],TIME_EXIT_REASON);break

def summary(journal):
    grouped=defaultdict(list)
    for r in journal.get('trades',[]):grouped[r['strategy']].append(r)
    out={}
    for name,rs in sorted(grouped.items()):
        closed=sorted((r for r in rs if r['status']=='closed'),
                      key=lambda x:x['exit_ms'])
        wins=sum(r['net_r']>0 for r in closed)
        plus=sum(r['net_r'] for r in closed if r['net_r']>0)
        minus=-sum(r['net_r'] for r in closed if r['net_r']<0)
        eq=peak=dd=0
        for r in closed:
            eq+=r['net_r'];peak=max(peak,eq);dd=max(dd,peak-eq)
        out[name]={'registered':len(rs),'closed':len(closed),
                   'open':sum(r['status']=='open' for r in rs),
                   'pending':sum(r['status']=='pending' for r in rs),
                   'invalid':sum(r['status']=='invalid' for r in rs),
                   'unverifiable':sum(r['status']=='unverifiable' for r in rs),
                   'win_rate_pct':round(100*wins/len(closed),1) if closed else None,
                   'profit_factor':round(plus/minus,3) if minus else None,
                   'net_r':round(eq,4),'max_closed_dd_r':round(dd,4),
                   'target_closed_paper_signals':30,
                   'closed_with_timestamped_future_entry':sum(
                       r.get('entry_policy')=='OBSERVED_NEXT_FUTURE_OPEN' for r in closed),
                   'closed_legacy_unverified_entry':sum(
                       r.get('entry_policy')!='OBSERVED_NEXT_FUTURE_OPEN' for r in closed)}
        out[name]['execution_policy_results'] = {
            policy: {
                'closed': sum(r['status']=='closed' for r in group),
                'net_r': round(sum(r['net_r'] for r in group if r['status']=='closed'), 6),
                'open': sum(r['status']=='open' for r in group),
                'pending': sum(r['status']=='pending' for r in group)}
            for policy in sorted({r.get('target_policy', 'LEGACY_FIXED_SIGNAL_TARGET') for r in rs})
            for group in [[r for r in rs if r.get('target_policy', 'LEGACY_FIXED_SIGNAL_TARGET') == policy]]}
    return out
