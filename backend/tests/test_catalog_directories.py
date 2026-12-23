"""Small local catalog, no live database, storage or session required."""

import os
import sqlite3
import unittest
from contextlib import closing
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.responses import RedirectResponse
from fastapi.testclient import TestClient


class CatalogDirectoryTests(unittest.TestCase):
    def setUp(self):
        with patch.dict(
            os.environ,
            PUBLIC_URL="https://erp.example.org",
            DATABASE_URL="postgresql+psycopg://test:test@localhost/test",
            REDIS_URL="redis://localhost:6379/15",
            SECRET_KEY="01" * 32,
            MASTER_ENCRYPTION_KEY="02" * 32,
        ):
            from app.api import catalog_directories as directory

        self.directory = directory
        dbfile = Path(self.enterContext(TemporaryDirectory())) / "catalog.sqlite"
        self.enterContext(patch.object(directory.nomenclature, "CATALOG", dbfile))
        with closing(sqlite3.connect(dbfile)) as db:
            db.executescript("""
                CREATE TABLE nomenclature_types(code TEXT);
                INSERT INTO nomenclature_types VALUES ('SSANGYONG'), ('MOBS'), ('SSYG');
                CREATE TABLE article_media(
                    id INTEGER PRIMARY KEY, part_number TEXT COLLATE NOCASE,
                    nomenclature_type TEXT, kind TEXT, object_key TEXT,
                    model_code TEXT, position TEXT
                );
                INSERT INTO article_media VALUES
                    (1,'AB%_!', 'SSYG','photo','parts/photos/test.jpg','',''),
                    (3,'AB123', 'SSYG','scheme','parts/part-schemes/model/file.svg','MD','L'),
                    (5,'ZZZ', 'SSYG','photo','parts/photos/../unexpected.jpg','','');
            """)
        self.app = FastAPI()
        self.app.include_router(directory.router)
        self.app.dependency_overrides[directory.current_user] = lambda: object()
        self.client = self.enterContext(TestClient(self.app, follow_redirects=False))

    def test_requires_login(self):
        self.app.dependency_overrides.clear()
        for suffix in ("types", "media", "media/1/image", "shipment-items?q=123456"):
            self.assertEqual(self.client.get("/api/nomenclature/" + suffix).status_code, 401)

    def test_shipment_lookup_requires_order_access_and_six_characters(self):
        url = "/api/nomenclature/shipment-items"
        user = SimpleNamespace(role="viewer")
        self.app.dependency_overrides[self.directory.current_user] = lambda: user
        with patch.object(self.directory.nomenclature, "connection") as connect:
            self.assertEqual(self.client.get(url, params={"q": "123456"}).status_code, 403)
            user.role = "admin"
            for prefix in ("", "12345", " 12345 ", "12345\x00"):
                self.assertEqual(
                    self.client.get(url, params={"q": prefix}).json(), {"items": [], "more": False}
                )
            self.assertEqual(self.client.get(url, params={"q": "1" * 71}).status_code, 422)
            connect.assert_not_called()
        # A broken catalog should not be mistaken for an empty search result.
        self.assertEqual(self.client.get(url, params={"q": "123456"}).status_code, 503)

    def test_shipment_lookup_keeps_types_and_returns_only_per_unit_fields(self):
        self.app.dependency_overrides[self.directory.current_user] = lambda: SimpleNamespace(
            role="manager"
        )
        with closing(sqlite3.connect(self.directory.nomenclature.CATALOG)) as db, db:
            db.executescript("""
                CREATE TABLE articles(
                    part_number TEXT COLLATE NOCASE, nomenclature_type TEXT, english_name TEXT,
                    net_weight_kg REAL, sale_price_usd REAL, hs_code TEXT, price_krw INTEGER,
                    PRIMARY KEY (part_number, nomenclature_type)
                ) WITHOUT ROWID;
                INSERT INTO articles VALUES
                    ('00AB12', 'OEM', NULL, NULL, NULL, NULL, 1500),
                    ('00AB12', 'MOBS', ' Seal & Ring ', 0.0215, 1.005, ' 001234 ', 800),
                    ('00AB12XX!', 'USED', 'Clip', 0.001, 1, '123456', 400),
                    ('00AB12%_!', 'USED', 'Seal', -1, 'bad', '123', 45);
            """)
            db.executemany(
                "INSERT INTO articles(part_number, nomenclature_type) VALUES (?, 'MOBS')",
                [(f"00AB12{i:02d}",) for i in range(25)],
            )
        url = "/api/nomenclature/shipment-items"
        matches = self.client.get(url, params={"q": " 00ab12 "}).json()
        self.assertTrue(matches["more"])
        self.assertEqual(len(matches["items"]), 20)
        self.assertEqual(matches["items"][0], {
            "part": "00AB12", "kind": "MOBS", "description": "Seal AND Ring",
            "grams": 22, "cents": 101, "hs": "001234", "origin": "",
        })
        self.assertEqual(matches["items"][1], {
            "part": "00AB12", "kind": "OEM", "description": "",
            "grams": 0, "cents": 0, "hs": "", "origin": "",
        })
        exact = self.client.get(url, params={"q": "00ab12%_!"}).json()
        self.assertEqual(exact, {"items": [{
            "part": "00AB12%_!", "kind": "USED", "description": "Seal",
            "grams": 0, "cents": 0, "hs": "", "origin": "",
        }], "more": False})

    def test_types_and_media(self):
        self.assertEqual(
            self.client.get("/api/nomenclature/types").json()["items"], ["MOBS", "SSYG"]
        )
        url = "/api/nomenclature/media"
        first = self.client.get(url, params={"limit": 1, "q": " ab "}).json()
        self.assertEqual(first["next"], 1)
        self.assertEqual(len(first["items"]), 1)
        self.assertNotIn("object_key", first["items"][0])
        last = self.client.get(url, params={"after": first["next"], "q": "ab"}).json()
        self.assertIsNone(last["next"])
        self.assertEqual([x["id"] for x in last["items"]], [3])
        self.assertEqual(
            self.client.get(url, params={"q": "AB%_!"}).json()["items"], first["items"]
        )
        self.assertEqual(self.client.get(url + "?kind=scheme").json(), last)
        for query in ("limit=61", "kind=video", "after=-1", "after=9223372036854775808"):
            self.assertEqual(self.client.get(url + "?" + query).status_code, 422)

    def test_existing_download_route(self):
        with patch.object(
            self.directory.nomenclature,
            "article_media",
            create=True,
            return_value=RedirectResponse("https://cdn.example.org/test"),
        ) as handler:
            self.assertEqual(self.client.get("/api/nomenclature/media/1/image").status_code, 307)
            handler.assert_called_once_with(1)

    def test_catalog_before_media_import(self):
        self.enterContext(patch.object(self.directory.nomenclature, "article_media", None, create=True))
        with closing(sqlite3.connect(self.directory.nomenclature.CATALOG)) as db:
            db.execute("DROP TABLE article_media")
        self.assertEqual(self.client.get("/api/nomenclature/media").json(), {"items": [], "next": None})
        self.assertEqual(self.client.get("/api/nomenclature/media/1/image").status_code, 404)

    def test_same_origin_download(self):
        self.enterContext(patch.dict(os.environ, CATALOG_MEDIA_BUCKET="catalog-test"))
        self.enterContext(
            patch.object(self.directory.nomenclature, "article_media", None, create=True)
        )
        client = self.enterContext(patch.object(self.directory, "s3_client")).return_value
        url = "/api/nomenclature/media/{}/image"
        for media_id in (5, 6):
            self.assertEqual(self.client.get(url.format(media_id)).status_code, 404)
        client.get_object.assert_not_called()
        for media_id, mime in ((1, "image/jpeg"), (3, "image/svg+xml")):
            stream = BytesIO(b"image")
            client.get_object.return_value = {"Body": stream}
            response = self.client.get(url.format(media_id))
            self.assertEqual(response.headers["content-type"], mime)
            self.assertEqual(response.content, b"image")
            self.assertTrue(stream.closed)
            self.assertIn("sandbox", response.headers["content-security-policy"])
        client.get_object.side_effect = OSError("private object path")
        error = self.client.get(url.format(1))
        self.assertEqual(error.status_code, 503)
        self.assertNotIn("private object path", error.text)
