"""An email's own words end where the quoted email begins, whatever language the mail program writes its heading in; an ordinary block of
"Label: value" lines, a journey or an invitation is no such heading. Made-up data."""
from __future__ import annotations

import pytest

from pstviewer.textutil import quoted_day, split_quoted

OWN = "We take the second offer.\nThanks"
OLD = "The first offer is 4,200 a month."

HEADS = [
    "Am Mo., 6. Mai 2024 um 09:00 Uhr schrieb Rhea Castellan <rhea@northwind.test>:",
    "Rhea Castellan <rhea@northwind.test> schrieb am Mo., 6. Mai 2024, 09:00:",
    "Am 06.05.2024 um 09:00 schrieb Rhea Castellan:",
    "Le lun. 6 mai 2024 à 09:00, Rhea Castellan <rhea@northwind.test> a écrit :",
    "Le lun. 6 mai 2024 à 09:00, Rhea Castellan\n<rhea@northwind.test> a écrit :",
    "El lun, 6 may 2024 a las 9:00, Rhea Castellan (<rhea@northwind.test>) escribió:",
    "Il giorno lun 6 mag 2024 alle ore 09:00 Rhea Castellan <rhea@northwind.test> ha scritto:",
    "Op ma 6 mei 2024 om 09:00 schreef Rhea Castellan <rhea@northwind.test>:",
    "Em seg., 6 de mai. de 2024 às 09:00, Rhea Castellan <rhea@northwind.test> escreveu:",
    "pon., 6 maj 2024 o 09:00 Rhea Castellan <rhea@northwind.test> napisał(a):",
    "Den mån 6 maj 2024 kl 09:00 skrev Rhea Castellan <rhea@northwind.test>:",
    "пн, 6 мая 2024 г. в 09:00, Rhea Castellan <rhea@northwind.test>:",
    "Von: Rhea Castellan <rhea@northwind.test>\nGesendet: Montag, 6. Mai 2024 09:00\nAn: Ravi Kumar\nBetreff: Angebot",
    "Von: Rhea Castellan\nGesendet: Montag, 6. Mai 2024 09:00\nAn: Ravi Kumar\nCc: Omar Haddad\nBetreff: Angebot",
    "*Von:* Rhea Castellan <rhea@northwind.test>\n*Gesendet:* Montag, 6. Mai 2024 09:00\n*An:* Ravi Kumar\n*Betreff:* Angebot",
    "De : Rhea Castellan <rhea@northwind.test>\nEnvoyé : lundi 6 mai 2024 09:00\nÀ : Ravi Kumar\nObjet : Offre",
    "De: Rhea Castellan <rhea@northwind.test>\nEnviado el: lunes, 6 de mayo de 2024 9:00\nPara: Ravi Kumar\nAsunto: Oferta",
    "Da: Rhea Castellan <rhea@northwind.test>\nInviato: lunedì 6 maggio 2024 09:00\nA: Ravi Kumar\nOggetto: Offerta",
    "Van: Rhea Castellan <rhea@northwind.test>\nVerzonden: maandag 6 mei 2024 09:00\nAan: Ravi Kumar\nOnderwerp: Aanbod",
    "-----Ursprüngliche Nachricht-----\nVon: Rhea Castellan <rhea@northwind.test>\nGesendet: Montag, 6. Mai 2024 09:00\nAn: Ravi Kumar\nBetreff: Angebot",
    "-------- Weitergeleitete Nachricht --------\nBetreff: Angebot\nDatum: Mon, 6 Mai 2024 09:00:00 +0200\nVon: Rhea Castellan <rhea@northwind.test>\n"
    "An: Ravi Kumar",
    "________________________________\nОт: Rhea Castellan <rhea@northwind.test>\nОтправлено: 6 мая 2024 г. 09:00\nКому: Ravi Kumar\nТема: Offer",
]


@pytest.mark.parametrize("head", HEADS)
def test_the_quoted_email_is_told_from_the_senders_own_words(head):
    own, quoted = split_quoted(f"{OWN}\n\n{head}\n\n{OLD}")
    assert own == OWN
    assert quoted == f"{head}\n\n{OLD}"


@pytest.mark.parametrize("head", HEADS)
def test_the_day_of_the_quoted_email_is_read_from_such_a_heading(head):
    quoted = f"{head}\n\n{OLD}"
    assert quoted_day(quoted, quoted.index("4,200")) == "2024-05-06"


def test_the_nearest_heading_above_says_the_day():
    quoted = f"{HEADS[0]}\n\nYes.\n\n{HEADS[13].replace('6. Mai', '2. Mai')}\n\n{OLD}"
    assert quoted_day(quoted, quoted.index("Yes")) == "2024-05-06" and quoted_day(quoted, quoted.index("4,200")) == "2024-05-02"
    assert quoted_day("On Tue, Oct 28, 2025 at 9:00 AM Rhea wrote:\n> yes", 45) == "2025-10-28"
    assert quoted_day("Sent: 03/04/2025\n\nyes", 20) == ""


@pytest.mark.parametrize("text", [
    "Full name: Ravi Kumar\nEmail: ravi@contoso.test\nPhone: (214) 555-0142\nDate of birth: 6 May 1990 09:00\nCity: Austin\n\nPlease call him.",
    "Von: Berlin\nAn: Hamburg\nDatum: 6. Mai 2024 09:00\n\nBitte bestätigen.",
    "Contact: Rhea Castellan <rhea@northwind.test>\nWhen: Monday, 6 May 2024 09:00\nWhere: Room 4\nTopic: Kiosk\n\nSee you there.",
    "Das Treffen ist am 6. Mai 2024 um 09:00 Uhr. Tagesordnung:\n- Kiosk\n- Lager",
    "Rhea hat am 6. Mai 2024 um 09:00 Uhr geschrieben, dass der Kiosk frei ist. Offen sind:\n- der Preis",
    "The meeting is on 6 May 2024 at 09:00, and these come:\nRavi Kumar\nLena Moreau",
    "De: 10 a 12\nA: 14\n\nGracias",
    "----- Agenda -----\nKiosk: 09:00\nLager: 10:00\nPreis: 11:00\nEnde",
    "Le contrat a été écrit le 6 mai 2024. Il dit :\n- le prix\n- la date",
])
def test_ordinary_text_is_not_cut(text):
    assert split_quoted(text) == (text.rstrip(), "")
