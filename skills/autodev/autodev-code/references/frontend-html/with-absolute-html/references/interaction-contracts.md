# Interaction contracts

## Detached overlays

Applies to:

- `+N`
- `More`
- Extra company, person, or attachment items

Check:

- What triggers the overlay
- What the overlay displays
- Whether it is hover, click, or persistent
- Whether the source places hidden items nearby

Failure mode:

- Render only the `+N` label and omit the overlay

## Toolbar groups

Applies to list pages with both search and business buttons.

Check:

- Search-area actions
- Primary business actions
- Export or tool actions
- Whether these buttons align with the filter area and table toolbar

Failure mode:

- Put every action into one generic toolbar

## Form layout

Applies to dialog forms, compact editors, and side forms.

Check:

- Whether labels are above or to the left
- Row height
- Footer-button alignment
- Control width and spacing

Failure mode:

- Turn a compact horizontal form into a vertical stack

## Preview portability

Applies to standalone preview HTML.

Check:

- Whether it opens directly with `file://`
- Whether JSX/CSS is inline or depends on network or file requests
- Whether CDN dependencies are complete

Failure mode:

- The preview works only under an HTTP server, or local files can be read only through XHR
