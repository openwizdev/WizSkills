# Egress reason policy

The offline audit uses the reason block from [OpenWiz telemetry v1 at 87fea7a](https://github.com/openwizdev/OpenWiz/blob/87fea7ac8425193b8a9bd53dee6784a57bfed762/contracts/telemetry.v1.md#egress-allow-list-reasons).

```json
{
  "reason_forms": ["owner-started: <what>", "opt-in: <settings row>"],
  "opt_in_rows": {
    "telemetry": "user-telemetry",
    "channels.<channel>": "owner-notifications",
    "keys.<key>.on": "credential-use"
  }
}
```
