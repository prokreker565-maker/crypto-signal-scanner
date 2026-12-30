"""Telegram-слой публичной версии: только выбранные модели, фильтры, размер позиции, дневной лимит.

ТОЛЬКО СИГНАЛЫ (полу-live). Модуль не содержит кода выставления ордеров и не использует ключи биржи.
Решения принимаются по уже зарегистрированным в бумажных журналах сигналам:
  1. модель должна быть в списке active_models (settings.json или ACTIVE_MODELS);
  2. режим BTC 4H (market_regime_v4 через market_regime_gate): шорт пропускается при UNKNOWN (TRANSITION для шорта разрешён с 11.12.2026),
     лонг — при TRANSITION / UNKNOWN / DOWNTREND (собственный бычий фильтр лонг-модели bull_long_regime остаётся);
  3. сигнал пропускается, если стоп ближе min_stop_pct % к цене сигнала;
  4. размер: риск$ = депозит * risk% ; объём = риск$ / (стоп% + издержки%);
  5. дневной стоп: если реализованный бумажный результат уже отправленных сигналов за
     текущие сутки (UTC) <= -daily_loss_limit_pct % депозита, новые сигналы не отправляются
     до следующих суток UTC (один раз приходит уведомление); плюс лимит max_signals_per_day.
Причины пропусков пишутся в public_signals_latest.json и в state.json (public_signals.skip_log).
"""
import json
import math
import os
import re
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from market_regime_gate import _asof_4h
import cvd_flow
import deriv_data
import exit_sim
import filters4h
import momentum_ls
import bingx_account
import portfolio
import promotion_alert
from public_stats import (bump, reason_key, build_daily, build_summary, write_stats, daily_text, pf_stats)

DAY_MS = 86_400_000
DEFAULTS = {
    # LIVE-модели (идут в Telegram): три основные + две с пониженным весом
    'active_models': ['OI_PRICE_EXPANSION_PROXY_SHORT_1H',
                      'ROLLING_VWAP_REV_SHORT_15M', 'WEAK_BREAKDOWN_VOLUME_GUARD_SHORT_4H_PAPER',
                      'PUMP_FADE_SHORT_15M_1H', 'VWAP_RANGE_REV_1H',
                      'OVERSOLD_HL_BREAK_LONG_1H', 'CVD_DIVERGENCE_REV_1H',
                      'VP_SUPPORT_LONG_1H', 'VWAP_RANGE_MR_SENS_LONG_1H',
                      'OI_PRICE_EXPANSION_REAL_OI_SHORT_1H', 'MTF_LAB_WEEKLY_FLIP_SHORT_1H',
                      'C9S1_HOURNORM_CLIMAX_LONG_1H', 'C8S1_WEEKEND_VWAP_LONG_1H',
                      'MR_VWAP_ADX_MEAN_1H', 'C7S1_NAKED_POC_V2_1H'],
    # только бумажный учёт и недельная сводка; в Telegram НЕ отправляются, слоты и дневной лимит не расходуют
    'paper_only_models': ['BREAKOUT_OI_VOL_4H', 'OI_PRICE_EXPANSION_REAL_OI_LONG_1H',
                          'NEWS_IMPULSE_15M', 'LIQ_CONTINUATION_15M', 'LIQ_REVERSAL_15M',
                          'RS_LONG_VS_BTC_DOWN_1H',
                          'BULL_TREND_V1_SWEEP_REVERSAL_LONG_1H'],
    # live-модели с жёстким потолком риска и низшим приоритетом (оригинальные три всегда первыми)
    'low_priority_models': {'ROLLING_VWAP_REV_SHORT_15M': 2.5, 'WEAK_BREAKDOWN_VOLUME_GUARD_SHORT_4H_PAPER': 2.5,
                            'PUMP_FADE_SHORT_15M_1H': 2.5, 'VWAP_RANGE_REV_1H': 2.5,
                            'OVERSOLD_HL_BREAK_LONG_1H': 2.5, 'CVD_DIVERGENCE_REV_1H': 2.5,
                            'VP_SUPPORT_LONG_1H': 2.5, 'VWAP_RANGE_MR_SENS_LONG_1H': 2.5},
    'low_priority_max_leverage': 10,     # плечо низкоприоритетных live-моделей не выше 10× (с 21.12.2026)
    'low_priority_max_per_day': 2,       # из max_signals_per_day им доступно не больше стольких слотов
    # промоушен paper -> live вручную (правкой настроек): n >= promote_min_trades и PF > promote_min_pf
    'promote_min_trades': 15,
    'promote_min_pf': 1.0,
    # грейд сигнала A/B/C: баллы 0..9 (модель+PF до 4, режим BTC до 2, RR до 1, объём до 1, стоп до 1)
    'grading': {'enabled': True, 'a_min': 6.5, 'b_min': 4.5},
    'only_a_signals': True,              # true: в Telegram только грейд A, B ведётся как C (бумажный учёт)
    # шок BTC: падение блокирует лонги по альтам, рост — шорты (live; paper-only только помечаются)
    'btc_shock': {'enabled': True, 'h1_pct': 1.5, 'h4_pct': 3.0},
    # фильтр волатильности: ATR14 в % от цены на ТФ модели
    'atr_filter': {'enabled': True, 'bounds_pct': {'15m': [0.25, 2.5], '1h': [0.5, 5.0], '4h': [1.0, 10.0]}},
    # выход по времени: через N свечей ТФ модели позиция закрывается по close (reason 'time_exit')
    'time_exit': {'enabled': True, 'bars': {'15m': 48, '1h': 24, '4h': 12},
                  'bars_by_model': {'NEWS_IMPULSE_15M': 8, 'LIQ_CONTINUATION_15M': 8, 'LIQ_REVERSAL_15M': 8,
                                'VWAP_RANGE_REV_1H': 48, 'VWAP_RANGE_MR_SENS_LONG_1H': 48,
                                'C9S1_HOURNORM_CLIMAX_LONG_1H': 24, 'C8S1_WEEKEND_VWAP_LONG_1H': 48,
                                'MR_VWAP_ADX_MEAN_1H': 48, 'C7S1_NAKED_POC_V2_1H': 24}},
    # CVD-прокси (только paper/аннотации): taker-buy klines Binance; сигналы НЕ блокирует
    'cvd': {'enabled': True, 'window_hours': 12, 'min_price_move_pct': 0.3, 'min_slope': 0.03,
            'max_fetches_per_run': 40, 'time_budget_s': 60, 'timeout_s': 8, 'bars': 200, 'scan_symbols_max': 12,
            'short_flow': True, 'short_minutes': 60, 'agg_max_requests': 24, 'agg_max_pages': 6, 'agg_time_budget_s': 40},
    # разгон риска: пока закрытых live-сигналов < trades_threshold — риск и веса × factor (макс. 1%), дальше полный (2%)
    'risk_ramp': {'enabled': True, 'trades_threshold': 10, 'factor': 0.5, 'force_stage': None, 'offset': 0, 'exempt_low_priority_models': ['ROLLING_VWAP_REV_SHORT_15M', 'WEAK_BREAKDOWN_VOLUME_GUARD_SHORT_4H_PAPER',
                                                        'PUMP_FADE_SHORT_15M_1H', 'VWAP_RANGE_REV_1H',
                                                        'OVERSOLD_HL_BREAK_LONG_1H', 'CVD_DIVERGENCE_REV_1H',
                                                        'VP_SUPPORT_LONG_1H', 'VWAP_RANGE_MR_SENS_LONG_1H']},
    # READ-ONLY доступ к аккаунту BingX (секреты BINGX_API_KEY / BINGX_SECRET_KEY): эквити для размера, реальные
    # закрытые сделки для разгона риска, дневной PnL для лимита, пропуск монет с открытой позицией. Данные счёта
    # нигде не сохраняются и не логируются (только в Telegram-сообщения владельцу).
    'account': {'enabled': True, 'count_trades_since': '2026-12-10', 'use_equity': True, 'use_positions_filter': True,
                'use_daily_pnl': True, 'notify_unavailable': True, 'timeout_s': 10, 'max_calls': 40,
                # портфель: открытые позиции + реальные сделки, привязка к сигналам (только Telegram, в state/логах ничего нет)
                'portfolio': True, 'notify_close': True, 'portfolio_lookback_days': 7, 'match_window_hours': 2,
                'match_price_tol_pct': 1.0, 'close_notice_window_hours': 3},
    # funding-фильтр (только аннотация funding / funding_pass у каждого сигнала; блокирует live лишь при enforce_live)
    'funding_filter': {'enabled': True, 'enforce_live': False, 'long_max_pct8h': 0.05, 'short_min_pct8h': 0.0,
                       'long_max_annualized_pct': None},
    # публичные OI/funding для paper-моделей (OI_PRICE_EXPANSION_REAL_OI_*, BREAKOUT_OI_VOL_4H)
    'deriv': {'enabled': True, 'oi_symbols': ['BTC', 'ETH', 'SOL', 'BNB', 'XRP', 'DOGE', 'ADA', 'AVAX', 'LINK', 'LTC', 'DOT', 'TRX'],
              'pace_s': 1.0, 'keep_hours': 40, 'oi_min_change_pct': 1.0, 'breakout_donchian': 20,
              'breakout_vol_ratio': 1.5, 'breakout_min_oi_change_pct': 2.0, 'breakout_oi_lookback_bars': [1, 2, 3]},
    # бумажный лонг/шорт-портфель кросс-секционного моментума (никогда не уходит в Telegram, слоты не занимает)
    'momentum_ls': {'enabled': True, 'rebalance_days': 5, 'universe_size': 1000, 'min_quote_volume_usd': 300000,
                    'lookbacks_days': [14, 28, 56], 'skip_days': 1, 'n_long': 5, 'n_short': 5, 'fee_pct': 0.05,
                    'start_equity': 100.0, 'pace_s': 0.1, 'workers': 4, 'time_budget_s': 150, 'curve_keep_days': 120},
    # защита внутри суток (UTC): PnL суток <= -reduce_at_pct -> риск остальных сигналов x reduce_factor;
    # <= -stop_at_pct -> новые сигналы до следующих суток; жёсткий предел daily_loss_limit_pct остаётся запасным
    'protection': {'enabled': True, 'reduce_at_pct': 2.0, 'reduce_factor': 0.5, 'stop_at_pct': 3.0,
                   # временное отключение ВСЕХ стопов по дневному убытку (−2% ×0.5, −3% пауза, жёсткий −6.7%) до указанного момента UTC;
                   # после него защита включается сама. null/'' — без отключения.
                   'disabled_until': '2026-12-12T00:00:00Z',
                   # защита и понижения этапа по просадке считают ТОЛЬКО сделки по отправленным сигналам сканера;
                   # ручные сделки пользователя не учитываются (enabled=false — прежнее поведение: весь PnL счёта)
                   'signal_only': {'enabled': True, 'lead_min': 5, 'extra_bars': 1, 'min_window_min': 60, 'max_window_hours': 12}},
    # дневная защита целиком (29.12.2026, по просьбе владельца «убери защиту полностью»): enabled=false отключает
    # понижение риска −2%, паузу −3%, запасной дневной лимит убытка и режим «только мажоры» (в т.ч. уже взведённый
    # за сутки флаг majors_flags). Чтобы вернуть защиту — enabled: true.
    'daily_protection': {'enabled': True},
    'majors_only': {'manual': False, 'auto': True, 'symbols': ['BTC-USDT', 'ETH-USDT', 'SOL-USDT'],
                    'auto_on_shock': True, 'auto_on_protection': True},
    'ranking': {'enabled': True, 'min_trades': 10, 'disable_pf': 0.9, 'disable_min_trades': 15, 'boost_pf': 1.3},
    'liquidations': {'enabled': True, 'models': True, 'window_min': 15, 'max_per_day': 2, 'cooldown_hours': 1,
                     'symbols': ['BTC', 'ETH', 'SOL', 'XRP', 'DOGE', 'BNB', 'LINK', 'AVAX'], 'dominance': 0.6, 'model_dominance': 0.65,
                     'thresholds_usd': {'BTC': 2000000, 'ETH': 1500000, 'SOL': 800000}, 'default_threshold_usd': 400000,
                     'total_threshold_usd': 4000000, 'oi_drop_pct': 1.5, 'oi_price_pct': 1.0},
    'news_impulse': {'enabled': True, 'majors_pct': 2.0, 'alts_pct': 4.0, 'atr_mult': 2.0, 'min_abs_pct': 1.5, 'vol_ratio': 3.0,
                     'min_retrace': 0.38, 'max_retrace': 0.50, 'max_pullback_bars': 4, 'stop_mode': 'low', 'rr': 2.0,
                     'oi_required_if_available': True, 'min_stop_pct': 0.3, 'max_stop_pct': 20.0},
    'review': {'enabled': True, 'min_loss_r': 0.3},
    # режим выхода: 'partial_be' (live по умолчанию: 50% на +1R, стоп в БУ) | 'pyramiding' (только грейд A) | 'plain'
    'exit_mode': 'partial_be',
    'partial_be': {'fraction': 0.5, 'trigger_r': 1.0},
    'pyramiding': {'add_risk_fraction': 0.5, 'max_adds': 2, 'fit_to_cap': True, 'min_add_fraction': 0.05,
                   'max_total_risk_pct': {'full': 2.5, 'ramp': 1.25}, 'no_adds_day_pct': 2.0},
    'vwap_range': {'enabled': True, 'vwap_bars': 12, 'sigma_mult': 1.0, 'er_bars': 72, 'er_max': 0.10, 'stop_mult': 1.5,
                   'min_quote_volume_usd': 300000, 'max_symbols': 400, 'workers': 6, 'pace_s': 0.05, 'time_budget_s': 60,
                   'live_min_stop_pct': 2.0, 'min_stop_pct': 0.05, 'max_stop_pct': 25.0},
    # наблюдение за открытыми позициями BingX (только GET; алерты только в Telegram, см. position_watch.py)
    # алерт «Кандидат на повышение» для paper-моделей (только уведомление; ничего не меняет автоматически)
    'promotion_alert': {'enabled': True, 'min_trades': 20, 'min_pf': 1.3, 'min_total_r': 0.0, 'min_r_without_best_day': 0.0,
                        'max_alerts_per_model': 5},
    'position_watch': {'enabled': True, 'alert_no_stop': True, 'max_leverage': 10.0, 'r_multiple': 1.0, 'liq_proximity': 0.3,
                       'max_alerts_per_day': 6, 'min_age_min': 3, 'price_timeout_calls': 8,
                       # пирамидинг-подсказка: позиция ≥ +1R и стоп в БУ или дальше → «можно добавить», общий риск ≤ исходного
                       'pyramid_hint': True, 'max_add_fraction': 1.0,
                       # подсказка трейлинг-стопа после +1R: лучшая цена ∓ trailing_runner.atr_mult×ATR(trail_frame), шаг ≥ alert_step_r
                       'trail_hint': True, 'trail_frame': '1h'},
    # RS_LONG_VS_BTC_DOWN_1H: только paper (см. rs_long_vs_btc.py); блок лонгов по режиму BTC не меняется — режим/шок лишь аннотации what-if
    'rs_long': {'enabled': True, 'regimes': ['DOWNTREND', 'TRANSITION'], 'ret_hours': 12, 'min_outperf_pct': 3.0,
                'min_coin_ret_pct': 0.0, 'btc_ret_max_pct': -0.5, 'vol_bars': 24, 'min_vol_ratio': 1.0, 'ema_bars': 20,
                'structure': False, 'break_bars': 12, 'min_stop_pct': 2.0, 'atr_mult': 1.5, 'max_stop_pct': 10.0,
                'min_quote_volume_usd': 50000, 'max_symbols': 600, 'workers': 6, 'pace_s': 0.05, 'time_budget_s': 70,
                'max_new_per_run': 3, 'max_open': 25, 'max_per_day': 24},
    # RESEARCH_PAPERS: три бумажные модели исследовательского бота (research_papers.py). ТОЛЬКО paper: свой журнал research_paper_log.json,
    # не попадают в Telegram, grade, риск и защиту. Каждая модель включается отдельным флагом enabled.
    'research_papers': {'enabled': True,
                        'core11': ['BTC', 'ETH', 'SOL', 'BNB', 'XRP', 'DOGE', 'ADA', 'AVAX', 'LINK', 'LTC', 'SUI'],
                        'cache_bars': 800, 'bootstrap_bars': 1000, 'bootstrap_per_run': 30, 'workers': 3, 'pace_s': 0.15,
                        'time_budget_s': 90, 'max_catchup_bars': 3, 'cost_a_each_side': 0.0007, 'cost_b_each_side': 0.0012,
                        'vwap_range_mr_sens': {'enabled': True, 'vwap_bars': 12, 'z': 1.0, 'er_bars': 72, 'er_max': 0.1,
                                               'sl_mult': 1.5, 'max_hold_bars': 48},
                        'mt_m1trend_d1dip': {'enabled': True, 'ret_bars': 720, 'rsi_k': 10, 'hold_bars': 96, 'sl_sigma': 3.0,
                                             'min_daily_chain': 20},
                        'c9s2_retail_vs_trend': {'enabled': True, 'lookback': 720, 'lz': 1.0, 'pz': 0.0, 'tp_sigma': 1.5,
                                                 'sl_sigma': 1.5, 'max_hold_bars': 72, 'lsr_hosts': ['https://fapi.binance.com'],
                                                 'lsr_max_age_h': 48, 'vision_ffill_h': 48, 'lsr_warm_per_run': 12, 'lsr_budget_s': 60,
                                                 'lsr_keep': 760, 'lsr_pace_s': 0.1,
                                                 'vision_base': 'https://data.binance.vision/data/futures/um/daily/metrics',
                                                 'metrics_keep_days': 35, 'metrics_workers': 6, 'pub_hour_utc': 8},
                        'c11s1_asia_vwap': {'enabled': True, 'vwap_bars': 24, 'z': 1.5, 'er_bars': 72, 'er_max': 0.3, 'tp_mult': 1.0,
                                            'sl_mult': 1.5, 'entry_hour_max': 4, 'exit_hour': 8, 'max_hold_bars': 24},
                        'c12s2_mkt_oi_flush': {'enabled': True, 'oi_hours': 24, 'oi_drop': 0.05, 'ret_z': 1.0, 'tp_sigma': 1.5,
                                               'sl_sigma': 1.5, 'max_hold_bars': 72, 'oi_hosts': ['https://fapi.binance.com'],
                                               'oi_keep': 120, 'oi_max_lag_h': 48, 'oi_pace_s': 0.1,
                                               'vision_base': 'https://data.binance.vision/data/futures/um/daily/metrics',
                                               'metrics_keep_days': 5, 'metrics_workers': 6, 'pub_hour_utc': 8},
                        'c14s1_wk_open_magnet': {'enabled': True, 'z': 1.5, 'days': 'early', 'tp_mult': 0.7, 'sl_mult': 1.5,
                                                 'er_bars': 72, 'er_max': 9.0, 'after_hours': 6, 'max_hold_bars': 24},
                        'c14s2_top_acct_vs_pos': {'enabled': True, 'dz': 1.5, 'pz': 1.5, 'sgn': 1, 'tp_sigma': 1.0, 'sl_sigma': 1.0,
                                                  'ret_hours': 24, 'z_window': 30, 'z_minp': 15, 'pub_hour_utc': 8,
                                                  'ffill_limit_h': 48, 'max_hold_bars': 48,
                                                  'vision_base': 'https://data.binance.vision/data/futures/um/daily/metrics',
                                                  'metrics_keep_days': 45, 'metrics_max_req_per_run': 180,
                                                  'metrics_budget_s': 30, 'metrics_workers': 6},
                        'c18s1_weekend_move_rev': {'enabled': True, 'k': 2.0, 'xh': 12, 'tpf': 0.7, 'sl_move': 0.6,
                                                   'sl_sigma': 0.5, 'ref_ffill_bars': 60, 'max_hold_bars': 24},
                        'c9s1_hournorm_climax': {'enabled': True, 'k': 2.5, 'm': 2.5, 'loc': 0.6, 'tpf': 1.0,
                                                 'sl_sigma': 0.1, 'atr_bars': 24, 'vol_days': 30, 'vol_min_days': 15,
                                                 'max_hold_bars': 24, 'max_stop_pct': 25.0},
                        'c8s1_weekend_vwap': {'enabled': True, 'vwap_bars': 24, 'z': 1.5, 'er_bars': 72, 'er_max': 1.01,
                                              'tp_mult': 1.0, 'sl_mult': 1.5, 'max_hold_bars': 48, 'max_stop_pct': 25.0},
                        'mr_vwap_adx_mean': {'enabled': True, 'vwap_bars': 12, 'z': 1.0, 'adx_bars': 14, 'adx_max': 25.0,
                                             'sl_mult': 1.5, 'max_hold_bars': 48, 'max_stop_pct': 25.0},
                        'c7s1_naked_poc_v2': {'enabled': True, 'z': 2.0, 'er_bars': 72, 'er_max': 0.15, 'sl_mult': 1.5,
                                              'h0': 0, 'h_last': 20, 'poc_bins': 40, 'poc_min_bars': 18,
                                              'max_hold_bars': 24, 'exit_hour': 23, 'max_stop_pct': 25.0}},
    # ступени риска от эквити BingX (после разгона): <100$ → 2%, 100–150$ → 2.5%, >150$ → 3%; просадка ≥15% от пика → на ступень ниже.
    # Пик восстанавливается в памяти из истории дохода BingX (GET) и никуда не сохраняется; нет истории → нижняя ступень.
    'equity_tiers': {'enabled': False, 'bounds_usd': [100.0, 150.0], 'risk_pct': [2.0, 2.5, 3.0], 'drawdown_step_down_pct': 15.0,
                     'hard_cap_pct': 3.0, 'peak_lookback_days': 30},
    # ранний полный риск: A-сигналы этих моделей получают risk_pct уже после min_ramp_trades засчитанных сделок разгона
    'early_full_risk': {'enabled': False, 'models': ['OI_PRICE_EXPANSION_PROXY_SHORT_1H'], 'grades': ['A'], 'min_ramp_trades': 5,
                        'risk_pct': 2.0},
    # трейлинг остатка после частичной фиксации на +1R: без выхода по времени, стоп = лучшая цена ∓ atr_mult×ATR(atr_period)
    'trailing_runner': {'enabled': True, 'atr_mult': 2.0, 'atr_period': 14, 'max_runner_bars': {'15m': 192, '1h': 96, '4h': 48},
                        'keep_take': False, 'alert_step_r': 0.5},
    # лимитный post-only вход чуть лучше рынка: отступ = atr_frac×ATR в пределах [min_offset_pct; max_offset_pct] % цены
    'limit_entry': {'enabled': True, 'atr_frac': 0.1, 'min_offset_pct': 0.05, 'max_offset_pct': 0.1, 'maker_fee_pct': 0.02,
                    'valid_bars': 2},
    # новая схема риска live-сигналов (11.12.2026): этап 1 — 2% эквити на сделку, грейд A — 3%; этап 2 — когда засчитано
    # ≥ stage2_min_trades реальных сделок с 2026-12-10 И их чистый реализованный результат > 0: 4% / A 5%. Просадка ≥15% от пика —
    # на этап ниже (с этапа 1 → 1%). Потолок на сделку (включая бонус серии): 3% на этапе 1, 5% на этапе 2. Заменяет разгон 1%,
    # equity_tiers и early_full_risk (те остаются в коде, но выключены). Чистый PnL и пик — только в памяти.
    'risk_stages': {'enabled': True, 'stage1_risk_pct': 1.5, 'stage1_a_risk_pct': 1.5, 'stage2_risk_pct': 1.5, 'stage2_a_risk_pct': 1.5,
                    'stage2_min_trades': 10, 'drawdown_step_down_pct': 15.0, 'drawdown_fallback_risk_pct': 1.5,
                    'stage1_cap_pct': 2.5, 'stage2_cap_pct': 2.5, 'peak_lookback_days': 30,
                    # дневная защита в масштабе риска этапа: снижение риска после ≈1 стопа базового риска, остановка после ≈2 стопов
                    'protection_scaled': True,
                    'protection_stage1': {'reduce_at_pct': 2.0, 'stop_at_pct': 4.0, 'halt_at_pct': 6.0},
                    'protection_stage2': {'reduce_at_pct': 4.0, 'stop_at_pct': 8.0, 'halt_at_pct': 10.0},
                    'protection_fallback': {'reduce_at_pct': 2.0, 'stop_at_pct': 3.0, 'halt_at_pct': 6.7}},
    # исключение из only_a_signals: SHORT грейда B при режиме BTC 4H из regimes отправляется live с урезанным риском (≤ risk_cap_pct) и плечом ≤ max_leverage
    'b_short_transition': {'enabled': True, 'regimes': ['TRANSITION'], 'risk_cap_pct': 2.0, 'max_leverage': 10},
    # точечное исключение из only_a_signals для LONG-моделей: грейд B модели из models при режиме BTC 4H из её списка
    # отправляется live с риском ≤ risk_cap_pct и плечом ≤ max_leverage (в UPTREND модель получает баллы режима и идёт как A)
    'b_long_by_model': {'enabled': True, 'models': {'OVERSOLD_HL_BREAK_LONG_1H': ['DOWNTREND', 'TRANSITION'],
                                                    'C9S1_HOURNORM_CLIMAX_LONG_1H': ['DOWNTREND', 'TRANSITION'],
                                                    'C8S1_WEEKEND_VWAP_LONG_1H': ['DOWNTREND', 'TRANSITION'],
                                                    'MR_VWAP_ADX_MEAN_1H': ['DOWNTREND', 'TRANSITION'],
                                                    'C7S1_NAKED_POC_V2_1H': ['DOWNTREND', 'TRANSITION']},
                        'risk_cap_pct': 2.0, 'max_leverage': 10},
    'pump_fade': {'enabled': True, 'pump_min_pct': 15.0, 'pump_min_hours': 2, 'pump_max_hours': 8, 'min_quote_volume_usd': 300000,
                  'max_deep_checks': 70, 'workers': 4, 'pace_s': 0.05, 'time_budget_s': 45,
                  'wick_frac': 0.5, 'level_tol_pct': 1.0, 'vol_decline_ratio': 0.75, 'min_signs': 2, 'vol_recent_bars': 3,
                  'stop_buffer_pct': 0.3, 'min_stop_pct': 2.0, 'max_stop_pct': 20.0,
                  'atr_tag_pct': 4.0, 'new_listing_days': 60, 'age_recheck_hours': 24},
    'promotion': {'enabled': True, 'mode': 'suggest', 'min_pf': 1.3, 'min_trades': 25, 'near_min_trades': 15,
                  'min_days': 14, 'wr_warn': 45.0, 'weight_pct': 1.0},
    'streak_boost': {'enabled': True, 'wins': 3, 'factor': 1.5, 'max_risk_pct': 2.5, 'neutral_abs_r': 0.1, 'lookback': 30},
    'time_exit_alert': True,
    'filters4h': {'rsi_long_max': 75, 'rsi_short_min': 25, 'st_period': 10, 'st_mult': 3.0},
    'daily_report_telegram': True,       # одна короткая сводка в первом запуске после 00:00 UTC (только Telegram)
    'report_every_days': 1,              # 1 = каждые сутки, 2 = раз в двое суток
    'stats_keep_days': 90,
    'deposit_usd': 20.0,
    # Разгон реального счёта BingX (отдельно от Hash Hedge): риск bingx_growth.risk_pct от баланса BingX,
    # только топ-модели (критерий top_pf), не больше max_concurrent открытых позиций BingX. Блок Hash Hedge не меняется.
    'bingx_growth': {'enabled': True, 'risk_pct': 5.0, 'max_concurrent': 2, 'top_models_only': True},
    # Hash Hedge ($10 000, изолированная маржа 5×): отдельная строка расчёта в алерте, только для топ-моделей (basis top_pf).
    # max_notional_usd 9900 — ниже лимита «Максимальное открытие» терминала (~9985 USDT на BTCUSDT 5×).
    'hash_hedge': {'enabled': True, 'account_usd': 10000.0, 'risk_pct': 1.0, 'max_leverage': 5.0,
                   'max_notional_usd': 9900.0, 'fee_roundtrip_pct': 0.06, 'top_models_only': True,
                   # лимит одновременно открытых позиций Hash Hedge (30.12.2026, одобрено владельцем): если уже открыто
                   # max_concurrent сигналов Hash Hedge, в блоке Hash Hedge нового сигнала пишется «не входить».
                   # Сам сигнал, BingX и бумажный учёт не меняются. 0 или меньше — лимит выключен.
                   'max_concurrent': 3,
                   # белый список моделей для блока «Hash Hedge $10k» (те же 8 проверенных моделей, что в чат-проверке).
                   # Непустой список: блок только для этих моделей (независимо от basis top_pf); пустой/нет — старое правило top_pf.
                   'allowed_models': ['OI_PRICE_EXPANSION_REAL_OI_SHORT_1H', 'MTF_LAB_WEEKLY_FLIP_SHORT_1H', 'VWAP_RANGE_MR_SENS_LONG_1H', 'PUMP_FADE_SHORT_15M_1H', 'C9S1_HOURNORM_CLIMAX_LONG_1H', 'C8S1_WEEKEND_VWAP_LONG_1H', 'MR_VWAP_ADX_MEAN_1H', 'C7S1_NAKED_POC_V2_1H'],
                   # официальный список крипто-инструментов Hash Hedge (gitbook rules/coins-limit, 135 шт.):
                   # ограничивает ТОЛЬКО блок «Hash Hedge $10k» в алерте, список пар сканера не сужает.
                   'allowed_symbols': [
                       '1INCH', 'AAVE', 'ACE', 'ACH', 'ADA', 'AEVO', 'ALT', 'ANKR', 'APE', 'API3', 'APT', 'AR',
                       'ARB', 'ARKM', 'ASTER', 'ATOM', 'AUCTION', 'AVAX', 'BCH', 'BEAMX', 'BEL', 'BICO', 'BIGTIME', 'BLUR',
                       'BNB', 'BOME', 'BONK', 'BSV', 'BTC', 'CAKE', 'CATI', 'CFX', 'CHZ', 'CKB', 'COMP', 'CYBER',
                       'DASH', 'DODOX', 'DOGE', 'DOT', 'DUSK', 'DYM', 'EDU', 'EGLD', 'ENA', 'ENJ', 'ENS', 'ETH',
                       'ETHFI', 'FET', 'FIL', 'FLOKI', 'GAS', 'GMT', 'GMX', 'GRT', 'HBAR', 'HMSTR', 'HYPE', 'ICP',
                       'ID', 'ILV', 'IMX', 'INJ', 'IOST', 'JASMY', 'JOE', 'JTO', 'JUP', 'LAB', 'LDO', 'LINEA',
                       'LINK', 'LIT', 'LPT', 'LQTY', 'LSK', 'LTC', 'MANA', 'MANTA', 'MASK', 'MAV', 'METIS', 'MON',
                       'NEO', 'ONDO', 'ONG', 'OP', 'ORDI', 'PENDLE', 'PEOPLE', 'PEPE', 'POLYX', 'PUMP', 'PYTH', 'RATS',
                       'RIVER', 'ROSE', 'RSR', 'RUNE', 'SAGA', 'SAND', 'SEI', 'SHIB', 'SOL', 'SPELL', 'SSV', 'STRK',
                       'STX', 'SUI', 'TAO', 'TIA', 'TNSR', 'TRB', 'TRUMP', 'TRX', 'UB', 'UMA', 'UNI', 'USTC',
                       'VET', 'VIRTUAL', 'W', 'WIF', 'WLD', 'WLFI', 'WOO', 'XAI', 'XLM', 'XMR', 'XRP', 'YGG',
                       'ZEC', 'ZETA', 'ZRX']},
    'risk_pct': 2.5,                 # максимум риска на сделку, % депозита (2.5% для топ-моделей PF >= 1.8, 1.5% базовый)
    'cost_pct': 0.2,                     # запасной вариант, если fees.enabled=false: суммарные издержки (круг) в % от позиции
    # комиссии в размере позиции: убыток по стопу ВКЛЮЧАЯ комиссии (вход+выход по тейкерской ставке) и проскальзывание = целевой риск
    'fees': {'enabled': True, 'taker_fee_pct': 0.05, 'slippage_pct': 0.05},   # taker BingX 0.05% за сторону; slippage_pct — запас на сторону
    'leverages_shown': [10],
    'leverage': {'max_by_grade': {'A': 10, 'B': 10, 'C': 10}, 'steps': [10, 8, 6, 5, 4, 3, 2, 1], 'maint_margin_rate': 0.005,
                 'mmr_by_symbol': {}, 'liq_buffer_pct': 1.5},
    'max_leverage': 10,
    'min_capped_risk_fraction': 0.5,  # при ограничении плечом: если реальный риск < 50% плана — сигнал пропускается
    'min_stop_pct': 2.0,
    'live_take_rr': 1.5,
    'block_btc_4h_regimes_short': ['UNKNOWN'],
    'block_btc_4h_regimes_long': ['TRANSITION', 'UNKNOWN', 'DOWNTREND'],
    'allow_btc_4h_regimes_long_by_model': {'OVERSOLD_HL_BREAK_LONG_1H': ['DOWNTREND', 'TRANSITION'],
                                           'C9S1_HOURNORM_CLIMAX_LONG_1H': ['DOWNTREND', 'TRANSITION'],
                                           'C8S1_WEEKEND_VWAP_LONG_1H': ['DOWNTREND', 'TRANSITION'],
                                           'MR_VWAP_ADX_MEAN_1H': ['DOWNTREND', 'TRANSITION'],
                                           'C7S1_NAKED_POC_V2_1H': ['DOWNTREND', 'TRANSITION']},
    'daily_loss_limit_pct': 6.7,
    'max_signals_per_day': 0,            # 0 / <=0 / None = дневной лимит сигналов отключён (решение 22.12.2026)
    # Адаптивные веса моделей (риск на сделку зависит от скользящих бумажных результатов).
    'weighting': {
        'enabled': True,
        'window_trades': 20,          # скользящее окно: последние N закрытых бумажных сделок модели
        'fallback_days': 14,          # если закрытых сделок меньше N — берутся сделки за последние D дней
        'min_trades': 10,             # меньше этого — риск по умолчанию (default_risk_pct)
        'top_pf_threshold': 1.8,      # топ-модели с PF >= порога (и n >= min_trades, avg R > 0) получают top_pf_risk_pct
        'top_pf_risk_pct': 2.5,       # риск топ-моделей (PF >= 1.8)
        'priority_risk_pct': 1.5,     # лучшая модель по среднему R (если PF < top_pf_threshold)
        'positive_risk_pct': 1.5,    # прочие с avg R > 0
        'nonpositive_risk_pct': 1.5, # avg R <= 0
        'pause_min_trades': 15,       # пауза, если n >= этого и PF < pause_pf
        'pause_pf': 0.8,
        'unpause_pf': 1.0,            # снятие паузы, когда скользящий PF >= этого
        'adaptive_pause_exempt_models': ['PUMP_FADE_SHORT_15M_1H'],   # эти модели не ставятся на паузу адаптивными весами (остаются со своим риском/капом)
        'default_risk_pct': {'BULL_TREND_V1_SWEEP_REVERSAL_LONG_1H': 1.5},
        'default_risk_pct_other': 1.5,
        'weekly_summary': True,
    },
}
NESTED = ('daily_protection', 'account', 'risk_ramp', 'cvd', 'weighting', 'grading', 'btc_shock', 'atr_filter', 'time_exit', 'funding_filter', 'deriv', 'momentum_ls', 'protection', 'filters4h', 'majors_only', 'ranking', 'liquidations', 'news_impulse', 'review', 'leverage', 'partial_be', 'pyramiding', 'streak_boost', 'promotion', 'pump_fade', 'vwap_range', 'b_short_transition', 'b_long_by_model', 'position_watch', 'promotion_alert', 'equity_tiers', 'early_full_risk', 'trailing_runner', 'limit_entry', 'rs_long', 'risk_stages', 'research_papers', 'hash_hedge', 'bingx_growth')


def _deep(base, over):
    out = dict(base)
    for k, v in (over or {}).items():
        out[k] = _deep(out[k], v) if isinstance(out.get(k), dict) and isinstance(v, dict) else v
    return out


ENV_FLOAT = {'DEPOSIT_USD': 'deposit_usd', 'RISK_PCT': 'risk_pct', 'COST_PCT': 'cost_pct',
             'MIN_STOP_PCT': 'min_stop_pct', 'DAILY_LOSS_LIMIT_PCT': 'daily_loss_limit_pct'}



def _signal_cap(s):
    """Дневной лимит сигналов; 0 / <=0 / None / мусор = лимит отключён (возвращает 0)."""
    try:
        v = int(s.get('max_signals_per_day') or 0)
    except (TypeError, ValueError):
        return 0
    return v if v > 0 else 0

def load_settings(root=None):
    s = dict(DEFAULTS)
    path = Path(root or Path(__file__).resolve().parent) / 'settings.json'
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
        s.update({k: v for k, v in data.items() if k in DEFAULTS and k not in NESTED})
        for k in NESTED:
            if isinstance(data.get(k), dict):
                s[k] = _deep(DEFAULTS[k], data[k])
    except (OSError, ValueError):
        pass
    for k in NESTED:
        s[k] = _deep(DEFAULTS[k], s[k])
    if os.getenv('WEIGHTING_ENABLED', '').strip() in ('0', 'false', 'False'):
        s['weighting']['enabled'] = False
    if os.getenv('ONLY_A_SIGNALS', '').strip() in ('1', 'true', 'True'):
        s['only_a_signals'] = True
    elif os.getenv('ONLY_A_SIGNALS', '').strip() in ('0', 'false', 'False'):
        s['only_a_signals'] = False
    for env, key in ENV_FLOAT.items():
        raw = os.getenv(env, '').strip()
        if raw:
            try:
                s[key] = float(raw)
            except ValueError:
                pass
    raw = os.getenv('MAX_SIGNALS_PER_DAY', '').strip()
    if raw.lstrip('-').isdigit():
        s['max_signals_per_day'] = int(raw)
    raw = os.getenv('ACTIVE_MODELS', '').strip()
    if raw:
        s['active_models'] = [x.strip() for x in raw.split(',') if x.strip()]
    return s


def active_models(root=None):
    """Все модели, которые сканер регистрирует в бумажном журнале: live + paper-only."""
    s = load_settings(root)
    return frozenset(s['active_models']) | frozenset(s.get('paper_only_models', []))


def live_models(root=None):
    return frozenset(load_settings(root)['active_models'])


def contract_map(payload):
    """{'BTC': {'min_qty':..,'min_usdt':..,'qty_precision':..}} из ответа /quote/contracts."""
    out = {}
    data = payload.get('data') if isinstance(payload, dict) else None
    if isinstance(data, dict):
        data = data.get('contracts', data.get('list', []))
    for row in data or []:
        try:
            symbol = row['symbol']
            if not symbol.endswith('-USDT'):
                continue
            out[symbol[:-5]] = {
                'min_qty': float(row.get('tradeMinQuantity') or 0),
                'min_usdt': float(row.get('tradeMinUSDT') or 0),
                'qty_precision': int(row.get('quantityPrecision') or 0)}
        except (KeyError, TypeError, ValueError, AttributeError):
            continue
    return out


def fmt(x):
    return f'{x:.8g}'


def leverage_max(s, grade):
    """Максимальное плечо для грейда (A=10×, B/C=5× по умолчанию); без грейда — общий max_leverage."""
    m = (s.get('leverage') or {}).get('max_by_grade') or {}
    return float(m.get(grade, s['max_leverage'])) if grade else float(s['max_leverage'])


def mmr_for(symbol, contract, cfg):
    """Ставка поддерживающей маржи: из данных контракта BingX (если есть), иначе настройка по символу, иначе общая (0.5%)."""
    for v in ((contract or {}).get('mmr'), (cfg.get('mmr_by_symbol') or {}).get(symbol), cfg.get('maint_margin_rate')):
        if isinstance(v, (int, float)) and 0 < v < 0.5:
            return float(v)
    return 0.005


def pick_leverage(stop_frac, max_lev, mmr, cfg):
    """Самое большое плечо <= max_lev, при котором расстояние до ликвидации (изолированная маржа) >= стоп + буфер.
    Ликвидация ≈ вход × (1 ∓ (1/L − mmr)). -> (плечо, расстояние до ликвидации в долях, шаги вниз)."""
    buf = float(cfg.get('liq_buffer_pct', 1.5)) / 100
    steps = sorted({float(x) for x in cfg.get('steps') or [10, 8, 6, 5, 4, 3, 2, 1] if 0 < float(x) <= max_lev} | {float(max_lev)}, reverse=True)
    for lv in steps:
        dist = 1 / lv - mmr
        if dist >= stop_frac + buf:
            return lv, dist, steps.index(lv)
    lv = 1.0
    return lv, 1 / lv - mmr, len(steps)


def size_position(entry, stop, side, settings, contract=None):
    """Размер позиции. Возвращает dict; ключ 'skip' заполнен, если открывать нельзя."""
    if not all(isinstance(v, (int, float)) and math.isfinite(v) and v > 0 for v in (entry, stop)):
        return {'skip': 'BAD_PRICES'}
    stop_frac = abs(stop - entry) / entry
    if (side == 'SHORT' and stop <= entry) or (side == 'LONG' and stop >= entry):
        return {'skip': 'STOP_ON_WRONG_SIDE'}
    deposit, risk_pct = float(settings['deposit_usd']), float(settings['risk_pct'])
    fcfg = settings.get('fees') or DEFAULTS['fees']
    if fcfg.get('enabled', True):
        taker = float(fcfg.get('taker_fee_pct', 0.05)) / 100
        slip = float(fcfg.get('slippage_pct', 0.05)) / 100
        if settings.get('_maker_entry_pct') is not None:                       # лимитный вход: maker на входе, без проскальзывания входа
            fee_frac = float(settings['_maker_entry_pct']) / 100 + taker
            cost = fee_frac + slip
        else:
            fee_frac = 2 * taker                                                # вход + выход по стопу (объём выхода ≈ объёму входа)
            cost = fee_frac + 2 * slip
    else:
        fee_frac = None
        cost = float(settings['cost_pct']) / 100
    risk_usd = deposit * risk_pct / 100
    notional = risk_usd / (stop_frac + cost)
    needed_lev = notional / deposit
    lcfg = settings.get('leverage') or DEFAULTS['leverage']
    mmr = mmr_for(settings.get('_symbol'), contract, lcfg)
    lev, liq_dist, stepped = pick_leverage(stop_frac, float(settings['max_leverage']), mmr, lcfg)
    max_notional = deposit * lev
    capped = notional > max_notional
    if capped:                      # позиция ограничена максимальным плечом (реальный риск станет меньше плана)
        notional = max_notional
    qty = notional / entry
    note = []
    if contract:
        prec = max(0, contract['qty_precision'])
        step = 10 ** -prec
        qty = math.floor(qty / step + 1e-9) * step
        notional = qty * entry
        min_notional = max(contract['min_qty'] * entry, contract['min_usdt'])
        if qty < contract['min_qty'] or notional < contract['min_usdt']:
            return {'skip': 'BELOW_BINGX_MIN', 'stop_pct': stop_frac * 100, 'risk_usd': risk_usd,
                    'notional': notional, 'min_notional': min_notional, 'min_qty': contract['min_qty']}
        note.append(f"Мин. ордер BingX: {contract['min_qty']:g} монет / ${contract['min_usdt']:g} — ОК")
    else:
        note.append('Мин. ордер BingX не проверен (нет данных контракта) — проверь в приложении')
        qty = float(f'{qty:.4g}')
        notional = qty * entry
    real_risk = notional * (stop_frac + cost)
    price_risk = notional * stop_frac
    if capped and real_risk < float(settings.get('min_capped_risk_fraction', 0.5)) * risk_usd:
        return {'skip': 'NEEDS_OVER_MAX_LEVERAGE', 'notional': notional, 'needed_leverage': needed_lev,
                'stop_pct': stop_frac * 100, 'risk_usd': risk_usd}
    return {'skip': None, 'stop_pct': stop_frac * 100, 'risk_usd': risk_usd, 'real_risk_usd': real_risk,
            'real_risk_pct': real_risk / deposit * 100, 'capped': capped,
            'price_risk_usd': price_risk, 'cost_usd': real_risk - price_risk,
            'notional': notional, 'qty': qty, 'needed_leverage': needed_lev,
            'margins': {int(lev): notional / lev},
            'leverage': lev, 'lev_max': float(settings['max_leverage']), 'lev_stepped': stepped, 'mmr': mmr,
            'margin': notional / lev, 'liq_dist_pct': liq_dist * 100,
            'liq_price': entry * (1 - liq_dist) if side == 'LONG' else entry * (1 + liq_dist),
            'notes': note,
            'warn_leverage': [int(lev)] if notional / lev > deposit else []}


def btc_regime(market, signal_close_ms):
    try:
        return _asof_4h(market, 'BTC', signal_close_ms).get('regime', 'UNKNOWN')
    except Exception:
        return 'UNKNOWN'


ARROW = {'UP': '↑', 'DOWN': '↓', 'FLAT': '→'}


def flags_line(fl):
    """Строки с аннотациями для Telegram (коротко): 4H-фильтры и CVD/funding/шок. Пусто, если данных нет."""
    if not fl:
        return []
    out = []
    l4 = filters4h.line(fl)
    if l4:
        out.append(l4)
    parts = []
    if fl.get('cvd4h_dir'):
        a = fl.get('cvd4h_agree')
        parts.append(f"CVD 4ч {ARROW.get(fl['cvd4h_dir'], '')} " + {'AGREE': 'совпадает', 'DISAGREE': '⚠️ расходится'}.get(a, ''))
    if fl.get('cvd1h_dir'):
        parts.append(f"1ч {ARROW.get(fl['cvd1h_dir'], '')} " + {'AGREE': '✅', 'DISAGREE': '⚠️'}.get(fl.get('cvd1h_agree'), ''))
    if fl.get('funding_pct8h') is not None:
        parts.append(f"Funding {fl['funding_pct8h']:+.3f}% " + {'PASS': '✅', 'FAIL': '⚠️'}.get(fl.get('funding_pass'), ''))
    if fl.get('shock') and fl['shock'] != 'NONE':
        parts.append('Шок BTC ⚠️')
    if parts:
        out.append(' · '.join(p.strip() for p in parts))
    return out


def leverage_line(sizing):
    """«Плечо 10× (изолированная) · маржа $M · ликвидация ≈ P» (+ пометка, если плечо снижено ради запаса до ликвидации)."""
    line = (f"Плечо {sizing['leverage']:g}× (изолированная) · маржа ${sizing['margin']:.2f} · "
            f"ликвидация ≈ {fmt(sizing['liq_price'])} ({sizing['liq_dist_pct']:.1f}% от входа)")
    if sizing.get('lev_stepped') and sizing['leverage'] < sizing.get('lev_max', sizing['leverage']):
        line += f" · плечо снижено с {sizing['lev_max']:g}×: ликвидация должна быть дальше стопа + запас"
    return line


def sizing_line(sizing, settings, base, equity, margins):
    """«Баланс $X → риск $Y → позиция $Z (N монет), маржа 5× $M». Баланс — реальное эквити BingX, если доступно, иначе депозит из настроек
    (тогда подпись «Депозит (настройка)»). Риск уже включает множители этапа разгона и защиты."""
    bal = float(equity) if equity else float(settings['deposit_usd'])
    label = 'Баланс' if equity else 'Депозит (настройка)'
    extra = f" [стоп ${sizing['price_risk_usd']:.2f} + ком. ${sizing['cost_usd']:.2f}]" if 'price_risk_usd' in sizing else ''
    return (f"{label} ${bal:.2f} → риск с комиссией ${sizing['real_risk_usd']:.2f} ({sizing['real_risk_pct']:.2f}%){extra} → "
            f"позиция ${sizing['notional']:.2f} ({sizing['qty']:g} {base}), маржа {margins}")


def live_take(row, s):
    """Потолок RR для live-тейка (live_take_rr): если исходный RR > потолка, ужимает тейк до entry ± cap × |entry - stop|."""
    cap = s.get('live_take_rr')
    take, ref, stop = row.get('take'), row.get('reference_close'), row.get('stop')
    if not cap or float(cap) <= 0 or take is None or ref is None or stop is None:
        return take
    risk = abs(float(ref) - float(stop))
    if risk <= 0:
        return take
    cap_f = float(cap)
    if abs(float(take) - float(ref)) / risk <= cap_f + 1e-9:
        return take
    sign = 1.0 if str(row.get('side', '')).upper() == 'LONG' else -1.0
    return float(ref) + sign * cap_f * risk


def _cancel_note(bars, frame):
    """«отмена через 2ч» / «через 30 мин» по числу свечей и таймфрейму."""
    mins = bars * FRAME_MS.get(frame, 3_600_000) / 60_000
    return f"отмена через {mins / 60:g}ч" if mins >= 60 and mins % 60 == 0 else f"отмена через {mins:g} мин"


def _hh_num(x):
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def is_top_tier_model(o, s):
    """Топ-модель = тот же критерий, что даёт basis 'top_pf' в compute_weights:
    не на паузе, n >= weighting.min_trades, PF >= weighting.top_pf_threshold, avg R > 0."""
    if not isinstance(o, dict) or o.get('paused') or o.get('paper'):
        return False
    if o.get('basis') == 'top_pf':
        return True
    w = s.get('weighting') or {}
    thr = _hh_num(w.get('top_pf_threshold'))
    if thr is None:
        return False
    n, pf, avg = _hh_num(o.get('n')), _hh_num(o.get('pf')), _hh_num(o.get('avg_r'))
    return (n is not None and n >= int(w.get('min_trades', 10)) and pf is not None and pf >= thr
            and avg is not None and avg > 0)


def hash_hedge_sizing(entry, sl, cfg):
    """Расчёт под Hash Hedge: риск = account×risk_pct, стоп с учётом комиссии туда-обратно,
    потолок ноционала max_notional_usd. None — если вход/стоп некорректны."""
    entry, sl = _hh_num(entry), _hh_num(sl)
    if entry is None or sl is None or entry <= 0 or sl <= 0:
        return None
    stop_pct = abs(entry - sl) / entry
    if stop_pct <= 0:
        return None
    account = _hh_num(cfg.get('account_usd', 10000.0)) or 0.0
    risk_pct = _hh_num(cfg.get('risk_pct', 1.0)) or 0.0
    lev = _hh_num(cfg.get('max_leverage', 5.0)) or 0.0
    if account <= 0 or risk_pct <= 0 or lev <= 0:
        return None
    fee = (_hh_num(cfg.get('fee_roundtrip_pct', 0.06)) or 0.0) / 100.0
    risk_usd = account * risk_pct / 100.0
    eff = stop_pct + max(fee, 0.0)
    notional = risk_usd / eff
    cap = _hh_num(cfg.get('max_notional_usd'))
    if cap is None and cfg.get('max_margin_pct') is not None:
        cap = account * float(cfg['max_margin_pct']) / 100.0 * lev
    capped = bool(cap is not None and cap > 0 and notional > cap)
    if capped:
        notional = cap
    actual_risk = notional * eff
    return {'notional': notional, 'margin': notional / lev, 'leverage': lev, 'risk_usd': risk_usd,
            'actual_risk_usd': actual_risk, 'capped': capped, 'account_usd': account}


_HH_MULTIPLIER_PREFIXES = ('1000000', '10000', '1000', '1M')


def normalize_hash_hedge_symbol(symbol):
    """Базовый тикер в верхнем регистре: 'BTC-USDT', 'BTC/USDT', 'BTCUSDT', 'btc' -> 'BTC'."""
    s = str(symbol or '').strip().upper()
    if not s:
        return ''
    s = s.split(':')[0]                      # 'BTC/USDT:USDT' -> 'BTC/USDT'
    for sep in ('/', '-', '_'):
        if sep in s:
            parts = [x for x in s.split(sep) if x]
            if len(parts) >= 2 and parts[-1] in ('USDT', 'USDC', 'USD', 'PERP'):
                parts = parts[:-1]
            s = ''.join(parts)
            break
    if s.endswith('USDT') and len(s) > 4:
        s = s[:-4]
    return s


def is_hash_hedge_symbol(symbol, hh_cfg):
    """True, если монета есть в официальном списке Hash Hedge (hh_cfg['allowed_symbols']).
    Пустой или отсутствующий список — проверка выключена (True). Контракты BingX с множителем
    (1000PEPE, 1000SHIB, 1000BONK, 1000FLOKI…) сопоставляются с тикером без множителя (PEPE, SHIB…)."""
    allowed = (hh_cfg or {}).get('allowed_symbols')
    if not allowed or not isinstance(allowed, (list, tuple, set)):
        return True
    allowed_set = {normalize_hash_hedge_symbol(x) for x in allowed} - {''}
    if not allowed_set:
        return True
    base = normalize_hash_hedge_symbol(symbol)
    if not base:
        return False
    if base in allowed_set:
        return True
    for pref in _HH_MULTIPLIER_PREFIXES:
        if base.startswith(pref) and len(base) > len(pref) and base[len(pref):] in allowed_set:
            return True
    return False


def _hh_amt(x):
    return f"{x:.0f}" if abs(x) >= 100 else f"{x:.2f}"


def hash_hedge_allowed_models(cfg):
    """Белый список моделей Hash Hedge (hh_cfg['allowed_models']) как множество имён.
    None — список отсутствует/пуст: действует старое правило «только топ-модели» (basis top_pf)."""
    am = (cfg or {}).get('allowed_models')
    if not isinstance(am, (list, tuple, set)):
        return None
    names = {str(x).strip() for x in am if isinstance(x, str) and x.strip()}
    return names or None


def hash_hedge_model_ok(row, settings, top_tier=False, model_state=None):
    """Нужен ли сигналу блок Hash Hedge по модели.
    Если задан непустой allowed_models — только модели из списка, и только если модель не на паузе и не paper
    (независимо от basis top_pf). Иначе — прежнее правило top_models_only / top_tier."""
    cfg = (settings or {}).get('hash_hedge') or {}
    allowed = hash_hedge_allowed_models(cfg)
    if allowed is not None:
        st = model_state if isinstance(model_state, dict) else {}
        if st.get('paused') or st.get('paper') or row.get('paused') or row.get('paper') or row.get('paper_only'):
            return False
        model = row.get('strategy') or row.get('model')
        return isinstance(model, str) and model.strip() in allowed
    return not (cfg.get('top_models_only', True) and not top_tier)


def hash_hedge_line(row, settings, limit=None, top_tier=False, model_state=None, blocked=False):
    """Блок Hash Hedge для алерта (модели из allowed_models, а без списка — только топ-модели): заголовок жирным,
    затем жирным маржа — число для поля «Сумма» терминала Hash Hedge (туда вводится маржа в USDT, не номинал с 5x),
    затем позиция с плечом и риск, последней строкой — подсказка по исполнению. None — если блок не нужен."""
    cfg = (settings or {}).get('hash_hedge') or {}
    if not cfg.get('enabled', False):
        return None
    if not hash_hedge_model_ok(row, settings, top_tier=top_tier, model_state=model_state):
        return None
    # Монеты вне официального списка Hash Hedge: обычный алерт BingX остаётся, блок Hash Hedge не добавляется.
    if not is_hash_hedge_symbol(row.get('symbol'), cfg):
        return None
    # Hash Hedge — вход «Рынок», поэтому всегда от reference_close (лимитная цена BingX не используется).
    entry = row.get('reference_close')
    try:
        z = hash_hedge_sizing(entry, row.get('stop'), cfg)
    except Exception:
        return None
    if not z:
        return None
    acc = z['account_usd']
    label = f"${acc / 1000:g}k" if acc >= 1000 else f"${acc:g}"
    risk = z['actual_risk_usd']
    risk_s = f"${risk:.0f}" if abs(risk - round(risk)) < 0.05 else f"${risk:.2f}"
    lev = f"{z['leverage']:g}"
    if blocked:                                      # лимит одновременных позиций Hash Hedge занят
        return hash_hedge_blocked_line(hash_hedge_max_concurrent(settings))
    return (f"<b>Hash Hedge {label}</b>\n"
            f"<b>Сумма (USDT): ${_hh_amt(z['margin'])}</b> (в поле «Сумма» · {lev}x, изолированная)\n"
            f"Позиция с {lev}x: {_hh_amt(z['notional'])} USDT · риск {risk_s}\n"
            f"Тейк — Лимит, стоп — Рынок")


HH_BLOCK_MAX_CONCURRENT = 'MAX_CONCURRENT'


def hash_hedge_max_concurrent(settings):
    """Лимит одновременно открытых позиций Hash Hedge (hash_hedge.max_concurrent). 0 — лимит выключен."""
    cfg = (settings or {}).get('hash_hedge') or {}
    try:
        mx = int(cfg.get('max_concurrent', 3))
    except (TypeError, ValueError):
        mx = 3
    return mx


def hash_hedge_signal_eligible(v, settings, model_state=None):
    """Был ли отправленный сигнал сигналом Hash Hedge: модель из allowed_models (без списка — любая, как при
    top_models_only=false) и монета из официального списка. Текущая пауза/paper модели не важна: если сигнал
    был отправлен, позиция по нему могла быть открыта."""
    cfg = (settings or {}).get('hash_hedge') or {}
    if not cfg.get('enabled', False) or not isinstance(v, dict):
        return False
    allowed = hash_hedge_allowed_models(cfg)
    if allowed is not None:
        model = v.get('strategy') or v.get('model')
        if not (isinstance(model, str) and model.strip() in allowed):
            return False
    return is_hash_hedge_symbol(v.get('symbol'), cfg)


def hash_hedge_signal_open(sid, v, index, now):
    """Открыт ли отправленный сигнал — так же, как в _has_open_duplicate: status 'closed' — закрыт;
    если сделки нет в бумажном журнале — открыт 48 ч после отправки; иначе открыт при статусе pending/open."""
    if str(v.get('status') or '').lower() in ('closed', 'cancelled', 'canceled'):
        return False
    t = (index or {}).get(sid)
    if t is None:
        return now - v.get('ts', 0) < 48 * 3_600_000
    return t.get('status') in ('pending', 'open')


def hash_hedge_open_ids(sent, settings, index, now, weights=None, exclude=None):
    """Id открытых сигналов Hash Hedge из public_signals.sent. Сигналы, которым при отправке было сказано
    «не входить» (hh_blocked_reason), позицией Hash Hedge не считаются."""
    out = []
    for sid, v in (sent or {}).items():
        if exclude is not None and sid == exclude:
            continue
        if not isinstance(v, dict) or v.get('hh_blocked_reason'):
            continue
        if not hash_hedge_signal_eligible(v, settings):
            continue
        if hash_hedge_signal_open(sid, v, index, now):
            out.append(sid)
    return out


def hash_hedge_blocked_line(mx):
    return f"<b>Hash Hedge: не входить (уже {mx} открытые позиции)</b>"


def bingx_open_count(acct):
    """Число открытых позиций на реальном счёте BingX (только в памяти). None — если данных о позициях нет."""
    if not acct:
        return None
    pos = acct.get('positions')
    if isinstance(pos, list):
        return len(pos)
    syms = acct.get('open_symbols')
    if isinstance(syms, (set, frozenset, list, tuple)):
        return len(syms)
    return None


def bingx_growth_plan(row, o, s, rs, acct, reserved=0, limit=None, contract=None, protect_factor=None):
    """План разгона BingX для одного сигнала. Возвращает dict:
    {'status': 'ok'|'not_top'|'limit'|'skip', 'sizing': расчёт 5% | None, 'open': открыто позиций | None,
     'reserved': рекомендовано ранее в этом запуске, 'max': лимит, 'risk_pct': риск}.
    None — если разгон выключен. Размер считается от того же баланса, что и обычный расчёт BingX
    (реальное эквити BingX, если прочитано, иначе deposit_usd). Hash Hedge не затрагивается."""
    cfg = (s or {}).get('bingx_growth') or {}
    if not cfg.get('enabled', False):
        return None
    try:
        risk = float(cfg.get('risk_pct', 5.0))
        mx = int(cfg.get('max_concurrent', 2))
    except (TypeError, ValueError):
        return None
    if not (math.isfinite(risk) and risk > 0) or mx <= 0:
        return None
    if protect_factor:
        risk = risk * float(protect_factor)          # дневная защита по сигналам уменьшает и риск разгона
    opened = bingx_open_count(acct)
    out = {'status': 'ok', 'sizing': None, 'open': opened, 'reserved': int(reserved), 'max': mx,
           'risk_pct': round(risk, 4), 'limit_entry': bool(limit)}
    if cfg.get('top_models_only', True) and not is_top_tier_model(o, s):
        out['status'] = 'not_top'
        return out
    gs = dict(rs, risk_pct=risk)
    price = row['reference_close']
    if limit:
        price = limit['price']
        gs['_maker_entry_pct'] = limit['maker_pct']
    try:
        z = size_position(price, row['stop'], row['side'].upper(), gs, contract)
    except Exception:
        z = {'skip': 'ERROR'}
    if z.get('skip'):
        out['status'] = 'skip'
        out['why'] = z.get('skip')
        return out
    out['sizing'] = z
    if opened is not None and opened + int(reserved) >= mx:
        out['status'] = 'limit'
    return out


def bingx_growth_lines(plan):
    """(строка «Ставить» или None, строки в блок деталей) для разгона BingX. None в первом элементе — оставить обычную строку."""
    if not plan:
        return None, []
    st = plan['status']
    mx = plan['max']
    if st == 'not_top':
        return (None, ["BingX разгон: модель не в топе (PF ≥ порога top_pf) — для разгона BingX 5% не использовать"])
    if st == 'skip':
        return None, [f"BingX разгон {plan['risk_pct']:g}%: расчёт недоступен ({plan.get('why')})"]
    z = plan['sizing']
    lev = z['leverage']
    opened = plan['open']
    if opened is None:
        cnt = f"открытые позиции BingX не видны — проверь, что открыто меньше {mx}"
    else:
        busy = opened + plan['reserved']
        cnt = f"открыто на BingX {opened}" + (f" + рекомендовано в этом запуске {plan['reserved']}" if plan['reserved'] else '') + f" из {mx}"
    if st == 'limit':
        return (f"<b>BingX: не входить</b> — уже {mx} позиции",
                [f"BingX разгон: лимит {mx} позиции занят ({cnt}) — этот сигнал на BingX не открывать"])
    head = (f"<b>Ставить: ${z['margin']:.2f}</b> (BingX разгон {plan['risk_pct']:g}%, "
            f"позиция с {lev:g}x: ${z['notional']:.2f})")
    det = [f"BingX разгон {plan['risk_pct']:g}%: риск с комиссией ${z['real_risk_usd']:.2f} ({z['real_risk_pct']:.2f}%) · "
           f"кол-во {z['qty']:g} · {cnt}"]
    if z.get('capped'):
        det.append(f"⚠️ BingX: позиция урезана плечом {lev:g}x (риск ${z['real_risk_usd']:.2f} вместо ${z['risk_usd']:.2f})")
    return head, det


SIDE_RU = {'LONG': 'ЛОНГ', 'SHORT': 'ШОРТ'}


def _bars_word(n):
    n = abs(int(n))
    if n % 10 == 1 and n % 100 != 11:
        return 'свеча'
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return 'свечи'
    return 'свечей'


def time_exit_line(time_exit, frame):
    """«Выход по времени: через ~24ч (24 свечи 1h)»; None, если срока нет или он некорректный."""
    try:
        bars = int(time_exit)
    except (TypeError, ValueError):
        return None
    if bars <= 0:
        return None
    hours = bars * FRAME_MS.get(frame, 3_600_000) / 3_600_000
    return f"Выход по времени: через ~{hours:g}ч ({bars} {_bars_word(bars)} {frame})"


def format_message(row, sizing, regime, settings, priority=False, grade=None, time_exit=None, stage=None, equity=None,
                   protect=None, flags=None, majors=None, exit_lines=None, streak=None, b_tag=None, limit=None, early=None, top_tier=False, model_state=None, bingx=None, hh_blocked=False):
    """Алерт для Telegram (HTML <b>): направление — инструмент, плечо, вход (рынок/лимит), своя маржа жирным,
    тейк жирным, стоп жирным, затем остальное (модель, ТФ, риск, предупреждения, блок Hash Hedge) и выход по времени.
    Логика/расчёты не меняются."""
    side = row['side'].upper()
    base = row['symbol']
    mark = f" [{grade['grade']}]" if grade else ''
    if b_tag:
        mark = f" [{grade['grade'] if grade else 'B'} · {b_tag['regime']}]"
    head = (f"{'🟢' if side == 'LONG' else '🔴'} <b>{SIDE_RU.get(side, side)} — {base}USDT</b>"
            + (' ⭐' if priority else ''))
    stop, take, ref = row['stop'], row.get('take'), row['reference_close']
    sgn = '−' if side == 'LONG' else '+'
    rr = f" ({abs(take - ref) / abs(ref - stop):.1f}R)" if take and abs(ref - stop) > 0 else ''
    lev = sizing['leverage']
    if bingx and bingx.get('status') == 'ok' and bingx.get('sizing'):
        lev = bingx['sizing']['leverage']
    if limit:
        entry = f"Вход (лимит): {fmt(limit['price'])} ({_cancel_note(limit['valid_bars'], row['frame'])})"
    else:
        entry = f"Вход (рынок): ≈ {fmt(ref)}"
    bx_head, bx_rest = bingx_growth_lines(bingx)

    blocks = [
        [head],
        [f"Плечо: {lev:g}x (изолированная)"],
        [entry],
        [bx_head or f"<b>Ставить: ${sizing['margin']:.2f}</b> (позиция с {lev:g}x: ${sizing['notional']:.2f})"],
        [f"<b>Тейк: {fmt(take)}{rr}</b>" if take else "<b>Тейк: нет</b>"],
        [f"<b>Стоп: {fmt(stop)}</b> ({sgn}{sizing['stop_pct']:.2f}%)"],
    ]
    if bx_rest:
        blocks.append(bx_rest)

    rest = []
    if exit_lines:
        rest.extend(exit_lines)
    rest.append(f"Модель: {row['strategy']} · {row['frame']}{mark}")
    bx_sz = bingx['sizing'] if (bingx and bingx.get('status') == 'ok' and bingx.get('sizing')) else None
    if bx_sz:                                        # разгон BingX: количество и риск соответствуют сумме «Ставить» выше
        rest.append(f"Кол-во: {bx_sz['qty']:g} {base} · Риск: ${bx_sz['real_risk_usd']:.2f} ({bx_sz['real_risk_pct']:.2f}%)")
    else:
        rest.append(f"Кол-во: {sizing['qty']:g} {base} · Риск: ${sizing['real_risk_usd']:.2f} ({sizing['real_risk_pct']:.2f}%)")
    if limit and limit.get('market') and not bx_sz:
        rest.append(f"По рынку: сумма ${limit['market']['notional']:.2f}")
    warn = []
    if sizing.get('capped'):
        warn.append(f"позиция урезана плечом {lev:g}× (риск ${sizing['real_risk_usd']:.2f} вместо ${sizing['risk_usd']:.2f})")
    if sizing.get('lev_stepped') and lev < sizing.get('lev_max', lev):
        warn.append(f"плечо снижено с {sizing['lev_max']:g}× ради запаса до ликвидации")
    if b_tag:
        warn.append(f"исключение грейд B, риск ≤{b_tag['risk']:g}%")
    if any('не проверен' in n for n in sizing['notes']):
        warn.append('мин. ордер не проверен — сверь в BingX')
    if protect:
        warn.append(f"защита: риск ×{protect:g}")
    if majors:
        warn.append('только мажоры')
    if warn:
        rest.append('⚠️ ' + ' · '.join(warn))
    blocks.append(rest)

    hh = hash_hedge_line(row, settings, limit=limit, top_tier=top_tier, model_state=model_state, blocked=hh_blocked)
    if hh:
        blocks.append(hh.split('\n'))
    te = time_exit_line(time_exit, row['frame'])
    if te:
        blocks.append([te])
    return '\n\n'.join('\n'.join(b) for b in blocks)


def _trade_index(paper, lab):
    idx = {}
    for source in (paper, lab):
        for t in (source or {}).get('trades', []):
            if isinstance(t, dict) and 'id' in t:
                idx[t['id']] = t
    return idx


WEEK_MS = 7 * DAY_MS


def _has_open_duplicate(entries, index, row, now):
    """True, если по той же монете и модели уже есть неЗакрытый бумажный сигнал (отправленный или только отслеживаемый)."""
    for book in entries:
        for sid, v in book.items():
            if sid == row['id'] or v.get('symbol') != row['symbol'] or v.get('strategy') != row['strategy']:
                continue
            if v.get('status') == 'closed':
                continue
            t = index.get(sid)
            if t is None:
                if now - v.get('ts', 0) < 48 * 3_600_000:   # в журнале нет — считаем открытым 48 ч
                    return True
            elif t.get('status') in ('pending', 'open'):
                return True
    return False


# ---------- бумажный учёт исходов и адаптивные веса ----------

def account_modes(v, t, market, s):
    """R закрытой сделки во всех режимах выхода (plain / partial_be / pyramiding для A) и учётный v['r'] по s['exit_mode']."""
    bars = market.get((t.get('symbol'), t.get('frame')))
    t_eff = dict(t, take=v['take']) if v.get('take') is not None else t
    try:
        rp = exit_sim.simulate(t_eff, bars, 'plain')
        rb = exit_sim.simulate(t_eff, bars, 'partial_be', s['partial_be'])
        ry = None
        pump = v.get('strategy') == 'PUMP_FADE_SHORT_15M_1H'
        if (v.get('grade') == 'A' or pump) and (float(v.get('risk_pct') or 0) > 0 or pump):
            ry = exit_sim.simulate(t, bars, 'pyramiding', pyr=s['pyramiding'],
                                   risk_pct=float(v.get('risk_pct') or 0) or float(s['risk_pct']),
                                   stage=v.get('stage', 'full'))
    except Exception:
        return
    if rb is None:
        return
    v['r_plain'], v['r_pbe'] = round(rp, 4), round(rb, 4)
    if ry is not None:
        v['r_pyr'] = round(ry, 4)
    mode = s.get('exit_mode', 'partial_be')
    pick = {'partial_be': rb, 'plain': rp, 'pyramiding': ry if ry is not None else rp}.get(mode, rb)
    v['r'] = round(float(pick), 6)
    v['exit_mode'] = mode if (mode != 'pyramiding' or ry is not None) else 'plain'
    tcfg = s.get('trailing_runner') or {}
    if mode == 'partial_be' and tcfg.get('enabled'):
        try:
            rt = exit_sim.simulate_trail(t, bars, s['partial_be'], tcfg)
        except Exception:
            rt = None
        if rt is not None:
            r_t, done, exit_ms, ran = rt
            v['r_trail'] = round(float(r_t), 4)
            v['r'] = round(float(r_t), 6)
            v['exit_mode'] = 'partial_trail'
            if ran:
                v['exit_reason'] = 'trail'
            if done:
                v['closed_ms'] = int(exit_ms)
            else:
                v['status'] = 'runner'                      # остаток ещё тянется трейлингом — исход не финальный


def update_outcomes(book, index, now, market=None, s=None):
    """Заполняет исходы отслеживаемых сигналов из бумажного журнала (вход/стоп/тейк/таймаут считает сам журнал
    по правилам удержания каждой модели). Не вошедшие сделки (invalid) удаляются из учёта."""
    for sid in list(book):
        v = book[sid]
        if v.get('status') == 'closed':
            continue
        t = index.get(sid)
        if t is None:
            continue
        if t.get('status') == 'closed' and isinstance(t.get('net_r'), (int, float)):
            was_runner = v.get('status') == 'runner'
            v['status'] = 'closed'
            v['r'] = float(t['net_r'])
            v['closed_ms'] = int(t['exit_ms']) if isinstance(t.get('exit_ms'), int) else now
            v['exit_reason'] = t.get('reason')
            if market is not None and s is not None:
                account_modes(v, t, market, s)
                if was_runner and v.get('status') != 'runner' and v.get('exit_mode') != 'partial_trail':
                    v['status'] = 'runner'                  # свечей для пересчёта раннера нет — ждём следующего прогона
                    if now - v.get('closed_ms', now) > 7 * DAY_MS:
                        v['status'] = 'closed'
        elif t.get('status') == 'invalid':
            del book[sid]


def signal_only_cfg(s):
    return dict((s.get('protection') or {}).get('signal_only') or {})


def signal_trades(ps, acct, s):
    """Сделки счёта BingX, относящиеся к ОТПРАВЛЕННЫМ сигналам сканера (только в памяти).
    -> список закрытых/открытых сделок с полем signal_id, либо None, если истории сделок нет (тогда — свой учёт сканера).
    Совпадение: тот же символ и та же сторона, что у сигнала из `sent`; позиция открыта в окне
    [время отправки сигнала − lead_min; время отправки + окно], где окно = valid_bars лимитного входа × ТФ сигнала
    + extra_bars × ТФ (срок отмены входа + запас), но не меньше min_window_min и не больше max_window_hours.
    Каждая сделка и каждый сигнал используются один раз (ближайшие по времени пары первыми). Цена входа не сравнивается."""
    if not acct or acct.get('trades') is None:
        return None
    cfg = signal_only_cfg(s)
    lead = float(cfg.get('lead_min', 5)) * 60_000
    vb = int(((s.get('limit_entry') or {}).get('valid_bars', 2)) or 2)
    extra = int(cfg.get('extra_bars', 1))
    lo_w = float(cfg.get('min_window_min', 60)) * 60_000
    hi_w = float(cfg.get('max_window_hours', 12)) * 3_600_000
    sigs = []
    for sid, v in (ps.get('sent') or {}).items():
        if not v.get('ts') or not v.get('side') or not v.get('symbol'):
            continue
        frame = str(sid).split(':')[1] if str(sid).count(':') >= 2 else '1h'
        step = FRAME_MS.get(frame, 3_600_000)
        win = min(max((vb + extra) * step, lo_w), hi_w)
        sigs.append({'id': sid, 'sym': portfolio.base_symbol(v['symbol']), 'side': record_side(v),
                     't': int(v['ts']), 'win': win})
    pairs = []
    trades = list(acct.get('trades') or [])
    for i, tr in enumerate(trades):
        for j, sg in enumerate(sigs):
            if portfolio.base_symbol(tr.get('sym')) != sg['sym'] or str(tr.get('side')).upper() != sg['side']:
                continue
            dt = int(tr.get('entry_t') or 0) - sg['t']
            if -lead <= dt <= sg['win']:
                pairs.append((abs(dt), i, j))
    used_t, used_s = set(), set()
    out = []
    for _, i, j in sorted(pairs):
        if i in used_t or j in used_s:
            continue
        used_t.add(i); used_s.add(j)
        out.append(dict(trades[i], signal_id=sigs[j]['id']))
    return out


def signal_only_day_pct(matched, now, base):
    """Результат суток UTC в % от базы: только реализованный PnL ЗАКРЫТЫХ сделок по сигналам, закрытых в текущие сутки."""
    day0 = now // DAY_MS * DAY_MS
    pnl = sum(float(t.get('pnl') or 0.0) for t in matched
              if t.get('closed') and t.get('exit_t') and int(t['exit_t']) >= day0)
    return pnl / base * 100 if base > 0 else 0.0


def signal_only_drawdown(matched, since_ms, base):
    """(чистый реализованный PnL с since_ms, условное «эквити», условный «пик») по закрытым сделкам сигналов.
    Кривая = база + накопленный PnL; просадка считается от максимума кривой. Ручные сделки не участвуют."""
    rows = sorted((t for t in matched if t.get('closed') and t.get('exit_t') and int(t['exit_t']) >= int(since_ms or 0)),
                  key=lambda t: int(t['exit_t']))
    cum = peak = 0.0
    for t in rows:
        cum += float(t.get('pnl') or 0.0)
        peak = max(peak, cum)
    return cum, base + cum, base + peak


def realized_today(sent, now, default_risk):
    """(сумма R, результат в % депозита, число закрытых) по отправленным сигналам, закрытым в текущие сутки UTC."""
    day0 = now // DAY_MS * DAY_MS
    total_r, pct, closed = 0.0, 0.0, 0
    for v in sent.values():
        if v.get('status') == 'closed' and v.get('closed_ms', 0) >= day0:
            total_r += v['r']
            pct += v['r'] * float(v.get('risk_pct', default_risk))
            closed += 1
    return total_r, pct, closed


def rolling_stats(results, now, w):
    """results: [{'r':..,'closed_ms':..}]. Окно: последние window_trades закрытых сделок; если их меньше —
    сделки за последние fallback_days суток."""
    results = sorted(results, key=lambda x: x['closed_ms'])
    n_window = int(w['window_trades'])
    if len(results) >= n_window:
        chosen = results[-n_window:]
    else:
        chosen = [x for x in results if x['closed_ms'] >= now - int(w['fallback_days']) * DAY_MS]
    rs = [x['r'] for x in chosen]
    wins = sum(r for r in rs if r > 0)
    losses = -sum(r for r in rs if r < 0)
    n = len(rs)
    pf = None if n == 0 else (wins / losses if losses > 0 else (99.0 if wins > 0 else 0.0))
    return {'n': n, 'total_r': round(sum(rs), 3), 'avg_r': round(sum(rs) / n, 4) if n else None,
            'pf': round(pf, 3) if pf is not None else None,
            'wr_pct': round(100 * sum(1 for r in rs if r > 0) / n, 1) if n else None}


def risk_cap(model, s):
    """Потолок риска модели: общий risk_pct, а у low_priority_models — их собственный."""
    cap = float(s['risk_pct'])
    lp = s.get('low_priority_models') or {}
    if model in lp:
        cap = min(cap, float(lp[model]))
    return cap


def default_risk(model, s):
    w = s['weighting']
    return min(float(w['default_risk_pct'].get(model, w['default_risk_pct_other'])), risk_cap(model, s))


def compute_weights(models, results_by_model, prev, now, s, paper_models=()):
    """Пересчёт весов (раз в сутки UTC). Возвращает {model: {...stats, risk_pct, paused, priority, status}}.
    paper_models — только бумажный учёт: риск 0, статус «paper», отдельная статистика с фильтром режима BTC."""
    w = s['weighting']
    lp = s.get('low_priority_models') or {}
    out = {}
    for m in models:
        st = rolling_stats(results_by_model.get(m, []), now, w)
        was_paused = bool((prev or {}).get(m, {}).get('paused'))
        paused = was_paused
        exempt_pause = m in set(w.get('adaptive_pause_exempt_models') or [])
        if exempt_pause:
            paused = False
        if exempt_pause:
            pass
        elif st['n'] >= int(w['pause_min_trades']) and st['pf'] is not None and st['pf'] < float(w['pause_pf']):
            paused = True
        elif was_paused and (st['n'] == 0 or (st['pf'] is not None and st['pf'] >= float(w['unpause_pf']))):
            paused = False
        out[m] = dict(st, paused=paused, priority=False, risk_pct=default_risk(m, s), basis='default',
                      low_priority=m in lp, paper=False)
    # «лучшая» модель выбирается только среди основных (low_priority не могут получить ⭐)
    ready = [m for m in models if out[m]['n'] >= int(w['min_trades']) and not out[m]['paused'] and m not in lp]
    best = None
    pos = [m for m in ready if out[m]['avg_r'] > 0]
    if pos:
        best = max(pos, key=lambda m: (out[m]['avg_r'], out[m]['n']))
    top_pf_thr = w.get('top_pf_threshold')
    top_pf_risk = float(w.get('top_pf_risk_pct', w['priority_risk_pct']))
    for m in models:
        o = out[m]
        if o['paused']:
            o['risk_pct'] = 0.0; o['basis'] = 'paused'
        elif o['n'] >= int(w['min_trades']):
            if m == best:
                o['priority'] = True
            if top_pf_thr is not None and o['pf'] is not None and o['pf'] >= float(top_pf_thr) and o['avg_r'] > 0:
                o['risk_pct'], o['basis'] = top_pf_risk, 'top_pf'
            elif m == best:
                o['risk_pct'], o['basis'] = float(w['priority_risk_pct']), 'best_avg_r'
            elif o['avg_r'] > 0:
                o['risk_pct'], o['basis'] = float(w['positive_risk_pct']), 'avg_r_positive'
            else:
                o['risk_pct'], o['basis'] = float(w['nonpositive_risk_pct']), 'avg_r_nonpositive'
            o['risk_pct'] = min(o['risk_pct'], risk_cap(m, s))
        o['status'] = 'пауза' if o['paused'] else ('приоритет' if o['priority'] else 'активна')
    blocked_long = set(s.get('block_btc_4h_regimes_long') or [])
    for m in paper_models:
        res = results_by_model.get(m, [])
        st = rolling_stats(res, now, w)
        flt = rolling_stats([x for x in res if x.get('regime') not in blocked_long
                             and x.get('shock') != 'DOWN' and x.get('atr_flag') in (None, 'OK')], now, w)
        ready = (st['n'] >= int(s['promote_min_trades']) and st['pf'] is not None
                 and st['pf'] > float(s['promote_min_pf']))
        out[m] = dict(st, paused=False, priority=False, risk_pct=0.0, basis='paper_only', paper=True,
                      low_priority=False, status='paper', regime_filtered=flt, promote_ready=bool(ready))
    return out


def model_weight(weights, model, s):
    """Вес модели из сохранённых; если пересчёта ещё не было — значения по умолчанию."""
    if not s['weighting'].get('enabled', True):
        return {'risk_pct': risk_cap(model, s), 'paused': False, 'priority': False, 'avg_r': None, 'n': 0}
    o = (weights or {}).get('models', {}).get(model)
    if o:
        if o.get('paused') and model in set(s['weighting'].get('adaptive_pause_exempt_models') or []):
            # сохранённая пауза исключённой модели снимается сразу (не ждём суточного пересчёта)
            o = dict(o, paused=False, risk_pct=default_risk(model, s), basis='pause_exempt', status='активна')
        return dict(o, risk_pct=min(float(o.get('risk_pct', 0)), risk_cap(model, s)))
    return {'risk_pct': default_risk(model, s), 'paused': False, 'priority': False, 'avg_r': None, 'n': 0}


def _stat_line(o):
    return (f"n={o['n']} · WR {o['wr_pct']:.0f}% · {o['total_r']:+.1f}R · PF {o['pf']:.2f}"
            if o['n'] else 'n=0 (нет закрытых сделок)')


def promotion_candidates(ps, now, s):
    """Кандидаты paper -> live по закрытым бумажным сделкам: {'ready': [...], 'near': [...]}.
    Критерии: PF > min_pf; 'ready' — n >= min_trades И >= min_days дней с первой бумажной сделки модели; 'near' — n в [near_min, min_trades).
    Только предложение: ничего не меняется автоматически."""
    cfg = s['promotion']
    by, first = {}, {}
    for v in (ps.get('paper') or {}).values():
        m = v.get('strategy')
        if not m:
            continue
        first[m] = min(first.get(m, v.get('ts', now)), v.get('ts', now))
        if v.get('status') == 'closed' and isinstance(v.get('r'), (int, float)):
            by.setdefault(m, []).append(float(v['r']))
    out = {'ready': [], 'near': []}
    for m in sorted(set(s.get('paper_only_models') or []) | set(by)):
        if m in set(s.get('active_models') or []):
            continue
        st = pf_stats(by.get(m, []))
        n, pf = st['n'], st['pf']
        days = round((now - first[m]) / DAY_MS, 1) if m in first else 0.0
        row = {'model': m, 'n': n, 'pf': pf, 'wr_pct': st['wr_pct'], 'total_r': st['total_r'], 'days': days,
               'wr_low': st['wr_pct'] is not None and st['wr_pct'] < float(cfg.get('wr_warn', 45.0))}
        if pf is None or pf <= float(cfg.get('min_pf', 1.3)):
            continue
        if n >= int(cfg.get('min_trades', 25)) and days >= float(cfg.get('min_days', 14)):
            out['ready'].append(row)
        elif int(cfg.get('near_min_trades', 15)) <= n < int(cfg.get('min_trades', 25)) or (
                n >= int(cfg.get('min_trades', 25)) and days < float(cfg.get('min_days', 14))):
            row['why'] = 'мало истории по времени' if n >= int(cfg.get('min_trades', 25)) else 'мало сделок'
            out['near'].append(row)
    for k in out:
        out[k].sort(key=lambda r: (-(r['pf'] or 0), -r['n']))
    return out


def promotion_lines(c, s):
    """Блок «🎓 Кандидаты в реал» (только предложение)."""
    if not c:
        return []
    cfg = s['promotion']
    mode = str(cfg.get('mode', 'suggest'))
    head = '🎓 Кандидаты в реал (только предложение' + ('; режим auto не включён' if mode != 'suggest' else '') + ')'
    lines = [head]

    def fmt(r, why=None):
        wr = f"WR {r['wr_pct']:.0f}%" if r.get('wr_pct') is not None else 'WR —'
        flag = ' ⚠️ WR < 45%' if r['wr_low'] else ''
        return (f"• {r['model']}: PF {r['pf']:.2f} · n={r['n']} · {wr}{flag} · {r['total_r']:+.1f}R · {r['days']:g} дн."
                + (f" · {why}" if why else ''))
    if c['ready']:
        for r in c['ready']:
            lines.append(fmt(r))
        w = float(cfg.get('weight_pct', 1.0))
        lines.append("Как включить (правка settings.json, вручную): добавить " + ', '.join(f'"{r["model"]}"' for r in c['ready'])
                     + " в `active_models` и убрать из `paper_only_models`. Базовые риски по моделям заданы в коде "
                     "(`default_risk`), отдельного веса в settings.json для них нет: новая модель получит базовый риск "
                     "этапа (разгон ≤1%, полный до 2%) и затем адаптивные веса.")
    else:
        lines.append(f"Готовых нет (нужно PF > {float(cfg.get('min_pf', 1.3)):g}, n ≥ {int(cfg.get('min_trades', 25))}, "
                     f"≥ {float(cfg.get('min_days', 14)):g} дн. paper-истории).")
    if c['near']:
        lines.append('Почти готовы (PF подходит, данных мало):')
        for r in c['near']:
            lines.append(fmt(r, r.get('why')))
    return lines


def weekly_summary_text(weights, summary=None, stage_text=None):
    lines = ['📊 Недельная сводка (скользящее окно: последние сделки/14 дн.)']
    if stage_text:
        lines.append(stage_text)
    models = (weights or {}).get('models', {})
    for m, o in sorted(models.items(), key=lambda kv: (kv[1].get('paper', False), kv[0])):
        if o.get('paper'):
            line = f"{m} [paper]: {_stat_line(o)}"
            f = o.get('regime_filtered') or {}
            if f.get('n'):
                line += f" · с фильтром режима: n={f['n']}, {f['total_r']:+.1f}R, PF {f['pf']:.2f}"
            if o.get('promote_ready'):
                line += ' · ✅ можно повысить до live'
            lines.append(line)
        else:
            tag = ' (низкий приоритет)' if o.get('low_priority') else ''
            lines.append(f"{m}{tag}: {_stat_line(o)} · риск {o['risk_pct']:g}% · {o['status']}")
    if summary:
        gl = []
        for g in ('A', 'B', 'C'):
            st = (summary.get('live_sent', {}).get('by_grade', {}) or {}).get(g) or \
                 (summary.get('tracked_not_sent', {}).get('by_grade', {}) or {}).get(g)
            if st and st['n']:
                tag = '' if g in (summary.get('live_sent', {}).get('by_grade') or {}) else ' (не отправлялся)'
                gl.append(f"{g}{tag}: n={st['n']}, {st['total_r']:+.1f}R, PF {st['pf']:.2f}")
        if gl:
            lines.append('Грейды: ' + ' · '.join(gl))
        fl = []
        for k in ('PASS', 'FAIL'):
            st = (summary.get('funding_all') or {}).get(k)
            if st and st['n']:
                fl.append(f"{k}: n={st['n']}, {st['total_r']:+.1f}R, PF {st['pf']:.2f}")
        if fl:
            lines.append('Funding-фильтр (все закрытые live+paper сделки): ' + ' · '.join(fl))
        agree = []
        for lab, key in (('CVD 4ч', 'cvd4h_agree'), ('CVD 1ч', 'cvd1h_agree')):
            g = (summary.get('cvd_scales') or {}).get(key) or {}
            part = [f"{k}: n={st['n']}, PF {st['pf']:.2f}" for k, st in sorted(g.items()) if k in ('AGREE', 'DISAGREE') and st['n']]
            if part:
                agree.append(f"{lab} " + ' / '.join(part))
        if agree:
            lines.append('CVD совпал/не совпал с направлением (live+paper): ' + ' · '.join(agree))
        if summary.get('ranking'):
            lines.extend(ranking_lines(summary['ranking']))
        if summary.get('promotion'):
            lines.extend(promotion_lines(summary['promotion'], DEFAULTS))
        em = summary.get('exit_modes')
        if em:
            parts = [f"{k}: {em[k]['total_r']:+.1f}R, PF {em[k]['pf']:.2f}" for k in ('plain', 'partial_be', 'partial_trail', 'pyramiding') if k in em and em[k]['n']]
            lines.append(f"⚖️ Режимы выхода (закрытые A-сигналы, n={em['n']}): " + ' | '.join(parts))
        lr = summary.get('loss_reasons') or {}
        if lr.get('losses'):
            lines.append(f"🧾 Частые причины убытков (live, {lr['losses']} убыточных за 14 дн.; факты по аннотациям): " +
                         ', '.join(f'{k} ×{n}' for k, n in list(lr['counts'].items())[:5]))
        wi = whatif_lines(summary.get('whatif'))
        if wi:
            lines.extend(wi)
        ml = summary.get('momentum_ls')
        if ml:
            lines.append(f"📈 MOMENTUM_LS_PORTFOLIO [paper]: капитал {ml['equity']:.2f} ({ml['return_pct']:+.2f}%), "
                         f"ребалансов {ml['rebalances']}, комиссии {ml['fees_paid']:.2f}, funding {ml['funding_net']:+.2f}")
    return '\n'.join(lines)


# ---------- время выхода, ATR, шок BTC, грейд ----------

ACCOUNT = None        # снимок аккаунта (bingx_account.snapshot) — ставится scanner.py; только в памяти
CVD_PROVIDER = None   # ставится scanner.py (cvd_flow.Provider); None -> CVD-пометки не пишутся


def cvd_note(row, s):
    """CVD-аннотация сигнала (slope, дивергенция, согласие со стороной); при любой ошибке — {}."""
    try:
        return cvd_flow.annotate(CVD_PROVIDER, row, s['cvd'])
    except Exception:
        return {}


FUNDING = None        # {'BTC': {'pct8h': ..}} — ставится scanner.py (deriv_data.Feed.funding()); None -> funding не пишется


def funding_note(row, s):
    """Funding (% за 8ч) и funding_pass PASS/FAIL/NA для сигнала; при любой ошибке — {}."""
    try:
        cfg = s['funding_filter']
        if not cfg.get('enabled', True):
            return {}
        r = (FUNDING or {}).get(row['symbol'])
        pct = r['pct8h'] if r else None
        out = {'funding_pass': deriv_data.funding_pass(row['side'], pct, cfg)}
        if pct is not None:
            out['funding_pct8h'] = round(pct, 4)
        return out
    except Exception:
        return {}


def loss_reasons(v):
    """Объективные факты «что было против сделки» по сохранённым флагам (без оценок и текста от модели)."""
    out = []
    for key, bad, name in (('cvd4h_agree', 'DISAGREE', 'CVD 4ч'), ('cvd1h_agree', 'DISAGREE', 'CVD 1ч'),
                           ('f_ema50', 'FAIL', 'EMA50 4H'), ('f_ema200', 'FAIL', 'EMA200 4H'), ('f_st', 'FAIL', 'Supertrend 4H'),
                           ('f_rsi', 'FAIL', 'RSI 4H'), ('funding_pass', 'FAIL', 'funding')):
        if v.get(key) == bad:
            out.append(name)
    if v.get('atr_flag') not in (None, 'OK'):
        out.append('ATR')
    if v.get('shock') not in (None, 'NONE'):
        out.append('шок BTC')
    if (v.get('btc_move_pct') is not None and abs(v['btc_move_pct']) >= 0.5
            and (v['btc_move_pct'] > 0) != (str(v.get('side', '')).upper() == 'LONG')):
        out.append('BTC против')
    return out


def btc_move_during(market, start_ms, end_ms):
    """Изменение BTC (%) от open часовой свечи входа до close последней закрытой часовой свечи к моменту закрытия сделки."""
    bars = sorted(market.get(('BTC', '1h')) or [], key=lambda b: b['t'])
    a = next((b for b in bars if b['t'] <= start_ms < b['t'] + 3_600_000), None)
    z = [b for b in bars if b['t'] + 3_600_000 <= end_ms]
    if not a or not z or z[-1]['t'] < a['t']:
        return None
    return round((z[-1]['c'] / a['o'] - 1) * 100, 2)


def review_notes(ps, market, now, s, pf_trades=None):
    """«📝 Разбор» после каждого убыточного закрытого live-сигнала: только факты по сохранённым данным (правила, без ИИ).
    Один раз на сигнал (флаг rv). Если сделка на BingX сопоставлена — проскальзывание входа (только в Telegram)."""
    cfg = s['review']
    out = []
    if not cfg.get('enabled', True):
        return out
    real = {tr.get('signal_id'): tr for tr in (pf_trades or []) if tr.get('signal_id')}
    for sid, v in ps['sent'].items():
        if v.get('status') != 'closed' or v.get('rv') or v.get('r', 0) > -float(cfg.get('min_loss_r', 0.3)):
            continue
        v['rv'] = True
        if now - v.get('closed_ms', now) > 6 * 3_600_000 or not v.get('side'):
            continue
        frame = frame_of_model(v['strategy'])
        step = FRAME_MS.get(frame, 3_600_000)
        sig = v.get('sig_ms') or v.get('ts', now)
        entry_ms = sig + step
        bars = max(1, round((v['closed_ms'] - entry_ms) / step))
        if market:
            v['btc_move_pct'] = btc_move_during(market, entry_ms, v['closed_ms'])
        why = loss_reasons(v)
        reason = {'stop': 'сработал стоп', 'both_stop_first': 'сработал стоп',
                  'time_exit': 'выход по времени', 'timeout': 'выход по времени'}.get(v.get('exit_reason'), str(v.get('exit_reason')))
        lines = [f"📝 Разбор: {v['symbol']} {record_side(v)} {v['r']:+.1f}R · {v['strategy']}",
                 f"• {reason.capitalize()} через {bars} св. {frame} (~{bars * step / 3_600_000:g}ч) после входа",
                 '• Против сделки: ' + (', '.join(why) if why else 'ни один аннотационный фильтр не был против')]
        if v.get('btc_move_pct') is not None:
            lines.append(f"• BTC за время сделки: {v['btc_move_pct']:+.2f}%")
        lines.append(f"• Грейд {v.get('grade', '—')} · BTC 4H: {v.get('regime', '—')}")
        tr = real.get(sid)
        if tr and tr.get('entry') and v.get('entry'):
            adverse = (tr['entry'] / v['entry'] - 1) * 100 * (1 if record_side(v) == 'LONG' else -1)
            lines.append(f"• Проскальзывание входа vs сигнал: {adverse:+.2f}% ({'хуже' if adverse > 0 else 'лучше или равно'})")
        out.append(('PUBLIC_REVIEW:' + sid, '\n'.join(lines)))
    return out


def failure_counts(ps, now, days=14):
    """(число убыточных, {причина: n}) по закрытым live-сигналам за `days` суток (по сохранённым флагам)."""
    n, cnt = 0, {}
    for v in ps['sent'].values():
        if v.get('status') == 'closed' and v.get('r', 0) < 0 and v.get('closed_ms', 0) >= now - days * DAY_MS:
            n += 1
            rs = loss_reasons(v) or ['нет фильтров против']
            for r in rs:
                cnt[r] = cnt.get(r, 0) + 1
    return n, dict(sorted(cnt.items(), key=lambda kv: -kv[1]))


# ---------------- серия побед, план выхода, алерты частичной фиксации / добавлений ----------------
def _early_pf(ps, acct, s):
    """Сопоставление сделок BingX с сигналами (в памяти) — нужно до расчёта размера для серии побед."""
    if not (acct and acct.get('trades') is not None and s['account'].get('portfolio', True)):
        return None
    try:
        acfg = s['account']
        return portfolio.match(acct['trades'], portfolio.signal_view(ps['sent']),
                               window_ms=int(float(acfg.get('match_window_hours', 2)) * 3_600_000),
                               price_tol=float(acfg.get('match_price_tol_pct', 1.0)) / 100)
    except Exception:
        return None


def result_series(ps, pf_trades, since_ms=0):
    """[(время, R, причина)] по возрастанию времени: реальные закрытые сделки BingX, если история счёта доступна, иначе отправленные сигналы.
    Сделка, сопоставленная с сигналом бота, даёт его R; ручная (без стопа бота) — ±1.0 по знаку чистого PnL (комиссии учтены), ноль — нейтральна.
    Учитываются только сделки, закрытые не раньше since_ms (дата старта счёта, account.count_trades_since)."""
    real = []
    for tr in (pf_trades or []):
        if not tr.get('closed') or not tr.get('exit_t') or int(tr['exit_t']) < int(since_ms or 0):
            continue
        if tr.get('r') is not None:
            real.append((tr['exit_t'], float(tr['r']), None))
        elif isinstance(tr.get('pnl'), (int, float)) and tr['pnl'] != 0:           # ручная сделка: победа/убыток по знаку PnL
            real.append((tr['exit_t'], 1.0 if tr['pnl'] > 0 else -1.0, 'manual'))
    real.sort(key=lambda x: x[0])
    if real or pf_trades is not None:
        return real, 'account'
    sig = sorted((v['closed_ms'], float(v['r']), v.get('exit_reason')) for v in ps['sent'].values()
                 if v.get('status') == 'closed' and isinstance(v.get('r'), (int, float)) and v.get('closed_ms'))
    return sig, 'signals'


def win_streak(series, cfg):
    """Число подряд выигрышных закрытых сделок (R>0) с конца. Убыток (R<0) обрывает серию; выход по времени около нуля
    (|R| < neutral_abs_r) не продлевает и не сбрасывает."""
    neutral = float(cfg.get('neutral_abs_r', 0.1))
    n = 0
    for _, r, reason in reversed(series[-int(cfg.get('lookback', 30)):]):
        if abs(r) < neutral and (reason in (None, 'time_exit', 'timeout')):
            continue
        if r > 0:
            n += 1
        else:
            break
    return n


def streak_info(ps, acct, s, now, day_pct, tier, halted, pf_trades=None):
    """{'n', 'active', 'source'}: буст риска ×factor после `wins` побед подряд; не действует при защите (дневной результат <= −reduce_at_pct)."""
    cfg = s['streak_boost']
    if not cfg.get('enabled', True):
        return {'n': 0, 'active': False, 'source': None}
    series, source = result_series(ps, pf_trades, bingx_account.parse_date_ms((s.get('account') or {}).get('count_trades_since', '')))
    n = win_streak(series, cfg)
    blocked = bool(tier or halted or day_pct <= -float(s['protection'].get('reduce_at_pct', 2)))
    return {'n': n, 'active': n >= int(cfg.get('wins', 3)) and not blocked, 'source': source, 'blocked': blocked}


def boosted_risk(risk, cfg, cap=None):
    return min(float(risk) * float(cfg.get('factor', 1.5)), float(cap if cap is not None else cfg.get('max_risk_pct', 2.5)))


def risk_stage_choice(cfg, count, net_pnl, equity, peak):
    """Этап риска новой схемы (только в памяти): {'stage': 1|2, 'base', 'a', 'cap', 'fallback', 'stepped_down', 'peak_known',
    'pnl_known', 'net_positive', 'count_ok'}. Этап 2: засчитано ≥ stage2_min_trades реальных сделок И чистый результат > 0
    (нет данных о результате → этап 1). Просадка от пика ≥ drawdown_step_down_pct → на этап ниже; с этапа 1 → fallback (1%).
    Пик неизвестен → просадка не проверяется (нет данных — не понижаем и не повышаем)."""
    n2 = int(cfg.get('stage2_min_trades', 10))
    pnl_known = isinstance(net_pnl, (int, float))
    net_pos = pnl_known and float(net_pnl) > 0
    count_ok = int(count or 0) >= n2
    st = 2 if (count_ok and net_pos) else 1
    known = isinstance(peak, (int, float)) and peak > 0 and isinstance(equity, (int, float)) and equity > 0
    dd = known and (float(peak) - float(equity)) / float(peak) * 100 >= float(cfg.get('drawdown_step_down_pct', 15.0))
    fallback, stepped = False, False
    if dd:
        if st == 2:
            st, stepped = 1, True
        else:
            fallback, stepped = True, True
    if fallback:
        fb = float(cfg.get('drawdown_fallback_risk_pct', 2.0))
        base, a = fb, fb
        cap = float(cfg.get('stage1_cap_pct', 3.0))
    elif st == 2:
        base, a, cap = float(cfg.get('stage2_risk_pct', 4.0)), float(cfg.get('stage2_a_risk_pct', 5.0)), float(cfg.get('stage2_cap_pct', 5.0))
    else:
        base, a, cap = float(cfg.get('stage1_risk_pct', 2.0)), float(cfg.get('stage1_a_risk_pct', 3.0)), float(cfg.get('stage1_cap_pct', 3.0))
    return {'stage': st, 'base': base, 'a': a, 'cap': cap, 'fallback': fallback, 'stepped_down': stepped, 'peak_known': known,
            'pnl_known': pnl_known, 'net_positive': net_pos, 'count_ok': count_ok}


def equity_tier(cfg, equity, peak):
    """Ступень риска от эквити (только в памяти): {'idx','risk','stepped_down','peak_known'} или None (выключено/нет эквити).
    idx 0: < bounds[0]; idx 1: bounds[0]..bounds[1]; idx 2: > bounds[1]. Просадка от пика ≥ drawdown_step_down_pct → на ступень ниже.
    Пик неизвестен → нижняя ступень (без повышения)."""
    if not cfg or not cfg.get('enabled') or not equity or float(equity) <= 0:
        return None
    eq = float(equity)
    bounds = [float(x) for x in cfg.get('bounds_usd', [100.0, 150.0])]
    risks = [float(x) for x in cfg.get('risk_pct', [2.0, 2.5, 3.0])]
    idx = 0
    for i, bnd in enumerate(bounds):
        if (eq >= bnd) if i == 0 else (eq > bnd):
            idx = i + 1
    idx = min(idx, len(risks) - 1)
    stepped, known = False, isinstance(peak, (int, float)) and peak > 0
    if not known:
        idx = 0
    elif (float(peak) - eq) / float(peak) * 100 >= float(cfg.get('drawdown_step_down_pct', 15.0)) and idx > 0:
        idx, stepped = idx - 1, True
    return {'idx': idx, 'risk': risks[idx], 'stepped_down': stepped, 'peak_known': known}


def early_full_risk(cfg, model, grade, stage):
    """Ранний полный риск (напр. OI A после 5 сделок разгона): risk_pct или None."""
    if not cfg or not cfg.get('enabled') or stage.get('name') != 'ramp':
        return None
    if model not in (cfg.get('models') or []) or grade not in (cfg.get('grades') or ['A']):
        return None
    if int(stage.get('count') or 0) < int(cfg.get('min_ramp_trades', 5)):
        return None
    return float(cfg.get('risk_pct', 2.0))


def limit_entry(row, s, bars=None):
    """Лимитный post-only вход: {'price','offset_pct','maker_pct','taker_pct','valid_bars'} или None.
    Отступ = atr_frac×ATR(14) по свечам ТФ модели, в пределах [min_offset_pct; max_offset_pct] % цены (нет ATR → min)."""
    cfg = s.get('limit_entry') or {}
    if not cfg.get('enabled'):
        return None
    ref = float(row['reference_close'])
    side = 1 if row['side'].upper() == 'LONG' else -1
    lo, hi = float(cfg.get('min_offset_pct', 0.05)), float(cfg.get('max_offset_pct', 0.1))
    off = lo
    if bars and len(bars) >= 15 and cfg.get('atr_frac'):
        atr = exit_sim.atr_series(bars[-60:], 14)[-1]
        if atr:
            off = min(max(float(cfg['atr_frac']) * atr / ref * 100, lo), hi)
    price = ref * (1 - side * off / 100)
    if (side == 1 and price <= float(row['stop'])) or (side == -1 and price >= float(row['stop'])):
        return None
    taker = float((s.get('fees') or DEFAULTS['fees']).get('taker_fee_pct', 0.05))
    return {'price': price, 'offset_pct': off, 'maker_pct': float(cfg.get('maker_fee_pct', 0.02)), 'taker_pct': taker,
            'valid_bars': int(cfg.get('valid_bars', 2))}


def _qty(x):
    return float(f'{x:.4g}')



def side_from_levels(entry, stop, fallback=None):
    """Направление сигнала по уровням: стоп выше входа → SHORT, стоп ниже входа → LONG.
    Если уровни не заданы или совпадают — fallback (сохранённая/исходная сторона)."""
    try:
        e, st = float(entry), float(stop)
    except (TypeError, ValueError):
        return fallback
    if not (math.isfinite(e) and math.isfinite(st)) or st == e:
        return fallback
    return 'SHORT' if st > e else 'LONG'


def record_side(v):
    """Сторона сохранённой записи сигнала (sent): уровни важнее поля side (старые записи могли хранить чужую сторону)."""
    fb = str(v.get('side') or '').upper() or None
    return side_from_levels(v.get('entry'), v.get('stop'), fb)

def liq_guard_ok(parts, stop, side, lev, mmr, buf_pct):
    """Ликвидация объединённой позиции (изолированная маржа, плечо lev) должна быть дальше стопа + буфер; стоп в прибыльной зоне — всегда ОК."""
    qty = sum(q for q, _ in parts)
    avg = sum(q * e for q, e in parts) / qty
    stop_dist = side * (avg - stop) / avg
    if stop_dist <= 0:
        return True
    return (1 / lev - mmr) >= stop_dist + buf_pct / 100


def open_risk_usd(parts, stop, side):
    return sum(q * max(side * (e - stop) + exit_sim.FEE * (e + stop), 0.0) for q, e in parts)


def pyramid_plan(row, sizing, s, stage_name, equity_usd):
    """План добавлений для сигнала грейда A: [{'n','trigger','stop','qty','usd','risk_usd','skip'}]. Инварианты: суммарный выделенный риск
    <= max_total_risk_pct[этап]; открытый риск после добавления <= начального; потолок номинала = баланс × плечо; ликвидация объединённой позиции."""
    side = 1 if row['side'].upper() == 'LONG' else -1
    ent, stop0 = float(row['reference_close']), float(row['stop'])
    cfg = s['pyramiding']
    risk_usd = float(sizing['real_risk_usd'])
    fr = exit_sim.adds_plan(sizing['real_risk_pct'], stage_name, cfg)
    trig = [exit_sim.level(ent, stop0, side, 1.0), exit_sim.level(ent, stop0, side, 2.0)]
    be = exit_sim.be_price(ent, side)
    stops = [be, trig[0]]
    take = row.get('take')
    q0 = float(sizing['qty'])
    parts = [(q0, ent)]
    notional_left = float(equity_usd) * float(sizing['leverage']) - float(sizing['notional'])
    out = []
    for i in range(int(cfg.get('max_adds', 2))):
        p, st_ = trig[i], stops[i]
        item = {'n': i + 1, 'trigger': p, 'stop': st_, 'qty': 0.0, 'usd': 0.0, 'risk_usd': 0.0, 'skip': None}
        f = fr[i] if i < len(fr) else 0.0
        if i == 1 and take and ((side == 1 and take <= p) or (side == -1 and take >= p)):
            item['skip'] = 'тейк раньше +2R'
        elif f <= 0:
            item['skip'] = 'лимит суммарного риска'
        else:
            per = side * (p - st_) + exit_sim.FEE * (p + st_)
            qty = f * risk_usd / per if per > 0 else 0.0
            if qty * p > notional_left:
                qty = max(notional_left, 0.0) / p
            qty = _qty(qty)
            if qty <= 0:
                item['skip'] = 'потолок плеча/номинала'
            else:
                new_parts = parts + [(qty, p)]
                lev = float(sizing['leverage'])
                mmr = float(sizing.get('mmr', 0.005))
                if not liq_guard_ok(new_parts, st_, side, lev, mmr, float(s['leverage'].get('liq_buffer_pct', 1.5))):
                    item['skip'] = 'ликвидация ближе стопа'
                elif open_risk_usd(new_parts, st_, side) > risk_usd * 1.000001:
                    item['skip'] = 'открытый риск > начального'
                else:
                    item.update(qty=qty, usd=qty * p, risk_usd=qty * per)
                    parts = new_parts
                    notional_left -= qty * p
        out.append(item)
    return out


def exit_plan_lines(row, sizing, grade, s, stage_name, equity_usd):
    """(строки для сигнала, план добавлений|None) по режиму выхода."""
    mode = s.get('exit_mode', 'partial_be')
    side = 1 if row['side'].upper() == 'LONG' else -1
    ent, stop0 = float(row['reference_close']), float(row['stop'])
    if mode == 'partial_be':
        cfg = s['partial_be']
        trig = exit_sim.level(ent, stop0, side, float(cfg.get('trigger_r', 1.0)))
        return [f"✂️ При {fmt(trig)} (1:1): закрыть {float(cfg.get('fraction', 0.5)) * 100:g}%, стоп в БУ {fmt(exit_sim.be_price(ent, side))}"], None
    if mode == 'pyramiding' and grade == 'A':
        plan = pyramid_plan(row, sizing, s, stage_name, equity_usd)
        base = row['symbol']
        lines = []
        for it in plan:
            tag = f"+{it['n']}R"
            where = (f"стоп в БУ {fmt(it['stop'])}" if it['n'] == 1 else f"общий стоп на +1R {fmt(it['stop'])}")
            if it['skip']:
                lines.append(f"➕ Добавление {it['n']}: при {fmt(it['trigger'])} ({tag}) — не планируется ({it['skip']})")
            else:
                lines.append(f"➕ Добавление {it['n']}: при {fmt(it['trigger'])} ({tag}) → {where}, добавить {it['qty']:g} {base} (~${it['usd']:.2f})")
        lines.append('Тейк для всех частей — исходный')
        return lines, plan
    return [], None


def first_hit(bars, side, stop, lvl):
    """Бар, на котором цена впервые достигла lvl до касания стопа (в одном баре приоритет у стопа); иначе None."""
    for b in bars:
        if (b['l'] <= stop) if side == 1 else (b['h'] >= stop):
            return None
        if (b['h'] >= lvl) if side == 1 else (b['l'] <= lvl):
            return b
    return None


def exit_alerts(ps, market, now, s, block_adds, open_syms):
    """Алерты по открытым live-сигналам: partial_be — «+1R достигнут: закрой 50%, стоп в БУ»; pyramiding (A) — «можно добавить».
    Один раз на триггер (флаги al1/al2), только если сигнал ещё открыт и стоп не был затронут; наблюдение — с гранулярностью запуска."""
    mode = s.get('exit_mode', 'partial_be')
    out = []
    if mode == 'plain':
        return out
    for sid, v in ps['sent'].items():
        if v.get('status') == 'closed' or not (v.get('side') and v.get('entry') and v.get('stop') and v.get('sig_ms')):
            continue
        frame = frame_of_model(v['strategy'])
        step = FRAME_MS.get(frame, 3_600_000)
        bars = [b for b in (market.get((v['symbol'], frame)) or []) if b['t'] >= v['sig_ms'] + step]
        if not bars:
            continue
        vside = record_side(v)
        side = 1 if vside == 'LONG' else -1
        ent, stop0 = float(v['entry']), float(v['stop'])
        on_bingx = bool(open_syms and v['symbol'].upper() in open_syms)
        tail = ' (На BingX позиция по этому символу открыта.)' if on_bingx else ''
        if mode == 'partial_be':
            if v.get('al1'):
                continue
            trig = exit_sim.level(ent, stop0, side, float(s['partial_be'].get('trigger_r', 1.0)))
            hit = first_hit(bars, side, stop0, trig)
            if hit is None:
                continue
            v['al1'] = True
            if now - (hit['t'] + step) > 3 * 3_600_000:
                continue
            fr = float(s['partial_be'].get('fraction', 0.5))
            out.append(('PUBLIC_PBE:' + sid, f"✂️ {v['symbol']} {vside}: достигнуто +1R ({fmt(trig)}). Закрой {fr * 100:g}% позиции, "
                        f"стоп перенеси в БУ {fmt(exit_sim.be_price(ent, side))}; остаток — к исходному тейку {fmt(v.get('take')) if v.get('take') else ''} "
                        f"или выход по времени.{tail}"))
        elif mode == 'pyramiding' and v.get('grade') == 'A' and v.get('pyr_plan'):
            if block_adds:
                continue
            for it in v['pyr_plan']:
                flag = f"al{it['n']}"
                if v.get(flag) or it.get('skip'):
                    continue
                if it['n'] == 2 and not v.get('al1'):
                    continue
                hit = first_hit(bars, side, stop0, it['trigger'])
                if hit is None:
                    break
                v[flag] = True
                if now - (hit['t'] + step) > 3 * 3_600_000:
                    continue
                stop_txt = 'БУ' if it['n'] == 1 else '+1R'
                out.append((f"PUBLIC_PYR{it['n']}:" + sid,
                            f"➕ Можно добавить {v['symbol']} {vside}: достигнуто +{it['n']}R ({fmt(it['trigger'])}). "
                            f"Добавить {it['qty']:g} монет (~${it['usd']:.2f}), новый общий стоп {stop_txt} {fmt(it['stop'])}. "
                            f"Тейк — исходный.{tail}"))
    return out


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
        sym, side = v['symbol'], record_side(v)
        frame = frame_of_model(v['strategy'])
        bars = market.get((sym, frame)) or []
        px = bars[-1]['c'] if bars else None
        risk = abs(float(v['entry']) - float(v['stop']))
        n = v.get('max_hold_bars') or time_exit_bars(v['strategy'], s)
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
    for k in ('top_pf_risk_pct', 'priority_risk_pct', 'positive_risk_pct', 'nonpositive_risk_pct', 'default_risk_pct_other'):
        if k in w and w[k] is not None:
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



def pause_reply_markup(day_key):
    """Две inline-кнопки управления дневной паузой в Telegram."""
    return {
        'inline_keyboard': [
            [{'text': '⛔ Оставить паузу', 'callback_data': f'pause_keep:{day_key}'}],
            [{'text': '▶️ Снять паузу (не заходил)', 'callback_data': f'pause_resume:{day_key}'}],
        ]
    }


TG_BOLD_OPEN, TG_BOLD_CLOSE = '<b>', '</b>'


def telegram_text_payload(text):
    """Поля text/parse_mode для sendMessage.
    Сообщение без наших маркеров <b>…</b> уходит как раньше — обычным текстом, без parse_mode.
    Если маркеры есть: весь текст экранируется (& < >), маркеры возвращаются как теги, parse_mode=HTML —
    поэтому «WR < 45%», «PF > 1.3» и «&» в других строках не ломают отправку."""
    text = '' if text is None else str(text)
    if TG_BOLD_OPEN not in text:
        return {'text': text}
    esc = text.replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')
    esc = esc.replace('&lt;b&gt;', TG_BOLD_OPEN).replace('&lt;/b&gt;', TG_BOLD_CLOSE)
    return {'text': esc, 'parse_mode': 'HTML'}


def notification_reply_markup(key):
    """Возвращает reply_markup для уведомлений, которым нужны кнопки (пауза до 00:00 UTC)."""
    if isinstance(key, str) and (key.startswith('PUBLIC_PROTECT_STOP:') or key.startswith('PUBLIC_HALT:')):
        day_key = key.split(':', 1)[1]
        if len(day_key) == 10:
            return pause_reply_markup(day_key)
    return None


def poll_telegram_callbacks(state, env=None, opener=None, timeout=5):
    """Опрос callback_query из Telegram getUpdates в начале прохода (короткий timeout, строго свой chat_id)."""
    env = os.environ if env is None else env
    token = (env.get('TELEGRAM_BOT_TOKEN') or '').strip()
    expected_chat = (env.get('TELEGRAM_CHAT_ID') or '').strip()
    if not token or not expected_chat:
        return {'ok': False, 'reason': 'not_configured', 'processed': 0, 'last_action': None}
    ps = state.setdefault('public_signals', {})
    offset = ps.get('tg_update_offset')

    def _tg_call(method, payload):
        try:
            data = urllib.parse.urlencode(payload).encode('utf-8')
            req = urllib.request.Request(f'https://api.telegram.org/bot{token}/{method}', data=data, method='POST')
            open_fn = opener.open if opener is not None else urllib.request.urlopen
            with open_fn(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode('utf-8', errors='replace'))
        except Exception:
            return None

    params = {'timeout': 0, 'allowed_updates': json.dumps(['callback_query'])}
    if offset is not None:
        try:
            params['offset'] = int(offset)
        except (TypeError, ValueError):
            pass
    resp = _tg_call('getUpdates', params)
    if not isinstance(resp, dict) or not resp.get('ok'):
        return {'ok': False, 'reason': 'poll_failed', 'processed': 0, 'last_action': None}
    updates = resp.get('result') or []
    if not isinstance(updates, list):
        return {'ok': True, 'reason': None, 'processed': 0, 'last_action': None}

    max_uid = None
    processed = 0
    last_action = None
    for u in updates:
        if not isinstance(u, dict):
            continue
        uid = u.get('update_id')
        if isinstance(uid, int):
            max_uid = uid if max_uid is None else max(max_uid, uid)
        cq = u.get('callback_query')
        if not isinstance(cq, dict):
            continue
        msg = cq.get('message') or {}
        chat_id = str((msg.get('chat') or {}).get('id', '')).strip()
        if chat_id != expected_chat:
            continue
        data = str(cq.get('data') or '').strip()
        cq_id = str(cq.get('id') or '').strip()
        msg_id = msg.get('message_id')
        if data.startswith('pause_resume:'):
            day_key = data.split(':', 1)[1].strip()
            if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', day_key):
                continue
            ps['pause_override_day'] = day_key
            day_rec = (ps.get('stats') or {}).get('days', {}).get(day_key)
            if isinstance(day_rec, dict):
                day_rec['protect_stop'] = False
            mf = ps.get('majors_flags')
            if isinstance(mf, dict) and mf.get('day') == day_key:
                mf.pop('protect', None)               # «только мажоры» из-за защиты тоже снимается кнопкой
            if cq_id:
                _tg_call('answerCallbackQuery', {'callback_query_id': cq_id, 'text': 'Пауза снята — сигналы продолжатся'})
            if msg_id is not None:
                _tg_call('editMessageReplyMarkup', {'chat_id': expected_chat, 'message_id': msg_id, 'reply_markup': json.dumps({'inline_keyboard': []})})
            _tg_call('sendMessage', {'chat_id': expected_chat,
                                     'text': f'▶️ Пауза на {day_key} снята — продолжаю присылать сигналы.',
                                     'disable_web_page_preview': 'true'})
            processed += 1
            last_action = f'resume:{day_key}'
        elif data.startswith('pause_keep:'):
            day_key = data.split(':', 1)[1].strip()
            if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', day_key):
                continue
            if ps.get('pause_override_day') == day_key:
                ps.pop('pause_override_day', None)
            if cq_id:
                _tg_call('answerCallbackQuery', {'callback_query_id': cq_id, 'text': 'Пауза остаётся до 00:00 UTC'})
            if msg_id is not None:
                _tg_call('editMessageReplyMarkup', {'chat_id': expected_chat, 'message_id': msg_id, 'reply_markup': json.dumps({'inline_keyboard': []})})
            _tg_call('sendMessage', {'chat_id': expected_chat,
                                     'text': f'⛔ Ок, пауза на {day_key} остаётся до 00:00 UTC (07:00 НСК).',
                                     'disable_web_page_preview': 'true'})
            processed += 1
            last_action = f'keep:{day_key}'

    if max_uid is not None:
        ps['tg_update_offset'] = max_uid + 1
    return {'ok': True, 'reason': None, 'processed': processed, 'last_action': last_action}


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
    pause_overridden = str(ps.get('pause_override_day') or '') == day_key
    daily_prot_off = not (s.get('daily_protection') or {}).get('enabled', True)   # settings: daily_protection.enabled=false
    if daily_prot_off:
        protection_off = True
    if protection_off or pause_overridden:
        halted = False                                # временный override или ручное снятие паузы кнопкой
    elif prot.get('enabled', True):
        if day_pct <= -float(prot['stop_at_pct']):
            tier = 'STOP'
        elif day_pct <= -float(prot['reduce_at_pct']):
            tier = 'REDUCE'
    protect_factor = float(prot.get('reduce_factor', 0.5)) if tier == 'REDUCE' else None
    streak = streak_info(ps, acct, dict(s, protection=prot), now, day_pct, tier, halted, _early_pf(ps, acct, s))
    block_adds = bool(tier or halted or (not pause_overridden and not daily_prot_off and day_pct <= -float(prot.get('reduce_at_pct', 2.0) if prot_over else s['pyramiding'].get('no_adds_day_pct', 2.0))))
    majors_label, majors_set = majors_state(ps, dayc_blocked(ps, day_key), s, market, now, tier, halted, day_key)
    if daily_prot_off:
        majors_label, majors_set = None, None         # дневная защита выключена: «только мажоры» не действует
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
        min_stop = float(s['min_stop_pct'])
        if stop_pct < min_stop and not math.isclose(stop_pct, min_stop, rel_tol=0.0, abs_tol=1e-9):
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
    bx_reserved = 0                              # BingX разгон: сколько топ-сигналов уже рекомендовано в этом запуске
    hh_mx = hash_hedge_max_concurrent(s)
    hh_open_n = len(hash_hedge_open_ids(ps['sent'], s, index, now, weights))
    hh_reserved = 0                              # Hash Hedge: сколько сигналов HH рекомендовано в этом запуске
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
            stage_risk = rs_stage['a'] if g['grade'] == 'A' else rs_stage['base']
            if s['weighting'].get('enabled', True) and not rs_stage['fallback'] and o.get('basis') == 'top_pf':
                stage_risk = min(max(stage_risk, float(o.get('risk_pct', stage_risk))), rs_stage['cap'])
            risk = stage_risk * (protect_factor or 1.0)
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
        bx_plan = bingx_growth_plan(row, o, s, rs, acct, reserved=bx_reserved, limit=lim,
                                    contract=contracts.get(row['symbol']), protect_factor=protect_factor)
        if bx_plan and bx_plan['status'] == 'ok':
            bx_reserved += 1
        exit_lines, pyr_plan = exit_plan_lines(send_row, sizing, g['grade'], rs, stage['name'], eq_usd)
        hh_eligible = hash_hedge_line(send_row, rs, limit=lim, top_tier=is_top_tier_model(o, s), model_state=o) is not None
        hh_blocked = bool(hh_eligible and hh_mx > 0 and hh_open_n + hh_reserved >= hh_mx)
        if hh_eligible and not hh_blocked:
            hh_reserved += 1
        notifications.append(('PUBLIC_SIGNAL:' + row['id'],
                              format_message(send_row, sizing, regime, rs, priority=bool(o.get('priority')),
                                             grade=g if s['grading'].get('enabled', True) else None,
                                             time_exit=(row.get('max_hold_bars') if s['time_exit'].get('enabled', True) and row.get('max_hold_bars') else time_exit_bars(row['strategy'], s)), stage=stage,
                                             equity=equity, protect=protect_factor, flags=fl,
                                             majors=majors_label, exit_lines=exit_lines,
                                             streak=(streak['n'], risk) if boosted else None,
                                             b_tag=({'regime': regime, 'risk': risk, 'lev': lev_max, 'side': row['side'].upper()} if (b_exc or b_long_exc) else None),
                                             limit=lim, early=efr,
                                             top_tier=is_top_tier_model(o, s),
                                             model_state=o, bingx=bx_plan, hh_blocked=hh_blocked)))
        ps['sent'][row['id']] = {'ts': now, 'strategy': row['strategy'], 'symbol': row['symbol'],
                                 'risk_pct': round(sizing['real_risk_pct'], 4),
                                 **({} if equity else {'notional': round(sizing['notional'], 2)}),
                                 'grade': g['grade'], 'score': g['score'],
                                 'side': side_from_levels(row['reference_close'], row['stop'], str(row['side']).upper()),
                                 'entry': row['reference_close'],
                                 'stop': row['stop'], 'regime': regime, 'sig_ms': row['signal_open_ms'],
                                 'stage': stage['name'], 'take': send_row.get('take'),
                                 **({'max_hold_bars': row['max_hold_bars']} if row.get('max_hold_bars') else {}),
                                 **({'pyr_plan': pyr_plan} if pyr_plan else {}),
                                 **({'streak': streak['n']} if boosted else {}),
                                 **({'b_transition': True} if b_exc else {}),
                                 **({'b_long_model': True} if b_long_exc else {}), **fl,
                                 **({'hh_blocked_reason': HH_BLOCK_MAX_CONCURRENT,
                                     'hh_open_at_send': hh_open_n + hh_reserved} if hh_blocked else {})}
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
              "(00:00 UTC = 07:00 по Новосибирску).\n"
              "Если не заходил в эти сделки — нажми «Снять паузу», и сигналы продолжатся на ближайшем проходе (до 15 мин)."))
    if halted and halt_key not in state.get('notified', {}) and stop_key not in state.get('notified', {}):
        notifications.append((halt_key,
            (f"⛔ Дневной лимит убытка: результат сделок по сигналам сканера за сутки UTC {day_pct:+.1f}% "
             f"(лимит −{s['daily_loss_limit_pct']:g}%). " if sig_day else
             f"⛔ Дневной лимит убытка: результат по счёту BingX за сутки UTC {day_pct:+.1f}% "
             f"(лимит −{s['daily_loss_limit_pct']:g}%). " if acct_day else
             f"⛔ Дневной лимит убытка: бумажный результат отправленных сигналов за сутки UTC "
             f"{day_r:+.2f}R ≈ {day_pct:+.1f}% депозита (лимит −{s['daily_loss_limit_pct']:g}%). ") +
            'Новые сигналы не отправляются до следующих суток (00:00 UTC = 07:00 по Новосибирску).\n'
            'Если не заходил в эти сделки — нажми «Снять паузу», и сигналы продолжатся на ближайшем проходе (до 15 мин).'))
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
