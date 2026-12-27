# The evidence-driven brief: what holds, what does not, and what to do (2026-12-25)

The brief (`PST_Ask_Design/Claude_brief.md`) proposes that every exact statement of an answer is tied to a stored record that proves it, and that the
app refuses statements it cannot tie. Everything below was run without the AI service and cost nothing. Saved answers of earlier paid runs were used.

## In short

- **Both experiments of the brief are right.** They were repeated and give what it says.
- **The PDF fault is worse than the brief knew.** It hits more than one PDF in four of a real office mailbox. It is fixed, more widely than proposed.
- **The brief is right that the evidence is often there and the answer still wrong:** in 11 of 17 wrong answers on the real mailbox.
- **Its main remedy, checking finished sentences against the evidence, did not work when tried:** on the real mailbox it stopped 9 of 47 right
  answers and 1 of 17 wrong ones. That is one way of building it, with no AI; a check by a model was tried earlier and saw 0 of 6.
- **What I recommend instead:** make every lookup hand over complete, labelled evidence (whose, which version, as of when, how much was read), and let
  code do the exact work before the AI writes. Checking afterwards stays for the few things code can be sure of.

## 1. The claims of the brief, checked

| The brief says | Found |
|---|---|
| Ten kinds of wrong statement pass the last checks | **True.** All 10 passed, only the invented amount was marked. The script writes the wrong sentence itself, so it shows a hole, not how often the AI makes the mistake (section 2) |
| Two PDFs with exchanged rates read the same | **True.** Same text, character for character |
| How often that happens is not known | Now it is. Of 400 PDFs drawn at random from the 1,801 of a real mailbox, 113 (28%) have a page where rows of three cells or more are lost: invoices, timesheets, pay slips, insurance forms |
| Lay the page out by place instead | **Half right.** Used for every page it mixes text set in two columns. The rows are now added under the plain text, only for tables, only where they are lost |
| A letterhead typed over a scan passes for the whole page | **True.** 11 of 876 pages, in 6 of 400 files. Nothing said so. Fixed |
| "Open full table" lost the warning that a list is not complete | **True**, my mistake of the same day. Fixed |
| The evaluation measures old mailboxes after the reader changed | **True.** Fixed. So are two smaller points: other wordings of a used question, and the spending estimate |
| 119 unseen questions are left | No longer: 101 are |
| A correct cite does not prove the sentence | **True**, and it is the best sentence of the brief |

## 2. Where answers really go wrong

Every wrong answer that was read by hand, by the first thing that went wrong:

| | Made-up mailboxes, this round (12 questions) | Real mailbox, the round before (17 answers) |
|---|---|---|
| What was needed was never opened or found | 7 | 6 |
| It was there, and the answer took the wrong person, version, group or day | 4 | 11 |
| The question was misunderstood | 1 | not told apart |

So there are two problems, not one. The brief is about the second. A perfect check of sentences cannot repair the first: those answers say
truthfully what an incomplete search found.

## 3. The remedy, tried

A check was built the way the brief asks: general, no fixed words, no kinds of questions. For each amount or date it asks whether the words around it in
the answer belong to another value in the evidence.

| | Wrong ones stopped | Right ones stopped by mistake |
|---|---|---|
| The brief's ten pairs, first version | 5 of 10 | 1 of 10 |
| The same, second version | 4 of 10 | 1 of 10 |
| Real answers, made-up mailboxes, first version | 2 of 16 | **21 of 48** |
| The same, second version | 2 of 16, neither for the real mistake | 3 of 48 |
| Real answers, real mailbox, second version | 1 of 17 | **9 of 47** |

It looks useful on ten clean sentences and harms real answers. Real emails say things over several lines, in forms, with "she" and "that one". It was
not built in. Two earlier results point the same way: the same AI reading its own answer again saw 0 of 6 wrong ones, and blocking numbers that stand nowhere would
have caught 0 of 13.

What did work is a check where code **knows** the right value, because it read a row: on 110 saved answers it stopped 4, all wrong. So a check is worth
having where there are rows, and not over free sentences.

## 4. The ways compared

| | A. The brief: records behind every statement, the app refuses what has none | B. Recommended: complete, labelled evidence before the answer | C. The AI checks itself | D. A stronger model |
|---|---|---|---|---|
| Accuracy | Helps only where the evidence was found. Of the values traced in saved answers, 56 of 99 stand only in a sentence: no record without another AI step | Goes at both problems of section 2 | 0 of 6 seen when tried | Not measured. Worth one test |
| Reliability | The AI must place references correctly. It already miswrites calls (10 of 83 in one run) and once wrote a table's name as a cite | The AI writes as now | Same blind spots | Same design faults |
| Everything kept general | Needs fields and states (promised, paid, approved) laid down for every trade | Person, version, day and amount read are the same in every trade | Yes | Yes |
| Size | Records for every email, or made for each question | Made from results that exist | Yes | Yes |
| Cost of a question | More, where facts must be taken from sentences | Same, a few more words shown | One more request for each answer | By the model's price |
| Waiting | More | Same | One more request | Not measured |
| Work | Large, in every part | Medium, in steps that each stand alone | Small | Small, but emails go to another company |

A's best parts are kept in B: facts keep their source, unknown stays unknown, a promise is no payment, and a figure is added up by code.

## 5. What was built now

| | Checked how |
|---|---|
| Rows of PDF tables (`pdfrows.py`): under the plain text, an empty cell keeps its place | Tests with made-up tables of other shapes and names. On real PDFs a second library finds 676 of 737 rows with values (92%) on one line of the page; 26 more hold text the file prints twice; 35 (5%) were not settled |
| A page typed over a scan is read by OCR, or the answer is told that a page was not read | 3 tests |
| The warning in the full table's window, "172 rows found so far" | desktop, phone, dark and light |
| The evaluation runner prepares old mailboxes again, leaves out other wordings of used questions, and holds back more money per request | tests |

Every mailbox is prepared again once after the next deploy (index version 7), with no AI cost. Reading PDFs takes about a third more
processor time (10.3 s against 7.6 s for 120 files); other files as before. About half of the PDFs get rows added, counting labels with their value beside them.

**Not measured:** whether the AI now answers better with these rows. It is shown what it could not see before; that is all these tests prove.

## 6. The plan

**State on 2026-12-27:** steps 1 and 2 are built and tested without the AI (index version 8); see the last section of [ask-progress.md](ask-progress.md). Step 4 is next.

Each step stands alone, keeps the chat as it is, and is kept only if it makes nothing worse.

1. **PDF tables into the same store as spreadsheets.** Then adding up, comparing and reading out a row work on invoices and timesheets too. Aimed at
   "one vendor's invoices added up", wrong in every round. No AI cost.
2. **One label on every result:** whose it is, which file and version, as of which day, how much was read and left, what a count counts. Today a dozen separate notes
   say parts of this. The answer, the line under it, follow-ups and downloads then all use the same one. No AI cost.
3. **A payment account for one customer or vendor:** invoices, corrections, promises and payments, each with its email, added up by code. A payment nobody tied to an
   invoice stays "not matched". Aimed at long payment threads. Reading a long thread has cost $0.03 to $0.07 so far.
4. **Measure with the real AI**, old against new, on questions nobody has read: 30 questions twice, and the ten conversations. About $0.90. Needs an OK.
5. **Only then** search by meaning, or another model. In this round at most 2 of the 7 missed sources were a matter of other words.

A test with 1, 5, 10 and 20 people at once on a 3 GB mailbox belongs on the real server, not on this Mac.

**Not recommended:** refusing sentences the app cannot prove. On the real mailbox that would have taken away about one right answer in five.
