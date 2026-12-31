# Dagda

A local life tracker. You type what happened in plain English ("had porridge and a coffee,
ran 5k"), and a local LLM (llama.cpp) turns it into updates across your trackers: meals,
exercise, steps, calendar, inventory, meal plans and chores. Everything runs on your own
network.

> **Status:** Phase 5 of a fifteen-phase roadmap is done; Phase 6 (body tracking) is under
> way. The log box, the job queue and worker, the LLM loop, clarifying questions, the Gym
> tracker (with Strong CSV import), Out and about, Meals with recipes, the Activity page,
> History with undo, outside access through Pangolin, the device API and ntfy alerts work.

## How it works

1. You type into the log bar at the top of the dashboard (the pen key sends it,
   Enter starts a new line). Dagda saves an **Entry** and queues an **analyse** job. You stay
   where you are: the bar clears and the entry appears in the chat above it (step 6).
2. The worker (`manage.py run_worker`) asks the LLM to split the entry into small **tasks**,
   one tracker each, marked *change* or *ask*, with any dependencies between them.
3. Each task runs as its own job with only its tracker's tools. A task that depends on another
   waits until that one is done and sees its result.
4. Tool errors go back to the model so it can correct itself. If llama.cpp can't be reached,
   the job is retried later (30 s, 2 min, 10 min) and carries on where it stopped.
5. If a task needs a detail only you know, it calls `ask_user`. That task pauses (status
   *needs input*), the question appears in the chat and on the entry page, answered
   on either, and the bell and the Chat key show a count. Your answer goes back into the same
   conversation and the task carries on. Dismissing a question finishes the task with
   whatever it had already recorded. Other tasks from the entry carry on meanwhile; ones
   that depend on the paused task wait. A task can ask at most 3 questions. Dagda asks
   rather than guessing portions, workout numbers and the nutrition of pre-made food.
   Its answer buttons are your own earlier answers for the same thing (up to 3 past runs
   or portions, say), plus "Use your best estimate" and a box for any answer. Gym
   never guesses, so its last button is "Leave it blank" instead. An estimate picked
   on Out and about is marked with a ~.
   Meals won't log a weight in grams, and Gym and Out and about won't log without a
   number, unless the entry, what you said when asked what you meant, or an answer has
   one (times and dates don't count), so nothing can be guessed silently.
   brigit learns from answers, so it doesn't ask the same thing twice. When an answer
   says what a phrase always means ("the bike" is the stationary bike at the gym, "my
   usual bowl" is 350 g, "napped" is a nap), brigit keeps it as a note (the `remember`
   tool, or a `learned` list when it re-reads an entry you explained). A note's phrase
   must be from your message, and any number in it must be one you typed. Only Meals
   and Water notes may hold amounts: Gym and the body trackers keep names only.
   Python finds the notes whose phrase is in a new entry (case, plurals, small typos
   and filler words forgiven) and adds just those to brigit's prompts. A note's number
   counts as one you gave, so the guards above accept it. A note in Water that gives a
   container's size fills in the size in Settings instead. Each new note shows in the
   bell with a Forget key. Settings → brigit → **What brigit knows** (`/brigit/notes/`)
   lists them all to edit, forget or add by hand, and an entry's page lists the notes
   it used.
6. The entry page shows each task, its result and the tool calls it made, and updates
   itself while Dagda works (as does the dashboard). Records created from an entry link
   back to it.
   The log bar's **Chat** key slides up the conversation above it (`journal/chat.py`), on
   every page: what you typed, the step brigit is on, its replies with what they saved,
   every question (a task's, the watch's, the calendar's, and rules brigit suggests) and
   your answers, in the order they were said. Questions are answered or skipped right
   there; while any wait, a key in its corner steps through them. Scrolling up loads
   earlier messages. It is built from the entries, so it goes back to the first one and
   works with `LLM_CONVERSATION` on or off.
   The bell's drawer lists alerts only. Its number counts them and the questions that
   wait, and a key in it opens the chat on those. Both keep up through one poll
   (`/bell/`, every 3 s while brigit works, else 8 s).
7. The History page is a timeline of every entry with what it added, filterable to the
   ones that need input, failed or were undone. **Undo** removes what the entry
   added (meal items, sets, and any meal, dish or workout left empty) and stops its
   unfinished tasks; **Re-run** does the same, then reads the entry again from the start.
   Both keys flip to Confirm / Cancel and say what will go before doing it. Changes an entry made to older records (a
   correction, a moved event, a deletion) are put back too: the tool saves how the record
   looked first (journal.revisions), and the entry page lists them as "Changed: …". Tasks read dates like "this morning"
   from when the entry was typed, so a re-run days later still lands on the right day.
   While an entry is still running, the entry page's **Stop this entry** card has
   **Cancel entry**, which stops everything and removes all it logged, and a **Stop task**
   key for each unfinished task, which stops one
   task, removes only what that task logged, skips tasks that wait on it and lets the rest
   carry on. A stopped task gets a **Restart task** key there, which runs it again from the
   start and brings back any task skipped behind it. If brigit is mid-call, the worker hangs up within a second, which makes
   llama.cpp drop the request and free its slot.
8. A Dagda day runs 5am to 5am, so a 1am snack or a late gym session counts to the
   evening before: meals' days, the dashboard, week drums, heatmaps, days-since, history,
   alerts and brigit's "today" all agree. Settings → You → **Day starts at 5am** switches
   it back to midnight. Code that needs "which day" uses `dagda/days.py`
   (`days.today()`, `days.day_of(moment)`, `days.bounds(day)`), never `localdate()`.

## Requirements

- Python 3.12 or newer
- [uv](https://docs.astral.sh/uv/) for dependencies (`pip install uv`, or see its docs)

## Quick start (development)

```bash
uv sync                          # create .venv and install pinned dependencies
cp .env.example .env             # then set DAGDA_SECRET_KEY (see below)
uv run python manage.py migrate
uv run python manage.py createsuperuser
uv run python manage.py runserver 0.0.0.0:8000
uv run python manage.py run_worker   # in a second terminal
```

Generate a secret key with:

```bash
uv run python -c "from django.core.management.utils import get_random_secret_key as k; print(k())"
```

Every page needs a login, apart from `/login/` and the `/healthz` health check.

## Configuration

All settings come from environment variables. In development they can live in a
git-ignored `.env` file next to `manage.py`.

| Variable | Default | Notes |
| --- | --- | --- |
| `DAGDA_SECRET_KEY` | none, required | Long random string. Never commit it. |
| `DAGDA_DEBUG` | `false` | Turn on only for local development. |
| `DAGDA_ALLOWED_HOSTS` | `localhost,127.0.0.1` | Comma-separated, e.g. `coeus.lan`. |
| `DAGDA_CSRF_TRUSTED_ORIGINS` | empty | Full origins, e.g. `http://coeus.lan:8000`. |
| `DAGDA_PUBLIC_URL` | empty | The `https://` address Pangolin serves, e.g. `https://dagda.paperfox.uk`. Adds it to the two lists above and trusts the proxy's HTTPS header. Dagda won't start with it set and `DAGDA_DEBUG` on. |
| `DAGDA_BEHIND_PROXY` | on with a public URL | Trust `X-Forwarded-Proto` / `X-Forwarded-For` from the proxy. |
| `DAGDA_PROXY_IPS` | empty | The proxy's address(es), e.g. esus (the VM that runs Newt). Forwarded headers from anywhere else are dropped. Empty trusts every caller. |
| `DAGDA_SECURE_COOKIES` | `false` | Cookies are already Secure on every HTTPS visit; `true` forces them on plain http too (the LAN address then can't log in). |
| `DAGDA_SESSION_DAYS` | `30` | How long a login lasts. |
| `DAGDA_LOGIN_MAX_FAILURES` | `5` | Wrong passwords from one address before it is locked out… |
| `DAGDA_LOGIN_LOCK_MINUTES` | `15` | …for this long. |
| `DAGDA_API_RATE_PER_MINUTE` | `30` | Requests per minute per device token. |
| `NTFY_URL` | empty | ntfy server for phone alerts, e.g. `https://ntfy.paperfox.uk`. |
| `CALDAV_URL` | empty | Dagda's calendar on the CalDAV server, e.g. `http://docker.lan:5232/ben/dagda/`. Empty: nothing syncs. |
| `CALDAV_USERNAME` / `CALDAV_PASSWORD` | empty | Radicale login for it. |
| `CALDAV_SYNC_MINUTES` | `5` | How often the worker syncs the calendar. |
| `CALDAV_CALENDAR_NAME` | end of `CALDAV_URL` | The calendar's name, in Dagda and on the server (so DAVx⁵ and the phone show it too). Unset: the last part of `CALDAV_URL`, with `-` as a space and a capital first letter (`.../ben/my-plans/` is "My plans"), or "Dagda" if that part is a random id. |
| `NTFY_TOPIC` | empty | e.g. `dagda`. Both must be set for pushes. |
| `NTFY_TOKEN` | empty | Access token, if the server needs one (or `NTFY_USER` and `NTFY_PASSWORD`). |
| `DAGDA_DB_PATH` | `./db.sqlite3` | Keep it outside the checkout in production. |
| `DAGDA_STATIC_ROOT` | `./staticfiles` | Where `collectstatic` writes. |
| `DAGDA_TIME_ZONE` | `Europe/London` | Used for "today" everywhere (with the day-start setting, see `dagda/days.py`). |
| `DAGDA_LOG_LEVEL` | `INFO` | |
| `LLM_BASE_URL` | `http://brigit.lan:8080/v1` | OpenAI-style llama.cpp endpoint. |
| `LLM_MODEL` | empty | Model name the server expects. |
| `LLM_TIMEOUT_S` | `300` | Per request (5 minutes). |
| `LLM_THINKING_ANALYSE` | `false` | Let Qwen-style models think before splitting an entry (slower). |
| `LLM_THINKING_TASKS` | `false` | The same for each task. |
| `LLM_SECOND_LOOK` | `true` | brigit checks each question before it reaches you, and drops it if your message, records or common sense already answer it (one extra call per question). |
| `LLM_WHOLE_MESSAGE` | `false` | One brigit handles each whole message, with your exact words, your recent entries and every tracker's tools it needs (`agent/whole.py`), instead of splitting it into reworded tasks. `false` goes back to splitting. Restart the web app and worker after changing it. Try it first with `manage.py replay`, which runs old entries again on a throwaway copy (`--data` reads them from another server's `dumpdata` file). |
| `LLM_CONVERSATION` | `false` | Every message joins one running conversation with brigit (`agent/conversation.py`), so it remembers what was said and corrected. Each morning at 5am Dagda works out whether an average day (tokens per message times messages per day, over the last four weeks) still fits in `LLM_CONTEXT_TOKENS`. When it doesn't, brigit sums the conversation up (Settings → brigit → What brigit knows, where it can be edited, and which shows how full the context is) and starts the next conversation from that. brigit can suggest a rule for itself: it waits in the chat and counts once you say yes (Settings → brigit → What brigit knows lists them). Includes `LLM_WHOLE_MESSAGE`. The worker primes brigit (has it read everything) as soon as it starts, after condensing, and when llama-server comes back, so the next message doesn't wait for it. Each call may take up to 90 minutes, as brigit reads the whole conversation again after a restart. Restart the web app and worker after changing it. Try it with `manage.py replay <first> <last> --talk`. |
| `LLM_CONTEXT_TOKENS` | `32768` | How much brigit can hold: the same number as llama-server's `--ctx-size`. brigit's rules and tools take about 21,000 of it with every tracker on, so with `LLM_CONVERSATION` use 65536 or more for both, or it has to condense every few messages. |
| `LLM_LOG_CALLS` | `true` | Save every LLM request and reply (Admin → LLM calls). |
| `LLM_LOG_DAYS` | `30` | Delete those logs after this many days; `0` keeps them. Settings → brigit → Download (or `manage.py export_log`) puts entries and logs in one readable file. |
| `DAGDA_TRACKERS` | `exercise,activity,meals,weight,water,sleep,steps,calendar,stock` | Which trackers are switched on. |

SQLite runs in WAL mode with a 5 second busy timeout, so the web app and the background
worker can share the database.

## Running in production

The live VM setup (systemd units, install and update scripts, the Pangolin resource and
its `/api` bypass rule, and the webhook that deploys every push to the `live` branch) is in
[deploy/README.md](deploy/README.md). The short version:

On the server (e.g. coeus):

```bash
uv sync --no-dev
uv run python manage.py migrate
uv run python manage.py createcachetable     # rate limits and login lockouts live here
uv run python manage.py collectstatic --noinput
uv run gunicorn dagda.wsgi --bind 0.0.0.0:8000 --workers 2
uv run python manage.py run_worker   # a second long-running service
```

Run the worker as its own service (e.g. a second systemd unit). On SIGTERM it hangs up on
brigit within a second and puts its job back in the queue; a worker that was killed has its
jobs put back as soon as a new one starts on the same machine (otherwise after the 10-minute
lease).
`run_worker --once` processes whatever is queued and exits, which is handy for testing.

Static files are served by WhiteNoise, so no separate web server is needed on the LAN.
`GET /healthz` returns `{"status": "ok"}` for monitoring. Back up the database with
`sqlite3 <db> ".backup <file>"` rather than copying the file while Dagda is running.

## Outside access

Dagda can be reached from outside through Pangolin. HTTPS ends at Pangolin, whose own
sign-in sits in front of Dagda's login, so the site needs both. The device API under
`/api/` is the only path Pangolin lets through without its sign-in, and it accepts nothing
without a device token. DEBUG must be off, cookies are Secure on HTTPS visits, and an
address is locked out for 15 minutes after 5 wrong passwords (the admin's login page sends
you to Dagda's, so it shares the lockout). Set `DAGDA_PROXY_IPS` to the proxy's address so
nothing else can claim HTTPS or another client address, and firewall port 8000 to that
address too. **Settings → System** shows each safeguard as a lamp.

## Device API

For the phone's automations and home-made hardware. Make a token per device in
**Settings → Devices** (shown once; only a hash is kept) and choose what it may do; revoke
it there too. Send it as `Authorization: Bearer dgd_...`. Replies are small JSON.

| Call | Does |
| --- | --- |
| `GET /api/` | Which device the token is, and what it may do |
| `POST /api/entries` `{"text": "..."}` | Queues the text for brigit, exactly like the log box (202) |
| `GET /api/entries/<id>` | That entry's status, what it added, and any open questions |
| `POST /api/quick/<action>` `{...}` | A fixed action straight into a tracker, no LLM (201) |
| `POST /api/health` | Health Connect records from the HC Webhook app (200) |

Entries from devices show in History with the device's name, and undo like any other.
A quick action's entry can be undone but not re-run. Trackers declare quick actions in
`quick_actions()`; the first is `meals.log`, `{"food": "Porridge", "servings": 1}` (or
`grams`), which logs a saved food or recipe and refuses anything Dagda doesn't know yet.

### Health Connect

Steps, sleep, weigh-ins (with body fat and metabolic rate) and water come from the phone
through [HC Webhook](https://github.com/mcnaveen/health-connect-webhook). To set it up:

1. In **Settings → Devices**, make a token with only **Health Connect** ticked.
2. In HC Webhook, add a webhook to `https://<dagda>/api/health`, JSON delivery, with a
   custom header `Authorization: Bearer dgd_...`.
3. Turn on Steps, Sleep, Weight, Body fat, Basal metabolic rate, Hydration and Exercise.
   Set Steps to a **15 min** resolution with **Count overlapping apps once** on, so the
   phone and the watch aren't added together and each stretch lands on the right Dagda day.
   Changing the resolution later is fine: new counts replace the old ones for the same
   time. If the app on top of Health Connect's step sources writes one record a day, HC
   Webhook spreads it evenly over the hours; Dagda spots an even day and keeps it on its
   calendar date, with no hourly breakdown.

Records are matched by their Health Connect id (step buckets by their start), so
a resend or an edit updates what was saved before and a deletion removes it. The phone's
numbers win: a day's phone steps replace a typed total, and a phone night is the one shown
for its day. Body fat and metabolic rate join the weigh-in from the same go on the scales.
The watch never makes a Gym workout: those come only from a Strong CSV import or from
typing them. Every watch session lands in Out and about first. When a Gym workout is
saved (imported, typed, edited or merged), watch sessions whose time fits it (within 10
minutes either side) move out of Out and about onto the workout; when a workout is
deleted, they go back. Indoor cycling the watch files as a bike ride is pulled in the
same way. Walks and hikes are never the gym's. The worker's tick redoes this matching
for the last three days. Watch walks and hikes less than 30 minutes apart (the watch
paused and restarted) are joined into one, whose page shows walk / rest / walk; its time
is the moving time (`manage.py join_walks` joins older history). The watch's "other
workout" is often wrong: one that lines up with a workout or an activity is dropped; the
rest are asked about in the chat as soon as they arrive (pick or type
what it was, logged with the watch's times, or "Not a workout"); a question whose time a
workout covers later is dismissed. Sessions Strong writes to Health Connect
are skipped (workouts come from its CSV import). Walks,
runs, rides and other sessions go to Out and about, taking over a typed one of the same kind within the
hour. Types Dagda doesn't use yet (heart rate and so on) are listed as `ignored` in the
reply.
Trackers say what they take in `health_types()`.

## Alerts

Every alert shows in the bell's drawer. Alert types that are switched on in
**Settings → Alerts** are also pushed to ntfy by the worker. Quiet hours (pushes wait and
arrive as one message when they end) and a daily cap are both off until set there. At
launch only **brigit has a question** is on (sent when a question has waited 2 minutes).
These can push too but start off: **A task failed**, **brigit unreachable** (15 minutes),
**Entries stuck in the queue** (30 minutes, e.g. the worker stopped), **No workout lately**
(4 days, not before 17:00) and **No meals logged** (by 20:00). Trackers declare more with `alert_types()`: a name, on or off
by default, numbers that can be changed in Settings, and an optional `check(now, params)`
the worker runs every minute on its own thread, so a long brigit call never holds up a push.
When the worker is down, `manage.py alerts_tick --if-worker-down 5` (the `dagda-alerts`
systemd timer, every 5 minutes) runs the checks instead, so "Entries stuck" can say so.

## Importing from Strong

In Strong, export your data as CSV, then either upload it at **Settings → Import →
Strong** (it shows a preview first) or run:

```bash
uv run python manage.py import_strong strong.csv --dry-run
uv run python manage.py import_strong strong.csv
```

Import as often as you like: sets already in Dagda are skipped, sets you edited in Strong
are updated, and only new ones are added. Use `--weight-unit lb` or `--distance-unit mi`
if your export uses those units and has no unit columns.

## Importing weigh-ins

Scale history (such as the gym's FitQuest readings) comes in from a CSV with a `date` and
`weight_kg` column, plus any of `time`, `fat_kg`, `fat_pct`, `muscle_kg`, `water_kg`,
`water_pct`, `water_intra_pct`, `water_extra_pct`, `metabolic_age` and
`metabolic_rate_kcal`. Upload it at **Settings → Import → Weigh-ins** (preview first) or run:

```
uv run python manage.py import_weigh_ins weigh-ins.csv --dry-run
uv run python manage.py import_weigh_ins weigh-ins.csv
```

Rows with no time are filed at 12:00, and `water_kg` becomes a % of that day's weight.
Re-importing only changes what changed. A day that already has a synced or typed weigh-in
keeps it and the row is skipped.

## Demo data

To see every page full without touching your own data, make a separate database and fill
it with a made-up year (meals, recipes and ratings, Gym sessions with steady progress and
records, walks, rides and hikes, a history with the odd failed, undone and cancelled
entry, two questions waiting, and alerts):

```bash
export DAGDA_DB_PATH=demo.sqlite3
uv run python manage.py migrate
uv run python manage.py seed_demo            # --days 365 --end YYYY-MM-DD --seed 7
uv run python manage.py runserver
```

Log in as `demo` / `dagda-demo`. The year ends on the day you run it, so make a fresh
file now and then. `seed_demo` refuses any database that already has entries, foods,
meals, workouts or activities. Steps stay empty until Phase 6 adds them.

## Meals

Type what you ate ("porridge with 60 g oats and a banana for breakfast") and the meals
tracker records it under breakfast, lunch, dinner or snack. Each food's nutrition is stored
once, per 100 g or per serving (such as "1 egg"), and every meal's totals are worked out
from it. Foods the model doesn't know get estimated values, marked with ~. Check and correct
them under **Meals → Foods**, and every meal that used them updates.

Food eaten together as one thing, such as porridge or a rice bowl, is a **dish**: its
ingredients are listed under its name with a subtotal, while food eaten on its own (a
banana) sits directly in the meal. Homemade dishes can be saved as **recipes** from their
ingredients and then logged by name. Logging a recipe makes a dish with a copy of its
ingredients scaled to the portion, so you can change that occasion ("extra berries")
without touching the recipe, and changing the recipe never rewrites past meals.

Every dish is a version of a recipe. A dish logged by name joins the saved recipe of that
name; the second time a dish of a new name is logged, Dagda makes a recipe from it and
both join it (a one-off stays loose). The meal view shows when this time differs from
the recipe, with a key to update the recipe to match. Recipes have their own page, list
and edit page (ingredient amounts, servings, cooked weight, or a new food typed in or
left for brigit to estimate). Meal planning, cooking mode and the food cupboard will
build on dishes and recipes.

## Icons

Dagda uses [Phosphor](https://phosphoricons.com/) icons (MIT licence), self-hosted in
`static/vendor/phosphor/` (regular and fill weights, version 2.1.2), so nothing loads
from the internet. Use one with `<i class="ph ph-pen-nib" aria-hidden="true"></i>`
(`ph-fill` for the filled weight); the names are the ones on the Phosphor site. A
tracker's `icon` sets the icon beside it in the Dagda menu and on its dashboard card.

## Personal records

Gym → "Exercises and records" lists every exercise you've done. Each exercise's
page shows its records (heaviest set, best estimated one-rep max, most volume in a
session, most reps for bodyweight work, longest distance or time, fastest pace over at
least 1 km) and every session, with a PR mark where one was set. Warm-up sets never
count. The one-rep max is an estimate (Epley: weight × (1 + reps / 30)) from sets of up
to 12 reps.

## Navigation

The header has a round back key at the top left (on every page below the dashboard),
"Dagda" in the middle, which opens the apps (the dashboard and each tracker), and two
keys at the top right: the bell, which lists alerts and counts the questions waiting
for you, and the menu, with History, Settings and Log out.

The back key goes to the page you'd expect rather than whatever you last loaded
(never back into a form you just sent). A page
sets it with `{% block back %}{% url 'exercise:workout_list' as u %}{% include "includes/back.html" with url=u label="Workouts" %}{% endblock %}`.
Links from the dashboard and History add `?from=dashboard` or `?from=history` (with
History's page), and the back key, Cancel and Undo/Re-run then return there instead.

Nothing is a plain underlined link. Actions are buttons (`class="btn"`, plus `sm`,
`danger` or `primary`); a card or table row that opens something is clickable as a
whole (`tap` and `has-stretch` on the card, `stretch` on its main link, so buttons
inside it still work); lists of things to open use `row-link`. Each theme styles
them its own way: in Cassette they are keys that press in. A test fails if a
template adds an `<a>` without a class.

## Page layout

Tracker pages use the full width (`{% block main_class %}wide{% endblock %}`) and a
`split-layout`: the main section takes the left two thirds, and a side panel the right
third on desktop only (1200 px and up). Below that, phones and the unfolded Fold
included, the main section fills the screen and cards sit two across where they fit.

The Meals page: a strip of days with the selected one in the middle (today in the
accent colour, days with meals in the secondary colour, empty days grey; the arrows
slide it a day at a time), LCD gauges for kcal, carbs, fat and protein filling
towards the daily targets set in Settings, and a card per meal with its macro ring.
The side panel shows your most-used foods until meal prep and the cupboard arrive.

## Themes

Pick how Dagda looks under Settings → Look: **Cassette futurism** (the default),
**Plain**, **Retro terminal** or **Frosted glass**. The choice is saved on your profile,
and your browser remembers it for the login page.

Every page loads `static/css/dagda.css` (the layout and the Plain colours), then the
theme's stylesheet from `static/css/themes/`. Most of a theme is the colour and shape
variables at the top of dagda.css (`--bg`, `--card`, `--text`, `--accent`, `--ok`,
`--warn`, `--radius`, `--font` and so on), but it can restyle anything. To add a theme,
write `static/css/themes/<slug>.css` and add a `Theme` to `THEMES` in `dagda/themes.py`
(name, one-line description and a few swatch colours); it appears in Settings straight
away.

## The Gym page

One week at a time, turned on a drum. The top panel has a 12-week heatmap coloured by workout
category, read from the workout's name: push, pull and legs always have a colour, any other
name used more than 3 times gets its own, and the rest show as other. Beside it are lamps for
this week's gym visits against a goal of 4 (a gym visit is a day with a lifted exercise; a run
alone doesn't count), the number of visits in the last 4 weeks, and days since the last push,
pull and legs workout. Each workout is a card with set pips, best sets and PR tags.

On desktop the right third shows new records from the last 30 days (only for exercises done
more than 3 times in that window), the week's working sets per muscle group, and estimated
1RM trends for the main lifts. On narrower screens it's a drawer behind the floating key in the
bottom corner.

## Out and about

Activities away from the gym: walks, runs, bike rides, hikes, climbing, sport, or a day out
and about in town. Each one has a kind, a start, a length, a distance when it fits, and an
effort word (easy, moderate, hard) if you gave one. With no start time, the activity is taken
as just finished when you typed it, so the start is worked back from its length.

Walks, hikes, runs and rides learn your pace: the median of your last 10 with both a real
time and distance. Give only one of the two and Dagda works out the other from that pace
(from a typical pace until there are 3 of that kind), marked with ~ and left out of your bests
and of the pace it learns. Type the real value later and it becomes a measurement; correct
the one you gave and the estimate is redone. brigit asks only when neither was given. Other
kinds still need a length.
Anything done at the gym, treadmill and exercise bike included, stays in Gym.

The Out and about page (`/activity/out/`) shows one week at a time on a drum, like the Gym
page. Kinds are grouped into walks, hikes, runs, rides, sport, climbs and other, each with a
colour. The top card has a 12-week heatmap coloured by kind, this week's minutes per day
stacked by kind, and three mini LCDs: minutes, minutes against last week, and the streak (days
in a row with an activity, ending today, or yesterday while today is still empty). Each
activity is a cassette label with its effort, notes and min, km, pace and kcal meters. The side
third has steps for the week against a 10k line (empty until Health Connect arrives), personal
bests per kind (farthest, longest, fastest pace) and the last 30 days by kind. **Every
activity** (`/activity/out/all/`) lists them all in one table.

## Calorie estimates

Log a weigh-in ("weighed 82.4kg") and the exercise pages show estimated calories per
set, per exercise and per workout. They use METs from the Compendium of Physical Activities
(kcal = MET × kg × hours). Runs, walks and rides use their pace (Out and about activities too; other kinds use a MET for the activity, scaled by the effort word). Strength sets count about
4 seconds per rep, and the workout total adds rest between sets. To override the guess for an
exercise, set its MET value in the admin. The latest weigh-in is the body weight used.

## Body page

The Body page (`/body/`, in the Dagda menu) puts weight, sleep, water and steps together
for one week (week drum at the top). The top card has a 12-week weight chart (every
weigh-in, with a trend line averaging the 3 weeks up to each), the latest weight with
its change over 4 and 12 weeks, and the latest weigh-in's fat, muscle, body water, BMI,
metabolic age and metabolic rate. Under it, the week's nights on a 20:00 to 12:00
timeline (bright when they reach the sleep goal), then water and steps for the week side
by side; steps opens the hourly page. The side third has last night and 12-week trends
for fat and muscle. Each part shows only when its tracker is on.

The dashboard's Body card shows the 12-week weight chart with the latest weight, then
last night, this week's sleep average and the change in weight over 4 weeks.

## Weight

Weigh-ins are typed into the log box: "weighed 130.2kg, fat 55kg, muscle 37kg, water
43.2%". Stone and pounds ("13st 2") are converted to kg. Everything a FitQuest gym scale
prints can be kept: weight, fat (kg or %), muscle, total, intra and extracellular water,
metabolic age and metabolic rate; only the weight is needed. brigit never guesses any of
them: a number the person didn't type is refused. Settings > You shows the latest
weigh-in, with BMI once your height is set. Health Connect weigh-ins come later in
Phase 6.

## Water

Water and tea count (not coffee or squash). Settings > You holds the
measured size of each container (glass, bottle, mug, big mug), so "2 glasses of water"
or a mug of tea mentioned with a meal logs the right amount. A container with no size,
or a drink with no amount, makes brigit ask. A typed amount ("500ml", "a pint") is used
as given. The meals day page and the dashboard Meals card show a water strip under the
gauges: one segment per glass (250 ml until the glass is measured). A water button can
call the `water.drink` quick action with `{"container": "bottle"}`.

## Sleep

"Slept 11 till 7" logs a night from 23:00 to 07:00. A night counts to the day you woke.
Every sleep that ends between 18:00 and 14:00 the next day adds up into that morning's
night, so "napped 2030 to 2330" before bed is part of the night after it (two pieces on
the Body page timeline, one total). Sleep ending between 14:00 and 18:00 is a nap: it
shows shaded at the end of its day's row and doesn't count towards the night. Times can
be typed without a colon ("2030").
A wake time plus either the time you fell asleep or how long you slept is needed;
brigit asks for whichever is missing and never guesses one. The sleep goal (8 hours to
start) is on the Goals page. Sleep as Android nights, with their stages,
come in through Health Connect (see Device API) and take precedence over typed ones.

## Steps

"8,500 steps today" sets that day's total (a Dagda day, 5am to 5am); logging again
replaces it. Steps fill the outer Activity ring and the steps panels on the Activity and
Out and about pages, against the steps goal (Goals page). Once the phone
sends a day's count through Health Connect, that count wins and typed totals for the day
are ignored. brigit never works out steps from a walk.

Tapping a Steps panel opens the steps page (`/steps/<day>/`): the day's running total
climbing to the goal line, with time lines and the hour it passed the goal, hourly bars
underneath (5am to 5am), and on the side the day against the goal, the busiest hour,
hours on your feet (250+ steps) and the week.

## Calendar

Type an appointment or plan in plain words: "dentist Tuesday 3pm", "dinner at Sam's
Friday 7", "away 14th to 18th". brigit adds it to the calendar; "move the dentist to
Thursday" and "cancel Friday's dinner" change it, and "what have I got Thursday?" is
answered from it. Undoing a cancel on the History page brings the event back.

- Dates are worked out in Python from your words, never by brigit: a weekday is the
  coming one (today counts), "the 14th" is the next 14th, "in 2 weeks" and "14 Jan"
  work. "Next Tuesday" is asked about, with both dates as buttons.
- No time given: brigit asks "What time?", with earlier times of the same event as
  buttons and "Make it all-day" last. A time you never typed is refused.
- No length given: the same as the last event with that name, else an hour.
- A time between midnight and 5am on a day word ("flight Saturday 1am") is asked about
  once: Saturday's 1am, or the night of Saturday into Sunday?
- An event that clashes with another is still added; brigit names the clash.
- Dates here are calendar dates, not Dagda days.

The dashboard Calendar card shows the next events as sticky notes with their countdowns, as many as fill its window
(anything clashing with them shows too, lapped over the note it clashes with), and a row of
gym lamps for the week: dim when planned, green when done, red when missed.

The Calendar page (`/calendar/`, in the Dagda menu) shows a week at a time (or a month, with
the tape-deck Week/Month switch: laid out like a wall calendar in an LCD window, a row per
weekday and a column per week, events stuck on as handwritten sticky notes that peel off and
stick down as the month changes; gym days are a clear round sticker the LCD lights green when
done or red when missed; a night out past midnight is one sticker across the line between
the two days, and a trip or anything longer is a strip of tape down the days it covers; no
month on a closed phone): hours down, days
across, events in their kind's colour, and a faint dashed overlay of the workouts and walks you
logged (the "What I did" key hides it). Phones get the week as day rows. Tap an event and it
slides in from the left to see, edit or delete (a series is changed as a whole; change one date
on the phone). Weekends are holidays; tap a weekday's name (or its date box on a phone) to mark
it as a holiday too, or tell brigit ("booked Friday off", "holiday 22nd to 24th",
"back at work Thursday"); undoing that entry puts the days back. Holiday names show in red, and they stay in Dagda: they
aren't sent to Radicale. The side column shows what's next (a countdown and the time) and the
week at a glance: each day's events as coloured dots, how many hours are booked, and a gym
icon that is dim when planned, lit once a workout is logged, and red if the day passed without one.

**Repeats.** "5-a-side every Thursday 7pm", "bins every other Tuesday", "book club first
Monday of the month" make repeating events (weekly, every 2 to 4 weeks, monthly on the
date or the weekday, optionally until a date). Every repeat made on the phone shows too,
with the dates the phone skipped or moved. Moving or cancelling a repeating event in Dagda
changes the whole series; change one date of a series on the phone.

**Categories.** There are no built-in categories: every one is yours. brigit asks which
category a new event is, offering the ones you use most, until a category has been used three
times; after that it can pick it by itself. A name you type that Dagda hasn't seen makes a
new category with a colour of its own, as far from the others as it can be. In an event's edit form, type one and press + (or Enter) to make it and latch its key, as many as you like before Save. An event can be in
several ("Work, Friends"): the first is the main one, shown on top, with the others stuck
down behind it. Settings → Calendars → Categories changes each colour, renames
one, or marks it as counting as gym (for the gym lamps). Events from the phone or another
calendar with no category show grey as Uncategorised and go to brigit to sort out, ten at a
time; when it can't tell, it asks, with "Leave uncategorised" as the last button.

**Other calendars.** Settings → Calendars → Other calendars takes a calendar's .ics
link (a Google calendar's "secret address in iCal format", or another Radicale calendar's
address, which uses the Radicale login). Dagda reads it every half hour, shows its events
with the calendar's name, counts them for clashes, and never changes them. Hide or remove
one there. A link on the internet is an outbound call; only the link is sent.

### Calendar sync

Dagda's events sync both ways with one calendar on a Radicale CalDAV server, and DAVx⁵
puts that calendar in your phone's calendar app. Dagda keeps its own copy: a change here
is sent straight away (or on the next round if the server is down), and every 5 minutes
the worker takes in what changed on the phone. If an event was changed on both sides in
between, the phone's version is kept and the bell says what was lost. Alarms and anything
else the phone adds to an event are kept when Dagda edits it. Settings → Calendars
shows the last round and has a Sync now key; an alert fires if syncing fails for 30
minutes.

Setting it up:

1. **Radicale on the docker server.** Copy `deploy/radicale/` there, then make the login
   (bcrypt) and start it:
   ```
   cd radicale
   docker compose run --rm htpasswd -bBc /config/users ben 'a-long-password'
   docker compose up -d
   ```
   The calendars live in `radicale/data/`: back that folder up.
2. **Dagda.** In `.env` set `CALDAV_URL=http://<docker server>:5232/ben/dagda/`,
   `CALDAV_USERNAME=ben` and `CALDAV_PASSWORD`, restart Dagda and the worker, then run
   `uv run python manage.py calendar_check --create --sync`. It makes the calendar,
   writes and deletes a test event, and sends every event so far. The calendar is named
   after the end of the URL (`.../ben/dagda/` is "Dagda", `-` is a space); set `CALDAV_CALENDAR_NAME` to
   name it something else. Change either later and restart: the next sync renames it on
   the server too, and DAVx⁵ picks the new name up on its next refresh.
3. **Pangolin.** Add an HTTP resource, e.g. `cal.paperfox.uk`, pointing at
   `<docker server>:5232`, and turn Pangolin's own sign-in off for it (or add a Bypass
   Auth rule on path `*`): DAVx⁵ can't get past Pangolin's login page. Radicale's login
   (bcrypt, with a delay after a wrong password) protects it instead.
4. **The phone.** Install DAVx⁵ (free on F-Droid, small fee on Google Play). Add an
   account, "Login with URL and user name": `https://cal.paperfox.uk/`, `ben` and the
   password. Tick the Dagda calendar under CalDAV. It then shows in your phone's calendar
   app beside your other calendars. For a reminder on every event, set a default alarm in
   DAVx⁵'s account settings.

## Stock

What's in the house, food and household (Phase 8). Type what you buy ("bought 2 pints
of milk, eggs and bin bags"), use ("finished the rice", "used a tin of tomatoes"), throw
away ("the spinach went off") or count ("about half a bag of pasta left", "out of bin
bags"). brigit files each new thing into a shop section without asking (Fruit and veg,
Meat and fish, Dairy and eggs, Bakery, Cupboard, Frozen, Drinks, Household, Toiletries;
edit them in Admin).

Stock is a ledger: every purchase, use, throw-away and stock check is a move, and what
you have is the last check plus what came and went since. Each move keeps its entry, so
undo takes back only that entry's moves. Items are generic ("semi-skimmed milk"); a
brand you name becomes a product under the item, and a price you give is kept on the
purchase. Each item is kept in grams, ml or a count, with a usual pack size: "bought
milk" with no amount is one pack, and rough words ("half a bag", "nearly out") use the
pack size. A food item links to the meals food of the same name.

Meals move stock too. A logged meal takes its stocked foods out (a food is stocked when
a stock item links to it), unless brigit was told it was eaten out, a takeaway or at
someone else's (`Meal.away`). Cooking a batch ("made a pot of chilli, 4 portions")
takes its ingredients out and puts the portions in as the stock item for its recipe;
eating that recipe later takes portions while there are some, not the ingredients
again. A meal's moves are rebuilt whenever the meal changes, so edits, deletes and undo
keep stock in step. Weights are taken as logged: a cooked weight of a food kept dry
(rice, pasta) over-counts until the next stock check.

Receipts are pasted as text (no pictures), in the Stock page's Paste a receipt box or
straight into the log box: three or more lines ending in a price are read as a receipt,
not a sentence. Python reads each line's name, quantity ("2 x"), weight ("0.840 kg @
£0.90/kg") and price, takes discounts ("Clubcard Price -£0.40") off the line above,
and leaves out totals, payments and change. A line it has seen before (per shop) is
logged at once; the new ones go to brigit as one task, which logs each as a generic
item or skips it (bag charges), and the line's name is saved so it skips brigit next
time. Each receipt has its own page. Prices give a price per pack each time an item is
bought (the price trend; the page shows it in 8.6, and budgeting reads it later).

Forecasts are worked out in Python (`trackers/stock/forecast.py`). An item's use rate is
what went in the last four weeks, counting a stock check that finds less as used, once
it has a week of history; what's left divided by it gives the run-out date. Each
purchase keeps a use-by date: one you typed ("use by Friday"), else the day bought plus
the item's shelf life, which brigit estimates once for a new item (cooked portions: 3
days). Uses take the oldest first, so the next use-by is the oldest still in stock. Food
due within two days shows as "Use the … soon" on the Needs doing list, and past its date
as "Check the …". No phone alerts for now.

The shopping list (Stock > Shopping list, `/stock/shopping/`) is a card file with a
drawer per shop section. A card is there when the item is below its keep-at-least level,
runs out within the cover window (3 days; the − and + keys on the list change it), or
was added: type it in the Add box, or tell brigit ("need batteries", "add a birthday
card to the list"). A name that isn't a stock item stays a plain card. Each card says
how much to buy, in whole packs. The Levels key shows − and + on each card for its
keep-at-least level, and after three weeks of use Dagda suggests levels under the list
(one tap to keep one).

In the shop, tapping a card stamps it GOT and puts it in the basket; that logs
nothing. Finish shop takes the basket and the receipt (optional) together. Read it
lines each receipt line up with the basket: a line Dagda knows that was also ticked is
one purchase, at the receipt's price; a new line can be paired with a ticked thing (the
best guess is picked for you), which logs it and learns the name; unpaired new lines go
to brigit as usual; ticked things the receipt doesn't have are logged as ticked. So each
thing counts once. With no receipt, Save logs the basket as a Shop entry. Undoing that
entry takes the purchases back.

The Stock page is an LCD ledger: each item by shop section with a level bar (the green
tick is its keep-at-least line), what's left, the run-out date and the last price per
pack with a small trend line (red up, green down). Its side third shows the shopping
list, food to use soon, what priced shops came to over four weeks, the receipt box and
the latest changes. The dashboard Stock card is the coming week as a ruler: what runs
out (amber), food to use up (orange) and what's out (red), each on its day.

"Always keep 2 milk" sets a keep-at-least level; below it the item shows on the
dashboard's Needs doing list (out of it: at the top). The list gathers what every
tracker says needs doing (`Tracker.attention`); Phase 13 turns it into the board.

## Goals

Targets for what the trackers measure (Phase 9, `trackers/goals`). Each tracker lists its
measures with `metrics()` (key, label, unit, a value per Dagda day or per week, and the
goal it starts with): kcal, protein, carbs, fat, water, steps, active minutes, kcal
burned, gym visits a week, sleep and weight. A `Goal` is a measure, a target, "at least"
or "at most", and the days it holds: changing a goal ends the old one the day before, so
past days are still judged by the goal they had. Kcal, carbs and fat are "at most"; the
rest "at least". Nothing here calls brigit.

Progress (`trackers/goals/progress.py`) judges a day only once it is over: until then
it is open and just shows progress ("at least" goals count as met as soon as they are).
Each day is met, missed, open, a rest day (marked by hand: not judged, doesn't break a
streak) or blank (nothing logged where a blank day isn't judged: meals, sleep, steps,
weight; for water, active minutes, kcal burned and gym visits a blank counts as 0). Daily
goals get a weekly tally ("5 of 7 days") and every goal a current and best streak (in
weeks for gym visits). Goals off track (a daily goal missed two days running, or more
visits to go than days left in the week) go on the Needs doing list for Phase 13's board.

The weight goal is a target kg by a date (`trackers/goals/weight.py`), judged by the
trend (the average of the weigh-ins in the 20 days up to the latest, as on the Body page)
and its pace (a straight line through the last 6 weeks of weigh-ins): reached, on track,
behind, overdue, or not enough weigh-ins yet. Behind goes on the Needs doing list. The kcal
goal never follows it by itself: `suggested_kcal` works out upkeep from the last 4 weeks
(average intake, with at least 14 days of meals logged, minus 7,700 kcal per kg the trend
moved) and the intake that reaches the target on time (at most 1 kg a week, never under
1,500 kcal), for you to accept or not.

Goals is also a tracker, always on whatever `DAGDA_TRACKERS` says, so brigit can set
goals from typed entries ("aim for 160 g protein from Monday", "get to 80 kg by 1 April",
"I'm ill, rest day today", "drop the steps goal"). Like every amount, a target must be a
number you typed. Undoing the entry puts the goal it replaced back.

The Goals page (`/goals/`, in the menu) shows the weight goal on top (weigh-ins, the line
it needs, where the pace lately leads), then one panel per goal: today's value and bar,
this week's lamps (met, missed, today, rest, nothing logged), the week's tally and the
streak. Its side third holds the rest-day key, the kcal suggestion with a key to use it,
setting a goal, and the latest changes. The Body page shows the weight goal's line and a
small Weight goal card. Migration `goals 0002` copied the old Settings numbers into goals
that hold since the start; Settings no longer has goal fields.

## Development

```bash
uv run pytest                    # tests
uv run ruff check .              # lint
uv run ruff format .             # format
```

GitHub Actions runs lint, `manage.py check`, a missing-migrations check and the tests on
every push to `main` and every pull request.

### Version

The version is listed in Settings, so you can tell when a pull has reached the
running server. It is `0.<phase>.<PR>`: the major version stays 0
for now, the minor version is the roadmap phase, and the patch counts the pull requests
merged in that phase, including the one that sets it. Every pull request bumps it in
`dagda/__init__.py` and `pyproject.toml` (a test checks they match).

Each tracker also has its own version (`version` on its `Tracker` class), listed in
Settings. A new tracker starts at 0.1.0. A pull request that changes a tracker bumps it: the minor
version for a new feature or a change in behaviour (resetting the patch), the patch for
a fix.

How the current versions were reached:

| Tracker | PR | Change | Version |
|---|---|---|---|
| Gym (was Exercise) | #2 | Added | 0.1.0 |
| | #3 | Sessions like Strong | 0.2.0 |
| | #4 | Calorie estimates | 0.3.0 |
| | #5 | Edit and delete workouts | 0.4.0 |
| | #7 | Delete and correct by message | 0.5.0 |
| | #8 | Fix: deletes reached the tracker | 0.5.1 |
| | #10 | Fix: one task per session | 0.5.2 |
| | #11 | Fix: clearer prompts and tools | 0.5.3 |
| | #18 | No time given: the workout just finished | 0.6.0 |
| | #20 | Fix: ask for missing workout numbers | 0.6.1 |
| | #22 | Question choices from earlier workouts | 0.7.0 |
| | #27 | Dashboard card: this week's sessions | 0.8.0 |
| | #28 | Exercise pages with personal records; sets remember their entry (History, undo, re-run) | 0.9.0 |
| | #30 | Listed in the Dagda menu, with an icon | 0.9.1 |
| | #33 | Back links, buttons and clickable cards; workouts list renamed | 0.9.2 |
| | #36 | Exercise page redesign: week drum, heatmap, gym tracker, workout labels, records, volume and lift progress; seated rows no longer count as rowing | 0.10.0 |
| | #37 | Dashboard card: heatmap, gym lamps and days since | 0.11.0 |
| | #38 | Workout history list; days-since plates | 0.12.0 |
| | #39 | Gym lamps catch fire past the weekly goal | 0.13.0 |
| | #41 | Workout detail page in the new look | 0.14.0 |
| | #42 | Fix: Strong import reads the current export layout (Workout, Exercise, Set, units in headers, timezone) | 0.14.1 |
| | #46 | Estimated 1RM counts sets of up to 15 reps | 0.15.1 |
| | #47 | Workout edit in the new look (set sheets per exercise); shared Change card; Delete flips to Confirm/Cancel | 0.16.0 |
| | #51 | Strong import in the new look (steps, drop box, LCD preview with problems as cards) | 0.17.0 |
| | #58 | Won't log a workout when no number was given; asks a gym session's length; find_workouts matches part of a name and shows the length | 0.18.0 |
| | #60 | Lift progress stat keys switch the charts between 1RM, top set, volume and reps | 0.19.0 |
| | Phase 5 | "No workout lately" alert type (off by default) | 0.20.0 |
| | #62 | Renamed Exercise to Gym (pages at /gym/); only things done at the gym, walks and rides elsewhere go to Out and about; the heatmap's catch-all colour is "other" | 0.21.0 |
| | #63 | The day starts at 5am: workouts after midnight count to the evening before | 0.22.0 |
| | #71 | Sets remember the task that added them, so stopping one task undoes only its sets | 0.23.0 |
| | #75 | Never guesses: questions end with "Leave it blank"; strength sets at home are Gym too; anything said to be at the gym goes here | 0.24.0 |
| | #81 | Fix: a far-off ?week= date no longer crashes the page; unused helpers removed | 0.27.1 |
| | Phase 6 | Gym sessions from the watch join the workout logged then; with none, a bare "From watch" workout that brigit asks about | 0.28.0 |
| | Phase 6 | Any watch session inside a gym workout is the gym's, so indoor cycling the watch files as a bike ride joins the workout | 0.29.0 |
| | Phase 6 | Workout page: watch strip (timeline, sessions, heart rate); calories from heart rate when year born and sex are set | 0.30.0 |
| | Phase 6 | Walks and hikes are never pulled into a workout (ones already pulled go back to Out and about); heart rate and heart-rate calories dropped (Health Connect doesn't send it); Strong's whole-visit sessions skipped | 0.31.0 |
| | #94 | The watch never makes a workout: its sessions wait in Out and about and move onto a typed or Strong workout whose time fits (back out if it's deleted); empty "From watch" workouts go back to Out and about; "other workout" sessions never join a workout; a periodic pass redoes the matching | 0.33.0 |
| | Phase 9 | Goal metrics: gym visits a week, for the goals app | 0.38.0 |
| | Phase 9 | An hour at the gym alone doesn't let reps through; numbers in words count | 0.38.1 |
| Meals | #12 | Added | 0.1.0 |
| | #13 | Fix: complex meals ran out of rounds | 0.1.1 |
| | #14 | Meal times, meal types, separate snacks | 0.2.0 |
| | #18 | Clearer nutrition rules; fibre can be unknown | 0.3.0 |
| | #19 | Fix: estimate everyday foods rather than asking | 0.3.1 |
| | #20 | Fix: ask for portions and pre-made food nutrition | 0.3.2 |
| | #21 | No size question for a banana; raw weights logged as cooked food | 0.4.0 |
| | #22 | Raw weights use saved raw nutrition when cooking keeps it, else cooked; question choices from earlier meals | 0.5.0 |
| | #23 | Ask what was in a mixed dish; refuse a weight the person never gave | 0.6.0 |
| | #24 | Dishes: foods grouped under a name; recipes logged as a copied dish | 0.7.0 |
| | #25 | Fix: raw items read "rice", and only saved raw foods take a cooked weight | 0.7.1 |
| | #26 | Raw/dry foods marked; rename dishes and move foods between them; rules grouped | 0.8.0 |
| | #27 | Dashboard card: today's totals and meals | 0.9.0 |
| | #28 | Meal items remember their entry: listed on History, undo and re-run | 0.10.0 |
| | #30 | Listed in the Dagda menu, with an icon | 0.10.1 |
| | #33 | Back links, buttons and clickable cards | 0.10.2 |
| | #34 | New day page: day strip, target gauges, meal cards with macro rings | 0.11.0 |
| | #35 | Dashboard card shows the day page gauges and comes first | 0.12.0 |
| | #37 | Dashboard card cut to the gauges | 0.13.0 |
| | #39 | Meal view page | 0.14.0 |
| | #44 | Food page, Foods list and food edit in the new look | 0.15.0 |
| | #45 | Every dish a version of a recipe: recipe pages, list, edit, update to match | 0.16.0 |
| | #47 | Meal edit in the new look; shared Change card; Delete flips to Confirm/Cancel; foods and recipes can be deleted | 0.17.0 |
| | #48 | Day page info key: This week, Left today and quick add open as a drawer on Fold and phone | 0.18.0 |
| | #52 | Recipe edit: LCD food search box (type to narrow, arrows + Enter, new food when nothing matches), framed ingredient rows; seven-segment kcal on recipe and meal edit rows | 0.19.0 |
| | #55 | Meal logging checks saved recipes first (find_recipes) | 0.20.0 |
| | #57 | Recipe ratings: stars out of 5 with notes on the recipe page, a Rating sort on the Recipes list, Rate it on the meal view | 0.21.0 |
| | #58 | Rules reordered with recipes first; estimate answer on a recipe question; branded food asked about; food changes can't break logged meals; recipe edit adds per-serving foods in servings; moved meals merge | 0.22.0 |
| | Phase 5 | `meals.log` quick action for the device API; "No meals logged" alert type (off by default) | 0.23.0 |
| | #63 | The day starts at 5am: a 1am snack counts to the day before and sits last on its day | 0.24.0 |
| | #71 | Meal items remember the task that added them, so stopping one task undoes only its food | 0.25.0 |
| | #75 | Fix: an amount given when asked what you meant counts; shorter rules | 0.26.0 |
| | Phase 6 | Water strip under the gauges on the day page and the dashboard card (one segment per glass); gauge digits fit on phones | 0.27.0 |
| | #81 | Fix: a far-off day no longer crashes the day page; macro boxes fit a phone in Cassette; the Foods list key gets its spacing back | 0.27.1 |
| | Notes | brigit's notes may hold amounts ("my usual bowl" is 350 g) | 0.30.0 |
| | Phase 8 | A meal takes its stocked foods out of stock (not when eaten out: `away`); cook_batch records a batch, its ingredients out and its portions in | 0.34.0 |
| | Phase 9 | Goal metrics: kcal, protein, carbs, fat a day, for the goals app | 0.35.0 |
| | Phase 9 | Numbers in words and standard measures count; a meal can't be in the future | 0.36.0 |
| | Phase 9 | A dish from a local takeaway, cafe or restaurant is estimated, not asked about; a portion's label can't be saved as if per 100 g | 0.37.0 |
| | Phase 9 | A typed count goes to the right food and "1400" is a time; nutrition from a refused call is kept; a typed weight is never converted unless they said raw | 0.38.1 |
| | Phase 9 | Points out the usual amount when a food goes in as one but was always more before | 0.38.2 |
| Out and about | #62 | Added: activities away from the gym (kind, start, length, distance, effort, estimated kcal) | 0.1.0 |
| | #63 | Fix: activities after midnight count to the evening before (day starts at 5am) | 0.1.1 |
| | #62 | The Out and about page: week drum, heatmap and week chart by kind, minutes / vs last week / streak, activity labels, steps, bests and 30 days by kind; the old list moves to Every activity | 0.2.0 |
| | #64 | Learns your pace on walks, hikes, runs and rides; only a time or a distance fills in the other as an estimate (~) | 0.3.0 |
| | #68 | Fix: label meters no longer push each other off the card (two rows on a narrow card); the activity page uses the two-thirds layout, with pace against your usual, bests for the kind and the Change card | 0.3.1 |
| | #71 | Activities remember the task that added them, so stopping one task undoes only its activities | 0.4.0 |
| | #75 | "Use your best estimate" gives a typical length, marked with a ~; sets and reps at home go to Gym | 0.5.0 |
| | #81 | Fix: a far-off ?week= date no longer crashes the page | 0.8.1 |
| | Phase 6 | Steps panels and the Activity steps ring show each day's total | 0.9.0 |
| | Phase 6 | Walks, runs and rides from the watch; the watch's time and distance replace a typed one's | 0.10.0 |
| | Phase 6 | Fix: rides inside a gym workout no longer show up here | 0.10.1 |
| | Phase 6 | Fix: walks and hikes stay here even next to a gym workout | 0.10.2 |
| | #94 | Every watch session lands here until a Gym workout's time fits it; walks the watch broke into pieces are joined (walk / rest / walk on the page); an "other workout" that fits nothing is asked about in the drawer | 0.11.0 |
| | Phase 9 | Goal metrics: active minutes and kcal burned a day (Gym and Out and about together), for the goals app | 0.15.0 |
| Weight | Phase 6 | Added: weigh-ins with FitQuest body composition; replaces the Settings body weight | 0.1.0 |
| | Phase 6 | Weigh-ins from Health Connect, with body fat and metabolic rate | 0.2.0 |
| | Phase 6 | Body page: weight chart and trend, body composition, sleep timeline, water and steps for the week; dashboard Body card | 0.3.0 |
| | Phase 6 | Weigh-in CSV import (Settings → Import, `import_weigh_ins`) for scale history | 0.4.0 |
| | Notes | Body page sleep: a night drawn as all its pieces, naps shaded at the end of their day | 0.6.0 |
| | Phase 9 | Goal metrics: each day's weigh-in, for the goals app | 0.8.0 |
| | Phase 9 | Fix: body water given in kg is worked out as a percentage | 0.8.1 |
| Water | Phase 6 | Added: water and tea by measured container or typed amount, daily goal, water button quick action | 0.1.0 |
| | Phase 6 | Hydration from Health Connect | 0.2.0 |
| | Notes | A container's size brigit learns from an answer is saved to Settings; "my water bottle" is the bottle | 0.4.0 |
| | Phase 9 | Goal metrics: ml a day, for the goals app | 0.6.0 |
| | Phase 9 | Says so when a message mentions tea and none was logged here | 0.6.3 |
| Sleep | Phase 6 | Added: nights (asleep to woke, counted to the wake day), quality word, sleep goal | 0.1.0 |
| | Phase 6 | Nights with their stages from Health Connect; the phone's night wins | 0.2.0 |
| | Notes | Naps: evening sleep joins the night after it, afternoon naps sit apart on their day; the Body timeline runs 18:00 to 18:00; "2030" is a typed 20:30 | 0.4.0 |
| | Phase 9 | Goal metrics: hours a night, for the goals app | 0.6.0 |
| Steps | Phase 6 | Added: a step total per day, typed now; the phone's count wins once it sends one | 0.1.0 |
| | Phase 6 | Counts from Health Connect make the day's phone total | 0.2.0 |
| | Phase 6 | Fix: changing HC Webhook's step resolution no longer counts the same time twice | 0.2.1 |
| | Phase 6 | Steps page: the day climbing to the goal with hourly bars, opened from the Steps panels | 0.3.0 |
| | Phase 6 | Fix: a day's total spread evenly over the hours keeps its calendar date instead of losing 00:00-05:00 to the day before | 0.3.1 |
| | Phase 9 | Goal metrics: steps a day, for the goals app | 0.8.0 |
| Calendar | Phase 7 | Added: events typed in plain words ("dentist Tuesday 3pm"), moved, cancelled and asked about; a plain agenda page | 0.1.0 |
| | Phase 7 | Two-way CalDAV sync with Radicale (phone via DAVx⁵): push on save, 5-minute pull, phone wins clashes; Settings → Calendars, `calendar_check`, sync-failing alert | 0.2.0 |
| | Phase 7 | Repeating events (the phone's, with skipped and moved dates; brigit makes weekly, every N weeks, monthly); read-only calendars from .ics links | 0.3.0 |
| | Phase 7 | The Calendar page: week grid with a logged-workout overlay, event drawer to view, edit and delete, holidays (weekends plus marked days, kept in Dagda) | 0.4.0 |
| | Phase 7 | brigit marks and unmarks days off (set_holiday), undone with the entry | 0.5.0 |
| | Phase 7 | Month view as an LCD wall calendar; events are sticky notes on the week and month; tape-deck Week/Month switch | 0.6.0 |
| | Phase 7 | Dashboard card: the next stickers, clashes side by side, gym lamps | 0.7.0 |
| | Phase 7 | Card LCD fixed height and as many rows as fit; leftmost card; no 24h key on phone | 0.7.1 |
| | Phase 7 | Custom categories (own colours, gym toggle, several per event, stacked stickers); Category colours page; brigit sorts events that come in uncategorised | 0.8.0 |
| | Phase 7 | Edit form: a + key makes a new category (with its colour) and latches it, so several can be added before Save | 0.8.1 |
| | Phase 7 | brigit is sent every uncategorised event (old ones and ones made here too), not only pulled ones; a failed task is tried again (3 tries); "Leave uncategorised" or unticking every key is never asked again | 0.8.2 |
| | Phase 7 | The calendar's name comes from .env: `CALDAV_CALENDAR_NAME`, else the end of `CALDAV_URL` (`-` as a space); the server copy is renamed to match | 0.11.2 |
| | Phase 9 | Fix: brigit can't leave an event without a category unless you said so; it asks | 0.12.3 |
| | Phase 9 | The same when brigit says "Uncategorised" while adding the event | 0.12.4 |
| | Phase 9 | Calendar sync settings redrawn as rows | 0.12.5 |
| Stock | Phase 8 | Added: food and household things bought, used, thrown away and counted from typed text, as a ledger of moves; keep-at-least levels; shop sections; a plain list page; running low on the Needs doing list | 0.1.0 |
| | Phase 8 | Meals and batch cooking move stock; cooked portions are stock items for their recipe | 0.2.0 |
| | Phase 8 | Pasted receipts: Python reads the lines and logs the ones it knows, brigit does the rest and Dagda learns them; price per pack kept for a price trend | 0.3.0 |
| | Phase 8 | Forecasts: use rate, run-out date, use-by from shelf life or a typed date; use soon and gone off on the Needs doing list | 0.4.0 |
| | Phase 8 | Shopping list as a card file (cover window and keep levels changed on the list, suggested levels, things added by hand or by brigit's add_to_list); ticks fill a basket and Finish shop logs basket and receipt together, each thing once | 0.5.0 |
| | Phase 8 | Stock page as an LCD ledger (level bars, run-out, price trend) and a dashboard card: the week ahead as a ruler with what runs out and what to use up | 0.6.0 |
| Goals | Phase 9 | Added: brigit sets, changes and stops goals and marks rest days (set_goal, stop_goal, rest_day, find_goals); always on | 0.1.0 |

## Layout

```
dagda/      project settings (read from the environment), URLs, WSGI
agent/      tracker contract and registry, LLM client, prompts, analyse step and task loop
journal/    entries, jobs, the queue, the worker, the dashboard and entry pages
devices/    device tokens and the /api/ endpoints
alerts/     alert types, settings, ntfy delivery
deploy/     systemd units and scripts for the live VM
trackers/   one Django app per tracker (exercise = Gym, activity = Out and about, meals)
templates/  base layout and login page
static/     CSS, and htmx 2.0.4 (vendored, so pages need nothing from the internet)
tests/      pytest suite
```

## Roadmap

0. Foundations: configuration, login, tests, CI
1. Core pipeline: entries, a job queue and worker, the LLM client, the tracker contract,
   exercise with Strong CSV import
2. Meals rebuild
3. Clarifying questions that pause and resume a job
4. Interface: one dashboard, entry history with undo, recipe ratings
5. Outside access, a device API and ntfy alerts
6. Body tracking: steps, sleep, weight, water
7. Calendar (CalDAV sync) (this phase)
8. Household: inventory, shopping, chores
9. Cooking mode
10. Analysis and goals
11. Meal planning
12. The "what needs doing" board
13. Budgeting
14. Workout mode (a live logger)
15. Email (read-only)

## Adding a tracker

Create a Django app under `trackers/`, define a `Tracker` subclass (see
`agent/contract.py` and `trackers/exercise/tracker.py`) whose tools take Pydantic argument
models, register it in the app's `AppConfig.ready()`, add the app to `INSTALLED_APPS`, and
switch it on in `DAGDA_TRACKERS`. The registry refuses duplicate or badly named tools at
start-up.

Set `menu_url` to the URL name of the tracker's main page to list it in the Dagda menu
(click "Dagda" at the top of any page), and `icon` to a Phosphor icon name. To give the tracker a card on the dashboard, override `dashboard_widget(request, today)`
and return a `Widget` with a template, a link and the template's data (the template sees
it as `w`). A card that raises is logged and left off, so it can't break the dashboard.
For History, undo and re-run, override `entry_records(entry)` and `undo_entry(entry)`:
store the entry on the smallest record it adds (a meal item, a set), so undoing one
entry never removes what another added to the same meal or workout.
