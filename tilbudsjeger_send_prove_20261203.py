"""Bygg og send den manuelt godkjente prøven fra lagrede uke 49-data."""

import argparse
import hashlib
import json
import os
import smtplib
import ssl
import tempfile
from contextlib import closing
from email import policy
from email.headerregistry import Address
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from pathlib import Path

from tilbudsjeger_database_import_v2 import import_fixture
from tilbudsjeger_database_v1 import connect
from tilbudsjeger_dublettkontroll_v1 import apply_review
from tilbudsjeger_email_kort_v1 import render_compact
from tilbudsjeger_email_preview_v1 import build_preview


SUBJECT = "TEST – Tilbudsjeger uke 49"
OFFER_COUNT = 341


def build(path):
    root = Path(__file__).resolve().parent
    fixture_bytes = (root / "candidate_fixture_20261202.json").read_bytes()
    review = json.loads((root / "dublettkontroll_20261203.json").read_text(encoding="utf-8"))
    if hashlib.sha256(fixture_bytes).hexdigest() != review["fixture_sha256"]:
        raise ValueError("Kontrollert kandidatgrunnlag mangler.")
    fixture = json.loads(fixture_bytes)
    scopes = {record["catalog"]: review["scope"] for record in fixture["catalogs"]}
    with tempfile.TemporaryDirectory() as temporary:
        with closing(connect(Path(temporary) / "preview.sqlite3")) as db:
            import_fixture(db, fixture, scopes)
            result = apply_review(build_preview(fixture, db, scopes), review)
    if result["stats"]["total"] != OFFER_COUNT:
        raise ValueError("Antallet oppføringer i prøven er endret.")
    with path.open("x", encoding="utf-8") as output:
        output.write(render_compact(result))
    print(f"UTKAST_OK {OFFER_COUNT}", flush=True)


def _mailbox(value):
    if not value or "\r" in value or "\n" in value:
        raise ValueError("Én e-postadresse må være konfigurert.")
    address = Address(addr_spec=value.strip())
    if not address.username or not address.domain:
        raise ValueError("Én e-postadresse må være konfigurert.")
    return address


def build_message(html_content, sender, recipient):
    message = EmailMessage(policy=policy.SMTP)
    message["Subject"] = SUBJECT
    message["From"] = sender
    message["To"] = recipient
    message["Date"] = formatdate(usegmt=True)
    message["Message-ID"] = make_msgid(domain=sender.domain)
    message.set_content(
        "Dette er en prøve fra Tilbudsjeger med 341 oppføringer fra lagrede kundeaviser. "
        "Åpne HTML-visningen for å se tilbudene."
    )
    message.add_alternative(html_content, subtype="html", cte="quoted-printable")
    return message


def send(path):
    stage = "konfigurasjon"
    try:
        sender = _mailbox(os.environ.get("SMTP_USER"))
        recipient = _mailbox(os.environ.get("EMAIL_TO"))
        password = os.environ.get("SMTP_PASSWORD")
        if not password:
            raise ValueError("SMTP-passordet mangler.")
        html_content = path.read_text(encoding="utf-8")
        if html_content.count('<p class="offer">') != OFFER_COUNT:
            raise ValueError("Utkastet har feil antall oppføringer.")
        message = build_message(html_content, sender, recipient)
        stage = "tilkobling"
        with closing(smtplib.SMTP("smtp.gmail.com", 587, timeout=30)) as smtp:
            smtp.starttls(context=ssl.create_default_context())
            stage = "innlogging"
            smtp.login(sender.addr_spec, password)
            stage = "overlevering"
            refused = smtp.sendmail(sender.addr_spec, [recipient.addr_spec], message.as_bytes())
            if refused:
                raise smtplib.SMTPException("Mottakeren ble avvist.")
            print("PROVE_AKSEPTERT 1 mottaker", flush=True)
    except Exception as error:
        code = getattr(error, "smtp_code", None)
        detail = f" SMTP-kode {code}." if type(code) is int and 100 <= code <= 599 else ""
        raise SystemExit(f"Prøveutsending stoppet ved {stage}.{detail}") from None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("build", "send"))
    parser.add_argument("html", type=Path)
    args = parser.parse_args()
    actions = {"build": build, "send": send}
    actions[args.action](args.html)


if __name__ == "__main__":
    main()
