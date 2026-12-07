"""Черновик «▶ Старт» читает сам чат Telegram, слышит голосовые и сохраняет стиль Василия."""
import asyncio
import json
import tempfile
import threading
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import config
from db import database
from web import desk_tasks, game


def msg(mid, out, text="", voice=False, minute=0):
    f = SimpleNamespace(ext=".oga", mime_type="audio/ogg", duration=20)
    m = SimpleNamespace(id=mid, out=out, raw_text=text, voice=voice, video_note=False, photo=None,
                        video=None, document=None, file=f,
                        date=datetime(2026, 11, 3, 10, minute, tzinfo=timezone.utc))

    async def download_media(file):
        Path(file).write_bytes(b"OggS")
        return file
    m.download_media = download_media
    return m


class FakeClient:
    def __init__(self, msgs):
        self.msgs = msgs

    async def iter_messages(self, ent, limit):
        for m in reversed(self.msgs):          # Telegram отдаёт новые первыми
            yield m


class DeskDraftTests(unittest.TestCase):
    def setUp(self):
        desk_tasks._TG_CACHE.clear()
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        p = patch.object(config, "DB_PATH", Path(self.tmp.name) / "test.db")
        p.start()
        self.addCleanup(p.stop)
        database.init_db()
        game.ensure_schema()
        with database.get_conn() as conn:
            self.acc = conn.execute("INSERT INTO accounts(label,phone,status) VALUES ('702','+7702','active')").lastrowid
            self.cid = conn.execute("INSERT INTO contacts(name,phone,username) VALUES ('Олег','+7999','oleg')").lastrowid
            self.tid = conn.execute("INSERT INTO game_tasks(day,text,contact_id) VALUES ('2026-12-07',"
                                    "'Олег — назначить созвон',?)", (self.cid,)).lastrowid
            desk_tasks.ensure_schema(conn)
            camp = desk_tasks.desk_campaign(conn)
            conn.execute("INSERT OR IGNORE INTO campaign_accounts(campaign_id,account_id,daily_limit) VALUES (?,?,50)",
                         (camp["id"], self.acc))
        from channels import listener
        self.loop = asyncio.new_event_loop()
        threading.Thread(target=self.loop.run_forever, daemon=True).start()
        self.addCleanup(self.loop.call_soon_threadsafe, self.loop.stop)
        client = FakeClient([msg(1, True, "олег привет, ну что как там по ии100?)", minute=1),
                             msg(2, False, "", voice=True, minute=2),
                             msg(3, True, "ок, наберу на неделе", minute=3)])
        for name, val in (("CLIENTS", {self.acc: client}), ("_LOOP", self.loop),
                          ("_MEDIA_DIR", Path(self.tmp.name) / "media")):
            pp = patch.object(listener, name, val)
            pp.start()
            self.addCleanup(pp.stop)

    def test_draft_hears_voice_and_start_keeps_style_for_agent(self):
        async def resolve(client, row):
            return SimpleNamespace(id=777)
        reply = desk_tasks.DeskDraft(tone="на ты, с маленькой буквы, скобочки", context="обещал набрать",
                                     humor="олег, привет)", irony="олег, ну ты даёшь)", serious="олег, привет")
        stt_calls = []
        with patch("channels.telegram._resolve_entity", resolve), \
                patch("integrations.stt.transcribe", side_effect=lambda p, m: stt_calls.append(p) or "давай после пятого"), \
                patch("agent.llm.structured", return_value=reply) as llm:
            r = desk_tasks.draft({"task_id": self.tid, "channel": "telegram", "account_id": self.acc, "comment": "созвон"})
            d = json.loads(r.body)
            prompt = llm.call_args.kwargs["messages"][0]["content"]
            self.assertIn("[голосовое] давай после пятого", prompt)
            self.assertIn("олег привет, ну что как там по ии100?)", prompt)
            self.assertEqual((d["messages"], d["voices"], d["voices_heard"]), (3, 1, 1))
            self.assertIn("с маленькой буквы", d["insight"])
            self.assertEqual(d["variants"], {"humor": "олег, привет)", "irony": "олег, ну ты даёшь)",
                                             "serious": "олег, привет"})
            self.assertIn("НА РАВНЫХ", prompt)
            self.assertIn("ВЫГОДА", prompt)
            # второй черновик не платит Deepgram за то же голосовое
            d2 = json.loads(desk_tasks.draft({"task_id": self.tid, "channel": "telegram", "account_id": self.acc}).body)
            self.assertEqual(len(stt_calls), 1)
            # переписка та же — разбор стиля берётся из кэша, модели не шлём всю историю заново
            self.assertTrue(d2["cached"])
            self.assertIs(llm.call_args.kwargs["output_format"], desk_tasks.DeskVariants)
            self.assertIn("с маленькой буквы", llm.call_args.kwargs["messages"][0]["content"])
        self.assertEqual(list((Path(self.tmp.name) / "media").iterdir()), [])   # файл голоса удалён

        async def send(acc, row, parts):
            return 777, [10]
        with patch.object(desk_tasks, "_tg_send", send):
            desk_tasks.start({"task_id": self.tid, "channel": "telegram", "account_id": self.acc,
                              "text": "олег, привет)", "comment": "созвон", "insight": d["insight"]})
        with database.get_conn() as conn:
            ctx = conn.execute("SELECT agent_context FROM contacts WHERE id=?", (self.cid,)).fetchone()[0]
        self.assertIn("Стиль Василия с этим человеком: на ты", ctx)


    def _started(self, hours_ago):
        with database.get_conn() as conn:
            desk_tasks.ensure_nudge_schema(conn)
            camp = desk_tasks.desk_campaign(conn)
            conn.execute("UPDATE contacts SET tg_user_id=777 WHERE id=?", (self.cid,))
            conn.execute("INSERT INTO campaign_contacts(campaign_id,contact_id,account_id,sent_at) "
                         "VALUES (?,?,?,datetime('now'))", (camp["id"], self.cid, self.acc))
            conn.execute("UPDATE game_tasks SET started_at=datetime('now',?), channel='telegram', account_id=? "
                         "WHERE id=?", (f"-{hours_ago} hours", self.acc, self.tid))
            conn.execute("INSERT INTO messages(contact_id,direction,text,ts,account_id) "
                         "VALUES (?,'out','олег, привет)',datetime('now',?),?)",
                         (self.cid, f"-{hours_ago} hours", self.acc))

    def test_silent_person_gets_two_humorous_nudges_then_silence(self):
        self._started(7)
        with patch.object(database, "outreach_allowed", return_value=True), \
                patch("agent.llm.text", side_effect=["Олег, ты тут? 🙂", "Олег, я уже начал волноваться)"]) as llm, \
                patch("channels.listener.send_via_listener", return_value=[11]) as send:
            self.assertEqual(desk_tasks.nudge_tick(), 1)
            self.assertIn("дожим №1", llm.call_args.kwargs["messages"][0]["content"])
            self.assertEqual(desk_tasks.nudge_tick(), 0)            # 6 часов ещё не прошло
            with database.get_conn() as conn:                       # прошли сутки после дожима
                conn.execute("UPDATE messages SET ts=datetime('now','-25 hours') WHERE text LIKE 'Олег, ты тут%'")
                conn.execute("UPDATE messages SET ts=datetime('now','-40 hours') WHERE text='олег, привет)'")
                conn.execute("UPDATE game_tasks SET started_at=datetime('now','-40 hours')")
            self.assertEqual(desk_tasks.nudge_tick(), 1)
            with database.get_conn() as conn:
                conn.execute("UPDATE messages SET ts=datetime('now','-90 hours')")
            self.assertEqual(desk_tasks.nudge_tick(), 0)            # два дожима — тишина
        self.assertEqual(send.call_args_list[0].args, (self.acc, 777, ["Олег, ты тут? 🙂"]))

    def test_no_nudge_after_reply_or_before_six_hours(self):
        self._started(3)
        with patch.object(database, "outreach_allowed", return_value=True):
            with database.get_conn() as conn:
                self.assertEqual(desk_tasks.due_nudges(conn), [])
                conn.execute("UPDATE messages SET ts=datetime('now','-7 hours')")
                conn.execute("UPDATE game_tasks SET started_at=datetime('now','-7 hours')")
                self.assertEqual(len(desk_tasks.due_nudges(conn)), 1)
                conn.execute("INSERT INTO messages(contact_id,direction,text) VALUES (?,'in','да, тут')", (self.cid,))
                self.assertEqual(desk_tasks.due_nudges(conn), [])


if __name__ == "__main__":
    unittest.main()
