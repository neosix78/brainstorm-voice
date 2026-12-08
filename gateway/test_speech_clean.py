"""clean_for_speech: wikilink Obsidian rimossi dalla voce."""
from providers import clean_for_speech


def test_wikilinks_stripped_and_underscores_spaced():
    out = clean_for_speech(
        "Guarda il fascicolo [[fornitore-rapporti-commerciali]] per i dettagli."
    )
    assert "[[" not in out and "]]" not in out
    assert "fornitore-rapporti-commerciali" in out


def test_wikilink_alias_keeps_display_text():
    out = clean_for_speech("Ne parliamo in [[pivot-strategico-negozio|questa nota]].")
    assert "questa nota" in out
    assert "[[" not in out


def test_markdown_still_stripped():
    assert clean_for_speech("**attenzione** `codice`") == "attenzione codice"


def test_file_extension_stripped_for_qwen_tts():
    # "journal 2026-11-25.md" bloccava la sintesi Qwen in timeout (25/11).
    out = clean_for_speech("Li ritrovo nel journal 2026-11-25.md, dove c'è il dettaglio.")
    assert ".md" not in out
    assert "2026-11-25" in out
    assert ", dove" in out
