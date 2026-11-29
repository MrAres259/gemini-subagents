---
trigger: always_on
description: How agents keep their context small so parallel agents do not exhaust the shared model quota. Enforced in part by the agent-guard hook.
---

# Token budget (all projects)

Everything a tool returns stays in your context and is sent again on **every** later turn. A
single 100 KB output read on turn 5 is paid again on turns 6, 7, 8, and so on, from a quota that every
agent running in parallel shares. Measured on 2026-11-28: five agents used up a 5-hour quota in 4
minutes, mostly on one 145 KB HTML line printed by `Select-String` and on 100 KB source files
read and rewritten whole.

1. **Read by range.** On files over ~40 KB, find the place first (`rg -n "^def |^function " <file>`)
   and then `view_file` with `StartLine`/`EndLine` (at most 400 lines). The hook denies whole reads
   of big files.
2. **Edit in place.** Change big files with `replace_file_content` / `multi_replace_file_content`,
   one function or block at a time. The hook denies `write_to_file` over an existing file larger
   than ~30 KB. Generated data (JSON, lock files, builds) is written by its script.
3. **Never print data files.** HTML snapshots, large JSON, CSV, logs, scans, minified code,
   archives and office documents are inspected with a short `python -c` that prints counts, keys or
   the first rows, each line cut to 200 characters. The hook denies `Get-Content`, `cat`, `type`,
   `Select-String`, `rg`, `grep` and `findstr` on binaries, on files the project marks as heavy, and
   on big files read without a bound.
4. **Bound every output.** Terminal output is cut to 150 lines × 300 characters per stream; ask for
   less (`-TotalCount`, `-Tail`, `| Select-Object -First 50`, `--max-count`). Never dump a whole
   test log: read its last lines.
5. **Don't spend turns on probes.** The terminal works: no `echo hello` or `python --version` to
   test it. Run your tests once per block of changes, not after every edit.
6. **Read only what your task needs.** Read the context file and your task file. For a long
   reference document, list its headings (`rg -n "^#" <file>`) and read the section by range.
7. **Short final message.** Five lines at most; no reports or summary files.
