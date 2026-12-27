OUTPUT AND PATCH FORMAT RULES
- apply_patch takes one unified diff with "--- a/<path>" and "+++ b/<path>" headers and "@@" hunks. New files use "--- /dev/null".
- Copy context lines exactly as they are in the checkout, including indentation. Give at least three lines of context.
- If a patch fails, read the file again and send a corrected patch. A failed patch changes nothing.
- Keep the change as small as the ticket allows and follow the style of the surrounding code.
- Every reply must contain at least one tool call. Finish with submit.
