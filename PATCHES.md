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

## PUMP_FADE_SHORT_15M_1H исключена из паузы адаптивных весов (12.12.2026)
- Новый список `weighting.adaptive_pause_exempt_models` = ["PUMP_FADE_SHORT_15M_1H"]. Модели из списка не ставятся на паузу (риск 0) по скользящему PF, даже если были на паузе раньше; сохранённая пауза снимается сразу, без ожидания суточного пересчёта.
- Риск PUMP_FADE остаётся ≤ 1% (низкий приоритет), плечо ≤ 5×. Остальные модели (в т.ч. ROLLING_VWAP) паузятся как раньше. Тесты: `tests/test_pump_fade_pause_exempt.py`.

## ROLLING_VWAP_REV_SHORT_15M: вес низкого приоритета 1.0 → 0.5 (12.12.2026)
- `low_priority_models.ROLLING_VWAP_REV_SHORT_15M` = 0.5 → риск сигнала 0.5% (в т.ч. на этапах 1/2, при бонусе серии и в исключении «B-шорт в TRANSITION»); в Telegram — «вес 0.5% риска». Нижнего порога риска, который поднял бы 0.5%, нет. Остальные модели не менялись.
- Обновлены ожидания старых тестов; новые тесты: `tests/test_rolling_vwap_half_risk.py`.

## Защита дня не срабатывает от ручных сделок (13.12.2026)
- `protection.signal_only.enabled` = true. Дневная защита (×0.5 / стоп / дневной лимит) считает только реализованный PnL ЗАКРЫТЫХ сделок счёта, совпавших с отправленным сигналом из `sent`: тот же символ и сторона, позиция открыта в окне [отправка сигнала − 5 мин; отправка + окно]. Окно = `limit_entry.valid_bars` (2) × ТФ сигнала + 1 × ТФ, но не меньше 60 мин и не больше 12 ч (15m → 60 мин, 1h → 3 ч, 4h → 12 ч). Каждая сделка и сигнал — один раз. Нереализованный PnL и все прочие сделки счёта не учитываются.
- Если истории сделок счёта нет, используется собственный учёт сканера по отправленным сигналам (`realized_today`).
- Этап риска: чистый результат для перехода на этап 2 и понижение за просадку ≥15% считаются по тем же сделкам сигналов (без истории — по учёту сканера). Ступени эквити (выключены) — понижение за просадку тоже только по сигналам.
- Защита пересчитывается каждый запуск, поэтому уже включённая сегодня защита снимается на следующем запуске, если результат по сигналам выше порога.
- Сообщения защиты: «результат сделок по сигналам сканера за сутки UTC …». Предупреждения о плече не менялись. В state/логи суммы счёта не пишутся.
- Тесты: `tests/test_signal_only_protection.py`; ожидания старых тестов обновлены.
- Пауза (STOP, protect_stop) и дневной лимит убытка используют тот же `day_pct`, что и ×0.5, поэтому тоже считаются только по сделкам сигналов. Состояние не хранит активную паузу: tier/halted пересчитываются каждый запуск, отметки `PUBLIC_PROTECT_*` в notified только не дают повторить сообщение.

## RESEARCH_PAPERS: три бумажные модели исследовательского бота (13.12.2026)
- Новый `research_papers.py` + блок `research_papers` в `settings.json`/`DEFAULTS` (в `NESTED`), вызов в `scanner.py` после `rs_long` (в `probe_candidates` НЕ добавляется, Telegram не трогает). Модели: VWAP_RANGE_MR_SENS_1H_PAPER, MT_M1TREND_D1DIP_1D_PAPER, C9S2_RETAIL_VS_TREND_1H_PAPER. Свои файлы состояния: `research_paper_log.json`, `research_bars_1h.json`, `research_lsr_cache.json`, `research_paper_latest.json` (подхватываются существующим сохранением ветки `state`; workflow не менялся, `schedule:` не добавлялся).
- `live`-модели, grade, риск, защита, `paper_only_models`, `low_priority_models`, `VWAP_RANGE_REV_1H` — без изменений.
- Только публичные GET (BingX klines, Binance `/futures/data/globalLongShortAccountRatio`); ни ордеров, ни секретов, ни данных счёта.
- Отличия действующей VWAP_RANGE_REV_1H от спецификации vwap_range_mr_sens (модель не менялась): (1) полоса = VWAP12 ± 1 локальное σ (объёмно-взвешенное СКО типичной цены за те же 12 баров), а не 1 дневное σ (30д std 1h-доходностей ×√24) → входы намного чаще и ближе к VWAP (медиана расстояния до тейка ≈1.4%, а 1σ_дн у альтов обычно 3–6%), издержки съедают заметную долю R (≈0.09R за круг); (2) вселенная — все USDT-перпетуалы BingX с оборотом ≥ $300k (≈190 символов), а не 11 монет; (3) вход по open СЛЕДУЮЩЕГО бара (журнал, OBSERVED_NEXT_FUTURE_OPEN), а не по закрытию сигнального; (4) издержки журнала 0.05% комиссия + 0.05% проскальзывание на сторону (0.2% за круг) против 0.14% (A) в исследовании; (5) фильтр стопа 0.05–25% и аннотация stop_below_live_min (в спецификации нет); (6) исход журнала считается внутри свечи по high/low (при неоднозначности — стоп первым), а в исследовании выходы только по закрытиям; максимум 48 баров совпадает; (7) ER по |Δclose| (арифметически) вместо лог-доходностей — различие ничтожно; (8) веса VWAP — базовый объём BingX, в исследовании — котируемый объём Binance. Остальное совпадает: VWAP12 по (H+L+C)/3, ER72<0.1, обе стороны, TP = VWAP на входе, SL = 1.5× расстояния, максимум 48 ч.
- 14.12.2026: VWAP_RANGE_REV_1H → live, низкий приоритет, риск 0.5%, плечо ≤ 5× (как ROLLING_VWAP_REV_SHORT_15M).

## RESEARCH_PAPERS +2: c11s1_asia_vwap и c12s2_mkt_oi_flush (17.12.2026)
- В `research_papers.py` добавлены бумажные модели C11S1_ASIA_VWAP_1H_PAPER и C12S2_MKT_OI_FLUSH_1H_PAPER (блоки `c11s1_asia_vwap` / `c12s2_mkt_oi_flush` с `enabled` в `research_papers`). Журнал и сводка — те же `research_paper_log.json` / `research_paper_latest.json`; новый публичный кэш `research_oi_cache.json` (sumOpenInterest по 11 монетам). Telegram, live-модели, grade, риск, защита, majors-only и список пар не менялись; `schedule:` не добавлялся.
- Только публичный GET Binance `/futures/data/openInterestHist` (1h). При HTTP 451/403/429/418 — `oi_status=BLOCKED_HTTP_xxx`, пропуск `OI_HTTP_xxx` в `skips`, без входов и без повторных запросов в этом запуске.
- Тесты: `tests/test_research_papers_t24.py`.

## OVERSOLD_HL_BREAK_LONG_1H → live (19.12.2026)
- `active_models` + OVERSOLD_HL_BREAK_LONG_1H, `paper_only_models` − OVERSOLD_HL_BREAK_LONG_1H, `low_priority_models` 10.0, `exempt_low_priority_models` (`public_signals.py` DEFAULTS и `settings.json`). Риск 10%, плечо ≤ 15×.
- `block_btc_4h_regimes_long`, majors-only, список пар, новостные правила, пороги дневной защиты и риск других моделей не менялись; `schedule:` не добавлялся; ордеров нет.
- Тесты: новый `tests/test_oversold_hl_live.py`; обновлены ожидания в `test_new_longs.py`, `test_low_priority_ramp_exempt.py`, `test_public_extras.py`, `test_protection_report.py`.

## 4 live-изменения: CVD, VP_SUPPORT, OVERSOLD режим BTC, VWAP_RANGE_MR_SENS_LONG (21.12.2026)
- `CVD_DIVERGENCE_REV_1H` и `VP_SUPPORT_LONG_1H`: переведены из `paper_only_models` в `active_models`, `low_priority_models` (10.0), `risk_ramp.exempt_low_priority_models`; адаптивные веса и автопауза без исключений.
- `OVERSOLD_HL_BREAK_LONG_1H`: добавлен `allow_btc_4h_regimes_long_by_model` (`DOWNTREND`, `TRANSITION`) в `settings.json` и `public_signals.py`; `UNKNOWN` и остальные лонг-модели остаются под `block_btc_4h_regimes_long`.
- `VWAP_RANGE_MR_SENS_LONG_1H`: LONG-only live-кандидаты из `research_papers.live_vwap_long_candidates` (вызов в `scanner.py` после `http_retry.STATS`), регистрация в `paper_journal.py` (hold 48, `fixed_take`), `active_models` / `low_priority_models` 10.0 / `exempt_low_priority_models` / `time_exit.bars_by_model` 48. SHORT исключены; `VWAP_RANGE_MR_SENS_1H_PAPER` в research paper не тронута.
- `majors_only`, список пар, новостные правила, пороги дневной защиты, workflow (`schedule:`) не менялись; ордеров нет.
- Тесты: новый `tests/test_four_live_promotions.py`; обновлены ожидания в `test_cvd_flow.py`, `test_new_longs.py`, `test_oversold_hl_live.py`, `test_low_priority_ramp_exempt.py`, `test_public_extras.py`, `test_protection_report.py`.
- `MTF_LAB_WEEKLY_FLIP_SHORT_1H` и `ROLLING_VWAP_REV_SHORT_15M` возвращены в `paper_only_models` (убраны из `active_models`, `low_priority_models` и `exempt_low_priority_models`); всего live-моделей: 9.
- `live_take_rr: 1.5` в `settings.json` и `public_signals.py` (`live_take()`, учёт в `account_modes`): live-тейк ужимается до 1.5R, если исходный RR > 1.5 (ближние цели ≤ 1.5R и paper-модели без изменений); `partial_be` на +1R сохранён.

## ROLLING_VWAP_REV_SHORT_15M снова live (21.12.2026)
- Возвращена в `active_models`, `low_priority_models` (10.0) и `risk_ramp.exempt_low_priority_models`, убрана из `paper_only_models` (`settings.json`, `public_signals.py` DEFAULTS). Live-моделей: 10, paper-only: 8.
- `MTF_LAB_WEEKLY_FLIP_SHORT_1H` остаётся paper-only; `live_take_rr: 1.5` и изменения `d7efe16` без изменений. `majors_only`, пары, новости, защита, `schedule:` не тронуты; ордеров нет.
- Тесты: `test_four_live_promotions.py`, `test_rolling_vwap_half_risk.py`, `test_low_priority_ramp_exempt.py`, `test_public_extras.py`, `test_protection_report.py`.

## Риск 2% и плечо ≤ 10× (21.12.2026)

По решению владельца риск-менеджмент возвращён к 2% депозита на сделку и плечу не выше 10× (откат значений коммита a57208e «риск 10% / плечо 15×»):
- `risk_pct` = 2.0; `max_leverage` = 10; `low_priority_max_leverage` = 10; `leverages_shown` = [10].
- `low_priority_models`: все 8 low-priority live-моделей — потолок 2.0%.
- `risk_stages`: stage1/stage2 (база и грейд A), потолки этапов и `drawdown_fallback_risk_pct` — 2.0%.
- `b_short_transition`: `risk_cap_pct` 2.0, `max_leverage` 10.
- `streak_boost.max_risk_pct` = 2.0.
- `weighting`: priority/positive/nonpositive/default — 2.0%.
- `leverage.max_by_grade` A/B/C = 10, `steps` = [10, 8, 6, 5, 4, 3, 2, 1] (ступенчатый подбор плеча с учётом ликвидации не менялся).
- Без изменений: `deposit_usd` = 20 (запасной вариант, если реальный эквити не прочитан; `equity_sizing` включён), дневная защита (−2% снижение, −4% стоп, −6% пауза), `position_watch.max_leverage` = 10, `live_take_rr` = 1.5, состав 10 live / 8 paper-only моделей, majors-only, исключения ручных сделок.
- Тесты обновлены под 2% / 10×.

- 21.12.2026: точечное исключение из `only_a_signals` — `b_long_by_model` (`settings.json` + `DEFAULTS`/`NESTED` в `public_signals.py`): грейд B для `OVERSOLD_HL_BREAK_LONG_1H` (LONG) при BTC 4H `DOWNTREND`/`TRANSITION` идёт live с риском ≤ 2% и плечом ≤ 10×; UPTREND, грейд C, другие LONG-модели и `b_short_transition` без изменений. Риск 2%, плечо 10×, `live_take_rr` 1.5, `deposit_usd` 20, списки моделей, дневная защита и workflow не менялись. Тесты: `tests/test_b_long_by_model.py`.

- 21.12.2026: в бумажный контур `research_papers.py` (только paper, без Telegram и без влияния на боевые модели/риск/плечо) добавлены две модели цикла 14: `C14S1_WK_OPEN_MAGNET_1H_PAPER` (`c14s1_wk_open_magnet`, z=1.5, Пн–Ср после 06:00 UTC пн, TP=0.7×dist, SL=1.5×dist, H=24, 1h BingX) и `C14S2_TOP_ACCT_VS_POS_1H_PAPER` (`c14s2_top_acct_vs_pos`, dz=1.5, pz=1.5, sgn=+1, TP=SL=1.0σ_дн, H=48, дневной 30д z `ln(top_pos_LSR / top_acct_LSR)` с лагом D+1 08:00 UTC и ffill≤48h; источник — публичный архив `data.binance.vision`, кэш `research_whale_skew_cache.json`). Обновлены `public_signals.py`, `settings.json`, `scanner.py`, `README.md`; workflow `skan.yml` и боевые параметры не менялись. Тесты: `tests/test_research_papers_t31.py`.

## 22.12.2026 — дневной лимит количества сигналов отключён

- `max_signals_per_day: 0` в `settings.json` и `DEFAULTS` (`public_signals.py`). Хелпер `_signal_cap(s)`: `0` / `<=0` / `None` = лимит отключён — нет пропусков `MAX_SIGNALS_PER_DAY_*`, нет уведомления «🧱 Дневной лимит сигналов N из M», резерв `low_priority_max_per_day` не применяется. Положительное значение возвращает прежнее поведение.
- `signals_sent_today_utc` продолжает считаться.
- Без изменений: `only_a_signals`, `b_long_by_model`, `b_short_transition`, риск 2%, плечо ≤10×, `live_take_rr` 1.5, `deposit_usd` 20, дневная защита, антидубли/кулдауны, `majors_only`, исключение ручных сделок, списки моделей, workflow.
- Тесты: дефолт 0; при 0/None/−1 проходят 5+ сигналов; явный `max_signals_per_day: 4` по-прежнему режет и шлёт одно уведомление.
