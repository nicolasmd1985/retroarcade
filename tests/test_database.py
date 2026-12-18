"""Tests for SQLite + FTS5 catalog database, search sanitization, counts, and cache tracking."""

from __future__ import annotations

from pathlib import Path

from retrovault.data.database import Database, build_fts5_query
from retrovault.data.models import FilterMode, GameEntry


def _make_game(
    system_id: str,
    title: str,
    filename: str = "game.rom",
    url: str = "https://example.org/game.rom",
    description: str = "",
) -> GameEntry:
    return GameEntry(
        id=None,
        system_id=system_id,
        title=title,
        clean_title=title.lower(),
        filename=filename,
        extension=Path(filename).suffix.lower() or ".rom",
        source_id="test_src",
        download_url=url,
        region="USA",
        size_bytes=1024,
        description=description,
    )


def test_fts5_query_sanitization() -> None:
    assert build_fts5_query("") == ""
    assert build_fts5_query("   ") == ""
    assert build_fts5_query("L'Abbaye des Morts") == '"L"* AND "Abbaye"* AND "des"* AND "Morts"*'
    assert build_fts5_query('Mario: "Super" (USA) - 64!') == '"Mario"* AND "Super"* AND "USA"* AND "64"*'


def test_fts5_search_and_filters(db: Database, tmp_path: Path) -> None:
    games = [
        _make_game("nes", "Alter Ego (Homebrew)", "alterego.nes", description="Puzle de reflejo fantasma"),
        _make_game("snes", "Chrono Trigger (USA)", "chrono.sfc", description="Clásico RPG temporal"),
        _make_game("genesis", "L'Abbaye des Morts", "abbaye.bin", description="Plataformas de Locomalito"),
        _make_game("gamecube", "Metroid Prime (USA)", "metroid.rvz", description="Aventura espacial 3D"),
    ]
    assert db.upsert_games(games) == 4
    assert db.total_games() == 4

    # Instant FTS5 prefix & special-character search (no syntax error on apostrophe/punctuation)
    res_abbaye = db.query_games(search_query="L'Abbaye")
    assert len(res_abbaye) == 1
    assert res_abbaye[0].title == "L'Abbaye des Morts"

    res_desc = db.query_games(search_query="fantas")
    assert len(res_desc) == 1
    assert res_desc[0].system_id == "nes"

    res_diacritics = db.query_games(search_query="clasico")
    assert len(res_diacritics) == 1
    assert res_diacritics[0].title == "Chrono Trigger (USA)"

    # Mark local ROM & favorite, then verify filters & upsert preservation
    nes_game = db.query_games(system_id="nes")[0]
    assert nes_game.id is not None
    rom_file = tmp_path / "alterego.nes"
    rom_file.write_bytes(b"NES\x1a" + b"\x00" * 100)
    db.set_local_rom(nes_game.id, rom_file)
    db.set_favorite(nes_game.id, True)

    assert len(db.query_games(filter_mode=FilterMode.DOWNLOADED)) == 1
    assert len(db.query_games(filter_mode=FilterMode.FAVORITES)) == 1

    # Upserting same game must NOT wipe local_path or is_favorite
    db.upsert_games([_make_game("nes", "Alter Ego (Homebrew)", "alterego.nes", description="Actualizado")])
    refreshed = db.get_game(nes_game.id)
    assert refreshed is not None
    assert refreshed.is_favorite is True
    assert refreshed.local_path == str(rom_file)
    assert refreshed.description == "Actualizado"

    # Counts and disk cache tracking
    counts = db.get_system_counts()
    assert counts["nes"].total == 1
    assert counts["nes"].downloaded == 1
    assert counts["nes"].cache_bytes == 104

    # Deleting local file on disk is reconciled by verify_local_files()
    rom_file.unlink()
    cleared = db.verify_local_files()
    assert cleared == 1
    assert db.get_game(nes_game.id).local_path is None  # type: ignore[union-attr]
