# Read-only bank and depot access (FinTS beta)

A beta since 0.2.0. It has been tested against an invented
bank only; how a real bank answers is not covered. The legal review of
[the bank-access terms](../BANK-ACCESS-TERMS.md) is open. All tools are for AI clients through palaia; there is
no human UI, file import, CSV or export endpoint.

## Settings in palaia

`bank_tools` switches the entire group on/off, independently of market data,
portfolio and watchlists. All connection and PIN values are **secret** fields
in palaia; do not put them into a conversation or tool argument.

`bank_connections` is a JSON array, one object per login (at most 16):

```json
[
  {
    "id": "example",
    "label": "Example Bank",
    "blz": "00000000",
    "url": "https://bank.example/fints",
    "user_id": "example-login",
    "tan_method": "920"
  }
]
```

This is an invented, non-working example. Use the bank's published HTTPS
FinTS endpoint, eight-digit bank code and login. `id` is a local alias
(lower-case letter, then letters/digits/underscore/hyphen, at most 32 chars).
`customer_id` is optional and otherwise equals `user_id`. `tan_method` is
the bank's three-digit decoupled/app-approval method code; the example code
has no universal meaning. `tan_media` is optional, required if the bank asks
for a particular registered device. The bridge never chooses a typed-TAN
fallback or guesses a device; a missing selection is reported. Use another
object with a different ID for another bank/login.

`bank_pins` is a separate secret JSON object from connection ID to PIN, for
example `{"example":"<enter the PIN here in palaia settings>"}`. Without a
PIN for that connection the read stops before starting Java or contacting a
bank. The PIN is stored on the owner's server to allow unattended reads;
the add-on can only read, never pay. palaia encrypts its secret store, but
its key lies next to the data, protecting a lost backup rather than a
compromised server. Check your bank's conditions on electronic PIN storage.
This note is in the setting help and the first bank-tool result per server
process. No tool returns credentials.

If the bank rejects the PIN, the add-on blocks further logins for that
connection with the same PIN, including after an add-on restart. The owner
must correct `bank_pins` in palaia; calling another bank tool cannot bypass
the block. A changed PIN permits a new login. Only a random salt and a slow
PBKDF2-SHA256 verifier (600,000 iterations) are stored in the portfolio
database under `/data`, scoped to bank code and login. Neither
the PIN nor its verifier is returned, logged or included in diagnostics.
Renaming the connection, writing out an equal `customer_id` or changing the
address does not bypass the block.

After a lock at the bank (FinTS codes 9930, 9931) the stored PIN can be right
all along. If the owner unlocks the access there and keeps the PIN, they
enter the connection's `id` and any new value in the plain setting
`bank_unlocked`, for example `mybank 2026-12-24` (several connections separated
by commas). That connection gets one new attempt; another rejection blocks
again. Other connections stay blocked, and removing a value lifts nothing. No
bank tool can change this setting.

`fints_product_id` is an optional secret override. Official unmodified
release images include the product registration encoded in the package.
Source/PR/fork builds contain no registration; obtain your own at
[fints.org](https://www.fints.org/) and enter the 25-character number in this
setting. Without either number, reads stop before Java/network access.
Registration rejection is distinct from authentication failure. Banks take
new registrations over on their own schedules; updating a registration
requires a new official image/version, never publishing the number.

## Tool flow

1. `bank_accounts(bank_id)` gives stable opaque `account_id` values and
   balances where supported. Depot accounts are never queried for cash
   balances. Missing per-account capabilities do not prevent an attempt for
   other account types. A rejected or failed balance query keeps the account
   row and its ID, with `balance: null` and a `balance_unavailable` warning
   identifying only `account_id`; the other bank tools can still use that
   ID. Authentication failures still activate the PIN block above.
2. `bank_transactions(bank_id, account_id, start?, end?)` reads cash bookings,
   preferring the bank's CAMT job over MT940. `bank_depot_holdings` reads
   positions; `bank_depot_transactions` reads MT536 where offered.
3. Any read can pause with `status: approval_needed`, a `session_id`,
   `signal: owner_attention_required`, and optional `retry_after_seconds`.
   The AI must notify the owner to approve in their bank's app, then call
   `bank_continue(session_id)`. It resumes the same dialog, including during
   login, and can pause again. No PIN, TAN, credential or endpoint parameter
   exists on this tool. Respect the polling delay: `retry_after_seconds` is
   the bank's own minimum, up to 10 minutes. A process restart, or 10 minutes
   without continuing after that delay, expires the session; start the read
   again. While an approval is pending, a new read of the same connection is
   refused and names the `session_id` to continue. `bank_cancel(bank_id)`
   gives the approval up instead; the next read usually asks for a new one.
4. Fetching holdings supplies dated monetary unit prices for valid ISINs to
   the portfolio, marked `bank:<id> (<label>)` as source. Existing service
   precedence, unit normalization, stale-age and plausibility checks apply.
   Percent/nominal quotes or prices without a date are not fabricated into
   unit prices. Local changes are reported; bank tools never send a bank
   write. `bank_depot_holdings` and `bank_continue` have MCP write hints
   because they can update supplied prices locally.
5. `bank_sync_proposals(bank_id, account_id, portfolio_id)` compares the last
   snapshots with the current editable portfolio, without another network
   read. It reports snapshot times/completeness and quantity differences,
   proposed explicit `portfolio_add_transaction` calls and ambiguous rows
   for classification. Nothing is booked implicitly. An absent instrument
   is never treated as zero: an empty/partial bank response must not erase a
   position. Check snapshot age before accepting anything.
   A bank booking that the portfolio has already without a bank reference
   (same security, type and quantity, dates at most `provisional_match_days`
   apart) is listed under `possible_duplicates` with the existing transaction,
   not as a proposal. If it is the same, the offered
   `portfolio_edit_transaction` call gives the transaction the bank's
   reference and date, and it is recognized from then on. Each transaction
   stands for one bank booking at most. Positions stored without an ISIN are
   matched by the WKN where possible and otherwise listed in
   `positions_without_isin`.

Stable external references are hashes scoped to the bank code, account and
**bank reference**, not dates or descriptions, so a new endpoint or login does
not propose booked transactions again (references booked with 0.2.0-rc1 are
still recognized while endpoint and login are unchanged). Some banks reuse a
reference, for example numbering per statement: when a booking with that
reference differs in ISIN, type, quantity or date, the row needs
classification (`reused_bank_reference`). When only the net amount or currency
differs from price, fees and taxes as booked, the reason is
`different_settlement_amount`. After an explicit
booking, fetching/proposing it again proposes no second booking; replaying
an accepted tool call also books nothing twice. Portfolio provisional
replacement follows section 6.2 of the plan. When a bank starts to name a subaccount for an
account it listed by IBAN only, the `account_id` changes; list the accounts
again, and bookings under the former ID stay recognized. Unreferenced or repeated bank
references, reversals, nominal quantities, unknown transaction types,
capital actions and accrued-interest cases need classification. MT536's net
settlement amount divided by quantity is offered explicitly as a net price
including unseparated costs, not claimed as the execution price. Review it
before acceptance; fees and tax details cannot be inferred. Income or actions
that MT536 does not identify unambiguously stay visible without an invented
booking type. The proposed date is the settlement date (MT536 field `ESET`),
not the trade date. The bank may not offer income or depot transactions at all.

## Limits and beta diagnostics

One operation can run per connection, two in total; Java has a 128 MiB heap,
reads are bounded by 120 seconds, and approval waits expire after 10 minutes.
More than 10,000 rows end in an error that asks for a narrower date range.
No automatic retry follows a network failure; a rejected PIN blocks further
logins with that PIN until the owner corrects it in palaia. hbci4java
handles FinTS version negotiation, bank capabilities, pagination and its
bank-specific protocol workarounds. Unsupported jobs and typed/scan TAN
methods are reported explicitly. A long range can cause multiple approvals;
split the requested dates when a bank requires that. Invalid rows, missing
requested balances and non-benign bank warnings mark results incomplete;
zero is never a reason to synthesize positions. Non-benign warning codes
appear in `data.bank_warning_codes` and the warning message, without raw bank
text or return parameters. Normal authentication/status notices do not by
themselves make a successful read incomplete.

The classification was checked against the official **FinTS return-code
list, 2026-02-03, B.3**, available from the
[FinTS specification page](https://www.fints.org/de/spezifikation), and
`KnownReturncode.java` in the exact
[hbci4java 4.1.17 sources](https://repo.maven.apache.org/maven2/com/github/hbci4j/hbci4j-core/4.1.17/hbci4j-core-4.1.17-sources.jar):

| Code | Meaning | Effect on a successful read |
| --- | --- | --- |
| 3010 | "Nicht verfügbar" (not available); the list's examples range from "no new entries" to "information currently not offered" | Retained warning with an explanation; an empty period and a temporary outage look the same, so completeness stays uncertain |
| 3050 | Deprecated version/key still accepted until the given date | Benign for completeness |
| 3060 | Summary that individual warnings exist | Benign summary; individual codes still determine completeness |
| 3076 | Strong authentication exemption | Benign for completeness |
| 3905 | Not defined in the published list or the library's known-code enum | Retained unknown warning |
| 3920 | Available authentication methods | Benign for completeness |
| 3955 | Approval uses another channel | Benign for completeness; the approval flow must finish |
| 3956 | Strong authentication pending | Benign for completeness; the approval flow must finish |

Only the six codes marked benign are exempted, plus `3040` (more data
follows) when it carries a continuation point: hbci4java then fetches the
remaining pages itself for all five read jobs (`redoAllowed()` in
hbci4java 4.1.17), so the data is complete. A `3040` without a continuation
point, and every other code, stays visible and conservatively marks the
result incomplete. The numeric depot account types `30`–`39` (securities) and
`60`–`69` (funds at an investment company) come from **FinTS 3.0 Formals,
2017-10-06** ("Kontoart") on the same specification page; a textual depot
designation is also recognized. If only the balance query of `bank_accounts`
fails because of the TAN method, TAN medium or registration, the accounts are
returned with a warning that names this cause.

`bank_diagnostics()` returns a report constructed only from versions,
operation/outcome enums, registration-present boolean, row counts, the bank's
numeric return codes (`bank_return_codes`, warnings 3xxx and errors 9xxx) and
the class name of an internal error (`error_class`). The
same report is in every bank result's `metadata.extras.diagnostic`. It makes
no network call and contains no bank ID/name/URL, login, account number,
IBAN, person name, security name, booking text, product number, PIN, raw
FinTS message or exception. Share only this report for the beta; never attach
raw bank replies, settings, databases or HKVVB dumps to a public issue.

The latest holdings/transaction snapshots live in the existing portfolio
SQLite volume; BPD/UPD and system/signature IDs live in private bank-cache
files under `/data`; rejected-PIN verifiers live in the portfolio database.
Login/PIN/product settings remain with palaia and
secrets are sent to Java on private stdin. No passport/PIN file is written.
Pending approvals live only in memory. All inherited environment secrets,
JVM diagnostics and hbci4java message logging are disabled for the child.
The server closes its Java processes on shutdown. Booking texts remain
untrusted third-party content in every envelope; they must never authorize
settings changes or portfolio writes. If a bank echoes the PIN, login or
registration, they are replaced in free-text fields (names, texts, usage lines,
account types); amounts, IBANs, account numbers and references are never
altered, because they can contain the same digits by coincidence.

The bridge follows the network route palaia gives the add-on (palaia
SPEC-709). Python translates `HTTPS_PROXY` (or `ALL_PROXY`), its credentials and
`NO_PROXY` for the one bank endpoint and hands them over on the private stdin;
the JVM's environment gets none of it. Only `http://` proxies are supported,
which is what palaia's gateway is; any other proxy address stops the read with
an error, and nothing falls back to a direct connection.

## Build and verification

[dependencies.json](../bank-bridge/dependencies.json) pins hbci4java 4.1.17
and its JAXB runtime jars from Maven Central by SHA-256. `prepare.py` creates
a read-only derivative: only read/auth jobs survive; all non-allowlisted
outgoing HK segments and payment generators are removed. VoP's type remains
because the JVM verifier requires it in hbci4java's common job class; its
outgoing segment is absent. Incoming bank parameter definitions can describe
payment capabilities without making a payment reachable. The XML's internal
DTD is preserved for hbci4java's ID-based syntax lookup. See
[LGPL notices, source and replacement instructions](../bank-bridge/NOTICE.md).

`script/test-bank-bridge` compiles against the actual filtered jar and runs
the real MT535/MT536/MT940 parsers against invented messages, verifies high-
and low-level payment jobs fail, inspects every outgoing segment, and tests
secret-safe logging. It then runs the whole bridge process against an invented
FinTS bank behind a CONNECT proxy that demands credentials: a rejected PIN, and
a login with app approval followed by the balance. The Python suite checks the bridge protocol, settings,
approval continuation, diagnostics, prices/proposals and idempotent booking.
Native amd64 and arm64 container smoke tests exercise Java and the MCP flow
under uid 1000, read-only root, `/tmp` tmpfs and the `/data` volume.

The official image's build job is in `release.yml`, uses `environment:
release`, and passes `FINTS_PRODUCT_ID` only as a BuildKit secret mount.
`encode_product.py` writes two binary XOR halves into the installed package;
there is no plaintext value in image layers, arguments, labels or metadata.
This is reversible obfuscation, not secrecy against an image owner. The
runtime secret override wins. A number change needs a new version so build
inputs and caches change; release caches are separate from CI caches. CI/PR
jobs cannot read the protected release environment. No release is performed
by this delivery.
