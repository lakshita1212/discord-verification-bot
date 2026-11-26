import os
import re
import json
import time
import asyncio
import logging
import threading

import requests
import pandas as pd
import discord
from discord.ext import commands
from discord import app_commands, ui
from flask import Flask
from dotenv import load_dotenv

load_dotenv()

logging.basicConfig(
    level=logging.INFO,
    format='[%(asctime)s] [%(levelname)s] %(message)s',
    datefmt='%Y-%m-%d %H:%M:%S'
)
logger = logging.getLogger("GirlHacksBot")


def get_int(name, default=0):
    value = os.getenv(name)
    if not value:
        return default
    try:
        return int(value.strip())
    except ValueError:
        logger.error(f"{name} is not a valid number, using {default}")
        return default


TOKEN = os.getenv("DISCORD_TOKEN")
VERIFIED_ROLE_ID = get_int("VERIFIED_ROLE_ID")
GUILD_ID = get_int("GUILD_ID")
PORT = get_int("PORT", 10000)
PUBLIC_URL = os.getenv("RENDER_EXTERNAL_URL", "").rstrip("/")
PING_SECONDS = get_int("PING_SECONDS", 600)
SYNC_ON_START = os.getenv("SYNC_ON_START", "true").strip().lower() == "true"

ATTENDEE_ROLES = ["hacker", "organizer", "mentor", "mlh", "volunteer", "judge", "sponsor"]
ROLE_IDS = {name: get_int(f"{name.upper()}_ROLE_ID") for name in ATTENDEE_ROLES}

CLAIMS_FILE = os.getenv("CLAIMS_FILE", "claims.json")
EXTRAS_FILE = os.getenv("EXTRAS_FILE", "extra_attendees.json")
UPSTASH_URL = os.getenv("UPSTASH_REDIS_REST_URL", "").rstrip("/")
UPSTASH_TOKEN = os.getenv("UPSTASH_REDIS_REST_TOKEN", "")
CLAIMS_KEY = os.getenv("CLAIMS_KEY", "girlhacks:claims")
EXTRAS_KEY = os.getenv("EXTRAS_KEY", "girlhacks:extra_attendees")
AUDIT_REASON = "GirlHacks verified attendee:"

app = Flask(__name__)


@app.route('/')
def home():
    return "Bot is online", 200


def run_flask():
    app.run(host='0.0.0.0', port=PORT, use_reloader=False)


def keep_awake():
    if not PUBLIC_URL:
        logger.warning("RENDER_EXTERNAL_URL is not set, skipping the keep awake ping")
        return

    logger.info(f"Pinging {PUBLIC_URL} every {PING_SECONDS}s so Render does not sleep")
    while True:
        time.sleep(PING_SECONDS)
        try:
            requests.get(PUBLIC_URL, timeout=15)
        except Exception as e:
            logger.warning(f"Keep awake ping failed: {e}")


threading.Thread(target=run_flask, daemon=True).start()
threading.Thread(target=keep_awake, daemon=True).start()

intents = discord.Intents.default()
bot = commands.Bot(command_prefix="!", intents=intents)

attendees = {}
claimed_emails = {}
extra_attendees = {}
startup_done = False


def load_attendees():
    global attendees
    try:
        df = pd.read_csv("attendees.csv")
        df.columns = df.columns.str.strip().str.lower()
        if "email" not in df.columns:
            logger.error("attendees.csv does not have an email column")
            return []

        emails = df["email"].astype(str).str.strip().str.lower()
        if "role" in df.columns:
            roles = df["role"].astype(str).str.strip().str.lower()
        else:
            logger.warning("attendees.csv has no role column, everyone will only get the verified role")
            roles = pd.Series([""] * len(df))

        attendees = dict(zip(emails, roles))

        now_in_csv = [email for email in extra_attendees if email in attendees]
        for email in now_in_csv:
            extra_attendees.pop(email)
        if now_in_csv:
            logger.info(f"These added attendees are in the CSV now, the CSV role wins: {sorted(now_in_csv)}")

        attendees.update(extra_attendees)
        logger.info(f"Loaded {len(attendees)} attendee emails "
                    f"({len(extra_attendees)} added with /add_attendee)")

        unknown = {r for r in attendees.values() if r and r not in ROLE_IDS}
        if unknown:
            logger.warning(f"These roles in the CSV have no matching role id: {sorted(unknown)}")
        missing = [name for name in set(attendees.values()) if name in ROLE_IDS and not ROLE_IDS[name]]
        if missing:
            logger.warning(f"These roles are used in the CSV but their env variable is not set: {sorted(missing)}")

        return now_in_csv
    except Exception as e:
        logger.error(f"Could not read attendees.csv: {e}")
        return []


def is_registered(email):
    return email in attendees


def upstash_ready():
    return bool(UPSTASH_URL and UPSTASH_TOKEN)


def read_from_upstash(key):
    response = requests.get(
        f"{UPSTASH_URL}/get/{key}",
        headers={"Authorization": f"Bearer {UPSTASH_TOKEN}"},
        timeout=10,
    )
    response.raise_for_status()
    stored = response.json().get("result")
    if not stored:
        return {}
    return json.loads(stored)


def write_to_upstash(key, data):
    response = requests.post(
        f"{UPSTASH_URL}/set/{key}",
        headers={"Authorization": f"Bearer {UPSTASH_TOKEN}"},
        data=json.dumps(data),
        timeout=10,
    )
    response.raise_for_status()


def read_from_file(path):
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def write_to_file(path, data):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)


def load_store(key, path, label):
    if upstash_ready():
        try:
            data = read_from_upstash(key)
            logger.info(f"Loaded {len(data)} {label} from Upstash")
            return data
        except Exception as e:
            logger.error(f"Upstash read failed for {label}: {e}")
    else:
        logger.warning(f"Upstash is not set up, {label} will reset when Render redeploys")

    try:
        data = read_from_file(path)
        logger.info(f"Loaded {len(data)} {label} from {path}")
        return data
    except FileNotFoundError:
        logger.info(f"No saved {label} yet")
        return {}
    except Exception as e:
        logger.error(f"Could not read {path}: {e}")
        return {}


def save_store(key, path, label, data):
    try:
        write_to_file(path, data)
    except Exception as e:
        logger.error(f"Could not write {path}: {e}")

    if upstash_ready():
        try:
            write_to_upstash(key, data)
            logger.info(f"Saved {len(data)} {label} to Upstash")
        except Exception as e:
            logger.error(f"Upstash write failed for {label}: {e}")


def load_claims():
    global claimed_emails
    claimed_emails = {email: int(user_id)
                      for email, user_id in load_store(CLAIMS_KEY, CLAIMS_FILE, "claims").items()}


def save_claims():
    save_store(CLAIMS_KEY, CLAIMS_FILE, "claims",
               {email: str(user_id) for email, user_id in claimed_emails.items()})


def load_extras():
    global extra_attendees
    extra_attendees = {email.strip().lower(): str(role).strip().lower()
                       for email, role in load_store(EXTRAS_KEY, EXTRAS_FILE, "added attendees").items()}


def save_extras():
    save_store(EXTRAS_KEY, EXTRAS_FILE, "added attendees", extra_attendees)


async def save_claims_async():
    await asyncio.to_thread(save_claims)


async def save_extras_async():
    await asyncio.to_thread(save_extras)


async def add_claim(email, user_id):
    claimed_emails[email] = user_id
    await save_claims_async()


def claimed_by(email):
    return claimed_emails.get(email)


async def recover_claims(guild):
    if not GUILD_ID:
        logger.warning("GUILD_ID is not set, slash commands will not sync to your server")

    if not VERIFIED_ROLE_ID:
        return

    pattern = re.compile(re.escape(AUDIT_REASON) + r"\s*(\S+@\S+)")
    recovered = 0

    try:
        async for entry in guild.audit_logs(action=discord.AuditLogAction.member_role_update, limit=500):
            if not entry.reason or entry.target is None:
                continue
            if entry.user is None or entry.user.id != bot.user.id:
                continue
            match = pattern.search(entry.reason)
            if not match:
                continue
            email = match.group(1).strip().lower()
            if email not in claimed_emails:
                claimed_emails[email] = entry.target.id
                recovered += 1
    except discord.Forbidden:
        logger.warning("Bot needs the View Audit Log permission to recover old claims")
        return
    except Exception as e:
        logger.error(f"Could not read the audit log: {e}")
        return

    if recovered:
        logger.info(f"Recovered {recovered} claims from the audit log")
        await save_claims_async()


def roles_for(guild, email):
    verified = guild.get_role(VERIFIED_ROLE_ID)
    if verified is None:
        logger.error(f"Verified role {VERIFIED_ROLE_ID} not found in guild {guild.id}")

    role_name = attendees.get(email, "")
    role_id = ROLE_IDS.get(role_name)

    extra = None
    if role_name and not role_id:
        logger.warning(f"No role id configured for '{role_name}', {email} only gets the verified role")
    elif role_id:
        extra = guild.get_role(role_id)
        if extra is None:
            logger.error(f"Role {role_id} for '{role_name}' not found in guild {guild.id}")

    return verified, extra, role_name


async def add_single_role(member, role, email):
    if role is None or role in member.roles:
        return True
    try:
        await member.add_roles(role, reason=f"{AUDIT_REASON} {email}")
        return True
    except discord.Forbidden:
        logger.warning(f"Cannot assign '{role.name}' to {member}, the bot role sits below it")
        return False
    except discord.HTTPException as e:
        logger.error(f"Discord rejected '{role.name}' for {member}: {e}")
        return False


async def assign_roles(member, email):
    verified, extra, role_name = roles_for(member.guild, email)

    if verified is None:
        return None, False, False

    already_verified = verified in member.roles

    if not await add_single_role(member, verified, email):
        return False, False, already_verified

    extra_ok = await add_single_role(member, extra, email)

    logger.info(f"Verified {member} ({member.id}) as {email}, role '{role_name or 'none'}' "
                f"{'assigned' if extra_ok else 'needs to be added by hand'}")

    return True, extra_ok, already_verified


async def give_verified_role(interaction, email):
    member = interaction.user
    verified_ok, extra_ok, already_verified = await assign_roles(member, email)
    role_name = attendees.get(email, "")

    if verified_ok is None:
        await interaction.followup.send(
            "❌ Verified role not found. Please let an organizer know.", ephemeral=True)
        return False

    if not verified_ok:
        await interaction.followup.send(
            "❌ I do not have permission to give you the verified role. Please let an organizer know.",
            ephemeral=True)
        return False

    if extra_ok and already_verified:
        await interaction.followup.send("✅ You are already verified!", ephemeral=True)
    elif extra_ok:
        await interaction.followup.send(
            "✅ You are verified! Welcome to GirlHacks 2026 🎉", ephemeral=True)
    else:
        label = role_name.title() if role_name else "extra"
        await interaction.followup.send(
            "✅ You are verified and the rest of the server is open to you!\n\n"
            f"Your **{label}** role has to be added by hand, an organizer will sort that out shortly.",
            ephemeral=True)

    return True


class EmailModal(ui.Modal, title="GirlHacks Email Verification"):
    email_input = ui.TextInput(label="Registration Email", placeholder="attendee@example.com")

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        email = self.email_input.value.strip().lower()
        logger.info(f"{interaction.user} ({interaction.user.id}) submitted {email}")

        if not is_registered(email):
            logger.warning(f"{email} is not on the attendee list")
            await interaction.followup.send(
                "❌ That email is not on our attendee list.\n\n"
                "Double check the email you registered with, or message an organizer if you "
                "think this is a mistake.",
                ephemeral=True,
            )
            return

        owner_id = claimed_by(email)
        if owner_id is not None and owner_id != interaction.user.id:
            logger.warning(f"{email} is already claimed by {owner_id}, {interaction.user.id} tried to reuse it")
            await interaction.followup.send(
                "❌ That email has already been used by another Discord account.\n\n"
                "If that was not you, please contact an organizer.",
                ephemeral=True,
            )
            return

        if await give_verified_role(interaction, email):
            await add_claim(email, interaction.user.id)


class VerifyView(ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @ui.button(label="Verify Here 🔒", style=discord.ButtonStyle.primary, custom_id="persistent_verify_button")
    async def verify_button(self, interaction: discord.Interaction, button: ui.Button):
        await interaction.response.send_modal(EmailModal())


@bot.event
async def on_ready():
    global startup_done
    logger.info(f"Connected to Discord as {bot.user} ({bot.user.id})")

    if startup_done:
        logger.info("Reconnected, skipping startup work")
        return

    startup_done = True
    bot.add_view(VerifyView())

    await asyncio.to_thread(load_extras)
    if await asyncio.to_thread(load_attendees):
        await save_extras_async()
    await asyncio.to_thread(load_claims)

    if claimed_emails:
        logger.info("Claims loaded from storage, no need to read the audit log")
    else:
        guild = bot.get_guild(GUILD_ID)
        if guild is None:
            logger.warning(f"Guild {GUILD_ID} not found, skipping claim recovery")
        else:
            await recover_claims(guild)

    if SYNC_ON_START:
        await sync_commands()
    else:
        logger.info("Skipping command sync, run /sync if the commands look out of date")


async def sync_commands():
    try:
        target = discord.Object(id=GUILD_ID)
        bot.tree.copy_global_to(guild=target)
        synced = await bot.tree.sync(guild=target)
        logger.info(f"Synced {len(synced)} commands to guild {GUILD_ID}")
        return len(synced)
    except discord.HTTPException as e:
        logger.error(f"Command sync failed: {e}")
        return None
    except Exception as e:
        logger.error(f"Command sync failed: {e}")
        return None


@bot.tree.command(name="reload_attendees", description="Reload the attendee list from the CSV (Admin only)")
@app_commands.checks.has_permissions(administrator=True)
async def reload_attendees(interaction: discord.Interaction):
    await interaction.response.defer(ephemeral=True)
    await asyncio.to_thread(load_extras)
    now_in_csv = await asyncio.to_thread(load_attendees)

    message = f"Attendee list reloaded, {len(attendees)} emails loaded."
    if now_in_csv:
        await save_extras_async()
        message += (f"\n{len(now_in_csv)} email(s) added during the event are in the CSV now, "
                    f"so the CSV role is being used for them: {', '.join(sorted(now_in_csv))}")

    await interaction.followup.send(message, ephemeral=True)


@bot.tree.command(name="release_email", description="Free an email so it can verify a new account (Admin only)")
@app_commands.checks.has_permissions(administrator=True)
@app_commands.describe(email="The registration email to release")
async def release_email(interaction: discord.Interaction, email: str):
    key = email.strip().lower()
    if claimed_emails.pop(key, None) is None:
        await interaction.response.send_message(f"No account has claimed **{key}**.", ephemeral=True)
        return
    await save_claims_async()
    logger.info(f"{interaction.user} released {key}")
    await interaction.response.send_message(f"Released **{key}**, it can be used again.", ephemeral=True)


@bot.tree.command(name="sync", description="Re-register the slash commands with Discord (Admin only)")
@app_commands.checks.has_permissions(administrator=True)
async def sync(interaction: discord.Interaction):
    await interaction.response.defer(ephemeral=True)
    count = await sync_commands()
    if count is None:
        await interaction.followup.send(
            "Command sync failed, check the Render logs. Do not run this repeatedly, "
            "Discord rate limits it.", ephemeral=True)
    else:
        await interaction.followup.send(f"Synced {count} commands.", ephemeral=True)


@bot.tree.command(name="check_email", description="Look up an email in the attendee list (Admin only)")
@app_commands.checks.has_permissions(administrator=True)
@app_commands.describe(email="The registration email to look up")
async def check_email(interaction: discord.Interaction, email: str):
    key = email.strip().lower()
    lines = [f"**{key}**"]

    if key in attendees:
        role_name = attendees[key]
        source = "added with /add_attendee" if key in extra_attendees else "from the CSV"
        lines.append(f"On the attendee list ({source})")
        if not role_name:
            lines.append("Role: none listed, would only get the verified role")
        elif not ROLE_IDS.get(role_name):
            lines.append(f"Role: `{role_name}` but no role id is configured for it")
        else:
            role = interaction.guild.get_role(ROLE_IDS[role_name])
            lines.append(f"Role: {role.mention if role else role_name} "
                         f"{'' if role else '(role id not found in this server)'}")
    else:
        lines.append("Not on the attendee list, this email cannot verify")

    owner_id = claimed_by(key)
    if owner_id is None:
        lines.append("Not claimed yet")
    else:
        member = interaction.guild.get_member(owner_id)
        who = member.mention if member else f"user id `{owner_id}` (no longer in the server)"
        lines.append(f"Claimed by {who}")
        lines.append("Use `/release_email` if they need to verify on a different account")

    await interaction.response.send_message("\n".join(lines), ephemeral=True)


@bot.tree.command(name="verify_user", description="Verify someone manually and give them their roles (Admin only)")
@app_commands.checks.has_permissions(administrator=True)
@app_commands.describe(member="The Discord member to verify", email="The email they registered with")
async def verify_user(interaction: discord.Interaction, member: discord.Member, email: str):
    await interaction.response.defer(ephemeral=True)
    key = email.strip().lower()
    notes = []

    if key not in attendees:
        await interaction.followup.send(
            f"**{key}** is not on the attendee list. Add them with `/add_attendee` first, "
            f"or double check the spelling with `/check_email`.", ephemeral=True)
        return

    owner_id = claimed_by(key)
    if owner_id is not None and owner_id != member.id:
        notes.append(f"Took **{key}** from user id `{owner_id}` and gave it to {member.mention}")

    verified_ok, extra_ok, already_verified = await assign_roles(member, key)
    role_name = attendees.get(key, "")

    if verified_ok is None:
        await interaction.followup.send(
            "Verified role not found in this server, check `VERIFIED_ROLE_ID`.", ephemeral=True)
        return

    if not verified_ok:
        await interaction.followup.send(
            "I do not have permission to assign the verified role, the bot role is too low in the list.",
            ephemeral=True)
        return

    await add_claim(key, member.id)
    logger.info(f"{interaction.user} manually verified {member} ({member.id}) as {key}")

    if already_verified:
        notes.append("They already had the verified role")
    if role_name and not extra_ok:
        notes.append(f"Could not assign the **{role_name.title()}** role, add it by hand")
    elif role_name:
        notes.append(f"Gave them the **{role_name.title()}** role")
    else:
        notes.append("No role listed for them, verified only")

    summary = f"Verified {member.mention} as **{key}**.\n" + "\n".join(f"- {note}" for note in notes)
    await interaction.followup.send(summary, ephemeral=True)


@bot.tree.command(name="add_attendee", description="Add an email to the attendee list right away (Admin only)")
@app_commands.checks.has_permissions(administrator=True)
@app_commands.describe(email="The email to add", role="Which role they should get")
@app_commands.choices(role=[app_commands.Choice(name=name.title(), value=name) for name in ATTENDEE_ROLES])
async def add_attendee(interaction: discord.Interaction, email: str, role: app_commands.Choice[str]):
    await interaction.response.defer(ephemeral=True)
    key = email.strip().lower()

    extra_attendees[key] = role.value
    attendees[key] = role.value
    await save_extras_async()
    logger.info(f"{interaction.user} added {key} as {role.value}")

    message = (f"Added **{key}** as **{role.name}**. They can click Verify Here now.\n"
               f"Remember to add them to `attendees.csv` as well so the list stays correct.")
    if not ROLE_IDS.get(role.value):
        message += f"\nHeads up: `{role.value.upper()}_ROLE_ID` is not set, so they will only get verified."

    await interaction.followup.send(message, ephemeral=True)


@bot.tree.command(name="setup_verify", description="Post the verification message with the button (Admin only)")
@app_commands.checks.has_permissions(administrator=True)
async def setup_verify(interaction: discord.Interaction):
    embed = discord.Embed(
        title="Welcome to GirlHacks 2026! 🎉",
        description="To get access to the rest of the server, verify your registration email below.\n\n"
                    "1️⃣ Click the **Verify Here 🔒** button.\n"
                    "2️⃣ Enter the email address you registered with.\n"
                    "3️⃣ That is it, the rest of the server unlocks right away.",
        color=discord.Color.blurple()
    )
    await interaction.channel.send(embed=embed, view=VerifyView())
    await interaction.response.send_message("Verification message posted.", ephemeral=True)


def main():
    if not TOKEN:
        logger.error("DISCORD_TOKEN is not set")
        threading.Event().wait()
        return

    if not GUILD_ID:
        logger.warning("GUILD_ID is not set, slash commands will not sync to your server")

    if not VERIFIED_ROLE_ID:
        logger.warning("VERIFIED_ROLE_ID is not set, nobody will get a role")

    try:
        bot.run(TOKEN.strip(), log_handler=None)
    except discord.LoginFailure:
        logger.error("Discord rejected DISCORD_TOKEN")
        threading.Event().wait()


if __name__ == "__main__":
    main()
