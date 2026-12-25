# Page archetypes

## detail-page

Signals:

- One main content column
- Multiple field sections
- No distinct right rail

Extract:

- Content width
- Field-block pattern
- Section order
- Footer-action position

## detail-page-with-rail

Signals:

- Main content plus a distinct right rail or stack of side cards
- The rail contains a timeline, approval card, summary, or tools

Extract:

- Main-content width
- Rail width
- Gap between columns
- Desktop and narrow-screen fallback

## compare-detail-page

Signals:

- Two side-by-side panels
- Matching or similar subsections
- Repeated tab strip or entity switcher

Extract:

- Panel count
- Alignment-consistency checklist
- Subsection owner
- Each panel's local data source

## modal-form

Signals:

- Dialog-like boundary container
- Header, body, and footer
- Confirm and cancel actions

Extract:

- Modal width
- Label/content relationship
- Button alignment
- Required-field visual contract

## list-table-page

Signals:

- Search or filter input
- Table header and repeated rows
- Toolbar and pagination

Extract:

- Filter row
- Action row
- Table region
- Pagination row
- Detached-overlay interaction

## tabbed-report-page

Signals:

- Report tab or report-ID switcher
- Document or image preview region

Extract:

- Tab strip
- Active and inactive styles
- Preview contract
- Switching behavior
