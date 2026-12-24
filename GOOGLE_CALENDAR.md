# Google Calendar integration

Stanley's records are authoritative. This is an optional one-way projection to a
dedicated calendar, never the primary calendar. Google Calendar RSVP responses do
not change Stanley's RSVP records; use the Discord card or the text reply instead.

## Set up privately

1. In the intended organizer's Google Calendar, create a secondary calendar
   named **Arab Standly**. Copy its Calendar ID from Settings → Integrate calendar.
2. In a Google Cloud project owned by that organizer, enable the Google Calendar
   API. Create an OAuth client and configure its consent screen appropriately.
   Authorize the organizer with the scope
   `https://www.googleapis.com/auth/calendar.events` and offline access. Use
   an OAuth refresh token obtained through your authorized OAuth flow (not a
   service account without domain-wide delegation, since the bot sends invites).
   For an external app, testing-mode refresh tokens can expire after seven days;
   configure the consent screen for ongoing authorized use before relying on it.
3. Add these values to the production Railway service variables, not GitHub:
   `GOOGLE_CALENDAR_ID`, `GOOGLE_CALENDAR_CLIENT_ID`,
   `GOOGLE_CALENDAR_CLIENT_SECRET`, `GOOGLE_CALENDAR_REFRESH_TOKEN`.
4. With the four participants' permission, set
   `GOOGLE_CALENDAR_ATTENDEES_JSON` to a JSON object mapping their Discord IDs
   to their email addresses, e.g. `{"123":"member@example.com",...}`.
   Exactly four distinct emails are required; never paste real secrets into chat.
5. Set `GOOGLE_CALENDAR_ENABLED=true` last. The next integration reconciliation
   (every 60 seconds) creates an event for the active announced future class and
   emails all four guests. Verify the event on the dedicated calendar, and that
   at least one participant receives their invitation.

## Lifecycle

- A future announced active class creates one tentative event.
- The event becomes confirmed after all four accept in Stanley. A decline labels
  it rescheduling pending; the date stays unchanged while the group votes.
- After unanimous agreement, the event is patched in place with the new date,
  time, and Discord card link. Location, topic, preparation and Quizlet links
  also sync. No recurring series or competing time choices are created.
- Skipped, cancelled/needs-replacement, and inactive future plans have their
  previously managed events cancelled. When a replacement is agreed after
  cancellation, the bot creates a new event ID. Completed events stay as history.
- Only the active future announced class is imported when first enabling.
  Historical and unrelated calendar entries are left alone.
- ID reservation and stored state prevent duplicate inserts on reconnect/restart.
  Provider errors retry in an independent loop and do not block Discord.
  Native Calendar RSVP statuses are preserved when the attendee list is unchanged.
- Event updates email guests when the class state/details change. Calendar edits
  made outside Stanley are not imported; manage the event through Stanley.
- If changing calendars, reconcile existing managed events first. Disabling
  leaves calendar events untouched; it stops new writes.

## SMS production activation

The existing individual SMS reminders remain usable without an inbound webhook.
In Railway generate a public HTTPS domain for the bot's port 8080. In the Twilio
number's Messaging settings set the incoming message webhook to
`https://<domain>/twilio/sms`, HTTP POST. Then set Railway's
`TWILIO_WEBHOOK_URL` to the exact same URL (including path and scheme). This
enables YES/NO/HERE reply instructions; requests must have a valid Twilio
signature. Verify with one consenting roster member and a real RSVP. A missing
webhook leaves Discord links in reminder texts rather than advertising a broken
reply pathway.
