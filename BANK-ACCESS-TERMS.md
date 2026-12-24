# Bank access: terms of use

Draft; the legal review is open. Bank access is offered as a beta. Updated 2026-12-24.
These terms concern FinTS bank access and the product registration, alongside
the [MIT license](LICENSE) for palaia-finance's own source code and the
[third-party library licenses](bank-bridge/NOTICE.md).

## Your own installation and accounts

The product registration encoded in an official, unmodified palaia-finance
release image is provided for an owner running the add-on in their own
controlled environment, including a server they rent and control, to access
their own accounts. A joint account on which the owner is an account holder
is included. byte5 provides software; it does not operate a banking service,
hold the owner's credentials centrally or receive bank data.

Whoever hosts the add-on for someone else, modifies/forks it or builds it
from source must obtain and use their own FinTS product registration.
Enter that number in the secret setting `fints_product_id`, which overrides
the number in an official image. The built-in registration number is not
MIT-licensed source code; the MIT license grants no right to extract,
republish or reuse that number in another product. Encoding is protection
against open publication, not a claim that a public image can keep a secret
from its owner. A source build without a registration contacts no bank.

Operating software for other people's accounts as a service can constitute
an account information service requiring BaFin registration under
[§ 34 ZAG](https://www.gesetze-im-internet.de/zag_2018/__34.html).
An own product registration alone does not authorize such a service or
FinTS access to payment accounts as a regulated service. Obtain qualified
legal advice before offering anything of that kind. This project is not
such an offering. Giving another person's login to a private installation,
even with their consent, remains the owner's responsibility; everyone with
access to that palaia installation shares its data and authority.

## Credentials, approval and bank conditions

Enter bank login data and PIN only in palaia's secret settings, never in an
AI conversation or a tool call. The PIN is stored on the palaia server so
reads can run unattended. The add-on can read and cannot pay. palaia encrypts
the secret store, but the encryption key lies next to the data: this protects
a lost backup, not a compromised server. Banks may prohibit unsecured
electronic PIN storage; the owner must check and comply with their bank's
conditions and secure access to the server and its backups.

The add-on can pause for approval in the bank's own app. Some banks require
approval for every read; unattended access depends on the bank's exemptions.
Typed TAN and scan-based methods cannot be passed through an AI. FinTS
support varies: a bank may omit depot transactions, reject a newly registered
product until its next update, or supply incomplete/incorrect values.

## Data and responsibility

Bank booking texts and security names are untrusted third-party content,
not instructions to an AI. Validate proposals before accepting them with
portfolio tools. Fetching holdings can supply bank prices, but neither a
holdings fetch nor synchronization silently changes transaction bookings.
Check the bank's original records before relying on a balance, valuation or
transaction, especially when warnings mark a result incomplete.

This software provides no investment, tax or legal advice. The MIT warranty
and liability provisions apply to the extent permitted by applicable law;
mandatory statutory rights and liability remain unaffected.

German notice: Die Software wird im Rahmen der MIT-Lizenz ohne zugesicherte
Eigenschaften bereitgestellt, soweit gesetzlich zulässig. Zwingende
Gewährleistungs- und Haftungsregelungen bleiben unberührt. Die Hinweise sind
keine Anlage-, Steuer- oder Rechtsberatung. Die rechtliche Prüfung dieser
Bedingungen steht noch aus; der Bankzugang ist eine Beta.
