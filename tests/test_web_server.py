"""Test unitari e di integrazione per `BackupCoordinator`, `EmbeddedWebServer` e autenticazione Argon2id."""

from __future__ import annotations
import asyncio
import json
import sys
import tempfile
import unittest
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import aiohttp
from core.db import Database
from core.models import EngineType, Profile
from daemon.coordinator import BackupCoordinator
from daemon.web_auth import (
    WebDaemonConfig,
    hash_password_argon2id,
    verify_password_hash,
)
from daemon.web_server import EmbeddedWebServer


class TestWebServerAndCoordinator(unittest.TestCase):
    """Verifica API REST `/api/v1/*`, albero lazy Tar, streaming WebSocket e protezione Argon2id."""

    def test_argon2id_hash_and_verify(self) -> None:
        """Controlla che la generazione e verifica Argon2id validino solo la password corretta."""
        hashed = hash_password_argon2id("SegretoSicuro2026!", iterations=2, lanes=2, memory_cost_kib=16384)
        self.assertTrue(hashed.startswith("$argon2id$") or hashed.startswith("$pbkdf2-sha256$"))
        self.assertTrue(verify_password_hash("SegretoSicuro2026!", hashed))
        self.assertFalse(verify_password_hash("PasswordErrata", hashed))

    def test_rest_api_tar_tree_backup_restore_and_websocket(self) -> None:
        """Verifica il ciclo completo REST + WebSocket (albero Tar, backup tar.gz, lettura .log e restore)."""
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            db = Database(tmp / "web_test.db")
            src_root = tmp / "progetto_demo"
            src_root.mkdir()
            (src_root / "main.py").write_text("print('ciao vindex web')\n", encoding="utf-8")
            sub = src_root / "docs"
            sub.mkdir()
            (sub / "guida.md").write_text("# Guida\nContenuto test.\n", encoding="utf-8")
            excluded_dir = src_root / "node_modules"
            excluded_dir.mkdir()
            (excluded_dir / "pkg.js").write_text("module.exports = {};\n", encoding="utf-8")

            dest_dir = tmp / "backup_dest"
            dest_dir.mkdir()
            restore_dir = tmp / "restore_out"
            restore_dir.mkdir()

            static_dir = tmp / "static_spa"
            static_dir.mkdir()
            (static_dir / "index.html").write_text("<html><body>Vindex SPA</body></html>", encoding="utf-8")

            coord = BackupCoordinator(db=db)
            cfg = WebDaemonConfig(enabled=True, host="127.0.0.1", port=0, require_auth=False)
            server = EmbeddedWebServer(coordinator=coord, config=cfg, static_dir=static_dir)

            async def _run_full_flow() -> None:
                from aiohttp.test_utils import TestClient, TestServer

                app = server.create_aiohttp_app()
                coord.subscribe(server._on_coordinator_event)
                server._loop = asyncio.get_running_loop()
                try:
                    async with TestClient(TestServer(app)) as client:
                        # 1. SPA statica su /
                        r_spa = await client.get("/")
                        self.assertEqual(r_spa.status, 200)
                        self.assertIn("Vindex SPA", await r_spa.text())

                        # 2. Stato demone e cataloghi i18n
                        r_st = await client.get("/api/v1/status")
                        st = await r_st.json()
                        self.assertEqual(st["state"], "IDLE")
                        self.assertIn("tar", st["engines"])

                        r_it = await client.get("/api/v1/i18n/it")
                        it_cat = await r_it.json()
                        self.assertIn("tar_tree", it_cat)

                        # 3. Navigazione lazy albero Tar e toggle esclusione
                        r_tree = await client.post(
                            "/api/v1/tar/tree-nodes",
                            json={
                                "root_path": str(src_root),
                                "rel_dir": "",
                                "include_hidden": False,
                                "apply_default_excludes": True,
                                "rules": {"": True},
                            },
                        )
                        tree_data = await r_tree.json()
                        by_name = {n["name"]: n for n in tree_data["nodes"]}
                        self.assertTrue(by_name["docs"]["active"])
                        self.assertFalse(by_name["node_modules"]["active"])
                        self.assertTrue(by_name["node_modules"]["isDefaultExcluded"])

                        r_tog = await client.post(
                            "/api/v1/tar/toggle",
                            json={
                                "root_path": str(src_root),
                                "include_hidden": False,
                                "apply_default_excludes": True,
                                "rules": {"": True},
                                "action": "toggle",
                                "target_rel_path": "node_modules",
                                "active": True,
                                "loaded_rel_paths": ["", "docs", "node_modules"],
                            },
                        )
                        tog_data = await r_tog.json()
                        self.assertTrue(tog_data["active_states"]["node_modules"])

                        # 4. Salvataggio profilo Tar via PUT /api/v1/profiles/web-tar
                        prof = Profile(
                            id="web-tar",
                            name="Profilo Web Tar",
                            engine=EngineType.TAR,
                            source_paths=[str(src_root)],
                            destination_path=str(dest_dir),
                            include_hidden=False,
                            options={
                                "tar_compression": "gz",
                                "tar_root_path": str(src_root),
                                "tar_selection": {
                                    "root_path": str(src_root),
                                    "include_hidden": False,
                                    "apply_default_excludes": True,
                                    "rules": {"": True},
                                },
                            },
                        )
                        r_put = await client.put("/api/v1/profiles/web-tar", json=prof.to_dict())
                        put_res = await r_put.json()
                        self.assertTrue(put_res["success"])

                        # 5. Connessione WebSocket + avvio backup e ricezione backup_completed
                        async with client.ws_connect("/ws/v1/events") as ws:
                            first = json.loads(await ws.receive_str(timeout=5))
                            self.assertEqual(first["type"], "initial_state")

                            r_start = await client.post(
                                "/api/v1/backup/start",
                                json={"profile_id": "web-tar"},
                            )
                            start_json = await r_start.json()
                            self.assertTrue(start_json["success"])

                            completed_data = None
                            while True:
                                frame = json.loads(await ws.receive_str(timeout=15))
                                if frame["type"] == "backup_completed":
                                    completed_data = frame["data"]
                                    break

                        self.assertIsNotNone(completed_data)
                        self.assertTrue(completed_data["success"])
                        self.assertTrue(completed_data["log_available"])
                        snap_id = completed_data["snapshot_id"]

                        # 6. Lettura report <snapshot_id>.log via REST
                        r_log = await client.get(f"/api/v1/snapshots/{snap_id}/log")
                        log_payload = await r_log.json()
                        self.assertIn("main.py", log_payload["content"])
                        self.assertIn("node_modules", log_payload["content"])

                        # 7. Ripristino snapshot via REST
                        r_rest = await client.post(
                            f"/api/v1/snapshots/{snap_id}/restore",
                            json={"target_dir": str(restore_dir), "file_list": []},
                        )
                        rest_res = await r_rest.json()
                        self.assertTrue(rest_res["success"])
                finally:
                    coord.unsubscribe(server._on_coordinator_event)

            asyncio.run(_run_full_flow())
            restored_file = restore_dir / "progetto_demo" / "docs" / "guida.md"
            self.assertTrue(restored_file.is_file())

    def test_lan_argon2_authentication_enforcement(self) -> None:
        """Verifica che con autenticazione attiva gli endpoint protetti richiedano login Argon2id."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db = Database(Path(tmpdir) / "auth_test.db")
            coord = BackupCoordinator(db=db)
            pwd_hash = hash_password_argon2id("LanPass2026!", iterations=2, lanes=2, memory_cost_kib=16384)
            cfg = WebDaemonConfig(
                enabled=True,
                host="127.0.0.1",
                port=0,
                require_auth=True,
                username="nicola",
                password_hash=pwd_hash,
            )
            server = EmbeddedWebServer(coordinator=coord, config=cfg)

            async def _run_auth_flow() -> None:
                from aiohttp.test_utils import TestClient, TestServer

                app = server.create_aiohttp_app()
                async with TestClient(TestServer(app)) as client:
                    # Senza token -> 401
                    r_unauth = await client.get("/api/v1/status")
                    self.assertEqual(r_unauth.status, 401)

                    # Credenziali errate -> 401
                    r_bad = await client.post(
                        "/api/v1/auth/login",
                        json={"username": "nicola", "password": "wrong"},
                    )
                    self.assertEqual(r_bad.status, 401)

                    # Login con credenziali corrette -> token Bearer + cookie HttpOnly
                    r_login = await client.post(
                        "/api/v1/auth/login",
                        json={"username": "nicola", "password": "LanPass2026!"},
                    )
                    self.assertEqual(r_login.status, 200)
                    login_data = await r_login.json()
                    self.assertTrue(login_data["success"])
                    token = login_data["token"]

                    # Con token Bearer -> 200 OK
                    r_ok = await client.get(
                        "/api/v1/status",
                        headers={"Authorization": f"Bearer {token}"},
                    )
                    self.assertEqual(r_ok.status, 200)
                    st = await r_ok.json()
                    self.assertEqual(st["state"], "IDLE")

                    # Logout revoca il token -> 401
                    await client.post(
                        "/api/v1/auth/logout",
                        headers={"Authorization": f"Bearer {token}"},
                    )
                    r_revoked = await client.get(
                        "/api/v1/status",
                        headers={"Authorization": f"Bearer {token}"},
                    )
                    self.assertEqual(r_revoked.status, 401)

            asyncio.run(_run_auth_flow())


if __name__ == "__main__":
    unittest.main()
