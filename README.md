# Discord Verification Bot

A Discord bot that checks whether someone is on an event's attendee list and, if they are, unlocks
the server for them and gives them the right role. Originally built for and used at GirlHacks 2026.

**Stack:** Python, discord.py, Flask (health endpoint), pandas, Upstash Redis, deployed on Render.

No email codes, no passwords. Someone types the email they registered with, and if it matches our
list they are in.

---

## How it works

1. A participant joins the server and can only see **#verify-here**.
2. They click the **Verify Here 🔒** button and type their registration email.
3. The bot checks that email against `attendees.csv`.
4. If it matches, the bot gives them the **Verified** role plus their role from the CSV
   (Hacker, Mentor, Sponsor, and so on). The rest of the server opens up.
5. If anything goes wrong, they post in **#verify-help** and an organizer fixes it with the
   commands below.

Each email can only be used by **one** Discord account. This stops someone verifying, leaving,
and passing their email to three friends.

### The one thing that is not automatic

The bot cannot assign the **Organizer** role, because Organizer sits above the bot in the server's
role list and Discord does not let a bot hand out a role ranked higher than itself.

Organizers still get verified and still get full access — they just see a message saying their
Organizer role will be added by hand. An admin needs to add it manually. This is expected, not a bug.

---

## The attendee list

`attendees.csv` is the source of truth. It has two columns:

```csv
email,role
jane@university.edu,Hacker
mentor_bob@tech.com,Mentor
sponsor_alice@corp.com,Sponsor
organizer@example.com,Organizer
```

The real `attendees.csv` is gitignored so attendee emails never end up in the repo. Copy
`attendees.example.csv` to `attendees.csv` and fill in your own list.

- **email** — must match exactly what they typed when registering (capitalization does not matter)
- **role** — one of: Hacker, Organizer, Mentor, MLH, Volunteer, Judge, Sponsor

To change the list permanently, edit this file, commit, and push. Render redeploys automatically.
For same-day additions use `/add_attendee` instead — it takes effect immediately.

Anyone added with `/add_attendee` is held separately from the CSV and overrides it, which is what you
want while the CSV is out of date. Once you add that same email to the CSV, the temporary entry is
dropped automatically and the CSV becomes the source of truth for them again. Nothing to clean up.

---

## Commands

All commands need the **Administrator** permission, and every reply is private to you — participants
cannot see them.

### `/check_email <email>`

**Start here for almost every problem.** A read-only lookup that tells you:

- whether the email is on the attendee list, and whether it came from the CSV or was added today
- which role it should get, and whether that role is set up correctly
- which Discord account has already used it, if any

It changes nothing, so it is always safe to run.

### `/verify_user <@member> <email>`

Verifies someone manually — assigns their roles and records them, exactly as the button would.

Use this whenever the button is not cooperating. It works even if the email was already used by a
different account; it moves the email over and tells you it did. The only thing it will not do is
verify an email that is not on the list at all.

### `/release_email <email>`

Frees an email so it can be used by a different Discord account.

Use it when someone verified on an old or alternate account and wants to redo it themselves. If you
are helping them directly, `/verify_user` is faster — it does this step for you.

### `/add_attendee <email> <role>`

Adds someone to the attendee list right away, without a redeploy. The role is a dropdown, so there
is nothing to spell.

Use it for late signups and walk-ins. Afterwards, tell them to click Verify Here — or just run
`/verify_user` on them.

This does **not** edit `attendees.csv`, so keep a note of everyone you add and put them into the real
CSV after the event. You do not have to undo anything when you do: once an email appears in the CSV,
the bot drops its temporary entry and uses the CSV row instead. So if you add someone as a Hacker
today and the CSV later says they are a Mentor, the CSV wins and they become a Mentor.

### `/reload_attendees`

Re-reads `attendees.csv` along with everyone added via `/add_attendee`. Only useful right after a
redeploy that included a new CSV — it cannot see edits that have not been pushed yet.

People you added during the event are kept, so nothing is lost by running this. If any of them now
appear in the CSV, the reply tells you which ones, and from then on their CSV role is the one that
counts.

### `/setup_verify`

Posts the welcome message with the Verify button into whatever channel you run it in.

Run this once in **#verify-here** before the event. The button keeps working through restarts, so
you only need this again if the message gets deleted.

---

## Handling common problems

| What they say | What it means | What to do |
|---|---|---|
| "That email is not on our attendee list" | Typo, or they used a different address when registering | Ask them to retype it. Still failing? `/check_email` to confirm, then `/add_attendee` |
| "That email has already been used by another Discord account" | They verified on another account | `/check_email` to see who has it, then `/release_email` or `/verify_user` |
| Verified, but no Organizer role | Expected — see above | An admin adds the Organizer role by hand |
| Button does nothing, or an error appears | Usually a Discord hiccup | `/verify_user @them their@email` |
| "I verified but I still cannot see anything" | Roles are fine, channel permissions may not be | `/check_email` to confirm they are verified, then check the channel's permissions |

If several people report problems at once, check whether the bot is running before working through
them one by one — see below.

---

## Checking the bot is alive

The bot runs on [Render](https://dashboard.render.com). Open the service and look at **Logs**.

Useful things to search for:

- `Connected to Discord as` — the bot started up fine
- `Loaded N attendee emails` — the list loaded, and how many
- `needs to be added by hand` — someone is waiting on a manual Organizer role
- `is not on the attendee list` — failed verification attempts

If the bot is offline, restart the service from the Render dashboard.

### "The application did not respond" in Discord

This almost always means the bot was asleep. Render's free tier shuts the bot down after 15 minutes
with no web traffic, and it takes about a minute to wake back up. Anyone who clicks Verify during
that minute sees the error.

Two things keep it awake:

1. The bot pings itself every 10 minutes while it is running.
2. An external monitor (UptimeRobot or cron-job.org) pings it every 5 minutes. This one matters more,
   because it can wake the bot back up after it has already gone to sleep — the bot cannot ping
   itself while it is off.

If a participant hits this error, have them wait a minute and click Verify again. It will work the
second time. If it keeps happening, check Render to see whether the service is actually running.

**Before the event**, click Verify yourself an hour ahead so the bot is definitely warm, and make sure
the external monitor is set up.

---

## For whoever maintains the code

### Setup

```bash
pip install -r requirements.txt
cp .env.example .env               # then fill in your values
cp attendees.example.csv attendees.csv   # then add your real attendee list
python bot.py
```

### Environment variables

Set these in Render (and in a local `.env` for development). `.env.example` lists every variable
with a short note on where to find it. `.env` is gitignored — never commit it.

| Variable | What it is |
|---|---|
| `DISCORD_TOKEN` | Bot token from the Discord developer portal |
| `VERIFIED_ROLE_ID` | The Verified role |
| `HACKER_ROLE_ID`, `ORGANIZER_ROLE_ID`, `MENTOR_ROLE_ID`, `MLH_ROLE_ID`, `VOLUNTEER_ROLE_ID`, `JUDGE_ROLE_ID`, `SPONSOR_ROLE_ID` | One per role in the CSV |
| `GUILD_ID` | Your Discord server ID (required) |
| `UPSTASH_REDIS_REST_URL`, `UPSTASH_REDIS_REST_TOKEN` | Free Upstash Redis, stores who has verified |
| `PORT` | Set by Render automatically, do not configure |
| `RENDER_EXTERNAL_URL` | Set by Render automatically, used for the keep awake ping |
| `PING_SECONDS` | How often the bot pings itself, defaults to 600 (10 minutes) |

### Why Upstash

Render's free tier wipes the filesystem on every restart and redeploy. Without Upstash, the record
of who has verified disappears and every email becomes reusable.

There is a third safety net: when the bot assigns a role it writes the email into Discord's audit
log, and on startup it replays those entries to recover anything the first two layers lost. Discord
keeps audit entries for 45 days. For this to work the bot needs the **View Audit Log** permission.

### Keeping the service awake

Render's free tier stops the service after 15 minutes without an HTTP request, which takes the bot
offline entirely. `keep_awake()` in `bot.py` pings `RENDER_EXTERNAL_URL` every 10 minutes to prevent
that, but it only helps while the process is alive — it cannot restart a service that has already
stopped.

So set up an external monitor as well, pointed at the service's root URL:

- [cron-job.org](https://cron-job.org) — free, allows a 5 minute interval
- [UptimeRobot](https://uptimerobot.com) — free, 5 minute interval

The root URL returns `Bot is online` with a 200, which is all either service needs. An incoming
request also wakes a sleeping instance, which is the part the self-ping cannot do.

Upgrading to Render's paid tier removes the sleeping behavior entirely and is worth considering for
event day.

### Required bot permissions

- Manage Roles
- View Audit Log
- Send Messages
- Use Slash Commands

The bot's role must sit **above** every role it assigns in the server's role list. Organizer is
deliberately above it, which is why that one role is manual.

### No email is sent

Earlier versions sent a one-time code by email. That was removed: Render blocks outbound SMTP, and
codes sent through a third-party service landed in spam. Verification is now a list check only, which
means the security model is "knows a registered email" rather than "controls that inbox." For a
hackathon Discord that is a deliberate and reasonable trade.
