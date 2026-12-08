"""Eco-cancelazione testuale: la voce dell'app non deve diventare la frase dell'utente."""
import time

from app import SessionState, _norm_tokens


def test_norm_tokens_strips_accents_and_punctuation():
    assert _norm_tokens("L'ultima questione, È pronta!") == ["l", "ultima", "questione", "e", "pronta"]


def test_echo_of_spoken_response_is_rejected():
    s = SessionState()
    s.remember_spoken(
        "Ti riferisci alla questione del sito web pagato 700 euro e alla commissione dell'uno per cento?"
    )
    # Whisper ricopia la domanda dell'app (con piccole variazioni).
    assert s.is_probable_echo("Ti riferisci alla questione del sito web pagato settecento euro")


def test_legit_user_reply_is_not_echo():
    s = SessionState()
    s.remember_spoken(
        "Ti riferisci alla questione del sito web pagato 700 euro e alla commissione dell'uno per cento?"
    )
    assert not s.is_probable_echo("No, parlami della stampa tre D invece")


def test_short_confirmations_never_rejected():
    s = SessionState()
    s.remember_spoken("Vuoi che salvi i punti salienti della sessione?")
    assert not s.is_probable_echo("sì salvalo")


def test_old_spoken_text_out_of_window_is_ignored():
    s = SessionState()
    s.spoken_recent.append((time.monotonic() - 120.0, _norm_tokens(
        "Il fascicolo del fornitore riporta l'aggiornamento delle settecento euro"
    )))
    assert not s.is_probable_echo("Il fascicolo del fornitore riporta l'aggiornamento")


def test_echo_spanning_two_sentences_is_rejected():
    """L'eco e' l'inizio della risposta = 2 frasi consecutive: da sole non
    reacherebbero il 60%, e il turno fantasma annullerebbe la lettura in corso."""
    s = SessionState()
    s.remember_spoken("Ciao!")
    s.remember_spoken("Come procediamo oggi con l'APK firmato per l'assistenza?")
    s.remember_spoken("Posso anche riassumere i progetti aperti sul negozio.")
    # L'app risintetizza l'inizio della risposta (2 frasi, Whisper approssima).
    assert s.is_probable_echo(
        "Ciao come procediamo oggi con la apk firmata per l'assistenza"
    )


def test_multi_sentence_echo_still_allows_fresh_topic():
    s = SessionState()
    s.remember_spoken("Come procediamo oggi con l'APK firmato?")
    s.remember_spoken("Posso anche riassumere i progetti aperti.")
    assert not s.is_probable_echo("Ho bisogno del prezzo della lavastoviglie incasso quattrocento")
