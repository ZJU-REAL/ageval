# apps/shared, apps/viewer, apps/hub — UI taste

Tokens, raw hex ban, raw `<select>` ban, and Tailwind gray ban are enforced by `scripts/check_design_tokens.py`.
This file keeps only the visual taste rules that static checks cannot catch:

- **Reuse `@ageval/shared/components/ui/` first:** Extend shared primitives (`Select`, `DropdownMenu`, `Input`, `UnderlineTabs`, `Button`, `Table`) instead of one-off styling.
- **Scan vs edit focus:** Search, filter, and `Select` triggers keep `border-hairline` on focus — do not keep `Input`'s default edit-field `border-link` on scan chrome.
- **Console density, not marketing:** Cool paper/ink, hairline tables for comparable rows (`CatalogCard` only for Hub plugin/agent marketplace), `tabular-nums` for metrics, Geist sans for prose, mono only for commands/digests/IDs. No em-dash (`—`), no `uppercase tracking` eyebrows, no gradients/blur wash.
- **Button & feedback discipline:** Pass layout-only `className` to `Button` (variants own color/border/hover/radius). Report write failures via toast (`toast` / `toastError`), not page-body error dumps.
