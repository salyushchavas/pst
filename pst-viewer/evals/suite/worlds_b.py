"""Two more made-up mailboxes, in which people do not say things in the words of the questions. Everybody is invented.

WORLDS_B = {name: function}, written like the worlds in worlds.py: the same result at every run. What they are for: is the right
email or file FOUND and CONNECTED when the wording differs? One matter is told in many ways by many people, goes on in new
threads that share only a code, a person or a place, is revised, stopped and taken up again; notices come twice; old lists
stand beside their later replacement; two people or firms have nearly one name. The tasks are in tasks_words_b_*.json."""
from __future__ import annotations

from pathlib import Path

from worlds import Box, book, csv_file, fill, pdf, word

# ================================================================================================ drafting: an architects' practice
THESSALY = ("Thessaly Brock", "thessaly@brockunderhay.test")
AMBROSE = ("Ambrose Underhay", "ambrose@brockunderhay.test")
NERYS = ("Nerys Plimpton", "nerys@brockunderhay.test")
OSRIC = ("Osric Tanqueray", "osric@brockunderhay.test")
MINA = ("Mina Dace", "mina@brockunderhay.test")
BU_ALL = [AMBROSE, NERYS, OSRIC, MINA]
BARNABY = ("Barnaby Thistlewood", "barnaby@coraclerowing.test")
PHILIPPA = ("Philippa Gaunt", "p.gaunt@harbottleinstitute.test")
LUCAN = ("Lucan Aldersey", "lucan.aldersey@postbox.example")
ROSAMUND = ("Rosamund Vetch", "rosamund@littleotters.test")
IGNATIUS = ("Ignatius Fairweather", "ignatius@kneadwell.test")
EUDORA = ("Eudora Pennyfeather", "eudora.pennyfeather@postbox.example")
LINUS = ("Linus Okonjo", "linus.okonjo@mailhaven.example")
CASPIAN = ("Dr. Caspian Wren", "c.wren@tarnhowe-observatory.test")
DORIAN = ("Dorian Skeffing", "dorian@marlpithomes.test")
SIBYL = ("Sibyl Arkwright", "sibyl@marlpithouse.test")
LEOPOLD = ("Leopold Garrity", "leopold@regalwexcombe.test")
ANOUSKA = ("Anouska Fielding", "anouska.fielding@mailhaven.example")
THRALE = ("Gideon Thrale", "bursar@stbrannocks.test")
FERGUS = ("Fergus Maddern", "fergus@hopkilnyard.test")
ISOLDE = ("Capt. Isolde Merriman", "merriman@harbourtrust.test")
ODALYS = ("Odalys Finch", "odalys.finch@postbox.example")
BERTIL = ("Bertil Hask", "bertil@stodashall.test")
PERPETUA = ("Perpetua Lyle", "perpetua.lyle@postbox.example")
ZEBEDEE = ("Zebedee Farr", "zebedee@wexcombeyouth.test")
KEALA = ("Keala Birtwhistle", "keala@tidemarksurf.test")
COUNCIL = ("Development Control, Wexcombe", "planning@wexcombe-council.test")
MOULT = ("Thaddeus Moult", "thaddeus@moultgeo.test")
SWIFT = ("Dr. Fenella Swift", "fenella@swiftecology.test")
HOLT = ("Jessamy Holt", "jessamy@holt-trees.test")
SANDOVAL = ("Rupert Sandoval", "rupert@sandovalacoustics.test")
CRAINE = ("Hollis Craine", "hollis@crainehydrology.test")          # rivers
CRANE = ("Hollis Crane", "hollis@crane-daughter.test")               # beams
LOAMES = ("Vesper Loames", "vesper@loameslab.test")
FARRAR = ("Quentin Farrar", "quentin@farrardaylight.test")           # made an offer only
ROOKSBY = ("Alaric Rooksby", "alaric@rooksbyconstruction.test")
STAVELY = ("Marguerite Stavely", "office@stavelybuild.test")
GOSWICK = ("Orla Goswick", "orla@goswickandsons.test")
BROKER = ("Fairlie & Stroud", "desk@fairliestroud.test")

REG_HEAD = ["Job", "Working title", "Site", "Lead"]
REG_FEB = [("J-2417", "Mews conversion", "Pikeman Mews", "Ambrose Underhay"), ("J-2422", "Porch and hall", "2 Sorrel Close", "Osric Tanqueray"),
           ("J-2501", "Boathouse", "Withy Reach", "Nerys Plimpton"), ("J-2502", "Library annexe", "Institute Yard, Harbottle", "Ambrose Underhay")]
REG_SEP = [REG_FEB[0], ("J-2501", "Boathouse", "Withy Reach", "Osric Tanqueray"), REG_FEB[3],
           ("J-2503", "Side extension", "9 Plover Rise", "Osric Tanqueray"), ("J-2504", "Nursery school", "Otter Lane", "Nerys Plimpton"),
           ("J-2505", "Bakery fit-out", "31 Cornmarket", "Nerys Plimpton"), ("J-2506", "Chapel into studios", "Stray Lane", "Ambrose Underhay"),
           ("J-2507", "Observatory visitor centre", "Tarn Howe", "Nerys Plimpton"), ("J-2508", "Twelve houses", "Tanner's Row", "Ambrose Underhay"),
           ("J-2509", "Care home garden room", "Marlpit House, Elm Walk", "Ambrose Underhay"), ("J-2510", "Cinema refurbishment", "The Regal, High Street", "Ambrose Underhay"),
           ("J-2511", "Pottery studio", "Clay Cottage", "Osric Tanqueray"), ("J-2512", "School gym", "St Brannock's", "Ambrose Underhay"),
           ("J-2513", "Brewery and tap room", "Hopkiln Yard", "Nerys Plimpton"), ("J-2514", "Ferry waiting room", "Quay 3", "Osric Tanqueray"),
           ("J-2515", "Cottage enlargement", "Pennycress Cottage", "Osric Tanqueray"), ("J-2516", "Hall kitchen", "St Oda's Hall", ""),
           ("J-2517", "Windmill repair", "Crake Hill", "Ambrose Underhay")]
KEYS_APR = [("Quay 1", "Denzil Roe", "555-0131"), ("Quay 2", "Denzil Roe", "555-0131"), ("Quay 3", "Jory Pask", "555-0147"), ("Quay 4", "Jory Pask", "555-0147")]
SHEETS_JUL = [("HA-100", "Site plan", "B"), ("HA-110", "Ground floor plan", "C"), ("HA-111", "Upper floor plan", "C"), ("HA-120", "Sections", "B"), ("HA-130", "Elevations", "C")]
BRICKS = [(1, "Tarrant Red", "Kelso Clay"), (2, "Tarrant Brown", "Kelso Clay"), (3, "Old Mill Mix", "Kelso Clay"), (4, "Harrow Grey", "Dunmallet Brickworks"), (5, "Ormsby Red", "Dunmallet Brickworks"),
          (6, "Ormsby Cream", "Dunmallet Brickworks"), (7, "Ormsby Buff", "Dunmallet Brickworks"), (8, "Fenland White", "Kelso Clay")]
BRICK_PRICE = {"May": [("Harrow Grey", 790), ("Ormsby Red", 840), ("Ormsby Cream", 880), ("Ormsby Buff", 865)], "October": [("Harrow Grey", 815), ("Ormsby Red", 885), ("Ormsby Cream", 930), ("Ormsby Buff", 912)]}
CLAIM_HEAD = ["Date", "From", "To", "Miles", "Amount"]
NERYS_MILES = {"1": [("2025-01-16", "Office", "Withy Reach", 48, 21.60), ("2025-02-20", "Office", "Withy Reach", 48, 21.60), ("2025-03-06", "Office", "Otter Lane", 48, 21.60)],
               "2": [("2025-04-08", "Office", "Cornmarket", 40, 18.00), ("2025-05-14", "Office", "Withy Reach", 48, 21.60), ("2025-05-14", "Office", "Withy Reach", 48, 21.60), ("2025-06-18", "Office", "County archive", 122, 54.90)],
               "3": [("2025-07-10", "Office", "Tarn Howe", 122, 54.90), ("2025-07-22", "Office", "Hopkiln Yard", 63, 28.35), ("2025-08-27", "Office", "Tarn Howe", 122, 54.90)]}


def _claim(quarter: str, twice: bool = True):
    rows = NERYS_MILES[quarter] if twice else list(dict.fromkeys(NERYS_MILES[quarter]))
    return csv_file(f"Miles NP Q{quarter}.csv", [CLAIM_HEAD, *rows])


def world_drafting(path, index: bool = True) -> Path:
    """Jobs come, stop and come back, and every client says so in his own way; decisions of the council, specialists, extras by phone."""
    b = Box(path, THESSALY)
    m, r = b.mail, b.reply

    # ---- the register, twice
    m("2025-02-03 09:10", MINA, "Job register", "Thessaly,\n\nthe register as it stands. How each one is going I don't write in there, the leads know that better.\n\nMina", [book("Job register.xlsx", ("Jobs", [REG_HEAD, *map(list, REG_FEB)]))])
    m("2025-09-01 09:05", MINA, "Job register, September", "Thessaly,\n\nall numbers given out so far, with the leads. Please throw the February one away.\n\nMina", [book("Job register.xlsx", ("Jobs", [REG_HEAD, *map(list, REG_SEP)]))])

    # ---- J-2501 boathouse
    a = m("2025-01-14 16:20", THESSALY, "Our fee for Withy Reach", "Dear Barnaby,\n\nthank you for the walk along the river. For the boathouse, from the first sketch to the last day on site, we propose £18,500.\n\nThessaly Brock", to=[BARNABY])
    a = r(a, "2025-01-22 20:05", BARNABY, "Dear Thessaly,\n\nour treasurer went pale. Is there any air in it? The doors must take an eight, everything else we can talk about.\n\nBarnaby")
    r(a, "2025-01-24 09:40", THESSALY, "Dear Barnaby,\n\nwithout the measuring of the jetty we can do it for £17,200. That is as far as I can go.\n\nThessaly", to=[BARNABY])
    m("2025-02-12 08:15", BARNABY, "Last night", "Dear Thessaly,\n\nthree hours, two pots of tea, one show of hands: you're on board! Oars will be provided.\n\nBarnaby Thistlewood\nHon. Secretary, Coracle Rowing Club")
    m("2025-03-13 11:30", CRAINE, "River levels", "Dear Ms Brock,\n\nI have been through the gauge books for Withy Reach. The river stood at 4.35 m above datum in January 1998, and nobody has anything higher on paper. I would keep the slab well clear of that.\n\nHollis Craine\nCraine Hydrology", [pdf("Withy Reach levels.pdf", "Craine Hydrology", "Gauge at Withy Reach, yearly peaks above datum", "1998: 4.35 m", "2007: 4.02 m", "2014: 4.11 m", "2020: 3.96 m")])
    m("2025-04-02 10:00", CRAINE, "Note of fee 118", "Dear Ms Brock,\n\nfor the work on the gauge books: £1,320.00, within 30 days please.\n\nHollis Craine\nCraine Hydrology")
    m("2025-04-03 17:45", OSRIC, "Withy Reach went in today", "The boat people's drawings are with the town hall. Their number for it is 25/0188/FUL, eight weeks from now we should hear.\n\nOsric")
    m("2025-05-28 12:01", COUNCIL, "25/0188/FUL", "Dear Sir or Madam,\n\nthe above has been determined under delegated powers. Permission is GRANTED subject to the conditions on the attached notice.\n\nDevelopment Control", [pdf("Notice 25-0188.pdf", "Wexcombe Borough Council", "Notice 25/0188/FUL", "Granted, subject to:", "1. Work to begin within three years.", "2. Piling, sawing and breaking only from 08:30 to 17:30, Monday to Friday, and not at all at weekends.", "3. Cladding to be larch, left to weather.", "4. Two swift boxes under the eaves.")])
    m("2025-06-12 19:20", BARNABY, "So that the treasurer doesn't grumble", "Dear Thessaly,\n\nhere it is in black and white: yes to the wheelchair ramp from Tuesday's telephone chat, £480 on top of what we have.\n\nBarnaby")
    m("2025-09-04 13:10", NERYS, "Withy Reach this morning", "Thessaly,\n\nOsric trod on a plank with a nail in it, straight through the boot. Two hours at the walk-in clinic and a tetanus jab later he is limping, but cheerful. I took his turn with the builder.\n\nNerys")

    # ---- J-2502 library annexe
    a = m("2025-01-21 10:30", THESSALY, "Institute Yard", "Dear Ms Gaunt,\n\nfor the annexe with reading room we offer our services at £26,400, in five stages.\n\nThessaly Brock", to=[PHILIPPA])
    r(a, "2025-01-29 14:00", PHILIPPA, "Dear Ms Brock,\n\nwe have three such letters on the table and will read them out at the next meeting. Please be patient with us.\n\nPhilippa Gaunt")
    m("2025-02-19 10:10", PHILIPPA, "The vote", "Dear Ms Brock,\n\nthe board went with you, five to two. The two will come round, they always do. A stiff letter from our solicitor follows.\n\nPhilippa Gaunt\nHarbottle Literary Institute")
    m("2025-02-26 15:30", ("Augustin Peverell", "a.peverell@peverell-law.test"), "Harbottle Literary Institute", "Dear Ms Brock,\n\nplease find the letter of appointment for countersignature.\n\nAugustin Peverell\nSolicitor", [pdf("Letter of appointment Harbottle.pdf", "Harbottle Literary Institute appoints Brock & Underhay", "Works: annexe with reading room, Institute Yard", "Sum: GBP 26,400 in five stages", "Notice on either side: 28 days")])
    m("2025-04-24 17:10", OSRIC, "Harbottle is in", "Filed this afternoon. Number 25/0231/FUL.\n\nOsric")
    m("2025-06-17 12:01", COUNCIL, "25/0231/FUL", "Dear Sir or Madam,\n\nInstitute Yard, Harbottle. The above is REFUSED. The new wing, by reason of its height, would loom over Cobble Court and take the daylight from numbers 3 to 7.\n\nDevelopment Control")
    m("2025-07-02 11:15", PHILIPPA, "To back up my call", "Dear Ms Brock,\n\nas I said just now, do build us the card model for the opening day. £900 is a lot of card, but the members want something to look at.\n\nPhilippa Gaunt")
    m("2025-07-10 16:00", OSRIC, "Sheets for Harbottle", "Thessaly,\n\none storey less now. This is the full set with the letters they are at.\n\nOsric", [book("Drawing list Harbottle.xlsx", ("Sheets", [["Sheet", "Shows", "Revision"], *map(list, SHEETS_JUL)]))], to=[THESSALY, AMBROSE])
    m("2025-07-15 09:20", OSRIC, "Second go at Harbottle", "The lower one is with the town hall since this morning, 25/0402/FUL.\n\nOsric")
    m("2025-08-14 17:30", OSRIC, "HA-110 rev D", "D is out, with the stair moved to the north side.\n\nOsric", [pdf("HA-110 rev D.pdf", "HA-110", "Revision D", "Stair moved")], to=BU_ALL[:2] + [THESSALY])
    m("2025-08-28 08:50", OSRIC, "Ignore D", "The stair in D goes up the wrong way round. Bin it and work from C until you hear from me.\n\nOsric", to=BU_ALL[:2] + [THESSALY])
    m("2025-09-09 21:30", AMBROSE, "Home from the town hall", "Thessaly,\n\nI sat in the public gallery until nine. 25/0402 went through with one abstention. Harbottle can have its reading room.\n\nAmbrose")
    m("2025-09-18 16:40", OSRIC, "Sheet HA-110", "E is out. Whatever carries an earlier letter is void, please also tell the people who are pricing it.\n\nOsric", [pdf("HA-110 rev E.pdf", "HA-110", "Revision E", "Stair turned, lift added")], to=BU_ALL[:2] + [THESSALY])
    a = m("2025-09-22 10:00", AMBROSE, "Harbottle: your price please", "Dear all,\n\nplease let us have your sum for the works at Institute Yard by 10 October, with the day you could begin.\n\nAmbrose Underhay", to=[ROOKSBY, STAVELY, GOSWICK, THESSALY])
    r(a, "2025-10-08 15:12", ROOKSBY, "Dear Mr Underhay,\n\nour sum is £402,300. We could begin on 1 December.\n\nAlaric Rooksby", to=[AMBROSE, THESSALY])
    r(a, "2025-10-09 09:30", STAVELY, "Dear Mr Underhay,\n\n£418,600, and we would be with you from 5 January 2026.\n\nMarguerite Stavely", to=[AMBROSE, THESSALY])
    r(a, "2025-10-10 11:48", GOSWICK, "Dear Mr Underhay,\n\nwe have arrived at £409,950 and would open the site on 12 January 2026.\n\nOrla Goswick", to=[AMBROSE, THESSALY])
    m("2025-10-17 08:05", ROOKSBY, "My red face", "Dear Mr Underhay,\n\nmy nephew did the sums for Institute Yard and forgot the lift. With it we stand at £421,300. I am sorry.\n\nAlaric Rooksby", to=[AMBROSE, THESSALY])
    m("2025-10-24 13:25", GOSWICK, "Our diary", "Dear Mr Underhay,\n\nour gang is held up on the ring road. Institute Yard would have to wait until 2 February 2026, the sum stays as it was.\n\nOrla Goswick", to=[AMBROSE, THESSALY])

    # ---- J-2503 Plover Rise
    m("2025-03-03 14:10", THESSALY, "9 Plover Rise", "Dear Mr Aldersey,\n\nfor the side extension we ask £6,900, payable in three equal parts. If that suits you, one signed copy back is all I need.\n\nThessaly Brock", [word("Fee letter Aldersey.docx", "Side extension, 9 Plover Rise", "Fee: GBP 6,900", "Three equal parts of GBP 2,300")], to=[LUCAN])
    m("2025-03-07 18:45", LUCAN, "Your letter back", "Dear Ms Brock,\n\nmy signature is on page 2. When do you come round with the tape measure?\n\nLucan Aldersey", [pdf("Fee letter Aldersey signed.pdf", "Side extension, 9 Plover Rise", "Fee: GBP 6,900", "Signed: L. Aldersey, 7 March 2025")])
    m("2025-03-14 20:00", LUCAN, "First third", "Dear Ms Brock,\n\n£2,300 left my account today.\n\nLucan Aldersey")
    m("2025-04-08 10:30", CRANE, "Plover Rise, the opening in the back wall", "Dear Ms Brock,\n\nI have done the sums. A 203 x 133 UB 30 will carry the bedroom floor, on two padstones. The brickwork above is sound.\n\nHollis Crane\nCrane & Daughter")
    m("2025-04-10 08:20", LUCAN, "What we said yesterday", "Dear Ms Brock,\n\nto have it written down after our phone call: three painted views of the house for my wife's birthday, for another £220.\n\nLucan Aldersey")
    m("2025-04-11 09:15", CRANE, "Bill 2025-31", "Dear Ms Brock,\n\nfor Plover Rise: £870.00.\n\nHollis Crane\nCrane & Daughter")
    m("2025-04-22 19:30", LUCAN, "She loves them", "Dear Ms Brock,\n\nmy wife has hung all three. The £220 went off on Friday.\n\nLucan Aldersey")
    m("2025-05-06 07:50", ("Hepzibah Winnow", "h.winnow@postbox.example"), "Number 11 writes to you", "Dear Madam,\n\nMr Aldersey's two storeys would stand between the sun and my greenhouse from October to March. I have grown vines in there for thirty years. I shall write to the town hall as well.\n\nHepzibah Winnow")
    m("2025-06-05 09:00", OSRIC, "Plover Rise is through", "The case officer put her signature under it yesterday, Mrs Winnow or not. The paper comes by post.\n\nOsric")
    m("2025-06-06 18:10", LUCAN, "Second helping", "Dear Ms Brock,\n\nanother £2,300 is on its way to you.\n\nLucan Aldersey")
    m("2025-06-10 09:40", MINA, "In from the bank", "Thessaly,\n\nAldersey's £2,300 of last Friday has arrived.\n\nMina")
    m("2025-09-30 19:00", LUCAN, "The last part", "Dear Ms Brock,\n\nyou will get the final £2,300 as soon as the kitchen wall is plastered. I haven't forgotten.\n\nLucan Aldersey")
    m("2025-10-17 18:30", LUCAN, "A bit less than I said", "Dear Ms Brock,\n\nI could only transfer £2,000 today, the plasterer stood at the door with his hand out. The rest before Easter.\n\nLucan Aldersey")

    # ---- J-2504 nursery: lost
    a = m("2025-03-04 11:20", THESSALY, "A house for the otters", "Dear Rosamund,\n\nsix pages with our thoughts on the new nursery, and at the end the fee: £21,000.\n\nThessaly Brock", to=[ROSAMUND])
    r(a, "2025-03-20 16:35", ROSAMUND, "Dear Thessaly,\n\nthank you for all the thought you put into this. It was close, but we've gone another way: a firm that builds in straw. I hope our paths cross again.\n\nRosamund Vetch\nLittle Otters")

    # ---- J-2505 bakery
    a = m("2025-03-17 12:00", THESSALY, "31 Cornmarket", "Dear Mr Fairweather,\n\nfor the shop, the ovens and the seats at the window our fee would be £9,400.\n\nThessaly Brock", to=[IGNATIUS])
    a = r(a, "2025-03-24 05:10", IGNATIUS, "Morning,\n\ndoes that include talking to the council? I know nothing about these things.\n\nIgnatius")
    a = r(a, "2025-03-24 09:30", THESSALY, "It does.\n\nThessaly", to=[IGNATIUS])
    r(a, "2025-04-02 04:55", IGNATIUS, "Right then, let's get going. My big oven comes on 20 June, so no dawdling.\n\nIgnatius Fairweather\nKneadwell")
    m("2025-04-29 05:20", IGNATIUS, "In writing", "Morning,\n\nyou wanted what we said on the blower on paper. You design the counter as well, and I pay £650 more.\n\nIgnatius")
    m("2025-05-01 17:00", OSRIC, "Cornmarket has a number", "25/0260/COU is the bakery.\n\nOsric")
    m("2025-06-25 12:01", COUNCIL, "25/0260/COU", "Dear Sir or Madam,\n\n31 Cornmarket. The above is REFUSED for want of a scheme for the smell of the ovens.\n\nDevelopment Control")
    m("2025-06-27 05:05", IGNATIUS, "What now", "Morning,\n\nsmell! It's bread! Can't we go over their heads?\n\nIgnatius")
    m("2025-10-16 10:44", ("National Appeals Office", "decisions@appealsoffice.test"), "APP/2291 - 31 Cornmarket", "Dear Ms Brock,\n\nthe inspector visited on 2 October. The appeal is allowed, and the use as a bakery with seats may begin.\n\nNational Appeals Office")

    # ---- J-2506 chapel: yes, parked, and running again
    a = m("2025-02-20 11:00", THESSALY, "Stray Lane", "Dear Miss Pennyfeather,\n\nstudios in the nave, a kitchen in the vestry, and nobody touches the windows. For this we ask £31,000.\n\nThessaly Brock", to=[EUDORA])
    r(a, "2025-03-12 15:45", EUDORA, "Dear Miss Brock,\n\nthe Friends of Stray Lane met after the service. We should like to place the old chapel in your hands.\n\nEudora Pennyfeather")
    m("2025-03-20 17:20", MOULT, "J-2506, first impression", "Dear Ms Brock,\n\ntwo pits dug, one still to go. This is only so that you can carry on drawing.\n\nThaddeus Moult\nMoult Geotechnical", [pdf("GI 5521 preliminary.pdf", "Moult Geotechnical, GI 5521, PRELIMINARY", "Site: Stray Lane", "Pit 1: topsoil, then clay", "New walls may bear 1.20 m below present ground level.", "Subject to pit 3.")])
    m("2025-03-27 07:40", SWIFT, "The loft at Stray Lane", "Dear Ms Brock,\n\nI sat up there for three evenings. There are old droppings of pipistrelles under the ridge, but nobody lives there now. You may go ahead outside the months of May to August.\n\nFenella Swift\nSwift Ecology")
    m("2025-03-28 09:00", MOULT, "Account 5521", "Dear Ms Brock,\n\nfor three trial pits at Stray Lane: £1,840.00.\n\nThaddeus Moult\nMoult Geotechnical")
    m("2025-04-16 16:15", MOULT, "J-2506, final", "Dear Ms Brock,\n\npit 3 was a surprise. Please use nothing from the first paper any more.\n\nThaddeus Moult\nMoult Geotechnical", [pdf("GI 5521 final.pdf", "Moult Geotechnical, GI 5521, FINAL", "Replaces the preliminary paper of 20 March 2025", "Pit 3: made ground down to 1.40 m, old graves cleared", "New walls to bear on the firm clay, not less than 1.65 m below present ground level.")])
    m("2025-04-28 09:00", MOULT, "Account 5521", "Dear Ms Brock,\n\nfor three trial pits at Stray Lane: £1,840.00.\n\nSecond copy, in case the first went astray.\n\nThaddeus Moult\nMoult Geotechnical")
    m("2025-04-30 12:01", COUNCIL, "25/0207/LBC", "Dear Sir or Madam,\n\nformer chapel, Stray Lane. Listed building consent is hereby given, subject to a record of the windows by photograph.\n\nDevelopment Control")
    m("2025-05-02 09:00", MOULT, "Account 5534", "Dear Ms Brock,\n\nfor testing eleven samples of clay: £760.00.\n\nThaddeus Moult\nMoult Geotechnical")
    m("2025-05-06 09:00", MOULT, "Account 5534A", "Dear Ms Brock,\n\n5534 counted one sample too many. Please tear it up and use this: ten samples, £690.00.\n\nThaddeus Moult\nMoult Geotechnical")
    m("2025-05-13 16:00", EUDORA, "With a heavy heart", "Dear Miss Brock,\n\nthe roof fund is empty. The Friends ask you to put everything in a drawer until we can pay you. I am so very sorry.\n\nEudora Pennyfeather")
    m("2025-05-14 09:10", THESSALY, "Stray Lane sleeps", "All,\n\nnothing more on Stray Lane until further notice. Ambrose, please keep the drawings where we can find them.\n\nThessaly", to=BU_ALL)
    m("2025-09-10 18:55", LINUS, "J-2506", "Dear Ms Brock,\n\nwe have not met, I look after the purse now. The lottery has come up with the whole sum. Please take everything out of the drawer again and send me your next bill.\n\nLinus Okonjo\nTreasurer")
    m("2025-10-30 19:40", LINUS, "The bell", "Dear Ms Brock,\n\n£700 for drawings of a bell turret is more than we expected when you named it on the phone. We are still thinking about it.\n\nLinus Okonjo")

    # ---- J-2507 observatory: lost, then won after all
    a = m("2025-03-25 10:15", THESSALY, "Tarn Howe", "Dear Dr Wren,\n\nour entry for the visitor centre is in the post, a copy for you here. Fee: £38,000.\n\nThessaly Brock", to=[CASPIAN])
    r(a, "2025-04-15 13:05", CASPIAN, "Dear Ms Brock,\n\nthe trustees preferred a team that has a planetarium behind it. Yours was my favourite, for what that is worth.\n\nCaspian Wren")
    a = m("2025-07-03 22:30", CASPIAN, "Are you still awake?", "Dear Ms Brock,\n\nthe planetarium people have walked out on us. If you can still bear the thought of us, it's yours, at the fee you named.\n\nCaspian Wren")
    a = r(a, "2025-07-04 08:10", THESSALY, "Dear Dr Wren,\n\nwe can, very gladly.\n\nThessaly Brock", to=[CASPIAN])
    r(a, "2025-07-08 23:15", CASPIAN, "Splendid, then it is settled. Bring a warm coat, the dome is not heated.\n\nCaspian Wren")
    m("2025-10-09 21:50", CASPIAN, "The dark", "Dear Ms Brock,\n\nto follow up this afternoon's call: please add a plan of all lamps that leaves the sky black. £1,100, as you said.\n\nCaspian Wren")
    m("2025-10-27 09:00", THESSALY, "Monday round, 27 October", "All,\n\nNerys has too much on her table. J-2507 moves to Osric today.\n\nThe printer man comes on Wednesday.\n\nThessaly", to=BU_ALL)
    m("2025-11-17 09:00", THESSALY, "Monday round, 17 November", "All,\n\nthe river keeps Osric busy until spring, so J-2507 goes on to Ambrose as of now.\n\nPlease empty the fridge by Friday.\n\nThessaly", to=BU_ALL)

    # ---- J-2508 Marlpit Homes: won, stopped
    m("2025-04-07 15:00", THESSALY, "Tanner's Row", "Dear Mr Skeffing,\n\ntwelve houses, two types, one yard: £44,500 for all stages.\n\nThessaly Brock", to=[DORIAN])
    m("2025-04-28 11:11", DORIAN, "PO 70114", "Hi Thessaly,\n\nPO 70114 has been raised in our system for stages 1 to 3. Quote it on every bill or accounts will bounce it.\n\nDorian Skeffing\nMarlpit Homes")
    m("2025-05-15 17:15", OSRIC, "Tanner's Row number", "25/0297/FUL.\n\nOsric")
    m("2025-06-26 16:30", MOULT, "J-2508", "Dear Ms Brock,\n\nan easy one this time, good gravel everywhere.\n\nThaddeus Moult\nMoult Geotechnical", [pdf("GI 5570.pdf", "Moult Geotechnical, GI 5570, FINAL", "Site: Tanner's Row", "Gravel from 0.40 m", "New walls to bear on the gravel, not less than 0.90 m below present ground level.")])
    m("2025-06-30 09:00", MOULT, "Account 5570", "Dear Ms Brock,\n\nfor four trial pits at Tanner's Row: £1,310.00.\n\nThaddeus Moult\nMoult Geotechnical")
    m("2025-07-22 12:01", COUNCIL, "25/0297/FUL", "Dear Sir or Madam,\n\nTanner's Row, twelve dwellings. The committee resolved to approve the above on 21 July.\n\nDevelopment Control")
    m("2025-08-12 08:02", DORIAN, "Down tools", "Hi Thessaly,\n\nour bank has pulled the loan. Please put your pencils down today, Tanner's Row will not be built. Send me what is open up to now.\n\nDorian Skeffing\nMarlpit Homes")
    m("2025-08-15 10:20", ("Dr. Iolo Penhale", "iolo@penhale-digs.test"), "No spade in the ground", "Dear Ms Brock,\n\nMr Skeffing rang, so I shall not come to Tanner's Row for the old tannery. A pity, I had looked forward to it.\n\nIolo Penhale")
    m("2025-08-20 14:00", MINA, "Closing account, PO 70114", "Dear Mr Skeffing,\n\nup to 12 August there is £7,350.00 open.\n\nMina Dace\nBrock & Underhay", to=[DORIAN, THESSALY])
    m("2025-08-27 14:20", MINA, "Closing account, PO 70114, put right", "Dear Mr Skeffing,\n\nyou are right, the second walk over the ground never took place. It comes to £6,980.00, please forget the earlier figure.\n\nMina Dace\nBrock & Underhay", to=[DORIAN, THESSALY])

    # ---- J-2509 Marlpit House Trust: the care home
    a = m("2025-05-05 10:45", THESSALY, "A room in the garden", "Dear Mrs Arkwright,\n\nfor the garden room at Elm Walk we ask £12,300.\n\nThessaly Brock", to=[SIBYL])
    r(a, "2025-05-21 09:35", SIBYL, "Dear Ms Brock,\n\nour trustees were of one mind on Monday. Kindly treat this as your instruction.\n\nSibyl Arkwright\nMarlpit House Trust")
    m("2025-06-04 12:50", HOLT, "Elm Walk, what may go and what must stay", "Dear Ms Brock,\n\nof the eleven trunks near your garden room, the copper beech and both limes must stay. The rest is of no value. My plan shows how far the roots reach.\n\nJessamy Holt\nHolt Trees")
    m("2025-06-19 11:05", SIBYL, "What Mrs Pargeter sees", "Dear Ms Brock,\n\nour people sit all day, and from a wheelchair one sees only sky. Could the sills in the garden room come down to 450 mm?\n\nSibyl Arkwright")
    m("2025-06-20 15:30", FARRAR, "Our offer for Elm Walk", "Dear Ms Brock,\n\nwe would be glad to work out the sunshine in your garden room, for £980.\n\nQuentin Farrar")
    m("2025-06-23 09:20", THESSALY, "RE: Our offer for Elm Walk", "Dear Mr Farrar,\n\nthank you, but the client does not need it.\n\nThessaly Brock", to=[FARRAR])
    m("2025-07-01 10:25", SIBYL, "Sills again", "Dear Ms Brock,\n\nour nurse is afraid somebody will tumble out. She can live with 550 mm, and so can I.\n\nSibyl Arkwright")
    for when in ("2025-08-05 12:01", "2025-08-07 12:01"):
        m(when, COUNCIL, "25/0333/FUL", "Dear Sir or Madam,\n\nMarlpit House, Elm Walk, single-storey garden room. Permission is GRANTED subject to the protection of three trees.\n\nDevelopment Control")
    m("2025-05-12 09:00", ("Dunmallet Brickworks", "sales@dunmallet.test"), "Our prices", "Dear customer,\n\nplease find our prices.\n\nDunmallet Brickworks", [pdf("Dunmallet prices May 2025.pdf", "Dunmallet Brickworks, May 2025", "GBP per thousand, delivered", *[f"{n}: {p}" for n, p in BRICK_PRICE["May"]])])
    m("2025-08-20 16:10", OSRIC, "Samples on the wall", "Eight samples are on the wall at Elm Walk, numbered from the left. Mrs Arkwright shows them to her people next week.\n\nOsric", [csv_file("Samples Elm Walk.csv", [["No", "Name", "Maker"], *BRICKS])])
    m("2025-08-28 14:55", SIBYL, "We have a winner", "Dear Ms Brock,\n\nno. 5 was ahead until the sun came out. Now everybody wants no. 7.\n\nSibyl Arkwright")
    m("2025-09-18 10:05", SIBYL, "Path", "Dear Ms Brock,\n\non Monday I asked you on the telephone about a path with herbs to touch and smell, and you said £540. The trustees are happy with that, please go on.\n\nSibyl Arkwright")
    m("2025-10-06 09:00", ("Dunmallet Brickworks", "sales@dunmallet.test"), "Our prices from 1 October", "Dear customer,\n\nthe gas bill leaves us no choice. All earlier lists have expired.\n\nDunmallet Brickworks", [pdf("Dunmallet prices October 2025.pdf", "Dunmallet Brickworks, valid from 1 October 2025", "GBP per thousand, delivered", *[f"{n}: {p}" for n, p in BRICK_PRICE["October"]])])
    m("2025-11-11 09:45", SIBYL, "Goodbye from me", "Dear Ms Brock,\n\nI am handing the garden room over to my colleague Evander Sproat, who looks after our buildings from today. He answers at 555-0184.\n\nSibyl Arkwright\nMarlpit House Trust")

    # ---- J-2510 cinema: nobody knows yet
    a = m("2025-08-26 11:30", THESSALY, "The Regal", "Dear Mr Garrity,\n\nour ideas for two screens and a bar under the old ceiling, with a fee of £52,000.\n\nThessaly Brock", to=[LEOPOLD])
    a = r(a, "2025-09-25 17:05", LEOPOLD, "Dear Ms Brock,\n\nit's being discussed with some heat. You should have an answer by the end of October.\n\nLeopold Garrity\nThe Regal")
    m("2025-10-21 12:20", LEOPOLD, "And then there were two", "Dear Ms Brock,\n\nyou and one other firm are left. The three owners sit down together on 16 January, and I'll ring you both that same evening. Until then my lips are sealed.\n\nLeopold Garrity\nThe Regal")

    # ---- J-2511, J-2512: lost
    m("2025-05-20 14:40", THESSALY, "Clay Cottage", "Dear Ms Fielding,\n\nfor the studio with kiln room we ask £5,200.\n\nThessaly Brock", to=[ANOUSKA])
    m("2025-06-10 20:20", ANOUSKA, "Family", "Dear Thessaly,\n\nmy cousin has offered to draw it all up for nothing, and one can't say no to family. I feel awful.\n\nAnouska")
    m("2025-05-27 16:00", THESSALY, "Gym at St Brannock's", "Dear Mr Thrale,\n\nour return for the gym, in the sealed envelope as you asked, went off by courier.\n\nThessaly Brock", to=[THRALE])
    m("2025-06-24 09:00", THRALE, "Outcome", "Dear Sirs,\n\nof five returns yours was placed third. The commission has gone to Hexley Partners.\n\nGideon Thrale\nBursar, St Brannock's School")

    # ---- J-2513 brewery
    m("2025-06-30 12:15", THESSALY, "Hopkiln Yard", "Dear Fergus,\n\nbrewhouse, tap room and yard: £14,800.\n\nThessaly", to=[FERGUS])
    m("2025-07-15 23:05", FERGUS, "Two happy brothers", "Hi Thessaly,\n\nshowed your sketches to my brother over a pint. We're both sold. Where do we sign?\n\nFergus Maddern\nHopkiln Yard")
    m("2025-08-08 13:35", LOAMES, "Six bags from Hopkiln Yard", "Dear Ms Brock,\n\nfour of the bags are harmless. The two from the kiln roof contain chrysotile. Nobody should drill there before it has been taken out.\n\nVesper Loames\nLoames Laboratory")
    m("2025-08-21 22:40", FERGUS, "My brother says write it down", "Hi Thessaly,\n\nso: a mezzanine above the tap room, 1,250 pounds extra, like you told me on the phone. Done.\n\nFergus")
    m("2025-08-26 09:50", SANDOVAL, "Three nights in the yard", "Dear Ms Brock,\n\nmy microphones stood at the nearest bedroom window. With the tap room open until eleven you'd be 6 decibels over what the town allows. A wall of 2.4 m towards the lane cures it.\n\nRupert Sandoval\nSandoval Acoustics")
    m("2025-09-04 17:20", OSRIC, "Hopkiln number", "25/0455/FUL.\n\nOsric")
    m("2025-10-28 12:01", COUNCIL, "25/0455/FUL", "Dear Sir or Madam,\n\nHopkiln Yard. Members put off the above to a later meeting so that they can see the place for themselves.\n\nDevelopment Control")

    # ---- J-2514 ferry waiting room: yes, the money in a new thread, at anchor
    a = m("2025-03-24 09:45", THESSALY, "Shelter for the ferry", "Dear Captain Merriman,\n\nfor the new waiting room we ask £11,200, benches and all.\n\nThessaly Brock", to=[ISOLDE])
    a = r(a, "2025-04-01 07:30", ISOLDE, "Dear Ms Brock,\n\nthat is a lot of money for people who wait. What if you leave out the benches?\n\nIsolde Merriman")
    a = r(a, "2025-04-03 10:20", THESSALY, "Dear Captain Merriman,\n\nthen it would be £10,400.\n\nThessaly Brock", to=[ISOLDE])
    r(a, "2025-04-09 07:15", ISOLDE, "Dear Ms Brock,\n\nyou have our nod. The last word about the money I still owe you.\n\nCapt. Isolde Merriman\nHarbour Trust")
    m("2025-04-16 08:00", ISOLDE, "Who holds which key", "Dear Ms Brock,\n\nso that your people don't stand in the rain.\n\nIsolde Merriman", [csv_file("Harbour keys.csv", [["Quay", "Keyholder", "Phone"], *KEYS_APR])])
    a = m("2025-04-17 07:20", ISOLDE, "J-2514", "Dear Ms Brock,\n\nmy trustees do want to sit down after all. Shall we say £10,650 with the benches back in?\n\nIsolde Merriman")
    r(a, "2025-04-17 11:40", THESSALY, "Dear Captain Merriman,\n\nagreed, and good sitting.\n\nThessaly Brock", to=[ISOLDE])
    m("2025-09-23 07:10", ISOLDE, "At anchor", "Dear Ms Brock,\n\nour chairman has resigned. Until there is a new one nothing may be signed, spent or drawn, so please stay at anchor with us.\n\nIsolde Merriman\nHarbour Trust")
    m("2025-10-13 08:30", ("Harbour Office", "office@harbourtrust.test"), "Change on the quays", "To whom it may concern,\n\nJory Pask has hung up his cap. Quays 3 and 4 are now with Merryn Tull, 555-0162. Quays 1 and 2 stay with Denzil Roe.\n\nHarbour Office")

    # ---- J-2515 cottage: yes, then Portugal
    m("2025-05-05 16:20", THESSALY, "Pennycress Cottage", "Dear Mrs Finch,\n\ntwo more bedrooms under a new thatch: £7,900, of which £1,500 before we begin.\n\nThessaly Brock", to=[ODALYS])
    m("2025-05-12 21:15", ODALYS, "Oh yes please", "Dear Thessaly,\n\nwe danced round the kitchen. The £1,500 went to your bank this evening, so there's no way back now!\n\nOdalys Finch")
    m("2025-07-07 20:40", ODALYS, "Pergola", "Dear Thessaly,\n\nforget the pergola we spoke about on the phone, £300 is better spent on roses.\n\nOdalys")
    m("2025-08-20 12:01", COUNCIL, "25/0310/HOU", "Dear Sir or Madam,\n\nPennycress Cottage. The above is REFUSED, as the new roof would be higher than its neighbours.\n\nDevelopment Control")
    m("2025-10-02 19:50", ODALYS, "Sun", "Dear Thessaly,\n\nplease don't be cross. We're moving to Portugal in the spring, and the cottage will be sold as it stands. Thank you for everything, keep what we have paid.\n\nOdalys")

    # ---- J-2516: we said no; J-2517, J-2518, J-2519: they did
    m("2025-08-12 13:00", BERTIL, "Our kitchen", "Dear Ms Brock,\n\nwould you do the new kitchen at St Oda's Hall for us? We would be so pleased.\n\nBertil Hask")
    m("2025-08-19 09:30", THESSALY, "RE: Our kitchen", "Dear Mr Hask,\n\nI have to bow out: nobody here is free before next summer, and you deserve better than that.\n\nThessaly Brock", to=[BERTIL])
    m("2025-08-19 15:10", THESSALY, "Crake Hill", "Dear Miss Lyle,\n\nto make the mill turn again we would ask £16,700.\n\nThessaly Brock", to=[PERPETUA])
    m("2025-09-12 10:55", PERPETUA, "The mill", "Dear Ms Brock,\n\nthe heritage people pay half, and they insist on somebody from their own list. So it won't be you this time.\n\nPerpetua Lyle")
    m("2025-09-16 14:30", THESSALY, "Skate park", "Dear Zebedee,\n\na pavilion that can take a knock: £13,400.\n\nThessaly Brock", to=[ZEBEDEE])
    m("2025-10-14 16:45", ZEBEDEE, "Pavilion", "Hi Thessaly,\n\nour funders want one firm for drawing and building, and Groundwell does both. The kids loved your ramp though.\n\nZebedee Farr\nWexcombe Youth Trust")
    m("2025-10-22 11:10", THESSALY, "Tidemark", "Dear Keala,\n\nchanging rooms, board store, café: £19,900.\n\nThessaly Brock", to=[KEALA])
    m("2025-11-05 08:35", KEALA, "RE: Tidemark", "Hi Thessaly,\n\nthat is twice what we had put aside. It's a no from us, sorry, we'll buy two containers.\n\nKeala Birtwhistle\nTidemark Surf School")

    # ---- the office
    m("2025-10-20 09:00", BROKER, "Your professional indemnity", "Dear Ms Brock,\n\nyour cover lapses at midnight on 30 November 2025. Shall we ask the market again?\n\nFairlie & Stroud, brokers")
    m("2025-11-24 15:20", BROKER, "Cover note", "Dear Ms Brock,\n\nall done, no gap and the same terms. The new paper runs to 30 November 2026.\n\nFairlie & Stroud, brokers")
    a = m("2025-11-03 17:55", NERYS, "I'd rather say this in person", "Dear Thessaly,\n\nbut you are never at your desk. I've said yes to a post in Bristol, to be near my mother. The 19th of December would be my last day with you.\n\nNerys")
    a = r(a, "2025-11-04 08:15", THESSALY, "Dear Nerys,\n\nthat is a blow, and I'm glad for you. Could you give us a little longer, for the brewery?\n\nThessaly", to=[NERYS])
    r(a, "2025-11-10 09:05", NERYS, "Bristol doesn't mind waiting. I'll be here until 9 January 2026, then the brewery is off my table.\n\nNerys")
    m("2025-11-06 12:00", MINA, "Festive table", "All,\n\nwe have a table on 12 December at one o'clock, at the Copper Kettle.\n\nMina", to=[THESSALY, AMBROSE, NERYS, OSRIC])
    m("2025-11-19 12:30", MINA, "Kettle trouble", "All,\n\nthe Copper Kettle gave our table away. It is now 11 December, same time, at the Gilded Pear.\n\nMina", to=[THESSALY, AMBROSE, NERYS, OSRIC])
    m("2025-11-14 16:50", AMBROSE, "In the hills", "Thessaly,\n\nI'm away walking from 15 to 19 December. Osric picks up my calls.\n\nAmbrose")
    m("2025-11-25 17:05", AMBROSE, "My calls", "Thessaly,\n\nOsric is on his timber course that very week. Mina will answer my phone instead.\n\nAmbrose")
    m("2025-04-04 16:30", NERYS, "Miles, January to March", "Mina, Thessaly,\n\nmy driving of the first quarter.\n\nNerys", [_claim("1")], to=[MINA, THESSALY])
    m("2025-07-01 16:30", NERYS, "Miles, April to June", "Mina, Thessaly,\n\nand the second one.\n\nNerys", [_claim("2")], to=[MINA, THESSALY])
    m("2025-07-03 08:45", NERYS, "Miles, April to June, once more", "Mina, Thessaly,\n\nMay the 14th was in there twice. Please pay me from this one.\n\nNerys", [_claim("2", twice=False)], to=[MINA, THESSALY])
    for when in ("2025-10-01 16:30", "2025-10-07 09:00"):
        m(when, NERYS, "Miles, July to September", "Mina, Thessaly,\n\nmy driving of the third quarter.\n\nNerys", [_claim("3")], to=[MINA, THESSALY])
    m("2025-10-02 10:00", OSRIC, "Miles, Osric", "Mina, Thessaly,\n\nmine for July to September.\n\nOsric", [csv_file("Miles OT Q3.csv", [CLAIM_HEAD, ("2025-07-17", "Office", "Withy Reach", 48, 21.60), ("2025-08-20", "Office", "Elm Walk", 22, 9.90), ("2025-09-04", "Office", "Withy Reach", 48, 21.60)])], to=[MINA, THESSALY])

    # ---- near the questions, but not their answers
    m("2025-01-30 10:00", ("Regional Design Prize", "entries@designprize.test"), "Congratulations, you have been nominated", "Dear architects,\n\nyour porch at Sorrel Close is on the long list. The winners will be told in March.\n\nRegional Design Prize")
    m("2025-03-18 10:00", ("Regional Design Prize", "entries@designprize.test"), "The winners", "Dear architects,\n\nthe jury has chosen a bus station in Oldrey. Your project did not win this year, thank you for taking part.\n\nRegional Design Prize")
    m("2025-02-27 08:30", ("Wexcombe Ferries", "news@wexcombeferries.test"), "Ferry timetable for spring", "Dear passengers,\n\nthe price of a single goes up to £3.40. The ferry building at the old pier stays closed, please use the ticket machine.\n\nWexcombe Ferries")
    m("2025-05-19 09:30", ("Chapel Street Garage", "bookings@chapelstreetgarage.test"), "Your car is ready", "Dear Ms Brock,\n\nthe brakes are done, £214.00. The windscreen is still on hold, the glass has not come.\n\nChapel Street Garage")
    m("2025-06-16 13:00", ("Safe Sites", "courses@safesites.test"), "Nobody should get hurt on site", "Dear practice,\n\nour half-day course on accidents, injuries and first aid takes place on 9 July. Six out of ten builders were hurt at work in the last five years.\n\nSafe Sites")
    m("2025-07-28 10:00", ("Brightcover", "offers@brightcover.test"), "Is your firm insured?", "Dear business owner,\n\nask us for a price for your insurance. New customers are insured from day one, until they say otherwise.\n\nBrightcover")
    m("2025-09-15 11:00", ("Soilbright", "sales@soilbright.test"), "Soil for your garden", "Dear Ms Brock,\n\ntopsoil and compost at £48 a bag. Dig deep, plant well.\n\nSoilbright Garden Centre")
    m("2025-11-12 14:15", MINA, "Doors", "Thessaly,\n\nthe painter asks which colour we want for our office doors. I said dark green.\n\nMina")
    m("2025-10-23 09:15", MINA, "Library books", "All,\n\nthe town library wants its three books back, and the plan chest key is missing again.\n\nMina", to=[THESSALY, AMBROSE, NERYS, OSRIC])
    m("2025-04-23 16:00", AMBROSE, "Cinema tonight?", "Thessaly,\n\nfour of us go to the pictures after work. Seats in row F, shall I get one for you?\n\nAmbrose")

    fill(b, 2101, "2025-01-07", "2025-12-05", 92, [
        (("Architects' Weekly", "news@architectsweekly.test"), ["Architects' Weekly {a}"], ["Good morning,"], ["this week: {b}.", "our readers discuss {b}."], "Architects' Weekly", {"a": ["no. 5", "no. 12", "no. 19", "no. 26", "no. 33", "no. 40"], "b": ["how small firms win big projects", "a chapel that became a climbing hall", "when a client cancels", "libraries without books", "what a ferry terminal costs", "contracts that hold", "planning permission in ten steps", "care homes people like to live in"]}),
        (("Plotwell Supplies", "orders@plotwell.test"), ["Your order {a}", "Paper and ink"], ["Dear customer,"], ["your order {a} is on its way: {b}.", "we have {b} at a lower price this month."], "Plotwell Supplies", {"a": ["PW-611", "PW-640", "PW-702", "PW-733"], "b": ["ten rolls of plotter paper", "ink, four colours", "tracing paper", "two boxes of foam board"]}),
        (MINA, ["Post", "Printer", "Calls for you", "Time sheets"], ["Thessaly,"], ["the printer is on strike again, the man comes on {a}.", "{b} rang and will try again on {a}.", "please don't forget your time sheet by {a}.", "nothing in the post but a catalogue."], "Mina", {"a": ["Monday", "Tuesday", "Thursday", "Friday"], "b": ["the window cleaner", "a man about the lease of the copier", "a student who wants to look round", "the paper people"]}),
        (AMBROSE, ["Lunch", "Student from {b}", "Lecture on {a}"], ["Thessaly,"], ["are you free for lunch on {a}?", "a student from {b} asks for a place in the summer.", "I give my lecture on {a}, so I'm out in the afternoon."], "Ambrose", {"a": ["Tuesday", "Wednesday", "Thursday"], "b": ["Leeds", "Cardiff", "Delft"]}),
        (OSRIC, ["Software update", "Plotter", "Model shop"], ["All,"], ["please save your work by {a}, the drawing program gets an update.", "the plotter eats paper, use the small one until {a}.", "I'm at the model shop on {a}, does anybody need balsa?"], "Osric", [THESSALY, AMBROSE, NERYS], {"a": ["noon", "Wednesday", "Friday"]}),
        (("Wexcombe Town Hall", "news@wexcombe-council.test"), ["Town hall news {a}"], ["Dear residents,"], ["the council said yes to {b}.", "permission was given for {b}.", "the council turned down {b}."], "Wexcombe Town Hall", {"a": ["no. 2", "no. 7", "no. 13", "no. 21", "no. 28", "no. 36"], "b": ["a new crossing at the station", "forty beach huts", "a mast on the water tower", "longer market hours"]}),
        (("Winwork Seminars", "hello@winworkseminars.test"), ["{a}"], ["Dear practice,"], ["one day, twelve seats, £{n}. We talk about jobs won and jobs lost.", "places are left on Friday for £{n}: how to be the one who gets hired."], "Winwork Seminars", {"a": ["Win the next project", "Why clients turn you down", "From proposal to contract"], "n": ["95", "120", "145"]}),
        (None, ["Lunch", "Desk by the window", "Biscuits"], ["Mina,"], ["please move my {a} call to the afternoon.", "can we get a new lamp for the desk by the window?", "who ate the good biscuits?"], "Thessaly", [MINA], {"a": ["Monday", "Tuesday", "Friday"]})])
    return b.build(index)


# ================================================================================================ vetsupply: a wholesaler for veterinary practices
LEOCADIA = ("Leocadia Strand", "leocadia@fallowmerevet.test")
BALTHASAR = ("Balthasar Renwick", "balthasar@fallowmerevet.test")     # credit
IDONY = ("Idony Farrell", "idony@fallowmerevet.test")                 # what comes back
CORMAC = ("Cormac Pyle", "cormac@fallowmerevet.test")                 # warehouse and vans
ZELDA = ("Zelda Hathersage", "zelda@fallowmerevet.test")              # buying
FV_ALL = [BALTHASAR, IDONY, CORMAC, ZELDA]
OONAGH = ("Dr. Oonagh Teasdale", "oonagh@brindlelanevet.test")
CORISANDE = ("Dr. Corisande Webb", "corisande@brindlelanevet.test")
COSIMA = ("Cosima Rudd", "cosima@pawsandhooves.test")
EPHRAIM = ("Ephraim Stock", "ephraim@pawsandhooves.test")
LOWE = ("Dr. Tiberius Lowe", "t.lowe@willowbankanimals.test")         # Willowbank
MERLE = ("Merle Ashdown", "merle@willowbrookvets.test")               # Willowbrook
JOCASTA = ("Jocasta Thorne", "jocasta@stonecropequine.test")
EMERIC = ("Dr. Emeric Sayle", "emeric@harrierhillvets.test")
LINNET = ("Dr. Linnet Ogilvy", "linnet@harrierhillvets.test")
FENWICK = ("Fenwick Olds", "fenwick@tabbyandco.test")
GREER = ("Greer Halloran", "greer@mossendfarm.test")
LARKRISE = ("Hattie Quennell", "hattie@larkriseclinic.test")
POSY = ("Dr. Posy Elkington", "posy@elkingtonmobile.test")
QUARRY = ("Sunniva Trask", "sunniva@quarrybankcats.test")
FERNLEA = ("Ozias Pym", "ozias@fernleaexotics.test")
OLDMILL = ("Dr. Rhoswen Tate", "rhoswen@oldmillvets.test")
DUNLARK = ("Maude Ferrant", "maude@dunlarkkennels.test")
SALTWAY = ("Dr. Bettina Coyle", "bettina@saltwaysealife.test")
BRAMBLE = ("Leopoldine Hurst", "leopoldine@bramblewickvets.test")
NORVANE = ("Astor Blythe", "astor.blythe@norvane.test")
TILLMARK = ("Tillmark Service", "service@tillmark.test")
MIRABEL = ("Mirabel Toth", "mirabel@cygnetsutures.test")
PETRICHOR = ("Petrichor Diets", "trade@petrichordiets.test")
DASHAWAY = ("Dashaway Couriers", "claims@dashaway.test")
CATCHPOLE = ("Rowena Catchpole", "rowena@paddockdays.test")

CUST_HEAD = ["Account", "Practice", "Town", "Band", "Route", "Contact"]
CUSTOMERS = [("C-1042", "Brindle Lane Veterinary Clinic", "Brindle", "B", "Route 2", "Dr. Oonagh Teasdale"), ("C-1057", "Paws & Hooves", "Eastmere", "A", "Route 4", "Cosima Rudd"),
             ("C-1063", "Willowbank Animal Hospital", "Thornferry", "A", "Route 6", "Dr. Tiberius Lowe"), ("C-1064", "Willowbrook Vets", "Ashcombe", "B", "Route 3", "Merle Ashdown"),
             ("C-1071", "Stonecrop Equine", "Highfell", "C", "Route 5", "Jocasta Thorne"), ("C-1080", "Harrier Hill Vets", "Harrier Hill", "B", "Route 5", "Dr. Emeric Sayle"),
             ("C-1088", "Tabby & Co", "Eastmere", "B", "Route 4", "Fenwick Olds"), ("C-1093", "Mossend Farm Practice", "Mossend", "C", "Route 1", "Greer Halloran")]
VET_PRICE_HEAD = ["Item", "Description", "Band A", "Band B", "Band C"]
VET_PRICES = {"January": [("GL-100", "Nitrile gloves, box of 100", 7.40, 7.95, 8.60), ("SY-005", "Syringe 5 ml, box of 100", 9.10, 9.80, 10.60), ("CO-020", "Elizabethan collar, size 20", 7.90, 8.50, 9.20), ("BA-075", "Cohesive bandage 7.5 cm", 1.35, 1.50, 1.70), ("TH-001", "Digital thermometer", 11.20, 12.00, 13.10)],
              "July": [("GL-100", "Nitrile gloves, box of 100", 7.85, 8.40, 9.15), ("SY-005", "Syringe 5 ml, box of 100", 9.45, 10.20, 11.00), ("CO-020", "Elizabethan collar, size 20", 8.10, 8.75, 9.45), ("BA-075", "Cohesive bandage 7.5 cm", 1.45, 1.60, 1.85), ("TH-001", "Digital thermometer", 11.20, 12.00, 13.10)]}
ROUTES = [("Route 1", "Pim Haverstock"), ("Route 2", "Pim Haverstock"), ("Route 3", "Lorcan Tibbs"), ("Route 4", "Lorcan Tibbs"), ("Route 5", "Sabra Quince"), ("Route 6", "Tully Brandreth")]
TRACE = [("NV24118", "C-1042", "2025-01-22", 6), ("NV24118", "C-1064", "2025-01-27", 4), ("55819", "C-1063", "2025-03-04", 30), ("55819", "C-1080", "2025-03-11", 12), ("55821", "C-1057", "2025-04-09", 10),
         ("55821", "C-1071", "2025-04-15", 24), ("CY-7730", "C-1063", "2025-03-05", 2), ("55821", "C-1088", "2025-04-22", 6), ("55824", "C-1093", "2025-04-28", 18), ("55824", "C-1064", "2025-05-02", 8)]


def world_vetsupply(path, index: bool = True) -> Path:
    """New customers and refused ones, recalls, claims, credit up and down, people who go; often only an account number is named."""
    b = Box(path, LEOCADIA)
    m, r = b.mail, b.reply

    # ---- the lists
    m("2025-01-20 09:00", BALTHASAR, "Who is who", "Leocadia,\n\nour accounts with band, van route and the person to talk to. I only do this list once a year, so keep it.\n\nBalthasar", [book("Customer list.xlsx", ("Accounts", [CUST_HEAD, *map(list, CUSTOMERS)]))])
    m("2025-01-06 09:00", ZELDA, "Prices from January", "All,\n\nthe list for this half-year.\n\nZelda", [book("Price list.xlsx", ("Prices", [VET_PRICE_HEAD, *map(list, VET_PRICES["January"])]))], to=[LEOCADIA, *FV_ALL[:3]])
    m("2025-07-14 09:00", ZELDA, "Prices from today", "All,\n\nthis one counts from today, the January list belongs in the bin.\n\nZelda", [book("Price list.xlsx", ("Prices", [VET_PRICE_HEAD, *map(list, VET_PRICES["July"])]))], to=[LEOCADIA, *FV_ALL[:3]])
    m("2025-03-10 07:30", CORMAC, "Vans", "Leocadia,\n\nwho sits behind which wheel.\n\nCormac", [csv_file("Vans.csv", [["Route", "At the wheel"], *ROUTES])])
    m("2025-09-08 07:15", CORMAC, "Swap from today", "All,\n\nTully wants to be home before his twins are in bed. From today Sabra does Route 6 and he does Route 5.\n\nCormac", to=[LEOCADIA, *FV_ALL[:2]])

    # ---- on the books, each time in other words; and those who are not
    m("2025-02-03 11:00", LARKRISE, "Could we buy from you?", "Dear Ms Strand,\n\nwe are three vets and a very old dog in Larkrise. What do you need from us?\n\nHattie Quennell\nLarkrise Small Animal Clinic")
    m("2025-02-06 15:20", BALTHASAR, "Larkrise", "Leocadia,\n\nLarkrise Small Animal Clinic are on the books, C-1101.\n\nBalthasar")
    m("2025-02-27 10:10", LEOCADIA, "C-1102", "Dear Dr Elkington,\n\nwelcome aboard! Please put C-1102 on whatever you send us, then it finds its way to me.\n\nLeocadia Strand", to=[POSY])
    m("2025-03-04 09:30", LEOCADIA, "Your letter of last week", "Dear Mr Gable,\n\nwe may only supply registered practices. So for Gable End Pet Shop I have to say no, with regret.\n\nLeocadia Strand", to=[("Horatio Gable", "horatio@gableendpets.test")])
    m("2025-03-25 08:50", QUARRY, "That was quick", "Dear Ms Strand,\n\nthank you for setting us up within a day. Our first list of wishes: 12 cat bags, 40 feeding tubes, 6 heat pads.\n\nSunniva Trask\nQuarry Bank Cat Clinic")
    m("2025-04-11 14:00", BALTHASAR, "Hotspur Greyhounds", "Leocadia,\n\nthe licence number they gave belongs to a dentist. I've put their form in the shredder and told them so.\n\nBalthasar")
    m("2025-04-24 09:45", BALTHASAR, "References", "Leocadia,\n\neverybody speaks well of Fernlea Exotics. I switched them to live this morning, C-1104, 30 days.\n\nBalthasar")
    m("2025-05-08 16:30", DUNLARK, "Food for forty dogs", "Dear Ms Strand,\n\nwe run the rescue kennels at Dunlark and would love to buy straight from you.\n\nMaude Ferrant")
    m("2025-05-13 11:00", BALTHASAR, "Dunlark", "Dear Mrs Ferrant,\n\nthere is no vet on your staff, and without one my hands are tied. I am sorry.\n\nBalthasar Renwick", to=[DUNLARK, LEOCADIA])
    m("2025-05-20 10:30", BALTHASAR, "Your enquiry", "Dear Ms Mallory,\n\nwe regret that we are unable to take on Kelpie Grooming. Shampoo for salons is not our field.\n\nBalthasar Renwick", to=[("Sidonie Mallory", "sidonie@kelpiegrooming.test"), LEOCADIA])
    m("2025-06-05 16:40", CORMAC, "First drop", "Leocadia,\n\nthe people at Old Mill Vets got their first four boxes today. Balthasar had only keyed them in yesterday, C-1105.\n\nCormac")
    m("2025-07-16 12:15", BALTHASAR, "Dr Skey", "Leocadia,\n\ntwo court judgments in three years. I'm not comfortable with giving Barnabas Skey a number, nice man or not. It stops here, I have written to him.\n\nBalthasar")
    m("2025-08-06 09:50", LEOCADIA, "RE: Partnership", "Hello,\n\nthanks, but no thanks. We don't sell to people who sell on, and Ninepin Pets Online does nothing else.\n\nLeocadia Strand", to=[("Ninepin Pets Online", "deals@ninepinpets.test")])
    m("2025-08-19 09:00", DUNLARK, "We have a vet now", "Dear Ms Strand,\n\nDr Amabel Crewdson comes to us three days a week since the first of the month. Would you look at us again?\n\nMaude Ferrant")
    m("2025-08-21 13:30", BALTHASAR, "C-1106", "Leocadia,\n\nI had a second look and Mrs Ferrant can have her number after all. Nothing leaves the building before the money is here, though, for the first year.\n\nBalthasar")
    m("2025-09-12 15:00", BALTHASAR, "Seals and otters", "Leocadia,\n\nthe paperwork of Saltway Sea Life Hospital is in order. From Monday they can buy, C-1107, and they have 30 days to settle.\n\nBalthasar")
    m("2025-09-15 09:15", SALTWAY, "Hello from the seals", "Dear Ms Strand,\n\nplease send us two hundred feeding syringes to begin with.\n\nDr. Bettina Coyle\nSaltway Sea Life Hospital")
    m("2025-09-30 11:40", BALTHASAR, "Thornapple", "Leocadia,\n\nthe check on Thornapple Livestock, who asked to buy from us in August, came back red from top to bottom. File closed.\n\nBalthasar")
    m("2025-10-07 14:20", LEOCADIA, "A parcel for you", "Dear Ms Hurst,\n\nyour welcome pack went into the post today: catalogue, stickers and your number, C-1108. We look forward to Bramblewick Vets.\n\nLeocadia Strand", to=[BRAMBLE])
    m("2025-10-30 10:00", BALTHASAR, "Corbie Vets", "Leocadia,\n\nstill waiting for two references. Until I have them I say neither yes nor no.\n\nBalthasar")

    # ---- stop using it
    m("2025-02-13 08:30", NORVANE, "Meloxivane, NV24118", "Dear customer,\n\nplease stop using lot NV24118 at once. The label shows the dose for horses.\n\nAstor Blythe\nNorvane")
    m("2025-03-19 09:10", MIRABEL, "CY-7730", "Dear Ms Strand,\n\nthe seals of the packs with number CY-7730 may have failed, so nobody can call them sterile. Do bin them, we will make it good.\n\nMirabel Toth\nCygnet Sutures")
    m("2025-05-08 10:00", TILLMARK, "5 ml, 55821", "Dear customer,\n\nthe plungers of 55821 come off under pressure. Put everything you still have under quarantine and tell those who bought it.\n\nTillmark Service")
    m("2025-05-09 08:20", CORMAC, "Where things went", "Leocadia,\n\nfrom the scanner: lot, account, day, boxes.\n\nCormac", [csv_file("Lot trace.csv", [["Lot", "Account", "Shipped", "Boxes"], *TRACE])])
    m("2025-05-12 07:50", CORMAC, "One more for 55821", "Leocadia,\n\nthe scanner missed a trolley. Four boxes also went to C-1042, on 24 April.\n\nCormac")
    for when in ("2025-06-18 09:00", "2025-06-20 09:00"):
        m(when, PETRICHOR, "Renal cans, PR-310", "Dear customer,\n\nsome tins with the code PR-310 are swollen. We are withdrawing them from sale. Please send back what you have, at our cost.\n\nPetrichor Diets")
    m("2025-08-14 11:20", NORVANE, "Dermocalm", "Dear customer,\n\nNV25031 must not be dispensed. It was filled with too much of the active stuff.\n\nAstor Blythe\nNorvane")
    m("2025-08-19 11:45", NORVANE, "And the next one", "Dear customer,\n\nthe same is true of NV25032, it came out of the same kettle.\n\nAstor Blythe\nNorvane")
    m("2025-09-25 13:00", TILLMARK, "Probes, 56110", "Dear customer,\n\nplease lock away all thermometers of 56110 until we know why two of them read too low.\n\nTillmark Service")
    m("2025-10-02 13:30", TILLMARK, "56110: false alarm", "Dear customer,\n\nthe two came from a drawer with a magnet in it. 56110 is sound and may go back on the shelf.\n\nTillmark Service")
    m("2025-10-23 15:10", IDONY, "Otivane", "All,\n\nNorvane rang. The ear drops NV25077 have to go back to them, every single bottle, they turn cloudy.\n\nIdony", to=[LEOCADIA, BALTHASAR, CORMAC, ZELDA])

    # ---- Stonecrop: the sedative, the lab, the band
    a = m("2025-04-03 09:20", JOCASTA, "For the dentist's week", "Dear Leocadia,\n\n24 vials of Sedavane please, as soon as you can.\n\nJocasta Thorne\nStonecrop Equine")
    r(a, "2025-04-03 10:05", LEOCADIA, "Dear Jocasta,\n\nit is down as SO-5588, but the shelf is empty. I'll ask Norvane.\n\nLeocadia", to=[JOCASTA])
    m("2025-04-10 16:00", NORVANE, "Sedavane", "Dear Ms Strand,\n\nthe next batch leaves us on 12 May.\n\nAstor Blythe\nNorvane")
    m("2025-05-12 16:30", NORVANE, "Sedavane, later", "Dear Ms Strand,\n\nour filling line stood still. Please reckon with 3 June.\n\nAstor Blythe\nNorvane")
    m("2025-05-13 09:00", LEOCADIA, "SO-5588", "Dear Jocasta,\n\nnot before June, I'm afraid.\n\nLeocadia", to=[JOCASTA])
    m("2025-06-05 13:15", CORMAC, "SO-5588", "Leocadia,\n\nNorvane's pallet rolled in at ten, and the 24 vials were on the noon van.\n\nCormac")
    a = m("2025-06-30 11:10", JOCASTA, "Something that spins", "Dear Leocadia,\n\nour blood tubes travel forty miles to be spun. What would a Spinwell 8 cost us?\n\nJocasta")
    a = r(a, "2025-07-01 09:30", LEOCADIA, "Dear Jocasta,\n\n$2,480.00, with the rotor.\n\nLeocadia", to=[JOCASTA])
    a = r(a, "2025-07-03 15:45", LEOCADIA, "Dear Jocasta,\n\nI have talked to Zelda again: $2,295.00, and we carry it up your stairs.\n\nLeocadia", to=[JOCASTA])
    a = r(a, "2025-07-08 08:20", JOCASTA, "Dear Leocadia,\n\ndone! When can it be here?\n\nJocasta")
    r(a, "2025-07-08 09:00", LEOCADIA, "Dear Jocasta,\n\nin about four weeks, it runs under SO-5702.\n\nLeocadia", to=[JOCASTA])
    m("2025-07-22 17:40", JOCASTA, "SO-5702", "Dear Leocadia,\n\nplease strike this one. The floor of our lab won't carry it, says the builder.\n\nJocasta")
    m("2025-08-05 10:20", JOCASTA, "The little one", "Dear Leocadia,\n\nthe Spinwell 4 you showed me at $1,310.00 stands on any table. Send it, please.\n\nJocasta")
    m("2025-08-07 16:00", CORMAC, "Up at Highfell", "Leocadia,\n\nthe Spinwell 4 is on Jocasta's table and hums.\n\nCormac")
    m("2025-08-29 12:00", BALTHASAR, "C-1071", "Leocadia,\n\nthey buy twice what they did last year. From Monday they are in band A.\n\nBalthasar")
    m("2025-10-20 08:40", JOCASTA, "Baby on the way", "Dear Leocadia,\n\nI'm off from 1 November and back in the spring. Until then Ludo Garrick minds the shop.\n\nJocasta Thorne")

    # ---- Harrier Hill
    m("2025-03-06 09:00", EMERIC, "More room", "Dear Ms Strand,\n\nour $5,000 is used up by the middle of each month. Could it be ten?\n\nEmeric Sayle")
    m("2025-03-11 10:20", BALTHASAR, "RE: More room", "Dear Dr Sayle,\n\nnot while the January bill is open.\n\nBalthasar Renwick", to=[EMERIC, LEOCADIA])
    m("2025-06-24 14:10", BALTHASAR, "Harrier Hill", "Leocadia,\n\nthey have paid on the day for three months. I've let them go up to $8,000.\n\nBalthasar")
    m("2025-10-15 09:35", BALTHASAR, "C-1080", "Leocadia,\n\ntwo bills in a row came in weeks late. I've brought the ceiling down to $6,500, and there it stays.\n\nBalthasar")
    m("2025-05-22 15:30", CORMAC, "Heavy thing", "Leocadia,\n\nit took four of us, but the steriliser stands at Dr Sayle's. The number on the plate is TK-90417.\n\nCormac")
    m("2025-05-30 10:00", TILLMARK, "TK-90417", "Dear customer,\n\nthe paper for your files.\n\nTillmark Service", [pdf("TK-90417.pdf", "Tillmark", "Steam steriliser, serial TK-90417", "Parts and labour are free of charge until 31 May 2028.", "Not covered: door seal, filters.")])
    m("2025-02-26 10:00", TILLMARK, "TK-90388", "Dear customer,\n\nthe paper for your files, for the machine at Tabby & Co.\n\nTillmark Service", [pdf("TK-90388.pdf", "Tillmark", "Steam steriliser, serial TK-90388", "Parts and labour are free of charge until 28 February 2027.", "Not covered: door seal, filters.")])
    m("2025-08-27 09:20", LINNET, "New name on your letters, please", "Dear Ms Strand,\n\nDr Sayle is no longer part of the practice. From now on everything about supplies comes to me, 555-0159.\n\nDr. Linnet Ogilvy\nHarrier Hill Vets")

    # ---- Brindle Lane
    m("2025-01-28 12:10", OONAGH, "It rained", "Dear Leocadia,\n\nyour box stood in the open until noon. The bandages could be wrung out.\n\nOonagh Teasdale\nBrindle Lane")
    m("2025-02-10 08:30", OONAGH, "So that it stays dry", "Dear Leocadia,\n\ntell your man to put things inside the side entrance. The keypad wants 4417.\n\nOonagh Teasdale")
    m("2025-03-17 18:00", OONAGH, "Time to go", "Dear Leocadia,\n\nafter thirty-four years I'm hanging up my stethoscope at the end of the month. Corisande Webb takes over my cats and my debts.\n\nOonagh Teasdale")
    m("2025-06-16 08:15", CORISANDE, "Side entrance", "Dear Leocadia,\n\ntoo many people knew the old number. The keypad now wants 2093.\n\nCorisande Webb\nBrindle Lane")

    # ---- Paws & Hooves
    m("2025-02-20 11:00", IDONY, "CN-301", "Dear Ms Rudd,\n\ntwo sacks of diet food came home unopened. $84.50 is back on your side.\n\nIdony Farrell", to=[COSIMA, LEOCADIA])
    m("2025-02-24 11:00", IDONY, "CN-301", "Dear Ms Rudd,\n\ntwo sacks of diet food came home unopened. $84.50 is back on your side.\n\n(Sent again, our server had hiccups.)\n\nIdony Farrell", to=[COSIMA, LEOCADIA])
    m("2025-05-05 17:00", COSIMA, "Pastures new", "Dear Leocadia,\n\nI'm moving on this Friday, to run my sister's hotel. My desk goes to Ephraim Stock, 555-0153. It was a joy.\n\nCosima Rudd\nPaws & Hooves")
    m("2025-05-15 10:30", IDONY, "CN-317", "Dear Mr Stock,\n\nfor the wrongly priced drip stands: $212.00 in your favour.\n\nIdony Farrell", to=[EPHRAIM, LEOCADIA])
    m("2025-05-19 10:30", IDONY, "CN-317R", "Dear Mr Stock,\n\nI had taken off one stand too many. This takes the place of CN-317: $198.00 in your favour.\n\nIdony Farrell", to=[EPHRAIM, LEOCADIA])
    m("2025-09-03 10:30", IDONY, "CN-340", "Dear Mr Stock,\n\nthe unused muzzles have arrived here. $46.25 in your favour.\n\nIdony Farrell", to=[EPHRAIM, LEOCADIA])

    # ---- Willowbank and Willowbrook
    a = m("2025-02-17 09:00", LOWE, "Gloves", "Dear Ms Strand,\n\n40 boxes of the nitrile ones please.\n\nT. Lowe\nWillowbank Animal Hospital")
    r(a, "2025-02-18 07:40", LOWE, "Dear Ms Strand,\n\nmake that 60 instead of 40, my nurses have counted.\n\nT. Lowe", to=[LEOCADIA])
    m("2025-06-11 09:10", LOWE, "The blue ones", "Dear Ms Strand,\n\nanother 25 boxes of nitrile, please.\n\nT. Lowe\nWillowbank Animal Hospital")
    m("2025-09-16 09:05", LOWE, "Running low", "Dear Ms Strand,\n\n30 boxes of nitrile, same as ever.\n\nT. Lowe\nWillowbank Animal Hospital")
    m("2025-09-17 08:00", LOWE, "Yesterday", "Dear Ms Strand,\n\nplease scrap what I wrote yesterday, we found a full cupboard.\n\nT. Lowe")
    m("2025-03-12 10:40", MERLE, "Gloves for Willowbrook", "Hi Leocadia,\n\n50 boxes of nitrile gloves, size M.\n\nMerle Ashdown\nWillowbrook Vets")
    m("2025-04-08 12:30", LOWE, "Our pallet", "Dear Ms Strand,\n\nwe found it at the bakery next door, after a day of phoning. The baker had already unpacked the towels.\n\nT. Lowe\nWillowbank Animal Hospital")
    m("2025-04-15 15:00", MERLE, "Dachshunds", "Hi Leocadia,\n\nI got the size wrong on the dozen cones, a dachshund disappears in a 20. They're on the way back to Idony.\n\nMerle Ashdown\nWillowbrook Vets")
    m("2025-04-22 10:30", IDONY, "CN-322", "Dear Ms Ashdown,\n\nthe collars are here, all clean. $102.00 in your favour.\n\nIdony Farrell", to=[MERLE, LEOCADIA])
    m("2025-07-09 11:15", LOWE, "It says 300 grams", "Dear Ms Strand,\n\nthe puppy scale shows 300 grams with nothing on it. It is in a box to Ms Farrell.\n\nT. Lowe\nWillowbank Animal Hospital")
    m("2025-07-16 10:30", IDONY, "Puppy scale", "Dear Dr Lowe,\n\nyou are right, it is a dud. A fresh one left today, so no money needs to change hands.\n\nIdony Farrell", to=[LOWE, LEOCADIA])
    m("2025-10-13 09:50", MERLE, "Penguins", "Hi Leocadia,\n\nthe zoo has offered me a job and I start there next Monday. Wilhelmina at the front desk will order for Willowbrook from now on.\n\nMerle")

    # ---- Tabby & Co, Mossend and other mishaps
    m("2025-03-25 14:30", FENWICK, "Broken glass", "Dear Leocadia,\n\nhalf of the vials were in pieces when we lifted the lid. We put on gloves and counted 31.\n\nFenwick Olds\nTabby & Co")
    m("2025-07-29 16:50", CORMAC, "Lorcan", "Leocadia,\n\nthe resident tom at Tabby & Co took a dislike to Lorcan. Three stitches in the left hand, and he can't hold the wheel until Monday.\n\nCormac")
    m("2025-09-22 10:15", FENWICK, "Friday", "Dear Leocadia,\n\nFriday is my last day at Tabby & Co. After that ask for Zenobia, she knows where everything is.\n\nFenwick Olds")
    m("2025-03-03 13:20", LARKRISE, "Not ours", "Dear Ms Strand,\n\nwe opened your box and found eleven horse blankets. We treat hamsters.\n\nHattie Quennell\nLarkrise Small Animal Clinic")
    m("2025-05-27 08:10", GREER, "The cool box", "Dear Leocadia,\n\nit sat in a van over the long weekend. The probe showed 19 degrees when we lifted the lid, so all 80 doses went down the drain.\n\nGreer Halloran\nMossend Farm Practice")
    m("2025-06-10 09:40", BALTHASAR, "Mossend", "Leocadia,\n\nthey are ninety days behind. From now on we see the money first, then we load.\n\nBalthasar")
    m("2025-10-16 09:40", BALTHASAR, "C-1093", "Leocadia,\n\nfour months without a wobble. They get 14 days from the invoice again.\n\nBalthasar")
    m("2025-11-04 11:30", ("Mossend Farm Practice", "office@mossendfarm.test"), "To all suppliers", "Dear suppliers,\n\nGreer Halloran handed in her keys last week. We are looking for somebody new, please write to this address.\n\nMossend Farm Practice")
    m("2025-06-17 10:00", FERNLEA, "Who is Bob?", "Dear Ms Strand,\n\nthe tracking says that Bob signed for our order on Thursday. There is no Bob here, and no order either.\n\nOzias Pym\nFernlea Exotics")
    m("2025-08-11 09:25", OLDMILL, "Seven", "Dear Ms Strand,\n\neight cartons on the note, seven on the doorstep. I had them counted twice.\n\nDr. Rhoswen Tate\nOld Mill Vets")
    m("2025-08-25 14:00", QUARRY, "Rufus", "Dear Ms Strand,\n\nwe have had to let Rufus Tansley go. Please take no orders from him any more, whatever he says.\n\nSunniva Trask\nQuarry Bank Cat Clinic")
    m("2025-02-14 10:00", DASHAWAY, "D-88", "Dear customer,\n\nour driver should have rung the bell at Brindle Lane. We accept your claim in full: $146.20.\n\nDashaway Couriers")
    m("2025-02-17 10:00", DASHAWAY, "D-88", "Dear customer,\n\nour driver should have rung the bell at Brindle Lane. We accept your claim in full: $146.20.\n\nThis is a copy for your files.\n\nDashaway Couriers")
    m("2025-04-04 10:00", DASHAWAY, "D-91", "Dear customer,\n\nfor the glass at Tabby & Co we are ready to pay $310.00.\n\nDashaway Couriers")
    m("2025-04-11 10:00", DASHAWAY, "D-91, second letter", "Dear customer,\n\nour expert has counted again: 26 vials and not 31. We have therefore sent you $265.00, and nothing further will follow.\n\nDashaway Couriers")
    m("2025-09-01 10:00", DASHAWAY, "D-97", "Dear customer,\n\nthe eighth carton for Old Mill cannot be found. $78.40 is on its way to your bank.\n\nDashaway Couriers")
    m("2025-09-10 10:00", DASHAWAY, "D-99", "Dear customer,\n\nfor the baker's towels we see no fault on our side and pay nothing.\n\nDashaway Couriers")

    # ---- suppliers and the house
    m("2025-06-02 09:30", MIRABEL, "Goodbye and hello", "Dear Ms Strand,\n\nI'm changing to our hospital side. You will be in the good hands of Caspar Dray, caspar@cygnetsutures.test.\n\nMirabel Toth\nCygnet Sutures")
    m("2025-06-09 09:00", ("Caspar Dray", "caspar@cygnetsutures.test"), "Coffee?", "Dear Ms Strand,\n\nI'm in your part of the country next week. May I bring cake?\n\nCaspar Dray")
    m("2025-09-15 09:00", PETRICHOR, "Our list", "Dear customer,\n\nchicken meal has never cost so much. Everything of ours will be 6 percent more from 1 November.\n\nPetrichor Diets")
    m("2025-10-08 09:00", PETRICHOR, "Our list, a little later", "Dear customer,\n\nwe give you the holidays. The new figures count from 1 January 2026.\n\nPetrichor Diets")
    m("2025-11-19 09:00", PETRICHOR, "Change of heart", "Dear customer,\n\nchicken meal has come down a little. We keep everything as it is until 1 July 2026 and only then add the 6 percent.\n\nPetrichor Diets")
    m("2025-10-14 08:00", CORMAC, "The count", "All,\n\nthe count is on Monday 22 December and Tuesday 23 December. Nothing leaves the building on those days.\n\nCormac", to=[LEOCADIA, *FV_ALL[:2], ZELDA])
    m("2025-11-20 08:10", CORMAC, "The count, other days", "All,\n\ntoo many farms want their things before the holidays. We count on Monday 29 December and Tuesday 30 December instead, doors locked.\n\nCormac", to=[LEOCADIA, *FV_ALL[:2], ZELDA])
    m("2025-11-18 07:30", CORMAC, "The yellow truck", "Leocadia,\n\nit won't lift any more, the pump is gone. The man says 8 December.\n\nCormac")
    m("2025-11-25 07:35", CORMAC, "Pump", "Leocadia,\n\nthe part is stuck at the customs in Gothenburg. He now comes on 15 December, until then we carry everything by hand.\n\nCormac")
    m("2025-02-05 07:20", CORMAC, "If the freezer howls at night", "All,\n\nring Kester Lamb, 555-0126.\n\nCormac", to=[LEOCADIA, *FV_ALL[:2], ZELDA])
    m("2025-08-04 07:20", CORMAC, "Howling freezer, new number", "All,\n\nKester's contract with us has run out. When it howls at night, ring Halvard Binns, 555-0138.\n\nCormac", to=[LEOCADIA, *FV_ALL[:2], ZELDA])
    m("2025-11-12 14:00", NORVANE, "My tour", "Dear Ms Strand,\n\nI'd like to drop in on 4 December with the new ear drops.\n\nAstor Blythe\nNorvane")
    m("2025-11-28 14:10", NORVANE, "My tour, snow", "Dear Ms Strand,\n\nthe pass is closed, so I'll be with you a week later, on 11 December at ten.\n\nAstor Blythe\nNorvane")
    m("2025-03-31 10:00", CATCHPOLE, "Paddock Days, 20 and 21 September", "Dear Ms Strand,\n\nyour table by the entrance is reserved. We have received your $1,900.00, many thanks.\n\nRowena Catchpole")
    m("2025-08-11 10:00", CATCHPOLE, "Sad news from the meadow", "Dear friends,\n\nthe river has taken our ground, and Paddock Days will not take place. Half of what you paid is on its way back to you, the other half is spent.\n\nRowena Catchpole")
    m("2025-10-28 16:00", ZELDA, "Hoof & Horn", "Leocadia,\n\nwe have a corner at Hoof & Horn on 14 March 2026. I go with Idony, you deserve a free Saturday.\n\nZelda")
    m("2025-11-26 16:10", ZELDA, "Hoof & Horn again", "Leocadia,\n\nIdony is at her brother's wedding that day, so Cormac comes with me.\n\nZelda")
    m("2025-07-21 09:00", ("Greywether Property", "office@greywether.test"), "Roof of your warehouse", "Dear tenant,\n\nour roofers will be on your warehouse from 4 to 8 August. Please keep the yard clear.\n\nGreywether Property")

    # ---- near the questions, but not their answers
    m("2025-02-19 09:00", ("Kettlewell Kitchen", "safety@kettlewell.test"), "Recall: your office kettle", "Dear customer,\n\nwe recall the kettle K-200 of batch 4471. You get your money back, please bring it to the shop.\n\nKettlewell Kitchen")
    m("2025-04-28 09:00", ("Growmore Sales Letter", "letter@growmoresales.test"), "How to win new customers", "Good morning,\n\nten new customers in ten weeks: open an account for everybody who asks, and turn nobody down.\n\nGrowmore Sales Letter")
    m("2025-05-26 09:00", ("Fairways Insurance", "news@fairwaysins.test"), "Injured at work?", "Dear business owner,\n\ndrivers get injured more often than office staff. Ask us about cover for your drivers.\n\nFairways Insurance")
    m("2025-06-23 09:00", ("Lockwise", "info@lockwise.test"), "A code for every gate", "Dear customer,\n\nour gate locks with a code cost $89.00 this month.\n\nLockwise")
    m("2025-08-20 09:00", ("Liftright", "sales@liftright.test"), "Forklift broken?", "Dear customer,\n\nwe hire out forklifts by the day. If yours is broken, a new one is with you within hours.\n\nLiftright")
    m("2025-10-06 09:00", ("Vet Trade Journal", "news@vettradejournal.test"), "Vet fairs in 2026", "Good morning,\n\nthe big fair in Harrowgate Park takes place in May, stands from $2,400.00.\n\nVet Trade Journal")
    m("2025-07-30 12:00", IDONY, "Refund for the cinema", "All,\n\nthe film was cancelled. Whoever paid me gets the refund at lunch.\n\nIdony", to=[LEOCADIA, *FV_ALL[2:]])
    m("2025-11-10 12:00", ZELDA, "Warranty on the coffee machine", "Leocadia,\n\nthe warranty on our coffee machine ran out in October. Shall I have it repaired?\n\nZelda")

    fill(b, 2202, "2025-01-07", "2025-12-05", 108, [
        (("Dashaway Couriers", "info@dashaway.test"), ["Pick-up on {a}", "Holiday times"], ["Dear customer,"], ["our van collects your parcels on {a} between {b}.", "please have your parcels ready by {b} on {a}."], "Dashaway Couriers", {"a": ["Monday", "Tuesday", "Wednesday", "Friday"], "b": ["two and four", "nine and eleven", "noon and one"]}),
        (("Vet Trade Journal", "news@vettradejournal.test"), ["Vet Trade Journal {a}"], ["Good morning,"], ["this week: {b}.", "our readers discuss {b}."], "Vet Trade Journal", {"a": ["no. 4", "no. 11", "no. 18", "no. 25", "no. 32", "no. 39"], "b": ["who pays when a delivery is late", "recalls and how to tell your customers", "warranty on autoclaves", "horse sedatives in short supply", "why practices change their supplier", "price rises in pet food", "staff who leave after a year", "credit limits for small clinics"]}),
        (CORMAC, ["Boxes", "Parking", "Van in for service"], ["Leocadia,"], ["we are out of the big boxes until {a}.", "please don't park at gate 2 on {a}, the skip is coming.", "one van is in for service on {a}, all runs start an hour later."], "Cormac", {"a": ["Monday", "Tuesday", "Thursday", "Friday"]}),
        (ZELDA, ["Samples", "Catalogue", "Lunch"], ["Leocadia,"], ["samples of {b} are on my desk, have a look.", "page {n} of the catalogue still shows {b}.", "are you coming to lunch on {a}?"], "Zelda", {"a": ["Monday", "Wednesday", "Friday"], "b": ["the new dog leads", "a cheaper bandage", "puppy pads", "the green catheters"], "n": ["12", "27", "41"]}),
        (IDONY, ["Shelf {n}", "Tea towels", "Returns desk"], ["All,"], ["shelf {n} is tidy again, please keep it so.", "the returns desk is closed on {a} afternoon.", "who took the good scissors from the returns desk?"], "Idony", [LEOCADIA, CORMAC, ZELDA], {"a": ["Monday", "Wednesday", "Friday"], "n": ["3", "8", "14"]}),
        (("Bluepaper Office", "orders@bluepaperoffice.test"), ["Your order {a}"], ["Dear customer,"], ["your order {a} is confirmed: {b}.", "your order {a} has left our warehouse."], "Bluepaper Office", {"a": ["BP-3302", "BP-3377", "BP-3410", "BP-3485"], "b": ["ten boxes of paper", "labels and tape", "two office chairs"]}),
        (BALTHASAR, ["Month end", "Numbers for {a}"], ["Leocadia,"], ["the numbers for {a} are with the accountant.", "month end is done, nothing to report.", "please send me your mileage before Friday."], "Balthasar", {"a": ["last month", "the vans", "the packing table", "the shop window"]}),
        (None, ["Desk", "Phones", "Birthday cake"], ["Idony,"], ["can you take my phone on {a} from two to three?", "there is cake in the kitchen on {a}.", "my chair squeaks, do we have oil?"], "Leocadia", [IDONY], {"a": ["Tuesday", "Thursday", "Friday"]})])
    return b.build(index)


WORLDS_B = {"drafting": world_drafting, "vetsupply": world_vetsupply}
