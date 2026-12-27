Plan the whole backlog below in one reply. It has {count} tickets.

First write a repository map for the Builders. They do not see the repository text above, only this map, and use tools to read files. At most 2500 words of plain text: what each important module does, where the main classes and functions live, how the parts call each other, and conventions a change must follow. Keep it general, because every Builder gets the same map. Do not mention tickets in it.

Then write one work order per ticket. Plan only. A Builder with full access to the code will find the cause and the fix, so do not work them out yourself. Keep your reasoning brief.
List a ticket in depends_on only if it must be merged first for this one to make sense.

Reply in exactly this form:
<repo_map>
the map
</repo_map>
<work_orders>
[a JSON array with one object per ticket, each matching the schema]
</work_orders>

BACKLOG

{tickets}
