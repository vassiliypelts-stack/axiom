"""Offline: where an account was bought and the replacement request to the seller."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import config
from channels import seller_claim as sc
from db import database


class SellerClaimTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.patch = patch.object(config, 'DB_PATH', Path(self.tmp.name) / 'test.db')
        self.patch.start()
        database.init_db()
        with database.get_conn() as conn:
            q = "INSERT INTO accounts(label,phone,status,bought_at,frozen_at,kind) VALUES (?,?,?,?,?,'bought')"
            self.frozen = conn.execute(q, ('a', '+998', 'warming', '2026-12-25 14:42:00', '2026-12-25 20:13:00')).lastrowid
            self.live = conn.execute(q, ('b', '+562', 'warming', '2026-12-25 14:42:00', None)).lastrowid

    def tearDown(self):
        self.patch.stop()
        self.tmp.cleanup()

    def test_clean_url(self):
        self.assertEqual(sc.clean_url(' lzt.market/282475276/ '), 'https://lzt.market/282475276/')
        self.assertEqual(sc.clean_url('http://lolz.live/members/1/'), 'https://lolz.live/members/1/')
        self.assertEqual(sc.clean_url(None), '')
        for bad in ('https://evil.com/', 'javascript:alert(1)', 'https://lzt.market.evil.com/',
                    'https://evillzt.market/', 'https://lzt.market@evil.com/', 'https://[x'):
            with self.assertRaises(ValueError, msg=bad):
                sc.clean_url(bad)

    def test_source_and_claim(self):
        from web import app
        r = json.loads(app.accounts_source({'ids': [self.frozen, self.live], 'lot_url': 'lzt.market/1/',
                                            'seller_url': 'lolz.live/members/7/', 'seller_name': 'Luna'}).body)
        self.assertEqual(r, {'ok': True, 'updated': 2})
        app.accounts_source({'ids': [self.live], 'lot_url': ''})          # очистить одно поле
        c = json.loads(app.account_claim(self.frozen).body)
        self.assertEqual((c['seller_url'], c['seller_name']), ('https://lolz.live/members/7/', 'Luna'))
        for part in ('+998', 'https://lzt.market/1/', 'заморозил', 'Рассылок с него не было', 'заменить'):
            self.assertIn(part, c['text'])
        c = json.loads(app.account_claim(self.live).body)
        self.assertIsNone(c['lot_url'])
        self.assertEqual(c['seller_name'], 'Luna')
        self.assertNotIn('заменить', c['text'])
        self.assertEqual(app.account_claim(99999).status_code, 404)
        self.assertEqual(app.accounts_source({'ids': [self.live], 'lot_url': 'https://evil.com'}).status_code, 400)

    def test_no_false_claim_after_outgoing(self):
        with database.get_conn() as conn:
            cid = conn.execute("INSERT INTO contacts(name) VALUES ('И')").lastrowid
            conn.execute("INSERT INTO messages(contact_id,direction,text,account_id) VALUES (?,'out','х',?)",
                         (cid, self.frozen))
            text = sc.claim(conn, self.frozen)['text']
        self.assertNotIn('Рассылок', text)
        self.assertIn('заменить', text)

    def test_import_remembers_source(self):
        import asyncio
        from fastapi.responses import JSONResponse
        from web import app

        async def fake(file, text, status):
            with database.get_conn() as conn:
                self.new = conn.execute("INSERT INTO accounts(label,phone,kind) VALUES ('n','+1','bought')").lastrowid
            return JSONResponse({'ok': True, 'added': [{'phone': '+1'}]})
        with patch.object(app, '_import_keys', fake):
            asyncio.run(app.accounts_import_keys(None, 'k', 'warming', 'lzt.market/5/', ''))
            bad = asyncio.run(app.accounts_import_keys(None, 'k', 'warming', 'https://evil.com', ''))
        self.assertEqual(bad.status_code, 400)
        with database.get_conn() as conn:
            got = {x['id']: x['lot_url'] for x in conn.execute("SELECT id,lot_url FROM accounts")}
        self.assertEqual(got, {self.new: 'https://lzt.market/5/', self.frozen: None, self.live: None})


if __name__ == '__main__':
    unittest.main()
