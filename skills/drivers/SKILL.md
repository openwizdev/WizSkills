---
name: drivers
description: Install a listed OpenWiz driver in one route by running fetch, key and live-check steps in order and turning it on only after 5 of 5. Use when the owner asks to install a driver.
metadata:
  version: 0.2.1
---

# Drivers

One route for both a WizMarket or Settings tap (`install the <driver> driver`) and the owner saying the same in Wiz chat.

## Guards

- **Never unasked.** Turn a driver on only when the owner asked to install that exact driver. Never pick a driver for the owner.
- **No secrets here.** Never read, print, log or pass a key value; the `key` step owns the secret card.
- **Settings via CLI only.** Turn a driver on only with `openwiz settings set drivers.<driver> true --by 'Wiz chat'`, never by editing the settings file directly.
- **No live authority.** This skill does not authorize running a live check without the live-check step's own yes.

## Procedure

Run the runner from this skill folder with the requested `<driver>`:

```sh
python3 -I skills/drivers/scripts/install.py <driver>
```

The runner follows [the install-step interface](steps.md):

1. Runs `fetch.py`, `key.py` and `live_check.py` in that exact order with `<driver> <work-folder>`.
2. Stops on any missing script, nonzero exit, or missing, incomplete or failing `kit.txt` (even on exit 0), turns nothing on and cleans up recorded resources in `started.json` via `live_check.py --cleanup <driver> <work-folder>`.
3. Turns the driver on only after all three steps exit 0 and `kit.txt` has all five checks (`version`, `start`, `wake`, `stop`, `token`) passing in order.
4. Replies with one line of result, the kit's five lines and the turn-off command (`openwiz settings set drivers.<driver> false --by 'Wiz chat'`).

**Source:** new, original to OpenWiz. Not adapted from Matt Pocock's skills.
