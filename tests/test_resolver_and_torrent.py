"""Tests for 4-level ResolverManager cascade, Archive.org cache/cookies, bencode/aria2c, and BIOS auto-resolve."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import httpx
import pytest

from retrovault.core.bencode import (
    BencodeError,
    bdecode,
    bencode,
    build_aria2c_select_command,
    parse_torrent_files,
)
from retrovault.core.bios_manager import BiosManager, compute_md5
from retrovault.core.resolver_manager import (
    ArchiveAuthRequiredError,
    ResolverManager,
    is_archive_org_url,
)
from retrovault.data.catalog_manager import CatalogManager
from retrovault.data.database import Database
from retrovault.data.models import BiosHealthState, BiosSpec, GameEntry
from retrovault.data.source_manager import SourceManager
from retrovault.paths import AppPaths


def _make_dat_game(
    db: Database,
    system_id: str,
    title: str,
    filename: str,
    crc32: str = "",
) -> GameEntry:
    entry = GameEntry(
        id=None,
        system_id=system_id,
        title=title,
        clean_title=title.lower(),
        canonical_title="metroid prime" if "metroid" in title.lower() else title.split("(")[0].strip().lower(),
        filename=filename,
        extension=Path(filename).suffix.lower(),
        source_id=f"libretro_db:{system_id}",
        download_url="",
        region="USA",
        crc32=crc32,
    )
    db.upsert_games([entry])
    return db.query_games(system_id=system_id, search_query=title.split("(")[0].strip())[0]


@pytest.mark.asyncio
async def test_resolver_level1_local_and_level2_sources_json(
    app_paths: AppPaths,
    db: Database,
    source_manager: SourceManager,
    catalog_manager: CatalogManager,
) -> None:
    resolver = ResolverManager(app_paths, db, source_manager)
    gc = catalog_manager.get_system("gamecube")
    assert gc is not None

    # Level 1: Local cache hit
    g1 = _make_dat_game(db, "gamecube", "Metroid Prime (USA)", "Metroid Prime (USA).iso")
    local_rvz = app_paths.system_rom_dir("gamecube") / "Metroid Prime (USA).rvz"
    local_rvz.write_bytes(b"RVZ_MOCK_DATA")

    res1 = await resolver.resolve_game_source_async(g1, gc)
    assert res1.source_level == 1
    assert res1.local_path == local_rvz

    # Level 2: Configured sources.json (hash/title match preferring .rvz over .iso)
    local_rvz.unlink()
    source_manager.save_raw_json(
        json.dumps(
            {
                "version": "1.1",
                "bios_sources": [],
                "sources": [
                    {
                        "id": "gc_mirror",
                        "name": "GC Mirror",
                        "type": "http_index",
                        "system_id": "gamecube",
                        "url": "https://mirror.test/gc/",
                        "enabled": True,
                    }
                ],
            }
        )
    )

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            text=(
                '<a href="Metroid%20Prime%20%28USA%29.iso">Metroid Prime (USA).iso</a>'
                '<a href="Metroid%20Prime%20%28USA%29.rvz">Metroid Prime (USA).rvz</a>'
            ),
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        res2 = await resolver.resolve_game_source_async(g1, gc, client=client)
        assert res2.source_level == 2
        assert res2.filename == "Metroid Prime (USA).rvz"
        assert res2.url.endswith(".rvz")


@pytest.mark.asyncio
async def test_resolver_level3_archive_discovery_cache_and_cookies_401(
    app_paths: AppPaths,
    db: Database,
    source_manager: SourceManager,
    catalog_manager: CatalogManager,
) -> None:
    # Clear sources so resolver falls through to Level 3 (Internet Archive)
    source_manager.save_raw_json(json.dumps({"version": "1.1", "bios_sources": [], "sources": []}))
    resolver = ResolverManager(app_paths, db, source_manager)
    gc = catalog_manager.get_system("gamecube")
    assert gc is not None

    # Verify strict cookie domain isolation
    resolver.settings.set_archive_auth("retro_user", "secret_sig_123")
    assert is_archive_org_url("https://archive.org/download/item/file.rvz") is True
    assert is_archive_org_url("https://ia800100.us.archive.org/file.rvz") is True
    assert is_archive_org_url("https://evil-archive.org/file.rvz") is False
    assert is_archive_org_url("https://example.org/file.rvz") is False
    assert "Cookie" in resolver.build_request_headers("https://archive.org/metadata/gc-set")
    assert "Cookie" not in resolver.build_request_headers("https://example.org/file.rvz")

    g_metroid = _make_dat_game(db, "gamecube", "Metroid Prime (USA)", "Metroid Prime (USA).iso")
    g_pikmin = _make_dat_game(db, "gamecube", "Pikmin (USA)", "Pikmin (USA).iso")

    search_calls = 0
    seen_cookies: list[str] = []

    def archive_handler(request: httpx.Request) -> httpx.Response:
        nonlocal search_calls
        if "Cookie" in request.headers:
            seen_cookies.append(request.headers["Cookie"])
        if "advancedsearch.php" in str(request.url):
            search_calls += 1
            return httpx.Response(
                200,
                json={
                    "response": {
                        "docs": [{"identifier": "gc-redump-rvz-test", "title": "GC RVZ Set"}]
                    }
                },
            )
        if "/metadata/gc-redump-rvz-test" in str(request.url):
            return httpx.Response(
                200,
                json={
                    "files": [
                        {"name": "Metroid Prime (USA).iso", "size": "1459978240"},
                        {"name": "Metroid Prime (USA).rvz", "size": "650000000"},
                        {"name": "Pikmin (USA).rvz", "size": "420000000"},
                    ]
                },
            )
        if "whoami" in str(request.url):
            return httpx.Response(200, json={"success": True, "value": {"screenname": "retro_user"}})
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(archive_handler)) as client:
        # 1st game triggers advancedsearch.php + caches full collection in SQLite
        res_m = await resolver.resolve_game_source_async(g_metroid, gc, client=client)
        assert res_m.source_level == 3
        assert res_m.filename == "Metroid Prime (USA).rvz"
        assert res_m.archive_identifier == "gc-redump-rvz-test"
        assert search_calls >= 1
        assert any("logged-in-user=retro_user" in c for c in seen_cookies)

        # 2nd game on same console hits SQLite archive_files cache with ZERO extra searches!
        calls_before = search_calls
        res_p = await resolver.resolve_game_source_async(g_pikmin, gc, client=client)
        assert res_p.source_level == 3
        assert res_p.filename == "Pikmin (USA).rvz"
        assert search_calls == calls_before

        # Session test endpoint
        ok, msg = await resolver.test_archive_session_async(client=client)
        assert ok is True
        assert "retro_user" in msg

    # Test HTTP 401/403 triggers clear ArchiveAuthRequiredError
    g_zelda = _make_dat_game(db, "gamecube", "Wind Waker (USA)", "Wind Waker (USA).iso")

    def locked_handler(request: httpx.Request) -> httpx.Response:
        if "advancedsearch.php" in str(request.url):
            return httpx.Response(
                200, json={"response": {"docs": [{"identifier": "locked-item", "title": "Locked"}]}}
            )
        return httpx.Response(403)

    async with httpx.AsyncClient(transport=httpx.MockTransport(locked_handler)) as client:
        with pytest.raises(ArchiveAuthRequiredError, match="sesión gratuita"):
            await resolver.resolve_game_source_async(g_zelda, gc, client=client)


@pytest.mark.asyncio
async def test_bencode_torrent_parser_level4_and_safe_aria2c_cmd(
    app_paths: AppPaths,
    db: Database,
    source_manager: SourceManager,
    catalog_manager: CatalogManager,
    tmp_path: Path,
) -> None:
    # Build a real multi-file .torrent using our pure-Python bencoder
    torrent_meta = {
        b"announce": b"https://tracker.example.org/announce",
        b"info": {
            b"name": b"Redump-GC-RVZ",
            b"piece length": 262144,
            b"pieces": b"\x00" * 20,
            b"files": [
                {b"length": 1200, b"path": [b"README.txt"]},
                {b"length": 750000000, b"path": [b"USA", b"F-Zero GX (USA).rvz"]},
                {b"length": 1459978240, b"path": [b"USA", b"F-Zero GX (USA).iso"]},
                {b"length": 500, b"path": [b"..", b"evil.sh"]},
            ],
        },
    }
    torrent_path = tmp_path / "minerva_gc.torrent"
    torrent_path.write_bytes(bencode(torrent_meta))

    decoded = bdecode(torrent_path.read_bytes())
    assert decoded[b"info"][b"name"] == b"Redump-GC-RVZ"

    files = parse_torrent_files(torrent_path)
    # Path traversal entry ("../evil.sh") must be filtered out; indices remain 1-based!
    assert len(files) == 3
    assert files[1].file_index == 2
    assert files[1].filename == "F-Zero GX (USA).rvz"

    with pytest.raises(BencodeError):
        bdecode(b"d3:bad")

    # Configure Level 4 torrent_index source and verify resolver picks index 2 (.rvz > .iso)
    source_manager.save_raw_json(
        json.dumps(
            {
                "version": "1.1",
                "bios_sources": [],
                "sources": [
                    {
                        "id": "minerva_gc",
                        "name": "Minerva GC",
                        "type": "torrent_index",
                        "system_id": "gamecube",
                        "torrent_path": str(torrent_path),
                        "enabled": True,
                    }
                ],
            }
        )
    )
    resolver = ResolverManager(app_paths, db, source_manager)
    gc = catalog_manager.get_system("gamecube")
    assert gc is not None
    g_fzero = _make_dat_game(db, "gamecube", "F-Zero GX (USA)", "F-Zero GX (USA).iso")

    # Mock archive search returning empty so cascade proceeds to Level 4
    def empty_archive(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"response": {"docs": []}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(empty_archive)) as client:
        resolved = await resolver.resolve_game_source_async(g_fzero, gc, client=client)

    assert resolved.source_level == 4
    assert resolved.torrent_file_index == 2
    assert resolved.filename == "F-Zero GX (USA).rvz"
    assert resolved.torrent_path == torrent_path

    # Verify safe argv list for aria2c --select-file (no shell string, spaces safe)
    dest_with_spaces = tmp_path / "my roms folder"
    cmd = build_aria2c_select_command("/usr/bin/aria2c", torrent_path, 2, dest_with_spaces)
    assert cmd[0] == "/usr/bin/aria2c"
    assert "--select-file=2" in cmd
    assert "--seed-time=0" in cmd
    assert str(dest_with_spaces) in cmd
    assert str(torrent_path) == cmd[-1]


@pytest.mark.asyncio
async def test_bios_auto_resolution_via_archive_with_strict_md5(
    app_paths: AppPaths, db: Database, source_manager: SourceManager
) -> None:
    source_manager.save_raw_json(json.dumps({"version": "1.1", "bios_sources": [], "sources": []}))
    resolver = ResolverManager(app_paths, db, source_manager)
    bios_mgr = BiosManager(app_paths, source_manager, resolver=resolver)

    real_bios = b"REAL_PS1_SCPH5501_BIOS_BYTES"
    real_md5 = hashlib.md5(real_bios).hexdigest()
    spec = BiosSpec(filename="scph5501.bin", md5=real_md5, required=True)

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "advancedsearch.php" in url:
            return httpx.Response(
                200,
                json={"response": {"docs": [{"identifier": "retroarch-bios-pack", "title": "BIOS"}]}},
            )
        if "/metadata/retroarch-bios-pack" in url:
            return httpx.Response(
                200,
                json={
                    "files": [
                        {"name": "system/scph5501.bin", "size": str(len(real_bios)), "md5": real_md5}
                    ]
                },
            )
        if url.endswith("scph5501.bin"):
            return httpx.Response(
                200, content=real_bios, headers={"content-length": str(len(real_bios))}
            )
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        res = await bios_mgr.download_and_verify_bios(spec, client=client)
        assert res.state == BiosHealthState.OK
        assert compute_md5(res.path) == real_md5


def test_dat_game_without_url_still_has_enabled_download_and_play_button(
    qapp,
    app_paths: AppPaths,
    db: Database,
    source_manager: SourceManager,
    catalog_manager: CatalogManager,
    core_manager,
    bios_manager,
    launcher,
    tmp_path: Path,
) -> None:
    from retrovault.input.gamepad_manager import GamepadManager
    from retrovault.ui.main_window import MainWindow

    _make_dat_game(db, "gamecube", "Super Smash Bros. Melee (USA)", "Melee.iso")
    win = MainWindow(
        paths=app_paths,
        db=db,
        source_manager=source_manager,
        catalog_manager=catalog_manager,
        core_manager=core_manager,
        bios_manager=bios_manager,
        launcher=launcher,
        gamepad_manager=GamepadManager(power_supply_root=tmp_path),
    )
    try:
        win.sidebar.select_system("gamecube")
        qapp.processEvents()
        cur = win.game_grid.current_game()
        assert cur is not None
        assert cur.download_url == ""
        assert win.detail_panel.primary_button.isEnabled() is True
        assert "Descargar y Jugar" in win.detail_panel.primary_button.text()
    finally:
        win.close()


@pytest.mark.asyncio
async def test_arcade_fbneo_matches_exact_shortname_only(
    app_paths: AppPaths,
    db: Database,
    source_manager: SourceManager,
    catalog_manager: CatalogManager,
) -> None:
    """FBNeo rejects mismatched romset names ('Romset is unknown'); resolver must match exact shortname."""
    source_manager.save_raw_json(json.dumps({"version": "1.1", "bios_sources": [], "sources": []}))
    resolver = ResolverManager(app_paths, db, source_manager)
    arcade = catalog_manager.get_system("arcade")
    assert arcade is not None

    kof98 = _make_dat_game(
        db,
        "arcade",
        "The King of Fighters '98 - The Slugfest (NGH-2420)",
        "kof98.zip",
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if "advancedsearch.php" in str(request.url):
            return httpx.Response(
                200,
                json={"response": {"docs": [{"identifier": "fbneo-test-set", "title": "FBNeo"}]}},
            )
        if "/metadata/fbneo-test-set" in str(request.url):
            return httpx.Response(
                200,
                json={
                    "files": [
                        {"name": "The King of Fighters '98.zip", "size": "38000000"},
                        {"name": "kof98.zip", "size": "39000000"},
                    ]
                },
            )
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        res = await resolver.resolve_game_source_async(kof98, arcade, client=client)
        assert res.source_level == 3
        assert res.filename == "kof98.zip"


@pytest.mark.asyncio
async def test_ngp_series_suffix_alias_matches_older_no_intro_titles(
    app_paths: AppPaths,
    db: Database,
    source_manager: SourceManager,
    catalog_manager: CatalogManager,
) -> None:
    """NGP No-Intro titles with 'Pocket Casino/Sports/Fighting Series' match older Archive.org names."""
    source_manager.save_raw_json(json.dumps({"version": "1.1", "bios_sources": [], "sources": []}))
    resolver = ResolverManager(app_paths, db, source_manager)
    ngp = catalog_manager.get_system("ngp")
    assert ngp is not None

    from retrovault.data.catalog_manager import extract_canonical_title

    neo21_entry = GameEntry(
        id=None,
        system_id="ngp",
        title="Neo 21 - Pocket Casino Series (World)",
        clean_title="neo 21 - pocket casino series (world)",
        canonical_title=extract_canonical_title("Neo 21 - Pocket Casino Series (World)"),
        filename="Neo 21 - Pocket Casino Series (World).ngc",
        extension=".ngc",
        source_id="libretro_db:ngp",
        download_url="",
        region="World",
    )
    db.upsert_games([neo21_entry])
    neo21 = db.query_games(system_id="ngp", search_query="Neo 21")[0]

    seen_queries: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if "advancedsearch.php" in str(request.url):
            seen_queries.append(str(request.url.params.get("q", "")))
            return httpx.Response(
                200,
                json={
                    "response": {
                        "docs": [
                            {
                                "identifier": "Neo-GeoPocketColorRomCollectionByGhostware",
                                "title": "Neo Geo Pocket Color Rom Collection",
                            }
                        ]
                    }
                },
            )
        if "/metadata/Neo-GeoPocketColorRomCollectionByGhostware" in str(request.url):
            return httpx.Response(
                200,
                json={
                    "files": [
                        {"name": "Neo 21 - Real Casino Series (World).zip", "size": "512000"},
                        {"name": "Baseball Stars Color (World) (En,Ja).zip", "size": "512000"},
                    ]
                },
            )
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        res = await resolver.resolve_game_source_async(neo21, ngp, client=client)
        assert res.source_level == 3
        assert res.filename == "Neo 21 - Real Casino Series (World).zip"
        # Ensure slash-containing system.name was expanded cleanly without literal "/"
        assert not any("Neo Geo Pocket / Color" in q for q in seen_queries)


@pytest.mark.asyncio
async def test_xbox_archive_filter_rejects_ps2_and_validates_xiso_range(
    app_paths: AppPaths,
    db: Database,
    source_manager: SourceManager,
    catalog_manager: CatalogManager,
) -> None:
    """Xbox resolver must reject PS2/PC/GameCube uploads (e.g. SLUS-20333) and verify XISO magic via Range."""
    from retrovault.core.resolver_manager import (
        XBOX_XISO_MAGIC,
        is_valid_archive_item_for_system,
    )

    assert is_valid_archive_item_for_system("SLUS-20333", "Turok Evolution (PlayStation 2 Version)", "xbox") is False
    assert is_valid_archive_item_for_system("turok4pcdvdmod", "Turok 4 - Evolution PC-DVDROM", "xbox") is False
    assert is_valid_archive_item_for_system("turok-evolution-gamecube-german", "Turok - Evolution (Gamecube)", "xbox") is False
    assert is_valid_archive_item_for_system("turok-evolution-xbox-360", "Turok (Xbox 360)", "xbox") is False
    assert is_valid_archive_item_for_system("xbox_essentials", "Xbox Essentials", "xbox") is True
    assert is_valid_archive_item_for_system("turok-evolution-xbox-german", "Turok - Evolution (Xbox)", "xbox") is True

    source_manager.save_raw_json(json.dumps({"version": "1.1", "bios_sources": [], "sources": []}))
    resolver = ResolverManager(app_paths, db, source_manager)
    xbox = catalog_manager.get_system("xbox")
    assert xbox is not None

    turok = _make_dat_game(db, "xbox", "Turok - Evolution (USA)", "Turok - Evolution (USA).iso")

    def handler(request: httpx.Request) -> httpx.Response:
        url_s = str(request.url)
        if "advancedsearch.php" in url_s:
            return httpx.Response(
                200,
                json={
                    "response": {
                        "docs": [
                            {"identifier": "SLUS-20333", "title": "Turok Evolution (PlayStation 2 Version)"},
                            {"identifier": "xbox-fake-iso", "title": "Turok Evolution Xbox Corrupted"},
                            {"identifier": "xbox-real-xiso", "title": "Turok Evolution (Xbox) XISO"},
                        ]
                    }
                },
            )
        if "/metadata/xbox-fake-iso" in url_s:
            return httpx.Response(
                200,
                json={"files": [{"name": "Turok - Evolution (USA).iso", "size": "2200000000"}]},
            )
        if "/metadata/xbox-real-xiso" in url_s:
            return httpx.Response(
                200,
                json={"files": [{"name": "Turok - Evolution (USA).xiso.iso", "size": "2100000000"}]},
            )
        if "/download/xbox-fake-iso/" in url_s:
            # 20-byte Range probe returns non-XISO junk -> must be rejected!
            return httpx.Response(206, content=b"\x00" * 20)
        if "/download/xbox-real-xiso/" in url_s:
            # 20-byte Range probe returns genuine MICROSOFT*XBOX*MEDIA magic!
            return httpx.Response(206, content=XBOX_XISO_MAGIC)
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        res = await resolver.resolve_game_source_async(turok, xbox, client=client)
        assert res.source_level == 3
        assert res.archive_identifier == "xbox-real-xiso"
        assert res.filename == "Turok - Evolution (USA).xiso.iso"


@pytest.mark.asyncio
async def test_per_game_archive_queries_use_relevance_sort_for_ps2(
    app_paths: AppPaths,
    db: Database,
    source_manager: SourceManager,
    catalog_manager: CatalogManager,
) -> None:
    """Targeted per-game Archive.org queries must sort by relevance (no sort[]=downloads desc) so exact uploads aren't crowded out by older demos."""
    source_manager.save_raw_json(json.dumps({"version": "1.1", "bios_sources": [], "sources": []}))
    resolver = ResolverManager(app_paths, db, source_manager)
    ps2 = catalog_manager.get_system("ps2")
    assert ps2 is not None

    mgs2 = _make_dat_game(
        db,
        "ps2",
        "Metal Gear Solid 2 - Sons of Liberty (USA)",
        "Metal Gear Solid 2 - Sons of Liberty (USA).iso",
    )

    game_query_sorts: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url_s = str(request.url)
        if "advancedsearch.php" in url_s:
            q = request.url.params.get("q", "")
            if "metal gear solid 2" in q.lower():
                game_query_sorts.append(request.url.params.get("sort[]"))
                return httpx.Response(
                    200,
                    json={
                        "response": {
                            "docs": [
                                {
                                    "identifier": "mgs2-usa-exact",
                                    "title": "Metal Gear Solid 2: Sons Of Liberty (USA) PlayStation 2 ROM",
                                }
                            ]
                        }
                    },
                )
            return httpx.Response(200, json={"response": {"docs": []}})
        if "/metadata/mgs2-usa-exact" in url_s:
            return httpx.Response(
                200,
                json={
                    "files": [
                        {
                            "name": "Metal Gear Solid 2 - Sons of Liberty (USA).zip",
                            "size": "3426950693",
                        }
                    ]
                },
            )
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        res = await resolver.resolve_game_source_async(mgs2, ps2, client=client)
        assert res.source_level == 3
        assert res.archive_identifier == "mgs2-usa-exact"
        assert res.filename == "Metal Gear Solid 2 - Sons of Liberty (USA).zip"
        assert game_query_sorts and all(s is None for s in game_query_sorts)
