"""Two more made-up mailboxes for the evaluation of Ask: here the question and the mailbox use different words.

WORLDS_A = {name: function}, used like WORLDS in worlds.py. "bench" is a small IT consulting office, "stagecraft" a
firm that builds stands and stages. The same matter (somebody got work, somebody ordered) is said by many people and
never with one fixed word; what was promised, changed or called off often stands in a new thread that shares only a
code, a date or a place. Everybody and everything is invented; every build gives the same mailbox."""
from __future__ import annotations

from worlds import Box, book, csv_file, d, fill, pdf, word


def post(name: str) -> tuple[str, str]:
    """A private person's address."""
    return name, ".".join(name.lower().split()) + "@postbag.example"


# ================================================================================================ 1. an IT consulting office
ORLA = ("Orla Vintcent", "orla@quillmere.test")
BARNABY = ("Barnaby Teasdale", "barnaby@quillmere.test")
GHISLAINE = ("Ghislaine Popple", "ghislaine@quillmere.test")
LUDO = ("Ludo Fennimore", "ludo@quillmere.test")
CONSTANCE = ("Constance Rudd", "constance.rudd@harrowmere.test")
NILS = ("Nils Haverkamp", "n.haverkamp@osterbywater.test")
DELPHINE = ("Delphine Roake", "d.roake@pelicanfreight.test")
GIDEON = ("Gideon Sprott", "gideon@lumleycu.test")
ODALYS = ("Odalys Brandreth", "odalys.brandreth@tamarindfoods.test")
MAGNUS = ("Magnus Thirlby", "m.thirlby@corvane.test")
PETRONELLA = ("Petronella Goss", "p.goss@vantryretail.test")
LUCAN = ("Lucan Ebbs", "lucan.ebbs@vantreyrail.test")
HESTER = ("Hester Quayle", "hester.quayle@drummondoptics.test")
WROTH = ("Dr. Amias Wroth", "a.wroth@stbrides.test")
ROSALBA = ("Rosalba Finch", "rosalba@blackthorntalent.test")
FAIRLOP = ("Edda Fairlop", "edda@fairlopbrokers.test")
PERRIN, PERRAN, COSMO, INGRAM = map(post, ("Perrin Oakhollow", "Perran Oakley", "Cosmo Wetherell", "Ingram Sallow"))
ZENNOR, FENELLA, HALLORAN, JUNIPER = map(post, ("Zennor Talbuck", "Fenella Ashdown", "Halloran Quibell", "Juniper Haskett"))
ISOLDE, EMRYS, CASPIAN, BILLIE = map(post, ("Isolde Marchbanks", "Emrys Golding", "Caspian Dreever", "Billie Strake"))
THADDEUS, MERLETTA, RAFFERTY, OTTOLINE, SIDONY = map(post, ("Thaddeus Orme", "Merletta Lisle", "Rafferty Coyle", "Ottoline Pryce", "Sidony Vale"))

# number, month, hours, price, day the copy was sent
OSTERBY_BILLS = [("2025-023", "March 2025", 88, 94.0, "2025-04-02 09:15"), ("2025-034", "April 2025", 168, 94.0, "2025-05-05 09:20"), ("2025-044", "May 2025", 160, 94.0, "2025-06-03 09:05"),
                 ("2025-044K", "May 2025", 152, 94.0, "2025-06-05 14:30"), ("2025-052", "June 2025", 144, 94.0, "2025-07-02 09:10")]
ISOLDE_WEEKS = [("Week one", "week1.csv", "2025-04-14 08:05", [8, 8, 8, 8, 6]), ("Week two", "week2.csv", "2025-04-22 08:10", [8, 8, 8, 8, 8]), ("Week three", "week3.csv", "2025-04-28 08:02", [0, 8, 8, 8, 7]), ("Week four", "week4.csv", "2025-05-05 08:12", [8, 8, 8, 0, 0])]
PLACES = [("QM-301", "HM-1"), ("QM-304", "OW-7"), ("QM-306", "PF-3"), ("QM-308", "LC-1"), ("QM-309", "TF-2"), ("QM-310", "CE-12"), ("QM-311", "DO-4"), ("QM-312", "VY-6"), ("QM-314", "SB-1"), ("QM-315", "VR-2"), ("QM-317", "GP-9")]


def world_bench(path, index: bool = True):
    """People get work, nearly get it, lose it, change their terms; every email says so in its own words."""
    b = Box(path, ORLA)

    # Harrowmere: Cosmo on budget line 4410, Perrin at the test desk, Perran (not Perrin) turned down
    b.mail("2025-01-14 09:10", GHISLAINE, "January list", "Orla,\n\nthese two are out at the moment.\n\nGhislaine", [book("Running people.xlsx", ("Out", [["Person", "Job no.", "Client pays", "Person gets", "Until"], ["Cosmo Wetherell", "QM-297", 88, 64, d("2025-03-31")], ["Ingram Sallow", "QM-290", 79, 58, d("2025-02-28")]]))])
    t = b.mail("2025-02-04 10:20", CONSTANCE, "Mr Wetherell after March", "Dear Orla,\n\nwe would like Cosmo to go on with the policy system after March. He runs on our budget line 4410. As it is such a long stretch, my wish would be 85 an hour. What do you say?\n\nConstance Rudd\nHarrowmere Mutual")
    t = b.reply(t, "2025-02-04 15:45", ORLA, "Dear Constance,\n\ngoing down is not possible, everything got dearer for him too. I was thinking of 95.\n\nOrla", quote=">")
    b.reply(t, "2025-02-06 11:30", CONSTANCE, "Dear Orla,\n\n95 will never get past finance. Let me talk to them.\n\nConstance")
    t = b.mail("2025-02-19 08:55", CONSTANCE, "Budget line 4410", "Dear Orla,\n\nfinance has let me go to 92 an hour for this line, valid from 1 April, with an open end. Please send me a paper for it.\n\nConstance Rudd\nHarrowmere Mutual")
    b.reply(t, "2025-02-19 11:00", ORLA, "Dear Constance,\n\n92 it is. Ghislaine sends you the paper today.\n\nOrla")
    t = b.mail("2025-09-16 16:10", CONSTANCE, "Externals from October", "Dear partners,\n\nthe board has decided that everything on the lines 4400 to 4450 is cut by 5 percent from 1 October 2025. I know this is no fun for anybody.\n\nConstance Rudd\nHarrowmere Mutual")
    b.reply(t, "2025-09-17 09:40", ORLA, "Dear Constance,\n\nnot what I had hoped for, but he is happy with you and wants to stay. So we swallow it.\n\nOrla")
    b.mail("2025-02-11 14:00", CONSTANCE, "Two profiles", "Dear Orla,\n\nthank you for both profiles. We would like to meet Mr Oakhollow for the test desk and Mr Oakley for the claims dashboard.\n\nConstance Rudd")
    b.mail("2025-02-20 16:40", BARNABY, "Good news from the insurers", "Orla,\n\nConstance rang from Harrowmere. Perrin Oakhollow sits with them from Monday 3 March, at the test desk, six months for now. I'm buying cake.\n\nBarnaby")
    b.mail("2025-02-26 10:15", CONSTANCE, "Claims dashboard", "Dear Orla,\n\nyour Mr Oakley gave us a very fine afternoon, but the chair goes to a colleague from inside the house. Please tell him how sorry we are.\n\nConstance Rudd")
    t = b.mail("2025-08-12 13:20", CONSTANCE, "Test desk", "Dear Orla,\n\nMr Oakhollow is a gift. We want to hang on to him until 19 December, on the same terms.\n\nConstance Rudd")
    b.reply(t, "2025-08-13 09:00", ORLA, "Dear Constance,\n\nwith pleasure. I asked him and he is glad.\n\nOrla", quote=">")
    b.mail("2025-09-29 15:35", CONSTANCE, "Release 9 is out", "Dear Orla,\n\nthe release went live without a scratch, and with that our test desk is closed earlier than we had thought. Everybody there hands in the badge on 14 November.\n\nConstance Rudd")

    # Osterby Water: Zennor or Fenella
    t = b.mail("2025-02-17 09:30", NILS, "Data engineer for the meters", "Dear Orla,\n\nfrom the middle of March we need a data engineer: water meters, forty thousand of them. Whom do you have?\n\nNils Haverkamp\nOsterby Water")
    t = b.reply(t, "2025-02-18 12:10", ORLA, "Dear Nils,\n\ntwo names: Zennor Talbuck and Fenella Ashdown. Their papers are attached.\n\nOrla", [word("CV Talbuck.docx", "Zennor Talbuck", "Data engineer, 8 years", "2019 to 2024: Lowmoor Gas, meter readings", "Languages: English, Breton"), word("CV Ashdown.docx", "Fenella Ashdown", "Data engineer, 11 years", "2016 to 2024: Tarn Telecom, network data", "Languages: English, Danish")], quote=">")
    b.reply(t, "2025-02-27 17:20", NILS, "Dear Orla,\n\nwe have had both of them here, Ms Ashdown even twice. Give us the weekend.\n\nNils Haverkamp")
    b.mail("2025-03-05 10:05", NILS, "Purchase order 77120", "Dear Orla,\n\nour order is attached. Ms Ashdown we liked too, but there is only one chair.\n\nNils Haverkamp\nOsterby Water", [pdf("PO 77120.pdf", "OSTERBY WATER", "Purchase order 77120", "Data engineer: Zennor Talbuck", "From 17 March 2025 to 19 September 2025", "Price: 94.00 per hour")])
    b.mail("2025-07-30 11:45", NILS, "Order 77120-B", "Dear Orla,\n\nthe enclosed paper takes the place of the one from March.\n\nNils Haverkamp\nOsterby Water", [pdf("PO 77120-B.pdf", "OSTERBY WATER", "Purchase order 77120-B, replaces 77120", "Data engineer: Zennor Talbuck", "From 22 September 2025 to 27 February 2026", "Price: 97.50 per hour")])
    bills = {}
    for no, month, h, p, when in OSTERBY_BILLS:
        text = {"2025-044K": "Orla,\n\nNils was right, it was eight hours too many. This one takes the place of 2025-044, please throw the old one away.\n\nLudo"}.get(no, f"Orla,\n\nfor your folder, it went out to the water people this morning.\n\nLudo")
        bills[no] = b.mail(when, LUDO, f"Copy of {no}", text, [pdf(f"{no}.pdf", "QUILLMERE CONSULTING", f"No. {no}", "To: Osterby Water", f"Zennor Talbuck, {month}", f"{h} hours at {p:.2f}", f"Amount due: {h * p:,.2f}")])
    b.mail("2025-05-08 16:00", LUDO, "Copy of 2025-034", "Orla,\n\nI am not sure whether I sent you this one already.\n\nLudo", bills["2025-034"].files)
    b.mail("2025-06-04 08:40", NILS, "Your paper for May", "Dear Orla,\n\n160 hours for May? Ms Talbuck was at our staff day on the 22nd, that is on us and not on your sheet. Eight hours too many. Please look at such things before they go out.\n\nNils Haverkamp", to=[ORLA, LUDO])

    # Pelican: Halloran, later Juniper for two weeks
    t = b.mail("2025-03-11 08:30", DELPHINE, "The forklift app", "Hello Orla,\n\nour drivers wait for somebody who can finish the forklift app. Three names would be nice.\n\nDelphine Roake\nPelican Freightways")
    t = b.reply(t, "2025-03-11 14:00", ORLA, "Hello Delphine,\n\nHalloran Quibell, Juniper Haskett and Perran Oakley. All three can come by this week.\n\nOrla")
    t = b.reply(t, "2025-03-18 12:25", DELPHINE, "Hello Orla,\n\nwe have spoken to all three. It's Halloran we want. Can he be here on the 31st?\n\nDelphine")
    b.reply(t, "2025-03-18 13:05", ORLA, "Hello Delphine,\n\nhe can. He'll stand at your gate on the 31st at eight.\n\nOrla", quote=">")
    t = b.mail("2025-08-21 09:50", DELPHINE, "Night desk", "Hello Orla,\n\ndo you remember Juniper Haskett from spring? We could use her now for our night desk, from 1 September for three months.\n\nDelphine Roake")
    b.reply(t, "2025-08-21 15:30", ORLA, "Hello Delphine,\n\nI do, and she is over the moon. She'll be with you on the 1st.\n\nOrla", quote=">")
    b.mail("2025-09-10 07:20", JUNIPER, "I am so sorry", "Dear Orla,\n\nthe doctor has put his foot down: no more nights, my heart doesn't take it. I have told Delphine that this Friday is the end of it. She was very kind.\n\nJuniper")

    # Lumley: Emrys stays with his boss, Isolde ("the lady") goes
    t = b.mail("2025-03-06 10:00", GIDEON, "Member portal", "Dear Ms Vintcent,\n\nour member portal looks like 1998. Do you have somebody with an eye for such things?\n\nGideon Sprott\nLumley Credit Union")
    t = b.reply(t, "2025-03-06 16:15", ORLA, "Dear Mr Sprott,\n\nI have two for you: Emrys Golding and Isolde Marchbanks. I suggest you talk to both.\n\nOrla Vintcent")
    t = b.reply(t, "2025-03-20 09:25", GIDEON, "Dear Ms Vintcent,\n\nMr Golding made a strong impression. We would like to have him from 7 April, for $81 an hour.\n\nGideon Sprott")
    b.mail("2025-03-24 21:10", EMRYS, "The credit union", "Dear Orla,\n\nI told my boss that I was leaving, and he has put something on top. So I stay where I am. Please thank Mr Sprott.\n\nEmrys")
    b.reply(t, "2025-03-27 11:55", GIDEON, "Dear Ms Vintcent,\n\nwhat a pity. Then the lady, please, if she is still around, on the same conditions.\n\nGideon Sprott")
    for subj, name, when, hours in ISOLDE_WEEKS:
        text = "Hi Ghislaine,\n\nmy sheet for the first five days at Lumley. Nice people, terrible chairs.\n\nIsolde" if subj == "Week one" else "Hi Ghislaine,\n\nmy sheet for the credit union.\n\nIsolde"
        b.mail(when, ISOLDE, subj, text, [csv_file(name, [["Day", "Hours"], *zip(("Mon", "Tue", "Wed", "Thu", "Fri"), hours)])], to=[GHISLAINE, ORLA])
    b.mail("2025-05-06 19:30", ISOLDE, "Easter muddle", "Hi Ghislaine,\n\nI forgot the Saturday in week three. Please make it 36 and not 31.\n\nIsolde", to=[GHISLAINE, ORLA])
    b.mail("2025-05-07 08:12", ISOLDE, "Week four", "Hi Ghislaine,\n\nmy sheet for the credit union, once more, the first one came back to me.\n\nIsolde", [csv_file("week4.csv", [["Day", "Hours"], *zip(("Mon", "Tue", "Wed", "Thu", "Fri"), ISOLDE_WEEKS[3][3])])], to=[GHISLAINE, ORLA])

    # Tamarind: Caspian in, Lorcan promised and taken back
    t = b.mail("2025-04-02 13:40", ODALYS, "Recipes and screens", "Dear Orla,\n\nwe are looking for two: one for the recipe database, one for the warehouse screens.\n\nOdalys Brandreth\nTamarind Foods")
    t = b.reply(t, "2025-04-03 09:15", ORLA, "Dear Odalys,\n\nCaspian Dreever for the recipes and Lorcan Petherick for the screens, I would say.\n\nOrla", quote=">")
    b.reply(t, "2025-04-10 18:05", ODALYS, "Dear Orla,\n\nbetween us: Lorcan has it. The papers come next week. For the recipes we have one more talk.\n\nOdalys")
    b.mail("2025-04-23 10:50", ODALYS, "Warehouse screens", "Dear Orla,\n\nhead office has shut the purse until January, so I have to take back what I said on the 10th. I am ashamed. The recipes are not touched by this.\n\nOdalys Brandreth\nTamarind Foods")
    for when in ("2025-04-28 07:30", "2025-04-30 07:30"):
        b.mail(when, ("Tamarind Helpdesk", "helpdesk@tamarindfoods.test"), "Badge and laptop", "Dear Mr Dreever,\n\nyour badge and your laptop are waiting for you at reception 2 on Monday 5 May. Please bring a photo ID.\n\nHelpdesk\nTamarind Foods", to=[CASPIAN, ORLA])
    b.mail("2025-07-03 16:45", ODALYS, "Caspian", "Dear Orla,\n\njust a line to say how glad we are. The recipes have never been so tidy.\n\nOdalys")

    # Corvane: Billie to the coast, Bastian too green
    b.mail("2025-04-15 11:20", BARNABY, "Two for the coast", "Orla,\n\nI've sent Magnus the papers of Billie Strake and Bastian Krume for the control room in Aberfell.\n\nBarnaby")
    t = b.mail("2025-04-29 14:35", MAGNUS, "Aberfell", "Dear Orla,\n\nMs Strake knows what a turbine is, Mr Krume is too green for us. We would take her from 12 May, if you can do it for 90 an hour instead of 96.\n\nMagnus Thirlby\nCorvane Energy")
    t = b.reply(t, "2025-04-29 16:50", ORLA, "Dear Magnus,\n\nlet's meet at 93, and her room is on you.\n\nOrla", quote=">")
    b.reply(t, "2025-04-30 08:10", MAGNUS, "Done.\n\nMagnus")
    b.mail("2025-05-09 20:15", BILLIE, "Off to the coast", "Hi Orla,\n\nthe boxes are in the van and Corvane has a locker with my name on it. On Monday I sit down in the control room in Aberfell for the first time. Thank you for believing in me.\n\nBillie")
    room = {"May": ("2025-06-01 18:00", 410), "June": ("2025-07-01 18:20", 640), "July": ("2025-08-01 18:05", 640), "August": ("2025-09-01 18:40", 640)}
    for month, (when, a) in room.items():
        b.mail(when, BILLIE, f"Mrs Tulloch, {month}", f"Hi Ludo,\n\nI gave Mrs Tulloch ${a} for the room in {month}. Please get it back from Corvane.\n\nBillie", to=[LUDO, ORLA])
    b.mail("2025-08-06 18:05", BILLIE, "Mrs Tulloch, July", "Hi Ludo,\n\nI gave Mrs Tulloch $640 for the room in July. Please get it back from Corvane. (Sent again, I had no answer.)\n\nBillie", to=[LUDO, ORLA])
    b.mail("2025-09-03 19:10", BILLIE, "Cold showers", "Hi Ludo,\n\nMrs Tulloch gave me $80 back for August because the shower was cold for a week. So take 80 off what I told you on Monday.\n\nBillie", to=[LUDO, ORLA])

    # Vantry Retail (Thaddeus, Ansel) and Vantrey Rail (Rafferty, Dulcie)
    t = b.mail("2025-05-13 09:45", PETRONELLA, "Till software", "Dear Ms Vintcent,\n\nour tills need a doctor. Can you send us somebody to look at?\n\nPetronella Goss\nVantry Retail")
    t = b.reply(t, "2025-05-13 15:10", ORLA, "Dear Ms Goss,\n\nplease meet Thaddeus Orme and Ansel Roebuck, both on the 20th if that suits you.\n\nOrla Vintcent")
    b.reply(t, "2025-05-21 10:30", PETRONELLA, "Dear Ms Vintcent,\n\nMr Orme was here and we got on at once. Mr Roebuck never turned up and does not answer his phone either. Let us forget him.\n\nPetronella Goss")
    b.mail("2025-06-02 08:15", PETRONELLA, "A new face in the till team", "Dear all,\n\nplease say hello to Thaddeus Orme from Quillmere, who looks after our tills from today. He sits next to the window and likes strong tea.\n\nPetronella Goss\nVantry Retail", to=[("Till team", "tills@vantryretail.test"), ORLA])
    b.mail("2025-09-03 11:05", PETRONELLA, "Autumn", "Dear Ms Vintcent,\n\nour purse is thinner after the summer. From 15 September we would like to see Mr Orme on Mondays, Tuesdays and Wednesdays only. I spoke to him, he is fine with it.\n\nPetronella Goss")
    b.mail("2025-07-24 09:20", PETRONELLA, "Not ours", "Dear Ms Vintcent,\n\nyou have sent us a paper about signal data. We sell trousers. It is the second time that our post is mixed up with somebody else's, please get this in order.\n\nPetronella Goss\nVantry Retail")
    t = b.mail("2025-05-27 13:15", LUCAN, "Signal data", "Dear Orla,\n\ntwo people for our signal data, please, from 23 June. Because of the tracks everybody is vetted first.\n\nLucan Ebbs\nVantrey Rail")
    b.reply(t, "2025-05-28 10:20", ORLA, "Dear Lucan,\n\nRafferty Coyle and Dulcie Farrant. They have filled in the forms.\n\nOrla", quote=">")
    b.mail("2025-06-17 14:55", LUCAN, "Vetting", "Dear Orla,\n\nMr Coyle's came back clean, Ms Farrant's came back with a no. I am not allowed to say why. And as the platform works run late, we need him on 7 July and not on 23 June.\n\nLucan Ebbs\nVantrey Rail")
    b.mail("2025-07-22 15:25", LUDO, "The railway", "Orla,\n\nRafferty Coyle's first two weeks went out to the railway people today, copy attached.\n\nLudo", [pdf("2025-061.pdf", "QUILLMERE CONSULTING", "No. 2025-061", "To: Vantrey Rail", "Rafferty Coyle, 7 July to 18 July 2025", "72 hours at 89.00", "Amount due: 6,408.00")])

    # St Bride's, Gullane Ports through Blackthorn
    b.mail("2025-06-05 12:00", WROTH, "Ward planner", "Dear Ms Vintcent,\n\nthe ward planner drives our nurses mad. After our talk yesterday I think that Ms Lisle is the right one to tame it. I will ask our lawyers for a paper.\n\nDr. Amias Wroth\nSt Bride's Hospital")
    b.mail("2025-06-19 10:35", GHISLAINE, "Papers St Bride's", "Orla,\n\nboth signatures are under Merletta Lisle's paper now, the hospital's from Tuesday and ours from this morning. Scan attached.\n\nGhislaine", [word("Contract Lisle.docx", "Contract between St Bride's Hospital and Quillmere Consulting", "1. Ms Merletta Lisle works on the ward planner from 30 June 2025.", "2. The hospital pays 102.00 per hour.", "3. Place of work: East Wing, room E 214.", "4. Either side can end this contract four weeks ahead."), ])
    b.mail("2025-08-19 11:15", WROTH, "One page more", "Dear Ms Vintcent,\n\nour lawyers have added a page to the paper of Ms Lisle. As you have already nodded on the phone, it counts from today.\n\nDr. Amias Wroth", [word("Annex 1 Lisle.docx", "Annex 1 to the contract between St Bride's Hospital and Quillmere Consulting (Ms Lisle)", "Point 4 now reads: Either side can end this contract ten days ahead.", "All other points stay as they are.")])
    t = b.mail("2025-07-29 10:10", ROSALBA, "Harbour planners", "Hi Orla,\n\nGullane Ports wants a planner for the middle of August. Do you have somebody?\n\nRosalba Finch\nBlackthorn Talent")
    b.reply(t, "2025-07-29 11:40", ORLA, "Hi Rosalba,\n\nOttoline Pryce. She knows ships.\n\nOrla", quote=">")
    b.mail("2025-08-07 13:30", ROSALBA, "Ottoline", "Hi Orla,\n\nthe harbour people said yes this morning, no second round needed. Ottoline Pryce moves into the planning room of Gullane Ports on 18 August. The papers run through us, as always.\n\nRosalba Finch\nBlackthorn Talent")

    # Drummond: Sidony says yes, the whole line is stopped
    t = b.mail("2025-05-15 09:05", HESTER, "Vision software DO-118", "Dear Orla,\n\nfor DO-118 we would like Sidony Vale from 16 June, nine months, 98 an hour. Is she free?\n\nHester Quayle\nDrummond Optics")
    b.reply(t, "2025-05-19 18:45", SIDONY, "Hi Orla,\n\nI'm in! I have already told my landlord that I need a room near Drummond.\n\nSidony", to=[ORLA])
    b.reply(t, "2025-05-20 09:00", ORLA, "Dear Hester,\n\nshe is, and she looks forward to the 16th.\n\nOrla", to=[HESTER])
    t = b.mail("2025-06-10 17:10", HESTER, "Lens line 4", "Dear Orla,\n\non Friday the board pulled the plug on the whole lens line, DO-118 with it. So nobody has to come to us on Monday. We know what that means for you, please name a sum.\n\nHester Quayle\nDrummond Optics")
    t = b.reply(t, "2025-06-11 10:25", ORLA, "Dear Hester,\n\nthat is a blow. Two weeks' worth would be fair, $7,840.\n\nOrla", quote=">")
    t = b.reply(t, "2025-06-13 12:40", HESTER, "Dear Orla,\n\n$6,000 is what I can get through.\n\nHester")
    b.reply(t, "2025-06-13 14:00", ORLA, "Dear Hester,\n\nagreed, and thank you for trying.\n\nOrla")
    b.mail("2025-07-08 09:30", LUDO, "On the account", "Orla,\n\nwhat Hester promised is on our account since this morning, all of it.\n\nLudo")

    # folders, numbers, places
    b.mail("2025-03-19 15:00", GHISLAINE, "Labels for the folders", "Orla,\n\nI have written new labels: Zennor is QM-304, Halloran gets QM-306.\n\nGhislaine")
    b.mail("2025-05-22 15:10", GHISLAINE, "More labels", "Orla,\n\nBillie is QM-310, Sidony QM-311, Thaddeus QM-312.\n\nGhislaine")
    b.mail("2025-07-08 15:20", GHISLAINE, "Labels again", "Orla,\n\nMerletta is QM-314, Rafferty is QM-315.\n\nGhislaine")
    b.mail("2025-07-09 10:00", GHISLAINE, "Numbers", "Orla,\n\nthe sheet with the numbers, for the shelf.\n\nGhislaine", [book("Job numbers.xlsx", ("Numbers", [["Job no.", "Place"], *PLACES]))])
    b.mail("2025-07-09 10:30", GHISLAINE, "Leaflets for the drawer", "Orla,\n\neverybody asks me the same things, so I made a leaflet for each place that is not simple.\n\nGhislaine", [
        pdf("OW-7.pdf", "Place OW-7, Mill Lane", "Gate: shut from 18:15 on, after that ring 555-0142", "Shoes: steel toes", "Cars: free, behind the filter house"),
        pdf("PF-3.pdf", "Place PF-3, Kiln Road", "Gate: open day and night", "Shoes: any", "Cars: 4.00 a day, pay the porter"),
        pdf("CE-12.pdf", "Place CE-12, Pier Street", "Gate: shut from 20:00 on, after that ring 555-0144", "Shoes: any", "Cars: 2.50 a day, machine at the pier"),
        pdf("VR-2.pdf", "Place VR-2, Cinder Lane", "Gate: open day and night", "Shoes: steel toes", "Cars: none, take the tram", "Who has the say: Osric Penn, 555-0157")])
    b.mail("2025-09-02 10:45", GHISLAINE, "One leaflet is new", "Orla,\n\nKiln Road has changed. Please throw the old one away.\n\nGhislaine", [pdf("PF-3.pdf", "Place PF-3, Kiln Road", "Gate: shut from 22:00 on, night shift rings 555-0149", "Shoes: any", "Cars: 6.50 a day, pay the porter")])

    # things that went home with somebody
    for when, who, subj, text in [
        ("2025-02-10 08:50", COSMO, "Headset", "Hi Ghislaine,\n\nthe good headset from your cupboard sits on my ears now. The Harrowmere ones squeak.\n\nCosmo"),
        ("2025-03-04 17:40", PERRIN, "The big screen", "Hi Ghislaine,\n\nI have carried the big screen from the meeting room to my kitchen table. Shout if you miss it.\n\nPerrin"),
        ("2025-04-03 12:30", HALLORAN, "Camera", "Hi Ghislaine,\n\nthe camera came with me yesterday, I film the drivers for the app.\n\nHalloran"),
        ("2025-05-16 21:00", BILLIE, "Grey bag", "Hi Ghislaine,\n\nthe grey bag with your spare laptop travelled to Aberfell with me. It does good work here.\n\nBillie"),
        ("2025-08-20 18:10", OTTOLINE, "The blue chair", "Hi Ghislaine,\n\nthe blue chair has moved in with me, Barnaby helped me up the stairs with it. My back says thank you.\n\nOttoline"),
        ("2025-08-11 09:10", ISOLDE, "Projector", "Hi Ghislaine,\n\nthe small projector has been standing in my hallway since your summer party. No hurry from my side, I watch films with it.\n\nIsolde")]:
        b.mail(when, who, subj, text, to=[GHISLAINE, ORLA])
    b.mail("2025-05-06 14:20", GHISLAINE, "Phone no. 4", "Orla,\n\nphone no. 4 went out to Caspian, he signed for it.\n\nGhislaine")
    b.mail("2025-06-12 13:15", GHISLAINE, "Camera", "Orla,\n\nthe camera lies in the cupboard again, Halloran dropped it off at lunch.\n\nGhislaine")
    b.mail("2025-07-01 09:35", GHISLAINE, "Headset", "Orla,\n\nthe headset hangs in the cupboard again. Cosmo has bought one himself.\n\nGhislaine")
    b.mail("2025-07-04 16:30", GHISLAINE, "Tablet", "Orla,\n\nRafferty was here and took the tablet for the tracks.\n\nGhislaine")
    b.mail("2025-08-29 16:00", GHISLAINE, "Night lamp", "Orla,\n\nI gave Juniper the desk lamp from the front room for her nights.\n\nGhislaine")
    b.mail("2025-09-15 11:00", GHISLAINE, "Parcel from Juniper", "Orla,\n\na parcel from Juniper: our lamp and a box of chocolates. Poor girl.\n\nGhislaine")

    # papers with a seal
    for when, who, subj, text in [
        ("2025-03-07 13:00", CASPIAN, "72 out of 80", "Hi Orla,\n\nand 60 would have been enough! From today I may write Cloud Architect on my card.\n\nCaspian"),
        ("2025-05-20 19:15", MERLETTA, "Green!", "Hi Orla,\n\nthree hours of sweat, and then the screen turned green. Scrum Master Lisle at your service.\n\nMerletta"),
        ("2025-05-28 17:50", FENELLA, "Security course", "Hi Orla,\n\nfour points short. I could bite the table. In November they let me have another go.\n\nFenella"),
        ("2025-06-11 16:05", PERRAN, "Not my day", "Hi Orla,\n\ntwo questions too many went wrong. Test manager will have to wait.\n\nPerran"),
        ("2025-06-24 12:20", ZENNOR, "Letter from the institute", "Hi Orla,\n\nthe letter is here: I am a licensed Data Steward!\n\nZennor"),
        ("2025-08-27 18:30", PERRAN, "Second try", "Hi Orla,\n\nthis time it worked. Test Manager, advanced level. The drinks are on me.\n\nPerran"),
        ("2025-09-24 20:00", HALLORAN, "Mobile Developer", "Hi Orla,\n\nthe jury was kind to me, 91 percent. I can hang the thing on the wall next week.\n\nHalloran"),
        ("2025-10-07 08:25", RAFFERTY, "2 December", "Hi Orla,\n\nI have a seat for Railway Safety on 2 December. Keep your fingers crossed.\n\nRafferty")]:
        b.mail(when, who, subj, text)
    b.mail("2025-07-15 10:05", GHISLAINE, "Shall I frame it?", "Orla,\n\nthe paper with the golden seal for Thaddeus has come: Payment Security, level 2. He sweated for it since Christmas.\n\nGhislaine")

    # away from the desk
    for when, who, subj, text, to in [
        ("2025-05-30 12:15", BARNABY, "July", "Orla,\n\nyou know I wanted to go away from 7 July to 18 July. Forget it, the car has eaten the money. I'll be here.\n\nBarnaby", None),
        ("2025-06-10 09:05", GHISLAINE, "My desk", "Orla,\n\nfrom 21 July to 1 August my desk stays empty, the grandchildren want to see the sea.\n\nGhislaine", None),
        ("2025-06-27 14:10", ZENNOR, "My sister", "Hi Orla,\n\nmy sister marries in Porto, so there are no meters for me from 10 July to 21 July. Nils knows.\n\nZennor", None),
        ("2025-07-02 11:20", PERRIN, "Grandmother's house", "Hi Orla,\n\nfrom 14 July to 25 July I paint my grandmother's house and eat her cake. Constance has said yes.\n\nPerrin", None),
        ("2025-07-18 16:55", COSMO, "On the boat", "Hi Orla,\n\nfrom 28 July to 8 August I am on a boat and have no phone. Bliss.\n\nCosmo", None),
        ("2025-07-25 17:30", HALLORAN, "Dolomites", "Hi Orla,\n\nI climb in the Dolomites from 4 August to 15 August. The forklift app will survive.\n\nHalloran", None),
        ("2025-07-28 15:45", LUDO, "The books rest", "Orla,\n\nfrom 11 August to 22 August the books rest: I walk the pilgrims' way with my brother.\n\nLudo", None),
        ("2025-08-08 13:05", ISOLDE, "Tent", "Hi Orla,\n\nMr Sprott lets me go from 18 August to 29 August. Tent, lake, no laptop.\n\nIsolde", None),
        ("2025-09-22 10:50", CASPIAN, "Lisbon", "Hi Orla,\n\nfrom 6 October to 10 October I eat custard tarts in Lisbon.\n\nCaspian", None)]:
        b.mail(when, who, subj, text, to=to)

    # clients with a long face
    b.mail("2025-04-30 09:55", CONSTANCE, "Hours sheets", "Dear Orla,\n\nfor the third month in a row the hours sheets reached us a week late. Our bookkeeping is cross, and I cannot blame them.\n\nConstance Rudd\nHarrowmere Mutual")
    b.mail("2025-07-10 08:35", WROTH, "On the stairs", "Dear Ms Vintcent,\n\na printout of Ms Lisle with the names of patients lay on our stairs last night. In a hospital this must never happen. I expect a word from you today.\n\nDr. Amias Wroth\nSt Bride's Hospital")
    b.mail("2025-08-25 09:15", GIDEON, "Two dark days", "Dear Ms Vintcent,\n\nthe portal has been dark since Saturday, and nobody told us whom to ring while Ms Marchbanks is camping. I had expected better.\n\nGideon Sprott\nLumley Credit Union")
    b.mail("2025-10-02 11:10", DELPHINE, "Hello?", "Hello Orla,\n\nI have rung you four times since Monday and nobody picks up. That is no way to treat us.\n\nDelphine Roake\nPelican Freightways")
    b.mail("2025-08-28 10:30", MAGNUS, "Billie", "Dear Orla,\n\nour night crew wants to adopt her. All fine here.\n\nMagnus Thirlby")

    # the house: a new address, the car, the broker, the inspector, the bells
    b.mail("2025-05-23 09:00", ("Cooper Street Estates", "office@cooperstreet.test"), "Cooper Street 3", "Dear Ms Vintcent,\n\nthe house is being sold, so we need your rooms back by 30 September 2025.\n\nCooper Street Estates")
    b.mail("2025-06-18 17:25", BARNABY, "Two places I looked at", "Orla,\n\n9 Quay Street: bright, view of the river, $1,900 a month. 14 Tanner's Row: second floor, above a bakery, $1,650. Your call.\n\nBarnaby")
    b.mail("2025-07-08 13:50", ("Leopold Ganz", "l.ganz@tannersrow.test"), "Second floor", "Dear Ms Vintcent,\n\nthank you for the signed papers. As you stay for five years, it is $1,580 a month as discussed, heating included.\n\nLeopold Ganz")
    b.mail("2025-07-16 12:00", ORLA, "New door", "Dear all,\n\nfrom 1 October you find us at 14 Tanner's Row, second floor. Follow the smell of bread.\n\nOrla", to=[BARNABY, GHISLAINE, LUDO])
    b.mail("2025-09-11 10:20", ("Leopold Ganz", "l.ganz@tannersrow.test"), "The bells", "Dear all,\n\non 9 October 2025 at ten all the bells in the house will ring. Please walk down the stairs and wait at the fountain until somebody has counted you.\n\nLeopold Ganz")
    b.mail("2025-10-03 14:40", ("Brass Bean", "hello@brassbean.test"), "Your espresso machine", "Dear Ms Vintcent,\n\nthe machine stands in your kitchen at Tanner's Row and stays there for $49 a month. The beans are extra.\n\nBrass Bean")
    t = b.mail("2025-03-14 18:20", BARNABY, "The blue car", "Orla,\n\na pillar in the car park was quicker than me. The door has to be replaced, the garage says $860.\n\nBarnaby")
    b.mail("2025-03-21 11:35", FAIRLOP, "Door of the blue car", "Dear Orla,\n\nyour policy covers the pillar. The first $300 stay with you, we send the rest to the garage.\n\nEdda Fairlop\nFairlop Brokers")
    b.mail("2024-12-19 10:00", FAIRLOP, "Your policy for 2025", "Dear Orla,\n\nthe cover for your work with clients goes on for another year. The premium is $2,940.\n\nEdda Fairlop\nFairlop Brokers")
    b.mail("2025-10-14 10:00", FAIRLOP, "Your policy for 2026", "Dear Orla,\n\nas there are more of you now, the premium for next year is $3,310. The cover stays the same.\n\nEdda Fairlop\nFairlop Brokers")
    t = b.mail("2025-08-05 09:25", LUDO, "The inspector", "Orla,\n\nthe revenue service sends an inspector on 9 September. He wants to see three years.\n\nLudo")
    b.reply(t, "2025-09-04 15:15", LUDO, "Orla,\n\nhis child has chickenpox. Now it is 23 September.\n\nLudo", to=[ORLA])
    b.mail("2025-10-01 12:45", LUDO, "Coffee with the gentleman", "Orla,\n\nhe was friendly and stayed for five hours. The only thing he frowned at were our lunch receipts. That makes $214 to pay, then we have our peace.\n\nLudo")

    for c in (CONSTANCE, NILS, DELPHINE, GIDEON, ODALYS, MAGNUS, PETRONELLA, LUCAN, HESTER, ROSALBA):
        b.card(c[0], [c[1]])

    team = [BARNABY, GHISLAINE, LUDO]
    fill(b, 4101, "2025-01-07", "2025-10-30", 104, [
        (("Jobboard Plus", "alerts@jobboardplus.test"), ["New project: {a}", "{n} people applied for {a}", "Job offers for {a}"], ["Hello Quillmere,"], ["a customer near you has a new project for a {a}. Send an offer today.", "{n} people want to start a new job as {a}.", "the average hourly rate for a {a} went up by {n} cents."], "Jobboard Plus", {"n": ["6", "11", "19", "23"], "a": ["tester", "Java developer", "data engineer", "web designer", "network engineer"]}),
        (("Bench & Desk Weekly", "news@benchanddesk.test"), ["Bench & Desk {a}"], ["Good morning,"], ["this week: {b}.", "our long read: {b}.", "a reader asks about {b}."], "Bench & Desk", {"a": ["no. 5", "no. 14", "no. 22", "no. 31", "no. 38"], "b": ["how to get people placed in a week", "contracts that end early", "what customers pay per hour", "the first day at a new customer", "why candidates say no", "notice periods", "exams that are worth it"]}),
        (GHISLAINE, ["Coffee", "Post on {a}", "Office plants", "Vacation calendar"], ["Orla,"], ["the new vacation calendar hangs in the kitchen.", "I bring the post on {a}.", "the plants in the office need a friend.", "can we order new office equipment before {a}?"], "Ghislaine", {"a": ["Monday", "Wednesday", "Friday"]}),
        (BARNABY, ["Calls on {a}", "Idea", "Lunch?"], ["Orla,"], ["I call five new customers on {a}.", "we should do more projects with banks.", "lunch at the river on {a}?", "I rewrote our offer template, tell me what you think."], "Barnaby", {"a": ["Tuesday", "Thursday"]}),
        (LUDO, ["Payroll", "Receipts for {a}"], ["Orla,"], ["payroll is done, no surprises.", "I still need your receipts for {a}.", "the tax return for {a} is out."], "Ludo", {"a": ["January", "March", "May", "July"]}),
        (("Certify Now", "info@certifynow.test"), ["Exam dates in {a}", "Pass your exam in {a}"], ["Dear customer,"], ["there are free seats for the cloud exam in {a}.", "nine of ten people pass our exam at the first try. Get certified in {a}."], "Certify Now", {"a": ["spring", "June", "September", "November"]}),
        (("Officeworld", "deals@officeworld.test"), ["Office equipment: {a}", "Moving to a new office?"], ["Dear customer,"], ["{a} from $19, this week only.", "we move your office equipment for a fixed price.", "rent {a} by the month."], "Officeworld", {"a": ["screens", "headsets", "chairs", "projectors", "laptops"]}),
        (("Insurance Compass", "offers@insurancecompass.test"), ["Company insurance: pay less"], ["Dear customer,"], ["compare your company insurance and pay up to 20 dollars less a month.", "one accident is enough: check your insurance today."], "Insurance Compass"),
        (("Taxwise Seminars", "events@taxwise.test"), ["Seminar: the tax audit"], ["Good morning,"], ["what does the tax auditor look at? Join our seminar on {a}.", "ten mistakes in a tax audit, with coffee and cake, on {a}."], "Taxwise Seminars", {"a": ["Tuesday", "Thursday"]}),
        (("Tobit Arkle", "tobit.arkle@postbag.example"), ["Looking for a project", "My CV"], ["Dear Ms Vintcent,"], ["I am a {a} and would like to start with one of your customers.", "did you have a look at my CV yet?"], "Tobit Arkle", {"a": ["tester", "web designer"]}),
        (None, ["Friday", "Team lunch on {a}", "Customer list"], ["Hi all,"], ["cake in the kitchen at three.", "team lunch on {a}, who comes?", "please keep the customer list up to date."], "Orla", team, {"a": ["Tuesday", "Thursday", "Friday"]})])
    away = {GHISLAINE: ("2025-07-21", "2025-08-02"), LUDO: ("2025-08-11", "2025-08-23")}          # who is away writes nothing
    b.msgs = [m for m in b.msgs if m.sender not in away or not away[m.sender][0] <= m.when < away[m.sender][1]]
    return b.build(index)


# ================================================================================================ 2. stands and stages
TAMSIN = ("Tamsin Ferrars", "tamsin@ferrarsstages.test")
IDRIS = ("Idris Calloway", "idris@ferrarsstages.test")
GUS = ("Gus Pellow", "gus@ferrarsstages.test")
WINNIE = ("Winnie Strand", "winnie@ferrarsstages.test")
TOLLIVER = ("Alder Tolliver", "tolliver@bramblewickcheese.test")
ORRELL = ("Dr. Sabine Orrell", "s.orrell@quennellpharma.test")
PAULA = ("Paula Quennell", "paula@quennellvets.test")
MAEVE = ("Maeve Tiernan", "maeve@dunlevyjazz.test")
COLM = ("Colm Rafter", "colm@dunlevyfoodmarket.test")
CORDELIA = ("Cordelia Voss", "c.voss@orsolomotors.test")
BIRGIT = ("Birgit Amory", "b.amory@halewoodschool.test")
TUG = ("Tug Marlowe", "tug@halewoodrugby.test")
HORACE = ("Horace Limb", "h.limb@skerrow.test")
URSEL = ("Ursel Thwaite", "u.thwaite@skerrow.test")
ANOUK = ("Anouk Derwent", "anouk@vesperandpine.test")
SELIM = ("Selim Ardagh", "selim@ilkaytextiles.test")
JAGO = ("Jago Penhallow", "jago@penhallowcider.test")
ENID = ("Enid Penhaligon", "enid@penhaligonchoir.test")
LUNE = ("Dr. Roswitha Lune", "r.lune@museumoftides.test")
FLINT = ("Caradoc Flint", "c.flint@museumoftides.test")
CORBEL = ("Linus Corbel", "linus@corbelfinch.test")
YVETTE = ("Yvette Strang", "y.strang@radnorrobotics.test")
SKYLARK = ("Skylark Rigging", "accounts@skylarkrigging.test")
GRUBBE = ("Grubbe Timber", "office@grubbetimber.test")
MOXON = ("Moxon Power", "hire@moxonpower.test")
HARKER = ("Harker Fence", "yard@harkerfence.test")
LOY = ("Eberhard Loy", "e.loy@nordhall.test")

# job, day, customer, address, what, price
QUOTES = [("FS-501", "2025-01-13 11:00", "Bramblewick Cheese Guild", TOLLIVER, "Corner stand 4 x 3 m for the food fair", 4300), ("FS-502", "2025-01-16 15:20", "Corbel & Finch", CORBEL, "Table and lights for a town model", 6480),
          ("FS-504", "2025-02-04 10:40", "Quennell Pharma", ORRELL, "Booth with counter for the heart congress", 9750), ("FS-506", "2025-02-20 14:10", "Radnor Robotics", YVETTE, "Stand with a test track", 12900),
          ("FS-507", "2025-02-25 09:30", "Dunlevy Jazz Weekend", MAEVE, "Stage 10 x 8 m with roof, 11 to 13 July, Mill Field", 8400), ("FS-509", "2025-03-27 16:00", "Orsolo Motors", CORDELIA, "Turntable for one car, 6 m wide", 9200),
          ("FS-510", "2025-04-01 12:15", "Penhaligon Choir", ENID, "Steps for 60 singers", 3450), ("FS-512", "2025-04-10 10:05", "Halewood School", BIRGIT, "Benches in steps, 120 seats, with railing", 6300),
          ("FS-513", "2025-04-29 13:30", "Ostler Bikes", ("Dirk Ostler", "dirk@ostlerbikes.test"), "Shop stand with ramp", 5200), ("FS-515", "2025-05-20 09:50", "Town of Skerrow", HORACE, "24 huts for the winter market", 23400),
          ("FS-516", "2025-06-03 11:25", "Halewood Rugby Club", TUG, "Roofed benches, 200 seats", 14800), ("FS-518", "2025-07-01 15:40", "Vesper & Pine", ANOUK, "Stand 8 x 5 m with fabric wall", 10350),
          ("FS-520", "2025-07-24 10:30", "Ilkay Textiles", SELIM, "Stand 5 x 4 m, painted", 5480), ("FS-521", "2025-07-31 14:45", "Quennell Vets", PAULA, "Information table with roof", 1320),
          ("FS-523", "2025-08-14 09:15", "Penhallow Cider", JAGO, "Dance platform for the tent", 3900), ("FS-524", "2025-08-21 16:20", "Dunlevy Food Market", COLM, "Eight counters with awnings", 4150),
          ("FS-526", "2025-08-28 11:10", "Museum of Tides", LUNE, "Walls for the show Drowned Villages", 11200), ("FS-530", "2025-10-30 10:20", "Bramblewick Cheese Guild", TOLLIVER, "Corner stand 6 x 4 m with cold counter, March 2026", 6900)]
REVISED = {"FS-507": ("2025-03-13 10:00", "Stage 8 x 6 m with roof, 11 to 13 July, Mill Field", 7150, "Maeve,\n\nsmaller, as you asked. This one counts, please forget the one from February.\n\nIdris"),
           "FS-526": ("2025-09-04 09:40", "Walls for the show Drowned Villages, without the arch", 10640, "Dear Dr. Lune,\n\nwithout the arch it comes to this. The paper of last week no longer counts.\n\nIdris Calloway")}
JOB_HEAD = ["Job", "Hall", "Crew", "Van"]
JOBS_APRIL = [("FS-501", "NH-4", "A", "V1"), ("FS-504", "KH-1", "B", "V3"), ("FS-507", "", "A", "V1"), ("FS-509", "TD-2", "B", "V3")]
JOBS_SEPTEMBER = [("FS-501", "NH-4", "A", "V1"), ("FS-504", "KH-1", "B", "V2"), ("FS-507", "", "A", "V1"), ("FS-509", "TD-2", "B", "V3"), ("FS-512", "", "C", "V2"), ("FS-515", "", "A", "V1"), ("FS-518", "NH-4", "B", "V3"), ("FS-520", "KH-1", "A", "V2"), ("FS-523", "", "B", "V1"), ("FS-526", "MT-1", "C", "V3")]


def world_stagecraft(path, index: bool = True):
    """Orders by a nod, a signature, a vote or a payment; jobs that fall through; dates, sizes and prices that change."""
    b = Box(path, TAMSIN)

    def quote_file(no, who, what, price):
        return pdf(f"Quote {no}.pdf", "FERRARS STAGES", f"Quote {no}", f"For: {who}", f"What: {what}", f"Price: GBP {price:,.2f}")
    sent = {}
    for no, when, who, addr, what, price in QUOTES:
        sent[no] = b.mail(when, IDRIS, f"Quote {no}", f"Dear {'Dr. ' + addr[0].split()[-1] if addr[0].startswith('Dr') else addr[0].split()[0]},\n\nhere is what we talked about. Ask me anything.\n\nIdris Calloway\nFerrars Stages", [quote_file(no, who, what, price)], to=[addr, TAMSIN])
    for no, (when, what, price, text) in REVISED.items():
        _, _, who, addr, *_ = next(q for q in QUOTES if q[0] == no)
        b.reply(sent[no], when, IDRIS, text, [quote_file(no, who, what, price)], to=[addr, TAMSIN])

    # the cheese guild: a word on the phone, broken glass, a wish for next year
    b.mail("2025-01-21 16:35", IDRIS, "Cheese", "Tamsin,\n\nold Mr Tolliver rang. 'Build it, lad.' That was the whole call, but he means it.\n\nIdris")
    b.mail("2025-03-17 08:20", GUS, "Back from the food fair", "Tamsin,\n\nwe are home. One of the glass shelves of the cheese stand came back in a thousand pieces.\n\nGus")
    b.mail("2025-03-28 11:15", WINNIE, "Cheese", "Tamsin,\n\nMr Tolliver has sent the £4,300, to the penny.\n\nWinnie")
    b.mail("2025-10-22 09:40", TOLLIVER, "March again", "Dear Miss Ferrars,\n\nwe want the same corner again in 2026, but larger: six by four. And a cold counter, the blue ones suffered.\n\nAlder Tolliver\nBramblewick Cheese Guild")
    b.mail("2025-11-06 10:30", TOLLIVER, "Patience", "Dear Miss Ferrars,\n\nI have your paper on my desk. The guild sits together on 10 December 2025, before that I can say nothing.\n\nAlder Tolliver")

    # the two Quennells
    b.mail("2025-02-13 12:10", ORRELL, "Heart congress", "Dear Mr Calloway,\n\nthe page you wanted back is attached, my name is at the bottom. By our house rules we pay when the congress is over.\n\nDr. Sabine Orrell\nQuennell Pharma", [pdf("Page 2 of FS-504.pdf", "Quote FS-504, page 2", "Booth with counter for the heart congress", "Read and accepted: Dr. Sabine Orrell, 13 February 2025")], to=[IDRIS, TAMSIN])
    b.mail("2025-04-07 09:10", GUS, "Counter", "Tamsin,\n\nthe counter from the heart congress has a dent like a fist. I can fill it, but you'll see it.\n\nGus")
    t = b.reply(sent["FS-521"], "2025-08-04 17:05", PAULA, "Dear Idris,\n\nlooks fine. It must be the second week of September, that's our open day.\n\nPaula Quennell", to=[IDRIS, TAMSIN])
    b.reply(t, "2025-08-06 09:20", IDRIS, "Dear Paula,\n\nI'm afraid we have to pass. In that week all three crews are on the road and I have nobody to send. Maybe next year.\n\nIdris Calloway", to=[PAULA, TAMSIN])

    # jazz: a vote, a flooded field, a ramp
    b.mail("2025-03-20 22:40", MAEVE, "The committee has spoken", "Hi Tamsin,\n\nseven hands up, two down. You are our stage people this July!\n\nMaeve")
    b.mail("2025-04-01 09:30", WINNIE, "Morning post", "Tamsin,\n\nin the post: a cheque for £2,145 from the jazz people, that is their first part, and a postcard from Gus.\n\nWinnie")
    b.mail("2025-05-26 18:15", MAEVE, "Mill Field is a lake", "Hi Tamsin,\n\nthe river has moved into our field and the farmer says it stays. The mayor gives us Priory Meadow instead, but only from 25 July to 27 July. The musicians can all make it. Can you?\n\nMaeve")
    b.mail("2025-05-27 09:00", TAMSIN, "RE: Mill Field is a lake", "Hi Maeve,\n\nwe can. Idris has already drawn a line through the other weekend.\n\nTamsin", to=[MAEVE, IDRIS])
    t = b.mail("2025-06-10 12:50", MAEVE, "Wheels", "Hi Idris,\n\ntwo of our players come in wheelchairs. What would a ramp cost?\n\nMaeve", to=[IDRIS, TAMSIN])
    t = b.reply(t, "2025-06-10 16:20", IDRIS, "Hi Maeve,\n\n£380 on top of the paper from March.\n\nIdris", to=[MAEVE, TAMSIN])
    b.reply(t, "2025-06-16 21:05", MAEVE, "Hi Idris,\n\nthen please bring one.\n\nMaeve", to=[IDRIS, TAMSIN])
    b.mail("2025-07-28 10:10", MAEVE, "The Monday after", "Hi Tamsin,\n\nwhat a weekend, the meadow was full to the hedge! Only the drummer was unlucky: his little platform went through at one corner. He is all right.\n\nMaeve")

    # Orsolo: a work order, two changes, a scratch
    b.mail("2025-04-03 14:25", CORDELIA, "Work order 4471", "Dear Ms Ferrars,\n\nplease find our work order attached.\n\nCordelia Voss\nOrsolo Motors", [word("Work order 4471.docx", "Orsolo Motors, work order 4471", "Contractor: Ferrars Stages", "Turntable for one car, 6 m wide, for the evening of 22 May 2025", "Place: Dock 9", "Price: GBP 9,200.00")])
    b.mail("2025-04-15 10:45", CORDELIA, "Half of it", "Dear Ms Strand,\n\nwe have sent you half now, £4,600. The other half follows in June.\n\nCordelia Voss", to=[WINNIE, TAMSIN])
    b.mail("2025-05-06 15:55", CORDELIA, "4471, change 2", "Dear Ms Ferrars,\n\nDock 9 has lost its licence, so we go to the Old Tram Depot with everything. Its doors are narrow: the disc may only be 5 m wide. Idris and I agreed on £8,700 for it.\n\nCordelia Voss\nOrsolo Motors")
    t = b.mail("2025-05-23 11:35", CORDELIA, "The morning after", "Dear Ms Ferrars,\n\nthe car turned beautifully. Sadly your trolley left a line of two metres in the depot's floor. They want £420 to polish it out.\n\nCordelia Voss")
    b.reply(t, "2025-05-23 13:00", TAMSIN, "Dear Ms Voss,\n\nthat was us, so we pay it, all of it.\n\nTamsin Ferrars", quote=">")

    # Halewood School and Halewood Rugby
    b.mail("2025-04-24 09:45", WINNIE, "Halewood", "Tamsin,\n\n£1,890 from the school landed today, that is the 30 percent. Gus can saw.\n\nWinnie", to=[TAMSIN, GUS])
    b.mail("2025-04-11 08:30", BIRGIT, "Our hundredth birthday", "Dear Ms Ferrars,\n\nour school turns one hundred. We celebrate on 20 June 2025, all grandparents want to sit.\n\nBirgit Amory\nHalewood School")
    b.mail("2025-05-12 13:20", BIRGIT, "The gym roof", "Dear Ms Ferrars,\n\nour gym still has no roof. So we blow out the candles on 19 September 2025 and not in June.\n\nBirgit Amory")
    b.mail("2025-08-27 10:55", BIRGIT, "A visitor", "Dear Ms Ferrars,\n\nthe minister wants to cut the cake, but is only free a week after our day. So it is 26 September 2025. I promise, this was the last time.\n\nBirgit Amory")
    b.mail("2025-09-29 09:25", BIRGIT, "The grandfathers", "Dear Ms Ferrars,\n\nit was wonderful. Too many grandfathers leaned on the railing, it is bent now.\n\nBirgit Amory")
    b.reply(sent["FS-516"], "2025-06-25 19:50", TUG, "Hi Idris,\n\nthe members met last night. They'd rather have hot water than a roof over their heads, so the money goes into a boiler. Sorry, mate.\n\nTug Marlowe\nHalewood Rugby Club", to=[IDRIS, TAMSIN])

    # Skerrow: minutes, fewer huts, one more, a new clerk
    b.mail("2025-06-12 14:05", HORACE, "Minutes of 10 June", "Dear Ms Ferrars,\n\nplease see item 9 of the minutes.\n\nHorace Limb\nTown clerk, Skerrow", [pdf("Minutes 2025-06-10.pdf", "TOWN OF SKERROW, council, 10 June 2025", "Item 8: Street lamps in Hill Lane. Put off to September.", "Item 9: Huts for the winter market. Resolved with 11 votes: Ferrars Stages, 24 huts, GBP 23,400.00.", "Item 10: Ducks in the town pond. Noted.")])
    b.mail("2025-07-02 10:35", HORACE, "First part", "Dear Ms Strand,\n\nour treasurer has sent £7,000 today. The rest follows when the lights are on.\n\nHorace Limb", to=[WINNIE, TAMSIN])
    b.mail("2025-08-28 15:30", HORACE, "Bakers and toys", "Dear Ms Ferrars,\n\nboth bakers and the toy man will not come this winter. So please three fewer than in the minutes.\n\nHorace Limb")
    b.mail("2025-09-23 09:05", HORACE, "Goodbye", "Dear all,\n\non the 30th I hang up my hat after 31 years. Everything about the winter market is then in the hands of Ursel Thwaite.\n\nHorace Limb", to=[TAMSIN, IDRIS])
    b.mail("2025-10-07 11:50", URSEL, "The toy man", "Dear Ms Ferrars,\n\nthe toy man has thought better of it, the bakers have not. So one more, please, and that is final.\n\nUrsel Thwaite\nTown clerk, Skerrow")

    # Vesper & Pine, Ilkay, Penhallow, the museum
    b.mail("2025-07-15 13:45", ANOUK, "The 11th", "Dear Idris,\n\nthe forklift is reserved for your crew on 11 September at seven. I can't wait to see it stand there.\n\nAnouk Derwent\nVesper & Pine", to=[IDRIS, TAMSIN])
    b.mail("2025-08-01 10:15", WINNIE, "Friday", "Tamsin,\n\nAnouk's £3,000 are in, the rest when the fair opens.\n\nWinnie", to=[TAMSIN, ANOUK])
    b.mail("2025-09-15 08:40", ANOUK, "Crate 3", "Dear Idris,\n\neverybody loves it. But the rain got into crate 3, and the fabric wall has brown rings. We turned the sofa so that nobody sees them. By the way, we are on the short list for the prize of the best stand, they tell us on the 20th.\n\nAnouk Derwent", to=[IDRIS, TAMSIN])
    b.mail("2025-08-05 17:55", SELIM, "FS-520", "Hi Idris,\n\nmy father has nodded. Quick, before he thinks again.\n\nSelim Ardagh\nIlkay Textiles", to=[IDRIS, TAMSIN])
    b.mail("2025-08-12 09:55", WINNIE, "Selim's father", "Tamsin,\n\nthe old man of Ilkay has sent all of it before we have sawn a single plank: £5,480. I like him.\n\nWinnie")
    t = b.mail("2025-08-07 10:20", IDRIS, "Paint", "Hi Selim,\n\nwhat shall we paint it? I'd take red.\n\nIdris", to=[SELIM, TAMSIN])
    t = b.reply(t, "2025-08-07 15:35", SELIM, "Hi Idris,\n\nmy father says ochre.\n\nSelim", to=[IDRIS, TAMSIN])
    t = b.reply(t, "2025-08-08 09:00", IDRIS, "Hi Selim,\n\nochre is noted.\n\nIdris", to=[SELIM, TAMSIN])
    b.mail("2025-08-18 18:25", SELIM, "My sister", "Hi Idris,\n\nmy sister is back from Izmir and has the last word in such things: petrol blue, like our label. My father pretends it was his idea.\n\nSelim", to=[IDRIS, TAMSIN])
    b.mail("2025-10-06 08:50", GUS, "Back from Selim", "Tamsin,\n\neverything came home from the textile fair as it left. I could cry with joy.\n\nGus")
    b.mail("2025-08-19 20:30", JAGO, "Count us in", "Hi Idris,\n\na tent without a dance floor is just a wet field. Where do I bring the money?\n\nJago Penhallow\nPenhallow Cider", to=[IDRIS, TAMSIN])
    b.mail("2025-08-26 12:05", WINNIE, "Apple box", "Tamsin,\n\n£1,000 from Penhallow, in an apple box. Jago carried it in himself and gets the rest from the bar on the night.\n\nWinnie")
    b.mail("2025-08-29 14:15", ("Prudence Achterberg", "p.achterberg@achterbergstatics.test"), "FS-523", "Dear Mr Pellow,\n\nI have done the sums for FS-523. No more than 35 dancers at a time, or the joists will complain.\n\nPrudence Achterberg", to=[GUS, TAMSIN])
    b.mail("2025-09-22 09:30", GUS, "Cider night", "Tamsin,\n\nthe floor in Jago's tent took it all and looks like new.\n\nGus")
    b.mail("2025-09-09 11:25", LUNE, "3 November to 7 November", "Dear Mr Calloway,\n\nour trustees have released the funds, so this week is yours to put up the walls. The show closes in the middle of February, you can fetch everything on 16 February 2026. Public money only flows after the work, I am afraid.\n\nDr. Roswitha Lune\nMuseum of Tides", to=[IDRIS, TAMSIN])
    b.mail("2025-10-16 16:40", LUNE, "While I am in the archive", "Dear Mr Calloway,\n\nI go to Tromso until spring. For everything about the walls please turn to my colleague Caradoc Flint, 555-0133.\n\nDr. Roswitha Lune", to=[IDRIS, TAMSIN])
    b.mail("2025-11-18 10:05", FLINT, "Two more weeks", "Dear Ms Ferrars,\n\npeople queue around the block, so we keep Drowned Villages open for longer. Your people can come with their screwdrivers on 2 March 2026.\n\nCaradoc Flint\nMuseum of Tides")

    # jobs that came to nothing
    t = b.reply(sent["FS-502"], "2025-01-22 13:10", CORBEL, "Dear Idris,\n\nwe love the drawing. My partner still has to look at it.\n\nLinus Corbel", to=[IDRIS, TAMSIN])
    b.mail("2025-01-31 17:15", CORBEL, "Our town model", "Dear Idris,\n\nyou will hate me. The Bauhoff brothers were quicker and quite a bit under you, and my partner shook their hand. Next time.\n\nLinus Corbel\nCorbel & Finch", to=[IDRIS, TAMSIN])
    b.reply(sent["FS-506"], "2025-02-27 09:35", YVETTE, "Hi Idris,\n\nlooks great, we are nearly there. I only wait for our boss.\n\nYvette Strang", to=[IDRIS, TAMSIN])
    b.mail("2025-03-12 16:30", YVETTE, "Rusty is not ready", "Hi Idris,\n\nour new robot still walks into walls, so we stay at home this year. No fair, no track. It has nothing to do with you.\n\nYvette Strang\nRadnor Robotics", to=[IDRIS, TAMSIN])
    b.mail("2025-04-14 10:25", ENID, "Sixty singers", "Dear Mr Calloway,\n\nit is far beyond what our cake sales bring in. We will sing from the steps of St Mary's, they cost nothing.\n\nEnid Penhaligon\nPenhaligon Choir", to=[IDRIS, TAMSIN])
    b.mail("2025-05-07 11:45", IDRIS, "Dirk", "Tamsin,\n\nDirk Ostler said yes on the phone, and £1,500 are on their way to us. Bikes on a ramp, I look forward to that.\n\nIdris")
    b.mail("2025-05-28 09:10", ("Office of Marius Kettle", "kettle@kettle-insolvency.test"), "Ostler Bikes Ltd", "Dear Sir or Madam,\n\nsince 26 May I run the affairs of the above company, which can no longer pay its debts. Nothing that has not been delivered will be taken, and no payments will go out.\n\nMarius Kettle\nAdministrator")
    b.mail("2025-09-05 15:05", COLM, "No licence", "Hi Idris,\n\nthe council has said no because of the noise. Without the licence there is no market, and without a market I need no counters. I'm gutted.\n\nColm Rafter\nDunlevy Food Market", to=[IDRIS, TAMSIN])

    # the books of who is where, halls, crews, vans
    b.mail("2025-04-14 08:15", IDRIS, "Job book", "Tamsin,\n\nthe jobs so far.\n\nIdris", [book("Job book.xlsx", ("Jobs", [JOB_HEAD, *JOBS_APRIL]))])
    b.mail("2025-09-12 08:20", IDRIS, "Job book, put right", "Tamsin,\n\nthe jobs so far. In April I had mixed up two vans, that is corrected.\n\nIdris", [book("Job book.xlsx", ("Jobs", [JOB_HEAD, *JOBS_SEPTEMBER]))])
    b.mail("2025-01-09 09:00", IDRIS, "Leaflets", "Tamsin,\n\none page for each hall, for the vans.\n\nIdris", [
        pdf("NH-4.pdf", "NH-4", "Highest point: 4.00 m", "Floor: 500 kg per square metre", "Lorries: last one through the gate at 18:00"),
        pdf("KH-1.pdf", "KH-1", "Highest point: 5.00 m", "Floor: 350 kg per square metre", "Lorries: last one through the gate at 16:30"),
        pdf("TD-2.pdf", "TD-2", "Highest point: 6.20 m", "Floor: 800 kg per square metre", "Lorries: last one through the gate at 20:00")])
    b.mail("2025-06-30 09:20", IDRIS, "One leaflet is new", "Tamsin,\n\nplease swap it in all vans, the old page is wrong since the new sprinklers.\n\nIdris", [pdf("NH-4.pdf", "NH-4", "Highest point: 3.50 m", "Floor: 500 kg per square metre", "Lorries: last one through the gate at 17:00")])
    b.mail("2025-08-22 08:45", GUS, "Who is with whom", "Tamsin,\n\nthe crews until Christmas.\n\nGus", [book("Crews.xlsx", ("Crews", [["Crew", "Chief", "Phone"], ["A", "Odhran Pike", "555-0148"], ["B", "Lettice Moy", "555-0126"], ["C", "Bram Sorley", "555-0161"]]))])
    b.mail("2025-10-09 07:55", GUS, "Bram", "Tamsin,\n\nBram's phone fell off the ladder. You reach him at 555-0117 from now on.\n\nGus")
    b.mail("2025-02-03 10:00", WINNIE, "For the insurers", "Tamsin,\n\nthey asked for a list of what we drive.\n\nWinnie", [csv_file("Vans.csv", [["Van", "Plate", "Built"], ["V1", "LK 208 RM", 2017], ["V2", "QX 417 LT", 2020], ["V3", "HN 655 PE", 2022]])])

    # what Skylark and Grubbe want for it
    b.mail("2025-03-19 09:00", SKYLARK, "SR-810", "Dear customer,\n\ntruss for the food fair: £640.00.\n\nSkylark Rigging")
    first = b.mail("2025-07-30 09:00", SKYLARK, "SR-822", "Dear customer,\n\nstage roof for Priory Meadow: £1,150.00.\n\nSkylark Rigging")
    b.mail("2025-08-20 09:00", SKYLARK, "SR-822", "Dear customer,\n\na friendly nudge, perhaps this one got lost.\n\nStage roof for Priory Meadow: £1,150.00.\n\nSkylark Rigging", thread=first.thread)
    b.mail("2025-09-17 09:00", SKYLARK, "SR-831", "Dear customer,\n\nlifting motor, six days: £480.00.\n\nSkylark Rigging")
    b.mail("2025-09-19 09:00", SKYLARK, "SR-831A", "Dear customer,\n\nyour Gus is right, the motor was back a day earlier. £430.00 instead, please tear up SR-831.\n\nSkylark Rigging")
    b.mail("2025-10-31 09:00", SKYLARK, "SR-840", "Dear customer,\n\ntwo chain hoists, October: £295.00. They are still with you, so November follows.\n\nSkylark Rigging")
    b.mail("2025-02-06 12:00", GRUBBE, "Delivery 7702", "Dear Mr Pellow,\n\nspruce boards, brought on 5 February: £2,310.40.\n\nGrubbe Timber", to=[GUS, WINNIE, TAMSIN])
    g = b.mail("2025-05-15 12:00", GRUBBE, "Delivery 7788", "Dear Mr Pellow,\n\nbirch plywood, brought on 14 May: £1,875.00.\n\nGrubbe Timber", to=[GUS, WINNIE, TAMSIN])
    b.mail("2025-05-20 12:00", GRUBBE, "Delivery 7788", "Dear Mr Pellow,\n\nour computer sent this out twice, please book it only once.\n\nBirch plywood, brought on 14 May: £1,875.00.\n\nGrubbe Timber", to=[GUS, WINNIE, TAMSIN], thread=g.thread)
    b.mail("2025-05-22 08:35", GUS, "Bananas", "Dear Grubbes,\n\nnine of the birch sheets are bent like bananas.\n\nGus Pellow", to=[GRUBBE, TAMSIN])
    b.mail("2025-05-26 12:00", GRUBBE, "RE: Bananas", "Dear Mr Pellow,\n\nwe are sorry and give you £145.00 back for them.\n\nGrubbe Timber", to=[GUS, WINNIE, TAMSIN])
    b.mail("2025-09-03 12:00", GRUBBE, "Delivery 7841", "Dear Mr Pellow,\n\nlarch for the huts, brought on 2 September: £990.60.\n\nGrubbe Timber", to=[GUS, WINNIE, TAMSIN])

    # what belongs to others
    b.mail("2025-07-29 13:30", GUS, "The roof", "Tamsin,\n\nthe stage roof is home at Skylark's again, all pins counted.\n\nGus")
    b.mail("2025-10-06 08:30", MOXON, "Our generator", "Dear Ms Ferrars,\n\nour generator hums in your yard since Friday. Keep it as long as you like, it is £35 a day.\n\nMoxon Power")
    b.mail("2025-10-10 07:45", GUS, "Van 2", "Tamsin,\n\ndon't be surprised, van 2 is full of dance floor panels from Elstow. I need them once more before Christmas.\n\nGus")
    b.mail("2025-10-21 15:20", HARKER, "Forty feet", "Dear Ms Ferrars,\n\nyou brought the fences last week, thank you. Forty of the concrete feet are missing on our list. Please bring them when you pass by.\n\nHarker Fence")
    b.mail("2025-11-04 16:15", GUS, "Museum", "Tamsin,\n\nTallboy has dropped a scissor lift at the museum. I'd like to have it until the last lamp hangs in Skerrow.\n\nGus")
    b.mail("2025-11-10 11:30", IDRIS, "Light for Skerrow", "Tamsin,\n\nI got twelve spotlights from Lumen Loft, for the time of the market.\n\nIdris")
    b.mail("2025-11-12 14:50", MOXON, "Heaters", "Dear Ms Ferrars,\n\nour driver has picked up both heaters at your yard. The generator stays, as you said.\n\nMoxon Power")
    b.mail("2025-10-02 18:35", IDRIS, "Van 1", "Tamsin,\n\na post at the petrol station and I did not see eye to eye. The left mirror is gone.\n\nIdris")

    # Nordhall: what has to stay outside, a late evening
    b.mail("2025-01-08 10:10", LOY, "Welcome to Nordhall", "Dear exhibitors,\n\nnice that you come to us. Two things have to stay outside: dogs and gas bottles.\n\nEberhard Loy\nNordhall")
    b.mail("2025-03-18 11:00", LOY, "Saturday evening", "Dear Ms Ferrars,\n\nyour people were still sweeping at 21:40, the doors shut at 20:00. The house wants £250 for that.\n\nEberhard Loy\nNordhall")
    b.mail("2025-04-22 10:10", LOY, "After the spring fairs", "Dear exhibitors,\n\nour cleaners were on their knees for three days. I do not want to see confetti here ever again. Balloons with helium are banned as well, eleven of them hang under the roof.\n\nEberhard Loy\nNordhall")
    b.mail("2025-06-27 10:10", LOY, "New sprinklers", "Dear exhibitors,\n\nthe new sprinklers are very quick. So no candles, please, not even small ones. And drones stay at home, one flew into a pipe.\n\nEberhard Loy\nNordhall")
    b.mail("2025-08-15 10:10", LOY, "The new floor", "Dear exhibitors,\n\nour new floor is soft. Trolleys with iron wheels do not get past the gate any more.\n\nEberhard Loy\nNordhall")
    b.mail("2025-09-02 10:10", LOY, "Balloons", "Dear exhibitors,\n\nwe have bought a long pole. You may bring your helium balloons again.\n\nEberhard Loy\nNordhall")
    b.mail("2025-10-28 10:10", LOY, "Farm days", "Dear exhibitors,\n\nafter the farm days we found mice. Bales of straw are therefore no longer welcome.\n\nEberhard Loy\nNordhall")

    # the workshop
    b.mail("2025-10-08 17:20", GUS, "My knee", "Tamsin,\n\nthey give me a new hinge on the 13th, and I am back on 3 November. Until then Odhran has the keys to the saws and the say.\n\nGus")
    b.mail("2025-10-23 08:05", ("Odhran Pike", "odhran@ferrarsstages.test"), "Cold fingers", "Tamsin,\n\nthe radiators in the workshop are stone cold. We saw in coats.\n\nOdhran")
    b.mail("2025-10-27 16:45", ("Pipkin Plumbing", "jobs@pipkinplumbing.test"), "Workshop", "Dear Ms Ferrars,\n\nit was the pump. I put in a new one, the radiators glow. That makes £310.\n\nPipkin Plumbing")
    b.mail("2025-11-13 09:15", ("Garage Dorn", "desk@garagedorn.test"), "The big one", "Dear Ms Strand,\n\nvan 3 has to go before the men from the ministry this year. I have a slot for you on 9 December 2025 at eight.\n\nGarage Dorn", to=[WINNIE, TAMSIN])

    for c in (TOLLIVER, ORRELL, PAULA, MAEVE, CORDELIA, BIRGIT, HORACE, ANOUK, SELIM, JAGO, ENID, LUNE, YVETTE):
        b.card(c[0], [c[1]])

    fill(b, 4202, "2025-01-07", "2025-11-26", 104, [
        (("Fairground Journal", "news@fairgroundjournal.test"), ["Fairground Journal {a}"], ["Good morning,"], ["this week: {b}.", "our long read: {b}.", "a reader asks about {b}."], "Fairground Journal", {"a": ["no. 3", "no. 11", "no. 19", "no. 27", "no. 40"], "b": ["festivals that had to cancel", "how customers order today", "the right deposit", "stage collapse: who pays the damage", "how high a stand may be", "customers who back out", "what is not allowed in halls"]}),
        (("Stagehands Direct", "jobs@stagehandsdirect.test"), ["{n} stagehands free in {a}", "Crew for {a}?"], ["Hello Ferrars Stages,"], ["{n} stagehands are free in {a}.", "order your crew for {a} now and pay later."], "Stagehands Direct", {"n": ["4", "7", "12"], "a": ["March", "May", "July", "September", "November"]}),
        (("Rentworld", "deals@rentworld.test"), ["Hire: {a}", "Equipment hire, 10 percent off"], ["Dear customer,"], ["{a} on hire from £15 a day, return them whenever you like.", "hire {a} for a week and pay for five days."], "Rentworld", {"a": ["forklifts", "stage lamps", "generators", "tents", "loudspeakers"]}),
        (GUS, ["Screws", "Saw blade", "Workshop on {a}", "Lunch"], ["Tamsin,"], ["we are out of the long screws.", "the big saw needs a new blade.", "I sweep the workshop on {a}.", "the crew wants pies on {a}."], "Gus", {"a": ["Monday", "Wednesday", "Friday"]}),
        (IDRIS, ["Customer visits on {a}", "Drawing", "Idea for a stand"], ["Tamsin,"], ["I visit two customers on {a}.", "a round stage would be something for once.", "the drawing program wants an update.", "we should quote faster, customers do not wait."], "Idris", {"a": ["Tuesday", "Thursday"]}),
        (WINNIE, ["Receipts for {a}", "Bank", "Stamps"], ["Tamsin,"], ["I still need the fuel receipts for {a}.", "the bank was slow today.", "we have no stamps left."], "Winnie", {"a": ["January", "April", "June", "August"]}),
        (("Expo Calendar", "calendar@expocalendar.test"), ["Fairs in {a}"], ["Dear customer,"], ["{b} fairs open in {a}. Book your stand now.", "two fairs in {a} have a new date, see our website."], "Expo Calendar", {"a": ["spring", "June", "autumn", "October"], "b": ["Eleven", "Nine", "Fourteen"]}),
        (("Safe Stage Seminars", "events@safestage.test"), ["Seminar: safe stages", "Seminar: hall rules"], ["Good morning,"], ["how many people can a stage carry? Join us on {a}.", "learn the rules of the big halls in one day, on {a}."], "Safe Stage Seminars", {"a": ["Tuesday", "Thursday"]}),
        (("Paintbox", "shop@paintbox.test"), ["Colour of the month"], ["Dear customer,"], ["the colour of the month is {a}.", "stage paint in {a}, now in large tins."], "Paintbox", {"a": ["moss green", "coral", "slate", "vanilla"]}),
        (("Vanlease", "offers@vanlease.test"), ["A new van from £199", "Van inspection due?"], ["Dear customer,"], ["your next van is waiting, with a number plate of your choice.", "we do the inspection of your van while you drink coffee."], "Vanlease"),
        (None, ["Friday", "Team breakfast on {a}", "Customer photos"], ["Hi all,"], ["who has photos of our last stage?", "breakfast on {a} at seven, I bring eggs.", "please write every order into the job book."], "Tamsin", [IDRIS, GUS, WINNIE], {"a": ["Tuesday", "Friday"]})])
    b.msgs = [m for m in b.msgs if m.sender != GUS or not "2025-10-13" <= m.when < "2025-11-03"]     # his knee
    return b.build(index)


WORLDS_A = {"bench": world_bench, "stagecraft": world_stagecraft}
