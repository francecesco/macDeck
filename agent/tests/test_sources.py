import json
import re
import os
import time
from pathlib import Path

from macdeck import paths, sources
from macdeck.executor import Result as R

LSAPPINFO_LIST = '''\
 1) "loginwindow" ASN:0x0-0x3003:
    bundleID="com.apple.loginwindow"
    pid = 410 type="UIElement"
 2) "Mail" ASN:0x0-0x1a01a:
    bundleID="com.apple.mail"
    bundle path="/System/Applications/Mail.app"
 3) "Slack" ASN:0x0-0x6ba0d9a2:
    bundleID="com.tinyspeck.slackmacgap"
'''


def test_il_registro_conosce_le_sonde_di_base():
    assert {"volume", "media", "system"} <= set(sources.REGISTRY)


def test_known_keys_elenca_chiave_punto_campo():
    keys = sources.known_keys()
    assert "volume.level" in keys
    assert "media.title" in keys
    assert keys == sorted(keys)


def test_empty_snapshot_ha_una_voce_per_sonda_con_tutti_i_campi():
    snap = sources.empty_snapshot()
    assert snap["volume"] == {"level": None, "muted": None}
    assert snap["media"]["app"] is None


def test_running_apps_legge_nomi_e_bundle_id_in_minuscolo(fake_ex):
    fake_ex.replies = {"lsappinfo list": R(True, out=LSAPPINFO_LIST)}
    running = sources.running_apps(fake_ex)
    assert "mail" in running
    assert "com.apple.mail" in running
    assert "com.tinyspeck.slackmacgap" in running
    assert "slack" in running


def test_running_apps_su_errore_e_vuoto(fake_ex):
    fake_ex.replies = {"lsappinfo list": R(False, error="boom")}
    assert sources.running_apps(fake_ex) == frozenset()


LSAPPINFO_FRONT = 'ASN:0x0-0x6ba0d9a2:\n'
LSAPPINFO_INFO = '''\
"LSDisplayName"="iTerm"
"CFBundleIdentifier"="com.googlecode.iterm2"
"CFBundleExecutablePath"="/Applications/iTerm.app/Contents/MacOS/iTerm2"
'''


def _ctx(last=None):
    return sources.ProbeContext(running=frozenset(), now=0.0, last=last or {})


def test_parse_lsappinfo_info_legge_le_coppie_chiave_valore():
    d = sources.parse_lsappinfo_info(LSAPPINFO_INFO)
    assert d["LSDisplayName"] == "iTerm"
    assert d["CFBundleIdentifier"] == "com.googlecode.iterm2"


def test_front_espone_eseguibile_nome_visibile_e_bundle(fake_ex):
    fake_ex.replies = {
        "lsappinfo front": R(True, out=LSAPPINFO_FRONT),
        "lsappinfo info": R(True, out=LSAPPINFO_INFO),
    }
    f = sources.front(fake_ex, _ctx())
    assert f == {"app": "iTerm2", "name": "iTerm",
                 "bundle": "com.googlecode.iterm2", "changed": True}


def test_front_passa_lasn_a_info(fake_ex):
    fake_ex.replies = {
        "lsappinfo front": R(True, out=LSAPPINFO_FRONT),
        "lsappinfo info": R(True, out=LSAPPINFO_INFO),
    }
    sources.front(fake_ex, _ctx())
    info = [c for c in fake_ex.calls if c[1] == "info"][0]
    assert "ASN:0x0-0x6ba0d9a2:" in info


def test_front_changed_e_falso_se_lapp_e_la_stessa_di_prima(fake_ex):
    fake_ex.replies = {
        "lsappinfo front": R(True, out=LSAPPINFO_FRONT),
        "lsappinfo info": R(True, out=LSAPPINFO_INFO),
    }
    prima = {"app": "iTerm2", "name": "iTerm",
             "bundle": "com.googlecode.iterm2", "changed": True}
    assert sources.front(fake_ex, _ctx(last=prima))["changed"] is False


def test_front_senza_bundle_lascia_bundle_none(fake_ex):
    fake_ex.replies = {
        "lsappinfo front": R(True, out=LSAPPINFO_FRONT),
        "lsappinfo info": R(True, out='"LSDisplayName"="Boh"\n"CFBundleExecutablePath"="/x/Boh.app/Contents/MacOS/Boh"\n'),
    }
    f = sources.front(fake_ex, _ctx())
    assert f["bundle"] is None and f["app"] == "Boh"


def test_front_fallisce_se_lsappinfo_fallisce(fake_ex):
    fake_ex.replies = {"lsappinfo front": R(False, error="boh")}
    assert sources.front(fake_ex, _ctx()) is None


def test_front_senza_eseguibile_usa_il_nome_visibile(fake_ex):
    fake_ex.replies = {
        "lsappinfo front": R(True, out=LSAPPINFO_FRONT),
        "lsappinfo info": R(True, out='"LSDisplayName"="Boh"\n"CFBundleIdentifier"="it.boh.app"\n'),
    }
    f = sources.front(fake_ex, _ctx())
    assert f["app"] == "Boh"
    assert f["bundle"] == "it.boh.app"


def test_front_fallisce_se_info_fallisce(fake_ex):
    fake_ex.replies = {
        "lsappinfo front": R(True, out="ASN:0x0-0x1:\n"),
        "lsappinfo info": R(False, error="boh"),
    }
    assert sources.front(fake_ex, _ctx()) is None


def test_front_e_registrato_con_cadenza_di_un_secondo():
    assert sources.REGISTRY["front"].every == 1.0
    assert sources.REGISTRY["front"].app == ()


def test_mail_legge_le_non_lette(fake_ex):
    fake_ex.replies = {"unread count": R(True, out="12\n")}
    assert sources.mail(fake_ex, _ctx()) == {
        "unread": 12, "latest_subject": None, "latest_sender": None, "drafts": None}


def test_mail_con_output_strano_fallisce(fake_ex):
    fake_ex.replies = {"unread count": R(True, out="boh\n")}
    assert sources.mail(fake_ex, _ctx()) is None


def test_mail_e_vincolata_allapp_in_esecuzione():
    assert sources.REGISTRY["mail"].app == ("com.apple.mail",)
    assert sources.REGISTRY["mail"].every == 5.0


def test_slack_badge_presente(fake_ex):
    fake_ex.replies = {"AXStatusLabel": R(True, out="3\n")}
    assert sources.slack(fake_ex, _ctx()) == {"badge": "3"}


def test_slack_senza_badge_da_null_non_fallimento(fake_ex):
    fake_ex.replies = {"AXStatusLabel": R(True, out="missing value\n")}
    assert sources.slack(fake_ex, _ctx()) == {"badge": None}


def test_slack_errore_di_accessibilita_e_un_fallimento(fake_ex):
    fake_ex.replies = {"AXStatusLabel": R(False, error="-1719")}
    assert sources.slack(fake_ex, _ctx()) is None


def test_slack_e_vincolata_allapp():
    assert sources.REGISTRY["slack"].app == ("com.tinyspeck.slackmacgap",)


def test_calendar_legge_conteggio_e_prossimo_evento(fake_ex):
    fake_ex.replies = {"every event of c": R(True, out="3\n14:30\tRiunione sprint\n")}
    assert sources.calendar(fake_ex, _ctx()) == {
        "next": "Riunione sprint", "next_at": "14:30", "count_today": 3}


def test_calendar_senza_eventi(fake_ex):
    fake_ex.replies = {"every event of c": R(True, out="0\n\n")}
    assert sources.calendar(fake_ex, _ctx()) == {
        "next": None, "next_at": None, "count_today": 0}


def test_calendar_ha_cadenza_lenta_e_app_vincolata():
    src = sources.REGISTRY["calendar"]
    assert src.every == 60.0
    assert src.app == ("com.apple.ical",)


def test_calendar_timeout_e_un_fallimento(fake_ex):
    fake_ex.replies = {"every event of c": R(False, error="timeout dopo 10.0s")}
    assert sources.calendar(fake_ex, _ctx()) is None


def test_calendar_conteggio_non_numerico_fallisce(fake_ex):
    fake_ex.replies = {"every event of c": R(True, out="boh\n14:30\tX\n")}
    assert sources.calendar(fake_ex, _ctx()) is None


# --------------------------------------------------------- Claude Code

STATUS = {
    "session_id": "abc-123",
    "model": {"id": "claude-fable-5-1", "display_name": "Fable 5.1"},
    "workspace": {"current_dir": str(Path.home() / "macdeck")},
    "context_window": {"remaining_percentage": 38.4},
}


def _scrivi(dir_, nome, dati, eta_s=0):
    p = dir_ / f"{nome}.json"
    p.write_text(json.dumps(dati))
    if eta_s:
        t = time.time() - eta_s
        os.utime(p, (t, t))
    return p


def _ctx_root(root, running=()):
    return sources.ProbeContext(running=frozenset(running), now=0.0, root=root)


def test_claude_vivo_legge_modello_percentuale_cartella_e_branch(fake_ex, tmp_path):
    _scrivi(paths.claude_dir(tmp_path), "abc-123", STATUS)
    fake_ex.replies = {
        "pgrep": R(True, out="4242\n"),
        "branch --show-current": R(True, out="main\n"),
    }
    c = sources.claude(fake_ex, _ctx_root(tmp_path))
    assert c == {"alive": True, "model": "Fable 5.1", "remaining": 38.4,
                 "used": 61.6, "dir": "~/macdeck", "branch": "main",
                 "session": "abc-123", "session_used": None, "week_used": None,
                 "session_resets": None, "week_resets": None,
                 "lines_added": None, "lines_removed": None, "lines": None,
                 "duration": None, "api_duration": None}


def test_claude_senza_processo_non_e_vivo_ma_i_dati_restano(fake_ex, tmp_path):
    _scrivi(paths.claude_dir(tmp_path), "abc-123", STATUS)
    fake_ex.replies = {"pgrep": R(False, error="exit 1"),
                       "branch --show-current": R(True, out="main\n")}
    c = sources.claude(fake_ex, _ctx_root(tmp_path))
    assert c["alive"] is False
    assert c["model"] == "Fable 5.1"


def test_claude_con_file_vecchio_non_e_vivo(fake_ex, tmp_path):
    _scrivi(paths.claude_dir(tmp_path), "abc-123", STATUS, eta_s=sources.CLAUDE_STALE_S + 60)
    fake_ex.replies = {"pgrep": R(True, out="4242\n")}
    assert sources.claude(fake_ex, _ctx_root(tmp_path))["alive"] is False


def test_claude_sceglie_il_file_piu_recente(fake_ex, tmp_path):
    d = paths.claude_dir(tmp_path)
    _scrivi(d, "vecchia", {**STATUS, "session_id": "vecchia",
                           "model": {"display_name": "Vecchio"}}, eta_s=300)
    _scrivi(d, "nuova", {**STATUS, "session_id": "nuova"})
    fake_ex.replies = {"pgrep": R(True, out="1\n")}
    assert sources.claude(fake_ex, _ctx_root(tmp_path))["session"] == "nuova"


def test_claude_cancella_i_file_piu_vecchi_di_un_giorno(fake_ex, tmp_path):
    d = paths.claude_dir(tmp_path)
    stantio = _scrivi(d, "stantio", STATUS, eta_s=sources.CLAUDE_PURGE_S + 10)
    _scrivi(d, "nuova", STATUS)
    sources.claude(fake_ex, _ctx_root(tmp_path))
    assert not stantio.exists()


def test_claude_senza_file_e_il_valore_vuoto_non_un_fallimento(fake_ex, tmp_path):
    paths.claude_dir(tmp_path)
    c = sources.claude(fake_ex, _ctx_root(tmp_path))
    assert c == dict(sources.CLAUDE_EMPTY)


def test_claude_file_malformato_vale_come_assente(fake_ex, tmp_path):
    (paths.claude_dir(tmp_path) / "rotto.json").write_text("{non json")
    c = sources.claude(fake_ex, _ctx_root(tmp_path))
    assert c["alive"] is False and c["model"] is None


def test_claude_senza_branch_lascia_null(fake_ex, tmp_path):
    _scrivi(paths.claude_dir(tmp_path), "abc-123", STATUS)
    fake_ex.replies = {"pgrep": R(True, out="1\n"),
                       "branch --show-current": R(False, error="not a git repository")}
    assert sources.claude(fake_ex, _ctx_root(tmp_path))["branch"] is None


def test_claude_non_abbrevia_una_cartella_che_somiglia_alla_home(fake_ex, tmp_path):
    fake_home = str(Path.home())
    fake_cwd = fake_home + "X/repo"
    _scrivi(paths.claude_dir(tmp_path), "abc-123",
            {**STATUS, "workspace": {"current_dir": fake_cwd}})
    fake_ex.replies = {"pgrep": R(True, out="1\n"),
                       "branch --show-current": R(True, out="main\n")}
    c = sources.claude(fake_ex, _ctx_root(tmp_path))
    assert c["dir"] == fake_cwd


def test_claude_la_home_stessa_diventa_tilde(fake_ex, tmp_path):
    fake_home = str(Path.home())
    _scrivi(paths.claude_dir(tmp_path), "abc-123",
            {**STATUS, "workspace": {"current_dir": fake_home}})
    fake_ex.replies = {"pgrep": R(True, out="1\n"),
                       "branch --show-current": R(True, out="main\n")}
    c = sources.claude(fake_ex, _ctx_root(tmp_path))
    assert c["dir"] == "~"


def test_claude_non_e_vincolata_a_unapp_gui():
    assert sources.REGISTRY["claude"].app == ()
    assert sources.REGISTRY["claude"].every == 5.0


# --------------------------------------------------- claude: limiti di utilizzo

def test_claude_legge_utilizzo_sessione_settimana_e_reset(fake_ex, tmp_path):
    import datetime as dt
    reset = dt.datetime(2026, 9, 5, 19, 0).timestamp()      # locale
    dati = {**STATUS, "rate_limits": {
        "five_hour": {"used_percentage": 11, "resets_at": reset},
        "seven_day": {"used_percentage": 1, "resets_at": reset + 86400},
    }}
    _scrivi(paths.claude_dir(tmp_path), "abc-123", dati)
    fake_ex.replies = {"pgrep": R(True, out="1\n")}
    c = sources.claude(fake_ex, _ctx_root(tmp_path))
    assert c["session_used"] == 11.0
    assert c["week_used"] == 1.0
    assert c["session_resets"] == "19:00"
    assert c["week_resets"].endswith("19:00")


def test_claude_senza_rate_limits_lascia_le_chiavi_vuote(fake_ex, tmp_path):
    _scrivi(paths.claude_dir(tmp_path), "abc-123", STATUS)
    fake_ex.replies = {"pgrep": R(True, out="1\n")}
    c = sources.claude(fake_ex, _ctx_root(tmp_path))
    assert c["session_used"] is None
    assert c["week_used"] is None
    assert c["session_resets"] is None


def test_claude_rate_limits_malformati_non_rompono_la_sonda(fake_ex, tmp_path):
    dati = {**STATUS, "rate_limits": {"five_hour": {"used_percentage": "boh",
                                                    "resets_at": "ieri"}}}
    _scrivi(paths.claude_dir(tmp_path), "abc-123", dati)
    fake_ex.replies = {"pgrep": R(True, out="1\n")}
    c = sources.claude(fake_ex, _ctx_root(tmp_path))
    assert c["alive"] is True
    assert c["session_used"] is None and c["session_resets"] is None


# ------------------------------------------------ finestra in primo piano

def test_window_legge_il_titolo_della_finestra(fake_ex):
    fake_ex.replies = {"front window": R(True, out="macdeck — sources.py\n")}
    assert sources.window(fake_ex, _ctx()) == {"title": "macdeck — sources.py"}


def test_window_senza_finestre_e_vuoto_non_fallimento(fake_ex):
    fake_ex.replies = {"front window": R(False, error="Impossibile ottenere front window")}
    assert sources.window(fake_ex, _ctx()) == {"title": None}


def test_window_ha_cadenza_di_due_secondi_senza_gate():
    assert sources.REGISTRY["window"].every == 2.0
    assert sources.REGISTRY["window"].app == ()


# ------------------------------------------------------ media, campi extra

def test_media_legge_album_durata_shuffle_ripeti_volume(fake_ex):
    fake_ex.replies = {"running_apps": R(True, out=(
        "Spotify\ntrue\nAnagrafe\nMarlene Kuntz\nHo ucciso paranoia\n"
        "245000\ntrue\nfalse\n30\n"))}
    m = sources.media(fake_ex, _ctx())
    assert m["album"] == "Ho ucciso paranoia"
    assert m["duration"] == "4:05"
    assert m["shuffle"] is True and m["repeat"] is False
    assert m["volume"] == 30


def test_media_con_le_sole_quattro_righe_di_ieri_resta_valido(fake_ex):
    fake_ex.replies = {"running_apps": R(True, out="Spotify\ntrue\nAnagrafe\nMarlene Kuntz\n")}
    m = sources.media(fake_ex, _ctx())
    assert m["title"] == "Anagrafe"
    assert m["album"] is None and m["duration"] is None
    assert m["shuffle"] is False and m["volume"] is None


def test_media_empty_ha_i_campi_nuovi():
    e = sources.REGISTRY["media"].empty
    assert {"album", "duration", "shuffle", "repeat", "volume"} <= set(e)


# ------------------------------------------------------- mail, campi extra

def test_mail_legge_ultimo_messaggio_e_bozze(fake_ex):
    fake_ex.replies = {"unread count": R(True, out=(
        "12\nFwd: SI.Ter - Datawarehouse\nLorena Brunetti <l.b@example.it>\n2\n"))}
    m = sources.mail(fake_ex, _ctx())
    assert m == {"unread": 12, "latest_subject": "Fwd: SI.Ter - Datawarehouse",
                 "latest_sender": "Lorena Brunetti", "drafts": 2}


def test_mail_con_inbox_vuota(fake_ex):
    fake_ex.replies = {"unread count": R(True, out="0\n\n\n0\n")}
    m = sources.mail(fake_ex, _ctx())
    assert m["unread"] == 0 and m["latest_subject"] is None and m["latest_sender"] is None


def test_mail_mittente_senza_nome_tiene_lindirizzo(fake_ex):
    fake_ex.replies = {"unread count": R(True, out="1\nCiao\n<solo@indirizzo.it>\n0\n")}
    assert sources.mail(fake_ex, _ctx())["latest_sender"] == "solo@indirizzo.it"


# ------------------------------------------------------------- WhatsApp

def test_whatsapp_badge(fake_ex):
    fake_ex.replies = {"AXStatusLabel": R(True, out="4\n")}
    assert sources.whatsapp(fake_ex, _ctx()) == {"badge": "4"}
    assert sources.REGISTRY["whatsapp"].app == ("net.whatsapp.whatsapp",)


# --------------------------------------------------------------- Chrome

def test_chrome_legge_titolo_sito_e_schede(fake_ex):
    fake_ex.replies = {"active tab": R(True, out=(
        "MacDeck — GitHub\nhttps://www.github.com/francecesco/macDeck/pulls\n17\n"))}
    assert sources.chrome(fake_ex, _ctx()) == {
        "title": "MacDeck — GitHub", "host": "github.com", "tabs": 17}


def test_chrome_senza_finestre(fake_ex):
    fake_ex.replies = {"active tab": R(True, out="\n\n0\n")}
    c = sources.chrome(fake_ex, _ctx())
    assert c["title"] is None and c["host"] is None and c["tabs"] == 0


def test_chrome_e_vincolato_allapp():
    assert sources.REGISTRY["chrome"].app == ("com.google.chrome",)


# ---------------------------------- claude: statistiche aggiuntive (contesto/cost)

def test_claude_calcola_il_contesto_usato_dal_rimanente(fake_ex, tmp_path):
    _scrivi(paths.claude_dir(tmp_path), "abc-123", STATUS)
    fake_ex.replies = {"pgrep": R(True, out="1\n"),
                       "branch --show-current": R(True, out="main\n")}
    assert sources.claude(fake_ex, _ctx_root(tmp_path))["used"] == 61.6


def test_claude_legge_righe_e_durata_dal_blocco_cost(fake_ex, tmp_path):
    dati = {**STATUS, "cost": {"total_lines_added": 482, "total_lines_removed": 91,
                               "total_duration_ms": 5_000_000,
                               "total_api_duration_ms": 123_000}}
    _scrivi(paths.claude_dir(tmp_path), "abc-123", dati)
    fake_ex.replies = {"pgrep": R(True, out="1\n"),
                       "branch --show-current": R(True, out="main\n")}
    c = sources.claude(fake_ex, _ctx_root(tmp_path))
    assert c["lines_added"] == 482
    assert c["lines_removed"] == 91
    assert c["lines"] == "+482 −91"
    assert c["duration"] == "1h 23m"
    assert c["api_duration"] == "2m"


def test_claude_senza_cost_lascia_le_chiavi_vuote(fake_ex, tmp_path):
    _scrivi(paths.claude_dir(tmp_path), "abc-123", STATUS)
    fake_ex.replies = {"pgrep": R(True, out="1\n"),
                       "branch --show-current": R(True, out="main\n")}
    c = sources.claude(fake_ex, _ctx_root(tmp_path))
    assert c["lines_added"] is None
    assert c["duration"] is None
    assert c["api_duration"] is None


# ------------------------------------------- claude: limiti dell'account

USO = {
    "five_hour": {"utilization": 21.0, "resets_at": "2026-12-02T19:00:00.747562+00:00"},
    "seven_day": {"utilization": 32.0, "resets_at": "2026-12-06T02:00:00.747589+00:00"},
    "seven_day_opus": None,
}


def _portachiavi(scade_fra_s=3600, token="tok-segreto"):
    return R(True, out=json.dumps({"claudeAiOauth": {
        "accessToken": token, "refreshToken": "non-si-tocca",
        "expiresAt": int((time.time() + scade_fra_s) * 1000)}}))


def _rete(monkeypatch, risposta):
    chiamate = []

    def finta(url, headers, timeout=4.0):
        chiamate.append((url, dict(headers)))
        return risposta() if callable(risposta) else risposta

    monkeypatch.setattr(sources, "http_get_json", finta)
    return chiamate


def test_i_limiti_arrivano_dallaccount_anche_senza_nessuna_sessione(
        fake_ex, tmp_path, monkeypatch):
    # E' il caso dell'app desktop: nessuna statusLine, nessun transcript.
    fake_ex.replies = {"find-generic-password": _portachiavi()}
    chiamate = _rete(monkeypatch, USO)
    c = sources.claude(fake_ex, _ctx_root(tmp_path))
    assert c["session_used"] == 21.0
    assert c["week_used"] == 32.0
    assert re.fullmatch(r"\d\d:\d\d", c["session_resets"])
    assert re.fullmatch(r"(lun|mar|mer|gio|ven|sab|dom) \d\d:\d\d", c["week_resets"])
    assert c["alive"] is False and c["model"] is None
    url, headers = chiamate[0]
    assert url == "https://api.anthropic.com/api/oauth/usage"
    assert headers["Authorization"] == "Bearer tok-segreto"


def test_il_token_non_finisce_mai_in_argv(fake_ex, tmp_path, monkeypatch):
    fake_ex.replies = {"find-generic-password": _portachiavi()}
    _rete(monkeypatch, USO)
    sources.claude(fake_ex, _ctx_root(tmp_path))
    assert not any("tok-segreto" in " ".join(c) for c in fake_ex.calls)


def test_i_limiti_dellaccount_vincono_su_quelli_della_statusline(
        fake_ex, tmp_path, monkeypatch):
    dati = {**STATUS, "rate_limits": {"five_hour": {"used_percentage": 3},
                                      "seven_day": {"used_percentage": 4}}}
    _scrivi(paths.claude_dir(tmp_path), "abc-123", dati)
    fake_ex.replies = {"find-generic-password": _portachiavi(),
                       "pgrep": R(True, out="1\n")}
    _rete(monkeypatch, USO)
    c = sources.claude(fake_ex, _ctx_root(tmp_path))
    assert (c["session_used"], c["week_used"]) == (21.0, 32.0)
    assert c["model"] == "Fable 5.1"


def test_senza_risposta_restano_i_limiti_della_statusline(
        fake_ex, tmp_path, monkeypatch):
    dati = {**STATUS, "rate_limits": {"five_hour": {"used_percentage": 3},
                                      "seven_day": {"used_percentage": 4}}}
    _scrivi(paths.claude_dir(tmp_path), "abc-123", dati)
    fake_ex.replies = {"find-generic-password": _portachiavi()}
    _rete(monkeypatch, None)
    c = sources.claude(fake_ex, _ctx_root(tmp_path))
    assert (c["session_used"], c["week_used"]) == (3.0, 4.0)


def test_la_rete_si_tocca_una_volta_ogni_due_minuti(fake_ex, tmp_path, monkeypatch):
    fake_ex.replies = {"find-generic-password": _portachiavi()}
    chiamate = _rete(monkeypatch, USO)
    for _ in range(5):
        assert sources.claude(fake_ex, _ctx_root(tmp_path))["session_used"] == 21.0
    assert len(chiamate) == 1


def test_anche_un_fallimento_aspetta_due_minuti(fake_ex, tmp_path, monkeypatch):
    fake_ex.replies = {"find-generic-password": _portachiavi()}
    chiamate = _rete(monkeypatch, None)
    for _ in range(5):
        assert sources.claude(fake_ex, _ctx_root(tmp_path))["session_used"] is None
    assert len(chiamate) == 1


def test_un_token_scaduto_non_parte(fake_ex, tmp_path, monkeypatch):
    fake_ex.replies = {"find-generic-password": _portachiavi(scade_fra_s=-60)}
    chiamate = _rete(monkeypatch, USO)
    assert sources.claude(fake_ex, _ctx_root(tmp_path))["session_used"] is None
    assert chiamate == []


def test_senza_portachiavi_non_si_esce_in_rete(fake_ex, tmp_path, monkeypatch):
    fake_ex.replies = {"find-generic-password": R(False, error="not found")}
    chiamate = _rete(monkeypatch, USO)
    assert sources.claude(fake_ex, _ctx_root(tmp_path)) == dict(sources.CLAUDE_EMPTY)
    assert chiamate == []


def test_una_risposta_di_forma_ignota_vale_come_nessuna(fake_ex, tmp_path, monkeypatch):
    fake_ex.replies = {"find-generic-password": _portachiavi()}
    _rete(monkeypatch, {"qualcosaltro": 1})
    assert sources.claude(fake_ex, _ctx_root(tmp_path))["session_used"] is None


def test_lultima_risposta_buona_dura_un_quarto_dora(fake_ex, tmp_path, monkeypatch):
    fake_ex.replies = {"find-generic-password": _portachiavi()}
    risposte = [USO]
    _rete(monkeypatch, lambda: risposte.pop(0) if risposte else None)
    t0 = time.time()
    assert sources.account_usage(fake_ex, t0)["session_used"] == 21.0
    assert sources.account_usage(fake_ex, t0 + 300)["session_used"] == 21.0
    assert sources.account_usage(fake_ex, t0 + sources.USAGE_KEEP_S + 200) is None


# --------------------------------------- claude: sessioni senza statusLine

def _transcript(root, sid, *, modello="claude-opus-5-5", tokens=50_000,
                cwd=None, eta_s=0, progetto="-Users-x-prog", extra=()):
    d = paths.claude_projects_dir(root) / progetto
    d.mkdir(parents=True, exist_ok=True)
    p = d / f"{sid}.jsonl"
    righe = [
        {"type": "session-owner", "sessionId": sid},
        {"type": "user", "timestamp": "2026-12-02T10:00:00.000Z",
         "message": {"role": "user", "content": "testo privato"}},
        {"type": "assistant", "isSidechain": False,
         "timestamp": "2026-12-02T11:23:00.000Z",
         "cwd": cwd or str(Path.home() / "lavoro"), "gitBranch": "feature",
         "sessionId": sid,
         "message": {"model": modello, "usage": {
             "input_tokens": 2, "cache_read_input_tokens": tokens - 2,
             "cache_creation_input_tokens": 0, "output_tokens": 999}}},
        *extra,
    ]
    p.write_text("\n".join(json.dumps(r, separators=(",", ":")) for r in righe) + "\n")
    if eta_s:
        t = time.time() - eta_s
        os.utime(p, (t, t))
    return p


def test_una_sessione_senza_statusline_si_legge_dal_transcript(fake_ex, tmp_path):
    _transcript(tmp_path, "orca-1")
    fake_ex.replies = {"pgrep": R(True, out="1\n")}
    c = sources.claude(fake_ex, _ctx_root(tmp_path))
    assert c["alive"] is True
    assert c["model"] == "Opus 5.5"
    assert c["used"] == 25.0 and c["remaining"] == 75.0     # 50k su 200k
    assert c["dir"] == "~/lavoro" and c["branch"] == "feature"
    assert c["session"] == "orca-1"
    assert c["duration"] == "1h 23m"
    assert c["lines"] is None and c["api_duration"] is None


def test_il_transcript_ignora_subagenti_e_risposte_sintetiche(fake_ex, tmp_path):
    _transcript(tmp_path, "orca-1", extra=(
        {"type": "assistant", "isSidechain": True,
         "message": {"model": "claude-haiku-5-5", "usage": {"input_tokens": 1}}},
        {"type": "assistant", "isSidechain": False,
         "message": {"model": "<synthetic>", "usage": {"input_tokens": 0}}},
        {"type": "user", "message": {"content": '"type":"assistant" citato'}},
    ))
    assert sources.claude(fake_ex, _ctx_root(tmp_path))["model"] == "Opus 5.5"


def test_la_finestra_si_impara_dalla_statusline_e_si_ricorda(fake_ex, tmp_path):
    # Senza saperla, 50k token su un modello da un milione sembrerebbero il 25%.
    dati = {**STATUS, "model": {"id": "claude-opus-5-5", "display_name": "Opus 5.5"},
            "context_window": {"remaining_percentage": 90.0,
                               "context_window_size": 1_000_000}}
    f = _scrivi(paths.claude_dir(tmp_path), "term-1", dati, eta_s=3600)
    _transcript(tmp_path, "orca-0")          # in mostra c'e' gia' un'altra sessione
    sources.claude(fake_ex, _ctx_root(tmp_path))
    sources._windows.update(root=sources._MAI, map={})       # come dopo un riavvio
    f.unlink()                               # e la statusLine nel frattempo e' sparita
    _transcript(tmp_path, "orca-1")
    c = sources.claude(fake_ex, _ctx_root(tmp_path))
    assert c["session"] == "orca-1" and c["used"] == 5.0


def test_oltre_duecentomila_token_la_finestra_e_quella_grande(fake_ex, tmp_path):
    _transcript(tmp_path, "orca-1", tokens=300_000)
    assert sources.claude(fake_ex, _ctx_root(tmp_path))["used"] == 30.0


def test_la_statusline_fa_fede_se_e_al_passo_col_transcript(fake_ex, tmp_path):
    _scrivi(paths.claude_dir(tmp_path), "abc-123", STATUS, eta_s=20)
    _transcript(tmp_path, "abc-123")
    c = sources.claude(fake_ex, _ctx_root(tmp_path))
    assert c["model"] == "Fable 5.1" and c["used"] == 61.6


def test_una_statusline_rimasta_indietro_cede_al_transcript(fake_ex, tmp_path):
    # Sessione nata nel terminale e ripresa in Orca.
    _scrivi(paths.claude_dir(tmp_path), "abc-123", STATUS, eta_s=3600)
    _transcript(tmp_path, "abc-123")
    c = sources.claude(fake_ex, _ctx_root(tmp_path))
    assert c["model"] == "Opus 5.5" and c["used"] == 25.0


def test_vince_la_sessione_che_ha_scritto_per_ultima(fake_ex, tmp_path):
    _scrivi(paths.claude_dir(tmp_path), "abc-123", STATUS, eta_s=600)
    _transcript(tmp_path, "abc-123", eta_s=600)
    _transcript(tmp_path, "orca-1", eta_s=200)
    assert sources.claude(fake_ex, _ctx_root(tmp_path))["session"] == "orca-1"


def test_la_sessione_in_mostra_resta_finche_e_attiva(fake_ex, tmp_path):
    # Due sessioni al lavoro insieme: senza questo la pagina cambierebbe
    # faccia a ogni giro.
    _transcript(tmp_path, "orca-1", eta_s=30)
    _transcript(tmp_path, "orca-2", modello="claude-fable-5-2")
    ctx = sources.ProbeContext(running=frozenset(), now=0.0, root=tmp_path,
                               last={"session": "orca-1"})
    assert sources.claude(fake_ex, ctx)["session"] == "orca-1"
    os.utime(paths.claude_projects_dir(tmp_path) / "-Users-x-prog" / "orca-1.jsonl",
             (time.time() - 600,) * 2)
    assert sources.claude(fake_ex, ctx)["session"] == "orca-2"


def test_un_transcript_illeggibile_vale_come_assente(fake_ex, tmp_path):
    d = paths.claude_projects_dir(tmp_path) / "-p"
    d.mkdir(parents=True)
    (d / "rotto.jsonl").write_text("non e' json\n")
    assert sources.claude(fake_ex, _ctx_root(tmp_path)) == dict(sources.CLAUDE_EMPTY)


def test_nomi_dei_modelli_dal_loro_id():
    assert sources._model_name("claude-fable-5-2") == "Fable 5.2"
    assert sources._model_name("claude-sonnet-4-5-20250929") == "Sonnet 4.5"
    assert sources._model_name("claude-3-5-haiku-20241022") == "Haiku 3.5"
    assert sources._model_name(None) is None


# ------------------------------------------------------------------- NAS

NAS_CFG = {
    "host": "nas.example", "user": "deck", "key": "~/.ssh/id_nas",
    "volumes": [{"name": "Archivio", "path": "/volume2"},
                {"name": "Esterno", "label": "Backup USB"}],
    "backup": {"label": "Backup USB", "file": "BACKUP-STATUS.txt", "max_age_h": 36},
}


def _nas_cfg(root, cfg=NAS_CFG):
    import yaml
    paths.nas_file(root).write_text(yaml.safe_dump(cfg))


def _nas_out(backup=None, temps=True, fine=True):
    quando = backup or time.strftime("%Y-%m-%dT04:00:40+01:00",
                                     time.localtime(time.time() - 3600))
    righe = []
    if temps:
        righe += ["T nvme 46850", "T nvme 58850", "T drivetemp 38000",
                  "T drivetemp 41000"]
    righe += ["D 1 5951633489920 1345432899584 4605687967744",
              "D 2 490897858560 211510931456 254375456768",
              f"B {quando}  OK  processed 81287 files, 203.997 GiB in 0:29"]
    if fine:
        righe.append("FINE")
    return "\n".join(righe) + "\n"


def test_nas_senza_configurazione_non_apre_connessioni(fake_ex, tmp_path):
    assert sources.nas(fake_ex, _ctx_root(tmp_path)) == sources.NAS_EMPTY
    assert fake_ex.calls == []


def test_nas_legge_temperature_spazio_e_backup(fake_ex, tmp_path):
    _nas_cfg(tmp_path)
    fake_ex.replies = {"deck@nas.example": R(True, out=_nas_out())}
    n = sources.nas(fake_ex, _ctx_root(tmp_path))
    assert n["online"] is True
    assert n["hdd_temps"] == "38° 41°" and n["hdd_max"] == 41
    assert n["ssd_temps"] == "47° 59°" and n["ssd_max"] == 59
    assert n["hot"] is False
    assert n["vol1_name"] == "Archivio" and n["vol1_free"] == "4.2T"
    assert n["vol1_used"] == 22.6 and n["vol1_low"] is False
    assert n["vol2_name"] == "Esterno" and n["vol2_free"] == "237G"
    assert n["vol3_name"] is None and n["vol3_used"] is None
    assert n["backup_ok"] is True and n["backup_status"] == "OK"
    assert n["backup_stale"] is False
    assert re.fullmatch(r"(oggi|ieri) \d\d:\d\d", n["backup_at"])


def test_nas_una_sola_connessione_con_la_chiave_e_senza_domande(fake_ex, tmp_path):
    _nas_cfg(tmp_path)
    fake_ex.replies = {"deck@nas.example": R(True, out=_nas_out())}
    sources.nas(fake_ex, _ctx_root(tmp_path))
    assert len(fake_ex.calls) == 1
    argv = fake_ex.calls[0]
    assert argv[0] == "/usr/bin/ssh" and "BatchMode=yes" in argv
    assert str(Path("~/.ssh/id_nas").expanduser()) in argv
    # l'etichetta ha uno spazio: deve arrivare alla shell remota intera
    assert "LABEL='Backup USB'" in argv[-1]


def test_nas_senza_drivetemp_i_dischi_restano_vuoti_ma_il_resto_ce(fake_ex, tmp_path):
    _nas_cfg(tmp_path)
    senza = _nas_out().replace("T drivetemp 38000\n", "").replace("T drivetemp 41000\n", "")
    fake_ex.replies = {"deck@nas.example": R(True, out=senza)}
    n = sources.nas(fake_ex, _ctx_root(tmp_path))
    assert n["hdd_temps"] is None and n["ssd_temps"] == "47° 59°"
    assert n["vol1_free"] == "4.2T"


def test_nas_disco_caldo_e_volume_quasi_pieno(fake_ex, tmp_path):
    _nas_cfg(tmp_path)
    out = _nas_out().replace("T drivetemp 41000", "T drivetemp 52000").replace(
        "D 2 490897858560 211510931456 254375456768", "D 2 1000 950 50")
    fake_ex.replies = {"deck@nas.example": R(True, out=out)}
    n = sources.nas(fake_ex, _ctx_root(tmp_path))
    assert n["hot"] is True and n["vol2_low"] is True and n["vol1_low"] is False


def test_nas_backup_vecchio_o_fallito_e_da_guardare(fake_ex, tmp_path):
    _nas_cfg(tmp_path)
    vecchio = time.strftime("%Y-%m-%dT04:00:00+01:00",
                            time.localtime(time.time() - 5 * 86400))
    fake_ex.replies = {"deck@nas.example": R(True, out=_nas_out(backup=vecchio))}
    n = sources.nas(fake_ex, _ctx_root(tmp_path))
    assert n["backup_stale"] is True and n["backup_ok"] is True
    assert n["backup_age"] in ("4g", "5g")
    assert re.fullmatch(r"\d{1,2} [a-z]{3} \d\d:\d\d", n["backup_at"])

    fake_ex.replies = {"deck@nas.example": R(True, out=_nas_out().replace("  OK  ", "  FAILED  "))}
    n = sources.nas(fake_ex, _ctx_root(tmp_path))
    assert n["backup_ok"] is False and n["backup_stale"] is True


def test_nas_irraggiungibile_o_risposta_mozza_e_un_fallimento(fake_ex, tmp_path):
    # None, non il vuoto: StateProbe tiene l'ultimo valore per tre giri.
    _nas_cfg(tmp_path)
    fake_ex.replies = {"deck@nas.example": R(False, error="timeout")}
    assert sources.nas(fake_ex, _ctx_root(tmp_path)) is None
    fake_ex.replies = {"deck@nas.example": R(True, out=_nas_out(fine=False))}
    assert sources.nas(fake_ex, _ctx_root(tmp_path)) is None


def test_nas_dimensioni_in_forma_breve():
    assert sources._size(4605687967744) == "4.2T"
    assert sources._size(219079987200) == "204G"
    assert sources._size(512) == "512B"
