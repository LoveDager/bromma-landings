# Bromma landings

Watches Stockholm Bromma Airport (ESSB) from public ADS-B data and posts each detected landing to the owner's chat through a signed webhook.

This repository is public so the watcher can run continuously on free standard `ubuntu-latest` GitHub Actions runners.

## What it does

`watcher.py` polls [adsb.lol](https://api.adsb.lol/v2/point/59.3544/17.9417/10) about every 18 seconds for aircraft within 10 nm of Bromma (`59.3544, 17.9417`). A landing is recorded when an identified aircraft:

1. Approaches within 5 nm, at or below 3000 ft AGL, while descending.
2. Then is on the ground, or very low and slow (≤ 200 ft AGL and ≤ 50 kt), within 1.5 nm.
3. Did not go around (a climb cancels the armed approach).

Each ICAO type code is mapped to a plain name. The operator is derived from the callsign prefix. Barometric altitude is corrected with Bromma QNH from the ESSB METAR.

When a landing is detected, the watcher looks up the callsign at [adsbdb](https://api.adsbdb.com/v0/callsign/NYX805) with a 5 second timeout. The departure airport is added only when the route destination ICAO is `ESSB`. The place name is the origin municipality, or the airport name if municipality is missing, plus the IATA code in parentheses when present. Failed, missing, or mismatched routes are omitted. Results are cached per callsign for the current run. Known operator names always win over adsbdb airline names.

The chat line looks like:

```text
15:27 BMA landing: NYX805 from Visby (VBY), ATR 42-500, ES-NTA, Nyxair
```

The webhook body is JSON with `line`, `callsign`, `reg`, `type`, `operator`, `time`, and `from`. Requests are signed Stripe-style:

```text
X-Bromma-Signature: t=<unix>,v1=<hex HMAC-SHA256 of "{t}.{body}">
```

The HMAC key is the UTF-8 bytes of the `WEBHOOK_SECRET` environment variable. The secret is never logged.

`--dry-run` prints detected landings and does not POST the webhook or write the live landing logs.

## Registration override table

Most flights use the ADS-B type code and the callsign operator map. These registrations override both:

| Registration | Type | Operator |
| --- | --- | --- |
| OY-FSG | Saab 2000 | Frost Air for Skåne Aviation |

OY-FSG is a Saab 2000 even when the feed reports another type such as `F2TH`.

## How the 24/7 Actions setup works

GitHub-hosted jobs stop at 6 hours, and scheduled workflows are often late. Coverage is kept continuous like this:

1. **Long job.** `.github/workflows/watcher.yml` runs the watcher for 5 h 50 min (`--duration 21000`), then exits cleanly, leaving a few minutes before the 6-hour cap.
2. **One watcher at a time.** The workflow uses concurrency group `bromma-landing-watcher` with `cancel-in-progress: false`. A new run waits; it does not kill the job already polling. The default queue keeps at most one pending run, so a late cron replaces a stale pending run instead of stacking hours of duplicate jobs.
3. **Self-handoff.** After the watcher has stayed up for about 90 seconds, the job calls `gh workflow run watcher.yml` with `GITHUB_TOKEN` (`actions: write`). `workflow_dispatch` from `GITHUB_TOKEN` is allowed to start a new run. That successor sits pending until the current job finishes, then starts immediately. The overlap is queued handoff, not two live watchers, so the same landing is not posted twice by two processes.
4. **Cron safety net.** The workflow is also scheduled every 20 minutes. If the chain breaks, the next cron starts a watcher. Worst-case gap is the cron interval plus GitHub's usual schedule delay, not a multi-hour hole.
5. **Dedupe across runs.** Detector state (`tracks`, `alerted`, `pending`, `outbox`) is stored in `.watcher-state/state.json`. Each job restores the latest `actions/cache` snapshot (`restore-keys: bromma-watcher-state-`). If the cache is empty, it falls back to the latest `bromma-watcher-state-*` artifact. State is saved to a new cache key about every 10 minutes, and again at the end of the job, because cache entries are immutable. The 30-minute per-hex dedupe therefore survives handoff, overlap of queued jobs, and most crashes.
6. **Keepalive.** GitHub disables scheduled workflows in a public repo after 60 days without repository activity. `.github/workflows/keepalive.yml` runs weekly and, only if the last commit is at least 45 days old, pushes a timestamp commit. That is repository activity; a workflow run alone is not enough.

The live workflow runs only on the default branch. Tests run on every push and pull request and never send a webhook.

## How to start it

The workflow file has to be on the default branch before `schedule` or `workflow_dispatch` can start it.

1. Merge the pull request into `main`.
2. Confirm the repository Actions secret `WEBHOOK_SECRET` is set. The watcher uses those bytes as the HMAC key.
3. Start the first run by hand: **Actions → Bromma landing watcher → Run workflow**, or:

   ```bash
   gh workflow run watcher.yml --ref main
   ```

4. After that first dispatch, the job queues its own successor. Cron remains the backup.

Do not start a second live run while one is already watching; concurrency will queue it, but the intended start is a single dispatch.

## How to stop it

Stopping has to break both the running job and the queued successor:

1. **Disable** the **Bromma landing watcher** workflow (Actions → Bromma landing watcher → Disable workflow). Disabling stops new cron and dispatch runs. It does not cancel a job that is already running.
2. **Cancel** the in-progress watcher run and any pending successor.
3. Leave **Keepalive** enabled if you still want the cron to remain eligible later. Disable it too if the repository should go fully idle.

To start again, enable **Bromma landing watcher** and dispatch it once.

Canceling only the running job is not enough: the pending successor will start.

## Local use

```bash
python3 -m unittest test_watcher.py -v
python3 watcher.py --dry-run --once
WEBHOOK_SECRET=... python3 watcher.py
```

`--dry-run` never POSTs. A live local run needs `WEBHOOK_SECRET` and will ping the chat for each detected landing.

## Limits

- Standard GitHub-hosted runners only; no paid services.
- ADS-B coverage and the public adsb.lol API can miss an aircraft or lag. The detector is conservative: short final at speed is not treated as a landing, and Arlanda traffic is ignored.
- Route data from adsbdb can be missing or stale. The watcher uses the origin only when the reported destination is ESSB, and otherwise posts the landing without a departure airport.
- A landing that happens entirely inside a brief runner handoff can be missed if the successor restores state after the aircraft is already parked. The queued successor is meant to keep that gap to runner start-up time, typically well under a minute.
