# Audit checklist, December 2026

Every issue found in the full audit, with its resolution. "Test" names a test in
`tests/test_audit_regressions.py` unless another file is given. Status is one of
**Fixed**, **Improved** or **Open** (with the reason).

## Performance

| # | Issue | Resolution | Status |
|---|---|---|---|
| P1 | FX rate fetched from the network on every page render | Reused for 30 minutes across pages and processes; historical fixings kept for good | Fixed · `test_fx_rate_is_reused_instead_of_refetched` |
| P2 | Daily price history re-downloaded on every call at weekends and for young listings | Top-up only when a new completed session exists; back-fill asked once | Fixed · `test_history_is_not_downloaded_again_once_complete` |
| P3 | Quotes downloaded one after another (three slow calls each) | Downloaded concurrently, written from one thread | Fixed · `test_quotes_downloaded_in_parallel_and_stored` |
| P4 | Storing price bars took 124 s of a 177 s scan | One prepared bulk upsert | Fixed · `test_bars_with_bad_closes_are_dropped_and_upsert_is_idempotent` |
| P5 | No indexes for "latest quote / FX / fundamentals per ticker" | Five indexes added, created only if missing | Fixed |
| P6 | Theme CSS applied twice per render; market board refreshed at weekends | Applied once; 10-minute board age at weekends | Fixed |
| P7 | Benchmarks written row by row | Bulk upsert | Fixed |

## Financial accuracy

| # | Issue | Resolution | Status |
|---|---|---|---|
| F1 | Performance chart counted deposits as gains while the table did not | One holdings-based time-weighted return used everywhere | Fixed · `test_deposit_is_not_counted_as_a_gain` |
| F2 | Benchmarks in local currency compared with a portfolio in pounds | Converted at each day's FX rate; a fallback to one rate is labelled | Fixed · `test_benchmark_is_converted_at_each_days_rate` |
| F3 | Trade statistics added dollars to pounds | One currency, using the FX recorded on each trade; trades with no rate are excluded and counted | Fixed · `test_trade_statistics_do_not_add_dollars_to_pounds` |
| F4 | Realised P/L could silently use an FX rate of zero | Trade excluded and reported | Fixed · `test_realised_pl_never_uses_a_zero_fx_rate` |
| F5 | 1-day value at risk scaled by invested value and could be negative | Scaled by total value, floored at zero | Fixed · `test_risk_handles_one_ticker_in_two_accounts` |
| F6 | Correlation understated between markets that close at different times | Weekly returns (daily only when history is short) | Fixed |
| F7 | One ticker held in two accounts broke risk weights | Weights summed per ticker | Fixed · same test as F5 |
| F8 | UK tax figures stopped at 2024/25 | 2025/26 and 2026/27 added (dividend rates 10.75% / 35.75% from April 2026), verified on gov.uk | Fixed · `test_tax_rates_for_2026_27` |
| F9 | Discount rates used risk-free rates typed into the code | Latest official 10-year yield when under 45 days old, with its source shown | Fixed · `test_discount_rate_uses_the_observed_yield_when_recent` |
| F10 | Sample-mode quotes, bars, FX and snapshots could mix with real data | Kept apart by source and bar code; a sample valuation never replaces a real snapshot | Fixed · `test_sample_data_is_kept_apart_from_real_data` |
| F11 | Beta measured against a pound-converted index | Measured against the S&P 500 in its own currency | Fixed |
| F12 | Geography limit used the country a fund is listed in (a London-listed S&P 500 tracker counted as UK) | Funds looked through to what they hold | Fixed · `test_geography_limit_looks_through_funds_instead_of_using_the_listing` |
| F13 | Pound P/L of a dollar holding uses today's FX on both cost and value | Purchase-date FX is not recorded for holdings entered by hand, so this cannot be computed. Stated on the page | Open (needs purchase-date FX from statements) |

## Recommendations

| # | Issue | Resolution | Status |
|---|---|---|---|
| R1 | Long-term target fell back to the optimistic bull case when the price was above fair value (targets of +150%) | Target is fair value only; none when the price is at or above it | Fixed · `test_long_term_levels_are_internally_consistent_when_price_is_above_fair_value` |
| R2 | Review level could sit inside the entry range | Measured from the planned entry, always below the range; holders get their own level from today's price | Fixed · `test_review_level_is_always_below_the_entry_range` |
| R3 | Ideas rated REDUCE or SELL still showed entry, target and stop | No entry plan stored or shown | Fixed · `test_no_entry_plan_for_ideas_rated_reduce_or_sell` |
| R4 | BUY label possible when the price was above the model's own fair value | Label capped to HOLD, score unchanged, reason stated | Fixed · `test_buy_label_needs_a_price_at_or_below_fair_value` |
| R5 | Opportunity list did not say when the price was above the entry range | "Price vs entry" column | Fixed · `test_opportunity_table_says_when_price_is_above_the_entry_range` |

## Reliability and data quality

| # | Issue | Resolution | Status |
|---|---|---|---|
| D1 | No retries or backoff; a dead source cost a timeout per panel | Shared HTTP client with backoff and a per-host circuit breaker | Fixed · `test_http_client_retries_then_succeeds`, `test_circuit_breaker_rests_a_failing_host` |
| D2 | Implausible prices (zero, negative, NaN) could be stored | Rejected at the door | Fixed · `test_implausible_prices_are_rejected_not_stored` |
| D3 | No log file | Rotating `var/logs/invterm.log` with secrets masked | Fixed · `test_log_file_masks_every_configured_secret` |
| D4 | A test of database locking never held the lock (its writer crashed silently) | Test repaired; it now proves a second writer waits | Fixed · `tests/test_terminal.py` |
| D5 | Exchange holidays are not known | A holiday costs one harmless extra request | Open (no free reliable holiday calendar for every exchange) |

## Interface

| # | Issue | Resolution | Status |
|---|---|---|---|
| U1 | Two palettes (amber theme, blue charts) and per-page formats | One design system in `theme.py` | Fixed |
| U2 | Tables showed raw field names, no thousands separators, no gain/loss colour, "None" for missing text | `ui.auto_style` on every table | Fixed · `test_tables_get_separators_signs_and_dashes` |
| U3 | Text columns kept showing "None" on pandas 3 (new string type) | Both text types handled | Fixed · `test_tables_cope_with_repeated_row_labels_text_dtypes_and_short_lists` |
| U4 | Overview crashed when long-term and swing ideas were both present | Row labels made unique before styling | Fixed · `test_overview_renders_with_long_term_and_swing_ideas_together` |
| U5 | Overview lacked today's move, total return, biggest movers, catalysts and recent research | Added, with a data-freshness line | Fixed |
| U6 | Short tables padded with empty grid rows | Fixed heights are now maximums | Fixed |
| U7 | Settings showed field names such as "max risk per trade pct" | Proper labels with help text | Fixed |
| U8 | A missing number in a table shows as a grey "None" | Streamlit draws empty numeric cells this way and offers no setting for it | Open (framework limit) |

## Security and data safety

| # | Issue | Resolution | Status |
|---|---|---|---|
| S1 | Banners and a few labels put outside text into HTML unescaped | Escaped | Fixed · `test_banner_escapes_untrusted_text` |
| S2 | Uploaded file name used as given when saving to the inbox | Cleaned to a plain name; 25 MB upload limit | Fixed · `test_upload_names_cannot_leave_their_folder` |
| S3 | Error text could include a request's query string (which can carry a key) | Only host, path and status are reported | Fixed · `test_http_client_does_not_retry_a_refusal_and_never_leaks_the_query` |
| S4 | No automatic backup before a migration changed stored data | Copy to `var/backups/pre-migration` first; migration refuses to run without it | Fixed · `test_database_is_backed_up_before_a_migration_changes_data`, `test_migration_stops_if_the_backup_cannot_be_made` |
| S5 | Dependency vulnerabilities | `pip-audit` on 36 installed packages on 5 Dec 2026: none known | Checked |
| S6 | Trading automation | None exists and none was added. No code path places an order or contacts a broker | Checked |

## Second audit, 8 December 2026

Live run against real prices with the Revolut portfolio, all 33 pages opened in a browser, every scheduled job
and the main CLI commands run by hand. No page crashed and the full suite passed before and after.

| # | Issue | Resolution | Status |
|---|---|---|---|
| A1 | The "day in one minute" (My Portfolio and `invterm summary`) compared GOOGL's pre-market move today with the S&P 500 and Nasdaq from the previous session, and said "it moved with the market" from that | An index figure from an earlier session is labelled with its day ("S&P 500 -1.0% on Monday") and is never used to explain today's move | Fixed · `test_daily_summary.py::test_a_morning_summary_never_mixes_today_with_the_last_us_session` |
| A2 | `invterm summary` titled itself "Evening wrap" at 10:00 | "So far today" during the day; "Evening wrap" from 21:00, overnight and at weekends | Fixed · same test |
| A3 | Morning brief called this morning's move "Last session" | "So far today", with the holdings column renamed "Today"; the peers section says it shows each one's last full session | Fixed · `test_terminal.py::test_morning_brief` |
| A4 | The same headline from two sites listed twice in the brief | Listed once | Fixed · same test |
| A5 | Celebrity property sales passed the "market news only" filter | Filtered as noise | Fixed · `test_world_news.py::test_celebrity_property_sales_are_not_market_news` |
| A6 | Security window showed a pre-market price next to a "CLOSED · last close" badge | Shows "PRE-MARKET" / "AFTER HOURS" with the fetch time | Fixed |
| A7 | yfinance printed raw "HTTP Error 404 … No fundamentals data found for VWRP.L" in the terminal and job logs | Sent to the log file | Fixed |
| A8 | `invterm review` printed "score None HOLD (None)" for index funds | "(index fund: not scored)" | Fixed |
| A9 | Earnings beat table showed "-0.0%"; a deprecated Streamlit option; two f-strings that only parse on Python 3.12+; unused imports | Tidied | Fixed |

## Speed and security audit, 25 December 2026

Every page timed against a large made-up database with live Yahoo prices. Tests are in
`tests/test_audit_speed_security.py`.

| # | Issue | Resolution | Status |
|---|---|---|---|
| V1 | The Markets page waited for a full download of about 80 prices on every 30-second refresh | A board stored in the last half hour is drawn at once and the new prices are fetched behind it | Fixed · `test_live_page_draws_the_stored_board_at_once` |
| V2 | While an earnings calendar source was down, Markets and Calendar asked it again on every click | The failure is remembered for five minutes | Fixed · `test_a_source_that_is_down_is_not_asked_on_every_click` |
| V3 | Energy page fetched its prices one after another | Fetched side by side | Fixed |
| V4 | A Mac going to sleep stopped scheduled jobs half-way | `caffeinate` holds off idle sleep while a job runs (closing the lid still sleeps) | Improved · `test_job_keeps_the_mac_awake_only_while_it_runs` |
| V5 | Remembered answers were never cleared while the app stayed open | Oldest dropped past 800 | Fixed · `test_answer_cache_does_not_grow_for_ever` |
| W1 | Only names containing KEY were kept out of the scheduler's files | Every secret setting is left out | Fixed · `test_no_secret_setting_can_reach_a_launchd_file` |
| W2 | A picture in a headline or an advisor answer loads by itself, and its address could carry private figures out | Shown as a plain link | Fixed · `test_pictures_in_outside_text_become_links` |
| W3 | A news source could store a link that is not a web address | Only http and https links are stored | Fixed · `test_only_web_links_are_stored_from_feeds` |
| W4 | Advisor answers stopped half-way were not counted towards the monthly cap | Counted (the output is estimated) | Fixed · `test_an_answer_stopped_half_way_still_counts_towards_the_cap` |
| W5 | Data folder permissions were left to the system default; `.env` was locked down only after the keys were written | Both private to the user from the start | Fixed · `test_data_folder_and_env_file_are_private` |
