# Plan: the palaia finance add-on

Status, 2026-12-24: deliveries 1 (market data) and 2 (portfolio, supplied
prices, watchlists) of section 10 are built and released in 0.1.0; delivery 3
(bank access, section 8) is released as a beta in 0.2.0
(owner's decision, 2026-12-24: no tests at real banks are possible beforehand);
the legal review is open. Not legal advice. **[checked]** means the
provider's terms or documentation were read on the date given, between
2026-12-09 and 2026-12-11; **[unchecked]** means not yet verified against the
source.

## 1. Goal

The owner's AI apps get one finance add-on in palaia with three parts. The
tools are used exclusively by an AI: palaia is an MCP tool hub, and the
add-on is no finance application for people. Everything a person would do in
such an application (reading a file, building an export, showing a table) is
the AI's job with the structured results of the tools.

- **Market data:** prices, price history and indicators for any security or
  crypto asset, not only the owner's holdings, so an agent can research and
  recommend.
- **Portfolio and watchlists:** stored in palaia. Every connected AI app
  (Claude, ChatGPT, …) sees and maintains the same data.
- **Bank access:** read-only access to German bank accounts and securities
  depots over FinTS (issue #35).

The add-on is open source (MIT) and published by byte5. It must not contain
any of the usual traps that lead to a cease-and-desist letter.

## 2. Principles

- For prices, the add-on only provides interfaces to services that legally
  offer data for retrieval, free or paid. byte5 delivers no market data, holds
  no key of its own and runs no central cache.
- The owner activates the services they want. For services with an account,
  they enter their own credentials. Data is fetched directly from the owner's
  host, under the owner's contract with the provider.
- The add-on builds no price history on the host. Histories come from the
  provider on demand. At most a short cache is kept, where the provider allows
  it.
- The add-on stores only the owner's own data: portfolio, transactions,
  watchlists, supplied prices, the last valuation price per position, bank
  data fetched over FinTS, settings.
- No adapter scrapes web pages or uses unofficial endpoints.
- Bank access is read-only by construction (section 8).

## 3. Admission rules for market data services

a) An official interface whose terms allow the customer to fetch data
   automatically.
b) The terms are checked, especially for clauses on AI and machine use,
   redistribution, storage and required notices. Result and date go into the
   add-on's documentation.
c) The adapter respects rate limits and passes required notices on in every
   result (for example "Powered by CoinGecko", the ECB as source, the delay).
d) The description of each service's setting states the plan's limits, for example "Personal use:
   only for you, not for business purposes, do not share the key", and an
   estimate of what the quota covers. Example: EODHD's free access (20 calls
   a day) is not enough for a portfolio of a few dozen positions with
   history.
e) Providers are named factually only: no logos, no suggestion of a
   partnership.
f) If a provider changes its terms so that the use is no longer allowed, its
   adapter is removed in the next release.
g) Where the terms leave a point open, the restrictive reading applies: no
   adapter, or no storage beyond a short cache. Providers are not asked for
   clarification.

## 4. Services: first selection

### Stocks, ETFs, indices

- **EODHD** (key; free 20 calls/day, paid from 19.99 $/month) [checked]
  Personal use covers software "that runs for you alone … automated
  calculations", as long as data and results are not provided to anyone else.
  The key belongs to one person; business use is not covered. Xetra,
  Frankfurt, Stuttgart, more than 30 years of daily history, own MCP server.
  No derivatives.
- **Twelve Data** (key) [checked 2026-12-11, terms of 2026-11-28 and pricing
  page] Not allowed for this use: the free Basic plan only "for testing,
  evaluation, or development purposes … cannot be displayed to users … or used
  in production systems"; Grow and Pro are view-only, data "cannot be
  programmatically processed, stored, transformed". Only Ultra (from 329 USD a
  month) allows processing. No adapter.
- **Alpha Vantage** (key) [checked 2026-12-11, undated terms] Xetra included,
  free 25 calls/day. Allowed: "personal, non-commercial use"; no AI, storage or
  notice clause. Economic indicators additionally fall under the FRED terms.
  Adapter `alphavantage`: search, end-of-day quote and daily history (latest
  100 days with a free key); no economic indicators.
- **Massive (formerly Polygon)** (key) [checked 2026-12-11, terms for
  individuals of 2026-11-24] US markets only. Allowed with conditions: own
  personal, non-commercial purposes; a tool "that processes Information only on
  your behalf … is not anyone else", but it "may not use the Information for
  its own purposes"; no training of AI models; storing allowed, delete within
  30 days after the licence ends, which the add-on cannot see, so it stores
  nothing from Massive (3g); keep trademarks in the data. Adapter
  `massive`: search, previous close and daily history from the free Stocks
  Basic endpoints (docs/providers/massive.md).
- **Financial Modeling Prep** (key) [checked 2026-12-11, terms of 2026-11-17
  with AI Use Policy] Allowed with conditions: expressly allows "providing FMP
  Data to a personal artificial intelligence assistant … solely for your own
  individual use", but only if the AI provider may not train on the inputs or
  outputs, or that use is turned off; no training or evaluating of models; no
  repository that works as "a standalone copy, archive, database", so no long
  price history. Open: §4(a) forbids relaying data "through any third-party AI
  platform" with one's key; a self-hosted add-on under the user's own key is
  probably covered by §2, not stated expressly. No adapter (restrictive
  reading, rule g).
- **Finnhub** (key) [checked 2026-12-11, undated terms] Personal use allowed;
  no redistribution or sharing "with anyone or any 3rd party without written
  approval", no AI clause. Unclear whether passing data to a hosted AI model
  counts as sharing; no adapter; no confirmation is
  requested (decided 2026-12-11). Data
  must be deleted when the subscription ends.
- **Marketstack** (key) [checked 2026-12-11, APILayer agreement] The free plan
  is very likely "Freeware … solely for Customer's own testing and evaluation
  purposes"; not suitable for ongoing use. No adapter for now.

### German leveraged products and current prices of German exchanges

Legal basis for all exchanges (checked 2026-12-11): MiFIR Art. 13(2)
requires trade data "free of charge 15 minutes after publication in a format
that is machine-readable and usable for all users, including retail
investors". Delegated Regulation (EU) 2025/1156 (applies since 2026-08-23)
requires access "without requiring any type of registration" (Art. 23) and
files that "allow clients to automate data extraction" (Art. 25(b)); ESMA
guideline 18 (ESMA70-156-4305): "It should be possible for a user to
automatize the data extraction." Valuing one's own portfolio is internal use
that should not be charged (guideline 19).

- **Deutsche Börse, delayed MiFIR data** (no key) [checked 2026-12-11] Xetra,
  Börse Frankfurt, Frankfurt certificates (post-trade only, so last trades and
  no bid/ask), Tradegate, Eurex. 15 minutes delayed, file list through a JSON
  interface, JSON.gz, about 24 h available, no history. Allowed with
  conditions: the delayed-data terms grant a free right of use "if the Delayed
  Data User does not commercialize the Delayed Data" (passing it on for a fee
  or selling services on it); nothing forbids automated access or storing.
  Market Data Policy §10 (AI) addresses licensed customers and fees for
  real-time data; §11 refers delayed data to the separate terms, which have no
  AI clause, so §10 does not apply (not confirmed by Deutsche Börse). Only
  whole-market files exist (Frankfurt certificates ≈ 655 MB gz a day); whether
  a single price can be extracted economically is open.
- **Börse Stuttgart, delayed MiFIR data** (no key) [checked 2026-12-11] XSTU,
  XSTF (Euwax derivatives), XSTP, XCTS. Minute files, about 3 days available,
  links only on an HTML page; the leverage-product file is pre-trade, so bid
  and ask are likely (fields not verified). Unclear: the download notice allows
  use without passing the data on to "other persons or third parties", but the
  website terms of 2017-02-20 forbid accessing prices "automatically without
  the interaction of a natural person", which contradicts Art. 25(b) of the
  regulation above. No adapter: no confirmation is requested (decided
  2026-12-11).
- **gettex delayed data** (no key) [checked 2026-12-11] MUND (leverage
  products) and MUNC, CSV every 15 minutes. Allowed for a natural person
  "exclusively for his/her private purposes", no disclosure "to third
  parties"; nothing on automated access or storage. Open: whether passing
  prices to a hosted AI model counts as disclosure to a third party; with a
  local model it does not. No adapter; no confirmation is
  requested (decided 2026-12-11).
- **Interactive Brokers** (account) [checked 2026-12-24, IBKR's public pages;
  not tried with an account] IBKR runs an official remote MCP server,
  `https://api.ibkr.com/v1/api/mcp-public`, for any MCP client. The owner signs
  in at IBKR through OAuth; the server's metadata names the scopes `mcp.read`,
  `mcp.write`, `mcp.orders.stage` and `mcp.orders.submit`. IBKR describes
  account data, quotes and research on stocks, options and ETFs, and order
  instructions the owner reviews and submits; trading without review is a
  separate opt-in in its own account partition. Whether it answers for Eurex
  futures and for certificates in Stuttgart is not stated.
  - Market data per month for non-professionals: Eurex Core L1 fee waived,
    Frankfurt/Xetra L1 16.25 EUR, Stuttgart including Euwax L1 6.50 EUR.
    Without a subscription these exchanges are 15 minutes delayed.
  - An individual account needs at least 500 USD in equity to subscribe and to
    keep a subscription. After 60 days without a login to TWS, subscriptions
    expire at the end of the month unless the owner extends them.
  - The TWS API returns history only with a live Level 1 subscription; delayed
    data (`reqMarketDataType(3)`) applies to quotes only. It has no history for
    expired options, warrants and structured products, and no end-of-day data
    for options, warrants and structured products.
  - Decision: no IB Gateway or TWS in this add-on's container. The owner
    connects IBKR's remote MCP server in palaia, which can sign in to such
    servers since byte5ai/palaia#752. That connection is not tested yet;
    grant only `mcp.read` where the sign-in offers the choice.
- **TradingView, official MCP server** (subscription) [checked 2026-12-11]
  daily limit per plan. Two German leveraged products tested were not found.
  Allows an AI client "that you personally use" to process data "solely to
  answer your own requests", with the AI provider's training opt-out turned on;
  forbids caching or storing to build a database or archive. palaia would only
  connect to it; no prices are stored.
- Until a service covers leveraged products: supplied prices (6.4), for
  example from the bank's depot holdings (section 8).

### Crypto

- **CoinGecko** (no key or demo key) [checked 2026-12-11, API terms of
  2025-09-05] required notice "Powered by CoinGecko" (at least font size 10),
  about 5 calls/minute, coarse candles. No AI clause. Caching "not encouraged";
  if cached, refresh "at least every 24 hours", so no permanent price history.
  The keyless API is meant for testing and not for "scheduled polling"; the
  adapter uses it only on request. Adapter `coingecko` (crypto_quote,
  daily crypto_history; opt-in, not among the default services; details in
  docs/providers/coingecko.md).
- **CoinMarketCap** (key optional; Basic plan free) [checked] The personal terms allow
  viewing, downloading and caching for one's own use. No redistribution, no
  sharing of the key, no commercial use, storage only as a cache. No AI clause
  found. The public API without a key is [checked]: it falls under the
  website's Terms of Use, so personal non-commercial use without storing the
  data (details in docs/providers/coinmarketcap.md). The adapter uses it
  when no key is set; such prices are marked as not storable.
- **Kraken, public market data** (no key) [checked] Permission is required only
  for "non-personal commercial use" of the public data (notice in the legacy
  API docs); personal use is free. Only pairs traded on Kraken.
- **CoinTracking** (key, PRO plan or higher) [checked] returns the owner's own
  portfolio (trades, balances, history of their own coins, gains), not general
  market prices. 20 calls/hour (UNLIMITED 60); above that the account is
  blocked.

### Helper services

- **Frankfurter API with ECB reference rates** (no key) [checked] MIT; name the
  ECB as source and state that conversions are calculated.
- **OpenFIGI** (no key, 25 calls/minute) [checked] maps ISIN, WKN and tickers
  to each other. Identifiers are public domain, metadata MIT. Do not suggest a
  connection to Bloomberg.

## 5. Excluded

Yahoo/yfinance (terms forbid automated retrieval; a cease-and-desist against
the distributed open-source tool Stockdex was reported in November 2026,
unverified), onvista (terms of 30.09.2025 and AGB §3.3 forbid any automated
retrieval), finanzen.net, the Börse Frankfurt website, the ING price endpoint,
Portfolio Performance's built-in price service, Stooq, wealthAPI/finAPI
(business customers only), and any scraping of web pages, including through
Firecrawl or Playwright.

## 6. Portfolio, watchlists, supplied prices

### 6.1 Purpose and portfolios

- One source for the owner's holdings and watchlists. Every AI app connected
  to palaia reads and maintains the same data through the add-on. An existing
  import of trade confirmations outside palaia books into it through the write
  tools, so there is only one portfolio truth.
- Portfolios: any number per owner (for example "Depot", "Crypto"), each
  with a name, bank or broker (free text) and base currency.
- Linked portfolio from CoinTracking: the owner can link their CoinTracking
  account as a read-only portfolio. Its positions come from CoinTracking's
  balances, not from transactions, and cannot be edited in palaia. The owner
  keeps crypto holdings either in CoinTracking or as transactions in a palaia
  portfolio, not both: if the same coin appears in the linked portfolio and in
  a transaction-based one, both positions are flagged as possibly counted
  twice and the overall total is marked incomplete. `crypto_portfolio` stays
  the market data tool that returns CoinTracking's own view (gains, history).

### 6.2 Transactions

- The add-on stores transactions, not finished positions. Positions are
  computed from them.
- Fields: instrument (ISIN/WKN/ticker or coin), type, date, quantity, price,
  currency, fees, taxes, note, an optional external reference (for example a
  confirmation ID) and an optional "provisional" flag.
- A delivery in may have no price, for holdings whose cost is unknown (for
  example delivered years ago without a confirmation). The lots it opens have
  an unknown cost; the position's cost and gain/loss are returned as "unknown",
  and totals that include them are marked incomplete (section 7). Adding the
  cost later is an edit of that transaction.
- Provisional transactions: known from a conversation, confirmation still
  outstanding. They count in the holdings and are visibly marked. A booking
  with an external reference replaces a provisional transaction instead of
  adding a second one:
  - explicitly, when the booking names the provisional transaction's ID;
  - otherwise automatically, when exactly one provisional transaction in the
    same portfolio has the same instrument, type and quantity within 10 days of
    the booking date (default, adjustable).
  The result always reports the replacement. With several or no candidates
  the booking is added and the result lists the provisional transactions that
  are still open.
- The external reference is unique per portfolio. A second booking with the
  same reference is refused and returns the existing transaction, so a second
  import run books nothing twice.
- Types: buy, sell, delivery in, delivery out, dividend/distribution,
  split/reverse split, corporate action with a change of instrument.
- Corporate action with a change of instrument (reverse split with a new ISIN,
  renaming, exchange): links old and new instrument with date and ratio (for
  example 10 old → 1 new). Open FIFO lots move to the new instrument with
  converted quantity and unchanged total cost. History stays connected through
  the link; queries on the new instrument include the time before.

### 6.3 Positions and valuation

- Method: FIFO per portfolio, fixed and documented, as German banks settle. A
  buy opens a lot; a sell closes the oldest lots first.
- Open position: quantity, open lots, cost (sum of open lots, also per unit),
  current price and value, gain/loss absolute and in percent, share of the
  portfolio, source and time of the price, flags from section 7.
- Closed positions stay queryable: holding period, quantity, cost, proceeds,
  fees, realised result. Partly closed positions too, per closed lot.
- Holdings history: which instrument was held when, in which quantity and at
  which cost, computed from the transactions. Prices for a valuation over time
  are fetched from the service on demand and not stored.

### 6.4 Supplied prices (instruments without a responsible service)

- An agent or the add-on's bank part can supply a price, for example the
  price per depot position from the bank's holdings (section 8).
- Required fields: instrument, price, currency (unit as in section 7), source
  (free text), timestamp of the price.
- Results mark such a price as "supplied, not from a price service", with
  source and age. A supplied price older than an adjustable age (default 3 trading
  days) is flagged as stale; totals that include it are marked incomplete.
- Precedence: a price from an active service always wins. A supplied price
  counts only while no service has one.
- The add-on never fetches supplied prices itself. The documentation
  recommends no way that scrapes web pages.

### 6.5 Watchlists

- Any number, named. Each entry: instrument, note, optional target or stop
  price.
- Each entry carries the symbols of the active services and the ISIN, so the
  AI can build any export itself; the add-on has no export tool.
- Price alerts through palaia's notifications: later stage.

### 6.6 Common

- Instruments are resolved once (ISIN/WKN/ticker/name via OpenFIGI and the
  services' search) and stored with the entry, so every agent means the same
  security.
- No CSV import or export: the AI reads files itself and books them with
  `portfolio_add_transactions` (several transactions in one call, each
  checked like a single booking; duplicates by external reference are refused
  per item), and builds exports from the tools' results.
- Storage: in the add-on's data area on the palaia host, separated per owner,
  included in palaia's backup. No data leaves the host except price requests
  for the stored instruments and the FinTS requests to the owner's banks.
- Use: only through the tools. palaia is an MCP hub; its web interface is
  for administration, so the add-on has no view of its own there.
  A visual view, if wanted, is built by the owner's AI client from the tool
  results (for example as an artifact); that is outside palaia's and the
  add-on's scope. The tools therefore return complete structured data, not
  pre-formatted text.

## 7. Units and plausibility

- quote, history and supplied prices carry the currency unit unambiguously:
  ISO currency plus a marker for minor units (GBX = pence, ZAC = South African
  cents, ILA = agorot). Each adapter normalises its service's notation (9.2,
  step 3). A London listing that a service reports as "GBP" but delivers in
  pence is recognised as GBX by a rule per service and exchange, and that rule
  is tested per adapter.
- The portfolio converts all values into its base currency (ECB reference
  rates) and returns price, unit and exchange rate per position.
- Plausibility: every valuation is checked against a reference value of the
  same instrument, in this order:
  1. the previous close from the same service, when the service delivers it;
  2. otherwise the stored last valuation price;
  3. for the first valuation of an instrument, the price of its most recent
     transaction, when there is one;
  4. otherwise there is no check, and the position is marked "not checked".
  A jump above a threshold (default for example ±50 %, adjustable per
  instrument type, higher for leveraged products) is flagged and kept out of
  totals. Recorded corporate actions (6.2) reset the reference value.
- Confirming a jump: a real jump can be confirmed with a reason
  (`portfolio_confirm_price`). The position then counts in totals again. The
  confirmation applies only to that reference value and expires with the next
  one, so a later jump is checked again.
- Totals (portfolio value, gain/loss) that include a flagged position or a
  position without a price are themselves marked incomplete and name the
  affected positions.

### 7.1 Decisions taken while building the portfolio core (delivery 2)

Points sections 6 and 7 leave open, decided within them, the restrictive
reading where there was a choice:

- **Storage:** one SQLite file `portfolio.sqlite3` in `/data`; the schema
  version is kept in the file and raised only by appended, numbered
  migrations.
- **Tools beyond 9.4:** `portfolio_create`, `portfolio_edit` and
  `portfolio_delete` (refuses a portfolio with transactions unless
  `delete_transactions` is set; deleting the linked CoinTracking portfolio
  unlinks it). `portfolio_add_transactions` answers per item with booked,
  replaced_provisional, duplicate (with the existing transaction) or failed
  (with the reason), at most 500 items per call. Items are booked by date, on
  one day buys and deliveries in first; the results keep the given order.
  A provisional item whose final booking follows it in the list but has the
  earlier date is superseded: only the final one is booked.
- **Instruments:** an ISIN or a coin identifies an instrument; without an
  ISIN, symbol and exchange do. Quotes go by ISIN, so every service picks its
  own listing; an instrument named only by WKN takes the listing of the
  service that resolved it. A WKN no active service resolves is refused.
  Since 0.2.1 only the same ISIN or WKN (a German ISIN contains the WKN), or
  exactly the stored symbol and exchange, names a stored security by itself.
  Any resemblance of a new one (the same FIGI, listing, symbol without
  exchange or name in the search result) books nothing and asks;
  `instrument_id` with the same identifiers answers that it is the stored one
  and keeps them, `separate_instrument` that it is another one. A symbol kept
  through a corporate action is asked about too, because it names the old and
  the new security. Two different ISINs or WKNs are always two securities. A
  search result on another exchange than the one named is not used. Later bookings
  add missing details; a symbol without exchange is added only to a US ISIN,
  because services take it for a US symbol. A security no service resolved is
  looked up again, after a minute when a limit or an outage was the reason,
  else after a day; not one known by a symbol alone, which can name several
  companies. `portfolio_edit_instrument` corrects a stored security; a new
  ISIN or WKN drops the other identifiers that are not named again, and with
  another security its name, listing and supplied price.
  `portfolio_merge_instruments` joins two entries of one, counts a split
  recorded for both once, and refuses when the quantity held would change or
  one watchlist has different target or stop prices for the two.
- **Cost and result:** a buy's or priced delivery's cost includes its fees
  and taxes; a sale's result is the proceeds less the sale's fees, shared by
  quantity across the closed lots, less their cost. Taxes on a sale are
  shown, not deducted (tax figures stay out, section 11). A delivery out
  closes lots without proceeds or result. A sell beyond the holdings is
  refused, also when an edit or deletion would cause it.
- **Currencies:** cost is converted at the ECB rate of the day the lot was
  opened, proceeds at the rate of the sale day, current values at the latest
  rate. The overall total of portfolios with different base currencies is
  given in a requested currency, else EUR, at the latest rate.
- **Provisional transactions:** a replacement turns the provisional
  transaction into the booking (its ID stays). The automatic replacement
  needs an external reference and a non-provisional booking; the window
  counts both ends. Naming the ID replaces with or without a reference. A
  second booking with a known external reference is not an error: it books
  nothing and returns the existing transaction with a warning.
- **Supplied prices:** one per instrument, the newest; an older one is
  refused. Trading days are Monday to Friday; exchange holidays are not
  known and count. A supplied price is stale when more than the set number
  of trading days lie between its day and today. One from before a split that
  is recorded in any portfolio is not used: the security has no price until a
  new one is supplied. The same holds for one from the split's own day that
  was supplied before the split was recorded. It is not converted, because
  portfolios can record a split differently. The price's day is the German one.
- **Plausibility:** default threshold 50 %, warrants and certificates
  150 %. A reference counts only in the price's currency (minor units
  converted). Only security quotes carry a previous close. The last
  valuation price is stored only when the valuation counts (not flagged, or
  confirmed) and its service allows storing; CoinTracking's prices in the
  linked portfolio are not stored either. A corporate action resets
  everything stored before it was recorded or before its date, and every
  transaction booked before it. A confirmation is bound to a hash of the
  reference value it confirmed; a new confirmation replaces the old one. It
  keeps the confirmed price as a multiple of the reference value with four
  significant digits (never the price, which some services forbid storing) and
  covers prices within the threshold around it; a fall back to the reference
  value beyond that is flagged too.
- **Answer sizes:** `history` covers one year of daily bars unless a start is
  named (five years weekly, 20 monthly, days for intraday), `history` and
  `crypto_history` return at most `limit` bars (500), and `portfolio_list`
  lists single lots only with `include_lots`. Each limit is named in a warning
  when it cut something.
- **Indicators:** computed from split-adjusted prices, or from the adjusted
  closes (splits and distributions) with open, high and low scaled alike;
  from prices as traded only when a service has nothing else, with a warning.
- **Linked CoinTracking portfolio:** positions from `getBalance`, valued at
  CoinTracking's own price; cost is not taken over, so its gain total is
  marked incomplete. The double-count flag also applies when only one
  portfolio of transactions is listed.
- **Valuation over time:** at most 12 days per call, one history request per
  instrument.
- **Tool groups:** boolean settings `market_data_tools` and
  `portfolio_tools`; the later groups get their own.
- **Watchlists (6.5):** tools beyond 9.4: `watchlist_create` and
  `watchlist_delete` (refuses a watchlist with entries unless
  `delete_entries` is set). `watchlist_edit` renames a watchlist by its ID
  or changes an entry by its ID, never both in one call; `watchlist_add` adds
  an entry, `watchlist_remove` deletes one by its ID. An instrument is on a
  watchlist at most once; adding it again adds nothing and returns the
  entry. Target and stop price share one currency (minor units as in
  section 7), required when either is set. `watchlist_list` asks for prices
  only when told to; the target counts as reached at or above it, the stop
  at or below it, compared in the price's currency at the latest rate; a
  price the plausibility check flags reaches neither, and a watchlist never
  stores a price, not even the last valuation price. A security's symbol
  per active service is asked once, when the instrument first lands on a
  watchlist (the resolving service's symbol is kept on resolution for every
  instrument), and stored unless the service forbids storing; a service
  activated later is named as missing until `watchlist_edit` with
  `resolve_symbols` asks it. A coin is asked for by its symbol at every
  service. Setting `watchlist_tools`; watchlists use the portfolio's
  database and stay available with `portfolio_tools` switched off.

## 8. Bank access over FinTS

The research behind this section is in issue #35 (web research, not tested
live).

- **Scope:** balances, account transactions, depot holdings and, where the
  bank offers them, depot transactions (buys, sells, income). Protocol FinTS
  3.0 with PIN/TAN.
- **Read-only by construction:** the add-on contains no payment segments at
  all, not merely hidden ones.
- **Bank PIN** (decided 2026-12-11): a `secret` setting in palaia's secret
  store, like every API key; the add-on keeps no store of its own. palaia
  encrypts that store, but its key sits in the same palaia home, so it
  protects a lost backup, not a compromised server; no tool ever returns a
  stored value. The PIN never appears in logs, tool results or error
  messages (tested). There is no way to pass the PIN with a tool call: the
  tools are used by an AI, so a PIN given there would pass through the AI
  provider. Without a stored PIN the bank tools say that the setting is
  missing. A short, factual note in the setting's help text and in the result
  of the first bank tool call, as other personal banking tools give it: the PIN is stored on the owner's server so that fetches can run
  unattended; the add-on can only read, never pay. The note also says that
  palaia's encryption key lies next to the data, since banks' conditions
  forbid storing the PIN "unsecured" electronically.
- **Approval as a tool flow:** a fetch can return "approval needed in the
  bank's app" and offers a way to continue, plus a signal to the owner (same
  need as byte5ai/palaia-browser#2). How often approval is needed differs
  per bank: some ask on every login and fetch, others grant a 90-day
  exemption for reading. Unattended daily runs work only at banks with that
  exemption; the add-on must work at every bank that offers FinTS, not at a
  chosen few.
- **Untrusted content:** booking texts are free text written by third
  parties; the `network` permission framing from byte5ai/palaia#802 applies.
- **Bank quirks:** every bank server behaves a little differently (example
  from issue #35: one asks for several TANs beyond a 90-day range and reports
  zero values). Handling these across all German banks is the largest part
  of the work, which is why the library choice below rests on proven bank
  coverage.
- **Not available over FinTS:** settlement PDFs for securities trades at most
  banks, and with them tax details.
- **Into the portfolio:**
  - depot holdings supply prices per position (6.4), marked with the bank as
    source;
  - holdings are compared with the portfolio and differences offered as a
    proposal ("bank reports 120 units, portfolio has 100"), never as a silent
    overwrite;
  - depot transactions are offered as bookings with the bank's reference as
    external reference (6.2), so a repeated fetch books nothing twice.
- **Product registration:** every FinTS client needs a product registration
  number from Deutsche Kreditwirtschaft. Banks reject unregistered clients.
  The product owner, byte5 GmbH, registers the add-on once (product name
  "palaia", category "Web-Server"); every install uses that number in the
  element "Produktbezeichnung". The completed form goes by email to
  registrierung@hbci-zka.de (SIZ GmbH on behalf of Deutsche Kreditwirtschaft);
  the number usually arrives within 10–15 working days (fints.org,
  2026-12-10). Filed on 2026-12-10; **the 25-character number arrived on
  2026-12-11** and is kept outside this repository (issue #35). Conditions
  from SIZ's answer:
  - it goes, in full, only into the field "Produktbezeichnung" of segment
    HKVVB;
  - it may be used only in the registered product and must not be published
    separately; it should not appear in public source code. Official,
    unmodified builds may contain it as long as it is not openly visible
    there; whoever runs such a build needs no registration of their own,
    whoever builds from source must register themselves;
  - banks take new numbers over in weekly batches, each on its own schedule
    (days to several weeks), so the add-on may work at one bank and not yet at
    another. The add-on reports that case as such ("this bank does not accept
    the product registration yet"), not as a login failure;
  - payment initiation and account information services licensed under PSD2
    may no longer use FinTS for payment accounts. palaia is software the
    owner runs for their own accounts, not such a service offered to others
    (our reading, not legal advice).
- **How the number gets into the official image** (decided 2026-12-11, built
  with delivery 3; how other projects handle it is listed below). The goal is the
  same as for a closed-source product: nobody uses our number in a fork or
  their own build without breaking into the image, and we never hand it out
  openly. Forks and self-builds get their own number and enter it in the
  palaia configuration:
  - it lives only as a GitHub Actions secret in a protected environment
    `release`, which only the release workflow (tag `v*` on `main`) can read.
    Pull request and fork builds never see it; GitHub masks it in logs;
  - the Dockerfile reads it through a BuildKit secret mount
    (`RUN --mount=type=secret,...`), never as `ARG`/`--build-arg`, `ENV` or
    label: build arguments are visible to anyone through `docker history`
    and the image config;
  - it is written into the package in an encoded form, so neither the image
    metadata nor a plain-text search over the files shows it, and it never
    appears in logs, tool results, error messages, diagnostic reports or
    the FinTS library's own message dumps (HKVVB) (tests check this, as
    they do for API keys);
  - honest limit: the image on ghcr.io is public, and whoever unpacks it and
    reads the code can recover the number. That is the same level of
    protection as a compiled closed-source program, which SIZ's condition
    "not openly visible" allows; it is not secrecy;
  - whoever builds the image from source gets no number and enters their own
    in the secret setting `fints_product_id`. A set value takes precedence
    over the built-in one. Without either, the bank tools say that this build
    has no product registration and how to get one, and contact no bank.
- **Terms of use** (decided 2026-12-11; written with delivery 3): the repo
  gets terms of use for the bank access. They say that the number built into
  the official image is for an owner running the add-on in their own
  environment for their own accounts. Whoever hosts the add-on for someone
  else, forks it or builds it from source must use their own FinTS product
  registration number. The number is not part of the MIT-licensed code, so
  the licence grants no right to it. The terms also point out that running
  it for other people's accounts as a service can be an account information
  service needing BaFin registration (8.1).
- **If the number is blocked:** Deutsche Kreditwirtschaft can block a
  misused number. The release workflow then takes a new number from the
  same secret, and the add-on reports a rejected registration as such, so
  owners know to update the image.
- **Product name:** the registration is for "palaia" (category
  Web-Server); the number ships in the image of this add-on, which is part
  of palaia. Noted, not asked of SIZ (decision above).
- **How others handle it** (checked 2026-12-11):
  - python-fints shipped a built-in default number until 3.x. Deutsche
    Kreditwirtschaft asked the maintainers to stop because it "undermines the
    whole point of the product registration"; since 4.0 every application
    must pass its own (docs, "Upgrading from 3.x to 4.x");
  - hbci4java carries a number in its public source, labelled "only for
    testing, can be blocked by Deutsche Kreditwirtschaft at any time";
  - GnuCash sets its number openly in its public source (since 2019);
  - KassenSturz (open source, AqBanking) keeps it out of source, CI and
    builds entirely; a tester types it at run time, and shipping it in
    official builds waits for the registration office's answer;
  - OpenBB has no FinTS and no product registration; every data key is the
    user's own (`user_settings.json` or environment variables).
  Only the build-secret approach fits SIZ's conditions for our number; the
  open-source examples that publish theirs predate or ignore those
  conditions.

### 8.1 Who uses an install

FinTS is meant for software the account holder runs for their own accounts.
palaia has exactly one owner per install: there are no human user accounts
(SPEC-401 excludes them), connections, agents and Telegram grants all belong
to that owner, and the hub passes no caller identity to an add-on. The add-on
has nothing to keep apart: whoever has access to an install sees all of it
(memory, connectors, secrets), and bank data is no different.

| Case | Allowed | Why |
| --- | --- | --- |
| One person, their own install, their own accounts | yes | the owner's own software |
| Joint account of the owner with someone else | yes | a payment account may be in several names (§ 1 (17) ZAG); the owner is an account holder |
| Several people, each with their own install | yes | each install is the first case |
| The install's person enters someone else's bank login, privately and with consent | their decision | like any other credential in palaia: whoever has access to the install sees everything in it anyway |
| Someone runs installs or one install for other people's accounts as a service (business, hosting provider, employer) | no | that is an account information service (§ 1 (34) ZAG), which needs BaFin registration when run commercially (§ 34 ZAG) and may not use FinTS for payment accounts (SIZ's conditions) |

The legal reading in this table is ours, not legal advice. palaia is not
offered as a hosted service: every install runs in the owner's personal
environment (their own machine or a server they rent and control), not
least because it holds the owner's memory with sensitive content.
- **Library** (decided 2026-12-11): hbci4java (Java, LGPL; 4.1.17 of
  2026-09-23, actively maintained). It is the core of Hibiscus and has
  handled holdings and depot transactions at a wide range of German banks
  for years. python-fints lacks depot transactions; adding them means a new
  segment, a parser for the banks' MT536 format and every bank's quirks in
  it, found only by users at those banks. The cost of hbci4java is a Java
  runtime in the container and a small bridge between the Python MCP server
  and a Java process; that bridge is our own code and fully testable without
  a bank. Comparison in issue #35.
- **Testing:** there is no public FinTS test server; anyone testing needs an
  account at a German bank (GnuCash wiki, "FinTS Test Server"). So:
  - CI tests everything that is ours without a bank: the bridge, mapping
    into the portfolio (8 above), read-only by construction (no payment
    segment reachable), secrets kept out of logs, the approval flow; with
    entirely invented bank messages and responses as fixtures; no recorded
    or anonymised bank/provider data is committed;
  - bank coverage comes from hbci4java's years of use, not from our tests;
  - real banks are first reached by owners who use the beta (decided
    2026-12-24; before, a beta was a condition for the release). They run it against their own accounts and report through a diagnostic
    report the add-on writes without PIN, account numbers or names. Our own
    accounts are one data point, not the target.

### 8.2 Decisions taken while building bank access (delivery 3)

- **Multiple logins:** `bank_connections` is one secret JSON array (at most
  16 entries) of `id`, `label`, `blz`, HTTPS `url`, `user_id` and optional
  `customer_id`, `tan_method`, `tan_media`. `bank_pins` is a separate secret
  JSON map from connection ID to PIN. `fints_product_id` is the secret
  override. No credential, PIN, TAN, arbitrary job or URL tool argument.
  `bank_tools` controls the entire group. Format and invented examples:
  [banking.md](banking.md).
- **Read-only runtime:** pinned Maven artifacts with SHA-256; a build-time
  filter removes executable non-read jobs, outgoing non-allowlisted HK
  segments, payment generators/PAIN classes and old protocol syntaxes.
  Only FinTS 3.0 remains. Incoming bank-capability parameter definitions
  remain parseable. A VoP type required by the common job's JVM verifier
  stays, with its outgoing segment removed. The internal XML DTD stays
  because hbci4java resolves definitions by ID. Tests inspect all outgoing
  segments and attempt high- and low-level payment jobs even when the bank
  advertises payments. LGPL notice, corresponding upstream source and
  replacement/build instructions: `bank-bridge/NOTICE.md`.
- **Transport and secrets:** one Java process per read; base64-framed private
  stdin and JSON-lines stdout. No shell, inherited service secrets, library
  logs, raw exceptions, SSL dumps or JVM diagnostics. PIN and registration
  are memory-only in Java; no passport/PIN file. `/data/bank-cache` keeps
  BPD/UPD and system/signature IDs, owner-only permissions; latest depot
  snapshots use an appended migration in `portfolio.sqlite3`, scoped by
  connection fingerprint/account/operation. Changing the login or endpoint
  separates caches. No bank data is fetched before PIN and product checks.
  Rejected PINs block new logins with that PIN for the same login fingerprint,
  across tool calls and add-on restarts. An appended SQLite migration stores
  only a random salt and PBKDF2-SHA256 verifier (600,000 iterations) under
  `/data`; neither enters Java, results, logs or diagnostics. The owner must
  correct `bank_pins` in palaia before a different PIN can be tried. Changing
  the connection alias does not bypass the block.
- **Approval:** decoupled/app approval only; `bank_continue` resumes the same
  process/dialog, including login callbacks, and may pause repeatedly.
  `owner_attention_required` tells the AI to notify the owner; minimum poll
  intervals are respected. Two reads maximum, one per connection; 128 MiB
  Java heap, 120-second read bound, ten-minute approval expiry. Typed/scan
  TAN methods are explicitly unsupported in this AI-only flow; no interactive
  fallback. Bank exemptions can still allow unattended reads. No automatic
  retry after failed network access; rejected PINs remain blocked as above.
  Every-bank coverage is
  a beta objective, not a claim established by CI.
- **Account listing and status codes:** optional balance failures never
  discard the UPD account rows/IDs: failed balances remain null, with warnings
  naming only `account_id`. Depot types (HIUPD `30`–`39` or depot designation)
  are not queried for cash balances. Authentication rejection still blocks
  further logins. Only verified FinTS status notes `3050`, `3060`, `3076`,
  `3920`, `3955`, `3956` are benign for completeness. `3010` means information
  unavailable and `3905` is not standardized in the checked list; both remain
  warnings, along with every other non-allowlisted code. Results include the
  numeric warning codes, never raw return text/parameters. Sources, individual
  meanings and limits: [banking.md](banking.md#limits-and-beta-diagnostics).
- **Mapping:** prefer CAMT to MT940 for cash; MT535 supplies holdings and
  MT536 supplies depot transactions. Only dated monetary prices of unit
  holdings with valid ISINs become bank-sourced supplied prices via the
  existing portfolio service. Percent/nominal quotes or missing dates do
  not become invented prices. Read-only at the bank; holdings and continuation
  have MCP write hints because they can change supplied prices locally.
- **Proposals:** `bank_sync_proposals` compares cached snapshots, reports
  their times/completeness and never fetches or books implicitly. Quantity
  differences concern reported instruments only; a missing position is never
  zero. Explicit booking proposals use a reference hash scoped to connection,
  account and the bank's reference; the original bank reference is also shown.
  The existing portfolio external-reference/provisional rules enforce
  idempotence. Ambiguous types/income/actions, reversals, nominal quantities,
  missing/repeated references and accrued interest require classification.
  MT536 settlement divided by units is visibly a net settlement price with
  unseparated costs, offered for review rather than called an execution price.
- **Diagnostics beyond 9.4:** `bank_diagnostics`, and the same report in each
  result's metadata: versions, safe outcome/operation enums, registration-
  present boolean, accepted/dropped row counts only. No names, bank/account
  identifiers, IBANs, URLs, credentials, product number, texts or raw dumps.
  Bank text is marked untrusted in every bank envelope. First-call PIN note
  is per process and is given even on a settings error.
- **Official image:** `release.yml` builds under `environment: release`,
  passes `FINTS_PRODUCT_ID` only as a BuildKit secret, and smoke-tests that
  exact image before publication. The encoded binary package resource is
  included in the wheel; CI/fork builds receive no resource/registration.
  The two XOR halves are reversible, matching the documented visibility
  limit. A new registration requires a new version, invalidating build
  inputs; release and CI caches have separate scopes. Terms are drafted in
  `BANK-ACCESS-TERMS.md`, linked from README; 0.2.0 is released on the
  owner's go (2026-12-24) with their legal review open.

## 9. Architecture

### 9.0 Frame

- Container add-on with an MCP endpoint, installed through the palaia
  catalog, like byte5ai/palaia-browser.
- Settings through the configuration schema: which services are active and in
  which order they are asked; which banks are connected. Keys and the bank PIN
  are secret settings in palaia, per owner, never a file in the container.

### 9.1 Standard models (pattern taken from OpenBB)

- Each market data tool (search_instrument, quote, history, fx_convert,
  crypto_quote, crypto_history) has exactly one standard model: fixed
  parameters and fixed result fields, as a schema in code.
- Each adapter maps its service onto that model and may add its own extra
  fields, marked as the service's extras. There is no tool per service.
- Which services can serve a tool follows from which active adapter
  implements the model.

### 9.2 Each adapter in three steps (OpenBB: transform–extract–transform)

1. Validate the request and translate it into the service's parameters
   (symbol, exchange, interval, period).
2. Fetch the raw data. Only this step talks to the service, and it enforces
   rate limits and caching rules.
3. Validate the result row by row and bring it into the standard model,
   including normalisation of unit (section 7), time zone and required
   notices. A row that fails validation is dropped and reported as a warning,
   never taken over silently.

Each adapter is tested against made-up responses in the documented shape of its
service, without a live call; the unit rules from section 7 are covered there.

### 9.3 Result envelope and credentials

- Every tool answers in the same envelope: `data` (per standard model),
  `provider`, `warnings` (dropped rows, quota nearly used, flags from section
  7), `metadata` (fetch time, delay, required notices, extra fields).
- Each adapter declares its credentials. Before a fetch they are checked; if
  something is missing, the tool says so clearly ("EODHD: key missing, enter it
  in the add-on's settings") instead of failing with the service's error.
- Tool `coverage`: which active services serve which tools, markets and
  instrument types, and which credentials are missing, so the agent can check
  beforehand whether a request can work.

### 9.4 Tools

| Group | Tools |
|---|---|
| Market data | `coverage`, `search_instrument`, `quote`, `history`, `indicators` (SMA, EMA, RSI, MACD, Bollinger, ATR … computed from the fetched history; own implementation of the standard formulas, nothing taken from TradingView/Pine), `fx_convert`, `crypto_quote`, `crypto_history`, `crypto_portfolio` (CoinTracking) |
| Portfolio | `portfolio_list`, `portfolio_closed`, `portfolio_holdings_history`, `portfolio_add_transaction`, `portfolio_add_transactions`, `portfolio_edit_transaction`, `portfolio_delete_transaction`, `portfolio_transactions` (filter includes provisional ones), `portfolio_corporate_action`, `portfolio_confirm_price`, `portfolio_link_cointracking`, `portfolio_edit_instrument`, `portfolio_merge_instruments`, `price_supply` |
| Watchlists | `watchlist_list`, `watchlist_add`, `watchlist_remove`, `watchlist_edit` |
| Bank | `bank_accounts`, `bank_transactions`, `bank_depot_holdings`, `bank_depot_transactions`, `bank_continue` (after approval in the bank's app), `bank_cancel` (give up a pending approval), `bank_sync_proposals` (differences to the portfolio) |

- Tool groups can be switched off one by one in the settings. Together with
  palaia's profiles, which hide tools per path (SPEC-105), this keeps the
  agent's tool list small. palaia's gateway has no tool search like OpenBB's
  (a few discovery tools in front of the whole catalogue); with about 30 tools
  it is not needed.
- Write tools report exactly what they changed. Deleting needs the ID of the
  transaction or entry, never a search by name.
- If no active service covers a security, the tool says so clearly instead of
  silently using another source. In the portfolio the position then has no
  current value (or a supplied price) and is flagged.

### 9.5 Relation to OpenBB

- OpenBB (Apache-2.0 since V5 of 30.09.2026, own MCP server) is the model for
  9.1–9.3, not the base: OpenBB still ships adapters that scrape web pages; its
  MCP server documentation uses `openbb-yfinance` as an install example. OpenBB
  as a whole does not meet the admission rules.
- Adapters are modules in this repository, not separately installable
  packages. Adding or removing a service is one pull request carrying the
  result of the check under 3b.

## 10. Deliveries

1. **Market data:** `coverage`, `search_instrument`, `quote`, `history`,
   `indicators`, `fx_convert`, `crypto_quote`, `crypto_history`,
   `crypto_portfolio`, with standard models, result envelope, credential
   check, unit normalisation (section 7) and the activation notices (3d).
   Adapters in this delivery: all [checked] ones that meet the admission
   rules; the others once their terms are checked.
2. **Portfolio, supplied prices and watchlists:** sections 6 and 7 complete.
3. **Bank access:** section 8, released as a beta in 0.2.0, with
   secret-only settings, a restricted hbci4java bridge, explicit portfolio
   proposals, diagnostics, protected image injection and terms of use.
   The legal review is open.
4. **Later:** price alerts, further services (exchange files if cleared).
   Interactive Brokers is connected in palaia, not here (section 4).

## 11. Open questions

- Legal review (assessment of 2026-12-11, not legal advice): no high risk
  found for byte5 as publisher; software that runs only on the user's own
  machines is no account information service (BaFin, ZAG leaflet B.VII).
  The market-data release needs no lawyer. Before the bank-access release a
  short review of four points is recommended: whether a GmbH publishing free
  open source acts "outside a commercial activity" under the new product
  liability law (ProdHaftG § 2 No. 3, in force since 2026-12-09); the terms of
  use next to the MIT licence; the ZAG reading for rented servers and the
  beta; a German liability notice next to MIT. Who reviews it is open.
- Several services require that the AI provider may not train on the user's
  conversations (FMP, TradingView). The setup notes ask every user to turn
  that use off in their AI app.
- How are German leveraged products covered permanently, beyond supplied
  prices from the bank?
- Tax figures: deliberately not in the first step. The data from 6.3 (FIFO,
  closed lots) would be the basis if they come later.
