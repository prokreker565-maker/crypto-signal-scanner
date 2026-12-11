# Изменения относительно исходного сканера

Логика стратегий не менялась. Реальных ордеров в коде нет и не добавлялось.

1. `public_signals.py` (новый файл) и `settings.json` (новый файл): список активных моделей, фильтры (BTC 4H режим, минимальный стоп),
   размер позиции, дневной лимит убытка и лимит числа сигналов, формат сообщения Telegram.
2. `scanner.py`:
   - импорт `public_signals`, константа `PUBLIC_ACTIVE`;
   - в основной бумажный журнал регистрируются только модели из `PUBLIC_ACTIVE`;
   - запись в журналы top_trader и trap только для моделей из `PUBLIC_ACTIVE`;
   - переменная `contracts` инициализируется до запроса (нужна для минимального ордера BingX);
   - вместо `prepare_profit_signals(...)` и prepend `vwap_quote.alerts(...)` в Telegram уходит только результат `public_signals.prepare(...)`;
   - в `latest.json` добавлено поле `public_signals`.
3. `strategy_lab.py`: в `update()` регистрируются только кандидаты из списка активных моделей.
4. `profit_review_watchlist.json`: начальный пустой реестр `{"variants": {}}` (в исходнике его создавал предыдущий запуск; без него сканер падает при пустом состоянии).
5. `tests/test_scanner.py`: два теста про `claude_flag.py` помечены `skip` (модуля нет в проекте). Добавлен `tests/test_public_signals.py`.
6. `.github/workflows/skan.yml` (новый): запуск только `python scanner.py`, состояние в ветке `state`.


## Добавлено: лонг-модель
- `settings.json`: в `active_models` добавлена `BULL_TREND_V1_SWEEP_REVERSAL_LONG_1H` (алиас создаётся `bull_long_regime.promote_all` в `scanner.py` — код не менялся, проверено повтором 6 реальных сигналов); `block_btc_4h_regimes` разделён на `_short` (TRANSITION/UNKNOWN) и `_long` (TRANSITION/UNKNOWN/DOWNTREND).
- `public_signals.py`: фильтр режима BTC выбирается по стороне сигнала; причина пропуска `BTC_4H_<РЕЖИМ>_<LONG|SHORT>`.
- `tests/test_public_signals.py`: тесты режимов и минимального стопа для лонга.

## Добавлено: адаптивные веса
- `public_signals.py`: учёт исходов отправленных (`state.public_signals.sent`) и «виртуальных» сигналов моделей на паузе (`virtual`), пересчёт весов раз в сутки UTC (`weights`), порядок отправки по весу, еженедельная сводка. Параметры — `settings.json → weighting`.
- `tests/test_public_signals.py`: тесты скользящей статистики, весов, паузы/восстановления, порядка отправки, дневного лимита и сводки.

## Полу-live режим
- Торговые сигналы: заголовок «🟢/🔴 ТОРГОВЫЙ СИГНАЛ», плечо ≤ 5× (позиция режется до депозит×5, при реальном риске < 50% плана — пропуск), риск ≤ 2% (веса 2% / 1.5% / 1%), дневной стоп −4%, максимум 4 сигнала в сутки. Код выставления ордеров по-прежнему отсутствует.

## Добавлено: low-priority live-модели и paper-only лонги
- `settings.json`: `ROLLING_VWAP_REV_SHORT_15M`, `WEAK_BREAKDOWN_VOLUME_GUARD_SHORT_4H_PAPER` в `active_models` с риском 1% (`low_priority_models`), `paper_only_models` (`VP_SUPPORT_LONG_1H`, `OVERSOLD_HL_BREAK_LONG_1H`), правило промоута (`promote_min_trades`/`promote_min_pf`).
- `new_longs.py` (новый): расчёт двух paper-only лонгов; `scanner.py` добавляет их кандидатов в журнал; `paper_journal.py`: сроки удержания и регэксп дубликатов для новых имён.
- `public_signals.py`: paper-only модели отслеживаются в `state.public_signals.paper` (режим BTC 4H, шок, ATR записываются, не блокируют) и не расходуют слоты/бюджет.

## Добавлено: грейд, шок BTC, ATR, выход по времени, статистика
- `public_signals.py`: `grade_signal` (A/B/C; C и, при `only_a_signals`, B — только в бумажный журнал), `btc_shock`, `atr_pct`/`atr_flag`, `time_exit_bars`/`apply_time_exit`, приоритет слотов «оригинальные модели → грейд → вес».
- `public_stats.py` (новый): суточные файлы `stats/daily/*.json`, `stats/summary.json`, суточный текст отчёта.
- `paper_journal.py`: константа `TIME_EXIT_REASON` (по умолчанию `'timeout'`); `scanner.py` ставит `'time_exit'` и подменяет `HOLDS` моделей публичной сборки значениями из `settings.json → time_exit` (в т.ч. `MTF_LAB_WEEKLY_FLIP_SHORT_1H`: 72 → 24 свечи).
- `.github/workflows/skan.yml`: в ветку `state` сохраняется и каталог `stats/`.
- Тесты: `tests/test_public_extras.py`, `tests/test_new_longs.py`.

## Добавлено: CVD-прокси (paper-only)
- `cvd_flow.py` (новый): taker-buy klines Binance (futures → зеркало спота), метрики CVD, аннотации сигналов, paper-модель `CVD_DIVERGENCE_REV_1H`; провайдер с кэшем, лимитом запросов и фолбэком.
- `scanner.py`: создаёт провайдер, считает модель для первых 12 монет; `paper_journal.py`: срок удержания и регэксп дубликатов для `CVD_`.
- `public_signals.py`: пометки `cvd_*` в `sent`/`virtual`/`paper` (live не блокируется), `settings.json → cvd`, модель добавлена в `paper_only_models`.
- `settings.json` приведён в соответствие с кодом (5 live-моделей, paper-only, все блоки настроек).
- Тесты: `tests/test_cvd_flow.py`; `tests/test_weak_short_paper.py` — проверка сроков удержания ослаблена (их подменяет time_exit).

## Изменение риска (t28u)
- `risk_pct` 2% (было 1%), веса ⭐ 2% / плюс 1.5% / минус 1%; до 10 сделок: оригинальные шорты 2%, лонг 1.5%; `ROLLING_VWAP_REV_SHORT_15M` и `WEAK_BREAKDOWN…` — 1%; дневной лимит −4% (было −3%; с t34u — −6.7%, защита −2%/−3%). 4 сигнала/сутки и плечо ≤ 5× без изменений. Тесты обновлены (+`RiskScaleTests`).

## Разгон риска (t30u)
- `public_signals.py`: `ramp_stage` (устойчивый счётчик закрытых live-сигналов `state.public_signals.ramp`), `apply_ramp` (риски и веса × `risk_ramp.factor`), `stage_line`; этап в сигнале, недельной сводке и `public_signals_latest.json → risk_stage`. Настройки `settings.json → risk_ramp` (`trades_threshold`=10, `factor`=0.5, `force_stage`, `offset`, `enabled`). Тесты: `RampTests`.

## Read-only счёт BingX (t31u)
- `bingx_account.py` (новый): allowlist-гард (только GET, 4 пути), подписанный клиент без редиректов, снимок аккаунта в памяти; `public_signals.py`: эквити для размера, реальные закрытые сделки для разгона, дневной PnL, пропуск монет с позицией, одно уведомление в сутки при недоступности; `scanner.py`: снимок перед `prepare`, в лог только статус; `skan.yml`: env `BINGX_API_KEY`/`BINGX_SECRET_KEY` из secrets. Данные счёта нигде не сохраняются. Тесты: `tests/test_bingx_account.py`.

## Paper-only: моментум-портфель, funding, OI (t32u)
- Новые файлы: `deriv_data.py` (funding/тикеры/ряд OI), `deriv_models.py` (BREAKOUT_OI_VOL_4H, OI_PRICE_EXPANSION_REAL_OI_SHORT/LONG_1H), `momentum_ls.py` (MOMENTUM_LS_PORTFOLIO), `tests/test_deriv_t32.py`.
- `public_signals.py`: `funding_note`/`note` (funding_pct8h, funding_pass на каждом sent/virtual/paper), `funding_filter.enforce_live` (по умолчанию false), настройки `deriv`, `momentum_ls`, три новых paper-only модели, строки в недельной сводке; `public_stats.py`: `by_funding_pass`, `funding_all`.
- `scanner.py`: один запрос funding + тикеров за запуск, снимок OI 12 монет, обновление портфеля, кандидаты OI/пробоя по этим 12 монетам. Ошибки не роняют скан.
- `paper_journal.py`: HOLDS и префикс `BREAKOUT_`.

## Защита по суткам и суточный отчёт (t33u)
- `public_signals.py`: настройки `protection`, `daily_report_telegram=true`, `report_every_days`; тиры REDUCE/STOP (`PROTECTION_STOP`, уведомление `PUBLIC_PROTECT_STOP:`), строка «Защита» в сигнале, `report_days_due`, `daily_report_text`, накопительные `ps['cum']` (R и бумажная оценка $).
- `bingx_account.py`: `snapshot(..., report_days)` дополнительно считает PnL периода и с даты старта (только GET /user/income, только когда отчёт уходит в этом запуске); `max_calls` 40.
- Тесты: `tests/test_protection_report.py`.

## Ещё (t35u–t37u)
- `only_a_signals` по умолчанию true; momentum-вселенная — все перпы выше $300k, пул потоков + кэш `pending`; шапка суточного отчёта (статус/макс. риск/этап/Только A/число live-моделей), уведомление на каждый переход защиты (`PUBLIC_PROTECT_REDUCE/STOP`).
- Временный override `protection.disabled_until` (до 2026-12-11T00:00Z отключены все стопы по дневному убытку, затем включаются сами).
- Портфель BingX: `portfolio.py`, расширение `bingx_account.snapshot` (positions/trades), раздел «Портфель» в отчёте, уведомления о закрытии (`PRIVATE:PFCLOSE:`), `tests/test_portfolio.py`.


## t38u–t42u
- Новые файлы: `cvd_trades.py` (короткий поток: 1m taker-buy klines → aggTrades → BingX trades), `filters4h.py` (EMA50/200, RSI14, Supertrend), `liquidations.py` (алерты OKX/OI + кандидаты LIQ_*), `news_impulse.py` (NEWS_IMPULSE_15M).
- `cvd_flow.py`: `annotate_scales` (cvd4h/24h/1h), `Provider.flow`; `public_signals.py`: `flags_note`/`note(row, s, market)`, `flags_line`, `majors_state`, `time_exit_alerts`, `rank_models`, `whatif_lines`, `loss_reasons`/`review_notes`/`failure_counts`, `leverage_max`/`pick_leverage`/`mmr_for`, `sizing_line`/`leverage_line`; `public_stats.whatif`.
- `scanner.py`: хуки news_impulse (в цикле по символам), ликвидации (запрос до цикла, кандидаты после), печать источников CVD и ликвидаций; `paper_journal.py`: HOLDS=8 для новых paper-моделей, префиксы NEWS_/LIQ_.
- Настройки: `majors_only`, `ranking`, `liquidations`, `news_impulse`, `review`, `leverage`, `filters4h`, `time_exit_alert`, `cvd.*` (short_flow…).

## t43u–t44u
- `exit_sim.py` (новый): симуляция режимов выхода plain / partial_be / pyramiding по свечам журнала; `adds_plan` (инвариант суммарного риска).
- `public_signals.py`: `exit_mode`, `partial_be`, `pyramiding`, `streak_boost`; `account_modes` (учётный R закрытых сигналов), `exit_plan_lines`, `pyramid_plan`, `exit_alerts`, `exit_modes_summary`, `win_streak`/`streak_info`/`boosted_risk`.
- Учётный `r` записей `sent`/`virtual` теперь по `exit_mode` (partial_be): влияет на адаптивные веса, суточный/защитный учёт; исходные R сохраняются в `r_plain`.
- Тесты: `tests/test_t43_t44.py`.

## t46u
- `account_report.py` (новый): сводка по счёту в Telegram; `bingx_account.snapshot` хранит в памяти `balance_raw`/`positions_raw`.
- `.github/workflows/skan.yml`: вход `account_report`; шаги scan/save-state пропускаются при нём.
- `public_signals.py`: `promotion_candidates`, `promotion_lines`, настройка `promotion`. Тесты: `tests/test_t46.py`.

## PUMP_FADE_SHORT_15M_1H
- `pump_fade.py` (новый): памп 2–8ч ≥15%, триггер слабости 15m/1h, скан широкой вселенной по тикеру; `scanner.py` — хук; `paper_journal.py` — сохранение аннотаций; `public_signals.py` — `pump_tags`, режимы выхода для модели. Тесты: `tests/test_pump_fade.py`.

## VWAP_RANGE_REV_1H
- Новый модуль `vwap_range.py` (VWAP/σ за 12 баров 1h, ER за 72 бара, сигналы лонг/шорт), подключён в `scanner.py` после PUMP_FADE.
- `paper_only_models` + `VWAP_RANGE_REV_1H`; удержание 48 баров 1h (`time_exit.bars_by_model`); префикс `VWAP_RANGE_` в проверке «одна позиция на символ» журнала.
- `with_full_stop_policy` не переписывает тейк, если у кандидата `fixed_take` (цель = VWAP на момент входа).
- Аннотации `stop_below_live_min`, `would_block_regime`, `would_block_shock` сохраняются в журнале и в бумажной книге.
- Встроенное расписание GitHub в `.github/workflows/skan.yml` НЕ возвращалось (удалено пользователем в bfdec24); тест `test_t46` теперь проверяет отсутствие `schedule:`.

## Шорт разрешён при BTC 4H TRANSITION (11.12.2026)
- `block_btc_4h_regimes_short`: `['TRANSITION', 'UNKNOWN']` → `['UNKNOWN']` (в `settings.json` и в `DEFAULTS` public_signals.py). Лонги не менялись: по-прежнему блокируются при TRANSITION / UNKNOWN / DOWNTREND. Размер риска и фильтр шока не менялись.
- Аннотации `would_block_regime` бумажных моделей (VWAP_RANGE_REV_1H, PUMP_FADE_SHORT_15M_1H) используют ту же настройку, поэтому для шортов в TRANSITION теперь false. Ранее записанные аннотации не пересчитываются.

## Ветка state больше не перезаписывает код и настройки main (T-8)
- Причина: шаг Restore делал `git checkout FETCH_HEAD -- .` и возвращал из ветки state все файлы, включая код, `settings.json` и workflow. Ветка state содержала их старые копии, потому что шаг Save не мог очистить индекс (`git rm -r --cached .` без `-f` падал с «staged content different…»), и в state попадали код/настройки.
- Исправление: Restore восстанавливает только файлы состояния (json/txt в корне и `stats/`, кроме `settings.json`, `requirements.txt`, `cmc_rank_snapshot.json`). Save очищает индекс с `-f`, поэтому в state попадают только файлы состояния. Force-push ветки state сохранён. Расписание GitHub не возвращалось.

## Аудит правил, PUMP_FADE 2 из 3, повтор BingX 100410, B-шорт в TRANSITION (11.12.2026)
- Аудит: эффективные настройки последнего запуска (#27) совпали с main и с ожидаемым списком (5 live-моделей, рамп 1%/вес ×0.5, серия ×1.5 ≤2.5%, плечо A≤10×/B,C≤5×, защита −2/−3/−6.7% с override до 2026-12-11T00:00Z, 4 сигнала/день, only-A, partial_be, выход по времени 48/24/12, режимы BTC, шок 1.5%/3%, мин. стоп 2%, ATR, ликвидации ≤2/день, paper-модели). Устаревших значений не найдено. Ключ `PUBLIC_HALT:2026-12-10` в `notified` записан более ранним запуском 10.12 (≈18:12 МСК = 22:12 UTC+7), когда дневной убыток был ≤ −6.7%; при `halted=false` и override защиты он ни на что не влияет.
- `pump_fade`: триггер слабости — 2 из 3 признаков (`min_signs`), объём < 75% (`vol_decline_ratio`), в журнал пишется `trigger_signs`.
- `http_retry.py` + `scanner.http_json`: повтор GET BingX при 100410 (1/2/4 с + джиттер, бюджет сна 120 с), строка `bingx_retry:` в логе.
- `b_short_transition`: live-исключение для B SHORT в TRANSITION (риск ≤1%, плечо ≤5×, пометка в Telegram); см. README.
- Тесты: tests/test_http_retry.py, tests/test_b_short_transition.py, обновлён tests/test_pump_fade.py.

## ROLLING_VWAP / WEAK_BREAKDOWN: 1% в рампе (11.12.2026)
- `risk_ramp.exempt_low_priority_models` — исключение из рампа для двух низкоприоритетных live-моделей; риск после бонуса серии ограничен их капом. Сохранённый урезанный вес поднимается до текущего значения по умолчанию.
- Тесты: tests/test_low_priority_ramp_exempt.py; обновлены ожидания в tests/test_public_extras.py (0.5 → 1.0).

## Ручные сделки, комиссии, наблюдение за позициями (11.12.2026)
- `result_series`: ручные закрытые сделки счёта (по знаку PnL) участвуют в серии побед; учитываются сделки с даты `count_trades_since`; при доступной истории счёта сигналы не подставляются. `ramp_stage`: непрозрачный `ramp.acct_count` как запасной вариант.
- `fees` (taker 0.05% + проскальзывание 0.05% на сторону) в `size_position`; в сообщении «риск с комиссией».
- `position_watch.py`: алерты по открытым позициям (нет стопа, плечо >10×, +1R, близко к ликвидации); `bingx_account`: allowlist + `/trade/openOrders` (GET), расширенный `parse_positions_detail`; в scanner — строка `position_watch:` без данных счёта.
- Тесты: tests/test_account_features.py (34); ожидания «риск $…» → «риск с комиссией $…».

## Алерт «Кандидат на повышение» для paper-моделей (11.12.2026)
- `promotion_alert.py` + вызов в `prepare`; настройки `promotion_alert`; тесты `tests/test_promotion_alert.py`.

## Временное отключение дневной защиты на 11.12.2026 (UTC)
- `protection.disabled_until` продлён с 2026-12-11T00:00:00Z до 2026-12-12T00:00:00Z (07:00 UTC+7 12.12): до этого момента стопы по дневному убытку (−2%/−3%/−6.7%) не действуют, затем защита включается автоматически. Лимиты риска, плеча, 4 сигнала/день и only-A не менялись.

## Рост депозита (11.12.2026)
- `public_signals`: `equity_tier`, `early_full_risk`, `limit_entry`, жёсткий потолок 3%, ступень в строке этапа; `size_position(_maker_entry_pct)`; учёт `trailing_runner` (статус `runner`, `r_trail`).
- `exit_sim`: `atr_series`, `trail_stop`, `simulate_trail`. `bingx_account`: `peak_from_income` (пик только в памяти). `position_watch`: `be_stop`, `pyramid_add/pyramid_hint`, `trail_hint`, публичные свечи.
- Настройки: `equity_tiers`, `early_full_risk`, `trailing_runner`, `limit_entry`, `position_watch.pyramid_hint/trail_hint`. Тесты: `tests/test_growth_upgrades.py`.

## RS_LONG_VS_BTC_DOWN_1H (11.12.2026)
- Новая paper-модель: `rs_long_vs_btc.py`, `rs_long_backtest.py`, настройки `rs_long`, `paper_only_models`, `paper_journal.HOLDS` (24 бара) и защита от дублей по символу, аннотации `rs_*` и `would_block_*` (`rs_tags`), хук в `scanner.py`. Закрепление символов раннеров в скане. Тесты: `tests/test_rs_long.py`.

## Новая схема риска live-сигналов (11.12.2026)
- `public_signals.risk_stage_choice`, настройки `risk_stages`; `bingx_account.snapshot` считает `net_pnl_since` (только в памяти); масштабированная дневная защита. Тесты: `tests/test_risk_stages.py`; старые тесты риска переведены на `risk_stages.enabled=false`.

## PUMP_FADE_SHORT_15M_1H → live, низкий приоритет (12.12.2026)
- `active_models` + PUMP_FADE, `paper_only_models` − PUMP_FADE, `low_priority_models` 1.0, `exempt_low_priority_models`; новая настройка `low_priority_max_leverage` = 5 (плечо низкоприоритетных моделей ≤ 5×). Тесты: `tests/test_pump_fade_live.py`; обновлены ожидания старых тестов.

## Таймаут workflow: 12 → 20 минут (12.12.2026)
Запуски #130–#132 обрывались («cancelled») ровно через ~12 мин 8 с после старта job — это лимит `timeout-minutes: 12` у job `scan`, а не отмена следующим запуском. Первый обрыв (#130) был ещё на df4d2a1, до перевода PUMP_FADE в live, так что изменение PUMP_FADE ни при чём. Основное время уходит на загрузку свечей с пейсингом 1.05 с на запрос (~10 мин на ~560 фреймов), плюс повторы BingX 100410 (68–97 с сна) и rs_long раз в час (~31 с) — в сумме скан стал занимать чуть больше 12 мин. Лимит поднят до 20 мин; список пар не менялся, `schedule:` не добавлялся, логика state из e5e6ad1 не тронута.
