# Configuration record: Create payment terms Z030 (net 30 days)

| Item | Value |
|---|---|
| Run | `20261213T121126Z-f845f0` |
| Package | `PT-Z030` (sha256 `63b82dd2c149f254…`) |
| System / client | S4D / 100 |
| Started / ended | 2026-12-13T12:11:26.894+00:00 / 2026-12-13T12:11:27.298+00:00 |
| Outcome | completed |
| Saves | 1 |
| Transport request | S4DK900123 (not released by the agent) |
| Approved by / at | approver / 2026-12-13T12:11:26+00:00 |

## Approved scope

Create payment term Z030 with
document-date baseline, net 30 days, no cash discount, usable for customers
and suppliers. Reuse is NOT decided here: if Z030 already exists the agent stops.


Transactions: OBB8, SE16

- **Terms of payment (V_T052) Z030**: Net 30 days
  - `V_T052-ZTERM` = `Z030`
  - `V_T052-TEXT1` = `Net 30 days`
  - `V_T052-ZTAG1` = `30`
  - `V_T052-ZPRZ1` = `0`

### Business decisions recorded in the package

- Baseline date → **Document date**
- Account types → **Customer and supplier**
- Z030 already exists → **Stop and report; do not overwrite or reuse without a new package**

## Changes performed

| # | Time (UTC) | Tcode | Screen | Action | Control | Previous | New | Result | Message |
|---|---|---|---|---|---|---|---|---|---|
| 1 | 12:11:26 | OBB8 | SAPL0F52 0100 | Transaction | `OBB8` | SESSION_MANAGER | OBB8 | ok | — |
| 2 | 12:11:26 | OBB8 | SAPL0F52 0200 | Button | `wnd[0]/tbar[1]/btn[5]` | — | — | ok | — |
| 3 | 12:11:26 | OBB8 | SAPL0F52 0200 | Field entry | `wnd[0]/usr/ctxtV_T052-ZTERM` | (empty) | Z030 | ok | — |
| 4 | 12:11:27 | OBB8 | SAPL0F52 0200 | Field entry | `wnd[0]/usr/txtV_T052-TEXT1` | (empty) | Net 30 days | ok | — |
| 5 | 12:11:27 | OBB8 | SAPL0F52 0200 | Field entry | `wnd[0]/usr/txtV_T052-ZTAG1` | (empty) | 30 | ok | — |
| 6 | 12:11:27 | OBB8 | SAPL0F52 0200 | Field entry | `wnd[0]/usr/txtV_T052-ZPRZ1` | (empty) | 0 | ok | — |
| 7 | 12:11:27 | OBB8 | SAPL0F52 0200 | Checkbox | `wnd[0]/usr/chkV_T052-KOARD` | False | True | ok | — |
| 8 | 12:11:27 | OBB8 | SAPL0F52 0200 | Checkbox | `wnd[0]/usr/chkV_T052-KOARK` | False | True | ok | — |
| 9 | 12:11:27 | OBB8 | SAPL0F52 0200 | Selection | `wnd[0]/usr/radV_T052-ZDART_B` | — | — | ok | — |
| 10 | 12:11:27 | OBB8 | SAPL0F52 0200 | Key | `11` | — | — | ok | — |
| 11 | 12:11:27 | OBB8 | SAPL0F52 0200 | Field entry | `wnd[1]/usr/ctxtKO008-TRKORR` | (empty) | S4DK900123 | ok | — |
| 12 | 12:11:27 | OBB8 | SAPL0F52 0200 | Button | `wnd[1]/tbar[0]/btn[0]` | — | — | ok | S SV018 Data was saved |

## Transport

- Request `S4DK900123` assigned (ok). Release and import stay manual.

## Checkpoints

- 2026-12-13T12:11:26 **start** run started
- 2026-12-13T12:11:27 **Z030 saved** 

## Validation

- **Reopen Z030**: PASSED
  - `V_T052-ZTERM` expected `Z030`, found `Z030` ✓
  - `V_T052-ZTAG1` expected `30`, found `30` ✓

---
Generated from the hash-chained audit log; run `sapagent verify-audit` to check its integrity.
