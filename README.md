# palaia finance add-on

A [palaia](https://github.com/byte5ai/palaia) add-on for your AI's finances.
It brings market data (prices, history and indicators for stocks, ETFs,
currencies and crypto, from market data services you activate yourself) and
your portfolio and watchlists, kept in palaia, for every AI app connected to
palaia. The tools are made for your AI: they answer with complete structured
data, not with text for people. Read-only FinTS bank access
is included as a beta; the plan is in [docs/plan.md](docs/plan.md).

## Market data tools

These tools only read.

| Tool | What it returns |
|---|---|
| `coverage` | Which services are active, ready or missing a key, what each covers, their limits and notices |
| `search_instrument` | Stocks, ETFs and other securities by name, ISIN, WKN or ticker |
| `quote` | The latest price of a security (by ISIN, or symbol and exchange MIC) |
| `history` | Price bars of a security (1m, 5m, 1h, 1d, 1w, 1mo); `basis` says whether they are as traded or adjusted for later splits. Without a start date one year of daily bars; at most 500 bars unless `limit` says more |
| `indicators` | SMA, EMA, RSI, MACD, Bollinger bands or ATR, computed from the fetched history of a security or coin, on prices adjusted for splits where the service has them |
| `fx_convert` | An amount in another currency, at the ECB reference rate of a day |
| `crypto_quote` | The latest price of a coin |
| `crypto_history` | Price bars of a coin |
| `crypto_portfolio` | Your own CoinTracking portfolio: balances or gains per coin |

## Portfolio tools

| Tool | What it does |
|---|---|
| `portfolio_create`, `portfolio_edit`, `portfolio_delete` | Create a portfolio (name, bank or broker, base currency), change it, delete it by ID |
| `portfolio_link_cointracking` | Link your CoinTracking account as a read-only portfolio from its balances |
| `portfolio_add_transaction` | Book a buy, sell, delivery in or out, or dividend; provisional bookings, external references |
| `portfolio_add_transactions` | Book many transactions in one call, in any order, with one result per item (booked, replaced provisional, duplicate, failed) |
| `portfolio_edit_transaction`, `portfolio_delete_transaction` | Change or delete a transaction by ID |
| `portfolio_corporate_action` | Record a split, or a change of instrument (new ISIN, renaming, exchange) |
| `portfolio_transactions` | Transactions by portfolio, instrument, type, dates or provisional state |
| `portfolio_list` | Open positions with cost, price, value in the base currency, gain, share, flags, and totals; the single FIFO lots on request |
| `portfolio_closed` | Closed positions per closed lot: holding period, cost, proceeds, fees, result |
| `portfolio_holdings_history` | What was held when, at which cost; optionally valued on up to 12 past days |
| `portfolio_confirm_price` | Confirm a flagged price jump as real |
| `portfolio_edit_instrument` | Correct a stored security: ISIN, WKN, symbol, exchange, name, type |
| `portfolio_merge_instruments` | Join two entries of the same security |
| `price_supply` | Supply a price for an instrument no active service prices, for example from the bank |

How the portfolio works:

- Positions are computed from the transactions with FIFO per portfolio. A
  buy's cost includes its fees and taxes; a sale's result is the proceeds
  less its fees and the cost of the closed lots. Costs are converted into
  the base currency at the ECB rate of the booking day, values at the latest.
- An instrument is resolved once through the active services (OpenFIGI and
  the services' search) and stored, so every AI means the same security,
  when it is named by ISIN, WKN or the stored symbol and exchange. When a new
  one resembles a stored one, your AI is told to ask you. Details that were missing
  are added by later bookings, and a security no service could resolve is
  looked up again.
- The external reference of a booking (for example a confirmation ID) is
  unique per portfolio: booking it again books nothing and returns the
  existing transaction. A booking with an external reference replaces the
  matching provisional transaction.
- Every valuation price is checked against a reference value (previous
  close, last valuation price, last transaction price). A jump above the
  threshold is flagged and kept out of the totals until confirmed; a
  confirmation does not cover a further jump. A supplied price from before a
  split is not used; the position has no price until a new one comes. Totals
  that leave out or cannot fully count a position are marked incomplete and
  name it (no price, flagged jump, unknown cost, stale supplied price, coin
  counted twice with the CoinTracking link).
- Prices are fetched per call and not stored. Only the last valuation price
  per instrument is kept, and only from services that allow storing it.

The portfolio is stored in `/data/portfolio.sqlite3`, the add-on's volume.

## Watchlist tools

| Tool | What it does |
|---|---|
| `watchlist_create`, `watchlist_delete` | Create a named watchlist; delete one by ID (with its entries only when asked) |
| `watchlist_add` | Add an instrument with a note and an optional target and stop price |
| `watchlist_edit` | Rename a watchlist, or change an entry's note, target, stop or currency; ask the active services for missing symbols |
| `watchlist_remove` | Remove an entry by ID |
| `watchlist_list` | Watchlists with their entries; optionally the current price, its plausibility, and whether the target or stop is reached |

How the watchlists work:

- An instrument is resolved once and stored, as for the portfolio. Each
  entry carries its ISIN and the symbol each active service uses for it,
  asked once when the instrument first lands on a watchlist, so your AI can
  build any export itself.
- Target and stop price carry their currency and unit (GBX for pence) and
  are compared with the current price after conversion: the target is
  reached at or above it, the stop at or below it. A price the plausibility
  check flags reaches neither.
- Prices are fetched per call and never stored by a watchlist.

Every answer has the same shape: `data` (the result), `provider` (the
service that answered), `warnings` (each with a `code`, for example
`assumption`, `quota`, `not_covered`, `credentials_missing`, `row_dropped`),
`metadata` (time, delay, the services tried, the notices the service
requires) and `error` (set instead of `data` when nothing could answer).
Prices carry their currency and unit; London prices in pence say so.

## Bank tools (FinTS beta)

| Tool | What it does |
|---|---|
| `bank_accounts` | Accounts and available balances for a configured bank |
| `bank_transactions` | Cash bookings, by account and optional date range |
| `bank_depot_holdings` | Depot positions; supplies dated bank prices locally, never overwrites holdings |
| `bank_depot_transactions` | Depot bookings where offered, without booking into the portfolio |
| `bank_continue` | Resume the same read after approval in the bank's app |
| `bank_cancel` | Give up a pending approval, so that a new read can start |
| `bank_sync_proposals` | Quantity differences, explicit booking proposals with stable external references, and bookings that are probably in the portfolio already |
| `bank_diagnostics` | Beta report with versions, safe status, counts and FinTS return codes; no bank/person/account identifiers or secrets |

See [bank setup, approval and mapping limits](docs/banking.md) and the
[bank-access terms of use](BANK-ACCESS-TERMS.md). Credentials and PIN belong
only in palaia's secret settings; tools have no PIN/TAN argument. Bank texts
are untrusted third-party content. Source/PR builds need their own secret
`fints_product_id` and otherwise contact no bank.

Bank access is offered as a beta since 0.2.0. It has been tested against an invented bank only: a real bank may
answer differently, so compare the first results with your bank. The terms of
use are a draft without legal review.

## Services and settings

Settings besides the services: `market_data_tools`, `portfolio_tools` and
`watchlist_tools` and `bank_tools` switch each tool group on or off; `supplied_price_max_age` (trading days,
default 3), `provisional_match_days` (default 10) and `jump_thresholds`
(percent per instrument type, default `50, warrant 150, certificate 150`)
tune the portfolio.

The add-on asks the services in the order of the **Market data services**
setting and moves on when one cannot answer. Without any key the add-on
works with `frankfurter, openfigi, kraken, coinmarketcap`. These cover exchange
rates, finding a security by name, ISIN or WKN, and crypto, but **no stock or
ETF prices**: those need a service with a key.

| You want prices of | Use |
|---|---|
| Stocks and ETFs in Germany and Europe | `eodhd` (free for 20 calls a day, paid from 19.99 USD a month); `alphavantage` for a few quotes in Xetra, Frankfurt or London |
| Stocks and ETFs in the US | `massive` (US only), `eodhd` or `alphavantage` |
| Exchange rates | `frankfurter` |
| Crypto | `kraken`, `coinmarketcap`, `coingecko` |
| Options and futures on Eurex | no service covers them |
| German certificates, warrants and knock-outs | no service covers them; let your AI enter a price (`price_supply`) or read your bank's depot (`bank_depot_holdings`) |

Twelve Data is left out on purpose: its free plan is for testing only, and its
Grow and Pro plans forbid processing the data by a program
([details](docs/plan.md#stocks-etfs-indices)).

| Service | Key | Tools | Terms |
|---|---|---|---|
| `frankfurter` | none | `fx_convert` | [ECB reference rates](docs/providers/frankfurter.md) |
| `openfigi` | optional | `search_instrument` | [identifiers](docs/providers/openfigi.md) |
| `kraken` | none | `crypto_quote`, `crypto_history` | [personal use](docs/providers/kraken.md) |
| `eodhd` | EODHD API key | `search_instrument`, `quote`, `history` | [personal use](docs/providers/eodhd.md) |
| `massive` | Massive API key | `search_instrument`, `quote` (previous close), `history` (daily); US only | [personal use, conditions, no storage](docs/providers/massive.md) |
| `alphavantage` | Alpha Vantage API key | `search_instrument`, `quote` (end of day), `history` (daily) | [personal, non-commercial use](docs/providers/alphavantage.md) |
| `coinmarketcap` | optional | `crypto_quote` | [personal use](docs/providers/coinmarketcap.md) |
| `coingecko` | optional (free Demo key) | `crypto_quote`, `crypto_history` | [attribution, no storage](docs/providers/coingecko.md) |
| `cointracking` | CoinTracking API key and secret | `crypto_portfolio` | [your own data](docs/providers/cointracking.md) |

`coingecko` is not active by default: add it to the setting if you want it.
Without a key it uses CoinGecko's keyless API, which is only for occasional
requests, not for scheduled polling; a free Demo key lifts that.

To use a keyed service, tick it in the setting (older palaia versions: add its
name) and enter its key; the
keys are stored in palaia's secret store. Each service's plan limits are
shown next to its key in palaia's install form, for example EODHD's free plan
of 20 calls a day. `coverage` tells your AI what is missing and which service
fits which kind of asset.

## How it runs

palaia's add-on supervisor runs the image `ghcr.io/byte5ai/palaia-finance`
with a read-only root filesystem as uid 1000, a named volume at `/data`, a
tmpfs at `/tmp`, at most 1 GiB of memory and 512 processes, and internet
access. The MCP server answers on port 8940 at `/mcp` (streamable HTTP),
health on `/healthz`. palaia's catalog entry for the add-on is
[catalog-entry.json](catalog-entry.json). Request URLs are never logged,
since some services take the key as a URL parameter.

## Development

See [CONTRIBUTING.md](CONTRIBUTING.md).

## License

MIT
