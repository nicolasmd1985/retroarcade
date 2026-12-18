"""Tests for http_index, archive_org, DAT parsers, extension priority, and libretro-thumbnails sanitization."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from retrovault.data.catalog_manager import (
    CatalogManager,
    build_libretro_boxart_url,
    sanitize_thumbnail_name,
    select_best_candidates_by_priority,
)
from retrovault.data.source_manager import (
    RemoteFileCandidate,
    SourceManager,
    parse_archive_org_metadata,
    parse_dat_file,
    parse_http_index_html,
)


def test_parse_http_index_myrient_apache_nginx() -> None:
    html = """
    <html><body>
    <table>
      <tr><td><a href="../">Parent Directory</a></td><td>-</td></tr>
      <tr><td><a href="Super%20Mario%20Sunshine%20%28USA%29.rvz">Super Mario Sunshine (USA).rvz</a></td><td>1.1 GiB</td></tr>
      <tr><td><a href="Super%20Mario%20Sunshine%20%28USA%29.iso">Super Mario Sunshine (USA).iso</a></td><td>1.4 GiB</td></tr>
      <tr><td><a href="Pikmin%20%28USA%29.gcz">Pikmin (USA).gcz</a></td><td>420.5 MiB</td></tr>
      <tr><td><a href="Subdir/">Subdir/</a></td><td>-</td></tr>
      <tr><td><a href="?C=N;O=D">Sort</a></td><td>-</td></tr>
    </table>
    </body></html>
    """
    candidates = parse_http_index_html(html, "https://myrient.example.org/files/Redump/GC")
    names = [c.filename for c in candidates]
    assert names == [
        "Super Mario Sunshine (USA).rvz",
        "Super Mario Sunshine (USA).iso",
        "Pikmin (USA).gcz",
    ]
    assert candidates[0].url == "https://myrient.example.org/files/Redump/GC/Super%20Mario%20Sunshine%20%28USA%29.rvz"
    assert candidates[0].size_bytes > 1_000_000_000
    assert candidates[2].size_bytes > 400_000_000


def test_parse_archive_org_metadata() -> None:
    payload = {
        "files": [
            {"name": "collection_meta.xml", "size": "2048"},
            {"name": "collection.torrent", "size": "15000"},
            {"name": "roms/Metroid Prime (USA).rvz", "size": "123456789"},
            {"name": "roms/Metroid Prime (USA).iso", "size": "1459978240"},
            {"name": "roms/Luigi's Mansion (USA).gcz", "size": "250000000"},
        ]
    }
    candidates = parse_archive_org_metadata(payload, "gc-test-set")
    assert len(candidates) == 3
    assert candidates[0].filename == "Metroid Prime (USA).rvz"
    assert candidates[0].url == "https://archive.org/download/gc-test-set/roms/Metroid%20Prime%20%28USA%29.rvz"
    assert candidates[0].size_bytes == 123456789


def test_extension_priority_gamecube_and_wii(catalog_manager: CatalogManager) -> None:
    gc = catalog_manager.get_system("gamecube")
    wii = catalog_manager.get_system("wii")
    assert gc is not None and wii is not None

    gc_candidates = [
        RemoteFileCandidate("F-Zero GX (USA).iso", "https://ex/fzero.iso", 1400000000),
        RemoteFileCandidate("F-Zero GX (USA).gcz", "https://ex/fzero.gcz", 900000000),
        RemoteFileCandidate("F-Zero GX (USA).rvz", "https://ex/fzero.rvz", 650000000),
        RemoteFileCandidate("Zelda Demo (Demo).rvz", "https://ex/demo.rvz", 100000),
        RemoteFileCandidate("readme.txt", "https://ex/readme.txt", 100),
    ]
    selected_gc = select_best_candidates_by_priority(
        gc_candidates, gc, "src_gc", exclude_patterns=["(Demo)"]
    )
    assert len(selected_gc) == 1
    assert selected_gc[0].extension == ".rvz"
    assert selected_gc[0].filename == "F-Zero GX (USA).rvz"

    wii_candidates = [
        RemoteFileCandidate("Super Mario Galaxy (USA).iso", "https://ex/smg.iso", 4700000000),
        RemoteFileCandidate("Super Mario Galaxy (USA).wbfs", "https://ex/smg.wbfs", 3500000000),
        RemoteFileCandidate("Super Mario Galaxy (USA).rvz", "https://ex/smg.rvz", 2900000000),
    ]
    selected_wii = select_best_candidates_by_priority(wii_candidates, wii, "src_wii")
    assert len(selected_wii) == 1
    assert selected_wii[0].extension == ".rvz"


def test_parse_xml_and_clrmamepro_dat(catalog_manager: CatalogManager, tmp_path: Path) -> None:
    nes = catalog_manager.get_system("nes")
    assert nes is not None

    xml_dat = tmp_path / "nes.dat"
    xml_dat.write_text(
        """<?xml version="1.0"?>
        <datafile>
          <game name="Super Mario Bros. (World)">
            <description>Super Mario Bros. (World)</description>
            <rom name="Super Mario Bros. (World).nes" size="40976"/>
          </game>
        </datafile>""",
        encoding="utf-8",
    )
    xml_entries = parse_dat_file(xml_dat, nes, "nointro_nes", "https://roms.example.org/nes/")
    assert len(xml_entries) == 1
    assert xml_entries[0].title == "Super Mario Bros. (World)"
    assert xml_entries[0].region == "World"
    assert xml_entries[0].download_url.endswith("Super%20Mario%20Bros.%20%28World%29.nes")

    cmp_dat = tmp_path / "nes_cmp.dat"
    cmp_dat.write_text(
        """game (
            name "Blade Buster (Japan)"
            rom ( name "Blade Buster (Japan).nes" size 65552 )
        )""",
        encoding="utf-8",
    )
    cmp_entries = parse_dat_file(cmp_dat, nes, "libretro_nes")
    assert len(cmp_entries) == 1
    assert cmp_entries[0].title == "Blade Buster (Japan)"
    assert cmp_entries[0].size_bytes == 65552


def test_libretro_thumbnail_sanitization() -> None:
    assert sanitize_thumbnail_name("Tom & Jerry: War* of/the Whiskers") == "Tom _ Jerry_ War_ of_the Whiskers"
    url = build_libretro_boxart_url(
        "Nintendo - GameCube", "The Legend of Zelda: The Wind Waker (USA)"
    )
    assert (
        url
        == "https://thumbnails.libretro.com/Nintendo%20-%20GameCube/Named_Boxarts/"
        "The%20Legend%20of%20Zelda_%20The%20Wind%20Waker%20%28USA%29.png"
    )


def test_source_manager_validation_and_save(source_manager: SourceManager) -> None:
    with pytest.raises(ValueError):
        source_manager.save_raw_json(json.dumps({"sources": [{"id": "bad", "type": "ftp"}]}))
    with pytest.raises(ValueError):
        source_manager.save_raw_json(json.dumps({"sources": [{"id": "no_url", "type": "http_index"}]}))

    valid_payload = {
        "version": "1.0",
        "bios_sources": [],
        "sources": [
            {
                "id": "custom_http",
                "name": "Custom",
                "type": "http_index",
                "system_id": "nes",
                "url": "https://example.org/nes/",
                "enabled": True,
            }
        ],
    }
    saved = source_manager.save_raw_json(json.dumps(valid_payload))
    assert len(saved["sources"]) == 1
    assert source_manager.reload()["sources"][0]["id"] == "custom_http"


@pytest.mark.asyncio
async def test_multi_source_priority_never_downgrades_rvz_to_iso(
    catalog_manager: CatalogManager,
) -> None:
    import httpx

    catalog_manager.source_manager.save_raw_json(
        json.dumps(
            {
                "version": "1.0",
                "bios_sources": [],
                "sources": [
                    {
                        "id": "src_rvz",
                        "name": "GC RVZ",
                        "type": "http_index",
                        "system_id": "gamecube",
                        "url": "https://mirror.test/rvz/",
                        "enabled": True,
                    },
                    {
                        "id": "src_iso",
                        "name": "GC ISO",
                        "type": "http_index",
                        "system_id": "gamecube",
                        "url": "https://mirror.test/iso/",
                        "enabled": True,
                    },
                ],
            }
        )
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/rvz/"):
            return httpx.Response(200, text='<a href="Pikmin%20%28USA%29.rvz">Pikmin (USA).rvz</a>')
        if request.url.path.endswith("/iso/"):
            return httpx.Response(200, text='<a href="Pikmin%20%28USA%29.iso">Pikmin (USA).iso</a>')
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        report = await catalog_manager.sync_all_sources(client=client)
        assert report.sources_synced == 2
        assert not report.errors

    games = catalog_manager.db.query_games(system_id="gamecube", search_query="Pikmin")
    assert len(games) == 1
    assert games[0].extension == ".rvz"
