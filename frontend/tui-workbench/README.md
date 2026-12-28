# TUI Workbench browser source

The browser workbench is maintained in responsibility-owned source segments under `src/` and compiled by `npm run build:tui` into the compatibility bundle at `static/js/tui-workbench.js`.

Source ownership:

- `00-runtime.js`: shared state, persistence, request coordination, errors, and runtime integration.
- `01-display-preferences.js`: user-scoped language and clock settings, device defaults and switching.
- `02-localization.js`: reversible UI text and accessibility labels for newly rendered and existing controls. Add English copy to `locales/en.json` using the exact Chinese source. The build embeds the catalog and checks its digest. Mark original values with `translate="no"` when they share a UI label container. Table cells and detail values are excluded unless explicitly marked `data-ui-label`.
- `10-navigation.js`: catalog, screen entry, user-experience metadata, and workflow navigation.
- `15-workspace-state.js`: safe session-local state restoration and read-only run observation.
- `20-dashboard.js`: dashboard layout, panels, semantic detail rendering, and panel actions.
- `29-pressure-scenario-lookup.js`: account-bound approved Scenario revision choices and pre-submit revalidation.
- `30-actions.js`: action grouping, forms, row parameter mapping, action execution, and dashboard result coordination.
- `40-views.js`: view-model rendering, grids, charts, inspectors, pagination, and export-ready data handling.
- `45-pagination.js`: list/panel paging controls and retained-table query recovery.
- `50-shell.js`: modal flows, shell commands, focus/resize behavior, keyboard controls, and bootstrap.

Do not edit the generated static bundle directly. Update the owning source segment, run the focused tests, then run `npm run build:tui` and `npm run check:tui`.

The segments intentionally share one generated closure to preserve the existing browser contract while keeping each maintained source file bounded. Declaration order is therefore part of the build contract and is defined in `scripts/build-tui-runtime.mjs`.

Business presentation rules are supplied by validated backend metadata. In particular, source segments must not infer task tiers, submit labels, field aliases, or workflow lanes from translated labels or key prefixes.
