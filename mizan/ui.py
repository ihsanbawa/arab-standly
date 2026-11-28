"""Button-first Discord workflows. Commands remain optional shortcuts."""
from __future__ import annotations

from datetime import datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import discord

from .core import RuleError, month_of, parse_local, stamp
from .prayer import defaults, upcoming


RSVP_LABELS = {'coming':'I can come', 'late':'I can come', 'unavailable':"I can't", 'change':"I can't"}


def safe(value):
    return discord.utils.escape_mentions(discord.utils.escape_markdown(str(value)))


def label(dt):
    if isinstance(dt, str):
        dt = datetime.fromisoformat(dt)
    return dt.astimezone(ZoneInfo('America/Chicago')).strftime('%a %b %d · %I:%M %p %Z')


class Menu(discord.ui.View):
    def __init__(self, bot, *, persistent=False):
        super().__init__(timeout=None if persistent else 900)
        self.bot = bot

    async def interaction_check(self, interaction):
        if self.__class__.__name__ not in {'Panel','DebugPanel'}:
            guard_context(self.bot,interaction)
        self.bot.check_guild(interaction)
        return True

    async def on_error(self, interaction, error, item):
        await self.bot.respond_error(interaction, error)

    def button(self, label, callback, *, style=discord.ButtonStyle.secondary, custom_id=None, row=None):
        b = discord.ui.Button(label=label, style=style, custom_id=custom_id, row=row)
        b.callback = callback
        self.add_item(b)
        return b

    def select(self, placeholder, options, callback):
        s = discord.ui.Select(placeholder=placeholder, options=options)
        async def selected(interaction):
            await callback(interaction, s.values[0])
        s.callback = selected
        self.add_item(s)
        return s


def guard_context(bot,interaction):
    if not hasattr(bot,'demo_owner') and bot.store.get('debug_channel_id') and getattr(interaction,'channel_id',None)==bot.store.get('debug_channel_id'):
        raise RuleError('This older panel is not part of the current test session. Use Start weekly rehearsal in this channel.')


async def send(interaction, text, view=None):
    message = getattr(interaction, 'message', None)
    private_menu = bool(getattr(getattr(message, 'flags', None), 'ephemeral', False)) and not getattr(message, 'embeds', [])
    if private_menu:
        # Keep guided menus in place; never replace the public panel or a class card.
        if interaction.response.is_done():
            await interaction.edit_original_response(content=text, embed=None, view=view)
        else:
            await interaction.response.edit_message(content=text, embed=None, view=view)
    elif interaction.response.is_done():
        await interaction.followup.send(text, ephemeral=True, **({'view': view} if view is not None else {}))
    else:
        await interaction.response.send_message(text, ephemeral=True, **({'view': view} if view is not None else {}))


class ConflictView(Menu):
    def __init__(self, bot, sid, revision):
        super().__init__(bot, persistent=True)
        async def alternatives(i):
            from .flow import suggest_menu
            bot.check_guild(i)
            await suggest_menu(bot,i,sid,i.user.id,revision)
        self.button('Suggest another time',alternatives,custom_id=f'standly:alternatives:{sid}:{revision}',style=discord.ButtonStyle.primary)


async def invoke(bot,interaction,name,**kwargs):
    await bot.actions[name].callback(interaction,**kwargs)


def guarded(bot,sid,revision):
    if bot.store.session(sid)['revision']!=revision:
        raise RuleError('This class has changed. Open its controls again.')


class Panel(Menu):
    def __init__(self, bot):
        super().__init__(bot, persistent=True)
        for title, action in [('Next class','nextclass'),('Al-Mizan','mizan'),('WUPHF','wuphf'),('Practice','resources'),('More','more')]:
            async def clicked(i, a=action):
                await route(bot, i, a)
            self.button(title, clicked, custom_id=f'standly:home:{action}')


async def more_menu(bot,interaction):
    view=Menu(bot)
    for title,action in [('Welcome / how it works','welcome'),('Stop my phone nudges','stopnudges'),('Resume my phone nudges','resumenudges')]:
        async def clicked(i,a=action):await invoke(bot,i,a)
        view.button(title,clicked)
    try:bot.require_ta(interaction)
    except RuleError:pass
    else:
        for title,action in [('Schedule / make-up class','schedule'),('Class controls / attendance','manage'),('Class roster','member'),('TA settings','settings')]:
            async def clicked(i,a=action):await route(bot,i,a)
            view.button(title,clicked)
    await send(interaction,'🦆 **More from the Shaykh**\nThe useful extras. The excuses department remains closed.',view)


async def ensure_panel(bot):
    if bot.store.get('panel_message_id'):
        return
    channel = await bot.channel()
    if not channel:
        return
    msg = await channel.send('🦆 **Shaykh Standly · Arabic Class**\nTap a button below. Fridays at IACC · default 4 PM Dallas time · 60 minutes.\nRSVPs, rescheduling, attendance and Al-Mizan all live here.', view=Panel(bot))
    bot.store.set('panel_message_id', msg.id)


class Form(discord.ui.Modal):
    def __init__(self, bot, title, fields, submit):
        super().__init__(title=title)
        self.bot, self.submit = bot, submit
        for name, value, required, placeholder in fields:
            self.add_item(discord.ui.TextInput(label=name, default=value or None,
                required=required, placeholder=placeholder, max_length=500,
                style=discord.TextStyle.short))

    async def on_submit(self, interaction):
        guard_context(self.bot,interaction)
        self.bot.check_guild(interaction)
        await self.submit(interaction, [str(x) for x in self.children])

    async def on_error(self, interaction, error):
        await self.bot.respond_error(interaction, error)


async def schedule_preview(bot, interaction, spec=None):
    bot.require_ta(interaction)
    if spec is None:
        active=bot.store.active_class()
        if active:
            view=Menu(bot)
            async def manage(i): await class_action(bot,i,'manage',active['id'])
            async def new_plan(i): await schedule_preview(bot,i,defaults(bot.store))
            view.button('Manage current class',manage,style=discord.ButtonStyle.primary)
            view.button('Plan a different class',new_plan)
            await send(interaction,f"**Already working on class #{active['id']} · {label(active['start_at'])}.**\nThe weekly job will wait. Use its controls to reschedule or skip it. Announcing a different class makes that the only active plan and pauses this one.",view)
            return
        spec = defaults(bot.store)
    start = spec['start']
    text = (f"**Announce this as the only active class?**\n📅 {label(start)} · {spec['duration']} minutes\n"
            f"📍 {safe(spec['location'])}\n📖 {safe(spec['topic'])}\n{safe(spec['prep'])}\n")
    text += f"\nRoster: **{len(bot.store.roster())}/4**. Invite everyone and use Class roster before announcing."
    view = Menu(bot)
    async def announce(i):
        bot.require_ta(i)
        if len(bot.store.roster()) != 4:
            raise RuleError('Select the four class members with Class roster first, so everyone receives this invitation.')
        await invoke(bot,i,'schedule',start=start.astimezone(ZoneInfo('America/Chicago')).isoformat(),
                     topic=spec['topic'], prep=spec['prep'], location=spec['location'], duration=spec['duration'])
    view.button('Announce & ask for RSVPs',announce,style=discord.ButtonStyle.success)
    async def edit(i):
        async def submitted(j, v):
            try:
                duration=int(v[4])
            except ValueError:
                raise RuleError('Duration must be a number of minutes.')
            updated=dict(start=parse_local(v[0],bot.store.tz),topic=v[1],prep=v[2],location=v[3],duration=duration)
            await schedule_preview(bot,j,updated)
        await i.response.send_modal(Form(bot,'Edit class (defaults filled)',[
            ('Start · Dallas time',start.astimezone(ZoneInfo('America/Chicago')).strftime('%Y-%m-%d %H:%M'),True,'YYYY-MM-DD HH:MM'),
            ('Lesson / topic',spec['topic'],True,''),('Preparation',spec['prep'],False,''),
            ('Location',spec['location'],True,''),('Minutes',str(spec['duration']),True,'60')],submitted))
    view.button('Edit details',edit)
    async def pick(i):
        bot.require_ta(i)
        from .datetime_picker import pick_datetime
        async def chosen(j,dt): await schedule_preview(bot,j,{**spec,'start':dt})
        await pick_datetime(bot,i,chosen,initial=start)
    view.button('Pick a date & time',pick)

    try:
        slots=upcoming(bot.store)
    except RuleError:
        slots=[]
    if slots:
        async def date_selected(i,v):
            await schedule_preview(bot,i,{**spec,'start':datetime.fromisoformat(v)})
        view.select('Choose another Friday',[
            discord.SelectOption(label=label(d),value=stamp(d)) for d in slots],date_selected)
    await send(interaction,text,view)


async def choose_class(bot, interaction, action, sid=None):
    if action not in {'rsvp','report','nextclass'}:
        bot.require_ta(interaction)
    if sid is None and action in {'rsvp','nextclass'}:
        current=bot.store.active_class()
        if not current:
            return await send(interaction,'No active class. The TA can schedule the next class from More.')
        sid=current['id']
    if sid is not None:
        return await class_action(bot,interaction,action,sid)
    if action in {'rsvp','report','nextclass','poll','cancel'}:
        rows=bot.store.rows("SELECT * FROM sessions WHERE status IN ('scheduled','needs_replacement') ORDER BY start_at DESC LIMIT 25")
    else:
        rows=bot.store.rows('SELECT * FROM sessions ORDER BY start_at DESC LIMIT 25')
    if not rows:
        view=Menu(bot)
        async def schedule(i): await route(bot,i,'schedule')
        view.button('Schedule class',schedule)
        await send(interaction,'No classes yet. Start with Schedule class.',view)
        return
    if len(rows)==1:
        return await class_action(bot,interaction,action,rows[0]['id'])
    view=Menu(bot)
    async def selected(i,v): await class_action(bot,i,action,int(v))
    view.select('Which class?',[
        discord.SelectOption(label=f"{label(s['start_at'])} · {s['status'].replace('_',' ')}"[:100],
            description=s['topic'][:100],value=str(s['id'])) for s in rows],selected)
    await send(interaction,'Choose a class — no class number needed.',view)


async def confirm(bot, interaction, text, callback, sid=None):
    view=Menu(bot)
    rev=bot.store.session(sid)['revision'] if sid is not None else None
    done=False
    async def yes(i):
        nonlocal done
        bot.require_ta(i)
        if sid is not None: guarded(bot,sid,rev)
        if done: raise RuleError('This action was already submitted. Open Status to check the result.')
        done=True
        try:
            await callback(i)
        except Exception:
            done=False
            raise
    view.button('Confirm',yes,style=discord.ButtonStyle.primary)
    async def no(i): await i.response.edit_message(content='No changes made.',view=None)
    view.button('Back / leave unchanged',no)
    await send(interaction,text,view)


async def choose_person(bot, interaction, sid, callback, *, title='Choose a person', optional=False):
    people=bot.store.participants(sid) if sid is not None else bot.store.roster()
    view=Menu(bot)
    options=[discord.SelectOption(label=p['name'][:100],value=str(p['user_id'])) for p in people[:24]]
    if optional: options.insert(0,discord.SelectOption(label='No individual penalty',value='none'))
    if not options: raise RuleError('Add the class roster first.')
    async def selected(i,v):
        bot.require_ta(i)
        if sid is not None and v!='none': bot.store.ensure_participant(sid,int(v))
        person=None if v=='none' else SimpleNamespace(id=int(v),display_name=next(p['name'] for p in people if p['user_id']==int(v)))
        await callback(i,person)
    view.select(title,options,selected)
    await send(interaction,title,view)


async def class_action(bot, interaction, action, sid):
    s=bot.store.session(sid)
    if action in {'rsvp','nextclass'}:
        from .bot import ClassView
        await interaction.response.send_message(embed=bot.card(sid),view=ClassView(bot,sid,s['revision']) if s['status']=='scheduled' and bot.store.is_active(sid) else None,ephemeral=True)
        return
    if action=='report':
        from .bot import ReportModal
        bot.store.ensure_participant(sid,interaction.user.id)
        await interaction.response.send_modal(ReportModal(bot,sid))
        return
    bot.require_ta(interaction)
    rev=s['revision']
    if action=='manage':
        view=Menu(bot)
        for name,a in [('Location & Quizlet links','details'),('Reschedule / poll','poll'),('Attendance exception','attendance'),
                       ('Class happened · add recap','recap'),("Class didn't happen",'cancel'),
                       ('Reopen confirmation','reopen'),('Waive penalty','waive'),('View replacement votes','confirm_slot'),('Skip class · no make-up','skip'),('Make this the active plan','activate')]:
            async def clicked(i,action=a):
                guarded(bot,sid,rev)
                await class_action(bot,i,action,sid)
            view.button(name,clicked)
        await send(interaction,f"**Class controls · {label(s['start_at'])}**\n{safe(s['topic'])} · {s['status'].replace('_',' ')}",view)
    elif action=='details':
        await details_menu(bot,interaction,sid)
    elif action in {'skip','activate'}:
        async def apply(i):
            bot.require_ta(i)
            previous=bot.store.active_class()
            if action=='skip': bot.store.skip_class(sid,i.user.id)
            else: bot.store.activate_class(sid,i.user.id)
            await i.response.defer(ephemeral=True)
            await bot.update_card(sid)
            if previous and previous['id']!=sid: await bot.update_card(previous['id'])
            await send(i,'Class skipped. Its reminders and replacement requests are stopped; no new penalty was added.' if action=='skip' else 'This is now the only active plan. Other class reminders are stopped.')
        await confirm(bot,interaction,
            f"Skip **class #{sid} · {label(s['start_at'])}** without a make-up? This stops its reminders and automatic invitations for this week. Existing score entries stay available for TA review." if action=='skip' else f"Use **class #{sid} · {label(s['start_at'])}** as the only active plan? Other classes will stop sending reminders, and the weekly job will wait for this one.",apply,sid)
    elif action=='recap':
        from .flow import Recap
        await send(interaction, 'What did we cover, and what is next?', Recap(bot,sid,rev))
    elif action=='poll':
        await poll_preview(bot,interaction,sid)
    elif action=='confirm_slot':
        await choose_poll(bot,interaction,sid=sid)
    elif action=='attendance':
        async def person_selected(i,p):
            view=Menu(bot)
            async def state(j,v):
                guarded(bot,sid,rev)
                async def apply(k): await invoke(bot,k,'attendance',class_id=sid,person=p,status=v,reason='Recorded through class controls')
                await confirm(bot,j,f"Record **{safe(p.display_name)}: {v}** for {label(s['start_at'])}?\nUnexcused absence: −2 and an Arabic roast. Present earns +1 only once class is confirmed held; excused/partial earn 0.",apply,sid)
            view.select('Attendance status',[discord.SelectOption(label=l,value=v) for l,v in [('Present','present'),('Absent · unexcused (−2)','absent'),('Excused (0)','excused'),('Partial (0)','partial')]],state)
            await send(i,f'Attendance for **{safe(p.display_name)}**',view)
        await choose_person(bot,interaction,sid,person_selected)
    elif action=='cancel':
        async def person_selected(i,p):
            async def apply(j): await invoke(bot,j,'cancel',class_id=sid,reason='Class did not happen; replacement needed',responsible=p)
            await confirm(bot,i,f"Mark **{label(s['start_at'])}** as not held and needing a replacement?\n"+ (f"**{safe(p.display_name)} receives −2 and an Arabic roast.**" if p else 'No individual penalty will be assigned.'),apply,sid)
        await choose_person(bot,interaction,sid,person_selected,title='Who is responsible? Choose no penalty for an excuse or group decision.',optional=True)
    elif action in {'classheld','reopen'}:
        async def apply(i): await invoke(bot,i,action,class_id=sid)
        text = ('Confirm this class happened? Accepted RSVPs count as present; record any attendance exceptions first. This counts toward the group’s two classes this month.' if action=='classheld' else 'Reopen this class? Its held-class and attendance credit will be removed. Financially audited months remain locked.')
        await confirm(bot,interaction,f"**{label(s['start_at'])}**\n{text}",apply,sid)
    elif action=='waive':
        async def person_selected(i,p):
            async def submitted(j,v):
                guarded(bot,sid,rev)
                await invoke(bot,j,'waive',class_id=sid,person=p,reason=v[0])
            await i.response.send_modal(Form(bot,'Why waive the penalty?', [('Reason','',True,'Emergency / mistaken record / other reason')],submitted))
        await choose_person(bot,interaction,sid,person_selected)


async def edit_quizlet_links(bot,interaction,sid=None):
    bot.require_ta(interaction)
    links=bot.store.quizlet_links(sid)
    revision=bot.store.session(sid)['revision'] if sid is not None else None
    fields=[]
    for n in range(2):
        name,url=links[n] if n<len(links) else ('','')
        fields.extend([(f'Set {n+1} title',name,False,'Name shown on the class card'),
                       (f'Set {n+1} Quizlet URL',url,False,'https://quizlet.com/... (blank removes set)')])
    async def submitted(i,v):
        bot.require_ta(i)
        updated=[(v[n].strip() or f'Quizlet set {n//2+1}',v[n+1]) for n in [0,2] if v[n+1].strip()]
        bot.store.set_quizlet_links(updated,i.user.id,sid,revision)
        await i.response.defer(ephemeral=True)
        if sid is not None:
            await bot.update_card(sid)
            await details_menu(bot,i,sid)
        else:
            await send(i,'**Default Quizlet sets saved for future new classes.**\n'+quizlet_text(bot.store.quizlet_links())+'\nExisting class cards keep their assigned sets; edit them from Class controls.')
    await interaction.response.send_modal(Form(bot,'Class Quizlet sets' if sid is not None else 'Default Quizlet sets',fields,submitted))


def quizlet_text(links):
    return '\n'.join(f'[{safe(name)}]({url})' for name,url in links) or 'No Quizlet sets assigned.'


async def details_menu(bot,interaction,sid):
    bot.require_ta(interaction)
    row=bot.store.session(sid)
    revision=row['revision']
    bot.store.editable_details(sid,revision)
    view=Menu(bot)
    async def save_location(i,value):
        bot.require_ta(i)
        changed=bot.store.set_location(sid,value,i.user.id,revision)
        await i.response.defer(ephemeral=True)
        await bot.update_card(sid)
        if changed and bot.store.is_active(sid):
            await bot.notify(f"📍 **Location updated · class #{sid}**\n{label(row['start_at'])}\nNow meeting at **{safe(value)}**. Your RSVP is still saved.")
        await details_menu(bot,i,sid)
    choices=['IACC Plano',"Bilal's house","Hammad's house"]
    view.select('Change location · saves immediately',[
        discord.SelectOption(label=place,value=place,default=place==row['location']) for place in choices],save_location)
    async def custom(i):
        async def submitted(j,v): await save_location(j,v[0])
        await i.response.send_modal(Form(bot,'Class location',[('Where are we meeting?',row['location'],True,'Place name / directions')],submitted))
    async def links(i): await edit_quizlet_links(bot,i,sid)
    async def choose_sets(i):
        from .quizlet import assign
        await assign(bot,i,sid)
    view.button('Choose chapter sets',choose_sets)
    view.button('Other location / directions',custom)
    view.button('Edit Quizlet links',links)
    await send(interaction,f"**Class #{sid} · Location & Quizlet links**\n{label(row['start_at'])}\n📍 **{safe(row['location'])}**\n\n"+quizlet_text(bot.store.quizlet_links(sid))+'\n\nOpen the links to check the set titles. Location and link edits keep all RSVPs and votes; time changes still use group agreement.',view)


async def poll_preview(bot,interaction,sid,slots=None):
    bot.require_ta(interaction)
    revision=bot.store.session(sid)['revision']
    if slots is None:
        slots=upcoming(bot.store,3)
    if len(slots)<2: raise RuleError('Choose at least two future replacement times.')
    view=Menu(bot)
    async def post(i):
        bot.require_ta(i)
        guarded(bot,sid,revision)
        due=min(bot.store.clock()+timedelta(hours=24),min(slots)-timedelta(hours=1))
        if due <= bot.store.clock(): raise RuleError('These times are too soon. Choose later alternatives.')
        await invoke(bot,i,'poll',class_id=sid,options=';'.join(stamp(d) for d in slots),deadline=stamp(due))
    view.button('Post availability poll',post,style=discord.ButtonStyle.success)
    async def edit(i):
        async def submitted(j,v):
            from .datetime_picker import parse_suggestion
            await poll_preview(bot,j,sid,[parse_suggestion(x,bot.store) for x in v if x.strip()])
        values=[d.astimezone(ZoneInfo('America/Chicago')).strftime('%Y-%m-%d %H:%M') for d in slots]
        await i.response.send_modal(Form(bot,'Alternative times · Dallas',[(f'Option {n+1}',values[n] if n<len(values) else '',n<2,'YYYY-MM-DD HH:MM') for n in range(3)],submitted))
    view.button('Edit alternatives',edit)
    await send(interaction,'**Proposed replacement times**\n'+'\n'.join(f'• {label(d)}' for d in slots)+'\n\nPoll runs up to 24 hours, ending at least an hour before the earliest option. A time locks automatically as soon as all four agree.',view)


async def choose_poll(bot,interaction,sid=None,pid=None):
    bot.check_guild(interaction)
    if pid is None:
        p=bot.store.one("SELECT id FROM polls WHERE status='open'"+(' AND session_id=?' if sid else '')+' ORDER BY id DESC LIMIT 1',(sid,) if sid else ())
        if not p: raise RuleError('No open poll. A participant who cannot attend can suggest a replacement time.')
        pid=p['id']
    from .availability import SharedPollView
    await interaction.response.send_message(embed=bot.poll_embed(pid),view=SharedPollView(bot,pid),ephemeral=True)


async def roster_menu(bot, interaction, active=True):
    bot.require_ta(interaction)
    view=Menu(bot)
    select=discord.ui.UserSelect(placeholder='Select class members',min_values=1,max_values=4)
    async def selected(i):
        bot.require_ta(i)
        people=list(select.values)
        if any(p.bot for p in people): raise RuleError('Choose people, not bots.')
        if active:
            ids={p['user_id'] for p in bot.store.roster()} | {p.id for p in people}
            if len(ids)>4: raise RuleError('This is a four-person class. Put inactive members on hiatus first.')
        for person in people:
            if getattr(getattr(person, 'guild', None), 'id', None) != i.guild_id:
                raise RuleError('Invite these people to Arabic Class first, then select them here.')
        for person in people: bot.store.member(person.id,person.display_name,active)
        await send(i,('Added to future classes: ' if active else 'On hiatus for future classes: ')+', '.join(safe(p.display_name) for p in people)+'. Existing class rosters stay unchanged.')
    select.callback=selected
    view.add_item(select)
    async def toggle(i): await roster_menu(bot,i,not active)
    view.button('Put members on hiatus' if active else 'Add / reactivate members',toggle)
    async def me(i):
        bot.require_ta(i)
        if len(bot.store.roster())>=4 and not any(p['user_id']==i.user.id for p in bot.store.roster()):
            raise RuleError('The four-person roster is full.')
        bot.store.member(i.user.id,i.user.display_name)
        await send(i,'You are on the roster. Invite the other three, then select them here.')
    view.button('Add me',me)
    await send(interaction,'**Class roster**\n'+('\n'.join(safe(p['name']) for p in bot.store.roster()) or 'No members yet.')+'\nChoose up to four people at once. Wednesday 6 PM invitations begin automatically when all four are on the roster.',view)


async def wuphf_menu(bot,interaction):
    bot.check_guild(interaction)
    view=Menu(bot)
    picker=discord.ui.UserSelect(placeholder='Who needs a WUPHF?',min_values=1,max_values=1)
    async def chosen(i):
        bot.check_guild(i)
        person=picker.values[0]
        if person.bot: raise RuleError('The duck does not telephone other robots.')
        from .escalation import create_manual
        await create_manual(bot,i,person.id)
    picker.callback=chosen
    view.add_item(picker)
    await send(interaction,'📣 **WUPHF someone**\nPick a classmate. They’ll get a public Discord ping and a text now, then a ruder text an hour later (announced here) if they do not check in. Roster members only. Their phone must be configured privately. Quiet hours and shared limits apply. /stopnudges stops phone nudges to yourself.',view)


async def settings_menu(bot,interaction):
    bot.require_ta(interaction)
    view=Menu(bot)
    async def pause(i):
        bot.require_ta(i)
        bot.store.set('automation_paused',not bot.store.get('automation_paused',False))
        await settings_menu(bot,i)
    view.button('Resume automatic invites & reminders' if bot.store.get('automation_paused',False) else 'Pause automatic invites & reminders',pause)
    async def weekly(i):
        bot.require_ta(i)
        bot.store.set('weekly_invites',not bot.store.get('weekly_invites',True))
        await settings_menu(bot,i)
    view.button('Pause weekly invites' if bot.store.get('weekly_invites',True) else 'Enable weekly invites',weekly)
    async def class_hour(i,v):
        bot.require_ta(i)
        bot.store.set('class_hour',int(v))
        await settings_menu(bot,i)
    view.select('Friday class time · Dallas',[
        discord.SelectOption(label=f'{v-12} PM',value=str(v),default=v==bot.store.get('class_hour',16))
        for v in [15,16,17]],class_hour)
    for title,action in [('Status','status'),('Send WUPHF','wuphf'),('Beeminder checks','beeminder'),('Export records','export'),('Use this channel','setup')]:
        async def clicked(i,a=action): await route(bot,i,a)
        view.button(title,clicked)
    async def lesson(i):
        async def submitted(j,v):
            bot.require_ta(j)
            bot.store.set('class_topic',v[0]);bot.store.set('class_prep',v[1])
            await send(j,'Saved for future new invitations. Existing class cards keep their current lesson.')
        await i.response.send_modal(Form(bot,'Default lesson / preparation',[
            ('Current lesson',bot.store.get('class_topic','Arabic class · continue our current lesson'),True,''),
            ('Preparation',bot.store.get('class_prep','Bring all three books.'),False,'')],submitted))
    view.button('Default lesson / prep',lesson)
    async def links(i):
        from .quizlet import assign
        await assign(bot,i)
    view.button('Default Quizlet links',links)

    await send(interaction,f"**Class settings**\nAutomatic invites & reminders: {"paused" if bot.store.get("automation_paused",False) else "on · one active class"}.\nWednesday 6 PM invitations: {'ON (waiting for four roster members)' if bot.store.get('weekly_invites',True) and len(bot.store.roster())!=4 else 'ON' if bot.store.get('weekly_invites',True) else 'paused'}.\nFriday · {bot.store.get('class_hour',16)-12} PM Dallas time · IACC · 60 minutes.\nExisting invitations keep their announced times; use replacement suggestions to move them with everyone’s agreement.",view)



async def route(bot,interaction,action,**kwargs):
    if not hasattr(bot,'demo_owner') and bot.store.get('debug_channel_id') and getattr(interaction,'channel_id',None)==bot.store.get('debug_channel_id') and action!='test':
        from .debug import get_demo
        return await route(get_demo(bot,interaction),interaction,action,**kwargs)
    bot.check_guild(interaction)
    if action=='test':
        from .testing import open_test
        return await open_test(bot,interaction)
    if action=='more': return await more_menu(bot,interaction)
    if action=='schedule': return await schedule_preview(bot,interaction)
    if action in {'rsvp','nextclass','report','manage','poll','cancel','attendance','classheld','reopen','waive'}:
        return await choose_class(bot,interaction,action,kwargs.get('class_id'))
    if action=='confirm_slot': return await choose_poll(bot,interaction,pid=kwargs.get('poll_id'))
    if action=='member': return await roster_menu(bot,interaction)
    if action=='wuphf': return await wuphf_menu(bot,interaction)
    if action=='settings': return await settings_menu(bot,interaction)
    if action in {'help','standly'}: return await send(interaction,'**Shaykh Standly**\nUse the buttons. You can also open any command without filling in arguments.',Panel(bot))
    if action=='mizan':
        from .reports import show_report
        return await show_report(bot,interaction)
    return await invoke(bot,interaction,action)
