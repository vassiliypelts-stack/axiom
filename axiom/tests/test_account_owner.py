"""Offline: the owner label of an account (whose it is)."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import config
from db import database


class AccountOwnerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.patch = patch.object(config, 'DB_PATH', Path(self.tmp.name) / 'test.db')
        self.patch.start()
        database.init_db()
        with database.get_conn() as conn:
            q = "INSERT INTO accounts(label,phone) VALUES (?,?)"
            self.a = conn.execute(q, ('a', '+998')).lastrowid
            self.b = conn.execute(q, ('b', '+562')).lastrowid

    def tearDown(self):
        self.patch.stop()
        self.tmp.cleanup()

    def owners(self):
        with database.get_conn() as conn:
            return [r['owner'] for r in conn.execute('SELECT owner FROM accounts ORDER BY id')]

    def test_set_and_clear(self):
        from web import app
        r = json.loads(app.accounts_bulk({'ids': [self.a], 'action': 'owner', 'owner': ' Кондратьев '}).body)
        self.assertEqual(r['updated'], 1)
        self.assertEqual(self.owners(), ['Кондратьев', None])
        app.accounts_bulk({'ids': [self.a], 'action': 'owner', 'owner': ''})
        self.assertEqual(self.owners(), ['', None])


if __name__ == '__main__':
    unittest.main()
