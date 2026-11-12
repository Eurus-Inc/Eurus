---
name: record-decision
description: Record an architecture or process decision as a short numbered record in docs/decisions. Use whenever a choice is made that someone could later ask "why?" about, or that departs from the MBD.
---

# Record a decision

1. Find the next number: `ls docs/decisions`. File name `NNNN-short-title.md`.
2. Use this shape, and keep it under one page:

   ```
   # NNNN. Title
   Status: accepted · Date: YYYY-MM-DD

   ## Context
   What forced a choice. One short paragraph.

   ## Decision
   What we do. One short paragraph or a few bullets.

   ## Consequences
   What gets easier, what gets harder, and what would make us revisit it.

   ## Alternatives considered
   Each in one line, with why it lost.
   ```
3. If the decision departs from the MBD, name the MBD section and say so plainly.
4. Add a line for it to the index in `docs/README.md`.
5. A reversed decision gets a new record that supersedes the old one; change the old one's status to `superseded by NNNN`. Never delete records.
