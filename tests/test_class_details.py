"""Class metadata is editable without invalidating time commitments."""
import asyncio
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord
import pytest
from mizan.bot import MizanBot
from mizan.core import Store, RuleError, parse_local, stamp
from mizan import ui


@pytest.fixture
def world(tmp_path,monkeypatch):
    monkeypatch.delenv('DISCORD_GUILD_ID',raising=False)
    monkeypatch.setenv('BEEMINDER_ENABLED','false')
    now=parse_local('2026-11-28 12:00','America/Chicago')
    store=Store(tmp_path/'details.sqlite',clock=lambda:now)
    store.set('guild_id',123)
    for uid in range(1,5): store.member(uid,f'Member {uid}')
    sid=store.create_class(parse_local('2026-12-04 16:00',store.tz),60,'IACC Plano','Chapter 3',1)
    yield store,sid
    store.close()


def interaction(ta=True):
    return SimpleNamespace(guild_id=123,user=SimpleNamespace(id=1,roles=[]),permissions=SimpleNamespace(manage_guild=ta),
        response=SimpleNamespace(send_message=AsyncMock(),send_modal=AsyncMock(),defer=AsyncMock(),is_done=lambda:False),
        followup=SimpleNamespace(send=AsyncMock()))


def test_location_and_links_preserve_rsvps_votes_revision_deadline_and_ledger(world):
    s,sid=world
    for uid in range(1,5): s.answer(sid,uid,True,0)
    pid=s.open_poll(sid,[stamp(s.clock()+timedelta(days=8))],s.clock()+timedelta(days=1),1)
    s.answer_poll(pid,1,0,True)
    before=s.session(sid);responses=s.responses(sid)
    votes=s.rows('SELECT * FROM votes');ledger=s.rows('SELECT * FROM ledger')
    assert s.set_location(sid,"Bilal's house",1,0)
    assert s.set_quizlet_links([['Chapter 3 review','https://quizlet.com/123456789/chapter-3/']],1,sid,0)
    assert s.session(sid)=={**before,'location':"Bilal's house"}
    assert s.responses(sid)==responses
    assert s.rows('SELECT * FROM votes')==votes
    assert s.rows('SELECT * FROM ledger')==ledger
    assert s.active_class()['id']==sid


def test_class_specific_and_future_default_links_do_not_leak_between_classes(world):
    s,sid=world;original=s.quizlet_links(sid)
    defaults=[['Chapter 4','https://quizlet.com/111/chapter-4/']]
    s.set_quizlet_links(defaults,1)
    assert s.quizlet_links(sid)==original
    new=s.create_class(s.clock()+timedelta(days=14),60,'IACC','Chapter 4',1)
    assert s.quizlet_links(new)==defaults
    s.set_quizlet_links([['Chapter 3','https://quizlet.com/222/chapter-3/']],1,sid,0)
    assert s.quizlet_links(new)==defaults
    assert s.quizlet_links()==defaults
    s.set_quizlet_links([],1,sid,0)
    assert s.quizlet_links(sid)==[]


@pytest.mark.parametrize('url',['http://quizlet.com/123/set/','https://quizlet.com.evil.test/123/',
    'https://evil.test/quizlet.com/123/','https://user:password@quizlet.com/123/',
    'javascript:alert(1)','https://quizlet.com/123/)[bad](https://evil.test)',
    'https://quizlet.com:bad/123/'])
def test_invalid_quizlet_link_keeps_current_assignments(world,url):
    s,sid=world;before=s.quizlet_links(sid)
    with pytest.raises(RuleError): s.set_quizlet_links([['Chapter 3',url]],1,sid,0)
    assert s.quizlet_links(sid)==before


def test_current_card_and_practice_show_the_same_class_links(world):
    s,sid=world;url='https://quizlet.com/123456789/chapter-3-review/'
    s.set_quizlet_links([['Our current set',url]],1,sid,0)
    async def run():
        bot=MizanBot(s)
        card=next(f.value for f in bot.card(sid).fields if f.name=='Practice links')
        assert url in card and 'Our current set' in card
        i=interaction(False)
        await bot.actions['resources'].callback(i)
        text=i.response.send_message.call_args.args[0]
        assert url in text and 'Our current set' in text
        assert '1207451326' not in text and '1202716889' not in text
        await bot.close()
    asyncio.run(run())


def test_location_menu_is_immediate_ta_only_and_announces_once(world):
    s,sid=world
    for uid in range(1,5): s.answer(sid,uid,True,0)
    async def run():
        bot=MizanBot(s);bot.update_card=AsyncMock();bot.notify=AsyncMock()
        i=interaction();await ui.details_menu(bot,i,sid)
        view=i.response.send_message.call_args.kwargs['view']
        view.to_components()
        select=next(c for c in view.children if isinstance(c,discord.ui.Select))
        assert [o.value for o in select.options]==['IACC Plano',"Bilal's house","Hammad's house"]
        select._values=["Bilal's house"]
        with pytest.raises(RuleError,match='Only a TA'): await select.callback(interaction(False))
        assert s.session(sid)['location']=='IACC Plano'
        await select.callback(interaction());await select.callback(interaction())
        assert s.session(sid)['location']=="Bilal's house"
        assert len(s.responses(sid))==4 and s.session(sid)['revision']==0
        assert bot.notify.await_count==1 and "Bilal's house" in bot.notify.call_args.args[0]
        await bot.close()
    asyncio.run(run())


def test_stale_detail_forms_cannot_edit_a_rescheduled_class(world):
    s,sid=world
    async def run():
        bot=MizanBot(s);bot.update_card=AsyncMock()
        i=interaction();await ui.edit_quizlet_links(bot,i,sid)
        modal=i.response.send_modal.call_args.args[0]
        with s.db: s.db.execute('UPDATE sessions SET revision=revision+1 WHERE id=?',(sid,))
        with pytest.raises(RuleError,match='changed'):
            await modal.submit(interaction(),['Wrong round','https://quizlet.com/333/old/','',''])
        with pytest.raises(RuleError,match='changed'): s.set_location(sid,"Hammad's house",1,0)
        await bot.close()
    asyncio.run(run())


def test_custom_metadata_survives_restart(world):
    s,sid=world
    s.set_location(sid,"Hammad's house",1,0)
    links=[['Review','https://quizlet.com/123/review/']]
    s.set_quizlet_links(links,1,sid,0)
    path=s.db.execute('PRAGMA database_list').fetchone()[2]
    reopened=Store(path,clock=s.clock)
    assert reopened.session(sid)['location']=="Hammad's house"
    assert reopened.quizlet_links(sid)==links
    reopened.close()
