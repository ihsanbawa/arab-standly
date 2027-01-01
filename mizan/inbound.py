"""Inbound text replies: RSVP or check in by SMS when Discord buttons do not show up.

Twilio POSTs each reply to /twilio/sms. The request is trusted only if its
X-Twilio-Signature matches TWILIO_WEBHOOK_URL (the exact public URL configured in the
Twilio console) signed with the account auth token. Without that variable the route
stays off and texts keep pointing people to Discord.
"""
import asyncio
import base64
import hashlib
import hmac
import logging
import os
import re
from datetime import datetime
from zoneinfo import ZoneInfo
from xml.sax.saxutils import escape

import discord
from aiohttp import web

from .content import roast
from .core import RuleError, stamp

log = logging.getLogger("mizan.inbound")

YES = {"yes", "y", "yeah", "yep", "yup", "coming", "in", "naam", "1"}
NO = {"no", "n", "nope", "cant", "cannot", "out", "la", "2"}
HERE = {"here", "ack", "ok", "okay", "present"}
STOP = {"stop", "stopall", "unsubscribe", "cancel", "end", "quit"}
START = {"start", "unstop"}
HELP = "Text RSVP for the current class, or HERE to check in. STOP ends texts."
CODED_RSVP = re.compile(r"^\s*(yes|no)\s+([0-9]+-\S*)", re.IGNORECASE)


def signature(url, params, token):
    payload = url + "".join(key + params[key] for key in sorted(params))
    return base64.b64encode(hmac.new(token.encode(), payload.encode(), hashlib.sha1).digest()).decode()


def keyword(body):
    words = re.sub(r"[^a-z0-9 ]", "", (body or "").lower()).split()
    return words[0] if words else ""


def discord_link(store, message_id=None):
    guild, channel = store.get("guild_id"), store.get("channel_id")
    if not guild or not channel:
        return ""
    base = f"https://discord.com/channels/{guild}/{channel}"
    return f"{base}/{message_id}" if message_id else base


def reschedule_link(store, session):
    poll = store.one("SELECT message_id FROM polls WHERE session_id=? AND revision=? AND status='open' "
                     "AND deadline>? AND message_id IS NOT NULL ORDER BY id DESC LIMIT 1",
                     (session["id"], session["revision"], stamp(store.clock())))
    if poll:
        return discord_link(store, poll["message_id"]), "Open the rescheduling poll"
    notice = store.get(f"sms_suggest:{session['id']}:{session['revision']}")
    if notice:
        return discord_link(store, notice), "Tap Suggest my replacement time"
    return discord_link(store, session["message_id"]), "Open the class card and tap I can't"


def class_time(store, session):
    return datetime.fromisoformat(session["start_at"]).astimezone(ZoneInfo(store.tz)).strftime("%a %b %d, %I:%M %p CT")


def rsvp_code(session):
    return f"{session['id']}-{session['revision']}"


def rsvp_instructions(session):
    code = rsvp_code(session)
    return f"Reply YES {code} to attend or NO {code} if you can't."


def current_rsvp_prompt(store, session):
    return f"Class #{session['id']} is {class_time(store, session)}. {rsvp_instructions(session)}"


def open_class(store, uid):
    session=store.active_class()
    if not session or session['status']!='scheduled' or session['start_at']<=stamp(store.clock()): return None
    return session if store.one('SELECT 1 FROM session_members WHERE session_id=? AND user_id=?',(session['id'],uid)) else None



async def check_in(bot, uid):
    """Acknowledge every pending member-triggered WUPHF for this person."""
    jobs = bot.store.rows(
        "SELECT id,message_id FROM wuphf_jobs WHERE user_id=? AND source='manual' "
        "AND state IN ('waiting_sms','waiting_call','sending_sms','sending_call')",
        (uid,),
    )
    for job in jobs:
        with bot.store.db:
            bot.store.db.execute("UPDATE wuphf_jobs SET state='acknowledged' WHERE id=?", (job["id"],))
        if not job["message_id"]:
            continue
        try:
            channel = await bot.channel()
            message = await channel.fetch_message(job["message_id"])
            await message.edit(
                content=f"✅ <@{uid}> checked in by text. The telephone department stands down.", view=None
            )
        except discord.HTTPException:
            pass
    return len(jobs)


async def rsvp(bot, uid, coming, code=None):
    session = open_class(bot.store, uid)
    if not session:
        return "There is no open class to RSVP for right now."
    sid, revision = session["id"], session["revision"]
    if code is None:
        last = bot.store.one("SELECT session_id,revision FROM wuphf_jobs WHERE source='auto' AND user_id=? AND (sms_sent IS NOT NULL OR call_sent IS NOT NULL) ORDER BY COALESCE(call_sent,sms_sent) DESC,id DESC LIMIT 1", (uid,))
        if last and (last['session_id'], last['revision']) != (sid, revision):
            return "Your last reminder was for an older plan. No RSVP changed. " + current_rsvp_prompt(bot.store, session)
    elif code != rsvp_code(session):
        return "That RSVP code is out of date or invalid. No RSVP changed. " + current_rsvp_prompt(bot.store, session)
    await check_in(bot, uid)
    response = "coming" if coming else "unavailable"
    previous = bot.store.one("SELECT response FROM rsvps WHERE session_id=? AND revision=? AND user_id=?", (sid, revision, uid))
    if previous and previous["response"] == response:
        penalty = bot.store.one("SELECT points FROM penalties WHERE session_id=? AND user_id=?", (sid, uid))
    else:
        penalty = bot.store.answer(sid, uid, coming, revision)
    try:
        await bot.update_card(sid)
    except Exception as exc:
        log.warning("SMS RSVP saved; Discord update deferred: %s", type(exc).__name__)
        bot.store.set(f"sms_card_refresh:{sid}", True)
    if coming:
        return f"Saved: you're coming to class #{sid}, {class_time(bot.store, session)}. See you at class."
    from .flow import SuggestionReminder
    points = penalty["points"] if penalty else 0
    try:
        message = await bot.notify_once(
            f'decline:{sid}:{revision}:{uid}:{points}',
            f"<@{uid}> can't make class (answered by text). **Al-Mizan {points}**. They need to suggest "
            "another time. The time moves automatically only when all four agree.\n" + roast(sid + uid, bot.store, uid),
            view=SuggestionReminder(bot,sid,revision),
        )
        if isinstance(getattr(message, "id", None), int):
            bot.store.set(f"sms_suggest:{sid}:{revision}", message.id)
    except Exception as exc:
        log.warning("SMS decline notice deferred: %s", type(exc).__name__)
    link, action = reschedule_link(bot.store, session)
    saved = f"Saved: you can't make class #{sid}. Al-Mizan {points}."
    return f"{saved} {action} to suggest another time: {link}" if link else f"{saved} Open Discord to suggest another time."



async def handle(bot, phone, body):
    """Return the text to send back. Never raises: Twilio must always get an answer."""
    uid = bot.wuphf.member_for(phone)
    if uid is None:
        return "This number is not on the class roster."
    word = keyword(body)
    coded = CODED_RSVP.match(body or "")
    try:
        if word in STOP:
            bot.store.set(f"nudges:{uid}", {"sms": False, "calls": False, "early": False})
            with bot.store.db:
                bot.store.db.execute(
                    "UPDATE wuphf_jobs SET state='stopped' WHERE user_id=? "
                    "AND state IN ('waiting_sms','waiting_call','sending_sms','sending_call')",
                    (uid,),
                )
            return "Texts stopped. Discord reminders still work."
        if word in START:
            bot.store.set(f"nudges:{uid}", {"sms": True, "calls": True, "early": False})
            return "Texts resumed. Quiet hours are 9 PM to 8 AM."
        if word in HERE:
            return (
                "Checked in. The telephone department stands down."
                if await check_in(bot, uid)
                else "Nobody is looking for you right now. " + HELP
            )
        if word == "rsvp":
            session = open_class(bot.store, uid)
            return current_rsvp_prompt(bot.store, session) if session else "There is no open class to RSVP for right now."
        if coded:
            return await rsvp(bot, uid, coded[1].lower() == "yes", coded[2].rstrip(".!"))
        if word in YES or word in NO:
            return await rsvp(bot, uid, word in YES)
        return HELP
    except RuleError as exc:
        return str(exc)
    except Exception as exc:  # noqa: BLE001 - a text reply must not take the web server down.
        log.error("Inbound text failed: %s", type(exc).__name__)
        return "Something failed. Please answer in Discord."


async def refresh_cards(bot):
    for row in bot.store.rows("SELECT key FROM settings WHERE key LIKE 'sms_card_refresh:%' AND value='true'"):
        sid = int(row["key"].split(":")[1])
        try:
            await bot.update_card(sid, create=True)
            bot.store.set(row["key"], False)
        except Exception as exc:
            log.warning("SMS card refresh deferred: %s", type(exc).__name__)


def attach(bot, app):
    lock = asyncio.Lock()

    async def sms(request):
        url, token = os.getenv("TWILIO_WEBHOOK_URL"), os.getenv("TWILIO_AUTH_TOKEN")
        if not url or not token:
            return web.Response(status=404)
        form = {key: str(value) for key, value in (await request.post()).items()}
        given = request.headers.get("X-Twilio-Signature", "")
        if not hmac.compare_digest(given, signature(url, form, token)):
            return web.Response(status=403)
        # Twilio may retry a webhook. Serialize delivery and persist its result.
        async with lock:
            sid = form.get("MessageSid", "")
            key = f"sms_receipt:{sid}" if re.fullmatch(r"[A-Za-z0-9]{3,64}", sid) else None
            reply = bot.store.get(key) if key else None
            if reply is None:
                reply = await handle(bot, form.get("From", ""), form.get("Body", ""))
                if key:
                    bot.store.set(key, reply)
        return web.Response(
            text=f'<?xml version="1.0" encoding="UTF-8"?><Response><Message>{escape(reply)}</Message></Response>',
            content_type="text/xml",
        )

    app.router.add_post("/twilio/sms", sms)
