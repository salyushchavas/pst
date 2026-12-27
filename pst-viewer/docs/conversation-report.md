# Ask: how answers read, and whole conversations. Report of 2026-12-25

Measured with the real AI for $0.9834 of the approved $1.00, on made-up mailboxes. Nothing of it is committed, pushed or deployed. What is measured and what
is only expected is kept apart below.

## 1. Why answers read like database reports

1. **The instructions contradicted each other.** Be natural, but one or two sentences at most, even for "why"; say what was read, how many, what was left out.
2. **About twenty notes of the tools ordered lines into the answer** ("say in one short line that Excel had swapped …").
3. **Every query result asked for its table to be shown,** so a table of one row stood under the sentence that said the same.
4. **A follow-up was given the chat twice,** and not what the earlier answers rested on.
5. **The page itself:** a blue Excel button, a PDF button, a menu and a bin under every answer, also under "thank you".
6. **Broken function calls** were asked for again without a word on what was wrong.

## 2. What was changed

| File | Why |
|---|---|
| `askagent.py` | One place for how an answer is worded (`VOICE`); the rules rebuilt around it; tool notes say facts, not wording; broken calls are named and mended; newer emails, two addresses, small counts and made-up contacts |
| `askwork.py`, `memory.py`, `askjob.py` | What the earlier answers rested on goes to a follow-up; a table the words already give is not drawn again |
| `askbrief.py` | Asking back reads like a person |
| `llm.py` | A call with one value and wrong quotation marks is read as meant |
| `sheetdates.py`, `workspace.py`, `collect.py` | Their notes no longer write part of the answer |
| `app.js`, `app.css` | One quiet Download menu; small cites; larger text; phone tables over the whole width; "Open full table" in a window of its own |

**Instructions removed:** the limit of one or two sentences; "say what was read and left out" in every answer; a cite in the last cell of each table; "show the table" after
every query; the fixed form for asking back. **Rewritten:** answer first, length and shape after the question, no report openings, no recap, promised is not paid,
an earlier answer is no proof. **Kept:** said when a list is not complete, confirmation before costly work, cites, masking, one AI pass, temperature 0.

## 3. Before and after, the same questions, the real AI

**How often was the Crewe hearing moved, from which day to which, and why each time?**

> *Before:* The Crewe v Bassett hearing was moved **twice**: [a table with the columns Move, From (original date), To (new date), Reason given] … No other emails in the
> mailbox indicate additional changes to the hearing date.
>
> *After:* The Crewe hearing was moved **twice**: 1. From 8 April 2025 to 20 May 2025 - the Registry cancelled the original hearing because the judge was ill and set a new
> date. [1] 2. From 20 May 2025 to 16 September 2025 - the Registry changed the date at the request of the defendant, moving it to a later courtroom. [2]

**How much did Mrs. Quennell leave us in her will?**

> *Before:* The only email that mentions Mrs. Dorothea Quennell's will is the message from Bernard Lisle on 2025-10-14 … It says: [quote] No amount is given in the email or any
> attachment. Therefore, the dataset does not contain a specific figure …
>
> *After:* The email from Bernard Lisle on 2025-10-14 says the amount Mrs. Dorothea Quennell left to us "depends on the sale of her house" and that he will write again once the
> sale is completed. No specific amount is mentioned in the message. [1]

**How much of his deposit did Connor Tighe get back?** Still not good: both versions tell the reckoning first and the £770 last. A rule against it was added after; it was not
asked again.

![Before and after on a computer](shots/ask-2026-12-25-before-after-desktop.png)
![Before and after on a phone](shots/ask-2026-12-25-before-after-phone.png)
![A full table in its own window](shots/ask-2026-12-25-full-table-window.png)

## 4. Measured

| The eleven things asked for | Old, 21 answers | New, the same questions (14 finished) | New, conversations (27 finished) |
|---|---|---|---|
| Right, read by hand | 10 of 16 | 11 of 16, 2 without an answer | 19 right, 2 in part, 6 wrong |
| What was meant, in follow-ups | – | – | 19 of 21 |
| Opens like a report | 3 of 21 | 0 of 14 | 0 of 27 |
| Tells how it searched | 3 of 21 | 0 of 14 | 0 of 27 |
| Middle length | 317 characters | 238 | 277 |
| Table typed into the words | 6 of 21 | 3 of 14 | 1 of 27 |
| Middle cost | $0.0073 | $0.0068 | $0.0076 |
| Middle time | 3.5 s | 5.7 s | 3.7 s |
| Calls the service refused | 4 of 105 | 10 of 83 | 3 of 127 |

**Accuracy did not measurably change.** 11 against 10 of 16 is no difference that means anything. One question the old code had right got no answer from the new one,
because of broken calls; that was fixed and it was right when asked again.

**The rules sent with each request** grew from about 4,380 to 5,130 tokens; most of it is served from the cache at half the price.

**Time:** one request is as fast as before (0.36 s). The longer middle time comes from waiting for the limit of tokens a minute, with six questions at once.

**Free tests:** see the end of `ask-progress.md`.

## 5. What was not reached

- The brief asked for 40 questions and ten whole conversations. The money reached 45 messages with the old code and 69 with the new, but only three conversations to their end, five in
  part and two not at all.
- The causes of the wrong conversation answers were fixed **after** the money was spent. That the AI now answers them right is expected, not measured.
- "What was it before" was taken for another subject. Nothing was done about it.

**Needs the real AI:** the ten conversations again (about $0.42), and 30 unread questions with old and new code (about $0.45).
