#!/usr/bin/env python3
"""Synchronise les « Cas pédagogiques » postés par Hippolyte dans le groupe WhatsApp « Cas CCH ».

Lecture SEULE de la base WhatsApp locale (macOS). Pour chaque cas :
  - énoncé (message « 🩻 Cas pédagogique n°XXX »),
  - vidéos IRM (ré-encodées sans métadonnées ni audio dans ../media/),
  - réponses des internes (participation),
  - corrections / relances d'Hippolyte.

Sorties : ../data/cas.json et ../data/embedded_data.js (window.CAS_DATA, hors-ligne/file://).

Usage : python3 cas-pedagogiques/scripts/sync_whatsapp.py
"""
import json
import re
import shutil
import sqlite3
import subprocess
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WA = Path.home() / "Library/Group Containers/group.net.whatsapp.WhatsApp.shared"
GROUP_NAME = "Cas CCH"
AUTHOR_LID = "5231488315621@lid"  # Hippolyte Monnier
APPLE_EPOCH = 978307200
CASE_RE = re.compile(r"Cas p[ée]dagogique(?:\s*n°\s*(\d+))?\s*[–-]\s*(.+)", re.I)
# Ne jamais publier un message contenant un identifiant patient (IPP / NIP).
IPP_RE = re.compile(r"\b8\d{8,9}\b|\bIPP\b", re.I)
# Ligne « NOM Prénom » seule (identité patient collée dans l'énoncé) : supprimée.
PATIENT_LINE_RE = re.compile(r"^\s*[A-ZÀ-Ý][A-ZÀ-Ý'’-]{1,}(?:\s+[A-ZÀ-Ý][A-ZÀ-Ý'’-]{1,})*\s+[A-ZÀ-Ý][a-zà-ÿ'’-]+(?:[\s-][A-ZÀ-Ý][a-zà-ÿ'’-]+)?\s*$")
BULLET_RE = re.compile(r"^\s*[•·*\-]\s+")

# Prénoms affichés (pas de nom de famille sur une page publique).
NAMES = {
    "5231488315621@lid": "Hippolyte",
    "39861759271007@lid": "Oussama",
    "36159413612760@lid": "Marwane",
    "268714763120643@lid": "Nathanaël",
    "6807674175641@lid": "Gabriel",
    "240230456131751@lid": "Noé",
    "87948179562511@lid": "Milan",
    "267327421563035@lid": "Yazid",
    "134935121756252@lid": "Fadila",
    "120048714809420@lid": "Macil",
    "83575802212470@lid": "Marie-Pauline",
    "257062432944133@lid": "Amandine",
    "68706759622822@lid": "Stefano",
    "18640258736268@lid": "Sisi",
}
ROLES = {"Hippolyte": "chef", "Yazid": "chef", "Macil": "chef", "Stefano": "chef",
         "Fadila": "chef", "Amandine": "chef", "Marie-Pauline": "chef", "Sisi": "chef"}

# Messages de « vanne » non pédagogiques, exclus de l'archive (Z_PK WhatsApp).
EXCLUDE = {12843, 12844, 12845} | set(range(13641, 13653)) | set(range(14058, 14103))
# Réponses postées après un nouvel énoncé mais qui concernent un cas précédent (Z_PK -> n° du cas).
FORCE_CASE = {13419: 8, 13420: 8, 13421: 8, 13422: 8}
# Une vidéo d'Hippolyte postée jusqu'à 3 min AVANT un énoncé appartient à ce nouvel énoncé.
VIDEO_LEAD_S = 180
# Messages d'interne explicitement marqués comme reformulation (pas une réponse originale).
REFORMULATION = {12842}
# Messages d'Hippolyte qui relancent sans être une question (« Décris pour les autres »).
RELANCE = {12826}


def name_of(jid, contacts):
    if jid in NAMES:
        return NAMES[jid]
    full = contacts.get(jid) or "Participant"
    return full.split()[0]


def clean(text, contacts):
    def sub(m):
        return "@" + name_of(m.group(1) + "@lid", contacts)
    return re.sub(r"@(\d{8,})", sub, text or "").strip()


def encode_video(src: Path, dst: Path):
    if dst.exists():
        return
    dst.parent.mkdir(parents=True, exist_ok=True)
    cmd = ["ffmpeg", "-loglevel", "error", "-y", "-i", str(src), "-map_metadata", "-1", "-an",
           "-c:v", "libx264", "-crf", "27", "-preset", "slow", "-pix_fmt", "yuv420p",
           "-movflags", "+faststart", str(dst)]
    try:
        subprocess.run(cmd, check=True)
    except Exception:
        shutil.copyfile(src, dst)


def main():
    db = sqlite3.connect(f"file:{WA/'ChatStorage.sqlite'}?mode=ro", uri=True)
    cdb = sqlite3.connect(f"file:{WA/'ContactsV2.sqlite'}?mode=ro", uri=True)
    contacts = dict(cdb.execute("select ZLID, ZFULLNAME from ZWAADDRESSBOOKCONTACT where ZLID is not null"))
    chat = db.execute("select Z_PK from ZWACHATSESSION where ZPARTNERNAME=? order by ZLASTMESSAGEDATE desc",
                      (GROUP_NAME,)).fetchone()
    if not chat:
        raise SystemExit(f"Groupe « {GROUP_NAME} » introuvable")
    rows = db.execute(
        """select m.Z_PK, m.ZMESSAGEDATE, g.ZMEMBERJID, m.ZISFROMME, m.ZMESSAGETYPE, m.ZTEXT, mi.ZMEDIALOCALPATH
           from ZWAMESSAGE m left join ZWAGROUPMEMBER g on m.ZGROUPMEMBER=g.Z_PK
           left join ZWAMEDIAITEM mi on mi.ZMESSAGE=m.Z_PK
           where m.ZCHATSESSION=? order by m.ZMESSAGEDATE""", (chat[0],)).fetchall()

    cases, cur = [], None
    for pk, ts, jid, fromme, mtype, text, media in rows:
        jid = "ME" if fromme else jid
        text = text or ""
        m = CASE_RE.search(text) if jid == AUTHOR_LID else None
        if m:
            num = int(m.group(1)) if m.group(1) else (cases[-1]["num"] + 1 if cases else 1)
            title = m.group(2).splitlines()[0].strip()
            body = text.split("\n", 1)[1] if "\n" in text else ""
            body = body.replace("Correction à venir !", "").strip()
            lines = [l for l in body.splitlines() if not PATIENT_LINE_RE.match(l) and not IPP_RE.search(l)]
            questions = [BULLET_RE.sub("", l).strip() for l in lines if BULLET_RE.match(l)]
            context = "\n".join(l for l in lines if l.strip() and not BULLET_RE.match(l)
                                and not l.strip().startswith("❓")).strip()
            date = datetime.fromtimestamp(ts + APPLE_EPOCH, tz=timezone.utc).astimezone()
            new = {"id": f"cas-{num:03d}", "num": num, "numbered": bool(m.group(1)), "title": title,
                   "date": date.strftime("%Y-%m-%d"), "time": date.strftime("%H:%M"), "context": context,
                   "questions": questions, "videos": [], "thread": []}
            # Vidéo postée juste avant l'énoncé : la rattacher au nouveau cas.
            if cur is not None:
                for v in [v for v in cur.get("_v", []) if ts - v[0] <= VIDEO_LEAD_S]:
                    cur["_v"].remove(v); cur["videos"].remove(v[1])
                    dst_name = f"{new['id']}-{len(new['videos']) + 1}.mp4"
                    src_file = ROOT / v[1]
                    if src_file.exists():
                        src_file.rename(ROOT / "media" / dst_name)
                    new["videos"].append(f"media/{dst_name}")
            cur = new
            cases.append(cur)
            continue
        if cur is None or pk in EXCLUDE:
            continue
        if mtype == 2 and media and jid == AUTHOR_LID:
            src = WA / "Message" / media
            dst_name = f"{cur['id']}-{len(cur['videos']) + 1}.mp4"
            if src.exists():
                encode_video(src, ROOT / "media" / dst_name)
                cur["videos"].append(f"media/{dst_name}")
                cur.setdefault("_v", []).append((ts, f"media/{dst_name}"))
            continue
        if mtype != 0 or not text.strip() or IPP_RE.search(text):
            continue
        target = next((c for c in cases if c["num"] == FORCE_CASE[pk]), cur) if pk in FORCE_CASE else cur
        who = "Thomas" if jid == "ME" else name_of(jid, contacts)
        is_author = jid == AUTHOR_LID
        kind = ("relance" if text.strip().endswith("?") or pk in RELANCE else "correction") if is_author else (
            "reformulation" if pk in REFORMULATION else "reponse")
        t = datetime.fromtimestamp(ts + APPLE_EPOCH, tz=timezone.utc).astimezone().strftime("%H:%M")
        target["thread"].append({"who": who, "role": ROLES.get(who, "interne"), "kind": kind, "time": t,
                              "text": clean(text, contacts)})

    for c in cases:
        c.pop("_v", None)
        c["participants"] = sorted({t["who"] for t in c["thread"] if t["kind"] in ("reponse", "reformulation")})
        c["corrected"] = any(t["kind"] == "correction" for t in c["thread"])

    out = {"group": GROUP_NAME, "author": "Hippolyte", "updated": datetime.now().strftime("%Y-%m-%d %H:%M"),
           "cases": cases}
    (ROOT / "data").mkdir(exist_ok=True)
    js = json.dumps(out, ensure_ascii=False, indent=1)
    (ROOT / "data/cas.json").write_text(js + "\n", encoding="utf-8")
    (ROOT / "data/embedded_data.js").write_text(f"window.CAS_DATA = {js};\n", encoding="utf-8")
    print(f"{len(cases)} cas · {sum(len(c['thread']) for c in cases)} messages · "
          f"{sum(len(c['videos']) for c in cases)} vidéos")


if __name__ == "__main__":
    main()
