"""Extra planted cases for the review tests (tests/test_ask_review_cases.py), on top of the small synthetic
mailbox: a QA engineer whose only Java is on her resume, a placement that names the candidate by first name,
two candidates confirmed in one email ("Name - rate" lines), and a Kotlin requirement."""
from __future__ import annotations

import synth
from synth import (BLUEPEAK, CH, FI, LARKSPUR, NB, OWNER, QUILLON, Att, Cand, D, _owner_sig, _resume_att,
                   resume_docx)


def plant(b) -> None:
    _resume_only_java(b)
    _two_in_one_email(b)
    _first_name_start(b)
    _kotlin_requirement(b)


def _resume_only_java(b) -> None:
    vc = LARKSPUR.contact
    zq = Cand("Zelda Quorvane", "zelda.quorvane@freemail.test", "(732) 555-0177",
              skills=("Selenium", "Java", "TestNG", "Cucumber", "Jenkins"), title="QA Automation Engineer")
    att = Att("Zelda_Quorvane_Resume.docx", resume_docx(zq))
    sub = b.mail(at=D("2024-01-10 10:00"), frm=OWNER, to=[vc], subject="Submission - Zelda Quorvane - QA Automation",
                 body=(f"Hi,\n\nPlease find attached resume of Zelda Quorvane for the QA Automation Engineer role at "
                       f"{CH}. Rate: $55/hr C2C.\nEmail: {zq.email} | Phone: {zq.phone}\n\n{_owner_sig()}"),
                 atts=[att], case="XA")
    b.record("XA", sub, zq.name, "resume of Zelda Quorvane",
             [{"field": "candidate_name", "value": zq.name},
              {"field": "event", "value": "submitted", "at": "Please find attached resume"},
              {"field": "technology", "value": "QA Automation"},
              {"field": "end_client", "value": CH}, {"field": "rate", "value": "$55/hr"}])
    st = b.mail(at=D("2024-03-05 09:00"), frm=vc, to=[OWNER], subject="Start confirmation - Zelda Quorvane",
                body=(f"Hi Dana,\n\nZelda Quorvane has joined {CH} on 03/04/2024. Billing through Larkspur Tech at "
                      f"$55/hr C2C.\n\n{vc.sig()}"), case="XA")
    b.record("XA", st, zq.name, "Zelda Quorvane has joined",
             [{"field": "candidate_name", "value": zq.name},
              {"field": "event", "value": "start", "at": "has joined"},
              {"field": "event_date", "value": "03/04/2024"}, {"field": "end_client", "value": CH},
              {"field": "vendor", "value": "Larkspur Tech"}, {"field": "rate", "value": "$55/hr"}])


def _two_in_one_email(b) -> None:
    tq = Cand("Tobiah Quenneville", "tobiah.q@freemail.test", "(732) 555-0178")
    ro = Cand("Rosalind Okonkwo-Vance", "rosalind.ov@freemail.test", "(732) 555-0179")
    for c in (tq, ro):
        b.mail(at=D("2024-02-01 10:00"), frm=OWNER, to=[QUILLON.contact], subject=f"Submission - {c.name} - Java",
               body=(f"Hi,\n\nPlease find attached resume of {c.name} for the Java Developer role at {FI}. "
                     f"Email: {c.email} | Phone: {c.phone}\n\n{_owner_sig()}"),
               atts=[_resume_att(b, c)], case="XC")
    mc = b.mail(at=D("2024-04-02 09:00"), frm=QUILLON.contact, to=[OWNER], subject="Starts confirmed",
                body=(f"Hi Dana,\n\nBoth have joined {FI} on 04/01/2024:\n"
                      f"Tobiah Quenneville - $70/hr, Rosalind Okonkwo-Vance - $74/hr\n\n{QUILLON.contact.sig()}"),
                case="XC")
    for c, rate in ((tq, "$70/hr"), (ro, "$74/hr")):
        b.record("XC", mc, c.name, "Both have joined",
                 [{"field": "candidate_name", "value": c.name},
                  {"field": "event", "value": "start", "at": "have joined"},
                  {"field": "event_date", "value": "04/01/2024"}, {"field": "end_client", "value": FI},
                  {"field": "rate", "value": rate}], multi="XC")


def _first_name_start(b) -> None:
    wa = Cand("Wendy Ashcombe", "wendy.ashcombe@freemail.test", "(732) 555-0181")
    vc = BLUEPEAK.contact
    subject = "Submission - Wendy Ashcombe - Java"
    sub = b.mail(at=D("2024-02-05 10:00"), frm=OWNER, to=[vc], subject=subject,
                 body=(f"Hi,\n\nPlease find attached resume of Wendy Ashcombe for the Java Developer role at {NB}. "
                       f"Rate: $66/hr C2C.\nEmail: {wa.email} | Phone: {wa.phone}\n\n{_owner_sig()}"),
                 atts=[_resume_att(b, wa)], case="XF")
    b.record("XF", sub, wa.name, "resume of Wendy Ashcombe",
             [{"field": "candidate_name", "value": wa.name},
              {"field": "event", "value": "submitted", "at": "Please find attached resume"},
              {"field": "technology", "value": "Java"}, {"field": "end_client", "value": NB},
              {"field": "rate", "value": "$66/hr"}, {"field": "candidate_email", "value": wa.email}])
    st = b.mail(at=D("2024-03-19 09:00"), frm=vc, to=[OWNER], subject="RE: " + subject, reply_to=sub,
                body=(f"Hi Dana,\n\nGood news: Wendy has joined {NB} on 03/18/2024. Billing through Bluepeak Systems "
                      f"at $66/hr C2C.\n\n{vc.sig()}"), case="XF")
    b.record("XF", st, "Wendy", "Wendy has joined",
             [{"field": "candidate_name", "value": "Wendy"},
              {"field": "event", "value": "start", "at": "has joined"},
              {"field": "event_date", "value": "03/18/2024"}, {"field": "end_client", "value": NB},
              {"field": "vendor", "value": "Bluepeak Systems"}, {"field": "rate", "value": "$66/hr"}])


def _kotlin_requirement(b) -> None:
    vc = QUILLON.contact
    r1 = b.mail(at=D("2024-05-06 10:00"), frm=vc, to=[OWNER], subject="Requirement - Kotlin Developer - Northwind Bank",
                body=("Hi Dana,\n\nRequirement: Senior Kotlin Developer for Northwind Bank. Job ID: KT-4410. "
                      "Location: Charlotte, NC (hybrid). Rate: $80/hr C2C. Need 8+ years.\n\n" + vc.sig()), case="XB")
    b.record("XB", r1, "Senior Kotlin Developer", "Requirement: Senior Kotlin Developer",
             [{"field": "job_title", "value": "Senior Kotlin Developer"}, {"field": "job_id", "value": "KT-4410"},
              {"field": "technology", "value": "Kotlin"}, {"field": "end_client", "value": NB},
              {"field": "location", "value": "Charlotte, NC"}, {"field": "rate", "value": "$80/hr"},
              {"field": "rate_terms", "value": "C2C"},
              {"field": "event", "value": "requirement", "at": "Requirement"}])


def build(dest):
    """The small synthetic mailbox plus these cases, built at `dest` (not indexed)."""
    original = synth._planted

    def planted(b) -> None:
        original(b)
        plant(b)

    synth._planted = planted
    try:
        return synth.build(dest, size="small")
    finally:
        synth._planted = original
