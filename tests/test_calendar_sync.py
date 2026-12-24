"""Calendar lifecycle is mocked; no real invites, events or credentials."""
import asyncio
from datetime import timedelta
from unittest.mock import AsyncMock
import pytest
from mizan.calendar_sync import CalendarSync, PREFIX
from mizan.core import Store, parse_local, stamp, RuleError


@pytest.fixture
def world(tmp_path, monkeypatch):
    for key, value in {
        "GOOGLE_CALENDAR_ENABLED":"true", "GOOGLE_CALENDAR_ID":"class@example.test",
        "GOOGLE_CALENDAR_CLIENT_ID":"test", "GOOGLE_CALENDAR_CLIENT_SECRET":"test",
        "GOOGLE_CALENDAR_REFRESH_TOKEN":"test",
        "GOOGLE_CALENDAR_ATTENDEES_JSON":'{"1":"a@example.test","2":"b@example.test","3":"c@example.test","4":"d@example.test"}',
    }.items():
        monkeypatch.setenv(key,value)
    clock = [parse_local("2026-12-01 09:00", "America/Chicago")]
    store = Store(tmp_path/"db", clock=lambda:clock[0])
    store.set("guild_id",123)
    store.set("channel_id",456)
    for uid in range(1,5):
        store.member(uid, str(uid))
    sid = store.create_class(clock[0]+timedelta(days=5),60,"IACC","Arabic",1)
    with store.db:
        store.db.execute("UPDATE sessions SET message_id=789 WHERE id=?",(sid,))
    yield store, clock, sid
    store.close()


def test_event_lifecycle_and_restart(world):
    store, clock, sid = world
    async def go():
        sync = CalendarSync(store)
        sync.request = AsyncMock(return_value=(200,{}))
        await sync.sync(None)
        method, url, body = sync.request.call_args.args[2:]
        assert method=="POST" and body["status"]=="tentative"
        assert body["start"]["timeZone"]=="America/Chicago"
        assert body["location"]=="IACC" and len(body["attendees"])==4
        assert "https://discord.com/channels/123/456/789" in body["description"]
        eid = body["id"]
        assert store.get(PREFIX+str(sid))["id"]==eid
        await sync.sync(None)
        assert sync.request.await_count==1
        for uid in range(1,5):
            store.answer(sid,uid,True,0)
        restarted = CalendarSync(store)
        restarted.request = AsyncMock(return_value=(200,{}))
        await restarted.sync(None)
        method, url, body = restarted.request.call_args.args[2:]
        assert method=="PATCH" and url.endswith(eid) and body["status"]=="confirmed"
        assert "attendees" not in body
        store.set_location(sid,"Bilal's house",1,0)
        await restarted.sync(None)
        assert restarted.request.call_args.args[-1]["location"]=="Bilal's house"
        store.set_quizlet_links([["Chapter","https://quizlet.com/123/chapter-flash-cards/"]],1,sid,0)
        await restarted.sync(None)
        assert "https://quizlet.com/123/chapter-flash-cards/" in restarted.request.call_args.args[-1]["description"]
        # Changing availability does not create a competing event.
        store.answer(sid,1,False,0)
        await restarted.sync(None)
        assert restarted.request.call_args.args[-1]["status"]=="tentative"
        assert "Rescheduling pending" in restarted.request.call_args.args[-1]["summary"]
        # The store's real consensus move fixes all four responses in the same session.
        from mizan import consensus
        from mizan.availability import save_ballot
        option=clock[0]+timedelta(days=6)
        pid=store.open_poll(sid,[stamp(option)],clock[0]+timedelta(days=1),1)
        p=store.poll(pid)
        for uid in range(1,5):
            save_ballot(store,pid,uid,p["options"],[0])
        assert consensus.winner(store,pid)==0
        store.confirm_slot(pid,0,1)
        await restarted.sync(None)
        assert restarted.request.call_args.args[2]=="PATCH"
        assert restarted.request.call_args.args[3].endswith(eid)
        assert restarted.request.call_args.args[-1]["start"]["dateTime"]==stamp(option)
        store.skip_class(sid,1)
        restarted.request.return_value=(204,None)
        await restarted.sync(None)
        assert restarted.request.call_args.args[2]=="DELETE"
        assert restarted.request.call_args.args[3].endswith(eid)
        n=restarted.request.await_count
        await restarted.sync(None)
        assert restarted.request.await_count==n
    asyncio.run(go())


def test_uncertain_create_reuses_id_and_recovers(world):
    store, _, sid = world
    async def go():
        sync=CalendarSync(store)
        sync.request=AsyncMock(side_effect=TimeoutError())
        await sync.reconcile(None)
        eid=store.get(PREFIX+str(sid))["id"]
        sync.request=AsyncMock(side_effect=[(409,None),(200,{"extendedProperties":{"private":{"standlyEvent":eid}}}),(200,{})])
        await sync.sync(None)
        assert sync.request.call_args_list[0].args[-1]["id"]==eid
        assert sync.request.call_args_list[1].args[2]=="GET"
        assert sync.request.call_args_list[2].args[2]=="PATCH"
        assert store.get(PREFIX+str(sid))["digest"]
    asyncio.run(go())


def test_disabled_missing_mapping_and_old_classes_never_write(world,monkeypatch):
    store, clock, sid=world
    async def go():
        sync=CalendarSync(store)
        sync.request=AsyncMock()
        monkeypatch.setenv("GOOGLE_CALENDAR_ENABLED","false")
        await sync.sync(None)
        monkeypatch.setenv("GOOGLE_CALENDAR_ENABLED","true")
        monkeypatch.setenv("GOOGLE_CALENDAR_ATTENDEES_JSON","{}")
        with pytest.raises(RuleError): await sync.sync(None)
        monkeypatch.setenv("GOOGLE_CALENDAR_ATTENDEES_JSON",'{"1":"a@example.test","2":"b@example.test","3":"c@example.test","4":"d@example.test"}')
        clock[0]+=timedelta(days=7)
        await sync.sync(None)
        sync.request.assert_not_awaited()
    asyncio.run(go())
