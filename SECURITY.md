# Security policy

## Reporting a vulnerability

Please do **not** open a public issue, discussion or pull request for a security problem.

Report it privately through GitHub's private vulnerability reporting for this repository: open the
**Security** tab, choose **Report a vulnerability**, and describe the issue, the affected version of
`atrapa` on PyPI, and how to reproduce it. Only the maintainers can read the report, and we answer in the
same advisory thread.

This covers the SDK in this repository. If the problem is in the Atrapa API itself or in the Node.js SDK
rather than here, report it the same way; we pass it on.

## Supported versions

Security fixes are released for the latest published version of `atrapa`.

## Handling secrets

Never include a real API key (`atr_live_…`), event subscription secret (`atrsec_…`) or customer data in a
report. If you believe a key or secret has leaked, revoke or replace it in the Atrapa dashboard first.
