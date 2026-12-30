# Changelog

All notable changes to this add-on. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/); versions follow
[SemVer](https://semver.org/).

## [0.2.1] - 2026-12-30

Fixes for wrong values and double bookings in the portfolio. Existing data
stays; an update asks once more about price jumps confirmed earlier.

### Fixed

- The bank sync lists a booking that was entered by hand as a possible
  duplicate, with the existing transaction, instead of proposing it again. (#88)
- A supplied price from before a stock split no longer values the new
  quantity: the position has no price until a new one is supplied. (#89)
- A security named once by ISIN and once by its WKN is one position. When a
  new one resembles a stored one in another way, for example by its symbol,
  nothing is booked and the AI is told to ask. (#90)
- Later bookings add details a stored security lacks, and a security that no
  service could resolve is looked up again. A reached lookup limit is named as
  such. (#91)
- Moving averages, RSI and the other indicators are computed from prices
  adjusted for splits; where a service has none, a warning says so. (#92)
- `history` without a start date covers one year of daily bars; `history` and
  `crypto_history` return at most 500 bars unless `limit` says more.
  `portfolio_list` gives sums, and the single purchases only with
  `include_lots`. (#93)
- Confirming a price jump no longer covers later jumps. (#94)
- `portfolio_add_transactions` tries a sale that lacks units again after the
  other bookings, so a statement with the newest booking first works. (#95)

### Added

- `portfolio_edit_instrument` corrects a stored security, and
  `portfolio_merge_instruments` joins two entries of the same one;
  `portfolio_list` names entries that are probably the same. (#90, #91)

## [0.2.0] - 2026-12-24

Read-only access to German bank accounts and depots over FinTS, as a beta: it
has been tested against an invented bank only, never with a real one, and the
legal review of its terms is open. This version contains everything listed
under the release candidates below.

### Changed

- Ticking CoinTracking in palaia's settings form shows both of its fields, the
  API key and the API secret. Needs a palaia version that accepts several keys
  for one service.

## [0.2.0-rc3] - 2026-12-24

The first version with bank access in palaia's catalog, marked there as beta:
no real bank has been read with it yet.

### Fixed

- Booked transactions stay recognized when a bank starts to name a subaccount
  number for an account it listed by IBAN only.

### Changed

- The test against an invented bank covers all four reads, a paged answer and
  an access the bank has locked.

## [0.2.0-rc2] - 2026-12-24

Findings of the bank access review, before the beta at several banks.

### Added

- The bank bridge follows palaia's network route: proxy address, credentials
  and exceptions reach the Java process, and nothing falls back to a direct
  connection.
- `bank_cancel` gives up a pending app approval. A read that meets a pending
  approval names the session to continue.
- Setting `bank_unlocked`: lifts the block of a rejected PIN for the named
  connection after the owner unlocked the access at the bank and kept the PIN.
- `bank_diagnostics` reports the bank's numeric return codes and the class
  name of an internal error.
- A missing TAN method is reported with the methods the bank offers.
- The market data services are a list to tick and reorder in palaia, each with
  its key; the settings are translated to German, Spanish, French and Italian,
  and the add-on says what it keeps on the server when it is removed.
- `coverage` and the README say which service fits which kind of asset and what
  no service covers.

### Fixed

- The bank bridge connects at all: 0.2.0-rc1 failed before every connection
  because a library value was left unset. A test now runs the whole bridge
  against an invented bank.
- Amounts, IBANs, account numbers and references stay unaltered when they
  contain the digits of the PIN or login; only free text is redacted.
- A bank reference used for a second, different depot transaction needs
  classification instead of being skipped.
- A new FinTS address or login no longer proposes booked transactions again,
  also when the bank names an account once by IBAN and once by number.
- A rejected PIN stays blocked for the login however the connection is written
  (address, equal `customer_id`).
- A booked transaction whose net amount or currency differs from the bank's
  needs classification.
- Quantity differences add up all entries of an ISIN in the portfolio.
- Accounts listed without an account number get distinct IDs.
- Waiting times of a bank above 120 seconds no longer end the approval.
- `bank_accounts` names a missing TAN method or medium when only the balance
  query fails; fund depots are not asked for a balance.
- A rejected PIN is reported as such even when the block cannot be stored.
- Checking the PIN block no longer stalls other tools.
- An end date of today is accepted right after midnight German time.
- More than 10,000 rows ask for a narrower date range.
- Return code 3010 is explained: often an empty period, but not certainly.
- Exceptions from the proxy apply to IP addresses with a port too.
- Shutdown closes all running bank reads and starts no new one; failed proposals are no longer
  recorded as `ok`; the bank is told the add-on's real version.
- Release builds fail when the image lacks the product registration.

## [0.2.0-rc1] - 2026-12-13

Release candidate for the beta of the bank access at several banks: the image
`ghcr.io/byte5ai/palaia-finance:0.2.0-rc1` carries the product registration.
Not in palaia's catalog; bank access stays unreleased until the beta, the
legal review of the terms and the owner's go for 0.2.0.

### Added

- Read-only FinTS accounts, cash transactions, depot holdings and transactions
  using a separate hbci4java 4.1.17 process, checksummed Maven jars, a JRE and
  a runtime stripped of outgoing payment segments and executable payment jobs.
- Multiple bank connections/PINs through palaia secret settings; app approval
  continuation, safe beta diagnostics and a separate bank tool group.
- Bank-sourced supplied prices and explicit reconciliation/booking proposals
  with stable external references; fetching never silently books a transaction.
- BuildKit-only product registration injection in the protected release
  environment, encoded package storage and secret override; source/PR builds
  contact no bank without their own registration.
- Bank setup/mapping documentation, bank-access terms for legal review, LGPL
  notices, real offline Java parser/read-only checks and both-architecture smoke.
  Bank access is not released: beta at several banks, legal review and owner
  approval remain prerequisites.

### Fixed

- Rejected bank PINs block further logins with the same PIN across tool
  calls and add-on restarts; only salted verifiers persist, and correcting
  `bank_pins` in palaia allows a different PIN to be tried.
- Failed optional balance queries preserve account listings and usable
  account IDs; depot accounts skip cash balances and affected accounts get
  null balances with account-scoped warnings.
- Verified FinTS authentication/status notes no longer mark successful
  reads incomplete; all other warning codes remain visible in results.
- Reads the bank delivers in several parts (3040 with a continuation point,
  fetched by hbci4java) no longer come back marked incomplete.
- Bank diagnostic counters stay attached to their own result when bank
  reads run concurrently and price resolution yields to another read.

- `indicators` names the currency and unit of a price-based indicator (SMA,
  EMA, MACD, Bollinger, ATR): those of the history it was computed from, so
  an SMA of a London listing says whether it is in pence (GBX) or pounds.
  RSI has no unit and leaves both empty.

## [0.1.0] - 2026-12-12

### Added

- Market data as read-only MCP tools: `coverage`, `search_instrument`,
  `quote`, `history`, `indicators`, `fx_convert`, `crypto_quote`,
  `crypto_history`, `crypto_portfolio`, with one answer shape (data,
  provider, warnings, metadata, error).
- Services: frankfurter (ECB rates), openfigi, kraken and coinmarketcap
  (keyless public API) without a key; eodhd and cointracking with the owner's
  key, coinmarketcap with a key for its API terms and higher limits. The setting
  `services` chooses them and their order.
- Service coingecko (opt-in, free Demo key optional): `crypto_quote` and daily
  `crypto_history`; every result carries "Powered by Coingecko" and is marked
  as not storable, keyless results also as not for scheduled polling.
- Indicators SMA, EMA, RSI, MACD, Bollinger bands and ATR, checked against
  reference values from an independent implementation of the textbook
  definitions (`tests/fixtures/indicators/make_reference.py`).
- Service massive (formerly Polygon.io) with the owner's key: US stocks and
  ETFs, search, previous close and daily history from the free Stocks Basic
  endpoints. Every result is marked as not storable: no Massive price, name,
  FIGI or symbol is written to the portfolio database.
- `history` states the basis of its bars (`as_traded` or `split_adjusted`);
  the portfolio values past days only with as-traded closes, so a later
  split does not halve a past value.
- Service alphavantage (Alpha Vantage, with the owner's key): stock and ETF
  search, end-of-day quotes and daily history; personal, non-commercial use,
  25 calls a day with a free key.
- Terms check per service in `docs/providers/`.
- Portfolio stored in the add-on's volume (`/data/portfolio.sqlite3`, schema
  with numbered migrations): portfolios, instruments resolved once,
  transactions (buy, sell, delivery in and out with or without cost,
  dividend, split, corporate action with a change of instrument),
  provisional transactions and their replacement, external references unique
  per portfolio, FIFO positions and closed lots, holdings history with
  valuation on past days, base currency conversion at ECB rates, supplied
  prices with staleness, the plausibility check with confirmation, a linked
  read-only CoinTracking portfolio with the double-count flag, and totals
  that name every position they cannot fully count.
- Portfolio tools: `portfolio_create`, `portfolio_edit`, `portfolio_delete`,
  `portfolio_link_cointracking`, `portfolio_add_transaction`,
  `portfolio_add_transactions` (many bookings in one call),
  `portfolio_edit_transaction`, `portfolio_delete_transaction`,
  `portfolio_corporate_action`, `portfolio_transactions`, `portfolio_list`,
  `portfolio_closed`, `portfolio_holdings_history`, `portfolio_confirm_price`,
  `price_supply`. Write tools report every change.
- Watchlists in the same database: any number, named; entries with an
  instrument resolved once, its symbol per active service, a note and an
  optional target and stop price with currency and unit. Tools
  `watchlist_create`, `watchlist_delete`, `watchlist_add`, `watchlist_edit`,
  `watchlist_remove` and `watchlist_list`, which optionally adds the current
  price, its plausibility and whether the target or stop is reached; a
  watchlist never stores a price.
- Settings `market_data_tools`, `portfolio_tools` and `watchlist_tools`
  switch the tool groups;
  `supplied_price_max_age`, `provisional_match_days` and `jump_thresholds`
  tune the portfolio.
- Container image for linux/amd64 and linux/arm64 under palaia's add-on
  posture, smoke test, and palaia's catalog entry with its check.
