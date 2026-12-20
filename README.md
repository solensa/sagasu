# Sagasu 探す

Sagasu searches Facebook Marketplace, Gumtree and eBay every morning for the second-hand furniture you're after. It sends you one alert at 08:00 with a photo-led report you can scroll on your phone.

- **Searches:** every product in `config.yaml`, within 30 km of each of your areas.
- **Matching:** on keywords. Each product has "must" words, "nice to have" words that move a listing up the report, and "exclude" words that drop it.
- **Per-product search settings** (Searches tab, tap a product): min and max price, condition (like new / good or better / any), size (max height, width range), wanted and avoided materials, styles and brands (typed in, comma separated), and which areas and radius. Each product has its own; nothing is shared. Price goes into the Facebook, Gumtree and eBay searches; condition into Facebook's and eBay's (Gumtree has no condition filter, so it's read from the ad); size is read from the ad (ads with no measurements are kept, lower down). Up to 3 wanted words get their own search ("oak ladder shelf") next to the plain one, plus eBay's own Brand / Material / Style boxes; avoid words hide ads that mention them ("solid oak, not MDF" doesn't count as MDF). After 20 swipes on a product, its page suggests settings from your likes and nopes (e.g. "Every ladder shelf you liked was £45 or less"); nothing changes unless you tap one.
- **Cleaning up:** duplicates across sites, listings you dismissed and anything already shown are removed. Price drops are flagged.
- **Details:** dimensions, condition issues and brand are read from each description. When a brand is named, the asking price is compared with the current retail price.
- **Phone report:** Today, Shortlist and Searches tabs. Shortlist and Dismiss sync back to the Mac. Swipe a find right to like it (it goes on your Shortlist) or left for nope, or tap ★ / ✕ (↺ Undo brings it back); liked finds stay on the Today page every day. Sagasu also learns what you like the **look** of, separately for each product and across all areas: each find's first photo gets a fingerprint from a CLIP image model (free, runs on the Mac, about 350 MB downloaded on the first run), and finds that look like your likes move up. When few of a product's finds look like a good match, Sagasu searches deeper for it (more Facebook scrolling, the next eBay pages). Settings are under `photos:` in `config.yaml`. **Match mode** shows one find at a time, full screen (on a computer: ← → keys, Backspace to undo). Searches you add or remove on the phone are picked up the next morning.

## How it runs

```
07:30  Mac (launchd) ── sagasu run ──► eBay API, Gumtree pages, Facebook Marketplace pages
                         │  match, de-duplicate, read details, price check
                         ▼
       Cloudflare Worker (free) ◄── photos + report     08:00 ntfy alert ──► phone
                         ▲
                 phone: Shortlist / Dismiss / Searches
```

The collector has to run on your Mac. Facebook and Gumtree block cloud servers but load normally from a home connection.

## Setup (about 30 minutes, once)

You need a Mac with Python 3.11 or newer (macOS's built-in Python 3.9 is too old: install 3.12 from [python.org](https://www.python.org/downloads/macos/)), Node.js and Google Chrome.

### 1. Get the code and install it

```bash
cd ~   # not inside Documents, Desktop or Downloads: macOS blocks the 07:30 run there
git clone https://github.com/solensa/sagasu.git
cd sagasu
./scripts/install_mac.sh
sudo pmset repeat wakeorpoweron MTWRFSU 07:25:00   # wakes the Mac before each run
```

This creates `.env` from `.env.example` and schedules the run for 07:30 every day. To update later, run `git pull`: the next run uses the new code, with no reinstall. Re-run the install script only if `pyproject.toml` changed.

### 2. eBay keys (free)

1. Sign in at [developer.ebay.com](https://developer.ebay.com/) with your eBay account and create an application keyset.
2. Under **Production**, eBay asks about "Marketplace account deletion" notifications. Choose the exemption, because Sagasu stores no eBay user data.
3. Copy the **App ID** to `EBAY_CLIENT_ID` and the **Cert ID** to `EBAY_CLIENT_SECRET` in `.env`.

### 3. The phone report (free Cloudflare account)

```bash
./scripts/setup_cloudflare.sh
```

This opens a browser to sign in to Cloudflare, then creates the database and the Worker. Photos go in Cloudflare's R2 storage if your account has it switched on, otherwise in the database. Either works, and you can skip R2. Photos older than 30 days are deleted every night unless they are on your Shortlist. If the script stops partway, fix the problem it names and run it again: it reuses whatever it already made. It also writes `SAGASU_WORKER_URL` and `SAGASU_TOKEN` into `.env`. Open the printed address on your phone and enter the access key once. In Chrome, use **Add to Home screen** so it opens like an app.

### 4. The 08:00 alert (free)

1. Install **ntfy** from the Play Store.
2. Subscribe to a long, random topic name, for example `sagasu-7f3k2q9x`. Anyone who knows the name can read the alerts.
3. Put the same name in `NTFY_TOPIC` in `.env`.

### 5. Retail price check (optional, paid)

To compare brand-named listings with today's retail price, run `ant auth login` once, or put an API key from [platform.claude.com](https://platform.claude.com/) in `ANTHROPIC_API_KEY`.

- It runs only for listings that name a current brand and aren't in your own price table.
- It's capped at 8 lookups a day, and each result is cached for 30 days.
- Turn it off with `retail.claude_lookup.enabled: false` in `config.yaml`.

### 6. First run

Watch the first run so you can see what each site shows:

```bash
./sagasu run --show-browser --now
```

At the end it prints how many listings each site returned. A site with 0 results or an error needs a look, because its page layout may differ from what the code expects.

### 7. Facebook login fallback (optional)

Sagasu searches Facebook logged out. If that returns fewer than 5 listings, it can retry once with your own account:

```bash
./sagasu facebook-login
```

This opens a browser window. Sign in, then press Enter in the terminal. The login is kept in `~/.sagasu/profiles/facebook-account` and is used only for that fallback.

## Day to day

- **Change what it looks for:** use the Searches tab, or edit `config.yaml` for finer control over must, nice-to-have and exclude words.
- **Retail price table:** add products that keep turning up under `retail.table` in `config.yaml`. This is free and exact.
- **Logs:** `~/.sagasu/sagasu.log`. Each day's report is also saved as a file in `~/.sagasu/reports/`, which you can open offline.
- **Run it now:** `./sagasu run --now`
- **See the page with sample data:** `./sagasu demo`

## Things to know

- **Facebook's terms:** automated access to Facebook breaks its terms of use. Sagasu keeps it light: one slow pass a day, reading only search results and item pages, never messaging anyone. There is still some risk to an account used for the fallback.
- **Site changes:** Facebook and Gumtree change their pages without notice. When one stops returning results, the alert says which site failed. The code to fix is in `src/sagasu/adapters/`.
- **Keyword limits:** vague titles like "wooden shelf" can slip past, and the London radius covers a lot of listings. Tune the exclude words in the first week.
- **Distances:** distances come from the town or postcode district a listing gives, so they're approximate.
- **Costs:** everything is on free tiers apart from the optional retail price check, which costs pennies a day.

## Development

```bash
.venv/bin/pip install '.[dev]' && PYTHONPATH=src .venv/bin/pytest -q
cd worker && npm install && npx wrangler d1 execute sagasu --local --file=schema.sql && npx wrangler dev
```

| Path | What it does |
|---|---|
| `src/sagasu/pipeline.py` | The morning run: collect, match, store, de-duplicate, read details, rank |
| `src/sagasu/adapters/` | One file per marketplace |
| `src/sagasu/matcher.py`, `extract.py`, `retail.py`, `geo.py`, `dedupe.py` | Matching, details, price check, distance, duplicates |
| `src/sagasu/app.html` | The phone page. The Worker serves it, and the Mac's offline copy embeds the day's data in it |
| `worker/` | Cloudflare Worker, D1 schema and photo store |
