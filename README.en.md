<div align="center">

<img src="docs/images/logo.svg" width="88" height="88" alt="Tokenbook logo">

# Tokenbook

**The ledger for your AI subscriptions. What you spent, what's left, what expires soon, and what you can claim for free today — on one screen.**

Local · Read-only · Never makes up numbers · Zero dependencies

[![Check](https://github.com/AxsPlayer/tokenbook/actions/workflows/check.yml/badge.svg)](https://github.com/AxsPlayer/tokenbook/actions/workflows/check.yml)
![Python](https://img.shields.io/badge/Python-3.9%2B-3776AB?logo=python&logoColor=white)
![Runtime](https://img.shields.io/badge/runtime-stdlib%20only-2ea043)
![Collector](https://img.shields.io/badge/collector-macOS-111111?logo=apple&logoColor=white)
[![License](https://img.shields.io/badge/license-MIT-D41F35)](LICENSE)
[![Stars](https://img.shields.io/github/stars/AxsPlayer/tokenbook?style=social)](https://github.com/AxsPlayer/tokenbook/stargazers)

[中文](README.md) · **English**

[Quick start](#-quick-start) · [Pages](#-four-pages) · [Principles](#-principles) · [Collection](#-collection) · [Docs](#-docs) · [Contributing](#-contributing)

</div>

<br>

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/images/overview-dark.png">
    <img src="docs/images/overview-light.png" alt="Tokenbook Ledger page: monthly spend, history and per-product quota" width="100%">
  </picture>
</p>
<p align="center"><sub>The Ledger page, running on the example ledger shipped with the repo. The UI is in Chinese. Full-length shots: <a href="docs/images/overview-light-full.png">light</a> · <a href="docs/images/overview-dark-full.png">dark</a></sub></p>

---

## 💡 Why

The more AI subscriptions you have, the harder three questions get:

| | Question | Reality |
|:-:|---|---|
| ⏳ | **How much is left, and when does it expire?** | Quotas live in a dozen dashboards, and the one about to expire is always the one you notice last |
| 💸 | **What did this month actually cost, and on what?** | Invoices are scattered, and annual plans hide the real monthly number |
| 🔌 | **Which of my tools actually works?** | A CLI on your PATH and a key in a file is not the same as a call that goes through |

Tokenbook is not another chat UI. It is a **ledger**: read-only, verifiable, and unwilling to invent numbers.

## ✨ Highlights

- **One-screen ledger**: actual spend this month, original-currency breakdown, a 12-month trend and a 30-day expiry radar. Annual plans are amortized monthly.
- **Free-credit checklist**: the daily and monthly freebies from a dozen vendors. Which ones to claim today, what they are worth, what the catch is, and whether you already did.
- **Only what works counts**: one-click live tests for local CLI / API / MCP routes. Nothing is marked as working until a call goes through. Exports a Skills bundle.
- **Visible scheduled jobs**: did the collector run, when did it last succeed, which step failed. The failure count sits in the sidebar.
- **Zero dependencies**: Python standard library only. `python3 server.py` and you're done.
- **Privacy first**: binds to `127.0.0.1` only, and uploads no cookies, sessions, keys or ledger data.

## 🧭 Four pages

| Sidebar | What it does | Route |
|:-:|---|---|
| **总账 Ledger** | Monthly spend and breakdown, history, accounts about to expire or reset, per-product quota curves | `#/overview` (home) |
| **福利 Freebies** | Free daily / monthly credits: what to claim today, value, requirements, claimed or not | `#/free` |
| **模型 Models** | Industry benchmarks by capability (only with a public source), plus your connected CLI / API / MCP and live tests | `#/models` |
| **任务 Jobs** | Whether scheduled collection ran, last success, and where it failed (reads launchd and run logs) | `#/schedule` |

<table>
  <tr>
    <td width="50%">
      <picture>
        <source media="(prefers-color-scheme: dark)" srcset="docs/images/free-dark.png">
        <img src="docs/images/free-light.png" alt="Freebies page">
      </picture>
      <p align="center"><b>Freebies</b> · only items with an explicit price are converted to money</p>
    </td>
    <td width="50%">
      <picture>
        <source media="(prefers-color-scheme: dark)" srcset="docs/images/overview-dark.png">
        <img src="docs/images/overview-light.png" alt="Ledger page">
      </picture>
      <p align="center"><b>Ledger</b> · light, dark, and follow-system themes</p>
    </td>
  </tr>
</table>

<p align="center"><sub>The Models and Schedule pages read this machine's runtime (live channel tests, launchd jobs); there is no example data for them, so they are not shown.</sub></p>

There is also a settings page (`#/settings`: ledger path, display name, product setup) and a five-step onboarding guide (`#/welcome`: your name → ledger → products → sign-in → first run). Legacy routes such as `#/billing`, `#/skills`, `#/software`, `#/apis` and `#/compare` redirect automatically.

## 🚀 Quick start

All you need is **Python 3.9+**. No packages to install:

```bash
git clone https://github.com/AxsPlayer/tokenbook.git
cd tokenbook
python3 server.py
```

Open <http://127.0.0.1:8770/>. The port is fixed at **8770** (loopback only). If it is taken, the server exits with an error naming the process and pid holding it — it will not silently pick another port, so addresses written elsewhere keep working. To change it deliberately: `python3 server.py --port 8771`.

> [!NOTE]
> **The first run reads the example ledger in the repo**, and the page says so at the top. That is expected, not a broken install — the very next step replaces it with your own.

### Create your own ledger

The first visit lands on the setup guide. **Step one asks what to call you** — the name is written only to the local config (`~/.config/tokenbook/config.json`, mode 600) and used for the sidebar avatar and the ledger's owner line. There is no default, and nobody's name is pre-filled.

Step two creates the ledger: the location defaults to `~/Documents/tokenbook-ledger`, and you can point it at iCloud, an external drive or anywhere else. One click and the workbench writes the ledger skeleton there, records who owns it (your name, local account, machine) and starts reading it immediately — no terminal, no restart.

Pick products next, and the matching accounts appear in the ledger right away (balances "unverified" until the first collection round).

The same thing from the command line:

```bash
python3 tools/setup.py                    # interactive wizard: ledger dir, products, config (additive only)
python3 tools/init_ledger.py              # create the ledger skeleton (balances start as "unverified")
python3 tools/collector/collect.py --only openrouter,workbuddy --no-shot  # one collection round to confirm access
```

> [!IMPORTANT]
> The workbench itself is cross-platform. **Automatic collection and autostart have only been verified on macOS.** Without collection you can still enter data by hand or read an existing ledger.

## 🧱 Principles

| Principle | In practice |
|---|---|
| **No uploads** | No cookies, sessions, keys or ledger data leave your machine; the server binds to `127.0.0.1` |
| **No invented numbers** | Unverified balances say "unverified". If the ledger can't be read, the API returns 503 and the page says so, and **deliberately does not show the last known numbers**: a stale quota is more likely to make you pay by mistake than no quota at all |
| **Hands off your subscriptions** | No renewals, no routing changes, no "reset" clicks. "Request access" only appends a to-do to the local `requests.json` |
| **Hands off models** | No model downloads, no disk scans, no weights loaded |

## 🗂 Where data lives

The ledger is kept apart from the code by default. The data directory is resolved in this order (see [`tools/data_path.py`](tools/data_path.py)):

1. `--data-dir /path`
2. The `MODEL_DATA_DIR` environment variable
3. `data_dir` in `~/.config/tokenbook/config.json` (user-level config, outside the repo)
4. The repo's `data/` folder (**example ledger**, used for the first run and CI)

Creating a ledger also writes a `.tokenbook.json` marker: it records who built the ledger (user + hostname). Lose the config and the directory still knows its owner; a ledger copied from a colleague shows its real owner in the UI instead of passing for yours.

The same config directory holds what only you can know: `monthly-costs.json` (what you actually pay), `claims.json` (which freebies you claimed), and `schedule-meta.json` (your project and job names for the jobs page — `python3 tools/schedule_meta.py --init` writes a template from the jobs on this machine). **No one's project names live in the repo**: those belong to the machine, not to the code.

What each of the seven files holds, the unverified rules, and fallback behaviour: [`docs/data-format.md`](docs/data-format.md).

## 🛰 Collection

Balances are read on your machine: read-only, nothing sent back, and no data leaves the computer. It uses the Chrome you already have to open each product's quota page; you log in once by hand, and the session is reused from then on.

When a value can't be read it stays "unverified" — nothing is guessed and last round's number is never reused. You can also skip collection entirely, enter balances by hand, or point the workbench at an existing ledger.

Adding an account, the long-running service and scheduling (launchd, time zones, catch-up runs): [`docs/operations.md`](docs/operations.md).

## ✅ Checks

```bash
bash tools/check.sh   # needs Node 20+ (just the node binary, no npm packages)
```

Six steps, any failure exits non-zero:

1. `build_canonical.py --check`: `canonical.json` must match `snapshot.json`
2. `validate_data.py`: fields, types, enums, unique IDs, cross-file references, dates and time zones
3. `unittest`: extraction-rule and wizard unit tests
4. `test_server.py`: Host / Origin / Content-Type guards, path escapes, write de-duplication, degraded mode
5. `validate_ui.js`: page rendering and key copy assertions (including legacy redirects)
6. `test_run_daily.sh`: collection gating, run in a fake repo without opening a browser

## 🔒 Privacy

- Binds to `127.0.0.1` only; `POST` additionally requires same-origin and `Content-Type: application/json`.
- The collector only reads pages from sessions you are already signed into, locally, and uploads no credentials.
- No cloud sync, and none is planned in the current design.
- Before committing, make sure no ledger, account list or real payments slip in — they no longer live in the code tree.

## 📦 Releasing

The public repo carries a **snapshot history**: each release is a single commit with no development commits behind it. Work happens on a separate private line, where commits are cheap and experiments are free, and only what is ready gets published. The cost is that this history cannot be matched up, so external PRs do not apply — changes have to be carried back by hand. Releases go through `tools/publish.sh`:

```bash
bash tools/publish.sh 0.1.5                 # bump version → push dev → snapshot → push public → create release
bash tools/publish.sh 0.1.5 --dry-run       # pre-flight checks only, writes and pushes nothing
bash tools/publish.sh 0.1.5 --fresh-history # drop public history, start from a new root commit and force push
```

Two gates run in sequence, and either one aborts without pushing: sanitizing (`tools/sanitize_public.py`), then `tools/check.sh` — the same checks anyone gets after cloning. The snapshot has things removed, so the tests must still be green; otherwise the public CI goes red immediately.

`--fresh-history` is only for "the last release leaked something": a new commit does not cover an old one, so you rebuild the root and force push to get the old commit out of the public repo. The cost is a fresh public history from that point on, tags included.

### Private list

Services you use locally but that should not appear in the public repo (say a relay that is only yours, or some traffic-plan dashboard) get stripped at release time: from the collection catalog, learned rules, parsing functions and the skills table, plus the tests that only cover those rules, with brand names in comments replaced by neutral wording. **The development repo keeps them as-is** — deleting them would mean cutting off the tools you actually use just to open-source the code.

The list lives outside the repo; the script mentions no names itself, it only strips what the list says:

`~/.config/tokenbook/private-services.json` (override the path with `TOKENBOOK_PRIVATE_SERVICES`)

```json
{
  "denied_ids": ["example-relay", "example-relay-api"],
  "denied_funcs": ["rule_example_relay"],
  "denied_tokens": ["example-relay", "example-relay-api"],
  "comment_replacements": [
    ["ExampleRelay 掉登录", "中转站掉登录"]
  ]
}
```

| Field | Purpose |
|---|---|
| `denied_ids` | Entries in the catalog and skills table to delete wholesale, matched by id / url |
| `denied_funcs` | Dedicated parsing functions in `collector/rules.py`, removed together with their mapping line |
| `denied_tokens` | Strings scanned across the whole tree (case-insensitive); one leftover aborts the release |
| `comment_replacements` | Names used as examples in comments, replaced with neutral wording |

Write `{}` if you have nothing to strip. A missing list aborts the release: better to ship nothing than to ship what should not be public.

## 📁 Layout

```text
server.py             HTTP server and all read-only APIs (Python stdlib only)
web/                  Frontend: app.js routing/state, operate.js pages, offers.js freebies, schedule.js jobs
tools/
  collector/          Collector: catalog.json list, rules.py rules, collect.py scheduler
  setup.py            Setup wizard
  init_ledger.py      Ledger skeleton
  schedule_meta.py    Project and job names for the jobs page (local config)
  check.sh            Full check
  publish.sh          Release to the public repo (snapshot + sanitize + check gate)
  sanitize_public.py  Strip entries listed in the local private list, then self-check
  healthcheck.py      Daily health check
  build_canonical.py  Derived model table
  validate_data.py    Ledger validation
data/                 Example ledger (anonymized)
docs/                 Operations, data format, API docs and screenshots
```

## 📚 Docs

- [Data format and directory resolution](docs/data-format.md)
- [Service and scheduled collection (launchd / time zones / catch-up)](docs/operations.md)
- [HTTP API](docs/api.md)
- [Collector](tools/collector/README.md)
- [Security](SECURITY.md)

## 🤝 Contributing

Issues and pull requests are welcome; there is no extra process.

- Run `bash tools/check.sh` before you change anything.
- When adding a product, update both `catalog.json` and `rules.py`; the tests fail if they disagree.

> [!WARNING]
> This is a personal project that evolves with its author's needs. Ledger fields and APIs may change, so back up your ledger directory before upgrading.

## 📄 License

[MIT](LICENSE) © 2026 Kexi

<div align="center">
<br>
<sub>If Tokenbook ever catches a subscription you forgot to cancel, a ⭐ is appreciated.</sub>
</div>
