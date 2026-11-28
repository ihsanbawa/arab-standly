"""The group's chapter library, supplied November 28, 2026."""
CHAPTER_IDS = [
    ('Chapter 1','1235536763'),('Chapter 2','1235537703'),('Chapter 3','1235537913'),
    ('Chapter 4','1235538120'),('Chapter 5','1235538279'),('Chapter 6','1235538344'),
    ('Chapter 7','1235538376'),('Chapter 8','1235538431'),('Chapter 9','1235538482'),
    ('Chapter 10','1235538520'),('Chapter 11','1235538548'),('Chapter 12','1235538629'),
    ('Chapters 13–15','1235538674'),('Chapter 16','1235540577'),('Chapters 17–19','1235540643'),
    ('Chapter 20','1235540704'),('Chapter 21','1235541136'),('Chapter 22','1235541168'),
    ('Chapter 23','1235541214'),('Chapter 24','1235541278'),('Chapter 25','1235541324'),
    ('Chapter 26','1235541402'),
]
REVIEW_IDS = [
    ('Chapters 1–2','1235537833'),('Chapters 1–3','1235538018'),('Chapters 1–4','1235538221'),
    ('Chapters 1–5','1235538325'),('Chapters 1–6','1235538352'),('Chapters 1–7','1235538398'),
    ('Chapters 1–8','1235538460'),('Chapters 1–9','1235538501'),('Chapters 1–10','1235538534'),
    ('Chapters 1–11','1235538600'),('Chapters 1–12','1235538654'),('Chapters 1–15','1235539416'),
    ('Chapters 1–16','1235540624'),('Chapters 1–19','1235540673'),('Chapters 1–20','1235540962'),
    ('Chapters 1–21','1235541148'),('Chapters 1–22','1235541195'),('Chapters 1–23','1235541230'),
    ('Chapters 1–24','1235541295'),('Chapters 1–25','1235541322'),('Chapters 1–26','1235541421'),
]


def url(set_id):
    return f'https://quizlet.com/{set_id}/flash-cards/'


CHAPTER_SETS = [[name,url(sid)] for name,sid in CHAPTER_IDS]
REVIEW_SETS = [[name+' cumulative review',url(sid)] for name,sid in REVIEW_IDS]
DEFAULT_LINKS = [REVIEW_SETS[1],CHAPTER_SETS[3]]
LEGACY_URLS = {
    'https://quizlet.com/1207451326/chapter-1-2-3-cumulative-flash-cards/':url('1235538018'),
    'https://quizlet.com/1202716889/chapter-04-vocabulary-ihsan-hammad-flash-cards/':url('1235538120'),
}


def current_links(links):
    """Replace only the two retired bundled URLs; retain custom titles and other links."""
    return [[name,LEGACY_URLS.get(link,link)] for name,link in links]


async def browse(bot,interaction):
    import discord
    from .ui import Menu,send,safe
    bot.check_guild(interaction)
    view=Menu(bot)
    async def picked(i,value):
        bot.check_guild(i)
        name,link=next(pair for pair in CHAPTER_SETS+REVIEW_SETS if pair[1]==value)
        await send(i,f'**Quizlet library**\n[{safe(name)}]({link})\n\nChoose another set below. Browsing does not change the class assignment.',view)
    for title,sets in [('Chapter sets · 1–26',CHAPTER_SETS),('Cumulative reviews',REVIEW_SETS)]:
        view.select(title,[discord.SelectOption(label=name,value=link) for name,link in sets],picked)
    await send(interaction,'**Quizlet library · all 26 chapters**\nChoose a chapter set or cumulative review. Chapters 13–15 and 17–19 each share one combined set. Browsing does not change the class assignment.',view)


async def assign(bot,interaction,sid=None):
    import discord
    from .core import RuleError
    from .ui import Menu,send,quizlet_text,edit_quizlet_links,details_menu
    bot.require_ta(interaction)
    revision=bot.store.session(sid)['revision'] if sid is not None else None
    if sid is not None: bot.store.editable_details(sid,revision)
    current=bot.store.quizlet_links(sid)
    selected={kind:next((pair for pair in sets if any(pair[1]==saved[1] for saved in current)),None)
              for kind,sets in [('chapter',CHAPTER_SETS),('review',REVIEW_SETS)]}
    view=Menu(bot)
    def text():
        draft=[selected[k] for k in ['chapter','review'] if selected[k]]
        scope=f'class #{sid}' if sid is not None else 'future new classes'
        return (f'**Choose Quizlet sets · {scope}**\nCurrent assignment:\n'+quizlet_text(current)
                +'\n\nDraft:\n'+quizlet_text(draft)
                +'\n\nChoose up to one chapter set and one cumulative review. **Save selected sets** replaces the current assignment. Selecting alone does not save.')
    for kind,title,sets in [('chapter','Chapter set',CHAPTER_SETS),('review','Cumulative review',REVIEW_SETS)]:
        select=discord.ui.Select(placeholder=title,min_values=0,max_values=1,options=[
            discord.SelectOption(label=name,value=link,default=selected[kind]==[name,link]) for name,link in sets])
        async def picked(i,kind=kind,sets=sets,select=select):
            bot.require_ta(i)
            selected[kind]=next((pair for pair in sets if select.values and pair[1]==select.values[0]),None)
            for option in select.options: option.default=bool(select.values and option.value==select.values[0])
            await i.response.edit_message(content=text(),view=view)
        select.callback=picked
        view.add_item(select)
    async def save(i):
        bot.require_ta(i)
        links=[selected[k] for k in ['chapter','review'] if selected[k]]
        if not links: raise RuleError('Choose at least one set, or use Custom links to clear the assignment.')
        bot.store.set_quizlet_links(links,i.user.id,sid,revision)
        await i.response.defer(ephemeral=True)
        if sid is not None:
            await bot.update_card(sid)
            await details_menu(bot,i,sid)
        else:
            await send(i,'**Default Quizlet sets saved for future new classes.**\n'+quizlet_text(links)+'\nExisting class assignments stay unchanged.')
    async def custom(i): await edit_quizlet_links(bot,i,sid)
    view.button('Save selected sets',save,style=discord.ButtonStyle.success)
    view.button('Custom links',custom)
    await send(interaction,text(),view)
