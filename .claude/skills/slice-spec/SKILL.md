---
name: slice-spec
description: Cut the part of the Master Build Document (MBD) that one module needs into specs/<module>.md, trimmed to the scope of the build plan. Use before building a module whose slice is still a template.
---

# Slice the MBD for one module

The MBD is about 4 MB, so never read it whole. It is kept outside this repository, by default at
`/Users/krishnan/Eurus/MBD/EURUS-Master-Build-Document.md`. Ask for the path if the file is not there.

0. Read the step's reference note, `/Users/krishnan/Eurus/notes/steps/Step NN Resources.md`. Its section 2 ("what the step must do") and the suggested pilot cut help decide scope; list its open decisions under "Open questions".
1. Open `specs/<module>.md` and read the section numbers on its "Source" line.
2. Find them: `grep -nE '^#{1,3} ' <MBD file>` gives the heading line numbers. Read only those ranges with an offset and limit.
3. Fill every heading of the template, in the order given:
   - **In scope / Out of scope:** use `docs/BUILD-PLAN.md` section 4 to decide what is deferred.
   - **Endpoints:** from MBD §21.13 and the service's own section. Method, path, auth role, request and response shape.
   - **Data owned:** tables and columns from MBD §20, reduced to what the in-scope features need.
   - **Events:** published and consumed, from MBD §21.15.
   - **Settings:** from MBD §27, only the ones in scope.
   - **Acceptance checks:** copy the checks from the MBD, reword as testable statements.
4. Cite the MBD section after each block, like `(MBD §6.4.2)`, so the source can be re-read.
5. Keep it under about 300 lines. Where the MBD is silent or two sections disagree, list it under "Open questions" and apply the precedence rules in MBD §0.6 (§4 targets, §20 storage, §21 wire contract, §27 configuration, §16 security).
6. Do not write code in this step.
