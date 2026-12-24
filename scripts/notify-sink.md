# Notification adapter seam

`scripts/notify-sink` is the zero-credential local adapter. It accepts either the canonical notification JSON object on standard input with `--json`, or `--type`, `--title`, `--source`, and `--correlation` flags with the body on standard input. Optional flag-form context is `--why`, `--effort`, and `--default`.

A third-party adapter, such as a Slack adapter, plugs in at the same process boundary. It receives the canonical payload fields (`urgency`, `title`, `body`, `source_session_id`, `correlation_id`, and UTC `timestamp`) plus optional `deep_link` and `context`. It must enforce the same schema and the 15-second overall process cap; credentials, transport policy, retries, and persistence remain inside that adapter rather than this local sink.

Adapters return `0` after the transport accepts the notification, `1` for a recoverable transport failure or timeout, `2` for malformed input or configuration, and `3` for a permanent transport refusal such as failed authentication. Callers must treat adapter failure as fail-open for their own work.

## Adapters

| Adapter | Transport | Configuration |
|---|---|---|
| `scripts/notify-sink` | Local: a cmux notification, else a macOS notification, else the terminal | None; it holds no credentials |
| `launchd-kit/discord-notify.sh` | A Discord webhook | `notify.json`: the channel `--channel <name>` names, else the one `NOTIFY_CHANNEL` names, else `default` |
| `launchd-kit/notify-owner.sh` | The owner's blocking or FYI ping, delivered through `discord-notify.sh` | `notify.json`, channel `owner` |
| `launchd-kit/hands-on-digest-run.sh` | The daily digest's webhook, handed to the digest job | `notify.json`, channel `default` |

The Discord adapters take flags and a body on standard input rather than the canonical JSON payload; their contract is `launchd-kit/discord-notify.md`.

## Configuration: notify.json

One selected file configures every adapter that needs a credential: `notify.json` in `harness-core` first, then in the old `claude-toolkit` folder as a per-file fallback for one release. Both folders live beneath `$XDG_CONFIG_HOME` when it is an absolute path, else `~/.config`; a relative `XDG_CONFIG_HOME` is ignored. This follows the same folder order as `skills/_lib/overrides.py`, but a `harness-core` path that is not a searchable directory refuses with exit `2` in the shell adapters, where `overrides.py` treats it as absent. The first present file decides, even if unreadable or invalid; the adapters never merge the files or replace a broken first file with the old copy. Adapters read the file as JSON data. No adapter sources or executes a configuration file.

```json
{
  "channels": {
    "owner": {"webhook": "op://Vault/Owner webhook/url", "mention": "123456789012345678"},
    "default": {"webhook": "op://Vault/Automation webhook/url"}
  },
  "desktop_fallback": false
}
```

- The file holds exactly one JSON object, with the keys `channels` and `desktop_fallback`. Any other key is refused.
- `channels` maps a channel name to an object with a required `webhook` and an optional `mention`, and no other key. Every channel is checked on every read, not only the one asked for: one malformed channel refuses the whole file.
- `webhook` is a literal `https://` URL (printable ASCII, no spaces) or an `op://` 1Password reference, and an `op://` reference needs `OP_CONNECT_HOST` before `discord-notify.sh` resolves it through the Connect resolver, then the bounded `op read`.
- `mention` is the numeric Discord user id, written as a string of 15 to 25 digits. A JSON number is refused, because it can lose digits. Only the owner notifier uses it.
- `desktop_fallback` is `true` or `false`, default `false`. It is validated and reserved: no Discord adapter has a desktop fallback, so it changes nothing yet. A caller that wants a local notification runs `scripts/notify-sink` itself.

Channel choice: the owner notifier always reads `owner`, and the digest reads `default`. `discord-notify.sh` reads the channel its `--channel <name>` flag names, else the one the `NOTIFY_CHANNEL` environment variable names, else `default`. `lk_notify` in `launchd-kit/lib.sh` passes no flags, so a wrapper that posts through it picks its channel by exporting `NOTIFY_CHANNEL`.

Precedence: an exported `NOTIFY_OWNER_WEBHOOK_URL` (owner notifier; the old name `NEEDS_ANDREW_WEBHOOK_URL` is read for one release) or `DISCORD_WEBHOOK_URL` (`discord-notify.sh` and the digest) wins; then `notify.json`. A present `notify.json` is the whole configuration. A file that breaks the schema, or that cannot be read, exits `2` with `notify_config_invalid: invalid notify configuration <path>: <reason>`, where the reason names keys but never a value (an unreadable file says `is not readable`). A missing channel exits `2` too (`notify_channel_missing` from `discord-notify.sh`; the owner notifier reports `webhook_unconfigured`). Neither falls back to another source.

Legacy env files, for one release: while `notify.json` is absent, each adapter reads the env file it used before (`$NOTIFY_OWNER_ENV_FILE`, default `~/.claude/secrets/needs-andrew.env`, an unchanged live file, for the owner notifier; `$WEBHOOK_ENV_FILE`, default `~/.claude/secrets/dependabot-sweep.env`, for the others) as data and prints one deprecation line to standard error. Only `[export ]DISCORD_WEBHOOK_URL=VALUE` and `[export ]OWNER_DISCORD_ID=VALUE` lines count (the old key `ANDREW_DISCORD_ID` too; the new key wins). VALUE is bare, or wholly inside one pair of single quotes, or wholly inside one pair of double quotes holding no `$`, backtick or backslash; spaces and a `#` comment may follow. Every other line, including any other variable, is ignored, and nothing in the file is executed or expanded. With no webhook from any source, the owner notifier exits `2` and `discord-notify.sh` exits `1`.
