"""One-way reconciliation of Stanley's active class to a dedicated Google Calendar.

The calendar is a projection, not a second scheduling authority. OAuth credentials
and the four recipient emails stay in private environment variables.
"""
import hashlib
import json
import logging
import os
import re
import time
import uuid
from datetime import datetime, timedelta
from urllib.parse import quote

import aiohttp

from . import progress
from .core import RuleError
from .inbound import discord_link

log = logging.getLogger(__name__)
PREFIX = "google_calendar:event:"


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


class CalendarSync:
    def __init__(self, store):
        self.store = store
        self.token = None
        self.expires = 0

    @property
    def enabled(self):
        return os.getenv("GOOGLE_CALENDAR_ENABLED", "false").lower() == "true"

    def config(self):
        calendar = os.getenv("GOOGLE_CALENDAR_ID", "").strip()
        credentials = {k: os.getenv("GOOGLE_CALENDAR_" + k.upper(), "") for k in
                       ("client_id", "client_secret", "refresh_token")}
        try:
            emails = json.loads(os.getenv("GOOGLE_CALENDAR_ATTENDEES_JSON", "{}"))
            if not isinstance(emails, dict):
                raise ValueError()
            emails = {int(k): v.strip().lower() for k, v in emails.items()}
        except (ValueError, TypeError, AttributeError):
            raise RuleError("Invalid Google Calendar attendee mapping.") from None
        if (not calendar or calendar == "primary" or not all(credentials.values())
                or len(emails) != 4 or len(set(emails.values())) != 4
                or not all(re.fullmatch(r"[^\s@<>]+@[^\s@<>]+\.[^\s@<>]+", v) for v in emails.values())):
            raise RuleError("Google Calendar requires a dedicated calendar, OAuth credentials and four distinct attendee emails.")
        return calendar, credentials, emails

    async def access_token(self, client, credentials):
        if self.token and time.monotonic() < self.expires:
            return self.token
        async with client.post("https://oauth2.googleapis.com/token",
                               data={**credentials, "grant_type": "refresh_token"}) as response:
            if response.status != 200:
                raise RuleError(f"Google Calendar OAuth returned HTTP {response.status}.")
            data = await response.json()
        self.token = data["access_token"]
        self.expires = time.monotonic() + max(0, int(data.get("expires_in", 3600)) - 60)
        return self.token

    async def request(self, client, credentials, method, url, body=None):
        token = await self.access_token(client, credentials)
        options = {"headers": {"Authorization": "Bearer " + token}}
        if method != "GET":
            options["params"] = {"sendUpdates": "all"}
        if body is not None:
            options["json"] = body
        async with client.request(method, url, **options) as response:
            status = response.status
            if status == 401:
                self.token = None
            if status in (404, 409, 410):
                return status, None
            if status >= 400:
                raise RuleError(f"Google Calendar API returned HTTP {status}.")
            return status, None if status == 204 else await response.json()

    def payload(self, session, emails):
        sid = session["id"]
        participants = {m["user_id"] for m in self.store.participants(sid)}
        if participants != set(emails):
            raise RuleError("Google Calendar attendee mapping must match the four class participants.")
        confirmed = progress.locked(self.store, sid)
        state = "Confirmed" if confirmed else "Rescheduling pending" if self.store.has_conflict(session) else "Tentative"
        link = discord_link(self.store, session.get("message_id"))
        description = "\n".join([
            "Managed by Shaykh Standly. RSVP and reschedule in Discord or reply to Stanley's SMS.",
            "Topic: " + session["topic"],
            "Preparation: " + (session["prep"] or "Bring the vocabulary book, textbook and exercise book."),
            *[f"{name}: {url}" for name, url in self.store.quizlet_links(sid)],
            *([f"Class controls: {link}"] if link else []),
        ])
        start = datetime.fromisoformat(session["start_at"])
        return {
            "summary": f"Arabic class #{sid} · {state}",
            "status": "confirmed" if confirmed else "tentative",
            "start": {"dateTime": start.isoformat(), "timeZone": self.store.tz},
            "end": {"dateTime": (start + timedelta(minutes=session["duration"])).isoformat(), "timeZone": self.store.tz},
            "location": session["location"],
            "description": description,
            "attendees": [{"email": emails[uid]} for uid in sorted(participants)],
            "guestsCanModify": False,
            "guestsCanInviteOthers": False,
        }

    async def sync(self, client):
        if not self.enabled:
            return
        calendar, credentials, emails = self.config()
        base = "https://www.googleapis.com/calendar/v3/calendars/" + quote(calendar, safe="") + "/events"
        current = self.store.active_class()
        now = self.store.clock()
        records = self.store.rows("SELECT key,value FROM settings WHERE key LIKE ?", (PREFIX + "%",))
        # Never operate on a calendar different from the one originally configured.
        for row in records:
            state = json.loads(row["value"])
            if state["calendar"] != calendar and not state.get("deleted"):
                raise RuleError("Calendar ID changed; reconcile existing events before switching calendars.")
        # Delete only events that we reserved. Keep completed historical events.
        for row in records:
            state = json.loads(row["value"])
            if state.get("deleted") or state["calendar"] != calendar:
                continue
            sid = int(row["key"][len(PREFIX):])
            session = self.store.session(sid)
            if session["status"] == "held":
                continue
            if session["status"] in {"skipped", "needs_replacement"} or (
                    session["status"] == "scheduled" and datetime.fromisoformat(session["start_at"]) > now
                    and (not current or current["id"] != sid)):
                event_url = base + "/" + state["id"]
                if not state.get("digest"):
                    found, event = await self.request(client, credentials, "GET", event_url)
                    if found in (404, 410):
                        self.store.set(row["key"], {**state, "deleted": True})
                        continue
                    if found != 200 or event.get("extendedProperties", {}).get("private", {}).get("standlyEvent") != state["id"]:
                        raise RuleError("Refusing to delete an unverified Google Calendar event.")
                status, _ = await self.request(client, credentials, "DELETE", event_url)
                if status == 409:
                    raise RuleError("Google Calendar cancellation conflicted; retrying.")
                self.store.set(row["key"], {**state, "deleted": True})
        if (not current or current["status"] != "scheduled"
                or datetime.fromisoformat(current["start_at"]) <= now
                or not current["message_id"]):
            return
        sid = current["id"]
        key = PREFIX + str(sid)
        body = self.payload(current, emails)
        fingerprint = digest(body)
        state = self.store.get(key)
        if not state or state.get("deleted"):
            # Reserve before contacting Google. An uncertain create is retried using the same ID.
            state = {"calendar": calendar, "id": uuid.uuid4().hex, "digest": None}
            self.store.set(key, state)
        if state.get("digest") == fingerprint:
            return
        event_url = base + "/" + state["id"]
        if state.get("digest"):
            patch = dict(body)
            # Don't overwrite calendar invitees' native responses on unrelated changes.
            if state.get("attendees") == digest(body["attendees"]):
                patch.pop("attendees")
            status, _ = await self.request(client, credentials, "PATCH", event_url, patch)
        else:
            status, _ = await self.request(client, credentials, "POST", base,
                                           {**body, "id": state["id"],
                                            "extendedProperties": {"private": {"standlyEvent": state["id"]}}})
            if status == 409:
                found, event = await self.request(client, credentials, "GET", event_url)
                if found != 200 or event.get("extendedProperties", {}).get("private", {}).get("standlyEvent") != state["id"]:
                    raise RuleError("Google Calendar event ID conflict; refusing to change an unknown event.")
                patch = dict(body)
                patch.pop("attendees")
                status, _ = await self.request(client, credentials, "PATCH", event_url, patch)
        if status in (404, 410) and not state.get("digest"):
            raise RuleError("Google Calendar unavailable or event could not be created.")
        if status in (404, 410):
            # A deleted Google event ID may be reserved indefinitely. Recreate on the next tick.
            self.store.set(key, {**state, "deleted": True})
            return
        if status not in (200, 201):
            raise RuleError(f"Google Calendar sync returned HTTP {status}.")
        self.store.set(key, {**state, "digest": fingerprint, "attendees": digest(body["attendees"])})

    async def reconcile(self, client):
        """Provider failure must never block the Discord scheduler or expose private config."""
        try:
            await self.sync(client)
        except (RuleError, aiohttp.ClientError, TimeoutError, KeyError, ValueError) as exc:
            log.warning("Calendar sync deferred: %s", str(exc) if isinstance(exc, RuleError) else type(exc).__name__)
