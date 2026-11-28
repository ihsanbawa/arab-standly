import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord
import pytest
from mizan.core import Store,RuleError,parse_local
from mizan.bot import MizanBot
from mizan.quizlet import CHAPTER_IDS,REVIEW_IDS,CHAPTER_SETS,REVIEW_SETS,assign,browse


def test_all_supplied_ids_and_combined_ranges_are_preserved():
    # Acceptance list from the group's supplied links, including the two shared ranges.
    assert [sid for name,sid in CHAPTER_IDS]==[
        '1235536763','1235537703','1235537913','1235538120','1235538279','1235538344',
        '1235538376','1235538431','1235538482','1235538520','1235538548','1235538629',
        '1235538674','1235540577','1235540643','1235540704','1235541136','1235541168',
        '1235541214','1235541278','1235541324','1235541402']
    assert [sid for name,sid in REVIEW_IDS]==[
        '1235537833','1235538018','1235538221','1235538325','1235538352','1235538398',
        '1235538460','1235538501','1235538534','1235538600','1235538654','1235539416',
        '1235540624','1235540673','1235540962','1235541148','1235541195','1235541230',
        '1235541295','1235541322','1235541421']
    assert CHAPTER_IDS[12][0]=='Chapters 13–15'
    assert CHAPTER_IDS[14][0]=='Chapters 17–19'
    assert len({pair[1] for pair in CHAPTER_SETS+REVIEW_SETS})==43


@pytest.fixture
def world(tmp_path,monkeypatch):
    monkeypatch.delenv('DISCORD_GUILD_ID',raising=False)
    monkeypatch.setenv('BEEMINDER_ENABLED','false')
    s=Store(tmp_path/'library.sqlite',clock=lambda:parse_local('2026-11-28 12:00','America/Chicago'))
    s.set('guild_id',123)
    for uid in range(1,5): s.member(uid,str(uid))
    sid=s.create_class(parse_local('2026-12-04 16:00',s.tz),60,'IACC','Chapter 3',1)
    for uid in range(1,5): s.answer(sid,uid,True,0)
    yield s,sid
    s.close()


def interaction(ta=True):
    return SimpleNamespace(guild_id=123,user=SimpleNamespace(id=1,roles=[]),permissions=SimpleNamespace(manage_guild=ta),
        response=SimpleNamespace(send_message=AsyncMock(),edit_message=AsyncMock(),defer=AsyncMock(),is_done=lambda:False),
        followup=SimpleNamespace(send=AsyncMock()))


def test_library_picker_drafts_both_sets_and_preserves_commitments_on_save(world):
    s,sid=world
    original=s.session(sid);responses=s.responses(sid);links=s.quizlet_links(sid)
    async def run():
        bot=MizanBot(s);bot.update_card=AsyncMock()
        i=interaction();await assign(bot,i,sid)
        view=i.response.send_message.call_args.kwargs['view'];view.to_components()
        selects=[c for c in view.children if isinstance(c,discord.ui.Select)]
        assert [len(c.options) for c in selects]==[22,21]
        for control,chosen in zip(selects,[CHAPTER_SETS[12],REVIEW_SETS[11]]):
            control._values=[chosen[1]]
            await control.callback(interaction())
        assert s.quizlet_links(sid)==links
        save=next(c for c in view.children if getattr(c,'label',None)=='Save selected sets')
        with pytest.raises(RuleError,match='Only a TA'): await save.callback(interaction(False))
        await save.callback(interaction())
        assert s.quizlet_links(sid)==[CHAPTER_SETS[12],REVIEW_SETS[11]]
        assert s.session(sid)==original and s.responses(sid)==responses
        await bot.close()
    asyncio.run(run())


def test_all_members_can_browse_without_editing_assignments(world):
    s,sid=world;before=s.quizlet_links(sid)
    async def run():
        bot=MizanBot(s)
        i=interaction(False);await browse(bot,i)
        view=i.response.send_message.call_args.kwargs['view'];view.to_components()
        chapter=view.children[0];chapter._values=[CHAPTER_SETS[-1][1]]
        j=interaction(False);await chapter.callback(j)
        assert CHAPTER_SETS[-1][1] in j.response.send_message.call_args.args[0]
        assert s.quizlet_links(sid)==before
        with pytest.raises(RuleError,match='Only a TA'): await assign(bot,interaction(False),sid)
        await bot.close()
    asyncio.run(run())


def test_default_picker_changes_only_future_classes_and_stale_class_picker_rejected(world):
    s,sid=world;before=s.quizlet_links(sid)
    async def run():
        bot=MizanBot(s);bot.update_card=AsyncMock()
        i=interaction();await assign(bot,i)
        view=i.response.send_message.call_args.kwargs['view']
        selects=[c for c in view.children if isinstance(c,discord.ui.Select)]
        selects[0]._values=[CHAPTER_SETS[-1][1]];await selects[0].callback(interaction())
        selects[1]._values=[REVIEW_SETS[-1][1]];await selects[1].callback(interaction())
        await next(c for c in view.children if getattr(c,'label',None)=='Save selected sets').callback(interaction())
        assert s.quizlet_links(sid)==before
        assert s.quizlet_links()==[CHAPTER_SETS[-1],REVIEW_SETS[-1]]
        i=interaction();await assign(bot,i,sid)
        stale=i.response.send_message.call_args.kwargs['view']
        with s.db: s.db.execute('UPDATE sessions SET revision=1 WHERE id=?',(sid,))
        with pytest.raises(RuleError,match='changed'):
            await next(c for c in stale.children if getattr(c,'label',None)=='Save selected sets').callback(interaction())
        await bot.close()
    asyncio.run(run())


def test_legacy_urls_resolve_to_supplied_replacements_and_custom_sets_survive(world):
    s,sid=world
    s.set(f'quizlet_links:{sid}',[
        ['My review','https://quizlet.com/1207451326/chapter-1-2-3-cumulative-flash-cards/'],
        ['My chapter','https://quizlet.com/1202716889/chapter-04-vocabulary-ihsan-hammad-flash-cards/']])
    assert s.quizlet_links(sid)==[['My review',REVIEW_SETS[1][1]],['My chapter',CHAPTER_SETS[3][1]]]
    custom=[['Private set','https://quizlet.com/999999999/custom/']]
    s.set_quizlet_links(custom,1,sid,0)
    assert s.quizlet_links(sid)==custom
