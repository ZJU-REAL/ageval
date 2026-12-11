# website — reader-facing docs

Sole user-facing documentation site (Fumadocs, bilingual `.mdx` and `.zh-CN.mdx`).

- **Plain language first:** Lead with the user's goal or exact command. Write short, direct sentences — avoid internal architecture jargon, bureaucratic phrasing, and "不是 X，而是 Y" templates.
- **No duplicate navigation:** Do not append a "Next: A · B · C" link list at the bottom of pages; use relative `./` or `../` MDX paths for in-page links.
- **Bilingual parity:** Keep `.mdx` and `.zh-CN.mdx` aligned in slug and facts.
- **Verify:** `python3 scripts/check_public_terms.py && pnpm --dir website build`.
