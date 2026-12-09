# Keys skill

`skills/keys/` sets, removes and checks keys listed in `openwiz settings` (`contracts/settings.v1.md`) using T3's secret card (`request_secret`, `delivery: file`) and the home machine's own secret stores.

## Delivery and privacy rules

- Every key value arrives only via T3's secret card delivery file (regular, owner-only `0600`, no symlinks).
- `scripts/keys.py store` delivers the value strictly on standard input or as an owner-only file read by the store command, never in command-line arguments (`argv`), child environment variables, stdout, stderr or logs.
- Before writing to a CLI-backed store, `scripts/keys.py` inspects the store command's `--help` (`-h` for macOS `security`). Any store command that accepts secret values only on the command line is refused (exit `5`) with a single plain line and writes nothing.
- `scripts/keys.py store` deletes the secret card's file immediately in a `finally` block on both success and failure.
- Key hosts keep the entry name from their listing or `kernel/driver-kit/hosts.json` (for example `openwiz-devin`, `openwiz-conductor`) so OpenWiz's driver-kit key helper reads them unchanged.

## Store kinds and commands

Each external store's command and flags are documented below with their source. On hosts where a store binary is installed, `scripts/keys.py` checks its live `--help` before writing.

| Store kind | Store command | Remove command | Delivery | Source and version |
| --- | --- | --- | --- | --- |
| `token-service-key` | Direct atomic write to `<state_dir>/<entry>` (mode `0600` in `0700` folders) | Direct `unlink` inside `<state_dir>` | Direct file I/O (atomic temp `0600` + `fsync` + `replace`) | OpenWiz `contracts/token-service.v1.md` and `contracts/settings.v1.md` |
| `env-file` | Direct atomic update of `<entry>=<value>` in `<env_file>` (default `<state_dir>/keys.env`, mode `0600` in `0700` folder) | Direct atomic rewrite removing `<entry>` while preserving other lines | Direct file I/O (rejects multiline values, duplicate keys and malformed lines) | OpenWiz `contracts/settings.v1.md` |
| `linux-secret-service` | `secret-tool store --label="OpenWiz <key>" service <entry>` | `secret-tool clear service <entry>` | Value on `stdin` (`secret-tool store --help` checked before write; matches `hostkey.py`'s `secret-tool lookup service <entry>`) | `libsecret` / `secret-tool(1)` manual (`libsecret-tools`, GNOME libsecret 0.21 series); `secret-tool` was not installed in the Linux build container, so the offline suite verifies with a fake `secret-tool` matching `secret-tool store --help` |
| `macos-keychain` | `security -i` with stdin line `add-generic-password -U -a <account> -s <entry> -w "<escaped>"` | `security delete-generic-password -a <account> -s <entry>` | Interactive command line on `stdin` (`security -h` checked for `-i`; rejects newlines/NUL; matches `hostkey.py`'s `security find-generic-password -w -s <entry>`) | Apple macOS `security(1)` manual (macOS Security framework CLI); `/usr/bin/security` is macOS-only and unavailable in the Linux build container, so the offline suite verifies with a fake `security` matching `security -h` |
| `boat-env` | `boat env set-var <env> <VAR>` (stdin) or `boat env set-var <env> <VAR> --from-file <path>` (file) | `boat env rm-var <env> <VAR>` | Value on `stdin` or via `--from-file` (`boat env set-var --help` checked before write; refuses argv-only `KEY=VALUE` / `<VALUE>` builds) | `docs.boat.dev` CLI reference (`boat` CLI 1.0.x); `boat` was not installed in the Linux build container, so the offline suite verifies stdin, file and argv-only refusal with a fake `boat` matching `boat env set-var --help` |
| `cloudroom-secret` | `room-cli secret set <entry> --stdin` (or `--from-file <path>`) | `room-cli secret rm <entry>` (subcommand verified via `room-cli secret --help`) | Refused (exit `5`) unless `drivers.cloudroom` is `true` in `openwiz settings`; `room-cli secret set --help` checked for `--stdin` or file flag before write, refusing argv-only builds | OpenWiz `contracts/settings.v1.md` (`cloudroom-secret` opt-in gate); live `room-cli` is not run in offline tests, so the suite verifies driver gating, stdin, file and argv-only refusal with a fake `room-cli` |

## Exit codes

- `0`: completed (`store`, `remove`, `check`)
- `1`: store execution, settings command or I/O failure (existing files preserved)
- `2`: usage or validation error (invalid key name, entry, actor, timestamp or secret format)
- `3`: key, card file or stored entry not found
- `5`: policy refusal (`cloudroom-secret` while CloudRoom driver is off, argv-only store command, symlink or permission violation, duplicate or malformed env-file)

## Tests and evals

```sh
python3 -I skills/keys/test/test_keys.py -v
python3 -I skills/keys/test/test_evals.py -v
```
