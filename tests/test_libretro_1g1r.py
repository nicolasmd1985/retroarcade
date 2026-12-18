"""Tests for libretro-database DAT mapping, ETag caching, 1G1R filtering, and 20,000+ game performance."""

from __future__ import annotations

import time
from pathlib import Path

import httpx
import pytest

from retrovault.data.catalog_manager import (
    CatalogManager,
    apply_1g1r_selection,
    extract_canonical_title,
    extract_revision_score,
    is_non_retail_title,
    region_priority_rank,
)
from retrovault.data.database import Database
from retrovault.data.libretro_catalog import LibretroCatalogSyncer
from retrovault.data.models import GameEntry
from retrovault.data.source_manager import parse_dat_file
from retrovault.paths import AppPaths


def test_all_systems_have_official_libretro_dat_urls(catalog_manager: CatalogManager) -> None:
    assert len(catalog_manager.systems_order) == 25
    for sys_cfg in catalog_manager.systems_order:
        assert len(sys_cfg.dat_urls) >= 1, f"{sys_cfg.id} carece de dat_urls"
        for url in sys_cfg.dat_urls:
            assert url.startswith(
                (
                    "https://raw.githubusercontent.com/libretro/libretro-database/master/metadat/",
                    "https://raw.githubusercontent.com/libretro/libretro-database/master/dat/",
                )
            )
            assert url.endswith(".dat")


def test_pc_dos_dat_genre_classification_and_db_filtering(
    catalog_manager: CatalogManager, db: Database, tmp_path: Path
) -> None:
    pc = catalog_manager.get_system("pc_dos")
    assert pc is not None
    assert pc.core == "dosbox_pure_libretro"
    assert pc.keep_compressed is True

    dos_dat = tmp_path / "DOS.dat"
    dos_dat.write_text(
        """game (
            name "Doom"
            genre "Action"
            releaseyear "1993"
            developer "id Software"
            rom ( name "DOOM.EXE" size 715493 crc 11111111 )
        )
        game (
            name "Elder Scrolls, The - Arena"
            genre "Role-playing (RPG)"
            releaseyear "1994"
            developer "Bethesda Softworks"
            rom ( name "ARENA.BAT" size 1024 crc 22222222 )
        )
        game (
            name "Secret of Monkey Island, The"
            genre "Adventure"
            releaseyear "1990"
            developer "Lucasfilm Games"
            rom ( name "MONKEY.EXE" size 65536 crc 33333333 )
        )
        game (
            name "Warcraft - Orcs & Humans"
            genre "Strategy"
            releaseyear "1994"
            developer "Blizzard Entertainment"
            rom ( name "WAR.EXE" size 250000 crc 44444444 )
        )
        game (
            name "Adult Only Example"
            genre "Adult"
            releaseyear "1995"
            rom ( name "ADULT.EXE" size 1000 crc 55555555 )
        )""",
        encoding="utf-8",
    )

    entries = parse_dat_file(dos_dat, pc, "libretro_db:pc_dos")
    assert len(entries) == 4  # Adult entry skipped
    by_title = {e.title: e for e in entries}
    assert by_title["Doom"].genre == "Disparos"
    assert by_title["Doom"].extension == ".zip"
    assert "id Software" in by_title["Doom"].description
    assert by_title["Elder Scrolls, The - Arena"].genre == "RPG"
    assert by_title["Secret of Monkey Island, The"].genre == "Aventura"
    assert by_title["Warcraft - Orcs & Humans"].genre == "Estrategia"

    apply_1g1r_selection(entries, pc)
    db.upsert_games(entries)

    counts = db.get_genre_counts("pc_dos", only_1g1r=True)
    assert counts == {"Disparos": 1, "RPG": 1, "Aventura": 1, "Estrategia": 1}

    shooters = db.query_games(system_id="pc_dos", genre="Disparos", only_1g1r=True)
    assert [g.title for g in shooters] == ["Doom"]
    rpgs = db.query_games(system_id="pc_dos", genre="RPG", only_1g1r=True)
    assert [g.title for g in rpgs] == ["Elder Scrolls, The - Arena"]


def test_1g1r_region_revision_and_non_retail_rules(catalog_manager: CatalogManager) -> None:
    gc = catalog_manager.get_system("gamecube")
    assert gc is not None

    assert extract_canonical_title("Super Mario Sunshine (USA) (Rev 1)") == "super mario sunshine"
    assert extract_canonical_title("Final Fantasy VII (USA) (Disc 1)") == "final fantasy vii disc 1"
    assert extract_canonical_title("Final Fantasy VII (USA) (Disc 2)") == "final fantasy vii disc 2"

    assert is_non_retail_title("Metroid Prime (USA) (Beta)") is True
    assert is_non_retail_title("Zelda (USA) (Proto 1)") is True
    assert is_non_retail_title("Pikmin (Europe) (Demo)") is True
    assert is_non_retail_title("[BIOS] Nintendo GameCube IPL") is True
    assert is_non_retail_title("Alter Ego (Homebrew)") is False
    assert is_non_retail_title("Super Mario Sunshine (USA)") is False

    # Priority order: USA > World > Europe > Spain > Japan > other
    assert (
        region_priority_rank("Game (USA)")
        < region_priority_rank("Game (World)")
        < region_priority_rank("Game (Europe)")
        < region_priority_rank("Game (Spain)")
        < region_priority_rank("Game (Japan)")
        < region_priority_rank("Game (Korea)")
    )
    assert extract_revision_score("Game (USA) (Rev 2)") > extract_revision_score("Game (USA) (Rev 1)")
    assert extract_revision_score("Game (USA) (Rev 1)") > extract_revision_score("Game (USA)")

    titles = [
        "007 - Agent Under Fire (Japan)",
        "007 - Agent Under Fire (Europe)",
        "007 - Agent Under Fire (USA)",
        "007 - Agent Under Fire (USA) (Rev 1)",
        "007 - Agent Under Fire (USA) (Beta)",
        "007 - Agent Under Fire (USA) (Proto)",
        "[BIOS] GameCube IPL (USA)",
    ]
    entries = [
        GameEntry(
            id=None,
            system_id="gamecube",
            title=t,
            clean_title=t.lower(),
            filename=f"{t}.iso",
            extension=".iso",
            source_id="test",
            download_url="",
        )
        for t in titles
    ]
    apply_1g1r_selection(entries, gc)

    primaries = [e for e in entries if e.is_primary_1g1r]
    non_retails = [e for e in entries if e.is_non_retail]
    assert len(primaries) == 1
    assert primaries[0].title == "007 - Agent Under Fire (USA) (Rev 1)"
    assert len(non_retails) == 3


def test_dat_parser_handles_fbneo_unquoted_and_nes_unh_dedup(
    catalog_manager: CatalogManager, tmp_path: Path
) -> None:
    arcade = catalog_manager.get_system("arcade")
    nes = catalog_manager.get_system("nes")
    assert arcade is not None and nes is not None

    fbneo_dat = tmp_path / "fbneo.dat"
    fbneo_dat.write_text(
        """game (
            name "'88 Games"
            rom ( name 88games.zip size 758474 crc C1544E79 md5 512c9d6d85b185be4be1150891301a68 sha1 3d9935c4622637ce80b6c3b18477d74aa4c2fb3d )
        )""",
        encoding="utf-8",
    )
    arc_entries = parse_dat_file(fbneo_dat, arcade, "libretro_db:arcade")
    assert len(arc_entries) == 1
    assert arc_entries[0].filename == "88games.zip"
    assert arc_entries[0].crc32 == "c1544e79"
    assert arc_entries[0].md5 == "512c9d6d85b185be4be1150891301a68"
    assert arc_entries[0].sha1 == "3d9935c4622637ce80b6c3b18477d74aa4c2fb3d"

    nes_dat = tmp_path / "nes.dat"
    nes_dat.write_text(
        """game (
            name "Super Mario Bros. (World)"
            region "World"
            rom ( name "Super Mario Bros. (World).unh" size 40960 crc AAAA1111 )
        )
        game (
            name "Super Mario Bros. (World)"
            region "World"
            rom ( name "Super Mario Bros. (World).nes" size 40976 crc BBBB2222 )
        )""",
        encoding="utf-8",
    )
    nes_entries = parse_dat_file(nes_dat, nes, "libretro_db:nes")
    assert len(nes_entries) == 1
    assert nes_entries[0].extension == ".nes"
    assert nes_entries[0].crc32 == "bbbb2222"


@pytest.mark.asyncio
async def test_libretro_catalog_sync_etag_304_and_offline_cache(
    app_paths: AppPaths, db: Database, catalog_manager: CatalogManager
) -> None:
    syncer = LibretroCatalogSyncer(app_paths, db, catalog_manager)
    nes = catalog_manager.get_system("nes")
    assert nes is not None

    sample_dat = """game (
        name "Contra (USA)"
        region "USA"
        rom ( name "Contra (USA).nes" size 131088 crc 11223344 )
    )
    game (
        name "Contra (Japan)"
        region "Japan"
        rom ( name "Contra (Japan).nes" size 131088 crc 55667788 )
    )
    game (
        name "Contra (USA) (Beta)"
        region "USA"
        rom ( name "Contra (USA) (Beta).nes" size 131088 crc 99AABBCC )
    )"""

    seen_inm: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        inm = request.headers.get("if-none-match", "")
        if inm:
            seen_inm.append(inm)
            return httpx.Response(304)
        return httpx.Response(
            200,
            text=sample_dat,
            headers={"ETag": 'W/"nes-etag-v1"', "Last-Modified": "Tue, 24 Nov 2026 00:00:00 GMT"},
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        res1 = await syncer.sync_system(nes, client=client)
        assert res1.error is None
        assert res1.total_entries == 3
        assert res1.primary_1g1r_entries == 1
        assert res1.from_cache is False

        # Second sync sends If-None-Match and receives HTTP 304 Not Modified -> uses cache cleanly
        res2 = await syncer.sync_system(nes, client=client)
        assert res2.error is None
        assert res2.from_cache is True
        assert seen_inm == ['W/"nes-etag-v1"']

    # Verify DB 1G1R vs All regions counts
    assert len(db.query_games(system_id="nes", only_1g1r=True)) == 1
    assert db.query_games(system_id="nes", only_1g1r=True)[0].title == "Contra (USA)"
    assert len(db.query_games(system_id="nes", only_1g1r=False)) == 3


def test_20000_games_fts5_and_viewport_only_boxart(
    qapp,
    app_paths: AppPaths,
    db: Database,
    catalog_manager: CatalogManager,
) -> None:
    from retrovault.ui.widgets.game_grid import GameGridWidget

    # Insert 20,000 games across systems
    bulk = [
        GameEntry(
            id=None,
            system_id="nes" if i % 2 == 0 else "gamecube",
            title=f"Historical Title {i:05d} (USA)",
            clean_title=f"historical title {i:05d} (usa)",
            canonical_title=f"historical title {i:05d}",
            filename=f"title_{i:05d}.nes",
            extension=".nes",
            source_id="libretro_db:test",
            download_url="",
            region="USA",
            is_primary_1g1r=True,
            is_non_retail=False,
        )
        for i in range(20000)
    ]
    t0 = time.perf_counter()
    db.upsert_games(bulk)
    insert_s = time.perf_counter() - t0
    assert insert_s < 5.0, f"Carga de 20k juegos demasiado lenta: {insert_s:.2f}s"

    # FTS5 instant search on 20,000 rows
    t1 = time.perf_counter()
    found = db.query_games(search_query="19876", only_1g1r=True)
    query_ms = (time.perf_counter() - t1) * 1000.0
    assert len(found) == 1
    assert query_ms < 150.0, f"Búsqueda FTS5 en 20k juegos demasiado lenta: {query_ms:.1f}ms"

    # Viewport-only boxart queueing check: MUST NOT queue 20,000 requests!
    requested_ids: list[int] = []
    grid = GameGridWidget(
        systems=catalog_manager.systems,
        request_boxart=lambda g: requested_ids.append(g.id or -1),
    )
    grid.resize(800, 650)
    grid.show()
    qapp.processEvents()

    all_20k = db.query_games(only_1g1r=True)
    grid.set_games(all_20k)
    grid._enqueue_visible_boxart()
    qapp.processEvents()

    assert grid.model.rowCount() == 20000
    assert 4 <= len(requested_ids) <= 40, (
        f"Se esperaban solo carátulas visibles en viewport, se encolaron {len(requested_ids)}"
    )
    grid.close()
