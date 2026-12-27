A Builder submitted a change for ticket {ticket_id}. Give it a quick review before it goes to the test gate.
The gate runs next: the full test suite and tests for this ticket. So do not trace every case, and do not try to prove the change correct. Look for a clear mistake: the cause was missed, only part of the ticket is handled, or something else breaks. Keep your reasoning brief. If you find no clear mistake soon, approve.
Do not ask for new tests or for style changes.

Start your reply with one word on its own line: APPROVE, or CHANGES if you see a concrete defect.
After CHANGES, say what is wrong and where to look, in at most 150 words of plain text. Do not write code.

TICKET {ticket_id}
{title}
{body}

DIFF
{diff}

EARLIER GATE FEEDBACK
{feedback}
